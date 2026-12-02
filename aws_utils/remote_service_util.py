# the frame of a service of react-doc's remote backend
# (@react-doc/backend_remote/README.md): what every subsystem does the same
# way, written once. a service (the code service of /_doc_page_code, the vault
# service of /_doc_page_vault) is a class below RemoteService that adds its
# routes and what its worker does.
#
# standalone: only the standard library and the other standalone modules of
# this folder, and no boto3. the ensure script of a sub-project zips this file
# into its lambdas beside the backend (lambda_zip_build(dir_backend,
# [PATH_REMOTE_SERVICE_UTIL, ...])), and the backend imports it as a top level
# module. the same service then runs in a lambda, in a container and on a desk.
#
# START READING HERE: RemoteService.request(), what one request goes through,
# then RemoteService.action_run(), what a worker does with one action.
#
#   request(method, path, query, body, claims)                the door of a page
#     -> the route                  ROUTE_DICT of the service; none: -3
#     -> a public route (/status)   answered without an account
#     -> the account                context_build(): the access rules of the level the
#                                   route asks (access_get(): a role, with or without
#                                   MFA), then the user of the token: disabled -8, and
#                                   a session that did not pass the MFA asked -8 / -7
#     -> the handler                handler(ctx, args) -> what the route answers
#
#   request_as(user_id, method, path, args)                   the maintenance door
#     -> the same routes, as that account, and the routes only this door has
#        (SCOPE_MAINTAIN). nobody is signed in here: whoever may reach this
#        door is decided by the platform (on aws: an iam principal allowed to
#        invoke the function), never by a token
#
#   request_peer(user_id, method, path, args)                 the door between subsystems
#     -> the routes of an account, as that account, asked by another service
#        of the backend working for it (the deployment service reads the
#        libraries of the code service and the workspaces of the vault
#        service). no route of the maintenance door is answered here
#
#   request_key(method, path, query, body, header_dict)       the key door
#     -> a program asks as an account with a KEY of it (Authorization: Key
#        rdk_…), at the paths below /k/ (/k/version/push): the key is read
#        (its row, the hash of its secret, when it ends), the account (not
#        disabled, its roles now), the access rules of the level use (where
#        they ask MFA, the session that made the key had passed it), then the
#        route must be one a grant of the key opens for these arguments
#        (KEY_PERMISSION_DICT of the service; remote_key_util.py). a key never
#        changes what every account shares, nor makes keys
#
#   long work is an action: a row { kind, status, target, log } in a partition
#   of its own. action_make() writes it queued (with the row it holds marked
#   busy, in one transaction) and tells the runner; action_run() takes it
#   (queued -> running, once), calls the method ACTION_RUN_DICT names for its
#   kind, and ends it done or failed. an action left open longer than a worker
#   lives is ended as failed by the next read.
#
# every answer is one json object { code, message, data }: code an integer (0
# done, negative a failure). request() and request_as() are the only places an
# answer is made.
#
# what a service is handed:
#   db                 the table: get, query, transact, batch_delete, ...
#                      (/_doc_page_storage/backend/storage_db.Db or its stand-in)
#   config             what the deployment says: access (the rules of the
#                      service when the deployment has no shared config: { use:
#                      [{ role, isMfaRequired }], system? }), auth, limit
#                      { actionOpenCountMax, actionKeepMax, ... }, actionTimeoutSec
#   shared_config      the shared config of the deployment
#                      (shared_config_util.SharedConfig): its section "access"
#                      says the rules of every service, read while the service
#                      runs; without one the rules of config hold
#   role_list_get(claims)   the roles of a token
#   user_get(claims)        its user (user_identity_util.user_resolve)
#   id_make()               an id carrying its time (ms_48)
#   runner.start(user_id, action_id)   has action_run() called for that action,
#                      elsewhere and later (a worker lambda, a thread)
#   work_dir_make()    a context manager giving a folder that is removed after

import json
import re
import tempfile
import time
import traceback
from pathlib import Path

from access_rule_util import LEVEL_SYSTEM, LEVEL_USE, access_decide, access_read, access_role_list
from client_instance_util import CLIENT_INSTANCE_HEADER, actor_build, client_instance_id_read
from remote_key_util import (
    EXPIRE_DAY_DEFAULT,
    EXPIRE_DAY_MAX,
    KEY_COUNT_MAX_DEFAULT,
    NAME_LENGTH_MAX as KEY_NAME_LENGTH_MAX,
    USED_WRITE_INTERVAL_MS,
    key_grant_list_read,
    key_hash,
    key_hash_is,
    key_permission_list_answer,
    key_route_open_is,
    key_secret_make,
    key_token_build,
    key_token_from_header,
    key_token_hint,
    key_token_read,
)
from shared_config_util import SECTION_ACCESS, SharedConfig
from storage_db import DbConflict
from time_text_util import time_text_get, time_zone_parse
from user_identity_util import mfa_refusal_get

PATH_REMOTE_SERVICE_UTIL = Path(__file__).resolve()

HTTP_STATUS_BY_CODE = {0: 200, -1: 400, -2: 409, -3: 404, -7: 401, -8: 403, -10: 413}
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500

STATUS_ACTIVE = "active"

# who a route is for
SCOPE_PUBLIC = "public"        # anybody, without an account (GET /status)
SCOPE_ACCOUNT = "account"      # an account the service serves
SCOPE_SIGNED = "signed"        # any account signed in that is not disabled, whatever its roles
SCOPE_MAINTAIN = "maintain"    # the maintenance door only

# the door a request came through
DOOR_PAGE = "page"             # a person signed in
DOOR_MAINTAIN = "maintain"     # whoever runs the backend
DOOR_PEER = "peer"             # another service of the backend, for an account
DOOR_KEY = "key"               # a program, with a key of an account
# the paths of the key door: /k/{route of the contract}
KEY_DOOR_PREFIX = "/k"

ACTION_STATUS_QUEUED = "queued"
ACTION_STATUS_RUNNING = "running"
ACTION_STATUS_DONE = "done"
ACTION_STATUS_FAILED = "failed"
ACTION_STATUS_OPEN_LIST = [ACTION_STATUS_QUEUED, ACTION_STATUS_RUNNING]

NAME_LENGTH_MAX = 200
NOTE_LENGTH_MAX = 2000
LOG_LINE_MAX = 100
LOG_TEXT_LENGTH_MAX = 400
MESSAGE_LENGTH_MAX = 600
ACTION_LIST_LIMIT_DEFAULT = 30
ID_REGEX = re.compile(r"^[0-9a-z]{1,16}$")
# an action id is an ms_48 id (id_util): padded in its sort key, so the keys of
# one account sort by time whatever their length
ACTION_SK_LENGTH = 13

CONTENT_TYPE_ZIP = "application/zip"
CONTENT_TYPE_JSON = "application/json"

REASON_MAINTAIN_DOOR_ONLY = "maintainDoorOnly"
REASON_ROLE_REQUIRED = "roleRequired"
# the key door
REASON_KEY_NOT_ALLOWED = "keyNotAllowed"      # no grant of the key opens this route for these arguments
REASON_KEY_MFA_REQUIRED = "keyMfaRequired"    # the rules ask MFA, and the session that made the key had not passed it
REASON_KEY_DOOR_OFF = "keyDoorOff"            # this deployment of the service takes no key
REASON_KEY_EXPIRED = "keyExpired"

SK_KEY = "key#"


def sk_key(key_id):
    return f"{SK_KEY}{key_id}"


# the routes every service that gives keys has (a service gives keys when it declares a permission)
FRAME_KEY_ROUTE_DICT = {
    ("GET", "/key/list"): ("key_list", "account"),
    ("POST", "/key/create"): ("key_create", "account"),
    ("POST", "/key/revoke"): ("key_revoke", "account"),
}


class ApiError(Exception):
    """an answer that is not "done": a code of the contract, a message, and
    data when the code has some (-8: reason, -10: limit)."""

    def __init__(self, code, message, data=None, http_status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
        self.http_status = http_status or HTTP_STATUS_BY_CODE.get(code, 500)


class ActionRefusal(Exception):
    """an action ends as failed with a message a person can act on (a limit
    passed, a thing gone meanwhile): not a failure of the service."""


def pk_user(user_id):
    return f"u#{user_id}"


def pk_action(user_id):
    return f"a#{user_id}"


def sk_action(action_id):
    return action_id.rjust(ACTION_SK_LENGTH, "0")


class Context:
    """the account of one request. door: the door it came through (DOOR_*);
    is_maintain: the maintenance door, where nobody is signed in. role_list:
    the roles of the token (empty at the two doors without a token). user:
    its profile row, and claims: the claims of its token, where the door read
    them (a handler asking for another level needs both: access_check)."""

    def __init__(self, user_id, user_name, time_ms, zone_min, client_instance_id="", is_maintain=False, door=None, role_list=(), user=None, claims=None, key=None):
        self.user_id = user_id
        self.user_name = user_name
        self.time_ms = time_ms
        self.zone_min = zone_min
        self.client_instance_id = client_instance_id
        self.door = door or (DOOR_MAINTAIN if is_maintain else DOOR_PAGE)
        self.is_maintain = self.door == DOOR_MAINTAIN
        self.role_list = list(role_list)
        self.user = user or {}
        self.claims = claims or {}
        # the row of the key a request of the key door came with
        self.key = key
        self.pk = pk_user(user_id)

    def time_text(self, time_ms):
        return time_text_get(time_ms, self.zone_min) if time_ms else ""


class RemoteService:
    """the frame. a service sets SERVICE_NAME, SERVICE_KEY, ROUTE_DICT
    ((method, path) -> (handler name, scope)) and ACTION_RUN_DICT (action kind
    -> method name), and may answer the hooks action_hold_key() and
    action_hold_patch()."""

    SERVICE_NAME = ""
    # the name of the service in the shared config (access.serviceByName): code, vault, deploy
    SERVICE_KEY = ""
    CONTRACT_VERSION = 1
    ROUTE_DICT = {}
    ACTION_RUN_DICT = {}
    # what a key of the service may be given: { permission: { label, says, scopeList, routeList,
    # routeFreeList } } (remote_key_util.py). empty: the service gives no key
    KEY_PERMISSION_DICT = {}
    # what a run raises to end its action as failed with words for a person
    ACTION_REFUSAL_CLASS_LIST = (ActionRefusal,)
    WORK_DIR_PREFIX = "remote-"

    def __init__(self, db, config, role_list_get, user_get, id_make, runner, work_dir_make=None, time_ms_get=None, shared_config=None):
        self.db = db
        self.config = config
        self.shared_config = shared_config or SharedConfig()
        self.limit = config["limit"]
        self.role_list_get = role_list_get
        self.user_get = user_get
        self.id_make = id_make
        self.runner = runner
        self.work_dir_make = work_dir_make or (lambda: tempfile.TemporaryDirectory(prefix=self.WORK_DIR_PREFIX))
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))
        # the key door, once the platform says how an account is read without a token: (user_by_id_get(user_id)
        # -> its profile or None, role_list_of_user_get(user) -> the roles it holds now)
        self.key_door = None

    def key_door_set(self, user_by_id_get, role_list_of_user_get):
        """the key door opened: how the account of a key and its roles are read."""
        self.key_door = (user_by_id_get, role_list_of_user_get)

    # ============================================================ a request

    def request(self, method, path, query, body, claims, header_dict=None):
        """one request of a page -> (http status, { code, message?, data? }).
        nothing else ever leaves the service: a refusal and a failure nobody
        foresaw are answered in the same shape."""
        return self._answer(lambda: self.request_route(method, path, query, body, claims, header_dict or {}))

    def request_as(self, user_id, method, path, args=None, user_name="", time_zone=None):
        """one request at the maintenance door, as the account user_id ('' for
        a route that is about no account) -> (http status, answer)."""
        return self._answer(lambda: self.request_maintain(str(user_id or ""), method, path, args or {}, user_name, time_zone))

    def request_peer(self, user_id, method, path, args=None, user_name="", time_zone=None):
        """one request at the door between subsystems: a route of an account,
        as the account user_id, asked by another service of the backend
        -> (http status, answer)."""
        return self._answer(lambda: self.request_maintain(str(user_id or ""), method, path, args or {}, user_name, time_zone, door=DOOR_PEER))

    def request_key(self, method, path, query, body, header_dict=None):
        """one request at the key door: path is the route of the contract
        (without /k) -> (http status, answer)."""
        return self._answer(lambda: self.request_key_route(method, path, query, body, header_dict or {}))

    def _answer(self, run):
        try:
            return 200, {"code": 0, "data": run()}
        except ApiError as error:
            answer = {"code": error.code, "message": str(error.message)}
            if error.data is not None:
                answer["data"] = error.data
            return error.http_status, answer
        except Exception as error:  # a failure of the service itself, not of the request
            traceback.print_exc()
            return HTTP_STATUS_FAILURE, {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}

    def route_get(self, method, path, args):
        route = self.ROUTE_DICT.get((method, path))
        if route is None and self.KEY_PERMISSION_DICT:
            route = FRAME_KEY_ROUTE_DICT.get((method, path))
        if route is None:
            raise ApiError(-3, f"no such route: {method} {path}")
        if not isinstance(args, dict):
            raise ApiError(-1, "the body must be a json mapping")
        return route

    def request_route(self, method, path, query, body, claims, header_dict):
        args = query if method == "GET" else body
        handler_name, scope = self.route_get(method, path, args)
        if scope == SCOPE_PUBLIC:
            return getattr(self, handler_name)(args)
        if scope == SCOPE_MAINTAIN:
            raise ApiError(-8, "this route is answered at the maintenance door only", {"reason": REASON_MAINTAIN_DOOR_ONLY})
        ctx = self.context_build(claims, args, header_dict, level=None if scope == SCOPE_SIGNED else LEVEL_USE)
        if scope == SCOPE_ACCOUNT:
            self.account_ready(ctx)
        return getattr(self, handler_name)(ctx, args)

    def request_maintain(self, user_id, method, path, args, user_name, time_zone, door=DOOR_MAINTAIN):
        handler_name, scope = self.route_get(method, path, args)
        if scope == SCOPE_PUBLIC:
            return getattr(self, handler_name)(args)
        if scope == SCOPE_MAINTAIN and door != DOOR_MAINTAIN:
            raise ApiError(-8, "this route is answered at the maintenance door only", {"reason": REASON_MAINTAIN_DOOR_ONLY})
        if scope in (SCOPE_ACCOUNT, SCOPE_SIGNED) and not ID_REGEX.match(user_id):
            raise ApiError(-1, "this route is about one account: name its user id")
        ctx = Context(user_id, user_name, self.time_ms_get(), self.zone_read({"timeZone": time_zone}), door=door)
        if scope == SCOPE_ACCOUNT:
            self.account_ready(ctx)
        return getattr(self, handler_name)(ctx, args)

    def request_key_route(self, method, path, query, body, header_dict):
        """the key door: the key, the account, the access rules, the grant."""
        args = query if method == "GET" else body
        handler_name, scope = self.route_get(method, path, args)
        if scope == SCOPE_PUBLIC:
            return getattr(self, handler_name)(args)
        if self.key_door is None:
            raise ApiError(-8, "this service takes no key here", {"reason": REASON_KEY_DOOR_OFF})
        if scope != SCOPE_ACCOUNT:
            raise ApiError(-8, "a key does not open this route", {"reason": REASON_KEY_NOT_ALLOWED})
        part = key_token_read(key_token_from_header(header_dict))
        if part is None:
            raise ApiError(-7, "no key: send Authorization: Key rdk_…")
        user_id, key_id, secret = part
        row = self.db.get(pk_user(user_id), sk_key(key_id))
        # a key unknown, revoked or of another secret is one answer: nothing tells them apart
        if row is None or not key_hash_is(secret, row.get("hash")):
            raise ApiError(-7, "the key is not one of this service: it was revoked, or it is mistyped")
        time_now = self.time_ms_get()
        if int(row.get("timeExpire") or 0) <= time_now:
            raise ApiError(-7, "the key has ended: make a new one", {"reason": REASON_KEY_EXPIRED})
        user_by_id_get, role_list_of_user_get = self.key_door
        user = user_by_id_get(user_id)
        if user is None or user.get("status") != STATUS_ACTIVE:
            raise ApiError(-8, "the account is disabled", {"reason": "accountDisabled"})
        role_list = list(role_list_of_user_get(user))
        is_role_held, is_mfa_asked = access_decide(self.access_get()[LEVEL_USE], role_list)
        if not is_role_held:
            refusal = self.access_refusal_get(LEVEL_USE, role_list, None, {})
            raise refusal
        # a key passed MFA when the session that made it had; an account that must use MFA since
        # later asks it of keys made before
        is_mfa_needed = is_mfa_asked or bool(user.get("mfa_required"))
        is_mfa_ok = bool(row.get("isMfaPassed")) and int(row.get("timeCreated") or 0) >= int(user.get("mfa_required_time") or 0)
        if is_mfa_needed and not is_mfa_ok:
            raise ApiError(-8, "this service asks MFA of the account, and the key was made by a session that had not passed it: make it again, signed in with the code of the authenticator app", {"reason": REASON_KEY_MFA_REQUIRED})
        if not key_route_open_is(row.get("grantList") or [], self.KEY_PERMISSION_DICT, method, path, args):
            raise ApiError(-8, f"the key does not open {method} {path} for what the request names", {"reason": REASON_KEY_NOT_ALLOWED})
        ctx = Context(
            user_id, user.get("name") or user.get("username") or "", time_now, self.zone_read(args), door=DOOR_KEY,
            role_list=role_list, user=user, key=row,
        )
        self.account_ready(ctx)
        answer = getattr(self, handler_name)(ctx, args)
        if time_now - int(row.get("timeUsed") or 0) > USED_WRITE_INTERVAL_MS:
            try:
                self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"timeUsed": time_now}, "cond": [("exists",)]}])
            except DbConflict:
                pass
        return answer

    def account_ready(self, ctx):
        """hook: the account of a request is known and served, its handler
        not yet called (a route of SCOPE_ACCOUNT, at every door). a service
        makes here what every account has from its start."""

    def access_get(self):
        """the access rules of the service, { level: [rule] }: what the shared
        config of the deployment says of it now (section "access",
        serviceByName[SERVICE_KEY]), else the rules of its own config. rules
        that do not read are a failure of the service, never "everybody"."""
        section = self.shared_config.section_get(SECTION_ACCESS) or {}
        value = (section.get("serviceByName") or {}).get(self.SERVICE_KEY)
        if value is not None:
            return access_read(value, f"shared config access.serviceByName.{self.SERVICE_KEY}")
        return access_read(self.config.get("access"), "config access")

    def access_refusal_get(self, level, role_list, user, claims):
        """why an account is not served at a level, as an ApiError, or None
        when it is: it holds the role of no rule (-8 roleRequired, with the
        roles that open the level), or every rule it satisfies asks MFA and
        its session did not pass it (-8 mfaSetupRequired, -7
        mfaSignInRequired). an account that must use MFA anyway is asked it
        whatever the rules say (the rule of user_identity_util)."""
        rule_list = self.access_get()[level]
        is_role_held, is_mfa_asked = access_decide(rule_list, role_list)
        if not is_role_held:
            role_open_list = access_role_list(rule_list)
            return ApiError(
                -8, f"the account holds no role this asks for ({', '.join(role_open_list)})",
                {"reason": REASON_ROLE_REQUIRED, "role": role_open_list[0], "roleList": role_open_list, "level": level},
            )
        if user is None:
            return None
        refusal = mfa_refusal_get(user, claims, is_required_by_service=is_mfa_asked, client_id_federated_list=self.client_id_federated_list())
        if refusal is not None:
            code, reason, message = refusal
            return ApiError(code, message, {"reason": reason})
        return None

    def client_id_federated_list(self):
        """the app clients whose sessions an external identity provider
        signed in: such a session never passed the MFA of ours."""
        return list((self.config.get("auth") or {}).get("clientIdFederatedList") or [])

    def access_check(self, ctx, level):
        """a handler asking for another level than its route (LEVEL_SYSTEM):
        refused unless the account of the request is served there. the two
        doors without a token are let through: who reaches them is the
        platform's to say."""
        if ctx.door != DOOR_PAGE:
            if ctx.door in (DOOR_PEER, DOOR_KEY) and level == LEVEL_SYSTEM:
                raise ApiError(-8, "this changes what every account shares: it is asked by a person signed in", {"reason": REASON_ROLE_REQUIRED, "level": level})
            return
        refusal = self.access_refusal_get(level, ctx.role_list, ctx.user, ctx.claims)
        if refusal is not None:
            raise refusal

    def is_access_held(self, ctx, level):
        return ctx.door == DOOR_MAINTAIN or (ctx.door == DOOR_PAGE and self.access_refusal_get(level, ctx.role_list, ctx.user, ctx.claims) is None)

    def context_build(self, claims, args, header_dict, level=LEVEL_USE):
        """the account of a request. the door has checked the token; here:
        the access rules of the level (a role, before anything is read of the
        account), then the user of the token: refused when disabled, and
        unless its session passed the MFA its rules ask.
        level None (a route for any account signed in): no role is asked,
        and MFA only of an account that must use it anyway."""
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise ApiError(-7, "no token")
        try:
            client_instance_id = client_instance_id_read(header_dict)
        except ValueError as error:
            raise ApiError(-1, str(error))
        role_list = list(self.role_list_get(claims))
        if level is not None:
            refusal = self.access_refusal_get(level, role_list, None, claims)
            if refusal is not None:
                raise refusal
        user = self.user_get(claims)
        if user.get("status") != STATUS_ACTIVE:
            raise ApiError(-8, "the account is disabled", {"reason": "accountDisabled"})
        if level is not None:
            refusal = self.access_refusal_get(level, role_list, user, claims)
        else:
            refusal = mfa_refusal_get(user, claims, client_id_federated_list=self.client_id_federated_list())
            refusal = ApiError(refusal[0], refusal[2], {"reason": refusal[1]}) if refusal is not None else None
        if refusal is not None:
            raise refusal
        return Context(
            user["user_id"], user.get("name") or user.get("username") or "", self.time_ms_get(), self.zone_read(args),
            client_instance_id, role_list=role_list, user=user, claims=claims,
        )

    def zone_read(self, args):
        if args.get("timeZone") is None:
            return 0
        zone_min = time_zone_parse(args["timeZone"])
        if zone_min is None:
            raise ApiError(-1, f'timeZone must be like "+09": {json.dumps(args["timeZone"])}')
        return zone_min

    def status_base(self):
        """what GET /status of every service says: what it is, who signs
        people in, who is served (its access rules as they hold now), its
        limits, what a key of it may be given and whether it takes keys."""
        return {
            "service": self.SERVICE_NAME,
            "contractVersion": self.CONTRACT_VERSION,
            "auth": self.config.get("auth") or {},
            "access": self.access_get(),
            "limit": dict(self.limit),
            "clientInstanceHeader": CLIENT_INSTANCE_HEADER,
            "key": {
                "isKeyDoorOn": bool(self.KEY_PERMISSION_DICT) and self.key_door is not None, "pathPrefix": KEY_DOOR_PREFIX,
                "permissionList": key_permission_list_answer(self.KEY_PERMISSION_DICT),
            },
        }

    # ============================================================== actions

    def action_answer(self, ctx, row):
        return {
            "actionId": row["actionId"],
            "kind": row["kind"],
            "status": row["status"],
            "label": row.get("label") or "",
            "param": row.get("param") or {},
            "target": row.get("target") or {},
            "result": row.get("result") or {},
            "message": row.get("message") or "",
            "logList": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("logList") or []],
            "actor": row.get("actor") or {},
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeStarted": ctx.time_text(row.get("timeStarted")),
            "timeEnded": ctx.time_text(row.get("timeEnded")),
            "durationMs": max(0, int(row["timeEnded"]) - int(row.get("timeStarted") or row["timeCreated"])) if row.get("timeEnded") else 0,
        }

    def action_row_list(self, ctx):
        """the actions of the account, the newest first. one left open longer
        than a worker lives is ended here: the worker that had it is gone."""
        row_list = list(reversed(self.db.query(pk_action(ctx.user_id), "")))
        return [self.action_stale_end(ctx, row) for row in row_list]

    def action_open_count(self, row_list):
        return len([row for row in row_list if row["status"] in ACTION_STATUS_OPEN_LIST])

    def action_list(self, ctx, args):
        limit = self.int_arg(args, "limit", ACTION_LIST_LIMIT_DEFAULT, 1, 200)
        row_list = self.action_row_list(ctx)
        return {"actionList": [self.action_answer(ctx, row) for row in row_list[:limit]], "actionCount": len(row_list)}

    def action_get(self, ctx, args):
        action_id = self.id_arg(args, "actionId")
        row = self.db.get(pk_action(ctx.user_id), sk_action(action_id))
        # a key reads the actions it started, and no other of the account
        if row is None or (ctx.door == DOOR_KEY and (row.get("actor") or {}).get("keyId") != ctx.key["keyId"]):
            raise ApiError(-3, f"no action {action_id}")
        return {"action": self.action_answer(ctx, self.action_stale_end(ctx, row))}

    def action_clear(self, ctx, args):
        """the actions that ended, removed with their logs: what they made
        stays. an open one is kept."""
        key_list = [(row["pk"], row["sk"]) for row in self.action_row_list(ctx) if row["status"] not in ACTION_STATUS_OPEN_LIST]
        self.db.batch_delete(key_list)
        return {"removedCount": len(key_list)}

    def action_row_build(self, ctx, action_id, kind, param, target, label):
        return {
            "pk": pk_action(ctx.user_id), "sk": sk_action(action_id), "actionId": action_id, "kind": kind,
            "status": ACTION_STATUS_QUEUED, "label": label[:NAME_LENGTH_MAX], "param": param,
            "target": target, "result": {}, "message": "", "logList": [],
            "actor": self.actor_build(ctx), "timeCreated": ctx.time_ms,
        }

    def actor_build(self, ctx):
        """who made a change: the account and the page it came from, or the key a program used."""
        actor = actor_build(ctx.user_id, ctx.client_instance_id)
        if ctx.door == DOOR_KEY and ctx.key:
            actor["keyId"] = ctx.key["keyId"]
        return actor

    # ================================================================== keys
    #
    # a key lets a program ask some routes as the account that made it
    # (remote_key_util.py). its row is below the account, its secret kept as a
    # hash only. made by a person at the page door (or a script at the
    # maintenance door), never by a key.

    def key_answer(self, ctx, row):
        time_now = self.time_ms_get()
        return {
            "keyId": row["keyId"], "name": row.get("name") or "", "grantList": [dict(one) for one in row.get("grantList") or []],
            "tokenHint": row.get("tokenHint") or "", "isMfaPassed": bool(row.get("isMfaPassed")),
            "actor": row.get("actor") or {},
            "timeCreated": ctx.time_text(row.get("timeCreated")), "timeExpire": ctx.time_text(row.get("timeExpire")),
            "timeUsed": ctx.time_text(row.get("timeUsed")), "isExpired": int(row.get("timeExpire") or 0) <= time_now,
        }

    def key_door_check(self, ctx):
        if ctx.door not in (DOOR_PAGE, DOOR_MAINTAIN):
            raise ApiError(-8, "keys are made and revoked by a person signed in", {"reason": REASON_KEY_NOT_ALLOWED})

    def key_list(self, ctx, args):
        self.key_door_check(ctx)
        return {
            "keyList": [self.key_answer(ctx, row) for row in self.db.query(ctx.pk, SK_KEY)],
            "permissionList": key_permission_list_answer(self.KEY_PERMISSION_DICT),
            "isKeyDoorOn": self.key_door is not None, "pathPrefix": KEY_DOOR_PREFIX,
        }

    def key_grant_check(self, ctx, grant):
        """hook: a grant of a new key names things of the account (ApiError
        otherwise). a service checks what its permissions name."""

    def key_create(self, ctx, args):
        """a key made: its token is answered this once, and kept nowhere."""
        self.key_door_check(ctx)
        try:
            grant_list = key_grant_list_read(args.get("grantList"), self.KEY_PERMISSION_DICT)
        except ValueError as error:
            raise ApiError(-1, str(error))
        for grant in grant_list:
            self.key_grant_check(ctx, grant)
        row_same_list = self.db.query(ctx.pk, SK_KEY)
        count_max = int(self.limit.get("keyCountMax") or KEY_COUNT_MAX_DEFAULT)
        if len(row_same_list) >= count_max:
            raise ApiError(-10, f"the account holds as many keys of this service as it may ({count_max})", {"limit": "keyCountMax"})
        expire_day = self.int_arg(args, "expireDay", EXPIRE_DAY_DEFAULT, 1, EXPIRE_DAY_MAX)
        name = self.text_arg(args, "name", KEY_NAME_LENGTH_MAX) or name_next("Key", [row.get("name") for row in row_same_list])
        # the session that makes it passed MFA: then the key serves where the rules ask MFA
        if ctx.door == DOOR_MAINTAIN:
            is_mfa_passed = True
        else:
            is_mfa_passed = mfa_refusal_get(ctx.user, ctx.claims, is_required_by_service=True, client_id_federated_list=self.client_id_federated_list()) is None
        key_id = self.id_make()
        secret = key_secret_make()
        row = {
            "pk": ctx.pk, "sk": sk_key(key_id), "keyId": key_id, "name": name, "grantList": grant_list,
            "hash": key_hash(secret), "tokenHint": key_token_hint(secret), "isMfaPassed": is_mfa_passed,
            "actor": self.actor_build(ctx), "timeCreated": ctx.time_ms, "timeExpire": ctx.time_ms + expire_day * 86400 * 1000, "timeUsed": 0,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        return {"key": self.key_answer(ctx, row), "token": key_token_build(ctx.user_id, key_id, secret)}

    def key_revoke(self, ctx, args):
        """a key removed: a program sending it is refused from now on."""
        self.key_door_check(ctx)
        key_id = self.id_arg(args, "keyId")
        if self.db.get(ctx.pk, sk_key(key_id)) is None:
            raise ApiError(-3, f"no key {key_id}")
        self.db.batch_delete([(ctx.pk, sk_key(key_id))])
        return {}

    def action_room_check(self, ctx):
        """before an action is made: refused when as many are open as may be;
        and the oldest that ended are dropped, so an account keeps the latest
        actions only (limit actionKeepMax)."""
        row_list = self.action_row_list(ctx)
        ended_list = [row for row in row_list if row["status"] not in ACTION_STATUS_OPEN_LIST]
        keep_max = int(self.limit["actionKeepMax"])
        if len(ended_list) >= keep_max:
            self.db.batch_delete([(row["pk"], row["sk"]) for row in ended_list[keep_max - 1:]])
        open_count = len(row_list) - len(ended_list)
        if open_count >= int(self.limit["actionOpenCountMax"]):
            raise ApiError(
                -10, f"{open_count} actions are open already: wait for one to end", {"limit": "actionOpenCountMax"}, 429
            )

    def action_make(self, ctx, kind, param, target, label, hold_row=None, hold_label="thing", hold_set=None, hold_cond=None, write_list=None):
        """an action made and started. hold_row: the row it works on, which
        then does nothing else until the action ends (its actionIdActive names
        the action: written with the action row in one transaction, on the
        condition that the row was free). hold_set, hold_cond: more to write
        into that row and more it must satisfy, in the same write (a table
        takes one write per row in a transaction). write_list: writes of other
        rows in that transaction."""
        self.action_room_check(ctx)
        action_id = self.id_make()
        if hold_row is not None:
            self.action_hold_free_check(ctx, hold_row, hold_label)
        action_row = self.action_row_build(ctx, action_id, kind, param, target, label)
        transact_list = [{"op": "put", "row": action_row, "cond": [("absent",)]}]
        if hold_row is not None:
            transact_list.append({
                "op": "update", "pk": hold_row["pk"], "sk": hold_row["sk"],
                "set": dict(hold_set or {}, actionIdActive=action_id, timeUpdated=ctx.time_ms),
                "cond": [("exists",), ("eq", "actionIdActive", hold_row.get("actionIdActive") or "")] + list(hold_cond or []),
            })
        transact_list.extend(write_list or [])
        try:
            self.db.transact(transact_list)
        except DbConflict:
            raise ApiError(-2, f"the {hold_label} is busy with another action, or changed meanwhile")
        if hold_row is not None:
            hold_row.update(hold_set or {}, actionIdActive=action_id)
        return self.action_start(ctx, action_row)

    def action_start(self, ctx, action_row):
        """the worker told of the action. when it cannot be told, the action
        ends as failed and what it held is free again."""
        try:
            self.runner.start(ctx.user_id, action_row["actionId"])
        except Exception as error:
            traceback.print_exc()
            return self.action_end(
                ctx.user_id, action_row, ACTION_STATUS_FAILED, {}, f"the action could not be started: {type(error).__name__}"
            )
        return action_row

    def action_hold_free_check(self, ctx, hold_row, label):
        """refuses when an action is at work on the row. an action that is no
        longer open (its worker died) does not hold it."""
        action_id = hold_row.get("actionIdActive") or ""
        if not action_id:
            return
        action_row = self.db.get(pk_action(ctx.user_id), sk_action(action_id))
        if action_row is not None:
            action_row = self.action_stale_end(ctx, action_row)
        if action_row is not None and action_row["status"] in ACTION_STATUS_OPEN_LIST:
            raise ApiError(-2, f"the {label} is busy with an action", {"reason": "busy", "actionId": action_id})
        self.db.transact([{
            "op": "update", "pk": hold_row["pk"], "sk": hold_row["sk"], "set": {"actionIdActive": ""}, "cond": [("exists",)],
        }])
        hold_row["actionIdActive"] = ""

    def action_stale_end(self, ctx, row):
        if row["status"] not in ACTION_STATUS_OPEN_LIST:
            return row
        age_ms = self.time_ms_get() - int(row.get("timeStarted") or row["timeCreated"])
        if age_ms <= int(self.config["actionTimeoutSec"]) * 1000:
            return row
        return self.action_end(ctx.user_id, row, ACTION_STATUS_FAILED, {}, "the action did not end in time: its worker is gone")

    def action_hold_key(self, user_id, action_row):
        """hook: (pk, sk) of the row the action holds, or None. the row is
        freed when the action ends."""
        return None

    def action_hold_patch(self, user_id, action_row, status, message):
        """hook: more to write into the held row when its action ends."""
        return {}

    def action_end(self, user_id, action_row, status, result, message=""):
        """an action ended, and what it held free again."""
        time_now = self.time_ms_get()
        patch = {"status": status, "result": result, "message": message[:MESSAGE_LENGTH_MAX], "timeEnded": time_now}
        if action_row.get("logList") is not None:
            patch["logList"] = action_row["logList"]
        self.db.transact([{"op": "update", "pk": action_row["pk"], "sk": action_row["sk"], "set": patch, "cond": [("exists",)]}])
        action_row.update(patch)
        hold_key = self.action_hold_key(user_id, action_row)
        if hold_key is not None:
            hold_patch = {"actionIdActive": "", "timeUpdated": time_now}
            hold_patch.update(self.action_hold_patch(user_id, action_row, status, message[:MESSAGE_LENGTH_MAX]) or {})
            try:
                self.db.transact([{
                    "op": "update", "pk": hold_key[0], "sk": hold_key[1], "set": hold_patch,
                    "cond": [("exists",), ("eq", "actionIdActive", action_row["actionId"])],
                }])
            except DbConflict:
                pass  # removed, or held by another action since
        return action_row

    # ============================================================ the worker

    def action_run(self, user_id, action_id):
        """one action carried out: what a worker is started for. returns the
        action row as it ended, or None when it was not this call's to run
        (taken already, or gone)."""
        pk = pk_action(user_id)
        action_row = self.db.get(pk, sk_action(action_id))
        if action_row is None or action_row["status"] != ACTION_STATUS_QUEUED:
            return None
        try:
            self.db.transact([{
                "op": "update", "pk": pk, "sk": action_row["sk"],
                "set": {"status": ACTION_STATUS_RUNNING, "timeStarted": self.time_ms_get()},
                "cond": [("eq", "status", ACTION_STATUS_QUEUED)],
            }])
        except DbConflict:
            return None  # another delivery of the same start took it
        action_row["status"] = ACTION_STATUS_RUNNING
        run = ActionRun(self, user_id, action_row)
        try:
            with self.work_dir_make() as dir_work:
                run.dir_work = dir_work
                result = getattr(self, self.ACTION_RUN_DICT[action_row["kind"]])(run)
            return self.action_end(user_id, action_row, ACTION_STATUS_DONE, result)
        except self.ACTION_REFUSAL_CLASS_LIST as error:
            run.log(f"refused: {error}", is_write=False)
            return self.action_end(user_id, action_row, ACTION_STATUS_FAILED, {}, str(error))
        except Exception as error:  # a failure of the service itself
            traceback.print_exc()
            run.log(f"failed: {type(error).__name__}", is_write=False)
            return self.action_end(user_id, action_row, ACTION_STATUS_FAILED, {}, f"the action failed: {type(error).__name__}: {error}")

    # ========================================================= small pieces

    def limit_check(self, count, limit_key, label):
        if count >= int(self.limit[limit_key]):
            raise ApiError(-10, f"the account holds as many {label} as it may ({self.limit[limit_key]})", {"limit": limit_key})

    def id_arg(self, args, key):
        value = args.get(key)
        if not isinstance(value, str) or not ID_REGEX.match(value):
            raise ApiError(-1, f"{key} is an id")
        return value

    def text_arg(self, args, key, length_max):
        value = args.get(key)
        if value is None:
            return ""
        if not isinstance(value, str) or len(value) > length_max:
            raise ApiError(-1, f"{key} is a text of at most {length_max} characters")
        return value.strip()

    def int_arg(self, args, key, value_default, value_min, value_max):
        value = args.get(key)
        if value is None or value == "":
            return value_default
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ApiError(-1, f"{key} is a whole number")
        if value < value_min or value > value_max:
            raise ApiError(-1, f"{key} is between {value_min} and {value_max}")
        return value

    def meta_patch_read(self, ctx, args, is_name=True):
        """name and note of a request -> what a row is patched with."""
        patch = {"timeUpdated": ctx.time_ms}
        if is_name and args.get("name") is not None:
            name = self.text_arg(args, "name", NAME_LENGTH_MAX)
            if not name:
                raise ApiError(-1, "name is not empty")
            patch["name"] = name
        if args.get("note") is not None:
            patch["note"] = self.text_arg(args, "note", NOTE_LENGTH_MAX)
        return patch


class ActionRun:
    """one action while a worker carries it out: who, on what, its work
    folder, and its log (kept in its row, so a page reads it while it runs)."""

    def __init__(self, service, user_id, action_row):
        self.service = service
        self.user_id = user_id
        self.action_row = action_row
        self.param = action_row.get("param") or {}
        self.target = action_row.get("target") or {}
        self.target_id = self.target.get("id")
        self.dir_work = None

    def log(self, text, is_write=True):
        log_list = self.action_row.setdefault("logList", [])
        log_list.append({"time": self.service.time_ms_get(), "text": str(text)[:LOG_TEXT_LENGTH_MAX]})
        del log_list[:-LOG_LINE_MAX]
        print(f"[{self.action_row['actionId']}] {text}")
        if is_write:
            self.service.db.transact([{
                "op": "update", "pk": self.action_row["pk"], "sk": self.action_row["sk"],
                "set": {"logList": log_list}, "cond": [("exists",)],
            }])


# -------------------------------------------------------------------- pieces


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def bool_arg(value):
    return value is True or (isinstance(value, str) and value.lower() in ("true", "1"))


def cache_put(cache, key, value, count_max):
    """a small cache of an execution environment: the oldest entry leaves."""
    while len(cache) >= count_max:
        cache.pop(next(iter(cache)))
    cache[key] = value


def name_next(base, name_used_list):
    """base, base 2, base 3, ...: the first no row of the account has."""
    name_used_set = set(name_used_list)
    index = 1
    while True:
        name = base if index == 1 else f"{base} {index}"
        if name not in name_used_set:
            return name
        index += 1


def size_text(size):
    """1536 -> "1.5 KB": a size as a person reads it."""
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" or value >= 10 else f"{value:.1f} {unit}"
        value /= 1024


def file_name_safe(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "file"
