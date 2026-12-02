# the share contract (doc/share-contract.md) exercised route by route. the
# full flow (flow_local) runs against the service on in-memory stand-ins
# (test.py local), where the minutes of cloudfront are a call
# (deploy_finish) and a step of aws can be made to fail; a shorter flow
# (flow_backend) runs against a temporary stack on aws (test.py backend),
# where one real share is published through a real distribution.
#
#   env.call(method, path, args, user)   one request -> (http status, the body as json)
#         user: "a", "b" (two accounts in the group), "nogroup" (a token without the
#         group), "disabled" (an account turned off), "mfa" (an account in the group
#         whose profile row the flow changes: MFA required or not), "broken" (claims
#         the service fails on: a failure nobody foresaw, made on purpose), None (no
#         token). every token says its session signed in at AUTH_TIME_SEC
#   env.profile_set(user, field_dict)    fields of the profile row of a user in the user
#                                        table, as the account service writes them
#                                        (status, mfa_required, mfa_required_time,
#                                        mfa_enabled_time; a time of 0: none)
#   env.upload(url, header_map, data)    the page PUTs bytes to a signed url -> http status
#   env.object_key_list(prefix)          the keys of the share bucket under a prefix
#   env.object_get(key)                  { data, contentType } of an object, or None
#   env.object_put(key, data, type)      an object put by the test itself (the share page)
#   env.distribution_view(id)            { config, tagDict, isEnabled, status } of a
#                                        distribution as cloudfront has it, or None
#   env.invalidation_path_list(id)       the paths of the invalidations of a distribution
#   env.service_config                   the config the service under test was given
#
# every answer of every request goes through call(), which holds it against
# the one response format of the service: a json object { code, message, data },
# code an integer, no other key (envelope_problem_get).

import json
import time

from aws_utils import TestFail, check, distribution_managed_get, step

from share_cloudfront import (
    CACHE_POLICY_CACHING_OPTIMIZED,
    RESPONSE_HEADERS_POLICY_SECURITY_HEADERS,
    distribution_config_build,
)
from share_service import ROUTE_DICT, SHARE_KEY_LIST

# the limits of the stack under test: small, so reaching them is cheap
LIMIT_TEST = {"fileCountMax": 5, "fileSizeMax": 1000, "shareSizeMax": 2500, "shareCountMax": 3}
URL_PUT_EXPIRE_SEC_TEST = 900
GROUP_ACCESS = "asset-service"

# the session of every token of the flow signed in at this time (the claim
# auth_time, unix seconds); the MFA times of a profile are set around it
AUTH_TIME_SEC = 1790000000
AUTH_TIME_MS = AUTH_TIME_SEC * 1000
MINUTE_MS = 60000

TEMPLATE_HTML = (
    b"<!doctype html><html><head><meta charset=\"utf-8\"><title>share (test)</title></head>"
    b"<body><p>the share page of the test</p></body></html>\n"
)
TEMPLATE_CONTENT_TYPE = "text/html; charset=utf-8"

TYPE_JSON = "application/json"
TYPE_CIPHER = "text/plain; charset=utf-8"
TYPE_DATA = "application/octet-stream"


class FlowEnv:
    service_config = None
    is_local = False

    def call(self, method, path, args=None, user="a"):
        raise NotImplementedError

    def upload(self, url, header_map, data):
        raise NotImplementedError

    def object_key_list(self, prefix=""):
        raise NotImplementedError

    def object_get(self, key):
        raise NotImplementedError

    def object_put(self, key, data, content_type):
        raise NotImplementedError

    def distribution_view(self, distribution_id):
        raise NotImplementedError

    def invalidation_path_list(self, distribution_id):
        raise NotImplementedError

    def profile_set(self, user, field_dict):
        raise NotImplementedError


ENVELOPE_KEY_SET = {"code", "message", "data"}
# how many answers call() held against the response format
ENVELOPE_COUNT = [0]


def envelope_problem_get(status, answer):
    """what is wrong with an answer as a response of the service; '' when it
    is the one format: a json object whose keys are among code, message,
    data, code an integer (0 with http 200, negative with another status),
    message a text."""
    if not isinstance(answer, dict):
        return f"not a json object: {type(answer).__name__}"
    if not set(answer) <= ENVELOPE_KEY_SET:
        return f"other keys than code, message, data: {sorted(set(answer) - ENVELOPE_KEY_SET)}"
    if type(answer.get("code")) is not int:
        return f"code is not an integer: {answer.get('code')!r}"
    if "message" in answer and not isinstance(answer["message"], str):
        return f"message is not a text: {answer['message']!r}"
    if answer["code"] > 0 or (answer["code"] == 0) != (status == 200):
        return f"code {answer['code']} with http {status}"
    return ""


def call(env, method, path, args=None, user="a"):
    """env.call, with the answer held against the response format."""
    status, answer = env.call(method, path, args, user)
    problem = envelope_problem_get(status, answer)
    if problem:
        raise TestFail(f"{method} {path} {args} (user {user}) is not answered as {{ code, message, data }}: {problem}: {answer}")
    ENVELOPE_COUNT[0] += 1
    return status, answer


def ok(env, method, path, args=None, user="a"):
    """a request that must be done: its data."""
    status, answer = call(env, method, path, args, user)
    if status != 200 or answer.get("code") != 0:
        raise TestFail(f"{method} {path} {args} is not done: http {status} {answer}")
    return answer["data"]


def refused(env, code, http_status, text, method, path, args=None, user="a", **data_expected):
    """a request that must be refused with that code and http status (and
    that data.reason / data.limit)."""
    status, answer = call(env, method, path, args, user)
    is_ok = status == http_status and answer.get("code") == code
    for key, value in data_expected.items():
        is_ok = is_ok and (answer.get("data") or {}).get(key) == value
    expected = f"{code} / http {http_status}" + "".join(f" / {key} {value}" for key, value in data_expected.items())
    check(is_ok, f"{text}: {expected}" if is_ok else f"{text}: expected {expected}, got http {status} {answer}")
    return answer


# ---------------------------------------------------------- the answer shapes


def share_shape_check(share, text):
    """a share has exactly the keys of the contract, of their types."""
    if not isinstance(share, dict) or sorted(share) != sorted(SHARE_KEY_LIST):
        raise TestFail(f"{text}: a share has the keys {sorted(SHARE_KEY_LIST)}, got {share}")
    for key in ("shareId", "title", "state", "timeCreated", "message"):
        if not isinstance(share[key], str):
            raise TestFail(f"{text}: share.{key} is a text: {share}")
    for key in ("fileCount", "size"):
        if type(share[key]) is not int:
            raise TestFail(f"{text}: share.{key} is a whole number: {share}")
    for key in ("url", "domain", "distributionId", "timePublished", "timeRevoked"):
        if share[key] is not None and not isinstance(share[key], str):
            raise TestFail(f"{text}: share.{key} is a text or null: {share}")
    if share["state"] not in ("uploading", "deploying", "ready", "revoking", "revoked", "failed"):
        raise TestFail(f"{text}: not a state of the contract: {share['state']}")
    return share


def upload_shape_check(upload, text):
    if not isinstance(upload, dict) or sorted(upload) != ["headerMap", "method", "path", "timeExpire", "url"]:
        raise TestFail(f"{text}: an upload is {{ path, url, method, headerMap, timeExpire }}, got {upload}")
    if upload["method"] != "PUT" or not isinstance(upload["url"], str) or not isinstance(upload["headerMap"], dict):
        raise TestFail(f"{text}: method PUT, a url, a headerMap: {upload}")
    return upload


def share_ok(env, method, path, args, text, user="a", state=None):
    """a request answering { share }: the share, its shape held."""
    data = ok(env, method, path, args, user)
    check(sorted(data) == ["share"], f"{text}: the answer is {{ share }}")
    share = share_shape_check(data["share"], text)
    if state is not None:
        check(share["state"] == state, f"{text}: state {state}" if share["state"] == state else f"{text}: state {state} expected, got {share}")
    return share


def time_text_is(text, zone):
    return isinstance(text, str) and len(text) == 20 and text[8] == "_" and text.endswith(zone)


def share_create(env, title, file_dict, user="a", zone=None):
    """share/create of { path: bytes } -> (share, { path: upload })."""
    args = {"title": title, "fileList": [{"path": path, "size": len(data)} for path, data in file_dict.items()]}
    if zone:
        args["timeZone"] = zone
    data = ok(env, "POST", "/share/create", args, user)
    check(sorted(data) == ["share", "uploadList"], f"create {title!r}: the answer is {{ share, uploadList }}")
    share = share_shape_check(data["share"], f"create {title!r}")
    upload_by_path = {}
    for upload in data["uploadList"]:
        upload_shape_check(upload, f"create {title!r}")
        upload_by_path[upload["path"]] = upload
    check(sorted(upload_by_path) == sorted(file_dict), f"create {title!r}: a signed url for each of the {len(file_dict)} files")
    return share, upload_by_path


def file_send(env, upload_by_path, file_dict, path_list=None):
    for path in path_list or list(file_dict):
        upload = upload_by_path[path]
        status = env.upload(upload["url"], upload["headerMap"], file_dict[path])
        if status != 200:
            raise TestFail(f"the PUT of {path} to its signed url: http {status}")


def distribution_check(env, share, user_id):
    """the distribution of a share is the one form the service makes: the
    folder of the share in the bucket through the origin access control,
    CachingOptimized, https, SecurityHeadersPolicy, index.html at /."""
    view = env.distribution_view(share["distributionId"])
    check(view is not None, f"the distribution {share['distributionId']} exists")
    config_service = env.service_config
    distribution = config_service["distribution"]
    comment = f"{config_service['namePrefix']}--share-{share['shareId']}"
    config_expected = distribution_config_build(
        comment, comment, distribution["originDomain"], f"/share/{share['shareId']}", distribution["oacId"], distribution["priceClass"],
    )
    managed = distribution_managed_get(view["config"])
    managed_expected = distribution_managed_get(config_expected)
    key_diff_list = [key for key in managed_expected if managed.get(key) != managed_expected[key]]
    check(not key_diff_list, "the distribution is the form of the service" + (f": differs in {key_diff_list}" if key_diff_list else ""))
    origin = managed["Origins"][0]
    check(origin["OriginPath"] == f"/share/{share['shareId']}" and origin["OriginAccessControlId"] == distribution["oacId"],
          f"its origin is share/{share['shareId']} of the bucket, through the origin access control")
    check(managed["CachePolicyId"] == CACHE_POLICY_CACHING_OPTIMIZED and managed["ResponseHeadersPolicyId"] == RESPONSE_HEADERS_POLICY_SECURITY_HEADERS
          and managed["ViewerProtocolPolicy"] == "redirect-to-https" and managed["DefaultRootObject"] == "index.html",
          "CachingOptimized, SecurityHeadersPolicy, redirect to https, index.html at /")
    check(managed["Comment"] == comment and managed["PriceClass"] == distribution["priceClass"], f"its comment is {comment}")
    tag_expected = {"name-prefix": config_service["namePrefix"], "share-id": share["shareId"], "user-id": user_id}
    check(all(view["tagDict"].get(key) == value for key, value in tag_expected.items()), f"its tags name-prefix, share-id, user-id: {view['tagDict']}")
    check(share["domain"] and share["url"] == f"https://{share['domain']}/", f"the url of the share is its domain: {share['url']}")


# ----------------------------------------------------------------- sections


def flow_status(env):
    step("status: answered without a token")
    data = ok(env, "GET", "/status", user=None)
    check(sorted(data) == ["auth", "contractVersion", "groupRequired", "limit", "service"], f"the keys of the contract: {sorted(data)}")
    check(data["service"] == "asset-share" and data["contractVersion"] == 1, "service asset-share, contractVersion 1")
    auth = data["auth"]
    check(auth["kind"] == "cognito" and auth["region"] and auth["userPoolId"] and isinstance(auth["clientIdList"], list) and auth["clientIdList"],
          "auth says the user pool the service trusts")
    check(data["groupRequired"] == GROUP_ACCESS, f"groupRequired: {data['groupRequired']}")
    check(data["limit"] == LIMIT_TEST, f"limit is the config of the deployment: {data['limit']}")


def flow_account(env):
    step("who may ask")
    refused(env, -7, 401, "a request without a token", "GET", "/account", user=None)
    refused(env, -8, 403, "a token without the group", "GET", "/account", user="nogroup", reason="groupRequired")
    refused(env, -8, 403, "an account turned off", "GET", "/account", user="disabled", reason="accountDisabled")
    refused(env, -3, 404, "a route the service does not have", "GET", "/nothing/here")
    refused(env, -3, 404, "a read asked as a write", "POST", "/share/list", {})
    refused(env, -3, 404, "a write asked as a read", "GET", "/share/create", {})
    data = ok(env, "GET", "/account")
    check(sorted(data) == ["groupList", "limit", "name", "usage", "userId"], f"the keys of the contract: {sorted(data)}")
    check(isinstance(data["userId"], str) and data["userId"] and GROUP_ACCESS in data["groupList"], "the account, in the group")
    check(data["usage"] == {"shareCount": 0, "size": 0} and data["limit"] == LIMIT_TEST, "usage starts empty; the limits")
    check(ok(env, "GET", "/account", user="b")["userId"] != data["userId"], "another token is another account")
    refused(env, -1, 400, "a zone out of its grammar", "GET", "/account", {"timeZone": "JST"})
    return data["userId"]


def flow_mfa(env):
    """an account an admin requires MFA of (the auth contract of aws-utils,
    "an account that must use MFA"): served only with a session that passed
    MFA. the profile row of the account "mfa" is changed between two requests,
    as the account service changes it: the service reads it for every
    request, so each change shows at the very next one."""
    step("an account that must use MFA")
    data = ok(env, "GET", "/account", user="mfa")
    check(isinstance(data["userId"], str) and data["userId"], "not required: served (as before)")
    env.profile_set("mfa", {"mfa_required": True, "mfa_required_time": AUTH_TIME_MS - MINUTE_MS, "mfa_enabled_time": 0})
    refused(env, -8, 403, "required, no authenticator app on", "GET", "/account", user="mfa", reason="mfaSetupRequired")
    refused(env, -8, 403, "a write of it too", "POST", "/share/create", {"title": "x", "fileList": []}, user="mfa", reason="mfaSetupRequired")
    env.profile_set("mfa", {"mfa_required_time": AUTH_TIME_MS + MINUTE_MS, "mfa_enabled_time": AUTH_TIME_MS - 2 * MINUTE_MS})
    refused(env, -7, 401, "required after its session signed in", "GET", "/account", user="mfa", reason="mfaSignInRequired")
    env.profile_set("mfa", {"mfa_required_time": AUTH_TIME_MS - 2 * MINUTE_MS, "mfa_enabled_time": AUTH_TIME_MS + MINUTE_MS})
    refused(env, -7, 401, "its app turned on after its session signed in", "GET", "/share/list", user="mfa", reason="mfaSignInRequired")
    env.profile_set("mfa", {"mfa_enabled_time": AUTH_TIME_MS - MINUTE_MS})
    check(ok(env, "GET", "/account", user="mfa")["userId"] == data["userId"], "a session signed in after both (it passed MFA): served")
    env.profile_set("mfa", {"mfa_enabled_time": 0})
    refused(env, -8, 403, "its app reset (mfa/reset): still required, refused until an app is on again", "GET", "/account",
            user="mfa", reason="mfaSetupRequired")
    env.profile_set("mfa", {"status": "disabled"})
    refused(env, -8, 403, "turned off as well: the disabled check comes first", "GET", "/account", user="mfa", reason="accountDisabled")
    env.profile_set("mfa", {"status": "active", "mfa_required": False, "mfa_required_time": 0})
    check(ok(env, "GET", "/account", user="mfa")["userId"] == data["userId"], "the requirement lifted: served again")
    check(ok(env, "GET", "/share/list", user="mfa") == {"shareList": []}, "the refused requests made nothing")
    check(ok(env, "GET", "/status", user=None)["service"] == "asset-share", "and /status never asks")


def flow_envelope(env):
    """every route, asked in every way that goes wrong and in one that goes
    right, answers the one format (call() holds each answer against it)."""
    step("one response format: every route, whatever is asked")
    args_fit = {"shareId": "w4zzzzzzzzz", "title": "walk", "fileList": [{"path": "share.json", "size": 2}], "pathList": ["share.json"]}
    args_list = [
        ({}, "a"), (args_fit, "a"), ({"shareId": 5, "title": ["x"], "fileList": "x", "pathList": {"a": 1}}, "a"),
        ({"shareId": "Not An Id"}, "a"), (args_fit, None), (args_fit, "nogroup"), (args_fit, "disabled"),
    ]
    route_list = sorted(ROUTE_DICT)
    for method, path in route_list:
        code_list = [call(env, method, path, args, user)[1]["code"] for args, user in args_list]
        check(len(code_list) == len(args_list), f"{method} {path}: {len(args_list)} answers in the format, codes {code_list}")
    check(len(route_list) == 9, f"every route of the contract was asked: {len(route_list)}")
    for body in (["a", "list"], "a text", 5):
        status, answer = call(env, "POST", "/share/create", body)
        check(status == 400 and answer["code"] == -1, f"a body that is {type(body).__name__}, no mapping: -1 / http 400")
    for method, path in route_list:
        if path == "/status":
            continue
        status, answer = call(env, method, path, args_fit, "broken")
        if status != 500 or answer["code"] >= 0 or not answer.get("message", "").startswith("the service failed"):
            raise TestFail(f"{method} {path} failing inside: expected http 500 and a negative code in the format, got http {status} {answer}")
    check(True, f"a failure inside the service, on each of the {len(route_list) - 1} routes with a token: http 500, a negative code, in the format")
    # the walk made shares of the account (the right create): they are removed
    for share in ok(env, "GET", "/share/list")["shareList"]:
        ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})
    check(ok(env, "GET", "/share/list") == {"shareList": []}, "the walk left nothing behind")


def flow_create_refused(env):
    step("share/create: what is refused")
    file_one = [{"path": "share.json", "size": 10}]
    refused(env, -1, 400, "no title", "POST", "/share/create", {"fileList": file_one})
    refused(env, -1, 400, "a title that is no text", "POST", "/share/create", {"title": 5, "fileList": file_one})
    refused(env, -1, 400, "a title longer than 200", "POST", "/share/create", {"title": "t" * 201, "fileList": file_one})
    refused(env, -1, 400, "no fileList", "POST", "/share/create", {"title": "x"})
    refused(env, -1, 400, "a fileList that is no list", "POST", "/share/create", {"title": "x", "fileList": {"share.json": 10}})
    refused(env, -1, 400, "a file that is no mapping", "POST", "/share/create", {"title": "x", "fileList": ["share.json"]})
    path_bad_list = [
        "index.html", "", "/share.json", "share.JSON", "other.json", "data/", "data/.hidden", "data/-x", "data/a/b", "data/a b",
        "data/" + "n" * 129, "cipher/a.txt", "cipher/.js", "cipher/a", "Data/x", "../share.json", "data/../share.json",
        "share/x/share.json", "record/x.json", "template/index.html", "data/é", 5, None,
    ]
    for path in path_bad_list:
        refused(env, -1, 400, f"a path out of the grammar: {json.dumps(path)}", "POST", "/share/create",
                {"title": "x", "fileList": [{"path": path, "size": 1}]})
    refused(env, -1, 400, "a path named twice", "POST", "/share/create",
            {"title": "x", "fileList": [{"path": "data/a", "size": 1}, {"path": "data/a", "size": 1}]})
    for size in (-1, "10", 1.5, True, None):
        refused(env, -1, 400, f"a size that is no whole number: {json.dumps(size)}", "POST", "/share/create",
                {"title": "x", "fileList": [{"path": "data/a", "size": size}]})
    limit = env.service_config["limit"]
    refused(env, -10, 413, "one file more than a share holds", "POST", "/share/create",
            {"title": "x", "fileList": [{"path": f"data/f{index}", "size": 1} for index in range(limit["fileCountMax"] + 1)]}, limit="fileCountMax")
    refused(env, -10, 413, "a file larger than a file may be", "POST", "/share/create",
            {"title": "x", "fileList": [{"path": "data/big", "size": limit["fileSizeMax"] + 1}]}, limit="fileSizeMax")
    size_each = limit["fileSizeMax"]
    count = limit["shareSizeMax"] // size_each + 1
    refused(env, -10, 413, "files larger together than a share may be", "POST", "/share/create",
            {"title": "x", "fileList": [{"path": f"data/f{index}", "size": size_each} for index in range(count)]}, limit="shareSizeMax")
    refused(env, -1, 400, "a zone out of its grammar", "POST", "/share/create", {"title": "x", "fileList": file_one, "timeZone": "+9"})
    check(ok(env, "GET", "/share/list") == {"shareList": []} and env.object_key_list("share/") == [], "nothing was made")


def flow_publish(env, user_id, state):
    """create -> PUT the files -> publish -> deploying; the files, the share
    page and the distribution as the contract says."""
    step("share/create: a share")
    file_dict = {
        "share.json": json.dumps({"version": 1, "title": "Photos", "rootList": []}).encode(),
        "cipher/aes-gcm-password.js": b"export const x = 1;\n",
        "data/blob-1": bytes(range(256)) * 2,
        "data/x.y_z-1": b"",
    }
    share, upload_by_path = share_create(env, "Photos for Hanako", file_dict, zone="+09")
    check(share["state"] == "uploading" and share["title"] == "Photos for Hanako", "it is uploading")
    check(share["fileCount"] == 4 and share["size"] == sum(len(data) for data in file_dict.values()), f"fileCount 4, size {share['size']}")
    check(share["url"] is None and share["domain"] is None and share["distributionId"] is None, "no url, domain, distribution yet")
    check(share["timePublished"] is None and share["timeRevoked"] is None and share["message"] == "", "nor a time published, revoked; no message")
    check(time_text_is(share["timeCreated"], "+09"), f"its time is in the zone the write names: {share['timeCreated']}")
    type_expected = {"share.json": TYPE_JSON, "cipher/aes-gcm-password.js": TYPE_CIPHER, "data/blob-1": TYPE_DATA, "data/x.y_z-1": TYPE_DATA}
    check(all(upload_by_path[path]["headerMap"] == {"Content-Type": type_expected[path]} for path in file_dict),
          "each url is signed for the type the service gives its path")
    upload = upload_by_path["data/blob-1"]
    check(time_text_is(upload["timeExpire"], "+09") and upload["timeExpire"] > share["timeCreated"], f"and expires later: {upload['timeExpire']}")
    check(env.object_key_list("record/") == [f"record/{user_id}/{share['shareId']}.json"], "the share is kept as record/{userId}/{shareId}.json")
    state["share"] = share

    step("other accounts do not see it")
    for method, path in (("GET", "/share/get"), ("POST", "/share/upload"), ("POST", "/share/publish"), ("POST", "/share/revoke"), ("POST", "/share/remove")):
        refused(env, -3, 404, f"{method} {path} of another account", method, path, {"shareId": share["shareId"], "pathList": ["share.json"]}, user="b")
    check(ok(env, "GET", "/share/list", user="b") == {"shareList": []}, "another account lists none")
    refused(env, -3, 404, "a share that never was", "GET", "/share/get", {"shareId": "w4zzzzzzzzz"})
    refused(env, -1, 400, "no shareId", "GET", "/share/get", {})
    refused(env, -1, 400, "a shareId that is no id", "GET", "/share/get", {"shareId": "Not-an-id"})

    step("the files PUT to their signed urls")
    data = file_dict["data/blob-1"]
    check(env.upload(upload["url"], upload["headerMap"], data[:-1]) in (400, 403), "a url refuses a body of another size")
    check(env.upload(upload["url"], {"Content-Type": "text/html"}, data) in (400, 403), "and a body of another type")
    file_send(env, upload_by_path, file_dict, ["share.json", "cipher/aes-gcm-password.js"])
    answer = refused(env, -1, 400, "publish before every file is there", "POST", "/share/publish", {"shareId": share["shareId"]})
    check("data/blob-1" in answer["message"], f"and it names the first one missing: {answer['message']}")

    data = ok(env, "POST", "/share/upload", {"shareId": share["shareId"], "pathList": ["data/blob-1", "data/x.y_z-1", "data/blob-1"]})
    check(sorted(data) == ["uploadList"] and [one["path"] for one in data["uploadList"]] == ["data/blob-1", "data/x.y_z-1"],
          "share/upload signs again the files named (once each)")
    for one in data["uploadList"]:
        upload_shape_check(one, "share/upload")
        check(one["headerMap"] == {"Content-Type": TYPE_DATA}, f"{one['path']}: the same type")
    refused(env, -1, 400, "share/upload of a file the share does not have", "POST", "/share/upload", {"shareId": share["shareId"], "pathList": ["index.html"]})
    refused(env, -1, 400, "share/upload without pathList", "POST", "/share/upload", {"shareId": share["shareId"]})
    check(ok(env, "POST", "/share/upload", {"shareId": share["shareId"], "pathList": []}) == {"uploadList": []}, "an empty pathList: no url")
    upload_by_path.update({one["path"]: one for one in data["uploadList"]})
    file_send(env, upload_by_path, file_dict, ["data/blob-1", "data/x.y_z-1"])
    key_list = env.object_key_list(f"share/{share['shareId']}/")
    check(key_list == sorted(f"share/{share['shareId']}/{path}" for path in file_dict), "every file is under share/{shareId}/")
    for path in file_dict:
        one = env.object_get(f"share/{share['shareId']}/{path}")
        check(one["data"] == file_dict[path] and one["contentType"] == type_expected[path], f"{path} kept as sent, as {type_expected[path]}")

    if env.is_local:
        # a file of another size than announced (a url can not do that)
        env.object_put(f"share/{share['shareId']}/data/x.y_z-1", b"more", TYPE_DATA)
        answer = refused(env, -1, 400, "publish with a file of another size than announced", "POST", "/share/publish", {"shareId": share["shareId"]})
        check("data/x.y_z-1" in answer["message"], f"named: {answer['message']}")
        env.object_put(f"share/{share['shareId']}/data/x.y_z-1", b"", TYPE_DATA)
        env.bucket.delete(["template/index.html"])
        answer = refused(env, -1, 500, "publish while the share page is not placed", "POST", "/share/publish", {"shareId": share["shareId"]})
        check("template/index.html" in answer["message"], f"says so: {answer['message']}")
        check(ok(env, "GET", "/share/get", {"shareId": share["shareId"]})["share"]["state"] == "uploading", "the share stays uploading")
        env.object_put("template/index.html", TEMPLATE_HTML, TEMPLATE_CONTENT_TYPE)

    step("share/publish")
    share = share_ok(env, "POST", "/share/publish", {"shareId": share["shareId"], "timeZone": "-05"}, "publish", state="deploying")
    check(share["distributionId"] and share["domain"] and share["message"] == "", f"the distribution {share['distributionId']}, {share['domain']}")
    check(time_text_is(share["timePublished"], "-05") and share["timeCreated"].endswith("+09"),
          f"timePublished in the zone of the publish ({share['timePublished']}), timeCreated as it was")
    index = env.object_get(f"share/{share['shareId']}/index.html")
    check(index is not None and index["data"] == TEMPLATE_HTML and index["contentType"] == TEMPLATE_CONTENT_TYPE,
          "the share page is copied to share/{shareId}/index.html, text/html")
    distribution_check(env, share, user_id)
    refused(env, -1, 400, "publish a second time", "POST", "/share/publish", {"shareId": share["shareId"]})
    refused(env, -1, 400, "share/upload once published", "POST", "/share/upload", {"shareId": share["shareId"], "pathList": ["share.json"]})
    refused(env, -1, 400, "share/remove of a share that is not revoked", "POST", "/share/remove", {"shareId": share["shareId"]})
    state["share"] = share
    state["fileDict"] = file_dict
    return share


def flow_revoke_check(env, share):
    """revoke: the files go at once, the distribution goes off, cloudfront
    is told to forget the edges' copies."""
    step("share/revoke")
    share = share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"], "timeZone": "+09"}, "revoke", state="revoking")
    check(time_text_is(share["timeRevoked"], "+09"), f"timeRevoked: {share['timeRevoked']}")
    check(env.object_key_list(f"share/{share['shareId']}/") == [], "every file of the share is gone at once")
    view = env.distribution_view(share["distributionId"])
    check(view is not None and view["isEnabled"] is False, "its distribution is disabled")
    check(["/*"] in env.invalidation_path_list(share["distributionId"]), "and an invalidation /* was made")
    again = share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke again", state="revoking")
    check(again == share, "a second revoke while revoking answers the share as it is")
    refused(env, -1, 400, "share/remove while revoking", "POST", "/share/remove", {"shareId": share["shareId"]})
    refused(env, -1, 400, "publish once revoked", "POST", "/share/publish", {"shareId": share["shareId"]})
    return share


def flow_life(env, state):
    """local: deploying -> ready -> revoking -> revoked -> removed."""
    share = state["share"]
    step("the state brought up to date when it is read")
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get while cloudfront deploys", state="deploying")
    check([one["state"] for one in ok(env, "GET", "/share/list")["shareList"]] == ["deploying"], "listed deploying")
    env.cloudfront.deploy_finish()
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get once cloudfront has deployed it", state="ready")
    check(ok(env, "GET", "/share/list")["shareList"] == [share], "listed ready")
    usage = ok(env, "GET", "/account")["usage"]
    check(usage == {"shareCount": 1, "size": share["size"]}, f"the account counts it: {usage}")
    refused(env, -1, 400, "share/remove of a ready share", "POST", "/share/remove", {"shareId": share["shareId"]})

    share = flow_revoke_check(env, share)
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get while the disabling is deployed", state="revoking")
    env.cloudfront.deploy_finish()
    listed = ok(env, "GET", "/share/list")["shareList"]
    check([one["state"] for one in listed] == ["revoked"], "the list takes the next step: revoked")
    check(env.distribution_view(share["distributionId"]) is None, "the distribution is deleted")
    check(ok(env, "GET", "/account")["usage"] == {"shareCount": 0, "size": 0}, "a revoked share is not counted")
    refused(env, -1, 400, "revoke a revoked share", "POST", "/share/revoke", {"shareId": share["shareId"]})
    refused(env, -1, 400, "share/upload of a revoked share", "POST", "/share/upload", {"shareId": share["shareId"], "pathList": []})
    check(share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get", state="revoked")["shareId"] == share["shareId"],
          "it stays listed until share/remove")
    check(ok(env, "POST", "/share/remove", {"shareId": share["shareId"]}) == {}, "share/remove answers {}")
    refused(env, -3, 404, "the share once removed", "GET", "/share/get", {"shareId": share["shareId"]})
    check(ok(env, "GET", "/share/list") == {"shareList": []} and env.object_key_list("record/") == [], "and its record is gone")


def flow_count(env):
    step("shareCountMax, uploading shares revoked and removed at once, the order of the list")
    limit = env.service_config["limit"]["shareCountMax"]
    share_list = []
    for index in range(limit):
        # newest first is by the time of creation: two shares of the same millisecond have no order
        time.sleep(0.005)
        share, _upload = share_create(env, f"count {index}", {"data/a": b"x" * (index + 1)})
        share_list.append(share)
    refused(env, -10, 413, "one share more than an account may hold", "POST", "/share/create",
            {"title": "over", "fileList": [{"path": "data/a", "size": 1}]}, limit="shareCountMax")
    check(ok(env, "GET", "/account")["usage"]["shareCount"] == limit, f"the account holds {limit}")
    listed = ok(env, "GET", "/share/list")["shareList"]
    check([one["shareId"] for one in listed] == [one["shareId"] for one in reversed(share_list)], "the list is newest first")
    check(ok(env, "GET", "/share/list", user="b") == {"shareList": []}, "another account lists none of them")
    ok(env, "POST", "/share/create", {"title": "b's", "fileList": []}, user="b")
    check(len(ok(env, "GET", "/share/list", user="b")["shareList"]) == 1, "the other account has its own count (an empty share)")

    first = share_list[0]
    env.upload(_upload_url_get(env, first), {"Content-Type": TYPE_DATA}, b"x")
    check(env.object_key_list(f"share/{first['shareId']}/") != [], "a file of an uploading share")
    revoked = share_ok(env, "POST", "/share/revoke", {"shareId": first["shareId"]}, "revoke an uploading share", state="revoked")
    check(revoked["distributionId"] is None and env.object_key_list(f"share/{first['shareId']}/") == [], "no distribution: revoked at once, its files gone")
    share, _upload = share_create(env, "after one revoked", {"data/a": b"y"})
    check(share["state"] == "uploading", "a revoked share is not counted: one more can be made")
    for one in [share] + share_list[1:]:
        check(ok(env, "POST", "/share/remove", {"shareId": one["shareId"]}) == {}, f"share/remove of an uploading share ({one['title']}): revoked and removed at once")
    ok(env, "POST", "/share/remove", {"shareId": first["shareId"]})
    for one in ok(env, "GET", "/share/list", user="b")["shareList"]:
        ok(env, "POST", "/share/remove", {"shareId": one["shareId"]}, user="b")
    check(ok(env, "GET", "/share/list") == {"shareList": []} and env.object_key_list("share/") == [] and env.object_key_list("record/") == [],
          "nothing is left of them")


def _upload_url_get(env, share):
    return ok(env, "POST", "/share/upload", {"shareId": share["shareId"], "pathList": ["data/a"]})["uploadList"][0]["url"]


def share_published_make(env, title):
    """a share with one file, published (the stand-in cloudfront)."""
    file_dict = {"share.json": b"{}"}
    share, upload_by_path = share_create(env, title, file_dict)
    file_send(env, upload_by_path, file_dict)
    return share_ok(env, "POST", "/share/publish", {"shareId": share["shareId"]}, f"publish {title}", state="deploying")


def flow_failed(env):
    """local: a step of aws that fails, and cloudfront in states the service
    did not make."""
    cloudfront = env.cloudfront
    step("failed: creating the distribution fails")
    file_dict = {"share.json": b"{}"}
    share, upload_by_path = share_create(env, "fails", file_dict)
    file_send(env, upload_by_path, file_dict)
    cloudfront.fail_by_call["create"] = "AccessDenied"
    answer = refused(env, -1, 500, "publish when cloudfront refuses", "POST", "/share/publish", {"shareId": share["shareId"]})
    cloudfront.fail_by_call.clear()
    failed = share_shape_check((answer.get("data") or {}).get("share"), "the answer of a failed publish")
    check(failed["state"] == "failed" and "creating the distribution" in failed["message"] and "AccessDenied" in failed["message"],
          f"the share is failed; its message says which step: {failed['message']}")
    check(answer["message"] == failed["message"], "the answer says the same")
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get a failed share", state="failed")
    refused(env, -1, 400, "publish a failed share", "POST", "/share/publish", {"shareId": share["shareId"]})
    refused(env, -1, 400, "share/remove of a failed share", "POST", "/share/remove", {"shareId": share["shareId"]})
    share = share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke a failed share without distribution", state="revoked")
    check(env.object_key_list(f"share/{share['shareId']}/") == [] and share["message"] == "", "cleaned up: its files are gone")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})

    step("failed: disabling the distribution fails")
    share = share_published_make(env, "disable fails")
    cloudfront.fail_by_call["disable"] = "AccessDenied"
    answer = refused(env, -1, 500, "revoke when cloudfront refuses to disable", "POST", "/share/revoke", {"shareId": share["shareId"]})
    cloudfront.fail_by_call.clear()
    failed = share_shape_check(answer["data"]["share"], "the answer of a failed revoke")
    check(failed["state"] == "failed" and "disabling" in failed["message"] and failed["distributionId"] == share["distributionId"],
          f"failed, the distribution kept: {failed['message']}")
    check(env.object_key_list(f"share/{share['shareId']}/") == [], "the files are gone all the same")
    share = share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke it again", state="revoking")
    cloudfront.deploy_finish()
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get", state="revoked")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})

    step("cloudfront in states the service did not make")
    share = share_published_make(env, "gone")
    cloudfront.fail_by_call["get"] = "Throttling"
    share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get when cloudfront does not answer: the state stays", state="deploying")
    cloudfront.fail_by_call.clear()
    del cloudfront.distribution_by_id[share["distributionId"]]
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "a deploying share whose distribution is gone", state="failed")
    check("gone" in share["message"], f"says so: {share['message']}")
    share = share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke it", state="revoked")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})

    share = share_published_make(env, "revoking, gone")
    share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke", state="revoking")
    del cloudfront.distribution_by_id[share["distributionId"]]
    share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "a revoking share whose distribution is gone", state="revoked")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})

    share = share_published_make(env, "precondition")
    share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke", state="revoking")
    cloudfront.deploy_finish()
    cloudfront.fail_by_call["delete"] = "PreconditionFailed"
    share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "the deletion refused for an old etag: still revoking", state="revoking")
    cloudfront.fail_by_call.clear()
    cloudfront.change_outside(share["distributionId"])
    share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "after a change outside: the etag read again", state="revoked")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})

    share = share_published_make(env, "enabled again")
    share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke", state="revoking")
    cloudfront.distribution_by_id[share["distributionId"]]["config"]["Enabled"] = True
    cloudfront.deploy_finish()
    share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "turned on again outside: disabled again, still revoking", state="revoking")
    check(env.distribution_view(share["distributionId"])["isEnabled"] is False, "the distribution is off again")
    cloudfront.deploy_finish()
    share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "then deleted", state="revoked")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})

    share = share_published_make(env, "delete denied")
    share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke", state="revoking")
    cloudfront.deploy_finish()
    cloudfront.fail_by_call["delete"] = "AccessDenied"
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "the deletion denied", state="failed")
    check("deleting the distribution failed: AccessDenied" == share["message"], f"says which step: {share['message']}")
    cloudfront.fail_by_call.clear()
    share = share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke cleans it up: revoking again", state="revoking")
    cloudfront.deploy_finish()
    share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "and deleted", state="revoked")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})

    share = share_published_make(env, "invalidation fails")
    cloudfront.fail_by_call["invalidate"] = "TooManyInvalidationsInProgress"
    share = share_ok(env, "POST", "/share/revoke", {"shareId": share["shareId"]}, "revoke when the invalidation fails", state="revoking")
    cloudfront.fail_by_call.clear()
    check("invalidation" in share["message"], f"revoking all the same, with a message: {share['message']}")
    cloudfront.deploy_finish()
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get", state="revoked")
    check(share["message"] == "", "the message goes with the step")
    ok(env, "POST", "/share/remove", {"shareId": share["shareId"]})
    check(cloudfront.distribution_by_id == {} and env.object_key_list("share/") == [] and env.object_key_list("record/") == [],
          "nothing is left: no distribution, no file, no record")


def flow_local(env):
    ENVELOPE_COUNT[0] = 0
    state = {}
    flow_status(env)
    user_id = flow_account(env)
    flow_mfa(env)
    flow_envelope(env)
    flow_create_refused(env)
    flow_publish(env, user_id, state)
    flow_life(env, state)
    flow_count(env)
    flow_failed(env)
    step("one response format: every answer of the flow")
    check(ENVELOPE_COUNT[0] > 0, f"all {ENVELOPE_COUNT[0]} answers of the flow were {{ code, message, data }}, code an integer, no other key")


def flow_backend(env):
    """aws: the routes on a temp stack, one real share through a real
    distribution (deploying), revoked (its files gone, the distribution off).
    answers the published share (revoking)."""
    ENVELOPE_COUNT[0] = 0
    state = {}
    flow_status(env)
    user_id = flow_account(env)
    flow_mfa(env)
    step("a few refusals of share/create")
    refused(env, -1, 400, "index.html is the service's", "POST", "/share/create", {"title": "x", "fileList": [{"path": "index.html", "size": 1}]})
    refused(env, -10, 413, "a file larger than a file may be", "POST", "/share/create",
            {"title": "x", "fileList": [{"path": "data/big", "size": LIMIT_TEST["fileSizeMax"] + 1}]}, limit="fileSizeMax")
    share = flow_publish(env, user_id, state)
    share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get while cloudfront deploys")
    check(share["state"] in ("deploying", "ready"), f"deploying (or ready, when cloudfront was quick): {share['state']}")
    state["share"] = share
    return state


def flow_backend_revoke(env, state):
    share = flow_revoke_check(env, state["share"])
    listed = ok(env, "GET", "/share/list")["shareList"]
    check([one["state"] for one in listed] == ["revoking"], "listed revoking (cloudfront deploys the disabled distribution for minutes)")

    step("an uploading share removed at once")
    other, upload_by_path = share_create(env, "removed at once", {"data/a": b"abc"})
    file_send(env, upload_by_path, {"data/a": b"abc"})
    check(ok(env, "POST", "/share/remove", {"shareId": other["shareId"]}) == {}, "share/remove of an uploading share")
    check(env.object_key_list(f"share/{other['shareId']}/") == [], "its files are gone")
    refused(env, -3, 404, "and the share", "GET", "/share/get", {"shareId": other["shareId"]})
    step("one response format: every answer of the flow")
    check(ENVELOPE_COUNT[0] > 0, f"all {ENVELOPE_COUNT[0]} answers of the flow were {{ code, message, data }}, code an integer, no other key")
    return share
