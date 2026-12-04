# the public links of a canvas: every route of the link contract
# (../doc/link-contract.md), over a table, the peer door of the storage
# service and a scheduler it is handed (link_db.LinkDb, link_peer.StoragePeer,
# link_scheduler.Scheduler, or their in-memory stand-ins in the local test).
# no boto3 here. the design is in ../doc_page_asset_impl.md#public-links.
#
# START READING HERE: the three ways in.
#
#   request(method, path, query, body, claims)            the owner's routes /link/*
#     -> the account           the token (api gateway has checked it), one of the
#                              groups of the config, active, the MFA rule
#     -> the link              the row link#{linkId}, of this account only (-3)
#   request_visit(method, path, query, body, header_dict)  the visitor door /v/*
#     -> the link              Authorization: Bearer {token} -> sha256 -> the row;
#                              unknown, revoked, its time passed: -8
#     -> the permission        a write through a link of permission read: -8 readOnly
#     -> the scope             what lies on the canvas of the link (link_scope.py),
#                              read from the storage service as the owner
#     -> the route             of the storage contract, asked at the peer door as
#                              the owner, for what the scope lets through
#   expire_event(event)        the schedule of a link at the time it ends: expired
#                              written into its history
#
# a link costs no aws resource of its own: issuing, changing and revoking one
# touch a row and at most a schedule.
#
# every answer is one json object { code, message, data }; request() and
# request_visit() are the only places an answer is made.

import hashlib
import json
import re
import time
import traceback
from urllib.request import urlopen

import link_scope
from link_db import LinkDbConflict
from link_scheduler import SchedulerNone
from link_scope import (
    KIND_BLOB,
    KIND_CANVAS,
    KIND_MAKE_LIST,
    KIND_UPLOAD_LIST,
    KIND_YAML_LIST,
    ScopeError,
)
from time_text_util import time_text_get, time_zone_parse
from user_identity_util import mfa_refusal_get

HTTP_STATUS_BY_CODE = {0: 200, -1: 400, -2: 409, -3: 404, -7: 401, -8: 403, -10: 413}
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500
# what a failure of a service itself says first (the storage service at its peer door too)
MESSAGE_FAILURE_PREFIX = "the service failed"

STATUS_ACTIVE = "active"

PERMISSION_READ = "read"
PERMISSION_WRITE = "write"
PERMISSION_LIST = (PERMISSION_READ, PERMISSION_WRITE)

STATE_ACTIVE = "active"
STATE_EXPIRED = "expired"
STATE_REVOKED = "revoked"

WHY_ISSUED = "issued"
WHY_TIME_PASSED = "timePassed"
WHY_RESTORED = "restored"
WHY_REVOKED = "revoked"

REASON_UNKNOWN = "linkUnknown"
REASON_EXPIRED = "linkExpired"
REASON_REVOKED = "linkRevoked"
REASON_UNAVAILABLE = "linkUnavailable"
REASON_READ_ONLY = "readOnly"
REASON_OUTSIDE = "outsideLink"

TOKEN_LENGTH = 24
TOKEN_REGEX = re.compile(r"^[0-9a-z]{24}$")
ID_REGEX = re.compile(r"^[0-9a-z]{1,13}$")
ID_RANDOM_REGEX = re.compile(r"^[0-9a-z]{16}$")
SPACE_KEY_REGEX = re.compile(r"^[a-z0-9._-]{1,64}$")
KEY_REGEX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$")
OWNER_REF_REGEX = re.compile(r"^[a-z][a-z0-9-]*:[A-Za-z0-9_.-]{1,100}$")
PARTITION_NAME_REGEX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")

SK_LINK = "link"
SK_TOKEN = "token"
SK_MADE_PREFIX = "made#"
SK_UPLOAD_PREFIX = "upload#"

# how many yaml items are read from the storage service by one request
YAML_READ_CHUNK = 50
# what the warm function keeps: the yaml of items by (item id, hash), and the
# index of the partitions last read with their scope
YAML_CACHE_MAX = 20000
VIEW_CACHE_MAX = 32
WRITE_ATTEMPT_MAX = 4

# what a visitor's item/create and item/update hand on to the storage service
# beside the data; everything else of a request is the door's to say
CREATE_KEY_LIST = ("lang", "contentType", "fileExt", "storagePreference", "groupPath", "note", "versionMetadata", "saveMode")
UPDATE_KEY_LIST = ("hashBase", "note", "versionMetadata")
DATA_KEY_LIST = ("text", "dataBase64", "uploadId")

SCOPE_PUBLIC = "public"
SCOPE_READ = "read"
SCOPE_WRITE = "write"

ROUTE_DICT = {
    ("GET", "/link/list"): "link_list",
    ("GET", "/link/get"): "link_get",
    ("POST", "/link/create"): "link_create",
    ("POST", "/link/set"): "link_set",
    ("POST", "/link/revoke"): "link_revoke",
    ("POST", "/link/remove"): "link_remove",
}

VISIT_ROUTE_DICT = {
    ("GET", "/status"): ("visit_status", SCOPE_PUBLIC),
    ("GET", "/link"): ("visit_link", SCOPE_READ),
    ("GET", "/account"): ("visit_account", SCOPE_READ),
    ("GET", "/partition/list"): ("visit_partition_list", SCOPE_READ),
    ("GET", "/partition/get"): ("visit_partition_get", SCOPE_READ),
    ("POST", "/item/get/list"): ("visit_item_get_list", SCOPE_READ),
    ("POST", "/item/create"): ("visit_item_create", SCOPE_WRITE),
    ("POST", "/item/update"): ("visit_item_update", SCOPE_WRITE),
    ("POST", "/item/delete"): ("visit_item_delete", SCOPE_WRITE),
    ("POST", "/record/set"): ("visit_record_set", SCOPE_WRITE),
    ("POST", "/data/upload/begin"): ("visit_upload_begin", SCOPE_WRITE),
    ("POST", "/data/upload/parted/begin"): ("visit_parted_begin", SCOPE_WRITE),
    ("POST", "/data/upload/parted/target"): ("visit_parted_target", SCOPE_WRITE),
    ("GET", "/data/upload/parted/get"): ("visit_parted_get", SCOPE_WRITE),
    ("POST", "/data/upload/parted/complete"): ("visit_parted_complete", SCOPE_WRITE),
    ("POST", "/data/upload/parted/abort"): ("visit_parted_abort", SCOPE_WRITE),
    ("GET", "/data/upload/parted/list"): ("visit_parted_list", SCOPE_WRITE),
}

# the api sets of the storage contract the door answers: never notify, auth
# or cache (a visitor has no account and no channel)
API_SET_VISIT_LIST = ("item", "partition", "upload")
SERVICE_NAME_VISIT = "react-doc-storage"


class ApiError(Exception):
    """an answer that is not "done": a code of the contract, a message, and
    data when the code has some (-8: reason, -10: limit)."""

    def __init__(self, code, message, data=None, http_status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
        self.http_status = http_status or HTTP_STATUS_BY_CODE.get(code, HTTP_STATUS_FAILURE)


def pk_link(link_id):
    return f"link#{link_id}"


def pk_token(token):
    return f"token#{hashlib.sha256(token.encode('utf-8')).hexdigest()}"


def link_status_build(config):
    """what GET /status says of the links (share_service.status_get): who may
    issue them, how many, how long one may last."""
    link = config["link"]
    return {
        "groupRequiredList": list(link.get("groupAccessList") or []),
        "limit": {"linkCountMax": int(link["countMax"])},
        "durationSec": {"min": int(link["durationSecMin"]), "max": int(link["durationSecMax"])},
    }


# ------------------------------------------------------------------ arguments


def arg_text(args, name, regex, what, is_required=True):
    value = args.get(name)
    if value is None or value == "":
        if is_required:
            raise ApiError(-1, f"{name} is required")
        return ""
    if not isinstance(value, str) or not regex.match(value):
        raise ApiError(-1, f"{name} is not {what}: {json.dumps(value)[:120]}")
    return value


def arg_link_id(args):
    return arg_text(args, "linkId", ID_REGEX, "an id")


def arg_permission(args, is_required):
    value = args.get("permission")
    if value is None:
        if is_required:
            raise ApiError(-1, "permission is required: read or write")
        return None
    if value not in PERMISSION_LIST:
        raise ApiError(-1, f"permission is read or write: {json.dumps(value)[:120]}")
    return value


def zone_min_get(args):
    if args.get("timeZone") is None:
        return 0
    zone_min = time_zone_parse(args["timeZone"])
    if zone_min is None:
        raise ApiError(-1, f'timeZone must be like "+09": {json.dumps(args["timeZone"])[:120]}')
    return zone_min


# ----------------------------------------------------------------- the states


def history_state_get(row):
    """the state the history of a link says: its latest."""
    return row["stateHistory"][-1]["state"]


def state_now_get(row, time_ms):
    """the state of a link by the clock: one whose time has passed is
    expired whatever its history says yet."""
    state = history_state_get(row)
    if state == STATE_ACTIVE and row.get("timeExpireMs") is not None and time_ms >= row["timeExpireMs"]:
        return STATE_EXPIRED
    return state


def history_add(row, state, time_ms, zone_min, why):
    row["stateHistory"] = list(row["stateHistory"]) + [{"state": state, "timeMs": time_ms, "zoneMin": zone_min, "why": why}]
    row["timeChangedMs"] = time_ms
    row["timeChangedZone"] = zone_min


def expiry_settle(row, time_ms):
    """a time that has passed without the schedule having said so yet is
    written into the history at the moment it passed. True when it was."""
    if history_state_get(row) == STATE_ACTIVE and state_now_get(row, time_ms) == STATE_EXPIRED:
        history_add(row, STATE_EXPIRED, row["timeExpireMs"], row.get("timeExpireZone", 0), WHY_TIME_PASSED)
        return True
    return False


# -------------------------------------------------------------------- context


class Context:
    """who asks an owner's route, and when."""

    def __init__(self, user_id, time_ms, zone_min, time_zone):
        self.user_id = user_id
        self.time_ms = time_ms
        self.zone_min = zone_min
        self.time_zone = time_zone


class Visit:
    """one request of the visitor door: the link of its token, the clock, the
    zone and the client instance it names (handed on to the storage service:
    the actor of what the request changes is the owner's account and that
    client instance)."""

    def __init__(self, row, time_ms, time_zone, client_instance_id):
        self.row = row
        self.link_id = row["linkId"]
        self.time_ms = time_ms
        self.time_zone = time_zone
        self.client_instance_id = client_instance_id


class View:
    """the index of a partition as last read, with the scope of one canvas."""

    def __init__(self, partition, record_list, item_by_id, data_by_key, scope):
        self.partition = partition
        self.record_list = record_list
        self.item_by_id = item_by_id
        self.data_by_key = data_by_key
        self.scope = scope
        key_set = scope.key_set
        self.item_id_set = {record["itemId"] for record in record_list if record["key"] in key_set}
        self.item_count = len(self.item_id_set)
        self.size = sum(
            int(version.get("size") or 0)
            for item_id in self.item_id_set for version in (item_by_id.get(item_id) or {}).get("versionList") or []
        )


# -------------------------------------------------------------------- service


class LinkService:
    """config: the json of config_gen.service_config_build() (its keys link,
    linkPage, auth).
    db: link_db.LinkDb. peer: link_peer.StoragePeer. scheduler: link_scheduler.Scheduler,
    or None in a deployment without the schedule group (nothing is scheduled:
    a link still expires by the clock, its history says so when it is next written).
    group_list_get(claims), user_get(claims): as for share_service.ShareService.
    id_make(is_used): a new ms_48 id. id_random_make(length=16): a random id of 0-9 a-z.
    time_ms_get(): the clock. url_read(url): the bytes behind a signed url."""

    def __init__(self, db, peer, scheduler, config, group_list_get, user_get, id_make, id_random_make, time_ms_get=None, url_read=None):
        self.db = db
        self.peer = peer
        self.scheduler = scheduler if scheduler is not None else SchedulerNone()
        self.config = config
        self.link = config["link"]
        self.link_page = config["linkPage"]
        self.group_list_get = group_list_get
        self.user_get = user_get
        self.id_make = id_make
        self.id_random_make = id_random_make
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))
        self.url_read = url_read or (lambda url: urlopen(url, timeout=20).read())
        self.yaml_cache = {}
        self.view_cache = {}
        self.status_cache = None

    # --------------------------------------------------------- the answers

    def answer_make(self, run):
        try:
            return 200, {"code": 0, "data": run()}
        except ApiError as error:
            answer = {"code": error.code, "message": str(error.message)}
            if error.data is not None:
                answer["data"] = error.data
            return error.http_status, answer
        except ScopeError as error:
            answer = {"code": error.code, "message": error.message}
            if error.reason:
                answer["data"] = {"reason": error.reason}
            return HTTP_STATUS_BY_CODE[error.code], answer
        except Exception as error:  # a failure of the service itself, not of the request
            traceback.print_exc()
            return HTTP_STATUS_FAILURE, {"code": CODE_FAILURE, "message": f"{MESSAGE_FAILURE_PREFIX}: {type(error).__name__}"}

    # ================================================================ the owner

    def request(self, method, path, query, body, claims):
        """one request of an owner's route -> (http status, { code, message?, data? })."""

        def run():
            handler_name = ROUTE_DICT.get((method, path))
            if handler_name is None:
                raise ApiError(-3, f"no such route: {method} {path}")
            args = query if method == "GET" else body
            if not isinstance(args, dict):
                raise ApiError(-1, "the body must be a json mapping")
            return getattr(self, handler_name)(self.context_build(claims, args), args)

        return self.answer_make(run)

    def context_build(self, claims, args):
        """the account of an owner's request. api gateway has checked the
        token; here: one of the groups the config names for links (an empty
        list: every account), then the user of the token: refused when
        disabled, and, when it must use MFA, unless its session passed it."""
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise ApiError(-7, "no token")
        group_access_list = list(self.link.get("groupAccessList") or [])
        if group_access_list and not set(group_access_list) & set(self.group_list_get(claims)):
            raise ApiError(
                -8, f"the account is in none of the groups {', '.join(group_access_list)}",
                {"reason": "groupRequired", "groupRequiredList": group_access_list},
            )
        user = self.user_get(claims)
        if user.get("status") != STATUS_ACTIVE:
            raise ApiError(-8, "the account is disabled", {"reason": "accountDisabled"})
        refusal = mfa_refusal_get(user, claims)
        if refusal is not None:
            code, reason, message = refusal
            raise ApiError(code, message, {"reason": reason})
        return Context(user["user_id"], self.time_ms_get(), zone_min_get(args), args.get("timeZone"))

    # ------------------------------------------------------------- the rows

    def link_public(self, row, time_ms):
        """a link as the contract answers it; its state by the clock."""
        page_url = self.link_page.get("url") or ""
        time_expire_ms = row.get("timeExpireMs")
        return {
            "linkId": row["linkId"],
            "token": row["token"],
            "url": f"{page_url}?link={row['token']}" if page_url else "",
            "space": row["space"],
            "ownerRef": row["ownerRef"],
            "partition": row["partition"],
            "canvas": row["canvas"],
            "permission": row["permission"],
            "state": state_now_get(row, time_ms),
            "stateHistory": [
                {"state": one["state"], "time": time_text_get(one["timeMs"], one.get("zoneMin", 0)), "why": one.get("why", "")}
                for one in row["stateHistory"]
            ],
            "timeExpire": time_text_get(time_expire_ms, row.get("timeExpireZone", 0)) if time_expire_ms is not None else None,
            "timeCreated": time_text_get(row["timeCreatedMs"], row.get("timeCreatedZone", 0)),
            "timeChanged": time_text_get(row["timeChangedMs"], row.get("timeChangedZone", 0)),
        }

    def row_need(self, ctx, args):
        row = self.db.get(pk_link(arg_link_id(args)), SK_LINK)
        if row is None or row["userId"] != ctx.user_id:
            raise ApiError(-3, "no such link")
        return row

    def row_change(self, row, change):
        """a link row rewritten: change(row) changes a copy of the row as it
        is now and answers False when nothing is to be written. another write
        of the row meanwhile (the schedule, another device): read again and
        changed again. -> the row as it is after."""
        for _attempt in range(WRITE_ATTEMPT_MAX):
            row_next = json.loads(json.dumps(row))
            if change(row_next) is False:
                return row
            row_next["revision"] = int(row.get("revision", 0)) + 1
            try:
                self.db.put(row_next, ("eq", "revision", row.get("revision", 0)))
                return row_next
            except LinkDbConflict:
                row = self.db.get(row["pk"], row["sk"])
                if row is None:
                    raise ApiError(-3, "no such link")
        raise ApiError(CODE_FAILURE, "others are writing the same link; try again", http_status=503)

    def user_row_list(self, user_id):
        """every link of an account, newest first."""
        row_list = [self.db.get(pk, sk) for pk, sk in self.db.user_key_list(user_id)]
        row_list = [row for row in row_list if row is not None]
        row_list.sort(key=lambda row: (row["timeCreatedMs"], row["linkId"]), reverse=True)
        return row_list

    def expire_read(self, ctx, args):
        """expire of a request -> (is given, time_expire_ms or None)."""
        if "expire" not in args:
            return False, None
        expire = args["expire"]
        if expire is None:
            return True, None
        duration = expire.get("durationSec") if isinstance(expire, dict) else None
        if isinstance(duration, bool) or not isinstance(duration, int):
            raise ApiError(-1, "expire is null (no end) or { durationSec }: a whole number of seconds")
        if duration < self.link["durationSecMin"] or duration > self.link["durationSecMax"]:
            raise ApiError(-1, f"durationSec is from {self.link['durationSecMin']} to {self.link['durationSecMax']}")
        return True, ctx.time_ms + duration * 1000

    def schedule_follow(self, row, time_ms):
        """the schedule of a link as its row says now: one at its end while it
        is active with an end to come, none otherwise."""
        if history_state_get(row) == STATE_ACTIVE and row.get("timeExpireMs") is not None and row["timeExpireMs"] > time_ms:
            self.scheduler.set(row["linkId"], row["timeExpireMs"])
        else:
            self.scheduler.delete(row["linkId"])

    # ---------------------------------------------------------------- reads

    def link_list(self, ctx, args):
        row_list = self.user_row_list(ctx.user_id)
        for name in ("space", "ownerRef", "partition", "canvas"):
            wanted = args.get(name)
            if wanted:
                row_list = [row for row in row_list if row[name] == wanted]
        return {"linkList": [self.link_public(row, ctx.time_ms) for row in row_list]}

    def link_get(self, ctx, args):
        return {"link": self.link_public(self.row_need(ctx, args), ctx.time_ms)}

    # --------------------------------------------------------------- writes

    def link_create(self, ctx, args):
        space = arg_text(args, "space", SPACE_KEY_REGEX, "the key of a space")
        owner_ref = arg_text(args, "ownerRef", OWNER_REF_REGEX, "the reference of an object")
        partition = arg_text(args, "partition", PARTITION_NAME_REGEX, "the name of a partition")
        canvas = arg_text(args, "canvas", KEY_REGEX, "the key of a canvas")
        permission = arg_permission(args, True)
        _is_given, time_expire_ms = self.expire_read(ctx, args)

        count_held = sum(1 for row in self.user_row_list(ctx.user_id) if history_state_get(row) != STATE_REVOKED)
        if count_held >= self.link["countMax"]:
            raise ApiError(-10, f"an account has at most {self.link['countMax']} links that are not revoked", {"limit": "linkCountMax"})

        # the partition of the drive at the storage service, as the account, and the canvas in it
        listed = self.peer_owner(ctx, "GET", "/partition/list", {"space": space})
        found = next(
            (one for one in listed["partitionList"] if one["ownerRef"] == owner_ref and one["partition"] == partition and not one.get("isDeleted")),
            None,
        )
        if found is None:
            raise ApiError(-3, f"no partition {partition} of {owner_ref} in the space {space}")
        index = self.peer_owner(ctx, "GET", "/partition/get", {"space": space, "partitionId": found["partitionId"]})
        if not any(record["key"] == canvas and record["kind"] == KIND_CANVAS for record in index.get("recordList") or []):
            raise ApiError(-3, f"no canvas {canvas} in the partition")

        link_id = self.id_make(lambda value: self.db.get(pk_link(value), SK_LINK) is not None)
        row = {
            "pk": pk_link(link_id), "sk": SK_LINK, "linkId": link_id, "userId": ctx.user_id, "revision": 0,
            "space": space, "partitionId": found["partitionId"], "ownerRef": owner_ref, "partition": partition, "canvas": canvas,
            "permission": permission, "timeExpireMs": time_expire_ms, "timeExpireZone": ctx.zone_min,
            "stateHistory": [{"state": STATE_ACTIVE, "timeMs": ctx.time_ms, "zoneMin": ctx.zone_min, "why": WHY_ISSUED}],
            "timeCreatedMs": ctx.time_ms, "timeCreatedZone": ctx.zone_min, "timeChangedMs": ctx.time_ms, "timeChangedZone": ctx.zone_min,
        }
        for _attempt in range(WRITE_ATTEMPT_MAX):
            row["token"] = self.id_random_make(TOKEN_LENGTH)
            try:
                self.db.put({"pk": pk_token(row["token"]), "sk": SK_TOKEN, "linkId": link_id}, ("absent",))
                break
            except LinkDbConflict:
                continue
        else:
            raise ApiError(CODE_FAILURE, "no token could be drawn; try again", http_status=503)
        self.db.put(row, ("absent",))
        self.schedule_follow(row, ctx.time_ms)
        return {"link": self.link_public(row, ctx.time_ms)}

    def link_set(self, ctx, args):
        row = self.row_need(ctx, args)
        permission = arg_permission(args, False)
        is_expire_given, time_expire_ms = self.expire_read(ctx, args)

        def change(row_next):
            if history_state_get(row_next) == STATE_REVOKED:
                raise ApiError(-1, "the link is revoked: issue a new one")
            is_changed = expiry_settle(row_next, ctx.time_ms)
            if permission is not None and permission != row_next["permission"]:
                row_next["permission"] = permission
                is_changed = True
            if is_expire_given:
                if time_expire_ms != row_next.get("timeExpireMs"):
                    is_changed = True
                row_next["timeExpireMs"] = time_expire_ms
                row_next["timeExpireZone"] = ctx.zone_min
                if history_state_get(row_next) == STATE_EXPIRED:
                    history_add(row_next, STATE_ACTIVE, ctx.time_ms, ctx.zone_min, WHY_RESTORED)
                    is_changed = True
            if not is_changed:
                return False
            row_next["timeChangedMs"] = ctx.time_ms
            row_next["timeChangedZone"] = ctx.zone_min
            return True

        row = self.row_change(row, change)
        self.schedule_follow(row, ctx.time_ms)
        return {"link": self.link_public(row, ctx.time_ms)}

    def link_revoke(self, ctx, args):
        row = self.revoke_do(ctx, self.row_need(ctx, args))
        return {"link": self.link_public(row, ctx.time_ms)}

    def revoke_do(self, ctx, row):
        def change(row_next):
            if history_state_get(row_next) == STATE_REVOKED:
                return False
            expiry_settle(row_next, ctx.time_ms)
            history_add(row_next, STATE_REVOKED, ctx.time_ms, ctx.zone_min, WHY_REVOKED)
            return True

        row = self.row_change(row, change)
        self.scheduler.delete(row["linkId"])
        return row

    def link_remove(self, ctx, args):
        row = self.revoke_do(ctx, self.row_need(ctx, args))
        self.db.delete(pk_token(row["token"]), SK_TOKEN)
        for one in self.db.query(row["pk"]):
            self.db.delete(one["pk"], one["sk"])
        return {}

    # ------------------------------------------------------------ the expiry

    def expire_event(self, event):
        """the schedule of a link, at the time it ends: expired written into
        its history when the link is still active and still ends then (a
        validity changed since has a schedule of its own). -> the answer."""

        def run():
            link_id = event.get("linkId")
            time_expire_ms = event.get("timeExpireMs")
            row = self.db.get(pk_link(link_id), SK_LINK) if isinstance(link_id, str) and ID_REGEX.match(link_id) else None
            if row is None:
                return {"isWritten": False}
            time_ms = self.time_ms_get()
            if row.get("timeExpireMs") != time_expire_ms:
                return {"isWritten": False}
            row_after = self.row_change(row, lambda row_next: expiry_settle(row_next, time_ms))
            return {"isWritten": row_after is not row}

        return self.answer_make(run)[1]

    # ============================================================= the visitor

    def request_visit(self, method, path, query, body, header_dict):
        """one request of the visitor door (path: below /v) -> (http status,
        { code, message?, data? })."""

        def run():
            route = VISIT_ROUTE_DICT.get((method, path))
            if route is None:
                raise ApiError(-3, f"no such route: {method} /v{path}")
            handler_name, scope = route
            args = query if method == "GET" else body
            if not isinstance(args, dict):
                raise ApiError(-1, "the body must be a json mapping")
            if scope == SCOPE_PUBLIC:
                return getattr(self, handler_name)(args)
            visit = self.visit_build(args, header_dict)
            if scope == SCOPE_WRITE and visit.row["permission"] != PERMISSION_WRITE:
                raise ApiError(-8, "this link shows its canvas: it changes nothing", {"reason": REASON_READ_ONLY})
            return getattr(self, handler_name)(visit, args)

        return self.answer_make(run)

    def visit_build(self, args, header_dict):
        """the link of a request: its token, its state by the clock."""
        authorization = (header_dict or {}).get("authorization") or ""
        token = authorization[len("Bearer "):].strip() if authorization[:7].lower() == "bearer " else ""
        if not token:
            raise ApiError(-7, "no token: Authorization: Bearer {the token of the link}")
        token_row = self.db.get(pk_token(token), SK_TOKEN) if TOKEN_REGEX.match(token) else None
        row = self.db.get(pk_link(token_row["linkId"]), SK_LINK) if token_row else None
        if row is None or row["token"] != token:
            raise ApiError(-8, "no link has this token", {"reason": REASON_UNKNOWN})
        time_ms = self.time_ms_get()
        state = state_now_get(row, time_ms)
        if state == STATE_REVOKED:
            raise ApiError(-8, "the link is revoked", {"reason": REASON_REVOKED})
        if state == STATE_EXPIRED:
            raise ApiError(
                -8, "the time of the link has passed",
                {"reason": REASON_EXPIRED, "timeExpire": time_text_get(row["timeExpireMs"], row.get("timeExpireZone", 0)) if row.get("timeExpireMs") is not None else None},
            )
        if args.get("timeZone") is not None:
            zone_min_get(args)
        return Visit(row, time_ms, args.get("timeZone"), (header_dict or {}).get("x-client-instance-id") or "")

    # ----------------------------------------------- the storage, as the owner

    def peer_call(self, user_id, method, path, args, time_zone=None, client_instance_id=""):
        """a route of the storage service as an account -> its data. what it
        refuses is answered as it refused it; a failure of it is a failure."""
        answer = self.peer.call(user_id, method, path, args, time_zone, client_instance_id)
        code = answer.get("code")
        if code == 0:
            return answer.get("data") or {}
        message = str(answer.get("message") or "the storage service refused")
        is_failure = code == CODE_FAILURE and message.startswith(MESSAGE_FAILURE_PREFIX)
        raise ApiError(code, message, answer.get("data"), http_status=HTTP_STATUS_FAILURE if is_failure else None)

    def peer_owner(self, ctx, method, path, args):
        return self.peer_call(ctx.user_id, method, path, args, ctx.time_zone)

    def peer_visit(self, visit, method, path, args):
        """a route into the partition of the link, as its owner. an owner the
        storage service does not serve any more, or a partition that is gone:
        the link is unavailable."""
        row = visit.row
        args = dict(args, space=row["space"])
        try:
            return self.peer_call(row["userId"], method, path, args, visit.time_zone, visit.client_instance_id)
        except ApiError as error:
            reason = (error.data or {}).get("reason") if isinstance(error.data, dict) else None
            if error.code == -8 and reason in ("accountDisabled", "accountUnknown"):
                raise ApiError(-8, "the owner of the link is not served any more", {"reason": REASON_UNAVAILABLE})
            raise

    def unavailable(self, message):
        return ApiError(-8, message, {"reason": REASON_UNAVAILABLE})

    # ------------------------------------------------------------ the scope

    def view_get(self, visit):
        """the index of the partition of the link with the scope of its
        canvas, as it is now: asked with the revision last read, so a
        partition nobody wrote into costs one small request."""
        row = visit.row
        cache_key = (row["userId"], row["partitionId"], row["canvas"])
        cached = self.view_cache.get(cache_key)
        args = {"partitionId": row["partitionId"]}
        if cached is not None:
            args["revisionKnown"] = cached.partition["revision"]
        try:
            index = self.peer_visit(visit, "GET", "/partition/get", args)
        except ApiError as error:
            if error.code == -3:
                raise self.unavailable("the drive of the link is gone")
            raise
        if index["partition"].get("isDeleted"):
            raise self.unavailable("the drive of the link is deleted")
        if index.get("isSame") and cached is not None:
            cached.partition = index["partition"]
            return cached
        record_list = index.get("recordList") or []
        item_by_id = {item["itemId"]: item for item in index.get("itemList") or []}
        data_by_key = self.yaml_read_many(visit, record_list, item_by_id)
        scope = link_scope.scope_build(record_list, data_by_key, row["canvas"])
        if scope is None:
            self.view_cache.pop(cache_key, None)
            raise self.unavailable("the canvas of the link is gone")
        view = View(index["partition"], record_list, item_by_id, data_by_key, scope)
        if len(self.view_cache) >= VIEW_CACHE_MAX:
            self.view_cache.clear()
        self.view_cache[cache_key] = view
        return view

    def yaml_read_many(self, visit, record_list, item_by_id):
        """the yaml of every holder, card and upload of a partition, parsed,
        by its key. read from the storage service once per (item, hash): the
        warm function keeps what it parsed."""
        data_by_key = {}
        wanted_list = []
        for record in record_list:
            if record["kind"] not in KIND_YAML_LIST:
                continue
            item = item_by_id.get(record["itemId"])
            if item is None or item.get("isDeleted"):
                continue
            hash_head = next((one.get("hash") for one in item.get("versionList") or [] if one.get("versionId") == item.get("versionIdHead")), "")
            cached = self.yaml_cache.get((item["itemId"], hash_head))
            if cached is not None:
                data_by_key[record["key"]] = cached
            else:
                wanted_list.append((record["key"], item["itemId"]))
        for start in range(0, len(wanted_list), YAML_READ_CHUNK):
            chunk = wanted_list[start:start + YAML_READ_CHUNK]
            answer = self.peer_visit(visit, "POST", "/item/get/list", {
                "partitionId": visit.row["partitionId"],
                "requestList": [{"itemId": item_id, "versionId": ""} for _key, item_id in chunk],
            })
            for (key, item_id), one in zip(chunk, answer.get("answerList") or []):
                if one.get("code") != 0:
                    continue
                version = one["data"]["version"]
                data = link_scope.yaml_read(self.version_text_get(version))
                if len(self.yaml_cache) >= YAML_CACHE_MAX:
                    self.yaml_cache.clear()
                self.yaml_cache[(item_id, version.get("hash", ""))] = data
                data_by_key[key] = data
        return data_by_key

    def version_text_get(self, version):
        """the text of a version as item/get/list answers it: inline, or
        behind a signed url when it is large. None for bytes that are no text."""
        if isinstance(version.get("text"), str):
            return version["text"]
        if version.get("dataUrl") and version.get("isText"):
            try:
                return self.url_read(version["dataUrl"]).decode("utf-8")
            except (OSError, UnicodeDecodeError):
                return None
        return None

    # --------------------------------------------- what the link itself made

    def ttl_get(self, visit, name):
        return visit.time_ms // 1000 + int(self.link[name])

    def made_row_list(self, visit):
        """the blobs made, or let go of, through the link and not named by an
        upload of its canvas (yet, or any more): rows { key, itemId }."""
        time_sec = visit.time_ms // 1000
        return [one for one in self.db.query(pk_link(visit.link_id), SK_MADE_PREFIX) if one.get("ttl", time_sec + 1) > time_sec]

    def made_put(self, visit, key, item_id):
        self.db.put({
            "pk": pk_link(visit.link_id), "sk": f"{SK_MADE_PREFIX}{key}", "key": key, "itemId": item_id,
            "ttl": self.ttl_get(visit, "madeTtlSec"),
        })

    def upload_row_need(self, visit, args):
        upload_id = arg_text(args, "uploadId", ID_RANDOM_REGEX, "the id of an upload")
        row = self.db.get(pk_link(visit.link_id), f"{SK_UPLOAD_PREFIX}{upload_id}")
        if row is None or row.get("ttl", 0) <= visit.time_ms // 1000:
            raise ApiError(-3, f"no upload {upload_id} of this link")
        return upload_id

    # ------------------------------------------------ as the link page names it

    def item_public(self, visit, item):
        """an item as a visitor reads it: without its events (they name
        accounts), its owner the drive of the link page."""
        item = dict(item)
        item.pop("eventList", None)
        owner = item.get("owner")
        if isinstance(owner, dict) and owner.get("ref") == visit.row["ownerRef"]:
            item["owner"] = dict(owner, ref=self.link_page["ownerRef"])
        return item

    def partition_public(self, partition, view=None):
        answer = dict(partition, ownerRef=self.link_page["ownerRef"], partition=self.link_page["partition"])
        if view is not None:
            answer["itemCount"] = view.item_count
            answer["size"] = view.size
        return answer

    def write_public(self, visit, answer):
        """the answer of a write of the storage service, as the visitor reads it."""
        answer = dict(answer)
        if isinstance(answer.get("item"), dict):
            answer["item"] = self.item_public(visit, answer["item"])
        return answer

    # ---------------------------------------------------------------- reads

    def visit_status(self, args):
        """as the storage service says of itself, less what a visitor never
        has: an account (auth), a notification channel."""
        if self.status_cache is None:
            status = self.peer_call("", "GET", "/status", {})
            answer = {
                "service": SERVICE_NAME_VISIT,
                "contractVersion": status.get("contractVersion"),
                "door": "link",
                "apiSetList": [name for name in status.get("apiSetList") or [] if name in API_SET_VISIT_LIST],
                "auth": {"kind": "link"},
                "clientInstanceHeader": status.get("clientInstanceHeader"),
                "limit": {key: value for key, value in (status.get("limit") or {}).items() if key != "notifyTopicMax"},
            }
            if status.get("upload") is not None:
                answer["upload"] = status["upload"]
            self.status_cache = answer
        return self.status_cache

    def visit_link(self, visit, args):
        row = visit.row
        time_expire_ms = row.get("timeExpireMs")
        return {"link": {
            "canvas": row["canvas"],
            "permission": row["permission"],
            "state": state_now_get(row, visit.time_ms),
            "timeExpire": time_text_get(time_expire_ms, row.get("timeExpireZone", 0)) if time_expire_ms is not None else None,
        }}

    def visit_account(self, visit, args):
        return {"userId": "", "name": "", "groupList": []}

    def visit_partition_list(self, visit, args):
        view = self.view_get(visit)
        return {"partitionList": [self.partition_public(view.partition, view)]}

    def visit_partition_get(self, visit, args):
        """the index of the canvas: its records in order and the metadata of
        their items. with revisionKnown equal to the revision of the
        partition, nothing but the partition."""
        revision_known = args.get("revisionKnown")
        if isinstance(revision_known, str) and re.match(r"^\d{1,18}$", revision_known):
            revision_known = int(revision_known)
        view = self.view_get(visit)
        partition = self.partition_public(view.partition, view)
        if revision_known is not None and revision_known == view.partition["revision"]:
            return {"partition": partition, "isSame": True}
        key_set = view.scope.key_set
        for one in self.made_row_list(visit):
            if view.scope.kind_of(one["key"]) == KIND_BLOB:
                key_set.add(one["key"])
        record_list = [record for record in view.record_list if record["key"] in key_set]
        return {
            "partition": partition,
            "isSame": False,
            "recordList": record_list,
            "itemList": [self.item_public(visit, view.item_by_id[record["itemId"]]) for record in record_list if record["itemId"] in view.item_by_id],
        }

    def visit_item_get_list(self, visit, args):
        """versions with their data: the head of an item of the canvas (or of
        a blob the link made); anything else is answered -3, each on its own."""
        request_list = args.get("requestList")
        if not isinstance(request_list, list):
            raise ApiError(-1, "requestList must be a list of { itemId, versionId }")
        view = self.view_get(visit)
        item_id_set = set(view.item_id_set) | {one["itemId"] for one in self.made_row_list(visit)}
        answer_list = [None] * len(request_list)
        sent_list = []
        for index, one in enumerate(request_list):
            item_id = one.get("itemId") if isinstance(one, dict) else None
            if not isinstance(item_id, str) or item_id not in item_id_set:
                answer_list[index] = {"code": -3, "message": f"asset item not found: {json.dumps(item_id)[:60]}"}
            elif one.get("versionId") not in (None, "", "head") and one.get("versionId") != (view.item_by_id.get(item_id) or {}).get("versionIdHead"):
                answer_list[index] = {"code": -3, "message": "a link reads the head of an item"}
            else:
                sent_list.append((index, item_id))
        if sent_list:
            answer = self.peer_visit(visit, "POST", "/item/get/list", {
                "partitionId": visit.row["partitionId"],
                "requestList": [{"itemId": item_id, "versionId": ""} for _index, item_id in sent_list],
            })
            for (index, _item_id), one in zip(sent_list, answer.get("answerList") or []):
                if one.get("code") == 0 and isinstance(one.get("data"), dict) and isinstance(one["data"].get("item"), dict):
                    one = dict(one, data=dict(one["data"], item=self.item_public(visit, one["data"]["item"])))
                answer_list[index] = one
        return {"answerList": [one if one is not None else {"code": -3, "message": "asset item not found"} for one in answer_list]}

    # --------------------------------------------------------------- writes

    def data_pick(self, args, is_yaml):
        """the data a write brings: one of text, dataBase64, uploadId. the
        yaml of a thing is said inline, as text."""
        given_list = [name for name in DATA_KEY_LIST if args.get(name) is not None]
        if len(given_list) != 1:
            raise ApiError(-1, "the data is one of text, dataBase64, uploadId")
        name = given_list[0]
        if is_yaml and name != "text":
            raise ApiError(-1, "the yaml of an upload, a holder, a card or a line is said as text")
        return {name: args[name]}

    def visit_item_create(self, visit, args):
        """a blob, or an upload, a holder, a card or a line on the canvas. the key of
        its record is the door's."""
        record_input = args.get("record")
        if not isinstance(record_input, dict):
            raise ApiError(-1, "record is required: { kind, name? }")
        kind = record_input.get("kind")
        if kind not in KIND_MAKE_LIST:
            raise ScopeError(f"a link makes {', '.join(KIND_MAKE_LIST)}: no {json.dumps(kind)[:60]}")
        view = self.view_get(visit)
        is_yaml = kind != KIND_BLOB
        data_arg = self.data_pick(args, is_yaml)
        if is_yaml:
            if args.get("lang") != "yaml":
                raise ApiError(-1, "the data of an upload, a holder, a card or a line is yaml (lang: yaml)")
            made_key_set = {one["key"] for one in self.made_row_list(visit)}
            link_scope.create_check(view.scope, kind, link_scope.yaml_need(data_arg["text"]), made_key_set)
        if "lang" not in args:
            raise ApiError(-1, "lang is required ('' for data no component reads)")
        key = self.id_random_make()
        while key in view.scope.record_by_key:
            key = self.id_random_make()
        record = {"key": key, "kind": kind}
        if isinstance(record_input.get("name"), str) and record_input["name"]:
            record["name"] = record_input["name"]
        send = {name: args[name] for name in CREATE_KEY_LIST if name in args}
        send.update(data_arg, partitionId=visit.row["partitionId"], owner={"ref": visit.row["ownerRef"]}, record=record)
        answer = self.peer_visit(visit, "POST", "/item/create", send)
        if kind == KIND_BLOB:
            self.made_put(visit, key, answer["item"]["itemId"])
        if "uploadId" in data_arg and isinstance(data_arg["uploadId"], str):
            self.db.delete(pk_link(visit.link_id), f"{SK_UPLOAD_PREFIX}{data_arg['uploadId']}")
        return self.write_public(visit, answer)

    def record_need(self, view, args):
        """the record of the item a write names: one of the canvas (-3 otherwise)."""
        item_id = arg_text(args, "itemId", ID_REGEX, "an id")
        record = view.scope.record_of_item(item_id) if item_id in view.item_id_set else None
        return item_id, record

    def visit_item_update(self, visit, args):
        """an upload, a holder, a card or a line of the canvas taken to a yaml that
        keeps it there."""
        view = self.view_get(visit)
        item_id, record = self.record_need(view, args)
        if record is None:
            raise ApiError(-3, "no such item on the canvas of the link")
        data_arg = self.data_pick(args, True)
        made_key_set = {one["key"] for one in self.made_row_list(visit)}
        data_next = link_scope.yaml_need(data_arg["text"])
        data_before = view.data_by_key.get(record["key"]) or {}
        link_scope.update_check(view.scope, record, data_next, data_before, made_key_set)
        send = {name: args[name] for name in UPDATE_KEY_LIST if name in args}
        send.update(data_arg, partitionId=visit.row["partitionId"], itemId=item_id)
        answer = self.peer_visit(visit, "POST", "/item/update", send)
        # the bytes of an upload replaced (a text edited): the blobs it named before and names no
        # more leave the canvas with the write; the link may then remove them
        if record["kind"] in KIND_UPLOAD_LIST:
            key_next_set = set(link_scope.upload_blob_key_list(record["kind"], data_next))
            for blob_key in link_scope.upload_blob_key_list(record["kind"], data_before):
                blob_record = view.scope.record_by_key.get(blob_key)
                if blob_key not in key_next_set and blob_record is not None and blob_record["kind"] == KIND_BLOB:
                    self.made_put(visit, blob_key, blob_record["itemId"])
        return self.write_public(visit, answer)

    def visit_item_delete(self, visit, args):
        """an upload, a holder, a card, a line or a blob of the canvas, or a blob the
        link made, taken off: its record removed, the item marked deleted. the
        blobs an upload named leave the canvas with it: the link may then
        remove them."""
        if args.get("isRecordRemoved") is not True:
            raise ApiError(-1, "a link removes an item with its record: isRecordRemoved: true")
        view = self.view_get(visit)
        item_id, record = self.record_need(view, args)
        made_row = None
        if record is None:
            made_row = next((one for one in self.made_row_list(visit) if one["itemId"] == item_id), None)
            if made_row is None:
                raise ApiError(-3, "no such item on the canvas of the link")
        elif record["kind"] == KIND_CANVAS:
            raise ScopeError("a link does not remove its canvas")
        answer = self.peer_visit(visit, "POST", "/item/delete", {"partitionId": visit.row["partitionId"], "itemId": item_id, "isRecordRemoved": True})
        if made_row is not None:
            self.db.delete(made_row["pk"], made_row["sk"])
        elif record["kind"] in KIND_UPLOAD_LIST:
            for blob_key in link_scope.upload_blob_key_list(record["kind"], view.data_by_key.get(record["key"]) or {}):
                blob_record = view.scope.record_by_key.get(blob_key)
                if blob_record is not None and blob_record["kind"] == KIND_BLOB:
                    self.made_put(visit, blob_key, blob_record["itemId"])
        return self.write_public(visit, answer)

    def visit_record_set(self, visit, args):
        """the name of an upload, a holder or a card of the canvas; nothing
        else of a record."""
        key = arg_text(args, "key", KEY_REGEX, "a key")
        if any(name in args for name in ("kind", "pathList", "itemId")):
            raise ScopeError("a link changes the name of a record, nothing else of it")
        if "name" not in args or not (args["name"] is None or isinstance(args["name"], str)):
            raise ApiError(-1, "name is required: a text, or null to remove it")
        view = self.view_get(visit)
        scope = view.scope
        if key not in scope.holder_key_set and key not in scope.card_key_set and key not in scope.upload_key_set:
            if key == scope.canvas_key or key in scope.blob_key_set:
                raise ScopeError("a link names the things on its canvas: not the canvas, nor bytes")
            raise ApiError(-3, "no such record on the canvas of the link")
        return self.peer_visit(visit, "POST", "/record/set", {"partitionId": visit.row["partitionId"], "key": key, "name": args["name"]})

    # -------------------------------------------------------------- uploads

    def upload_send(self, visit, method, path, args, name_list):
        send = {name: args[name] for name in name_list if name in args}
        return self.peer_visit(visit, method, path, send)

    def visit_upload_begin(self, visit, args):
        self.view_get(visit)
        return self.upload_send(visit, "POST", "/data/upload/begin", dict(args, partitionId=visit.row["partitionId"]), ("partitionId", "size", "contentType"))

    def visit_parted_begin(self, visit, args):
        self.view_get(visit)
        answer = self.upload_send(
            visit, "POST", "/data/upload/parted/begin", dict(args, partitionId=visit.row["partitionId"]),
            ("partitionId", "size", "contentType", "partSize", "meta"),
        )
        self.db.put({
            "pk": pk_link(visit.link_id), "sk": f"{SK_UPLOAD_PREFIX}{answer['uploadId']}", "uploadId": answer["uploadId"],
            "ttl": self.ttl_get(visit, "uploadTtlSec"),
        })
        return answer

    def visit_parted_target(self, visit, args):
        self.upload_row_need(visit, args)
        return self.upload_send(visit, "POST", "/data/upload/parted/target", args, ("uploadId", "partList"))

    def visit_parted_get(self, visit, args):
        self.upload_row_need(visit, args)
        return self.upload_send(visit, "GET", "/data/upload/parted/get", args, ("uploadId",))

    def visit_parted_complete(self, visit, args):
        self.upload_row_need(visit, args)
        return self.upload_send(visit, "POST", "/data/upload/parted/complete", args, ("uploadId", "hash"))

    def visit_parted_abort(self, visit, args):
        upload_id = self.upload_row_need(visit, args)
        answer = self.upload_send(visit, "POST", "/data/upload/parted/abort", args, ("uploadId",))
        self.db.delete(pk_link(visit.link_id), f"{SK_UPLOAD_PREFIX}{upload_id}")
        return answer

    def visit_parted_list(self, visit, args):
        own_set = {one["uploadId"] for one in self.db.query(pk_link(visit.link_id), SK_UPLOAD_PREFIX)}
        answer = self.peer_visit(visit, "GET", "/data/upload/parted/list", {})
        return {"uploadList": [one for one in answer.get("uploadList") or [] if one.get("uploadId") in own_set and one.get("partitionId") == visit.row["partitionId"]]}
