# the code service: every route of the code contract
# (@react-doc/backend_remote/code/doc/remote-code-contract.md), over a table
# and a bucket it is handed (code_store.py on aws, their stand-ins in the
# local test and the local server). no boto3 here: the same service runs in a
# lambda, in a container and on a desk. git is code_git.py, the parser
# code_parse.py; the design on aws is @react-doc/backend_remote/aws/remote-code-aws.md.
#
# START READING HERE: CodeService.request(), what one request goes through,
# then CodeService.action_run(), what the worker does with one action.
#
#   request(method, path, query, body, claims)
#     -> the route                  ROUTE_DICT; none: -3
#     -> GET /status                answered without an account
#     -> the account                context_build(): the role the service asks for,
#                                   then the user of the token: disabled -8, and a
#                                   session that did not pass MFA -8 / -7
#     -> a read                     the rows of that account, as the contract shapes them
#     -> a quick write              the rows and objects changed, within the request
#     -> long work (a repository    action_begin(): an action row (queued), the target
#        fetched, a commit taken    marked busy, the worker started; the request
#        out, a commit parsed)      answers the action, and the page asks again
#
#   action_run(user_id, action_id)                       in the worker
#     -> the action taken: queued -> running (once: a second delivery finds it taken)
#     -> its kind                   ACTION_RUN_DICT: repo_fetch_run, commit_extract_run,
#                                   commit_parse_run, each in a work folder of its own
#     -> done with its result, or failed with what a person is told
#     -> its target free again
#
# what belongs to whom. everything is kept per account (the user id of the
# user table): the rows below pk u#{userId}, the objects below {userId}/, each
# kind of resource under a prefix of its own (key_* below). nothing of
# another account is ever read: no route takes a user id.
#
# what depends on what. a commit is taken out of the zip of a repository and
# then stands alone: it remembers where it came from (source) and needs it no
# more, so a repository is fetched anew or removed at any time. a parse reads
# one commit and a library imports parses: those two links are held, and a
# commit a parse reads, or a parse a library imports, is not removed.
#
# every answer is one json object { code, message, data }: code an integer (0
# done, negative a failure), message a text, data what the route answers.
# request() is the only place an answer is made.

import contextlib
import json
import os
import re
import tempfile
import time
import traceback

import code_git
import code_parse
from client_instance_util import CLIENT_INSTANCE_HEADER, actor_build, client_instance_id_read
from code_git import GitError
from storage_db import DbConflict
from time_text_util import time_text_get, time_zone_parse
from user_identity_util import mfa_refusal_get

SERVICE_NAME = "react-doc-code"
CONTRACT_VERSION = 1

HTTP_STATUS_BY_CODE = {0: 200, -1: 400, -2: 409, -3: 404, -7: 401, -8: 403, -10: 413}
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500

STATUS_ACTIVE = "active"

SCOPE_PUBLIC = "public"
SCOPE_ACCOUNT = "account"

ROUTE_DICT = {
    ("GET", "/status"): ("status_get", SCOPE_PUBLIC),
    ("GET", "/account"): ("account_get", SCOPE_ACCOUNT),
    ("GET", "/overview"): ("overview_get", SCOPE_ACCOUNT),
    ("GET", "/repo/list"): ("repo_list", SCOPE_ACCOUNT),
    ("GET", "/repo/get"): ("repo_get", SCOPE_ACCOUNT),
    ("POST", "/repo/add"): ("repo_add", SCOPE_ACCOUNT),
    ("POST", "/repo/fetch"): ("repo_fetch", SCOPE_ACCOUNT),
    ("POST", "/repo/meta/set"): ("repo_meta_set", SCOPE_ACCOUNT),
    ("POST", "/repo/delete"): ("repo_delete", SCOPE_ACCOUNT),
    ("POST", "/repo/url"): ("repo_url", SCOPE_ACCOUNT),
    ("GET", "/commit/list"): ("commit_list", SCOPE_ACCOUNT),
    ("GET", "/commit/get"): ("commit_get", SCOPE_ACCOUNT),
    ("POST", "/commit/extract"): ("commit_extract", SCOPE_ACCOUNT),
    ("POST", "/commit/meta/set"): ("commit_meta_set", SCOPE_ACCOUNT),
    ("POST", "/commit/delete"): ("commit_delete", SCOPE_ACCOUNT),
    ("POST", "/commit/url"): ("commit_url", SCOPE_ACCOUNT),
    ("GET", "/commit/file/list"): ("commit_file_list", SCOPE_ACCOUNT),
    ("GET", "/parse/list"): ("parse_list", SCOPE_ACCOUNT),
    ("GET", "/parse/get"): ("parse_get", SCOPE_ACCOUNT),
    ("POST", "/parse/run"): ("parse_run", SCOPE_ACCOUNT),
    ("POST", "/parse/delete"): ("parse_delete", SCOPE_ACCOUNT),
    ("GET", "/parse/entry/list"): ("parse_entry_list", SCOPE_ACCOUNT),
    ("GET", "/library/list"): ("library_list", SCOPE_ACCOUNT),
    ("GET", "/library/get"): ("library_get", SCOPE_ACCOUNT),
    ("POST", "/library/create"): ("library_create", SCOPE_ACCOUNT),
    ("POST", "/library/meta/set"): ("library_meta_set", SCOPE_ACCOUNT),
    ("POST", "/library/import/set"): ("library_import_set", SCOPE_ACCOUNT),
    ("POST", "/library/delete"): ("library_delete", SCOPE_ACCOUNT),
    ("GET", "/action/list"): ("action_list", SCOPE_ACCOUNT),
    ("GET", "/action/get"): ("action_get", SCOPE_ACCOUNT),
    ("POST", "/action/clear"): ("action_clear", SCOPE_ACCOUNT),
    ("GET", "/expose/library/list"): ("expose_library_list", SCOPE_ACCOUNT),
    ("GET", "/expose/library/get"): ("expose_library_get", SCOPE_ACCOUNT),
    ("POST", "/expose/commit/url"): ("expose_commit_url", SCOPE_ACCOUNT),
}

REPO_STATUS_ADDING = "adding"
REPO_STATUS_READY = "ready"
REPO_STATUS_FAILED = "failed"
ORIGIN_KIND_GIT_URL = "gitUrl"

ACTION_STATUS_QUEUED = "queued"
ACTION_STATUS_RUNNING = "running"
ACTION_STATUS_DONE = "done"
ACTION_STATUS_FAILED = "failed"
ACTION_STATUS_OPEN_LIST = [ACTION_STATUS_QUEUED, ACTION_STATUS_RUNNING]

ACTION_KIND_REPO_ADD = "repoAdd"
ACTION_KIND_REPO_FETCH = "repoFetch"
ACTION_KIND_COMMIT_EXTRACT = "commitExtract"
ACTION_KIND_COMMIT_PARSE = "commitParse"
ACTION_RUN_DICT = {
    ACTION_KIND_REPO_ADD: "repo_fetch_run",
    ACTION_KIND_REPO_FETCH: "repo_fetch_run",
    ACTION_KIND_COMMIT_EXTRACT: "commit_extract_run",
    ACTION_KIND_COMMIT_PARSE: "commit_parse_run",
}

TARGET_KIND_REPO = "repo"
TARGET_KIND_COMMIT = "commit"

# a library holds the entries of one kind: the registry of a react-doc
# workspace it stands for (remote-code-contract.md#libraries)
LIBRARY_TYPE_LIST = [
    code_parse.KIND_PACKAGE,
    code_parse.KIND_COMP,
    code_parse.KIND_TYPE,
    code_parse.KIND_AUTH_KIND,
    code_parse.KIND_STORAGE_TYPE,
]
LIBRARY_LABEL_BY_TYPE = {
    code_parse.KIND_PACKAGE: "Packages",
    code_parse.KIND_COMP: "Components",
    code_parse.KIND_TYPE: "Types",
    code_parse.KIND_AUTH_KIND: "Auth kinds",
    code_parse.KIND_STORAGE_TYPE: "Storage types",
}
RESOLVE_MODE_NAME = "name"

NAME_LENGTH_MAX = 200
NOTE_LENGTH_MAX = 2000
REF_LENGTH_MAX = 250
LOG_LINE_MAX = 100
LOG_TEXT_LENGTH_MAX = 400
MESSAGE_LENGTH_MAX = 600
FILTER_NAME_COUNT_MAX = 500
ACTION_LIST_LIMIT_DEFAULT = 30
ID_REGEX = re.compile(r"^[0-9a-z]{1,16}$")
# an action id is an ms_48 id (aws_utils id_util): padded in its sort key, so
# the keys of one account sort by time whatever their length
ACTION_SK_LENGTH = 13

CONTENT_TYPE_ZIP = "application/zip"
CONTENT_TYPE_JSON = "application/json"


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


# ------------------------------------------------------------------- row keys
#
# the table: remote-code-aws.md#the-table


def pk_user(user_id):
    return f"u#{user_id}"


def pk_action(user_id):
    return f"a#{user_id}"


SK_REPO = "repo#"
SK_COMMIT = "commit#"
SK_SHA = "sha#"
SK_PARSE = "parse#"
SK_LIBRARY = "library#"


def sk_action(action_id):
    return action_id.rjust(ACTION_SK_LENGTH, "0")


# ---------------------------------------------------------------- object keys
#
# the bucket: remote-code-aws.md#the-bucket. the user id first, then the kind
# of resource, then its id: a kind never shares a prefix with another one.

PREFIX_REPO = "git-repo"
PREFIX_COMMIT = "commit"
PREFIX_PARSE = "parse"
PREFIX_LIBRARY = "library"


def key_repo_prefix(user_id, repo_id):
    return f"{user_id}/{PREFIX_REPO}/{repo_id}/"


def key_repo_zip(user_id, repo_id, zip_id):
    return f"{key_repo_prefix(user_id, repo_id)}{zip_id}.zip"


def key_commit_prefix(user_id, commit_id):
    return f"{user_id}/{PREFIX_COMMIT}/{commit_id}/"


def key_commit_zip(user_id, commit_id):
    return f"{key_commit_prefix(user_id, commit_id)}tree.zip"


def key_commit_file_list(user_id, commit_id):
    return f"{key_commit_prefix(user_id, commit_id)}file-list.json"


def key_parse_prefix(user_id, parse_id):
    return f"{user_id}/{PREFIX_PARSE}/{parse_id}/"


def key_parse_result(user_id, parse_id):
    return f"{key_parse_prefix(user_id, parse_id)}result.json"


def key_library_prefix(user_id, library_id):
    return f"{user_id}/{PREFIX_LIBRARY}/{library_id}/"


def key_library_revision(user_id, library_id, revision):
    return f"{key_library_prefix(user_id, library_id)}{int(revision)}.json"


class Context:
    """the account of one request."""

    def __init__(self, user_id, user_name, time_ms, zone_min, client_instance_id=""):
        self.user_id = user_id
        self.user_name = user_name
        self.time_ms = time_ms
        self.zone_min = zone_min
        self.client_instance_id = client_instance_id
        self.pk = pk_user(user_id)

    def time_text(self, time_ms):
        return time_text_get(time_ms, self.zone_min) if time_ms else ""


class CodeService:
    """db, bucket: code_store.py or their stand-ins. config: what the
    deployment says (config_gen.service_config_build). role_list_get(claims):
    the roles of a token. user_get(claims): its user (user_identity_util.
    user_resolve). id_make: an id carrying its time (ms_48); id_random_make:
    a random one. runner.start(user_id, action_id): has action_run() called
    for that action, elsewhere and later (the worker lambda, a thread).
    work_dir_make(): a context manager giving a folder that is removed after."""

    def __init__(
        self, db, bucket, config, role_list_get, user_get, id_make, id_random_make, runner,
        work_dir_make=None, time_ms_get=None, git=code_git,
    ):
        self.db = db
        self.bucket = bucket
        self.config = config
        self.limit = config["limit"]
        self.role_list_get = role_list_get
        self.user_get = user_get
        self.id_make = id_make
        self.id_random_make = id_random_make
        self.runner = runner
        self.work_dir_make = work_dir_make or (lambda: tempfile.TemporaryDirectory(prefix="code-"))
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))
        self.git = git
        # what never changes once written, kept by this execution environment
        self._result_cache = {}
        self._file_list_cache = {}

    # ============================================================ a request

    def request(self, method, path, query, body, claims, header_dict=None):
        """one request -> (http status, { code, message?, data? }). nothing
        else ever leaves the service: a refusal and a failure nobody foresaw
        are answered in the same shape."""
        try:
            data = self.request_route(method, path, query, body, claims, header_dict or {})
            return 200, {"code": 0, "data": data}
        except ApiError as error:
            answer = {"code": error.code, "message": str(error.message)}
            if error.data is not None:
                answer["data"] = error.data
            return error.http_status, answer
        except Exception as error:  # a failure of the service itself, not of the request
            traceback.print_exc()
            return HTTP_STATUS_FAILURE, {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}

    def request_route(self, method, path, query, body, claims, header_dict):
        route = ROUTE_DICT.get((method, path))
        if route is None:
            raise ApiError(-3, f"no such route: {method} {path}")
        handler_name, scope = route
        args = query if method == "GET" else body
        if not isinstance(args, dict):
            raise ApiError(-1, "the body must be a json mapping")
        if scope == SCOPE_PUBLIC:
            return getattr(self, handler_name)(args)
        ctx = self.context_build(claims, args, header_dict)
        return getattr(self, handler_name)(ctx, args)

    def context_build(self, claims, args, header_dict):
        """the account of a request. the door has checked the token; here:
        the role the service asks for, then the user of the token: refused
        when disabled, and unless its session passed MFA (the service is used
        with MFA only when its config says so, whatever the account)."""
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise ApiError(-7, "no token")
        try:
            client_instance_id = client_instance_id_read(header_dict)
        except ValueError as error:
            raise ApiError(-1, str(error))
        role_access = self.config.get("roleAccess") or ""
        if role_access and role_access not in self.role_list_get(claims):
            raise ApiError(-8, f"the account does not hold the role {role_access}", {"reason": "roleRequired", "role": role_access})
        user = self.user_get(claims)
        if user.get("status") != STATUS_ACTIVE:
            raise ApiError(-8, "the account is disabled", {"reason": "accountDisabled"})
        refusal = mfa_refusal_get(user, claims, is_required_by_service=bool(self.config.get("isMfaRequired")))
        if refusal is not None:
            code, reason, message = refusal
            raise ApiError(code, message, {"reason": reason})
        zone_min = 0
        if args.get("timeZone") is not None:
            zone_min = time_zone_parse(args["timeZone"])
            if zone_min is None:
                raise ApiError(-1, f'timeZone must be like "+09": {json.dumps(args["timeZone"])}')
        return Context(
            user["user_id"], user.get("name") or user.get("username") or "", self.time_ms_get(), zone_min, client_instance_id
        )

    # ============================================== the service, the account

    def status_get(self, args):
        return {
            "service": SERVICE_NAME,
            "contractVersion": CONTRACT_VERSION,
            "auth": self.config.get("auth") or {},
            "roleAccess": self.config.get("roleAccess") or "",
            "isMfaRequired": bool(self.config.get("isMfaRequired")),
            "limit": dict(self.limit),
            "parserVersion": code_parse.PARSER_VERSION,
            "originHostList": list(self.config["git"]["hostAllowList"]),
            "libraryTypeList": [
                {"id": library_type, "label": LIBRARY_LABEL_BY_TYPE[library_type]} for library_type in LIBRARY_TYPE_LIST
            ],
            "clientInstanceHeader": CLIENT_INSTANCE_HEADER,
        }

    def account_get(self, ctx, args):
        row_list = self.db.query(ctx.pk, "")
        return {"account": self.account_answer(ctx, row_list)}

    def account_answer(self, ctx, row_list):
        count = {SK_REPO: 0, SK_COMMIT: 0, SK_PARSE: 0, SK_LIBRARY: 0}
        size = 0
        for row in row_list:
            for prefix in count:
                if row["sk"].startswith(prefix):
                    count[prefix] += 1
            size += int((row.get("zip") or {}).get("size") or 0) + int(row.get("zipSize") or 0) + int(row.get("resultSize") or 0)
        return {
            "userId": ctx.user_id,
            "userName": ctx.user_name,
            "repoCount": count[SK_REPO],
            "commitCount": count[SK_COMMIT],
            "parseCount": count[SK_PARSE],
            "libraryCount": count[SK_LIBRARY],
            "size": size,
        }

    def overview_get(self, ctx, args):
        """everything of the account at once: what a page opens with, and
        asks again while an action is open."""
        # the actions first: one whose worker is gone is ended there, and its repository freed
        action_list = self.action_row_list(ctx)
        row_list = self.db.query(ctx.pk, "")
        return {
            "account": self.account_answer(ctx, row_list),
            "repoList": [self.repo_answer(ctx, row) for row in row_list if row["sk"].startswith(SK_REPO)],
            "commitList": [self.commit_answer(ctx, row) for row in reversed(row_list) if row["sk"].startswith(SK_COMMIT)],
            "parseList": [self.parse_answer(ctx, row) for row in reversed(row_list) if row["sk"].startswith(SK_PARSE)],
            "libraryList": [self.library_answer(ctx, row) for row in row_list if row["sk"].startswith(SK_LIBRARY)],
            "actionList": [self.action_answer(ctx, row) for row in action_list[:ACTION_LIST_LIMIT_DEFAULT]],
            "actionOpenCount": len([row for row in action_list if row["status"] in ACTION_STATUS_OPEN_LIST]),
        }

    # ========================================================= repositories

    def repo_answer(self, ctx, row):
        zip_info = row.get("zip") or {}
        return {
            "repoId": row["repoId"],
            "name": row.get("name") or "",
            "note": row.get("note") or "",
            "origin": row.get("origin") or {},
            "depth": int(row.get("depth") or 0),
            "status": row.get("status") or "",
            "message": row.get("message") or "",
            "zip": {
                "size": int(zip_info.get("size") or 0),
                "timeFetched": ctx.time_text(zip_info.get("timeFetched")),
            } if zip_info else None,
            "refDefault": row.get("refDefault") or "",
            "headSha": row.get("headSha") or "",
            "refList": row.get("refList") or [],
            "refCount": int(row.get("refCount") or 0),
            "commitRecentList": [
                dict(one, time=time_text_get(one["time"], one.get("timeZoneMin") or 0)) for one in row.get("commitRecentList") or []
            ],
            "isShallow": bool(row.get("isShallow")),
            "actionIdActive": row.get("actionIdActive") or "",
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def repo_row_get(self, ctx, args):
        repo_id = self.id_arg(args, "repoId")
        row = self.db.get(ctx.pk, f"{SK_REPO}{repo_id}")
        if row is None:
            raise ApiError(-3, f"no repository {repo_id}")
        return row

    def repo_list(self, ctx, args):
        return {"repoList": [self.repo_answer(ctx, row) for row in self.db.query(ctx.pk, SK_REPO)]}

    def repo_get(self, ctx, args):
        return {"repo": self.repo_answer(ctx, self.repo_row_get(ctx, args))}

    def repo_add(self, ctx, args):
        """a repository added from its url: the row at once, its zip by an
        action. one repository per url: a second add is told the first, which
        a fetch brings up to date."""
        origin = self.origin_read(args.get("url"))
        depth = self.int_arg(args, "depth", 0, 0, 100000)
        repo_row_list = self.db.query(ctx.pk, SK_REPO)
        for row in repo_row_list:
            if (row.get("origin") or {}).get("url") == origin["url"]:
                raise ApiError(-2, f"{origin['url']} is added already: fetch it to bring it up to date", {"repoId": row["repoId"]})
        self.limit_check(len(repo_row_list), "repoCountMax", "repositories")
        self.action_room_check(ctx)
        repo_id = self.id_make()
        action_id = self.id_make()
        name = self.text_arg(args, "name", NAME_LENGTH_MAX) or f"{origin['owner']}/{origin['name']}"
        repo_row = {
            "pk": ctx.pk, "sk": f"{SK_REPO}{repo_id}", "repoId": repo_id, "name": name,
            "note": self.text_arg(args, "note", NOTE_LENGTH_MAX), "origin": origin, "depth": depth,
            "status": REPO_STATUS_ADDING, "message": "", "actionIdActive": action_id,
            "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        action_row = self.action_row_build(
            ctx, action_id, ACTION_KIND_REPO_ADD, {"url": origin["url"], "depth": depth}, TARGET_KIND_REPO, repo_id, name
        )
        self.db.transact([{"op": "put", "row": repo_row, "cond": [("absent",)]}, {"op": "put", "row": action_row, "cond": [("absent",)]}])
        action_row = self.action_start(ctx, action_row)
        return {"repo": self.repo_answer(ctx, self.db.get(ctx.pk, repo_row["sk"])), "action": self.action_answer(ctx, action_row)}

    def repo_fetch(self, ctx, args):
        """the repository fetched from its url again: a new zip in the place
        of the one it has. the commits taken out of it before stay as they are."""
        repo_row = self.repo_row_get(ctx, args)
        action_row = self.action_begin(
            ctx, ACTION_KIND_REPO_FETCH, {"url": repo_row["origin"]["url"], "depth": int(repo_row.get("depth") or 0)},
            repo_row, repo_row.get("name") or "",
        )
        return {"repo": self.repo_answer(ctx, self.db.get(ctx.pk, repo_row["sk"])), "action": self.action_answer(ctx, action_row)}

    def repo_meta_set(self, ctx, args):
        repo_row = self.repo_row_get(ctx, args)
        patch = self.meta_patch_read(ctx, args)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": repo_row["sk"], "set": patch, "cond": [("exists",)]}])
        return {"repo": self.repo_answer(ctx, self.db.get(ctx.pk, repo_row["sk"]))}

    def repo_delete(self, ctx, args):
        """the row and the zip removed. no commit is asked: a commit keeps
        what it remembers of the repository and needs nothing of it."""
        repo_row = self.repo_row_get(ctx, args)
        self.target_free_check(ctx, repo_row, "repository")
        self.bucket.delete_prefix(key_repo_prefix(ctx.user_id, repo_row["repoId"]))
        self.db.batch_delete([(ctx.pk, repo_row["sk"])])
        return {}

    def repo_url(self, ctx, args):
        repo_row = self.repo_row_get(ctx, args)
        zip_info = repo_row.get("zip") or {}
        if not zip_info.get("zipId"):
            raise ApiError(-2, "the repository has no zip yet")
        key = key_repo_zip(ctx.user_id, repo_row["repoId"], zip_info["zipId"])
        file_name = f"{_file_name_safe(repo_row.get('name') or repo_row['repoId'])}.git.zip"
        return self.url_answer(key, file_name, zip_info.get("size"))

    def origin_read(self, url):
        try:
            origin = self.git.url_parse(url, self.config["git"]["hostAllowList"])
        except GitError as error:
            raise ApiError(-1, str(error))
        return dict(origin, kind=ORIGIN_KIND_GIT_URL)

    # ============================================================== commits

    def commit_answer(self, ctx, row):
        return {
            "commitId": row["commitId"],
            "sha": row["sha"],
            "treeSha": row.get("treeSha") or "",
            "summary": row.get("summary") or "",
            "message": row.get("message") or "",
            "authorName": row.get("authorName") or "",
            "authorEmail": row.get("authorEmail") or "",
            "committerName": row.get("committerName") or "",
            "committerEmail": row.get("committerEmail") or "",
            # when it was made, in the zone of who made it
            "time": time_text_get(row["time"], row.get("timeZoneMin") or 0) if row.get("time") else "",
            "parentShaList": row.get("parentShaList") or [],
            "fileCount": int(row.get("fileCount") or 0),
            "size": int(row.get("size") or 0),
            "zipSize": int(row.get("zipSize") or 0),
            "source": row.get("source") or {},
            "note": row.get("note") or "",
            "timeCreated": ctx.time_text(row.get("timeCreated")),
        }

    def commit_row_get(self, ctx, args, key="commitId"):
        commit_id = self.id_arg(args, key)
        row = self.db.get(ctx.pk, f"{SK_COMMIT}{commit_id}")
        if row is None:
            raise ApiError(-3, f"no commit {commit_id}")
        return row

    def commit_list(self, ctx, args):
        row_list = self.db.query(ctx.pk, SK_COMMIT)
        return {"commitList": [self.commit_answer(ctx, row) for row in reversed(row_list)]}

    def commit_get(self, ctx, args):
        return {"commit": self.commit_answer(ctx, self.commit_row_get(ctx, args))}

    def commit_extract(self, ctx, args):
        """a commit taken out of the zip of a repository, as a zip of its
        files: by an action. ref: a branch, a tag, a sha or nothing (the
        default branch). a sha the account holds already is answered at once."""
        repo_row = self.repo_row_get(ctx, args)
        ref = self.text_arg(args, "ref", REF_LENGTH_MAX)
        if code_git.SHA_REGEX.match(ref):
            row_sha = self.db.get(ctx.pk, f"{SK_SHA}{ref}")
            if row_sha is not None:
                commit_row = self.db.get(ctx.pk, f"{SK_COMMIT}{row_sha['commitId']}")
                if commit_row is not None:
                    return {"commit": self.commit_answer(ctx, commit_row), "action": None, "isExisting": True}
        if not (repo_row.get("zip") or {}).get("zipId"):
            raise ApiError(-2, "the repository has no zip yet: wait for it to be fetched")
        self.limit_check(len(self.db.query(ctx.pk, SK_COMMIT)), "commitCountMax", "commits")
        action_row = self.action_begin(
            ctx, ACTION_KIND_COMMIT_EXTRACT, {"repoId": repo_row["repoId"], "ref": ref}, repo_row,
            f"{repo_row.get('name') or ''} {ref or repo_row.get('refDefault') or ''}".strip(),
        )
        return {"commit": None, "action": self.action_answer(ctx, action_row), "isExisting": False}

    def commit_meta_set(self, ctx, args):
        commit_row = self.commit_row_get(ctx, args)
        patch = self.meta_patch_read(ctx, args, is_name=False)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": commit_row["sk"], "set": patch, "cond": [("exists",)]}])
        return {"commit": self.commit_answer(ctx, self.db.get(ctx.pk, commit_row["sk"]))}

    def commit_delete(self, ctx, args):
        """refused while a parse reads the commit: its entries name files of it."""
        commit_row = self.commit_row_get(ctx, args)
        parse_id_list = [row["parseId"] for row in self.db.query(ctx.pk, SK_PARSE) if row.get("commitId") == commit_row["commitId"]]
        if parse_id_list:
            raise ApiError(-2, f"{len(parse_id_list)} parse(s) read this commit: remove them first", {"parseIdList": parse_id_list})
        for row in self.action_row_list(ctx):
            target = row.get("target") or {}
            if row["status"] in ACTION_STATUS_OPEN_LIST and target.get("kind") == TARGET_KIND_COMMIT and target.get("id") == commit_row["commitId"]:
                raise ApiError(-2, "an action is working on this commit", {"actionId": row["actionId"]})
        self.bucket.delete_prefix(key_commit_prefix(ctx.user_id, commit_row["commitId"]))
        self.db.batch_delete([(ctx.pk, commit_row["sk"]), (ctx.pk, f"{SK_SHA}{commit_row['sha']}")])
        return {}

    def commit_url(self, ctx, args):
        commit_row = self.commit_row_get(ctx, args)
        return self.commit_url_answer(ctx, commit_row)

    def commit_url_answer(self, ctx, commit_row):
        source_name = (commit_row.get("source") or {}).get("repoName") or "commit"
        file_name = f"{_file_name_safe(source_name)}-{commit_row['sha'][:10]}.zip"
        return self.url_answer(key_commit_zip(ctx.user_id, commit_row["commitId"]), file_name, commit_row.get("zipSize"))

    def commit_file_list(self, ctx, args):
        """the files of a commit, one folder at a time: the folders and files
        directly below path ('' for the top)."""
        commit_row = self.commit_row_get(ctx, args)
        path = (self.text_arg(args, "path", 2000) or "").strip("/")
        file_list = self.file_list_get(ctx, commit_row["commitId"])
        prefix = f"{path}/" if path else ""
        dir_dict = {}
        item_list = []
        for one in file_list:
            if not one["path"].startswith(prefix):
                continue
            rest = one["path"][len(prefix):]
            if "/" in rest:
                name = rest.split("/", 1)[0]
                folder = dir_dict.setdefault(name, {"name": name, "kind": "dir", "size": 0, "fileCount": 0})
                folder["size"] += one["size"]
                folder["fileCount"] += 1
            else:
                item_list.append({"name": rest, "kind": one["kind"], "size": one["size"]})
        if path and not dir_dict and not item_list:
            raise ApiError(-3, f"the commit has no folder {path}")
        return {
            "commitId": commit_row["commitId"],
            "path": path,
            "itemList": [dir_dict[name] for name in sorted(dir_dict)] + sorted(item_list, key=lambda one: one["name"]),
        }

    def file_list_get(self, ctx, commit_id):
        key = key_commit_file_list(ctx.user_id, commit_id)
        if key not in self._file_list_cache:
            data = self.bucket.get(key)
            if data is None:
                raise ApiError(-3, "the list of the files of the commit is gone")
            _cache_put(self._file_list_cache, key, json.loads(data.decode("utf-8")), 4)
        return self._file_list_cache[key]

    # =============================================================== parses

    def parse_answer(self, ctx, row):
        return {
            "parseId": row["parseId"],
            "commitId": row["commitId"],
            "commitSha": row.get("commitSha") or "",
            "parserVersion": int(row.get("parserVersion") or 0),
            "countByKind": row.get("countByKind") or {},
            "problemCount": int(row.get("problemCount") or 0),
            "resultSize": int(row.get("resultSize") or 0),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
        }

    def parse_row_get(self, ctx, args, key="parseId"):
        parse_id = self.id_arg(args, key)
        row = self.db.get(ctx.pk, f"{SK_PARSE}{parse_id}")
        if row is None:
            raise ApiError(-3, f"no parse {parse_id}")
        return row

    def parse_list(self, ctx, args):
        commit_id = self.id_arg(args, "commitId") if args.get("commitId") else ""
        row_list = [row for row in self.db.query(ctx.pk, SK_PARSE) if not commit_id or row.get("commitId") == commit_id]
        return {"parseList": [self.parse_answer(ctx, row) for row in reversed(row_list)]}

    def parse_get(self, ctx, args):
        row = self.parse_row_get(ctx, args)
        result = self.result_get(ctx, row["parseId"])
        return {"parse": self.parse_answer(ctx, row), "problemList": result["problemList"]}

    def parse_run(self, ctx, args):
        """a commit read by the parser: by an action. each run is a parse of
        its own, kept as it was made: a commit parsed again (by a newer
        parser) has two."""
        commit_row = self.commit_row_get(ctx, args)
        self.limit_check(len(self.db.query(ctx.pk, SK_PARSE)), "parseCountMax", "parses")
        action_row = self.action_begin(
            ctx, ACTION_KIND_COMMIT_PARSE, {"commitId": commit_row["commitId"]}, None, commit_row["sha"][:10],
            target_kind=TARGET_KIND_COMMIT, target_id=commit_row["commitId"],
        )
        return {"action": self.action_answer(ctx, action_row)}

    def parse_delete(self, ctx, args):
        """refused while a library imports the parse."""
        row = self.parse_row_get(ctx, args)
        library_id_list = [
            library["libraryId"] for library in self.db.query(ctx.pk, SK_LIBRARY)
            if any(one.get("parseId") == row["parseId"] for one in library.get("importList") or [])
        ]
        if library_id_list:
            raise ApiError(
                -2, f"{len(library_id_list)} library(ies) import this parse: take it out of them first", {"libraryIdList": library_id_list}
            )
        self.bucket.delete_prefix(key_parse_prefix(ctx.user_id, row["parseId"]))
        self.db.batch_delete([(ctx.pk, row["sk"])])
        return {}

    def parse_entry_list(self, ctx, args):
        """the entries of a parse, of one kind or all. a listing leaves out
        the declarations as read (data.declared) unless isDeclaredIncluded."""
        row = self.parse_row_get(ctx, args)
        kind = self.text_arg(args, "kind", 40)
        if kind and kind not in code_parse.KIND_LIST:
            raise ApiError(-1, f"kind is one of {', '.join(code_parse.KIND_LIST)}")
        is_declared = _bool_arg(args.get("isDeclaredIncluded"))
        entry_list = [
            entry if is_declared else _entry_brief(entry)
            for entry in self.result_get(ctx, row["parseId"])["entryList"] if not kind or entry["kind"] == kind
        ]
        return {"parseId": row["parseId"], "kind": kind, "entryList": entry_list}

    def result_get(self, ctx, parse_id):
        """the result of a parse: never rewritten, so kept once read."""
        key = key_parse_result(ctx.user_id, parse_id)
        if key not in self._result_cache:
            data = self.bucket.get(key)
            if data is None:
                raise ApiError(-3, f"the result of the parse {parse_id} is gone")
            _cache_put(self._result_cache, key, json.loads(data.decode("utf-8")), 6)
        return self._result_cache[key]

    # ============================================================ libraries

    def library_answer(self, ctx, row):
        return {
            "libraryId": row["libraryId"],
            "name": row.get("name") or "",
            "note": row.get("note") or "",
            "libraryType": row["libraryType"],
            "resolveMode": row.get("resolveMode") or RESOLVE_MODE_NAME,
            "importList": row.get("importList") or [],
            "revision": int(row.get("revision") or 0),
            "entryCount": int(row.get("entryCount") or 0),
            "overrideCount": int(row.get("overrideCount") or 0),
            "isExposed": bool(row.get("isExposed")),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def library_row_get(self, ctx, args):
        library_id = self.id_arg(args, "libraryId")
        row = self.db.get(ctx.pk, f"{SK_LIBRARY}{library_id}")
        if row is None:
            raise ApiError(-3, f"no library {library_id}")
        return row

    def library_list(self, ctx, args):
        return {"libraryList": [self.library_answer(ctx, row) for row in self.db.query(ctx.pk, SK_LIBRARY)]}

    def library_get(self, ctx, args):
        """a library with what it holds: the entries of its revision now, or
        of an earlier one (every revision is kept as it was resolved)."""
        row = self.library_row_get(ctx, args)
        return self.library_content_answer(ctx, row, args)

    def library_content_answer(self, ctx, row, args):
        revision = self.int_arg(args, "revision", int(row.get("revision") or 0), 0, 10 ** 9)
        content = {"entryList": [], "overrideList": [], "importList": []}
        if revision > 0:
            data = self.bucket.get(key_library_revision(ctx.user_id, row["libraryId"], revision))
            if data is None:
                raise ApiError(-3, f"the library has no revision {revision}")
            content = json.loads(data.decode("utf-8"))
        is_declared = _bool_arg(args.get("isDeclaredIncluded"))
        return {
            "library": self.library_answer(ctx, row),
            "revision": revision,
            "importList": content.get("importList") or [],
            "entryList": [entry if is_declared else _entry_brief(entry) for entry in content.get("entryList") or []],
            "overrideList": content.get("overrideList") or [],
        }

    def library_create(self, ctx, args):
        """an empty library of one type, made at once: its name is the next
        free one unless given."""
        library_type = args.get("libraryType")
        if library_type not in LIBRARY_TYPE_LIST:
            raise ApiError(-1, f"libraryType is one of {', '.join(LIBRARY_TYPE_LIST)}")
        row_list = self.db.query(ctx.pk, SK_LIBRARY)
        self.limit_check(len(row_list), "libraryCountMax", "libraries")
        name = self.text_arg(args, "name", NAME_LENGTH_MAX) or _name_next(
            LIBRARY_LABEL_BY_TYPE[library_type], [row.get("name") for row in row_list]
        )
        library_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": f"{SK_LIBRARY}{library_id}", "libraryId": library_id, "name": name,
            "note": self.text_arg(args, "note", NOTE_LENGTH_MAX), "libraryType": library_type,
            "resolveMode": RESOLVE_MODE_NAME, "importList": [], "revision": 0, "entryCount": 0, "overrideCount": 0,
            "isExposed": False, "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        return {"library": self.library_answer(ctx, row)}

    def library_meta_set(self, ctx, args):
        row = self.library_row_get(ctx, args)
        patch = self.meta_patch_read(ctx, args)
        if args.get("isExposed") is not None:
            patch["isExposed"] = _bool_arg(args["isExposed"])
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": patch, "cond": [("exists",)]}])
        return {"library": self.library_answer(ctx, self.db.get(ctx.pk, row["sk"]))}

    def library_import_set(self, ctx, args):
        """the imports of a library, in their order: the library is resolved
        anew and becomes its next revision, kept as resolved. revisionBase:
        the revision the caller changed; another one meanwhile is -2."""
        row = self.library_row_get(ctx, args)
        import_list = self.import_list_read(ctx, args.get("importList"))
        revision = int(row.get("revision") or 0)
        if args.get("revisionBase") is not None and self.int_arg(args, "revisionBase", 0, 0, 10 ** 9) != revision:
            raise ApiError(-2, "the library was changed meanwhile: read it again", {"revision": revision})
        content = self.library_resolve(ctx, row["libraryType"], import_list)
        revision_next = revision + 1
        self.bucket.put(
            key_library_revision(ctx.user_id, row["libraryId"], revision_next), _json_bytes(content), CONTENT_TYPE_JSON
        )
        try:
            self.db.transact([{
                "op": "update", "pk": ctx.pk, "sk": row["sk"],
                "set": {
                    "importList": import_list, "revision": revision_next, "entryCount": len(content["entryList"]),
                    "overrideCount": len(content["overrideList"]), "timeUpdated": ctx.time_ms,
                },
                "cond": [("eq", "revision", revision)],
            }])
        except DbConflict:
            raise ApiError(-2, "the library was changed meanwhile: read it again")
        return self.library_content_answer(ctx, self.db.get(ctx.pk, row["sk"]), {})

    def library_delete(self, ctx, args):
        row = self.library_row_get(ctx, args)
        self.bucket.delete_prefix(key_library_prefix(ctx.user_id, row["libraryId"]))
        self.db.batch_delete([(ctx.pk, row["sk"])])
        return {}

    def import_list_read(self, ctx, value):
        """importList as a request gives it -> as a row keeps it: each import
        names a parse of the account, and optionally what of it is taken (the
        owners named, the names named)."""
        if not isinstance(value, list):
            raise ApiError(-1, "importList is a list")
        self.limit_check(len(value) - 1, "libraryImportCountMax", "imports of one library")
        import_list = []
        for index, one in enumerate(value):
            if not isinstance(one, dict):
                raise ApiError(-1, f"import {index} is not a mapping")
            parse_row = self.parse_row_get(ctx, one)
            item = {"parseId": parse_row["parseId"]}
            for key in ("ownerNameList", "nameList"):
                if one.get(key) is None:
                    continue
                name_list = one[key]
                if not isinstance(name_list, list) or len(name_list) > FILTER_NAME_COUNT_MAX or any(
                    not isinstance(name, str) or not name or len(name) > NAME_LENGTH_MAX for name in name_list
                ):
                    raise ApiError(-1, f"import {index}: {key} is a list of names")
                item[key] = list(dict.fromkeys(name_list))
            import_list.append(item)
        return import_list

    def library_resolve(self, ctx, library_type, import_list):
        """the entries a library holds: its imports read in their order, an
        entry of a later import taking the place of one of the same name
        (the mode "name"). every entry says which parse and which commit it
        is of, so what was resolved is named exactly, whatever the names."""
        entry_by_name = {}
        override_list = []
        import_answer_list = []
        for index, item in enumerate(import_list):
            parse_row = self.db.get(ctx.pk, f"{SK_PARSE}{item['parseId']}")
            if parse_row is None:
                raise ApiError(-3, f"no parse {item['parseId']}")
            result = self.result_get(ctx, item["parseId"])
            owner_name_set = set(item["ownerNameList"]) if "ownerNameList" in item else None
            name_set = set(item["nameList"]) if "nameList" in item else None
            count = 0
            for entry in result["entryList"]:
                if entry["kind"] != library_type:
                    continue
                if owner_name_set is not None and (entry.get("owner") or {}).get("name") not in owner_name_set:
                    continue
                if name_set is not None and entry["name"] not in name_set:
                    continue
                count += 1
                before = entry_by_name.get(entry["name"])
                if before is not None:
                    override_list.append({
                        "name": entry["name"], "importIndex": index, "parseId": item["parseId"],
                        "importIndexBefore": before["importIndex"], "parseIdBefore": before["parseId"],
                    })
                entry_by_name[entry["name"]] = dict(
                    entry, parseId=item["parseId"], commitId=parse_row["commitId"], commitSha=parse_row.get("commitSha") or "",
                    importIndex=index,
                )
            import_answer_list.append(dict(
                item, commitId=parse_row["commitId"], commitSha=parse_row.get("commitSha") or "",
                parserVersion=int(parse_row.get("parserVersion") or 0), entryCount=count,
            ))
        return {
            "libraryType": library_type,
            "resolveMode": RESOLVE_MODE_NAME,
            "importList": import_answer_list,
            "entryList": [entry_by_name[name] for name in sorted(entry_by_name)],
            "overrideList": override_list,
        }

    # ============================================== exposed for deployment
    #
    # what a deployment reads: the libraries marked as exposed, what one
    # holds at a revision, and the files of the commits its entries are of.

    def expose_library_list(self, ctx, args):
        row_list = [row for row in self.db.query(ctx.pk, SK_LIBRARY) if row.get("isExposed")]
        return {"libraryList": [self.library_answer(ctx, row) for row in row_list]}

    def expose_library_row_get(self, ctx, args):
        row = self.library_row_get(ctx, args)
        if not row.get("isExposed"):
            raise ApiError(-3, f"no exposed library {row['libraryId']}")
        return row

    def expose_library_get(self, ctx, args):
        return self.library_content_answer(ctx, self.expose_library_row_get(ctx, args), dict(args, isDeclaredIncluded=True))

    def expose_commit_url(self, ctx, args):
        """where the files of a commit are fetched from: a commit an entry of
        the exposed library (at that revision) is of."""
        row = self.expose_library_row_get(ctx, args)
        content = self.library_content_answer(ctx, row, args)
        commit_id = self.id_arg(args, "commitId")
        if commit_id not in [one.get("commitId") for one in content["importList"]]:
            raise ApiError(-3, f"the library imports nothing of the commit {commit_id}")
        return self.commit_url_answer(ctx, self.commit_row_get(ctx, args))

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

    def action_list(self, ctx, args):
        limit = self.int_arg(args, "limit", ACTION_LIST_LIMIT_DEFAULT, 1, 200)
        row_list = self.action_row_list(ctx)
        return {"actionList": [self.action_answer(ctx, row) for row in row_list[:limit]], "actionCount": len(row_list)}

    def action_get(self, ctx, args):
        action_id = self.id_arg(args, "actionId")
        row = self.db.get(pk_action(ctx.user_id), sk_action(action_id))
        if row is None:
            raise ApiError(-3, f"no action {action_id}")
        return {"action": self.action_answer(ctx, self.action_stale_end(ctx, row))}

    def action_clear(self, ctx, args):
        """the actions that ended, removed with their logs: what they made
        stays. an open one is kept."""
        key_list = [(row["pk"], row["sk"]) for row in self.action_row_list(ctx) if row["status"] not in ACTION_STATUS_OPEN_LIST]
        self.db.batch_delete(key_list)
        return {"removedCount": len(key_list)}

    def action_row_build(self, ctx, action_id, kind, param, target_kind, target_id, label):
        return {
            "pk": pk_action(ctx.user_id), "sk": sk_action(action_id), "actionId": action_id, "kind": kind,
            "status": ACTION_STATUS_QUEUED, "label": label[:NAME_LENGTH_MAX], "param": param,
            "target": {"kind": target_kind, "id": target_id}, "result": {}, "message": "", "logList": [],
            "actor": actor_build(ctx.user_id, ctx.client_instance_id), "timeCreated": ctx.time_ms,
        }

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

    def action_begin(self, ctx, kind, param, repo_row, label, target_kind=TARGET_KIND_REPO, target_id=None):
        """an action made and started. repo_row: the repository it works on,
        which then does nothing else until it ends (one zip, one worker)."""
        self.action_room_check(ctx)
        action_id = self.id_make()
        if repo_row is not None:
            self.target_free_check(ctx, repo_row, "repository")
            target_id = repo_row["repoId"]
        action_row = self.action_row_build(ctx, action_id, kind, param, target_kind, target_id, label)
        write_list = [{"op": "put", "row": action_row, "cond": [("absent",)]}]
        if repo_row is not None:
            write_list.append({
                "op": "update", "pk": ctx.pk, "sk": repo_row["sk"],
                "set": {"actionIdActive": action_id, "timeUpdated": ctx.time_ms},
                "cond": [("exists",), ("eq", "actionIdActive", repo_row.get("actionIdActive") or "")],
            })
        try:
            self.db.transact(write_list)
        except DbConflict:
            raise ApiError(-2, "the repository is busy with another action")
        return self.action_start(ctx, action_row)

    def action_start(self, ctx, action_row):
        """the worker told of the action. when it cannot be told, the action
        ends as failed and its target is free again."""
        try:
            self.runner.start(ctx.user_id, action_row["actionId"])
        except Exception as error:
            traceback.print_exc()
            return self.action_end(
                ctx.user_id, action_row, ACTION_STATUS_FAILED, {}, f"the action could not be started: {type(error).__name__}"
            )
        return action_row

    def target_free_check(self, ctx, repo_row, label):
        """refuses when an action is at work on the row. an action that is no
        longer open (its worker died) does not hold it."""
        action_id = repo_row.get("actionIdActive") or ""
        if not action_id:
            return
        action_row = self.db.get(pk_action(ctx.user_id), sk_action(action_id))
        if action_row is not None:
            action_row = self.action_stale_end(ctx, action_row)
        if action_row is not None and action_row["status"] in ACTION_STATUS_OPEN_LIST:
            raise ApiError(-2, f"the {label} is busy with an action", {"actionId": action_id})
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": repo_row["sk"], "set": {"actionIdActive": ""}, "cond": [("exists",)]}])
        repo_row["actionIdActive"] = ""

    def action_stale_end(self, ctx, row):
        if row["status"] not in ACTION_STATUS_OPEN_LIST:
            return row
        age_ms = self.time_ms_get() - int(row.get("timeStarted") or row["timeCreated"])
        if age_ms <= int(self.config["actionTimeoutSec"]) * 1000:
            return row
        return self.action_end(ctx.user_id, row, ACTION_STATUS_FAILED, {}, "the action did not end in time: its worker is gone")

    def action_end(self, user_id, action_row, status, result, message=""):
        """an action ended, and what it worked on free again."""
        time_now = self.time_ms_get()
        patch = {"status": status, "result": result, "message": message[:MESSAGE_LENGTH_MAX], "timeEnded": time_now}
        if action_row.get("logList") is not None:
            patch["logList"] = action_row["logList"]
        self.db.transact([{"op": "update", "pk": action_row["pk"], "sk": action_row["sk"], "set": patch, "cond": [("exists",)]}])
        action_row.update(patch)
        target = action_row.get("target") or {}
        if target.get("kind") == TARGET_KIND_REPO and target.get("id"):
            repo_sk = f"{SK_REPO}{target['id']}"
            repo_patch = {"actionIdActive": "", "timeUpdated": time_now}
            repo_row = self.db.get(pk_user(user_id), repo_sk)
            # a repository that never got a zip says why
            if repo_row is not None and repo_row.get("status") == REPO_STATUS_ADDING:
                repo_patch["status"] = REPO_STATUS_FAILED
                repo_patch["message"] = message[:MESSAGE_LENGTH_MAX]
            try:
                self.db.transact([{
                    "op": "update", "pk": pk_user(user_id), "sk": repo_sk, "set": repo_patch,
                    "cond": [("exists",), ("eq", "actionIdActive", action_row["actionId"])],
                }])
            except DbConflict:
                pass  # removed, or held by another action since
        return action_row

    # ============================================================ the worker

    def action_run(self, user_id, action_id):
        """one action carried out: what the worker is started for. returns
        the action row as it ended, or None when it was not this call's to
        run (taken already, or gone)."""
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
                result = getattr(self, ACTION_RUN_DICT[action_row["kind"]])(run)
            return self.action_end(user_id, action_row, ACTION_STATUS_DONE, result)
        except (GitError, ActionRefusal) as error:
            run.log(f"refused: {error}", is_write=False)
            return self.action_end(user_id, action_row, ACTION_STATUS_FAILED, {}, str(error))
        except Exception as error:  # a failure of the service itself
            traceback.print_exc()
            run.log(f"failed: {type(error).__name__}", is_write=False)
            return self.action_end(user_id, action_row, ACTION_STATUS_FAILED, {}, f"the action failed: {type(error).__name__}: {error}")

    def repo_fetch_run(self, run):
        """repoAdd, repoFetch: the repository cloned from its url, zipped,
        and the zip put in the place of the one before."""
        user_id = run.user_id
        repo_sk = f"{SK_REPO}{run.target_id}"
        repo_row = self.db.get(pk_user(user_id), repo_sk)
        if repo_row is None:
            raise ActionRefusal("the repository was removed meanwhile")
        url = repo_row["origin"]["url"]
        dir_repo = os.path.join(run.dir_work, "repo")
        path_zip = os.path.join(run.dir_work, "repo.zip")
        run.log(f"fetching {url}" + (f" (the last {repo_row['depth']} commits of each branch)" if repo_row.get("depth") else ""))
        self.git.repo_clone(self.clone_source_get(repo_row), dir_repo, int(repo_row.get("depth") or 0) or None)
        summary = self.git.repo_summary(dir_repo)
        run.log(f"fetched: {summary['refCount']} branches and tags, {summary['refDefault'] or 'no default branch'} at {summary['headSha'][:10]}")
        size = self.git.repo_zip(dir_repo, path_zip)
        if size > int(self.limit["repoSizeMax"]):
            raise ActionRefusal(f"the zip of the repository is {_size_text(size)}, more than a repository may take ({_size_text(self.limit['repoSizeMax'])})")
        zip_id = self.id_random_make()
        self.bucket.file_put(key_repo_zip(user_id, run.target_id, zip_id), path_zip, CONTENT_TYPE_ZIP)
        time_now = self.time_ms_get()
        zip_before = (repo_row.get("zip") or {}).get("zipId")
        patch = dict(
            summary, status=REPO_STATUS_READY, message="", timeUpdated=time_now,
            zip={"zipId": zip_id, "size": size, "timeFetched": time_now},
        )
        try:
            self.db.transact([{"op": "update", "pk": pk_user(user_id), "sk": repo_sk, "set": patch, "cond": [("exists",)]}])
        except DbConflict:
            self.bucket.delete([key_repo_zip(user_id, run.target_id, zip_id)])
            raise ActionRefusal("the repository was removed meanwhile")
        if zip_before:
            self.bucket.delete([key_repo_zip(user_id, run.target_id, zip_before)])
        run.log(f"the zip of the repository is kept: {_size_text(size)}")
        return {"repoId": run.target_id, "headSha": summary["headSha"], "refDefault": summary["refDefault"], "size": size}

    def clone_source_get(self, repo_row):
        """where a repository is cloned from: its url. a deployment made for
        tests names folders of its own machine for urls (git.sourceByUrl)."""
        url = repo_row["origin"]["url"]
        return (self.config["git"].get("sourceByUrl") or {}).get(url, url)

    def commit_extract_run(self, run):
        """commitExtract: the zip of the repository read, the commit of the
        ref found, its files written as one zip with their list."""
        user_id = run.user_id
        pk = pk_user(user_id)
        repo_row = self.db.get(pk, f"{SK_REPO}{run.target_id}")
        zip_info = (repo_row or {}).get("zip") or {}
        if not zip_info.get("zipId"):
            raise ActionRefusal("the repository has no zip")
        dir_repo = os.path.join(run.dir_work, "repo")
        path_repo_zip = os.path.join(run.dir_work, "repo.zip")
        path_tree_zip = os.path.join(run.dir_work, "tree.zip")
        self.bucket.file_get(key_repo_zip(user_id, run.target_id, zip_info["zipId"]), path_repo_zip)
        self.git.repo_unzip(path_repo_zip, dir_repo)
        os.remove(path_repo_zip)
        ref = run.param.get("ref") or ""
        sha = self.git.commit_resolve(dir_repo, ref)
        run.log(f"{ref or repo_row.get('refDefault') or 'the default branch'} is the commit {sha[:10]}")
        row_sha = self.db.get(pk, f"{SK_SHA}{sha}")
        if row_sha is not None:
            run.log("the account holds this commit already")
            return {"commitId": row_sha["commitId"], "sha": sha, "isExisting": True}
        info = self.git.commit_read(dir_repo, sha)
        tree = self.git.commit_tree_zip(dir_repo, sha, path_tree_zip)
        zip_size = os.path.getsize(path_tree_zip)
        if tree["fileCount"] > int(self.limit["commitFileCountMax"]):
            raise ActionRefusal(f"the commit has {tree['fileCount']} files, more than a commit may ({self.limit['commitFileCountMax']})")
        if tree["size"] > int(self.limit["commitSizeMax"]):
            raise ActionRefusal(f"the files of the commit are {_size_text(tree['size'])}, more than a commit may ({_size_text(self.limit['commitSizeMax'])})")
        commit_id = self.id_make()
        self.bucket.file_put(key_commit_zip(user_id, commit_id), path_tree_zip, CONTENT_TYPE_ZIP)
        self.bucket.put(key_commit_file_list(user_id, commit_id), _json_bytes(tree["fileList"]), CONTENT_TYPE_JSON)
        time_now = self.time_ms_get()
        commit_row = dict(
            info, pk=pk, sk=f"{SK_COMMIT}{commit_id}", commitId=commit_id, fileCount=tree["fileCount"], size=tree["size"],
            zipSize=zip_size, note="", timeCreated=time_now,
            # where it came from: remembered, not depended on
            source={
                "repoId": run.target_id, "repoName": repo_row.get("name") or "", "url": repo_row["origin"]["url"],
                "ref": ref or repo_row.get("refDefault") or "", "timeFetched": time_text_get(zip_info.get("timeFetched") or time_now, 0),
            },
        )
        try:
            self.db.transact([
                {"op": "put", "row": commit_row, "cond": [("absent",)]},
                {"op": "put", "row": {"pk": pk, "sk": f"{SK_SHA}{sha}", "commitId": commit_id}, "cond": [("absent",)]},
            ])
        except DbConflict:
            # another action took the same commit out meanwhile: that one is the commit
            self.bucket.delete_prefix(key_commit_prefix(user_id, commit_id))
            row_sha = self.db.get(pk, f"{SK_SHA}{sha}")
            if row_sha is None:
                raise
            return {"commitId": row_sha["commitId"], "sha": sha, "isExisting": True}
        run.log(f"the commit is kept: {tree['fileCount']} file(s), {_size_text(tree['size'])}, {_size_text(zip_size)} zipped")
        return {"commitId": commit_id, "sha": sha, "isExisting": False}

    def commit_parse_run(self, run):
        """commitParse: the zip of the commit read by the parser, its result
        kept as the parse."""
        user_id = run.user_id
        pk = pk_user(user_id)
        commit_row = self.db.get(pk, f"{SK_COMMIT}{run.target_id}")
        if commit_row is None:
            raise ActionRefusal("the commit was removed meanwhile")
        path_tree_zip = os.path.join(run.dir_work, "tree.zip")
        self.bucket.file_get(key_commit_zip(user_id, run.target_id), path_tree_zip)
        tree = code_parse.ZipTree(path_tree_zip)
        try:
            result = code_parse.commit_parse(tree)
        finally:
            tree.close()
        parse_id = self.id_make()
        result.update({"parseId": parse_id, "commitId": run.target_id, "commitSha": commit_row["sha"]})
        data = _json_bytes(result)
        self.bucket.put(key_parse_result(user_id, parse_id), data, CONTENT_TYPE_JSON)
        summary = result["summary"]
        parse_row = {
            "pk": pk, "sk": f"{SK_PARSE}{parse_id}", "parseId": parse_id, "commitId": run.target_id,
            "commitSha": commit_row["sha"], "parserVersion": result["parserVersion"], "countByKind": summary["countByKind"],
            "problemCount": summary["problemCount"], "resultSize": len(data), "timeCreated": self.time_ms_get(),
        }
        self.db.transact([
            {"op": "put", "row": parse_row, "cond": [("absent",)]},
            # the commit still there: a parse never stands without the commit it read
            {"op": "update", "pk": pk, "sk": commit_row["sk"], "set": {"timeParsed": parse_row["timeCreated"]}, "cond": [("exists",)]},
        ])
        problem_text = f"; {summary['problemCount']} manifest(s) could not be read" if summary["problemCount"] else ""
        run.log(f"parsed by parser {result['parserVersion']}: {code_parse.count_text_get(summary['countByKind'])}{problem_text}")
        return {"parseId": parse_id, "countByKind": summary["countByKind"], "problemCount": summary["problemCount"]}

    # ========================================================= small pieces

    def url_answer(self, key, file_name, size):
        expire_sec = int(self.config["urlExpireSec"])
        return {"url": self.bucket.url_download(key, expire_sec, file_name), "fileName": file_name, "size": int(size or 0), "expireSec": expire_sec}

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
    """one action while the worker carries it out: who, on what, its work
    folder, and its log (kept in its row, so a page reads it while it runs)."""

    def __init__(self, service, user_id, action_row):
        self.service = service
        self.user_id = user_id
        self.action_row = action_row
        self.param = action_row.get("param") or {}
        self.target_id = (action_row.get("target") or {}).get("id")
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


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _bool_arg(value):
    return value is True or (isinstance(value, str) and value.lower() in ("true", "1"))


def _cache_put(cache, key, value, count_max):
    while len(cache) >= count_max:
        cache.pop(next(iter(cache)))
    cache[key] = value


def _entry_brief(entry):
    """an entry as a listing shows it: without the declaration as read."""
    data = entry.get("data") or {}
    if "declared" not in data:
        return entry
    return dict(entry, data={key: value for key, value in data.items() if key != "declared"})


def _name_next(base, name_used_list):
    """base, base 2, base 3, ...: the first no row of the account has."""
    name_used_set = set(name_used_list)
    index = 1
    while True:
        name = base if index == 1 else f"{base} {index}"
        if name not in name_used_set:
            return name
        index += 1


def _size_text(size):
    """1536 -> "1.5 KB": a size as a person reads it."""
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" or value >= 10 else f"{value:.1f} {unit}"
        value /= 1024


def _file_name_safe(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "file"
