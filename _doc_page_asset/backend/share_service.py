# the share service: every route of the share contract (../doc/share-contract.md),
# over a bucket and a cloudfront it is handed (share_s3.Bucket,
# share_cloudfront.CloudFront, or their in-memory stand-ins in the local
# test). no boto3 here. the design is in ../doc_page_asset_impl.md.
#
# START READING HERE: ShareService.request(), what one request goes through.
#
#   request(method, path, query, body, claims)
#     -> the route                    ROUTE_DICT; none: -3
#     -> GET /status                  answered without an account
#     -> the account                  context_build(): the group the service asks for,
#                                     then the user of the token (user table, its profile
#                                     row read for this request): disabled -8; an account
#                                     that must use MFA, without a session that passed it,
#                                     -8 / -7 (user_identity_util.mfa_refusal_get)
#     -> the share                    record/{userId}/{shareId}.json: a share is reached
#                                     through the user id of the token only, so a share of
#                                     another account is "not found" (-3)
#     -> the route                    reads and writes the record, the files of the share
#                                     (share/{shareId}/...), and its distribution
#
# the states (../doc/share-contract.md#the-routes):
#
#   uploading --publish--> deploying --(cloudfront: deployed)--> ready
#       |                      |                                  |
#       |                      +-------------revoke---------------+--> revoking --(deployed, off: deleted)--> revoked
#       +--revoke (no distribution)----------------------------------------------------------------------> revoked
#   a step of aws that fails: failed (message says which); revoke cleans it up as any other state
#
# nothing runs between two requests: share/get and share/list take the next
# step of a share that is deploying or revoking (record_refresh). no call here
# waits for cloudfront.
#
# every answer is one json object { code, message, data }: code an integer (0
# done, negative a failure), message a text, data what the route answers;
# message and data may be left out, and no other key stands beside them.
# request() is the only place an answer is made.

import json
import re
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from link_service import link_status_build
from share_cloudfront import CODE_NO_SUCH_DISTRIBUTION, STATUS_DEPLOYED, CloudFrontError, distribution_config_build
from time_text_util import time_text_get, time_zone_parse
from user_identity_util import mfa_refusal_get

SERVICE_NAME = "asset-share"
CONTRACT_VERSION = 1

HTTP_STATUS_BY_CODE = {0: 200, -1: 400, -3: 404, -7: 401, -8: 403, -10: 413}
# a failure of the service itself (not of the request): this code, http 500
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500

STATUS_ACTIVE = "active"

STATE_UPLOADING = "uploading"
STATE_DEPLOYING = "deploying"
STATE_READY = "ready"
STATE_REVOKING = "revoking"
STATE_REVOKED = "revoked"
STATE_FAILED = "failed"

# the paths a share may hold, and the type each is served with
# (../doc/share-contract.md#the-routes, "Paths of the files")
NAME_PATTERN = "[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
PATH_RULE_LIST = [
    (re.compile(r"^share\.json$"), "application/json"),
    (re.compile("^cipher/" + NAME_PATTERN + r"\.js$"), "text/plain; charset=utf-8"),
    (re.compile("^data/" + NAME_PATTERN + "$"), "application/octet-stream"),
]
PATH_LENGTH_MAX = 200
TITLE_LENGTH_MAX = 200

KEY_TEMPLATE = "template/index.html"
PATH_INDEX = "index.html"
INVALIDATION_PATH_LIST = ["/*"]

# how many records and distributions are read at once (share/list)
PARALLEL_MAX = 8

SCOPE_PUBLIC = "public"
SCOPE_ACCOUNT = "account"

ROUTE_DICT = {
    ("GET", "/status"): ("status_get", SCOPE_PUBLIC),
    ("GET", "/account"): ("account_get", SCOPE_ACCOUNT),
    ("GET", "/share/list"): ("share_list", SCOPE_ACCOUNT),
    ("GET", "/share/get"): ("share_get", SCOPE_ACCOUNT),
    ("POST", "/share/create"): ("share_create", SCOPE_ACCOUNT),
    ("POST", "/share/upload"): ("share_upload", SCOPE_ACCOUNT),
    ("POST", "/share/publish"): ("share_publish", SCOPE_ACCOUNT),
    ("POST", "/share/revoke"): ("share_revoke", SCOPE_ACCOUNT),
    ("POST", "/share/remove"): ("share_remove", SCOPE_ACCOUNT),
}

SHARE_KEY_LIST = [
    "shareId", "title", "state", "url", "domain", "distributionId", "fileCount", "size",
    "timeCreated", "timePublished", "timeRevoked", "message",
]


class ApiError(Exception):
    """an answer that is not "done": a code of the contract, a message, and
    data when the code has some (-8: reason, -10: limit, a failed step: share)."""

    def __init__(self, code, message, data=None, http_status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
        self.http_status = http_status or HTTP_STATUS_BY_CODE.get(code, HTTP_STATUS_FAILURE)


# ------------------------------------------------------------------- the keys
#
# the bucket: ../doc_page_asset_impl.md#the-bucket


def key_record(user_id, share_id):
    return f"record/{user_id}/{share_id}.json"


def prefix_record(user_id):
    return f"record/{user_id}/"


def prefix_share(share_id):
    return f"share/{share_id}/"


def key_file(share_id, path):
    return f"share/{share_id}/{path}"


def content_type_get(path):
    """the type a path of a share is served with; None for a path out of the grammar."""
    if not isinstance(path, str) or len(path) > PATH_LENGTH_MAX:
        return None
    for regex, content_type in PATH_RULE_LIST:
        if regex.match(path):
            return content_type
    return None


# ------------------------------------------------------------------ arguments


def arg_text(args, name, length_max):
    value = args.get(name)
    if value is None:
        raise ApiError(-1, f"{name} is required")
    if not isinstance(value, str):
        raise ApiError(-1, f"{name} must be a text")
    if len(value) > length_max:
        raise ApiError(-1, f"{name} is longer than {length_max} characters")
    return value


def arg_share_id(args):
    value = args.get("shareId")
    if value is None or value == "":
        raise ApiError(-1, "shareId is required")
    if not id_is(value):
        raise ApiError(-1, f"shareId is not an id: {json.dumps(value)}")
    return value


def id_is(value):
    """an ms_48 id: 1 to 13 characters of 0-9 a-z (id-format.md)."""
    return isinstance(value, str) and 1 <= len(value) <= 13 and re.match(r"^[0-9a-z]+$", value) is not None


def size_is(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def share_public(record):
    """a share as the contract answers it."""
    domain = record.get("domain")
    return {
        "shareId": record["shareId"],
        "title": record["title"],
        "state": record["state"],
        "url": f"https://{domain}/" if domain else None,
        "domain": domain,
        "distributionId": record.get("distributionId"),
        "fileCount": len(record["fileList"]),
        "size": record["size"],
        "timeCreated": record["timeCreated"],
        "timePublished": record.get("timePublished"),
        "timeRevoked": record.get("timeRevoked"),
        "message": record.get("message") or "",
    }


# -------------------------------------------------------------------- context


class Context:
    """who asks, and when: the account of the token, the time of the request
    in the zone it names."""

    def __init__(self, user_id, user_name, group_list, time_ms, zone_min):
        self.user_id = user_id
        self.user_name = user_name
        self.group_list = group_list
        self.time_ms = time_ms
        self.zone_min = zone_min
        self.time_text = time_text_get(time_ms, zone_min)


# -------------------------------------------------------------------- service


class ShareService:
    """config: the json of config_gen.service_config_build().
    group_list_get(claims): the cognito groups of a token.
    user_get(claims): the user of a token in the user table, read for this
    request: a dict with user_id, name, username, status and the MFA fields of
    the profile row (aws_utils user_identity_util.user_resolve).
    id_make(is_used): a new ms_48 id (aws_utils id_util.id_ms48_generate).
    time_ms_get(): the clock."""

    def __init__(self, bucket, cloudfront, config, group_list_get, user_get, id_make, time_ms_get=None):
        self.bucket = bucket
        self.cloudfront = cloudfront
        self.config = config
        self.limit = config["limit"]
        self.group_list_get = group_list_get
        self.user_get = user_get
        self.id_make = id_make
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))

    # ------------------------------------------------------------ the request

    def request(self, method, path, query, body, claims):
        """one request -> (http status, { code, message?, data? })."""
        try:
            return 200, {"code": 0, "data": self.request_route(method, path, query, body, claims)}
        except ApiError as error:
            answer = {"code": error.code, "message": str(error.message)}
            if error.data is not None:
                answer["data"] = error.data
            return error.http_status, answer
        except Exception as error:  # a failure of the service itself, not of the request
            traceback.print_exc()
            return HTTP_STATUS_FAILURE, {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}

    def request_route(self, method, path, query, body, claims):
        route = ROUTE_DICT.get((method, path))
        if route is None:
            raise ApiError(-3, f"no such route: {method} {path}")
        handler_name, scope = route
        args = query if method == "GET" else body
        if not isinstance(args, dict):
            raise ApiError(-1, "the body must be a json mapping")
        if scope == SCOPE_PUBLIC:
            return getattr(self, handler_name)(args)
        return getattr(self, handler_name)(self.context_build(claims, args), args)

    def context_build(self, claims, args):
        """the account of a request. api gateway has checked the token; here:
        the group the service asks for, then the user of the token: refused
        when disabled, and, when it must use MFA, unless its session passed it
        (the rule of the auth contract every service shares)."""
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise ApiError(-7, "no token")
        group_list = self.group_list_get(claims)
        group_access = self.config.get("groupAccess") or ""
        if group_access and group_access not in group_list:
            raise ApiError(-8, f"the account is not in the group {group_access}", {"reason": "groupRequired"})
        user = self.user_get(claims)
        if user.get("status") != STATUS_ACTIVE:
            raise ApiError(-8, "the account is disabled", {"reason": "accountDisabled"})
        refusal = mfa_refusal_get(user, claims)
        if refusal is not None:
            code, reason, message = refusal
            raise ApiError(code, message, {"reason": reason})
        zone_min = 0
        if args.get("timeZone") is not None:
            zone_min = time_zone_parse(args["timeZone"])
            if zone_min is None:
                raise ApiError(-1, f'timeZone must be like "+09": {json.dumps(args["timeZone"])}')
        return Context(user["user_id"], user.get("name") or user.get("username") or "", group_list, self.time_ms_get(), zone_min)

    # ------------------------------------------------ the service, the account

    def status_get(self, args):
        answer = {
            "service": SERVICE_NAME,
            "contractVersion": CONTRACT_VERSION,
            "auth": self.config["auth"],
            "groupRequired": self.config.get("groupAccess") or "",
            "limit": self.limit,
        }
        # the public links of a canvas (../doc/link-contract.md), where the deployment has them:
        # who may issue one, how many, how long one may last
        if self.config.get("link"):
            answer["link"] = link_status_build(self.config)
        return answer

    def account_get(self, ctx, args):
        record_held_list = [record for record in self.record_list(ctx.user_id) if record["state"] != STATE_REVOKED]
        return {
            "userId": ctx.user_id,
            "name": ctx.user_name,
            "groupList": ctx.group_list,
            "limit": self.limit,
            "usage": {"shareCount": len(record_held_list), "size": sum(record["size"] for record in record_held_list)},
        }

    # --------------------------------------------------------------- records

    def parallel_map(self, func, value_list):
        if len(value_list) <= 1:
            return [func(value) for value in value_list]
        with ThreadPoolExecutor(max_workers=min(PARALLEL_MAX, len(value_list))) as pool:
            return list(pool.map(func, value_list))

    def record_list(self, user_id):
        """every share of an account, as kept."""
        record_list = self.parallel_map(self.bucket.json_get, self.bucket.key_list(prefix_record(user_id)))
        return [record for record in record_list if record is not None]

    def record_need(self, ctx, args):
        record = self.bucket.json_get(key_record(ctx.user_id, arg_share_id(args)))
        if record is None:
            raise ApiError(-3, "no such share")
        return record

    def record_put(self, record):
        self.bucket.json_put(key_record(record["userId"], record["shareId"]), record)

    def state_need(self, record, state_list, route):
        if record["state"] not in state_list:
            raise ApiError(-1, f"{route} is for a share that is {' or '.join(state_list)}; this one is {record['state']}")

    def step_failed(self, record, text_step, error):
        """a step of aws failed: the share is failed, and the request is
        answered -1 (http 500) with it."""
        record["state"] = STATE_FAILED
        record["message"] = f"{text_step} failed: {error.code}"
        self.record_put(record)
        raise ApiError(CODE_FAILURE, record["message"], {"share": share_public(record)}, http_status=HTTP_STATUS_FAILURE)

    # ----------------------------------------------------- bringing up to date

    def record_refresh(self, record):
        """the next step of a share that is deploying or revoking, when it is
        due: cloudfront is asked, the record written when the state changed.
        a share in another state is as kept."""
        state = record["state"]
        if state not in (STATE_DEPLOYING, STATE_REVOKING):
            return record
        distribution_id = record.get("distributionId")
        try:
            info = self.cloudfront.get(distribution_id)
        except CloudFrontError as error:
            if error.code != CODE_NO_SUCH_DISTRIBUTION:
                # cloudfront did not answer: the state stays, asked again next time
                return record
            if state == STATE_REVOKING:
                record.update(state=STATE_REVOKED, message="")
            else:
                record.update(state=STATE_FAILED, message="the distribution is gone (deleted outside the service)")
            self.record_put(record)
            return record

        if state == STATE_DEPLOYING:
            if info["status"] == STATUS_DEPLOYED:
                record.update(state=STATE_READY, message="")
                self.record_put(record)
            return record

        # revoking: a distribution is deleted once it is off and deployed so
        if info["isEnabled"]:
            try:
                self.cloudfront.disable(distribution_id)
            except CloudFrontError:
                pass
            return record
        if info["status"] != STATUS_DEPLOYED:
            return record
        try:
            self.cloudfront.delete(distribution_id, info["etag"])
        except CloudFrontError as error:
            if error.code in ("PreconditionFailed", "DistributionNotDisabled", "InvalidIfMatchVersion", "Throttling"):
                return record
            if error.code != CODE_NO_SUCH_DISTRIBUTION:
                record.update(state=STATE_FAILED, message=f"deleting the distribution failed: {error.code}")
                self.record_put(record)
                return record
        record.update(state=STATE_REVOKED, message="")
        self.record_put(record)
        return record

    # ------------------------------------------------------------------ reads

    def share_list(self, ctx, args):
        record_list = self.parallel_map(self.record_refresh, self.record_list(ctx.user_id))
        record_list.sort(key=lambda record: (record["timeCreatedMs"], record["shareId"]), reverse=True)
        return {"shareList": [share_public(record) for record in record_list]}

    def share_get(self, ctx, args):
        return {"share": share_public(self.record_refresh(self.record_need(ctx, args)))}

    # ----------------------------------------------------------------- writes

    def file_list_parse(self, args):
        """the files share/create announces: each path in the grammar and
        named once, each size a whole number; the limits."""
        value = args.get("fileList")
        if not isinstance(value, list):
            raise ApiError(-1, "fileList must be a list of { path, size }")
        if len(value) > self.limit["fileCountMax"]:
            raise ApiError(-10, f"a share holds at most {self.limit['fileCountMax']} files", {"limit": "fileCountMax"})
        file_list = []
        path_set = set()
        size_total = 0
        for one in value:
            if not isinstance(one, dict):
                raise ApiError(-1, "a file of fileList must be a mapping { path, size }")
            path = one.get("path")
            if content_type_get(path) is None:
                raise ApiError(-1, f"a path out of the grammar (share.json, cipher/{{name}}.js, data/{{name}}): {json.dumps(path)}")
            if path in path_set:
                raise ApiError(-1, f"the path {path} is named twice")
            path_set.add(path)
            size = one.get("size")
            if not size_is(size):
                raise ApiError(-1, f"the size of {path} must be a whole number: {json.dumps(size)}")
            if size > self.limit["fileSizeMax"]:
                raise ApiError(-10, f"a file is at most {self.limit['fileSizeMax']} bytes: {path}", {"limit": "fileSizeMax"})
            size_total += size
            file_list.append({"path": path, "size": size})
        if size_total > self.limit["shareSizeMax"]:
            raise ApiError(-10, f"the files of a share are at most {self.limit['shareSizeMax']} bytes together", {"limit": "shareSizeMax"})
        return file_list, size_total

    def upload_build(self, ctx, share_id, file):
        """a signed PUT url of one file: for its announced size, and the type
        the service gives its path."""
        content_type = content_type_get(file["path"])
        expire_sec = self.config["urlPutExpireSec"]
        return {
            "path": file["path"],
            "url": self.bucket.url_put(key_file(share_id, file["path"]), expire_sec, file["size"], content_type),
            "method": "PUT",
            "headerMap": {"Content-Type": content_type},
            "timeExpire": time_text_get(ctx.time_ms + expire_sec * 1000, ctx.zone_min),
        }

    def share_create(self, ctx, args):
        title = arg_text(args, "title", TITLE_LENGTH_MAX)
        file_list, size = self.file_list_parse(args)
        count_held = sum(1 for record in self.record_list(ctx.user_id) if record["state"] != STATE_REVOKED)
        if count_held >= self.limit["shareCountMax"]:
            raise ApiError(
                -10, f"an account has at most {self.limit['shareCountMax']} shares that are not revoked",
                {"limit": "shareCountMax"},
            )
        share_id = self.id_make(lambda value: self.bucket.head(key_record(ctx.user_id, value)) is not None)
        record = {
            "shareId": share_id,
            "userId": ctx.user_id,
            "title": title,
            "state": STATE_UPLOADING,
            "fileList": file_list,
            "size": size,
            "distributionId": None,
            "domain": None,
            "timeCreatedMs": ctx.time_ms,
            "timeCreated": ctx.time_text,
            "timePublished": None,
            "timeRevoked": None,
            "message": "",
        }
        self.record_put(record)
        return {"share": share_public(record), "uploadList": [self.upload_build(ctx, share_id, file) for file in file_list]}

    def share_upload(self, ctx, args):
        record = self.record_need(ctx, args)
        self.state_need(record, [STATE_UPLOADING], "share/upload")
        path_list = args.get("pathList")
        if not isinstance(path_list, list):
            raise ApiError(-1, "pathList must be a list of paths")
        file_by_path = {file["path"]: file for file in record["fileList"]}
        for path in path_list:
            if not isinstance(path, str) or path not in file_by_path:
                raise ApiError(-1, f"not a file of the share: {json.dumps(path)}")
        return {"uploadList": [self.upload_build(ctx, record["shareId"], file_by_path[path]) for path in dict.fromkeys(path_list)]}

    def share_publish(self, ctx, args):
        record = self.record_need(ctx, args)
        self.state_need(record, [STATE_UPLOADING], "share/publish")
        share_id = record["shareId"]
        size_by_key = self.bucket.size_by_key(prefix_share(share_id))
        for file in record["fileList"]:
            size = size_by_key.get(key_file(share_id, file["path"]))
            if size is None:
                raise ApiError(-1, f"{file['path']} is not uploaded", {"path": file["path"]})
            if size != file["size"]:
                raise ApiError(-1, f"{file['path']} has {size} bytes, {file['size']} were announced", {"path": file["path"]})
        if self.bucket.head(KEY_TEMPLATE) is None:
            raise ApiError(
                CODE_FAILURE, f"the share page is not placed ({KEY_TEMPLATE}): ensure_frontend.py places it",
                http_status=HTTP_STATUS_FAILURE,
            )
        self.bucket.copy(KEY_TEMPLATE, key_file(share_id, PATH_INDEX))

        distribution = self.config["distribution"]
        comment = f"{self.config['namePrefix']}--share-{share_id}"
        distribution_config = distribution_config_build(
            comment, comment, distribution["originDomain"], f"/share/{share_id}",
            distribution["oacId"], distribution["priceClass"],
        )
        tag_dict = {"name-prefix": self.config["namePrefix"], "share-id": share_id, "user-id": ctx.user_id}
        try:
            made = self.cloudfront.create(distribution_config, tag_dict)
        except CloudFrontError as error:
            self.step_failed(record, "creating the distribution", error)
        record.update(
            state=STATE_DEPLOYING, distributionId=made["distributionId"], domain=made["domain"],
            timePublished=ctx.time_text, message="",
        )
        self.record_put(record)
        return {"share": share_public(record)}

    def share_revoke(self, ctx, args):
        record = self.record_need(ctx, args)
        if record["state"] == STATE_REVOKED:
            raise ApiError(-1, "the share is revoked already")
        if record["state"] == STATE_REVOKING:
            return {"share": share_public(record)}
        self.revoke_do(ctx, record)
        return {"share": share_public(record)}

    def revoke_do(self, ctx, record):
        """the files go at once; the distribution, when there is one, is
        turned off and cloudfront is told to forget what its edges hold."""
        share_id = record["shareId"]
        self.bucket.delete_prefix(prefix_share(share_id))
        record["timeRevoked"] = ctx.time_text
        distribution_id = record.get("distributionId")
        if not distribution_id:
            record.update(state=STATE_REVOKED, message="")
            self.record_put(record)
            return
        try:
            self.cloudfront.disable(distribution_id)
        except CloudFrontError as error:
            if error.code != CODE_NO_SUCH_DISTRIBUTION:
                self.step_failed(record, "disabling the distribution", error)
            record.update(state=STATE_REVOKED, message="")
            self.record_put(record)
            return
        message = ""
        try:
            self.cloudfront.invalidate(distribution_id, INVALIDATION_PATH_LIST, f"revoke-{share_id}-{ctx.time_ms}")
        except CloudFrontError as error:
            # not a failure of the revocation: the files are gone and the
            # distribution goes off; only the copies at the edges stay until then
            message = f"the invalidation failed: {error.code}"
        record.update(state=STATE_REVOKING, message=message)
        self.record_put(record)

    def share_remove(self, ctx, args):
        record = self.record_need(ctx, args)
        if record["state"] == STATE_UPLOADING:
            self.revoke_do(ctx, record)
        if record["state"] != STATE_REVOKED:
            raise ApiError(-1, f"only a revoked share is removed; this one is {record['state']}: revoke it first")
        self.bucket.delete_prefix(prefix_share(record["shareId"]))
        self.bucket.delete([key_record(ctx.user_id, record["shareId"])])
        return {}
