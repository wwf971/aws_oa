# the storage contract exercised end to end, route by route
# (@react-doc/package/aws-utils/doc/storage-contract.md). the same flow runs
# against the service on in-memory stand-ins (test.py local) and against a
# temporary stack on aws (test.py backend): what differs is the FlowEnv the
# flow is handed.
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
#   env.download(url)                    the page GETs a signed url -> (http status, bytes)
#   env.object_key_list()                the keys of the bucket (to see what is left behind)
#   env.row_count()                      the rows of the table
#   env.limit, env.answer_inline_max     the limits the stack under test was given
#   env.is_notify                        the stack has the notification channel
#   env.channel_open(ticket)             a channel opened with a ticket -> a handle, or None
#                                        when the handshake is refused
#   env.channel_wait(handle, count, sec) the frames the channel got, until count or sec passed
#   env.channel_send(handle, frame)      a frame of the page -> the frame answering it
#   env.channel_close(handle)
#   env.call(..., header_dict=)          the headers of a request (X-Client-Instance-Id)
#
# every answer of every request of the flow goes through call(), which holds
# it against the one response format of the service: a json object
# { code, message, data }, code an integer, no other key (envelope_problem_get).

import base64
import hashlib
import threading

from aws_utils import TestFail, check, step

from storage_service import ROUTE_DICT

# the client instances of the flow (doc_page_impl_client_instance.md): two
# tabs of account a, and one of account b
INSTANCE_A1 = "a1a1a1a1a1a1a1a1"
INSTANCE_A2 = "a2a2a2a2a2a2a2a2"
INSTANCE_B = "b0b0b0b0b0b0b0b0"
NOTIFY_TOPIC_MAX_TEST = 4

# the limits of the stack under test: small, so reaching them is cheap.
# dataRowAutoMax is above the bytes the other sections write inline (at most
# 1200), so only flow_storage_preference has bytes between it and dataInlineMax
LIMIT_TEST = {
    "dataInlineMax": 2000,
    "dataRowAutoMax": 1500,
    "dataSizeMax": 60000,
    "requestListMax": 6,
    "spaceCountMax": 3,
    "spaceSizeMax": 150000,
    "itemMetaSizeMax": 40000,
}
ANSWER_INLINE_MAX_TEST = 3000
# uploads in parts in memory: small parts, so a few kilobytes make several of them
# (s3 itself refuses a part under 5 MB that is not the last: on aws the flow sends one part)
UPLOAD_PARTED_TEST = {
    "isEnabled": True, "partSizeMin": 1000, "partSizeDefault": 2000, "partSizeMax": 30000, "partCountMax": 40, "expireDay": 2,
}

SPACE = "cloud"
OWNER_REF = "frontend:w6abcdefghi"
OWNER_TYPE_ID = "cv.profile"

# the session of every token of the flow signed in at this time (the claim
# auth_time, unix seconds); the MFA times of a profile are set around it
AUTH_TIME_SEC = 1790000000
AUTH_TIME_MS = AUTH_TIME_SEC * 1000
MINUTE_MS = 60000


class FlowEnv:
    limit = LIMIT_TEST
    answer_inline_max = ANSWER_INLINE_MAX_TEST
    is_notify = False
    # the config of uploads in parts the service runs with ({ isEnabled: False }: off)
    upload_parted = UPLOAD_PARTED_TEST

    def call(self, method, path, args=None, user="a", header_dict=None):
        raise NotImplementedError

    def channel_open(self, ticket):
        raise NotImplementedError

    def channel_wait(self, handle, count, sec):
        raise NotImplementedError

    def channel_send(self, handle, frame):
        raise NotImplementedError

    def channel_close(self, handle):
        raise NotImplementedError

    def upload(self, url, header_map, data):
        raise NotImplementedError

    def download(self, url):
        raise NotImplementedError

    def object_key_list(self):
        raise NotImplementedError

    def object_tagged_list(self):
        """the objects of the bucket carrying the tag of an upload in parts"""
        raise NotImplementedError

    def row_count(self):
        raise NotImplementedError

    def profile_set(self, user, field_dict):
        raise NotImplementedError


def sha1(data):
    return hashlib.sha1(data).hexdigest()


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


def call(env, method, path, args=None, user="a", header_dict=None):
    """env.call, with the answer held against the response format."""
    status, answer = env.call(method, path, args, user, header_dict=header_dict)
    problem = envelope_problem_get(status, answer)
    if problem:
        raise TestFail(f"{method} {path} {args} (user {user}) is not answered as {{ code, message, data }}: {problem}: {answer}")
    ENVELOPE_COUNT[0] += 1
    return status, answer


def ok(env, method, path, args=None, user="a", header_dict=None):
    """a request that must be done: its data."""
    status, answer = call(env, method, path, args, user, header_dict)
    if status != 200 or answer.get("code") != 0:
        raise TestFail(f"{method} {path} {args} is not done: http {status} {answer}")
    return answer["data"]


def refused(env, code, http_status, text, method, path, args=None, user="a", header_dict=None, **data_expected):
    """a request that must be refused with that code and http status (and
    that data.reason / data.limit)."""
    status, answer = call(env, method, path, args, user, header_dict)
    is_ok = status == http_status and answer.get("code") == code
    for key, value in data_expected.items():
        is_ok = is_ok and (answer.get("data") or {}).get(key) == value
    expected = f"{code} / http {http_status}" + "".join(f" / {key} {value}" for key, value in data_expected.items())
    check(is_ok, f"{text}: {expected}" if is_ok else f"{text}: expected {expected}, got http {status} {answer}")
    return answer


def flow_run(env):
    state = {}
    ENVELOPE_COUNT[0] = 0
    flow_status(env)
    flow_account(env)
    flow_mfa(env)
    flow_envelope(env)
    flow_space(env)
    flow_partition(env, state)
    flow_item(env, state)
    flow_version(env, state)
    flow_lock(env, state)
    flow_record(env, state)
    flow_data_large(env, state)
    flow_upload_parted(env, state)
    flow_storage_preference(env)
    flow_limit(env, state)
    flow_group(env, state)
    flow_import(env, state)
    flow_concurrent(env, state)
    flow_remove_and_purge(env, state)
    flow_notify(env)
    step("one response format: every answer of the flow")
    check(ENVELOPE_COUNT[0] > 0, f"all {ENVELOPE_COUNT[0]} answers of the flow were {{ code, message, data }}, code an integer, no other key")


# ------------------------------------------------------------------- sections


def flow_status(env):
    step("status: answered without a token")
    data = ok(env, "GET", "/status", user=None)
    check(data["service"] == "react-doc-storage" and data["contractVersion"] == 1, "service and contractVersion")
    is_parted = bool(env.upload_parted.get("isEnabled"))
    api_set_list = ["item", "partition", "cache", "auth"] + (["notify"] if env.is_notify else []) + (["upload"] if is_parted else [])
    check(data["apiSetList"] == api_set_list, f"apiSetList, {'with' if env.is_notify else 'without'} notify, {'with' if is_parted else 'without'} upload: {data['apiSetList']}")
    if is_parted:
        check(data["upload"] == {key: env.upload_parted[key] for key in ("partSizeMin", "partSizeDefault", "partSizeMax", "partCountMax", "expireDay")},
              f"upload says the bounds of a part and how long a session lasts: {data['upload']}")
    else:
        check("upload" not in data, "no upload where the deployment has them off")
    check(data.get("clientInstanceHeader") == "X-Client-Instance-Id", "it says it takes the header of the client instance")
    auth = data["auth"]
    check(auth["kind"] == "cognito" and auth["region"] and auth["userPoolId"] and isinstance(auth["clientIdList"], list) and auth["clientIdList"],
          f"auth says the user pool the service trusts: {auth}")
    for name in ("dataInlineMax", "dataRowAutoMax", "dataSizeMax", "itemMetaSizeMax", "requestListMax", "spaceCountMax", "spaceSizeMax"):
        check(data["limit"].get(name) == env.limit[name], f"limit.{name} is the config of the deployment")
    limit_name_list = sorted(env.limit) + (["notifyTopicMax"] if env.is_notify else [])
    check(sorted(data["limit"]) == sorted(limit_name_list), f"and no other: {sorted(data['limit'])}")
    if env.is_notify:
        check(data["limit"]["notifyTopicMax"] == NOTIFY_TOPIC_MAX_TEST, "limit.notifyTopicMax")


def flow_account(env):
    step("who may ask")
    refused(env, -7, 401, "a request without a token", "GET", "/account", user=None)
    refused(env, -8, 403, "a token without the group", "GET", "/account", user="nogroup", reason="groupRequired")
    refused(env, -8, 403, "an account turned off", "GET", "/account", user="disabled", reason="accountDisabled")
    refused(env, -3, 404, "a route the service does not have", "GET", "/nothing/here")
    refused(env, -3, 404, "a read asked as a write", "POST", "/space/list", {})
    data = ok(env, "GET", "/account")
    check(isinstance(data["userId"], str) and data["userId"] != "" and "doc-storage" in data["groupList"], f"the account: {data['userId']}")
    check(data["usage"] == {"spaceCount": 0, "size": 0} and data["limit"] == ok(env, "GET", "/status", user=None)["limit"], "usage starts empty; the limits of /status")
    check(ok(env, "GET", "/account", user="b")["userId"] != data["userId"], "another token is another account")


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
    refused(env, -8, 403, "a write of it too", "POST", "/space/ensure", {"space": "mfa"}, user="mfa", reason="mfaSetupRequired")
    env.profile_set("mfa", {"mfa_required_time": AUTH_TIME_MS + MINUTE_MS, "mfa_enabled_time": AUTH_TIME_MS - 2 * MINUTE_MS})
    refused(env, -7, 401, "required after its session signed in", "GET", "/account", user="mfa", reason="mfaSignInRequired")
    env.profile_set("mfa", {"mfa_required_time": AUTH_TIME_MS - 2 * MINUTE_MS, "mfa_enabled_time": AUTH_TIME_MS + MINUTE_MS})
    refused(env, -7, 401, "its app turned on after its session signed in", "GET", "/space/list", user="mfa", reason="mfaSignInRequired")
    env.profile_set("mfa", {"mfa_enabled_time": AUTH_TIME_MS - MINUTE_MS})
    check(ok(env, "GET", "/account", user="mfa")["userId"] == data["userId"], "a session signed in after both (it passed MFA): served")
    env.profile_set("mfa", {"mfa_enabled_time": 0})
    refused(env, -8, 403, "its app reset (mfa/reset): still required, refused until an app is on again", "GET", "/account",
            user="mfa", reason="mfaSetupRequired")
    env.profile_set("mfa", {"status": "disabled"})
    refused(env, -8, 403, "turned off as well: the disabled check comes first", "GET", "/account", user="mfa", reason="accountDisabled")
    env.profile_set("mfa", {"status": "active", "mfa_required": False, "mfa_required_time": 0})
    check(ok(env, "GET", "/account", user="mfa")["userId"] == data["userId"], "the requirement lifted: served again")
    check(ok(env, "GET", "/status", user=None)["service"] == "react-doc-storage", "and /status never asks")


def flow_envelope(env):
    """every route, asked in every way that goes wrong and in one that goes
    right, answers the one format (call() holds each answer against it)."""
    step("one response format: every route, whatever is asked")
    identity = {"space": "walk", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    place = {"space": "walk", "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}
    item = ok(env, "POST", "/item/create", dict(place, lang="md", text="walk", record={"key": "walk-1", "kind": "note"}))["item"]
    # arguments most routes get somewhere with; a route they do not fit refuses them
    args_fit = dict(
        place, itemId=item["itemId"], versionId="head", isLocked=False, groupPath="g", lang="md", text="more",
        hashBase="x", label="walk", key="walk-1", keyList=["walk-1"], versionMetadata={}, dependencyList=[],
        dependency={"type": "source", "path": "~r/a"}, groupPathFrom="g", groupPathTo="h", size=10,
        requestList=[{"itemId": item["itemId"]}], revisionKnown=0,
    )
    args_list = [
        ({}, "a"), (args_fit, "a"), (dict(place, itemId="w4zzzzzzzzz", versionId="w4zzzzzzzzz", key="none"), "a"),
        ({"space": 5, "partitionId": ["x"], "itemId": {"a": 1}}, "a"), (args_fit, None), (args_fit, "nogroup"),
        (args_fit, "disabled"),
    ]
    route_list = sorted(ROUTE_DICT)
    # the routes that end the walk for the others are asked last
    route_list.sort(key=lambda route: route[1] in ("/partition/delete", "/space/delete"))
    for method, path in route_list:
        code_list = [call(env, method, path, args, user)[1]["code"] for args, user in args_list]
        check(len(code_list) == len(args_list), f"{method} {path}: {len(args_list)} answers in the format, codes {code_list}")
    check(len(route_list) == len(ROUTE_DICT) and len(route_list) >= 35, f"every route of the service was asked: {len(route_list)}")

    refused(env, -3, 404, "a route the service does not have", "GET", "/nothing/here")
    refused(env, -3, 404, "the method a route is not asked with", "GET", "/item/create", place)
    for body in (["a", "list"], "a text", 5, None):
        status, answer = call(env, "POST", "/item/create", body)
        check(status == 400 and answer["code"] == -1 or body is None, f"a body that is {type(body).__name__}, no mapping: in the format, code {answer['code']}")

    # a failure nobody foresaw, made on purpose: the claims of this token
    # make the service itself fail, on every route but the one without a token
    for method, path in route_list:
        if path == "/status":
            continue
        status, answer = call(env, method, path, args_fit, "broken")
        if status != 500 or answer["code"] >= 0 or "message" not in answer:
            raise TestFail(f"{method} {path} failing inside: expected http 500 and a negative code in the format, got http {status} {answer}")
    check(True, f"a failure inside the service, on each of the {len(route_list) - 1} routes with a token: http 500, a negative code, in the format")

    data = ok(env, "POST", "/space/delete", {"space": "walk", "isPurged": True}) if call(env, "GET", "/space/get", {"space": "walk"})[0] == 200 else {}
    check(data == {} and ok(env, "GET", "/account")["usage"] == {"spaceCount": 0, "size": 0}, "the walk left nothing behind")


def flow_space(env):
    step("spaces")
    refused(env, -3, 404, "a space the account does not have", "GET", "/space/get", {"space": SPACE})
    check(ok(env, "GET", "/partition/list", {"space": SPACE}) == {"partitionList": []}, "a read of a missing space answers nothing there")
    check(ok(env, "GET", "/space/list") == {"spaceList": []}, "no space yet")
    refused(env, -1, 400, "a key out of its grammar", "POST", "/space/ensure", {"space": "Not A Key"})
    refused(env, -1, 400, "a key longer than 64", "POST", "/space/ensure", {"space": "a" * 65})
    refused(env, -1, 400, "no space named", "GET", "/space/get", {})
    refused(env, -3, 404, "the label of a missing space", "POST", "/space/meta/set", {"space": SPACE, "label": "x"})
    data = ok(env, "POST", "/space/ensure", {"space": SPACE, "label": "Cloud", "timeZone": "+09"})
    space = data["space"]
    check(data["isCreated"] is True and space["key"] == SPACE and space["label"] == "Cloud", "the space is made")
    check(space["partitionCount"] == 0 and space["itemCount"] == 0 and space["size"] == 0 and space["spaceId"], "it is empty")
    check(space["timeCreated"].endswith("+09") and len(space["timeCreated"]) == 20, f"its time is in the zone the write names: {space['timeCreated']}")
    refused(env, -1, 400, "a zone out of its grammar", "POST", "/space/ensure", {"space": SPACE, "timeZone": "JST"})
    data = ok(env, "POST", "/space/ensure", {"space": SPACE, "label": "other"})
    check(data["isCreated"] is False and data["space"] == space, "ensuring it again answers the same space")
    check(ok(env, "POST", "/space/meta/set", {"space": SPACE, "label": "My cloud"})["space"]["label"] == "My cloud", "the label is set")
    check(ok(env, "GET", "/space/get", {"space": SPACE})["space"]["label"] == "My cloud", "and read back")
    ok(env, "POST", "/space/ensure", {"space": "second"})
    ok(env, "POST", "/space/ensure", {"space": "third.one_x-1"})
    refused(env, -10, 413, "one space more than the account may have", "POST", "/space/ensure", {"space": "fourth"}, limit="spaceCountMax")
    check([one["key"] for one in ok(env, "GET", "/space/list")["spaceList"]] == [SPACE, "second", "third.one_x-1"], "the spaces of the account")
    check(ok(env, "GET", "/account")["usage"]["spaceCount"] == 3, "the account counts its spaces")
    check(ok(env, "POST", "/space/delete", {"space": "second"}) == {}, "an empty space is deleted")
    ok(env, "POST", "/space/delete", {"space": "third.one_x-1"})
    refused(env, -3, 404, "deleting it again", "POST", "/space/delete", {"space": "second"})
    check(ok(env, "GET", "/account")["usage"]["spaceCount"] == 1, "and no longer counted")
    check(ok(env, "GET", "/space/list", user="b") == {"spaceList": []}, "another account sees none of them")


def flow_partition(env, state):
    step("partitions")
    identity = {"space": SPACE, "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    refused(env, -1, 400, "a partition name out of its grammar", "POST", "/partition/create", dict(identity, partition="re al"))
    refused(env, -1, 400, "an ownerRef that is no reference", "POST", "/partition/create", dict(identity, ownerRef="noref"))
    refused(env, -1, 400, "a missing ownerTypeId", "POST", "/partition/create", {"space": SPACE, "ownerRef": OWNER_REF, "partition": "real"})
    data = ok(env, "POST", "/partition/create", identity)
    partition = data["partition"]
    check(data["isCreated"] is True and partition["revision"] == 0 and not partition["isDeleted"], "the partition is made, revision 0")
    check(partition["ownerRef"] == OWNER_REF and partition["ownerTypeId"] == OWNER_TYPE_ID and partition["partition"] == "real", "with its identity")
    check(partition["itemCount"] == 0 and partition["size"] == 0 and partition["timeCreated"].endswith("+00"), "empty; times in +00 when no zone is named")
    data = ok(env, "POST", "/partition/create", identity)
    check(data["isCreated"] is False and data["partition"] == partition, "the same identity answers the same partition")
    place = {"space": SPACE, "partitionId": partition["partitionId"]}
    state["place"] = place

    data = ok(env, "POST", "/partition/create", dict(identity, space="made-by-partition", partition="example"))
    check(data["isCreated"] is True, "partition/create makes the space when it is missing")
    check(ok(env, "GET", "/space/get", {"space": "made-by-partition"})["space"]["partitionCount"] == 1, "the space counts its partition")
    refused(env, -1, 400, "a space that holds a partition is not deleted", "POST", "/space/delete", {"space": "made-by-partition"})
    check(ok(env, "POST", "/space/delete", {"space": "made-by-partition", "isPurged": True}) == {}, "unless isPurged")
    refused(env, -3, 404, "the purged space", "GET", "/space/get", {"space": "made-by-partition"})

    other = ok(env, "POST", "/partition/create", dict(identity, partition="example"))["partition"]
    state["placeOther"] = {"space": SPACE, "partitionId": other["partitionId"]}
    check(sorted(one["partition"] for one in ok(env, "GET", "/partition/list", {"space": SPACE})["partitionList"]) == ["example", "real"], "the partitions of the space")

    data = ok(env, "GET", "/partition/get", place)
    check(data["isSame"] is False and data["recordList"] == [] and data["itemList"] == [] and data["partition"] == partition, "the index of an empty partition")
    data = ok(env, "GET", "/partition/get", dict(place, revisionKnown=0))
    check(data == {"partition": partition, "isSame": True}, "with the revision known: isSame, and nothing else")
    refused(env, -3, 404, "a partition the space does not have", "GET", "/partition/get", dict(place, partitionId="w4zzzzzzzzz"))
    refused(env, -1, 400, "a partition id out of its grammar", "GET", "/partition/get", dict(place, partitionId="NOT AN ID"))

    step("partitions: one account never reaches the data of another")
    refused(env, -3, 404, "the partition id of another account, same space key", "GET", "/partition/get", place, user="b")
    refused(env, -3, 404, "a write into it", "POST", "/item/create", dict(place, lang="md", text="x"), user="b")
    check(ok(env, "GET", "/space/list", user="b") == {"spaceList": []}, "a refused write makes no space")
    data_b = ok(env, "POST", "/partition/create", identity, user="b")
    check(data_b["isCreated"] is True and data_b["partition"]["partitionId"] != partition["partitionId"], "the same identity in another account is another partition")
    refused(env, -3, 404, "the partition id of b asked by a", "GET", "/partition/get", {"space": SPACE, "partitionId": data_b["partition"]["partitionId"]})
    state["placeB"] = {"space": SPACE, "partitionId": data_b["partition"]["partitionId"]}

    step("partitions: rename, delete, restore")
    renamed = ok(env, "POST", "/partition/rename", dict(place, partition="real-2"))["partition"]
    check(renamed["partition"] == "real-2" and renamed["revision"] == 1, "the partition is renamed; the revision grows")
    refused(env, -1, 400, "a name another partition of the object has", "POST", "/partition/rename", dict(place, partition="example"))
    check(ok(env, "POST", "/partition/create", identity)["isCreated"] is True, "the old name is free again")
    ok(env, "POST", "/partition/delete", dict({"space": SPACE, "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}, isPurged=True))
    ok(env, "POST", "/partition/rename", dict(place, partition="real"))
    deleted = ok(env, "POST", "/partition/delete", place)["partition"]
    check(deleted["isDeleted"] is True and deleted["revision"] == 3, "the partition is marked deleted")
    check({one["partition"]: one["isDeleted"] for one in ok(env, "GET", "/partition/list", {"space": SPACE})["partitionList"]} == {"real": True, "example": False},
          "and still listed")
    refused(env, -1, 400, "a write into a deleted partition", "POST", "/item/create", dict(place, lang="md", text="x"))
    check(ok(env, "GET", "/partition/get", place)["partition"]["isDeleted"] is True, "it is still read")
    restored = ok(env, "POST", "/partition/restore", place)["partition"]
    check(restored["isDeleted"] is False and restored["revision"] == 4, "and comes back")
    check(ok(env, "POST", "/partition/restore", place)["partition"]["revision"] == 4, "restoring what is not deleted writes nothing")
    state["revision"] = 4


def revision_step(env, state, data, text):
    """every write answers the revision of the partition after it: one more."""
    state["revision"] += 1
    check(data["revision"] == state["revision"], f"{text}: the revision is {state['revision']}")


def item_read(env, place, item_id, version_id=None):
    """one version by item/get/list: (item, version)."""
    request = {"itemId": item_id}
    if version_id is not None:
        request["versionId"] = version_id
    answer = ok(env, "POST", "/item/get/list", dict(place, requestList=[request]))["answerList"][0]
    if answer["code"] != 0:
        raise TestFail(f"item/get/list {request}: {answer}")
    return answer["data"]["item"], answer["data"]["version"]


def flow_item(env, state):
    step("items: create")
    place = state["place"]
    text = "name: Dune\nauthor: Frank Herbert\n"
    refused(env, -1, 400, "no lang", "POST", "/item/create", dict(place, text=text))
    refused(env, -1, 400, "no data", "POST", "/item/create", dict(place, lang="yaml"))
    refused(env, -1, 400, "data said twice", "POST", "/item/create", dict(place, lang="yaml", text=text, dataBase64="eA=="))
    refused(env, -1, 400, "base64 that is none", "POST", "/item/create", dict(place, lang="yaml", dataBase64="***"))
    refused(env, -1, 400, "a name", "POST", "/item/create", dict(place, lang="yaml", text=text, name="hero"))
    refused(env, -3, 404, "a partition the space does not have", "POST", "/item/create", dict(place, partitionId="w4zzzzzzzzz", lang="yaml", text=text))
    data = ok(env, "POST", "/item/create", dict(
        place, lang="yaml", text=text, note="first", groupPath="book", timeZone="+09",
        component={"name": "Book"}, owner={"ref": OWNER_REF}, dependencyList=[{"type": "source", "path": "~cv/img/dune.png"}],
        versionMetadata={"engine": "1.2"},
    ))
    revision_step(env, state, data, "item/create")
    item, version = data["item"], data["version"]
    state["itemId"] = item["itemId"]
    check(item["name"] == "" and item["lang"] == "yaml" and item["contentType"] == "text/yaml" and item["fileExt"] == "yaml", "no name; contentType and fileExt from lang")
    check(item["groupPath"] == "book" and item["component"] == {"name": "Book"} and item["owner"] == {"ref": OWNER_REF}, "place, component, owner")
    check(item["versionIdHead"] == version["versionId"] and not item["isDeleted"] and not item["isLocked"], "the first version is the head")
    check(item["revision"] == state["revision"], "the item carries the revision of the write that made it")
    check(version == {"versionId": version["versionId"], "size": len(text), "hash": sha1(text.encode()), "isText": True, "metadata": {"engine": "1.2"}},
          "the version: size, sha1, text, metadata")
    check(item["versionList"] == [{
        "versionId": version["versionId"], "versionIdPrevList": [], "time": item["timeCreated"], "note": "first",
        "size": len(text), "hash": sha1(text.encode()), "isLocked": False,
        "dependencyList": [{"type": "source", "path": "~cv/img/dune.png"}], "dataPlace": "database",
    }], "the version list of the item, without data; small bytes of an item without a preference are in the database")
    check(item["storagePreference"] == "", "an item made without a preference has ''")
    user_id = ok(env, "GET", "/account")["userId"]
    check(item["eventList"] == [{"eventType": "create", "time": item["timeCreated"], "versionId": version["versionId"], "userId": user_id}],
          "one event create, with the user id of the account")
    check(item["timeCreated"].endswith("+09"), "the times of the item are in the zone the write names")

    step("items: read")
    item_read_back, version_read = item_read(env, place, item["itemId"])
    check(item_read_back == item, "item/get/list answers the same item")
    check(version_read == dict(version, text=text), "and the version with its text")
    for version_id in ("head", "", version["versionId"]):
        check(item_read(env, place, item["itemId"], version_id)[1]["versionId"] == version["versionId"], f'versionId {version_id!r} names the head')
    answer_list = ok(env, "POST", "/item/get/list", dict(place, requestList=[
        {"itemId": "w4zzzzzzzzz", "versionId": "head"}, {"itemId": item["itemId"], "versionId": "w4zzzzzzzzz"},
        {"itemId": "NOT AN ID"}, {"itemId": item["itemId"], "versionId": "head"},
    ]))["answerList"]
    check([one["code"] for one in answer_list] == [-3, -3, -1, 0], "each request of a list is answered on its own")
    refused(env, -3, 404, "an item id of another account", "POST", "/item/get/list", dict(state["placeB"], requestList=[{"itemId": item["itemId"]}]))
    answer_list = ok(env, "POST", "/item/get/list", dict(state["placeB"], requestList=[{"itemId": item["itemId"]}]), user="b")["answerList"]
    check(answer_list[0]["code"] == -3, "an item id of another partition is not found, in one's own partition too")
    data = ok(env, "GET", "/partition/get", place)
    check(data["itemList"] == [item] and data["partition"]["itemCount"] == 1 and data["partition"]["size"] == len(text), "the index has the item; the partition counts it")
    check(data["partition"]["revision"] == state["revision"] and data["partition"]["timeUpdated"].endswith("+09"), "and has the revision of the write")
    check(ok(env, "GET", "/partition/get", dict(place, revisionKnown=state["revision"] - 1))["isSame"] is False, "an older revision known: the index is answered")

    step("items: binary data, ids brought")
    data_binary = b"\x89PNG\r\n\x1a\n\x00\xff"
    data = ok(env, "POST", "/item/create", dict(place, lang="", contentType="image/png", fileExt="png", itemId="w4aaaaaaaaa", versionId="w4bbbbbbbbb",
                                               dataBase64=base64.b64encode(data_binary).decode()))
    revision_step(env, state, data, "item/create with ids")
    check(data["item"]["itemId"] == "w4aaaaaaaaa" and data["version"]["versionId"] == "w4bbbbbbbbb", "the ids the request brings are used")
    revision_binary = data["revision"]
    check(data["version"]["isText"] is False and data["version"]["hash"] == sha1(data_binary), "bytes that are not utf-8 are not text")
    version_read = item_read(env, place, "w4aaaaaaaaa")[1]
    check(base64.b64decode(version_read["dataBase64"]) == data_binary and "text" not in version_read, "and are read back as dataBase64")
    refused(env, -1, 400, "an item id the partition has", "POST", "/item/create", dict(place, lang="", itemId="w4aaaaaaaaa", text="x"))
    data = ok(env, "POST", "/item/create", dict(place, lang="md", text="a\u0000b"))
    revision_step(env, state, data, "item/create with a NUL")
    check(data["version"]["isText"] is False, "text with a NUL character is not a text version")
    state["itemIdNul"] = data["item"]["itemId"]

    step("items: update")
    item_id = item["itemId"]
    text_2 = text + "year: 1965\n"
    refused(env, -2, 409, "a hashBase that is not the head's", "POST", "/item/update", dict(place, itemId=item_id, hashBase=sha1(b"other"), text=text_2))
    refused(env, -2, 409, "no hashBase", "POST", "/item/update", dict(place, itemId=item_id, text=text_2))
    refused(env, -3, 404, "an item the partition does not have", "POST", "/item/update", dict(place, itemId="w4zzzzzzzzz", hashBase="x", text=text_2))
    check(ok(env, "GET", "/partition/get", dict(place, revisionKnown=state["revision"]))["isSame"] is True, "a refused write leaves the revision")
    data = ok(env, "POST", "/item/update", dict(place, itemId=item_id, hashBase=sha1(text.encode()), text=text_2))
    revision_step(env, state, data, "item/update")
    check(data["version"]["versionId"] == version["versionId"] and data["version"]["hash"] == sha1(text_2.encode()), "without a mode the head is rewritten in place")
    check(data["version"]["metadata"] == {"engine": "1.2"} and data["item"]["versionList"][0]["note"] == "first", "metadata and note are kept")
    check(data["item"]["eventList"][-1]["eventType"] == "updateInPlace" and data["item"]["revision"] == state["revision"], "event updateInPlace; the item has the new revision")
    check(data["item"]["eventList"][-1]["time"].endswith("+00"), "a write that names no zone writes its time in +00")
    check(item_read(env, place, item_id)[1]["text"] == text_2, "the new text is read back")
    revision_by_id = {one["itemId"]: one["revision"] for one in ok(env, "GET", "/partition/get", place)["itemList"]}
    check(revision_by_id["w4aaaaaaaaa"] == revision_binary and revision_by_id[item_id] == state["revision"],
          "in the index, an item no write touched keeps its revision; the one written has the new one")

    text_3 = text_2 + "pages: 412\n"
    data = ok(env, "POST", "/item/update", dict(place, itemId=item_id, hashBase=sha1(text_2.encode()), text=text_3, mode="newVersion", note="second"))
    revision_step(env, state, data, "item/update as a new version")
    version_2 = data["version"]
    check(version_2["versionId"] != version["versionId"] and data["item"]["versionIdHead"] == version_2["versionId"], "a new version is made and becomes the head")
    check(data["item"]["versionList"][1]["versionIdPrevList"] == [version["versionId"]] and data["item"]["versionList"][1]["note"] == "second", "made from the former head")
    check(version_2["metadata"] == {"engine": "1.2"} and data["item"]["versionList"][1]["dependencyList"] == [{"type": "source", "path": "~cv/img/dune.png"}],
          "it keeps the metadata and the dependencies of the head")
    check(item_read(env, place, item_id, version["versionId"])[1]["text"] == text_2, "the former version keeps its bytes")
    state.update({"versionId1": version["versionId"], "versionId2": version_2["versionId"], "text2": text_2, "text3": text_3})

    step("items: metadata, place, deletion mark")
    data = ok(env, "POST", "/item/meta/set", dict(place, itemId=item_id, lang="json", contentType="application/json", saveMode="newVersion", component=None))
    revision_step(env, state, data, "item/meta/set")
    check(data["item"]["lang"] == "json" and data["item"]["contentType"] == "application/json" and data["item"]["fileExt"] == "yaml", "lang and contentType change, fileExt stays")
    check(data["item"]["saveMode"] == "newVersion" and "component" not in data["item"] and data["item"]["owner"] == {"ref": OWNER_REF}, "saveMode set, component removed, owner kept")
    check(data["item"]["eventList"][-1]["eventType"] == "metaSet", "event metaSet")
    refused(env, -1, 400, "an unknown saveMode", "POST", "/item/meta/set", dict(place, itemId=item_id, saveMode="sometimes"))
    refused(env, -1, 400, "a name", "POST", "/item/meta/set", dict(place, itemId=item_id, name="hero"))
    text_4 = text_3 + "lang: en\n"
    data = ok(env, "POST", "/item/update", dict(place, itemId=item_id, hashBase=sha1(text_3.encode()), text=text_4))
    revision_step(env, state, data, "item/update with the saveMode of the item")
    check(len(data["item"]["versionList"]) == 3, "the saveMode of the item decides when the update names no mode")
    state.update({"versionId3": data["version"]["versionId"], "text4": text_4})
    data = ok(env, "POST", "/item/meta/set", dict(place, itemId=item_id, saveMode=None))
    revision_step(env, state, data, "item/meta/set saveMode null")
    check("saveMode" not in data["item"], "saveMode null removes it")

    data = ok(env, "POST", "/item/move", dict(place, itemId=item_id, groupPath="book/sci-fi"))
    revision_step(env, state, data, "item/move")
    event = data["item"]["eventList"][-1]
    check(data["item"]["groupPath"] == "book/sci-fi" and event["eventType"] == "move" and event["placeFrom"] == "book" and event["placeTo"] == "book/sci-fi",
          "the item moves; event move with from and to")
    data = ok(env, "POST", "/item/move", dict(place, itemId=item_id, groupPath="/book/sci-fi/"))
    check(data["revision"] == state["revision"] and data["item"]["revision"] == state["revision"], "a move to the same place writes nothing")
    refused(env, -1, 400, "a group out of its grammar", "POST", "/item/move", dict(place, itemId=item_id, groupPath="a/../b"))
    refused(env, -1, 400, "no groupPath", "POST", "/item/move", dict(place, itemId=item_id))

    data = ok(env, "POST", "/item/delete", dict(place, itemId=item_id))
    revision_step(env, state, data, "item/delete")
    check(data["item"]["isDeleted"] is True and data["item"]["eventList"][-1]["eventType"] == "delete", "the deletion mark")
    refused(env, -1, 400, "an update of a deleted item", "POST", "/item/update", dict(place, itemId=item_id, hashBase=sha1(text_4.encode()), text="x"))
    check(item_read(env, place, item_id)[1]["text"] == text_4, "a deleted item is still read")
    data = ok(env, "POST", "/item/restore", dict(place, itemId=item_id))
    revision_step(env, state, data, "item/restore")
    check(data["item"]["isDeleted"] is False and data["item"]["eventList"][-1]["eventType"] == "restore", "the mark is undone")


def flow_version(env, state):
    step("versions: checkout, delete, metadata, dependencies")
    place, item_id = state["place"], state["itemId"]
    v1, v2, v3 = state["versionId1"], state["versionId2"], state["versionId3"]
    refused(env, -1, 400, "the head", "POST", "/version/delete", dict(place, itemId=item_id, versionId=v3))
    refused(env, -1, 400, 'the head named "head"', "POST", "/version/delete", dict(place, itemId=item_id, versionId="head"))
    refused(env, -3, 404, "a version the item does not have", "POST", "/version/delete", dict(place, itemId=item_id, versionId="w4zzzzzzzzz"))
    refused(env, -1, 400, "no versionId", "POST", "/version/checkout", dict(place, itemId=item_id))
    data = ok(env, "POST", "/version/delete", dict(place, itemId=item_id, versionId=v2))
    revision_step(env, state, data, "version/delete")
    version_list = data["item"]["versionList"]
    check([one["versionId"] for one in version_list] == [v1, v3] and version_list[1]["versionIdPrevList"] == [v1],
          "the version is gone; the version made from it names its predecessor")
    check(data["item"]["eventList"][-1] == dict(data["item"]["eventList"][-1], eventType="versionDelete", versionId=v2), "event versionDelete")
    answer = ok(env, "POST", "/item/get/list", dict(place, requestList=[{"itemId": item_id, "versionId": v2}]))["answerList"][0]
    check(answer["code"] == -3, "its data is not read any more")
    check(ok(env, "GET", "/partition/get", place)["partition"]["size"] == sum(one["size"] for one in version_list) + 10 + 3, "the partition no longer counts its bytes")

    data = ok(env, "POST", "/version/checkout", dict(place, itemId=item_id, versionId=v1))
    revision_step(env, state, data, "version/checkout")
    check(data["item"]["versionIdHead"] == v1 and data["item"]["eventList"][-1]["eventType"] == "checkout", "the head moves to an older version")
    check(item_read(env, place, item_id, "head")[1]["text"] == state["text2"], '"head" now reads that version')
    data = ok(env, "POST", "/version/checkout", dict(place, itemId=item_id, versionId=v3))
    revision_step(env, state, data, "version/checkout back")

    data = ok(env, "POST", "/version/metadata/set", dict(place, itemId=item_id, versionId="head", versionMetadata={"range": "A1:B2"}))
    revision_step(env, state, data, "version/metadata/set")
    check(data["version"]["versionId"] == v3 and data["version"]["metadata"] == {"range": "A1:B2"}, 'the metadata of "head" is replaced')
    check(data["item"]["eventList"][-1]["eventType"] == "versionMetadataSet" and data["item"]["revision"] == state["revision"], "event versionMetadataSet; the item has the new revision")
    check(item_read(env, place, item_id, v1)[1]["metadata"] == {"engine": "1.2"}, "the metadata of another version is its own")
    refused(env, -1, 400, "metadata that is no mapping", "POST", "/version/metadata/set", dict(place, itemId=item_id, versionId=v3, versionMetadata=[1]))

    dependency = {"type": "asset", "itemId": "w4aaaaaaaaa"}
    data = ok(env, "POST", "/dependency/add", dict(place, itemId=item_id, versionId="head", dependency=dependency))
    revision_step(env, state, data, "dependency/add")
    check(data["item"]["versionList"][1]["dependencyList"] == [{"type": "source", "path": "~cv/img/dune.png"}, dependency], "the dependency is added")
    data = ok(env, "POST", "/dependency/add", dict(place, itemId=item_id, versionId=v3, dependency=dict(dependency, versionId="head")))
    check(data["revision"] == state["revision"], "the same dependency again writes nothing")
    data = ok(env, "POST", "/dependency/remove", dict(place, itemId=item_id, versionId=v3, dependency={"type": "source", "path": "~cv/img/dune.png"}))
    revision_step(env, state, data, "dependency/remove")
    check(data["item"]["versionList"][1]["dependencyList"] == [dependency], "a dependency is removed")
    data = ok(env, "POST", "/dependency/set", dict(place, itemId=item_id, versionId=v3, dependencyList=[]))
    revision_step(env, state, data, "dependency/set")
    check(data["item"]["versionList"][1]["dependencyList"] == [] and data["item"]["eventList"][-1]["eventType"] == "dependencySet", "the list is replaced; event dependencySet")
    refused(env, -1, 400, "a dependency out of its grammar", "POST", "/dependency/add", dict(place, itemId=item_id, versionId=v3, dependency={"type": "source", "path": "img.png"}))


def flow_lock(env, state):
    step("locks")
    place, item_id = state["place"], state["itemId"]
    v1, v3 = state["versionId1"], state["versionId3"]
    hash_head = sha1(state["text4"].encode())
    data = ok(env, "POST", "/version/lock/set", dict(place, itemId=item_id, versionId="head", isLocked=True))
    revision_step(env, state, data, "version/lock/set")
    check(data["item"]["versionList"][1]["isLocked"] is True and data["item"]["eventList"][-1] == dict(data["item"]["eventList"][-1], eventType="lock", versionId=v3),
          "the head version is locked; event lock with the version")
    check(ok(env, "POST", "/version/lock/set", dict(place, itemId=item_id, versionId=v3, isLocked=True))["revision"] == state["revision"], "locking it again writes nothing")
    refused(env, -1, 400, "a locked head rewritten in place", "POST", "/item/update", dict(place, itemId=item_id, hashBase=hash_head, text="x"))
    refused(env, -1, 400, "other metadata for a locked version", "POST", "/version/metadata/set", dict(place, itemId=item_id, versionId=v3, versionMetadata={}))
    ok(env, "POST", "/version/checkout", dict(place, itemId=item_id, versionId=v1))
    state["revision"] += 1
    refused(env, -1, 400, "a locked version deleted", "POST", "/version/delete", dict(place, itemId=item_id, versionId=v3))
    ok(env, "POST", "/version/checkout", dict(place, itemId=item_id, versionId=v3))
    state["revision"] += 1
    refused(env, -1, 400, "isLocked that is neither true nor false", "POST", "/version/lock/set", dict(place, itemId=item_id, versionId=v3, isLocked="yes"))
    data = ok(env, "POST", "/version/lock/set", dict(place, itemId=item_id, versionId=v3, isLocked=False))
    revision_step(env, state, data, "version/lock/set false")
    check(data["item"]["eventList"][-1]["eventType"] == "unlock", "event unlock")

    data = ok(env, "POST", "/item/lock/set", dict(place, itemId=item_id, isLocked=True))
    revision_step(env, state, data, "item/lock/set")
    check(data["item"]["isLocked"] is True and data["item"]["eventList"][-1]["eventType"] == "lock" and "versionId" not in data["item"]["eventList"][-1], "the item is locked")
    check(ok(env, "POST", "/item/lock/set", dict(place, itemId=item_id, isLocked=True))["revision"] == state["revision"], "locking it again writes nothing")
    for path, args in (
        ("/item/update", {"hashBase": hash_head, "text": "x"}),
        ("/item/meta/set", {"lang": "md"}),
        ("/item/move", {"groupPath": "elsewhere"}),
        ("/item/delete", {}),
        ("/item/restore", {}),
        ("/item/remove", {}),
        ("/version/checkout", {"versionId": v1}),
        ("/version/delete", {"versionId": v1}),
        ("/version/lock/set", {"versionId": v1, "isLocked": True}),
        ("/version/metadata/set", {"versionId": v1, "versionMetadata": {}}),
        ("/dependency/set", {"versionId": v1, "dependencyList": []}),
    ):
        refused(env, -1, 400, f"a locked item: {path}", "POST", path, dict(place, itemId=item_id, **args))
    check(ok(env, "GET", "/partition/get", dict(place, revisionKnown=state["revision"]))["isSame"] is True, "nothing of it was written")
    check(item_read(env, place, item_id)[1]["text"] == state["text4"], "a locked item is still read")
    data = ok(env, "POST", "/item/lock/set", dict(place, itemId=item_id, isLocked=False))
    revision_step(env, state, data, "item/lock/set false")
    check(data["item"]["isLocked"] is False and data["item"]["eventList"][-1]["eventType"] == "unlock", "a locked item accepts its unlocking")


def flow_record(env, state):
    step("records")
    place, item_id = state["place"], state["itemId"]
    data = ok(env, "POST", "/item/create", dict(place, lang="md", text="# Neuromancer\n", groupPath="book",
                                               record={"key": "book-2", "kind": "book", "name": "Neuromancer", "pathList": ["/book/sci-fi/neuromancer"]}))
    revision_step(env, state, data, "item/create with a record")
    item_id_2 = data["item"]["itemId"]
    check(data["record"] == {"key": "book-2", "kind": "book", "itemId": item_id_2, "name": "Neuromancer", "pathList": ["/book/sci-fi/neuromancer"]},
          "the item is made and recorded in one write")
    count = ok(env, "GET", "/partition/get", place)["partition"]["itemCount"]
    refused(env, -1, 400, "a key the partition has", "POST", "/item/create", dict(place, lang="md", text="x", record={"key": "book-2", "kind": "book"}))
    refused(env, -1, 400, "a key out of its grammar", "POST", "/item/create", dict(place, lang="md", text="x", record={"key": "-bad key", "kind": "book"}))
    data = ok(env, "GET", "/partition/get", place)
    check(data["partition"]["itemCount"] == count and data["partition"]["revision"] == state["revision"], "a refused record makes no item either")

    refused(env, -3, 404, "a key the partition does not have, no item named", "POST", "/record/set", dict(place, key="book-1", name="Dune"))
    refused(env, -3, 404, "a record of an item the partition does not have", "POST", "/record/set", dict(place, key="book-1", itemId="w4zzzzzzzzz"))
    refused(env, -1, 400, "a second record of an item", "POST", "/record/set", dict(place, key="book-9", kind="book", itemId=item_id_2))
    data = ok(env, "POST", "/record/set", dict(place, key="book-1", kind="book", itemId=item_id, name="Dune", pathList=["/book/sci-fi/dune", "/author/frank-herbert/dune", "/book/sci-fi/dune"]))
    revision_step(env, state, data, "record/set with itemId")
    check(data["record"] == {"key": "book-1", "kind": "book", "itemId": item_id, "name": "Dune", "pathList": ["/book/sci-fi/dune", "/author/frank-herbert/dune"]},
          "a new record of an existing item; each path once")
    check(item_read(env, place, item_id)[0]["revision"] < state["revision"], "recording an item does not touch the item: its revision stays")
    refused(env, -1, 400, "the key of another item", "POST", "/record/set", dict(place, key="book-1", itemId=item_id_2))
    data = ok(env, "POST", "/record/set", dict(place, key="book-1", name=None))
    revision_step(env, state, data, "record/set name null")
    check(data["record"] == {"key": "book-1", "kind": "book", "itemId": item_id, "pathList": ["/book/sci-fi/dune", "/author/frank-herbert/dune"]}, "name: null removes the name; the rest stays")
    data = ok(env, "POST", "/record/set", dict(place, key="book-1", kind="novel", name="Dune", pathList=[]))
    revision_step(env, state, data, "record/set kind, name, pathList")
    check(data["record"] == {"key": "book-1", "kind": "novel", "itemId": item_id, "name": "Dune"}, "kind and name set, the paths removed")
    check(ok(env, "POST", "/record/set", dict(place, key="book-1", name="Dune"))["revision"] == state["revision"], "setting what it has writes nothing")

    data = ok(env, "POST", "/record/set", dict(place, key="image-1", kind="image", itemId="w4aaaaaaaaa"))
    revision_step(env, state, data, "record/set image-1")
    record_list = ok(env, "GET", "/partition/get", place)["recordList"]
    check([one["key"] for one in record_list] == ["book-2", "book-1", "image-1"], "the records of the index, in the order they were made")
    refused(env, -3, 404, "the order of a key the partition does not have", "POST", "/record/order/set", dict(place, keyList=["image-1", "none"]))
    refused(env, -1, 400, "a key twice", "POST", "/record/order/set", dict(place, keyList=["image-1", "image-1"]))
    data = ok(env, "POST", "/record/order/set", dict(place, keyList=["image-1", "book-1"]))
    revision_step(env, state, data, "record/order/set")
    check([one["key"] for one in ok(env, "GET", "/partition/get", place)["recordList"]] == ["image-1", "book-1", "book-2"], "the keys named come first, the others follow")
    check(ok(env, "POST", "/record/order/set", dict(place, keyList=["image-1", "book-1", "book-2"]))["revision"] == state["revision"], "the same order writes nothing")

    data = ok(env, "POST", "/record/remove", dict(place, key="image-1"))
    revision_step(env, state, data, "record/remove")
    refused(env, -3, 404, "removing it again", "POST", "/record/remove", dict(place, key="image-1"))
    check(item_read(env, place, "w4aaaaaaaaa")[0]["itemId"] == "w4aaaaaaaaa", "the record only: its item stays")
    data = ok(env, "POST", "/record/set", dict(place, key="image-1", kind="image", itemId="w4aaaaaaaaa"))
    revision_step(env, state, data, "record/set again")
    check([one["key"] for one in ok(env, "GET", "/partition/get", place)["recordList"]] == ["book-1", "book-2", "image-1"], "a new record goes to the end of the list")

    data = ok(env, "POST", "/item/delete", dict(place, itemId=item_id_2, isRecordRemoved=True))
    revision_step(env, state, data, "item/delete with isRecordRemoved")
    index = ok(env, "GET", "/partition/get", place)
    check(data["item"]["isDeleted"] is True and [one["key"] for one in index["recordList"]] == ["book-1", "image-1"], "the item is marked deleted and its record taken off, in one write")
    data = ok(env, "POST", "/record/set", dict(place, key="book-2b", kind="book", itemId=item_id_2))
    revision_step(env, state, data, "record/set after the record was taken off")
    state["itemId2"] = item_id_2


def flow_data_large(env, state):
    step("large data: through signed urls")
    place = state["place"]
    size = env.limit["dataInlineMax"] * 3
    data_large = bytes((index * 7 + 3) % 251 for index in range(size))
    refused(env, -10, 413, "data over dataInlineMax said in the request", "POST", "/item/create",
            dict(place, lang="", dataBase64=base64.b64encode(data_large).decode()), limit="dataInlineMax")
    refused(env, -10, 413, "an upload over dataSizeMax", "POST", "/data/upload/begin", dict(place, size=env.limit["dataSizeMax"] + 1), limit="dataSizeMax")
    refused(env, -1, 400, "an upload without a size", "POST", "/data/upload/begin", place)
    refused(env, -3, 404, "an upload into a partition the space does not have", "POST", "/data/upload/begin", dict(place, partitionId="w4zzzzzzzzz", size=10))
    upload = ok(env, "POST", "/data/upload/begin", dict(place, size=size, contentType="image/png", timeZone="+09"))
    check(upload["method"] == "PUT" and upload["headerMap"] == {"Content-Type": "image/png"} and upload["url"] and upload["uploadId"],
          "upload/begin answers a url, the method and the headers to send")
    check(upload["timeExpire"].endswith("+09") and len(upload["timeExpire"]) == 20, f"and when the url expires: {upload['timeExpire']}")
    refused(env, -3, 404, "an upload named before its bytes were sent", "POST", "/item/create", dict(place, lang="", uploadId=upload["uploadId"]))
    check(env.upload(upload["url"], upload["headerMap"], data_large[:-1]) in (400, 403), "the url refuses a body of another size")
    check(env.upload(upload["url"], {"Content-Type": "text/plain"}, data_large) in (400, 403), "and a body of another type")
    check(env.upload(upload["url"], upload["headerMap"], data_large) == 200, "the bytes are PUT to the url")
    refused(env, -3, 404, "the upload of another partition", "POST", "/item/create", dict(state["placeOther"], lang="", uploadId=upload["uploadId"]))
    data = ok(env, "POST", "/item/create", dict(place, lang="", contentType="image/png", fileExt="png", uploadId=upload["uploadId"], groupPath="image"))
    revision_step(env, state, data, "item/create with an upload")
    item_id = data["item"]["itemId"]
    check(data["version"]["size"] == size and data["version"]["hash"] == sha1(data_large) and data["version"]["isText"] is False, "the version has the size and the sha1 of the bytes uploaded")
    check(data["item"]["versionList"][0]["dataPlace"] == "objectStorage", "and is kept in object storage")
    version = item_read(env, place, item_id)[1]
    check("dataUrl" in version and "dataBase64" not in version and "text" not in version, "a large version is answered as dataUrl")
    status, data_read = env.download(version["dataUrl"])
    check(status == 200 and data_read == data_large, "the url gives the bytes")
    refused(env, -3, 404, "an upload named twice", "POST", "/item/create", dict(place, lang="", uploadId=upload["uploadId"]))

    text_large = ("line of text\n" * (size // 13 + 1))[:size]
    upload = ok(env, "POST", "/data/upload/begin", dict(place, size=len(text_large)))
    check(upload["headerMap"] == {"Content-Type": "application/octet-stream"}, "an upload without a type is sent as octet-stream")
    check(env.upload(upload["url"], upload["headerMap"], text_large.encode()) == 200, "a large text is uploaded")
    data = ok(env, "POST", "/item/update", dict(place, itemId=item_id, hashBase=sha1(data_large), uploadId=upload["uploadId"]))
    revision_step(env, state, data, "item/update with an upload")
    check(data["version"]["isText"] is True and data["version"]["hash"] == sha1(text_large.encode()), "the head is rewritten in place with the upload; it is text")
    version = item_read(env, place, item_id)[1]
    check(env.download(version["dataUrl"]) == (200, text_large.encode()), "a large text is answered as dataUrl too")
    key_list = [key for key in env.object_key_list() if key.startswith("data/")]
    check(len(key_list) == 1, f"the bytes the head had before are gone from the bucket: {key_list}")
    check(not [key for key in env.object_key_list() if key.startswith("upload/")], "and so are the uploads that were used")

    text_small = "small, by upload\n"
    upload = ok(env, "POST", "/data/upload/begin", dict(place, size=len(text_small), contentType="text/markdown"))
    env.upload(upload["url"], upload["headerMap"], text_small.encode())
    data = ok(env, "POST", "/item/update", dict(place, itemId=item_id, hashBase=sha1(text_large.encode()), uploadId=upload["uploadId"], mode="newVersion"))
    revision_step(env, state, data, "item/update with a small upload")
    check(item_read(env, place, item_id)[1].get("text") == text_small, "a small upload is read back inline")
    check(item_read(env, place, item_id, data["item"]["versionList"][0]["versionId"])[1].get("dataUrl"), "the large version before it is still there")
    partition = ok(env, "GET", "/partition/get", place)["partition"]
    check(partition["size"] == sum(version["size"] for item in ok(env, "GET", "/partition/get", place)["itemList"] for version in item["versionList"]),
          "the size of the partition is the bytes of every version in it")
    check(ok(env, "GET", "/space/get", {"space": SPACE})["space"]["size"] == partition["size"] and ok(env, "GET", "/account")["usage"]["size"] == partition["size"],
          "the space and the account count the same bytes")
    state["itemIdLarge"] = item_id

    step("large data: an answer with many versions")
    text_list = [f"{index}".rjust(4, "0") * (env.answer_inline_max // 10) for index in range(4)]
    request_list = []
    for text in text_list:
        data = ok(env, "POST", "/item/create", dict(place, lang="md", text=text, groupPath="many"))
        state["revision"] += 1
        request_list.append({"itemId": data["item"]["itemId"], "versionId": "head"})
    answer_list = ok(env, "POST", "/item/get/list", dict(place, requestList=request_list))["answerList"]
    version_list = [one["data"]["version"] for one in answer_list]
    check("text" in version_list[0] and "text" in version_list[1], "the first versions are inline")
    check("dataUrl" in version_list[-1] and "text" not in version_list[-1], "once the inline data passes what an answer carries, the rest is answered as dataUrl")
    text_read_list = [one["text"] if "text" in one else env.download(one["dataUrl"])[1].decode() for one in version_list]
    check(text_read_list == text_list, "and every version gives its bytes either way")
    state["itemIdManyList"] = [one["itemId"] for one in request_list]


def sha1_base64(data):
    return base64.b64encode(hashlib.sha1(data).digest()).decode()


def flow_upload_parted(env, state):
    """uploads in parts: begun, parts signed and sent, resumed, completed,
    named by one write; given up. in memory the parts are small and many; on
    aws, under the small dataSizeMax of the flow, one part (s3 refuses a part
    under 5 MB that is not the last)."""
    place = state["place"]
    parted = env.upload_parted
    if not parted.get("isEnabled"):
        step("uploads in parts: off in this deployment")
        refused(env, -3, 404, "begin, where the deployment has them off", "POST", "/data/upload/parted/begin", dict(place, size=10))
        return
    step("uploads in parts: begun")
    size = min(env.limit["dataSizeMax"] - 1, parted["partSizeDefault"] * 2 + parted["partSizeDefault"] // 2)
    data_big = bytes((index * 13 + 5) % 253 for index in range(size))
    refused(env, -1, 400, "an upload in parts of 0 bytes", "POST", "/data/upload/parted/begin", dict(place, size=0))
    refused(env, -10, 413, "one over dataSizeMax", "POST", "/data/upload/parted/begin", dict(place, size=env.limit["dataSizeMax"] + 1), limit="dataSizeMax")
    refused(env, -3, 404, "one into a partition the space does not have", "POST", "/data/upload/parted/begin", dict(place, partitionId="w4zzzzzzzzz", size=10))
    refused(env, -1, 400, "meta that is no mapping", "POST", "/data/upload/parted/begin", dict(place, size=10, meta=[1]))
    refused(env, -1, 400, "meta over 1 KB", "POST", "/data/upload/parted/begin", dict(place, size=10, meta={"name": "x" * 1100}))
    meta = {"name": "film.mov", "size": size, "lastModified": 1790000000000}
    begun = ok(env, "POST", "/data/upload/parted/begin", dict(place, size=size, contentType="video/quicktime", meta=meta, timeZone="+09"))
    part_size = begun["partSize"]
    part_count = begun["partCount"]
    check(part_size == max(parted["partSizeMin"], min(parted["partSizeMax"], parted["partSizeDefault"])) and part_count == -(-size // part_size),
          f"the part size of the deployment, and the parts it takes: {part_count} of {part_size}")
    check(begun["timeExpire"].endswith("+09") and set(begun) == {"uploadId", "partSize", "partCount", "timeExpire"}, f"and when the session expires: {begun['timeExpire']}")
    upload_id = begun["uploadId"]
    part_list = [data_big[index * part_size:(index + 1) * part_size] for index in range(part_count)]

    step("uploads in parts: parts signed and sent")
    refused(env, -1, 400, "a part number out of the upload", "POST", "/data/upload/parted/target", dict(place, uploadId=upload_id, partList=[{"partNumber": part_count + 1, "sha1": sha1_base64(b"x")}]))
    refused(env, -1, 400, "a sha1 that is not base64 of 20 bytes", "POST", "/data/upload/parted/target", dict(place, uploadId=upload_id, partList=[{"partNumber": 1, "sha1": "abc"}]))
    refused(env, -3, 404, "an upload the space does not have", "POST", "/data/upload/parted/target", dict(place, uploadId="zzzzzzzzzzzzzzzz", partList=[{"partNumber": 1, "sha1": sha1_base64(b"x")}]))
    target = ok(env, "POST", "/data/upload/parted/target", dict(place, uploadId=upload_id, partList=[{"partNumber": index + 1, "sha1": sha1_base64(one)} for index, one in enumerate(part_list)]))
    check([one["partNumber"] for one in target["partList"]] == list(range(1, part_count + 1)) and all(one["method"] == "PUT" for one in target["partList"]),
          "a signed url per part")
    check([one["size"] for one in target["partList"]] == [len(one) for one in part_list], "each for the size of its part, the last what is left")
    check(target["partList"][0]["headerMap"] == {"x-amz-checksum-sha1": sha1_base64(part_list[0])}, "sent with the SHA-1 it was signed for")
    first = target["partList"][0]
    other = bytes(len(part_list[0]))
    check(env.upload(first["url"], first["headerMap"], other) in (400, 403), "a body of another SHA-1 than said is refused")
    check(env.upload(first["url"], {"x-amz-checksum-sha1": sha1_base64(other)}, other) in (400, 403), "and another SHA-1 than signed")
    if part_count > 1:
        check(env.upload(first["url"], first["headerMap"], part_list[0][:-1]) in (400, 403), "and a body of another size")
    for one, data in list(zip(target["partList"], part_list))[:-1]:
        check(env.upload(one["url"], one["headerMap"], data) == 200, f"part {one['partNumber']} is sent")

    step("uploads in parts: resumed, completed")
    held = ok(env, "GET", "/data/upload/parted/get", dict(place, uploadId=upload_id))
    check([one["partNumber"] for one in held["partList"]] == list(range(1, part_count)), f"get says the parts s3 holds: {[one['partNumber'] for one in held['partList']]}")
    check([one["sha1"] for one in held["partList"]] == [sha1_base64(one) for one in part_list[:-1]], "each with the SHA-1 it came with: a page resuming with a changed file sends those parts again")
    check(held["upload"]["meta"] == meta and held["upload"]["status"] == "open" and held["upload"]["size"] == size, "and the session, with the meta the page gave it")
    hash_whole = sha1(data_big)
    refused(env, -1, 400, "complete without the hash of the whole bytes", "POST", "/data/upload/parted/complete", dict(place, uploadId=upload_id))
    status, answer = env.call("POST", "/data/upload/parted/complete", dict(place, uploadId=upload_id, hash=hash_whole))
    check(status == 400 and answer["code"] == -1 and answer["data"]["partMissingList"] == [part_count], f"complete refuses what is not whole, naming the part missing: {answer}")
    refused(env, -1, 400, "a write naming an upload not complete", "POST", "/item/create", dict(place, lang="", uploadId=upload_id))
    last = target["partList"][-1]
    check(env.upload(last["url"], last["headerMap"], part_list[-1]) == 200, "the last part is sent")
    done = ok(env, "POST", "/data/upload/parted/complete", dict(place, uploadId=upload_id, hash=hash_whole))
    check(done == {"uploadId": upload_id, "size": size, "hash": hash_whole}, "complete: its size, its hash the SHA-1 of the whole bytes the page said")
    check(ok(env, "POST", "/data/upload/parted/complete", dict(place, uploadId=upload_id, hash=hash_whole)) == done, "complete asked again answers the same")
    refused(env, -1, 400, "complete asked again with another hash", "POST", "/data/upload/parted/complete", dict(place, uploadId=upload_id, hash=sha1(b"other")))
    refused(env, -1, 400, "a part signed for a complete upload", "POST", "/data/upload/parted/target", dict(place, uploadId=upload_id, partList=[{"partNumber": 1, "sha1": sha1_base64(b"x")}]))
    listed = ok(env, "GET", "/data/upload/parted/list", {"space": SPACE})["uploadList"]
    check([(one["uploadId"], one["status"], one["hash"]) for one in listed] == [(upload_id, "complete", hash_whole)], "list says it, complete, waiting for a write")
    check(len(env.object_tagged_list()) == 1, "its object is there, tagged as an upload")

    step("uploads in parts: named by one write")
    refused(env, -3, 404, "the upload named in another partition", "POST", "/item/create", dict(state["placeOther"], lang="", uploadId=upload_id))
    data = ok(env, "POST", "/item/create", dict(place, lang="", contentType="video/quicktime", fileExt="mov", uploadId=upload_id, groupPath="film"))
    revision_step(env, state, data, "item/create with an upload in parts")
    item_id = data["item"]["itemId"]
    check(data["version"]["size"] == size and data["version"]["hash"] == hash_whole and data["version"]["isText"] is False, "the version has its size and hash, the same as the bytes sent whole would have; it is bytes")
    check(data["item"]["versionList"][0]["dataPlace"] == "objectStorage", "kept in object storage")
    version = item_read(env, place, item_id)[1]
    check(env.download(version["dataUrl"]) == (200, data_big), "its bytes are read back whole")
    check(env.object_tagged_list() == [], "its object no longer carries the tag of an upload")
    refused(env, -3, 404, "the upload named twice", "POST", "/item/create", dict(place, lang="", uploadId=upload_id))
    check(ok(env, "GET", "/data/upload/parted/list", {"space": SPACE})["uploadList"] == [], "and list has it no more")
    data = ok(env, "POST", "/item/remove", dict(place, itemId=item_id))
    revision_step(env, state, data, "item/remove of the item")

    step("uploads in parts: given up")
    begun = ok(env, "POST", "/data/upload/parted/begin", dict(place, size=size))
    target = ok(env, "POST", "/data/upload/parted/target", dict(place, uploadId=begun["uploadId"], partList=[{"partNumber": 1, "sha1": sha1_base64(part_list[0])}]))
    check(env.upload(target["partList"][0]["url"], target["partList"][0]["headerMap"], part_list[0]) == 200, "a part is sent")
    check(ok(env, "POST", "/data/upload/parted/abort", dict(place, uploadId=begun["uploadId"])) == {}, "abort")
    refused(env, -3, 404, "get after abort", "GET", "/data/upload/parted/get", dict(place, uploadId=begun["uploadId"]))
    check(ok(env, "GET", "/data/upload/parted/list", {"space": SPACE})["uploadList"] == [], "list has nothing")


def flow_storage_preference(env):
    """where the bytes of a version are kept: the storagePreference of the
    item, for bytes said inline and for uploads. in a space of its own,
    purged at the end: the other sections count the objects of the bucket
    and the bytes of their space."""
    step("where the bytes are kept: an item without a preference")
    identity = {"space": "pref", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    place = {"space": "pref", "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}
    place_other = {"space": "pref", "partitionId": ok(env, "POST", "/partition/create", dict(identity, partition="example"))["partition"]["partitionId"]}
    size_auto, size_inline = env.limit["dataRowAutoMax"], env.limit["dataInlineMax"]
    text_small = "small bytes\n"
    text_mid = ("m" * (size_auto + 300))[:size_inline]  # above dataRowAutoMax, still a row's
    data_large = bytes((index * 11 + 5) % 251 for index in range(size_inline + 500))
    check(size_auto < len(text_mid) <= size_inline < len(data_large), f"the sizes: {len(text_small)}, {len(text_mid)}, {len(data_large)} bytes")

    def object_key_list(place_of):
        return [key for key in env.object_key_list() if key.startswith("data/") and f"/{place_of['partitionId']}/" in key]

    def upload_id_make(place_of, data):
        upload = ok(env, "POST", "/data/upload/begin", dict(place_of, size=len(data)))
        if env.upload(upload["url"], upload["headerMap"], data) != 200:
            raise TestFail(f"the upload of {len(data)} bytes was not taken")
        return upload["uploadId"]

    def place_list(item):
        return [one["dataPlace"] for one in item["versionList"]]

    def update(item, version_head_hash, **data):
        """a new version from the head: the answer of the write."""
        return ok(env, "POST", "/item/update", dict(place, itemId=item["itemId"], hashBase=version_head_hash, mode="newVersion", **data))

    refused(env, -1, 400, "a storagePreference outside the three", "POST", "/item/create", dict(place, lang="md", text=text_small, storagePreference="s3"))
    refused(env, -1, 400, "nor a number", "POST", "/item/create", dict(place, lang="md", text=text_small, storagePreference=5))
    data = ok(env, "POST", "/item/create", dict(place, lang="md", text=text_small))
    item_auto = data["item"]
    check(item_auto["storagePreference"] == "" and place_list(item_auto) == ["database"], "small bytes said inline: in the database")
    data = update(item_auto, sha1(text_small.encode()), text=text_mid)
    check(place_list(data["item"]) == ["database", "objectStorage"], f"{len(text_mid)} bytes said inline, above dataRowAutoMax: in object storage")
    check(len(object_key_list(place)) == 1, "an object of the bucket")
    check(item_read(env, place, item_auto["itemId"])[1].get("text") == text_mid, "and still answered inline: how bytes travel does not change")
    data = update(item_auto, sha1(text_mid.encode()), uploadId=upload_id_make(place, text_small.encode()))
    check(place_list(data["item"])[-1] == "database", "small bytes by an upload: in the database")
    data = update(item_auto, sha1(text_small.encode()), uploadId=upload_id_make(place, text_mid.encode()))
    check(place_list(data["item"])[-1] == "objectStorage", "bytes above dataRowAutoMax by an upload: in object storage")
    data = update(item_auto, sha1(text_mid.encode()), uploadId=upload_id_make(place, data_large))
    item_auto = data["item"]
    check(place_list(item_auto) == ["database", "objectStorage", "database", "objectStorage", "objectStorage"], "large bytes: in object storage")
    check(len(object_key_list(place)) == 3, "three objects for the three versions in object storage")

    step("where the bytes are kept: an item that prefers the database")
    data = ok(env, "POST", "/item/create", dict(place, lang="md", text=text_mid, storagePreference="database"))
    item_db = data["item"]
    check(item_db["storagePreference"] == "database" and place_list(item_db) == ["database"], f"{len(text_mid)} bytes said inline: in the database while they fit a row")
    data = update(item_db, sha1(text_mid.encode()), uploadId=upload_id_make(place, text_mid.encode() + b"!"))
    check(place_list(data["item"])[-1] == "database", "uploaded bytes that fit a row: kept in a row")
    check(item_read(env, place, item_db["itemId"])[1].get("text") == text_mid + "!", "and read back inline")
    data = update(item_db, sha1(text_mid.encode() + b"!"), uploadId=upload_id_make(place, data_large))
    item_db = data["item"]
    check(place_list(item_db) == ["database", "database", "objectStorage"], "bytes too large for a row: in object storage, the write is not refused")
    check(len(object_key_list(place)) == 4 and not [key for key in env.object_key_list() if key.startswith("upload/")],
          "one object more; the uploads used are gone")

    step("where the bytes are kept: an item that prefers object storage")
    data_small = b"\x89PNG\r\n\x00small"
    data = ok(env, "POST", "/item/create", dict(place, lang="", contentType="image/png", storagePreference="objectStorage",
                                               dataBase64=base64.b64encode(data_small).decode()))
    item_s3 = data["item"]
    check(item_s3["storagePreference"] == "objectStorage" and place_list(item_s3) == ["objectStorage"], f"{len(data_small)} bytes said inline: in object storage, however small")
    check(len(object_key_list(place)) == 5, "the service put them into the bucket")
    version = item_read(env, place, item_s3["itemId"])[1]
    check(base64.b64decode(version.get("dataBase64", "")) == data_small and "dataUrl" not in version, "and answers them inline")
    data = update(item_s3, sha1(data_small), uploadId=upload_id_make(place, text_small.encode()))
    check(place_list(data["item"]) == ["objectStorage", "objectStorage"] and len(object_key_list(place)) == 6, "a small upload: in object storage too")
    data = ok(env, "POST", "/item/update", dict(place, itemId=item_s3["itemId"], hashBase=sha1(text_small.encode()), text=text_small + "again"))
    item_s3 = data["item"]
    check(place_list(item_s3) == ["objectStorage", "objectStorage"] and len(object_key_list(place)) == 6,
          "the head rewritten in place: a new object, the one it had is gone")
    check(item_read(env, place, item_s3["itemId"])[1].get("text") == text_small + "again", "it is read back")

    step("where the bytes are kept: changing the preference moves no bytes")
    revision = ok(env, "GET", "/partition/get", place)["partition"]["revision"]
    key_list_before = object_key_list(place)
    data = ok(env, "POST", "/item/meta/set", dict(place, itemId=item_auto["itemId"], storagePreference="objectStorage"))
    check(data["revision"] == revision + 1 and data["item"]["revision"] == revision + 1, "item/meta/set is a write: the revision grows")
    check(data["item"]["storagePreference"] == "objectStorage" and data["item"]["eventList"][-1]["eventType"] == "metaSet", "the preference changes; event metaSet")
    check(place_list(data["item"]) == place_list(item_auto) and object_key_list(place) == key_list_before, "every version stays where it was")
    hash_head = item_auto["versionList"][-1]["hash"]
    data = update(item_auto, hash_head, text=text_small)
    check(place_list(data["item"])[-1] == "objectStorage", "the next write follows it: small bytes in object storage")
    data = ok(env, "POST", "/item/meta/set", dict(place, itemId=item_auto["itemId"], storagePreference=None))
    check(data["item"]["storagePreference"] == "", "null is '': the service decides again")
    data = update(item_auto, sha1(text_small.encode()), text=text_small + "2")
    item_auto = data["item"]
    check(place_list(item_auto)[-1] == "database", "and small bytes are in the database again")
    refused(env, -1, 400, "a storagePreference outside the three", "POST", "/item/meta/set", dict(place, itemId=item_auto["itemId"], storagePreference="bucket"))
    index = ok(env, "GET", "/partition/get", place)
    item_by_id = {one["itemId"]: one for one in index["itemList"]}
    check([item_by_id[one["itemId"]]["storagePreference"] for one in (item_auto, item_db, item_s3)] == ["", "database", "objectStorage"]
          and place_list(item_by_id[item_auto["itemId"]]) == place_list(item_auto), "the index says the preference of each item and the place of each version")
    request_list = [{"itemId": item_auto["itemId"], "versionId": one["versionId"]} for one in item_auto["versionList"]]
    count_max = env.limit["requestListMax"]
    data_read_list = []
    way_set = set()
    for index in range(0, len(request_list), count_max):
        answer_list = ok(env, "POST", "/item/get/list", dict(place, requestList=request_list[index:index + count_max]))["answerList"]
        for one in answer_list:
            version = one["data"]["version"]
            way_set.add("text" if "text" in version else "dataUrl")
            data_read_list.append(version["text"].encode() if "text" in version else env.download(version["dataUrl"])[1])
    check([sha1(one) for one in data_read_list] == [one["hash"] for one in item_auto["versionList"]] and way_set == {"text", "dataUrl"},
          "every version gives its bytes, wherever they are kept, inline or by a url")

    step("where the bytes are kept: an import carries the preference")
    version_list = []
    for one in item_s3["versionList"]:
        version_list.append({"versionId": one["versionId"], "text": item_read(env, place, item_s3["itemId"], one["versionId"])[1]["text"]}
                            if one["hash"] != sha1(data_small) else {"versionId": one["versionId"], "dataBase64": base64.b64encode(data_small).decode()})
    item_source = item_read(env, place, item_s3["itemId"])[0]
    data = ok(env, "POST", "/item/import", dict(place_other, item=item_source, versionList=version_list))
    check(data["item"]["storagePreference"] == "objectStorage" and place_list(data["item"]) == ["objectStorage", "objectStorage"],
          "an item that prefers object storage is imported with it: its small bytes said inline are put into the bucket")
    check(len(object_key_list(place_other)) == 2, "two objects in the other partition")
    item_claim = dict(item_source, storagePreference="database",
                      versionList=[dict(one, dataPlace="objectStorage") for one in item_source["versionList"]])
    data = ok(env, "POST", "/item/import", dict(place_other, item=item_claim, versionList=[
        version_list[0], {"versionId": version_list[1]["versionId"], "uploadId": upload_id_make(place_other, version_list[1]["text"].encode())}]))
    check(data["item"]["storagePreference"] == "database" and place_list(data["item"]) == ["database", "database"],
          "imported again preferring the database: inline bytes and an upload in rows; the place the versions said is not taken")
    check(object_key_list(place_other) == [], "the objects of the item it replaced are gone")
    item_old = {key: value for key, value in item_source.items() if key != "storagePreference"}
    data = ok(env, "POST", "/item/import", dict(place_other, item=item_old, versionList=version_list))
    check(data["item"]["storagePreference"] == "" and place_list(data["item"]) == ["database", "database"],
          "an item that brings no preference (written before it existed) has '': the service decides")
    refused(env, -1, 400, "an import with a storagePreference outside the three", "POST", "/item/import",
            dict(place_other, item=dict(item_source, storagePreference="s3"), versionList=version_list))

    check(ok(env, "POST", "/space/delete", {"space": "pref", "isPurged": True}) == {}, "the space of the section is purged")
    check(not object_key_list(place) and not object_key_list(place_other), "with every object it had")


def flow_limit(env, state):
    step("limits")
    place = state["place"]
    request_list = [{"itemId": state["itemId"]}] * (env.limit["requestListMax"] + 1)
    refused(env, -10, 413, "a request list over requestListMax", "POST", "/item/get/list", dict(place, requestList=request_list), limit="requestListMax")
    check(len(ok(env, "POST", "/item/get/list", dict(place, requestList=request_list[:-1]))["answerList"]) == env.limit["requestListMax"], "a list of requestListMax is answered")
    refused(env, -10, 413, "metadata of an item over itemMetaSizeMax", "POST", "/item/meta/set",
            dict(place, itemId=state["itemId"], contentType="x" * (env.limit["itemMetaSizeMax"] + 1)), limit="itemMetaSizeMax")
    refused(env, -1, 400, "a body that is no mapping", "POST", "/item/create", ["not", "a", "mapping"])

    # the space is filled with uploads until 500 bytes of room are left
    size_space = ok(env, "GET", "/space/get", {"space": SPACE})["space"]["size"]
    size_room = 500
    item_id_list = []
    size_added = 0
    while env.limit["spaceSizeMax"] - size_space > size_room:
        size_chunk = min(env.limit["dataSizeMax"], env.limit["spaceSizeMax"] - size_space - size_room)
        upload = ok(env, "POST", "/data/upload/begin", dict(place, size=size_chunk))
        env.upload(upload["url"], upload["headerMap"], b"\x01" * size_chunk)
        data = ok(env, "POST", "/item/create", dict(place, lang="", uploadId=upload["uploadId"], groupPath="fill"))
        state["revision"] += 1
        item_id_list.append(data["item"]["itemId"])
        size_space += size_chunk
        size_added += size_chunk
    refused(env, -10, 413, "an upload the space has no room for", "POST", "/data/upload/begin", dict(place, size=size_room + 1), limit="spaceSizeMax")
    refused(env, -10, 413, "a version the space has no room for", "POST", "/item/create", dict(place, lang="md", text="x" * (size_room + 1)), limit="spaceSizeMax")
    refused(env, -10, 413, "nor in another partition of the same space", "POST", "/item/create",
            dict(state["placeOther"], lang="md", text="x" * (size_room + 1)), limit="spaceSizeMax")
    check(ok(env, "GET", "/partition/get", dict(place, revisionKnown=state["revision"]))["isSame"] is True, "a refused write leaves the revision")
    data = ok(env, "POST", "/item/create", dict(place, lang="md", text="x" * size_room, groupPath="fill"))
    state["revision"] += 1
    item_id_list.append(data["item"]["itemId"])
    check(ok(env, "GET", "/space/get", {"space": SPACE})["space"]["size"] == env.limit["spaceSizeMax"], "a version that fits exactly fills the space")
    for item_id in item_id_list:
        ok(env, "POST", "/item/remove", dict(place, itemId=item_id))
        state["revision"] += 1
    space = ok(env, "GET", "/space/get", {"space": SPACE})["space"]
    check(space["size"] == env.limit["spaceSizeMax"] - size_added - size_room, "removing the items gives the room back")
    check(len([key for key in env.object_key_list() if key.startswith("data/")]) == 1, "and their bytes are gone from the bucket")


def flow_group(env, state):
    step("groups")
    place = state["place"]
    item_id_list = []
    for group_path in ("history", "history/edu", "history/work", "history-2"):
        data = ok(env, "POST", "/item/create", dict(place, lang="md", text=group_path, groupPath=group_path))
        state["revision"] += 1
        item_id_list.append(data["item"]["itemId"])
    refused(env, -1, 400, "a target that holds items", "POST", "/group/move", dict(place, groupPathFrom="history", groupPathTo="book"))
    refused(env, -1, 400, "the top as a group", "POST", "/group/move", dict(place, groupPathFrom="", groupPathTo="x"))
    ok(env, "POST", "/item/lock/set", dict(place, itemId=item_id_list[1], isLocked=True))
    state["revision"] += 1
    refused(env, -1, 400, "a group with a locked item inside", "POST", "/group/move", dict(place, groupPathFrom="history", groupPathTo="past"))
    ok(env, "POST", "/item/lock/set", dict(place, itemId=item_id_list[1], isLocked=False))
    state["revision"] += 1
    data = ok(env, "POST", "/group/move", dict(place, groupPathFrom="history", groupPathTo="past/life"))
    revision_step(env, state, data, "group/move")
    check(sorted(one["groupPath"] for one in data["itemList"]) == ["past/life", "past/life/edu", "past/life/work"], "the items of the group and of the groups inside it move")
    check(all(one["revision"] == state["revision"] and one["eventList"][-1]["eventType"] == "move" for one in data["itemList"]),
          "each has the revision of the write and an event move")
    check(item_read(env, place, item_id_list[3])[0]["groupPath"] == "history-2", "a group whose name only starts the same stays")
    data = ok(env, "POST", "/group/move", dict(place, groupPathFrom="none", groupPathTo="x"))
    check(data == {"itemList": [], "revision": state["revision"]}, "an empty group moves nothing and writes nothing")
    state["itemIdGroupList"] = item_id_list


def flow_import(env, state):
    step("import: an item moved between two partitions with its history")
    place, place_other, item_id = state["place"], state["placeOther"], state["itemId"]
    item = item_read(env, place, item_id)[0]
    version_list = []
    for version in item["versionList"]:
        version_read = item_read(env, place, item_id, version["versionId"])[1]
        version_list.append({"versionId": version["versionId"], "text": version_read["text"], "metadata": version_read["metadata"]})
    record = [one for one in ok(env, "GET", "/partition/get", place)["recordList"] if one["itemId"] == item_id][0]
    record_input = {key: value for key, value in record.items() if key != "itemId"}
    refused(env, -1, 400, "an import without the bytes of a version", "POST", "/item/import", dict(place_other, item=item, versionList=version_list[:1]))
    refused(env, -1, 400, "an import whose head is no version of it", "POST", "/item/import", dict(place_other, item=dict(item, versionIdHead="w4zzzzzzzzz"), versionList=version_list))
    data = ok(env, "POST", "/item/import", dict(place_other, item=item, versionList=version_list, record=record_input))
    revision_other = data["revision"]
    item_imported = data["item"]
    check(revision_other == 1 and item_imported["revision"] == 1, "the import is one write of the other partition")
    check({key: value for key, value in item_imported.items() if key != "revision"} == {key: value for key, value in item.items() if key != "revision"},
          "the item is there with its id, versions, hashes, locks and events: no event is added")
    check(data["record"] == record, "and its record")
    for version in item["versionList"]:
        check(item_read(env, place_other, item_id, version["versionId"])[1] == item_read(env, place, item_id, version["versionId"])[1],
              f"version {version['versionId']} reads the same at both")
    index = ok(env, "GET", "/partition/get", place_other)
    check(index["partition"]["itemCount"] == 1 and index["partition"]["size"] == sum(one["size"] for one in item["versionList"]) and index["recordList"] == [record],
          "the other partition counts it")
    data = ok(env, "POST", "/item/import", dict(place_other, item=item, versionList=version_list, record=record_input))
    index = ok(env, "GET", "/partition/get", place_other)
    check(data["revision"] == 2 and index["partition"]["itemCount"] == 1 and index["partition"]["size"] == sum(one["size"] for one in item["versionList"]),
          "importing it again replaces it: still one item, the same bytes")
    item_locked = dict(item, isLocked=True, isDeleted=True)
    data = ok(env, "POST", "/item/import", dict(place_other, item=item_locked, versionList=version_list))
    check(data["item"]["isLocked"] is True and data["item"]["isDeleted"] is True and "record" not in data, "the marks of an item are imported with it")
    data = ok(env, "POST", "/item/import", dict(place_other, item=item, versionList=version_list))
    check(data["item"]["isLocked"] is False and data["revision"] == 4, "an import replaces a locked item too")
    check(ok(env, "GET", "/partition/get", place_other)["recordList"] == [record], "an import without a record keeps the record the item had")
    refused(env, -1, 400, "the key of another item", "POST", "/item/import",
            dict(place_other, item=dict(item, itemId="w4ccccccccc"), versionList=version_list, record=record_input))
    data = ok(env, "POST", "/item/import", dict(place_other, item=dict(item, itemId="w4ccccccccc"), versionList=version_list, record={"key": "copy", "kind": "book"}))
    check(data["item"]["itemId"] == "w4ccccccccc" and ok(env, "GET", "/partition/get", place_other)["partition"]["itemCount"] == 2, "the same history under another id is another item")

    # a large version travels by an upload
    item_large = item_read(env, place, state["itemIdLarge"])[0]
    version_list = []
    for version in item_large["versionList"]:
        version_read = item_read(env, place, state["itemIdLarge"], version["versionId"])[1]
        if "dataUrl" in version_read:
            data_version = env.download(version_read["dataUrl"])[1]
            upload = ok(env, "POST", "/data/upload/begin", dict(place_other, size=len(data_version)))
            env.upload(upload["url"], upload["headerMap"], data_version)
            version_list.append({"versionId": version["versionId"], "uploadId": upload["uploadId"]})
        else:
            version_list.append({"versionId": version["versionId"], "text": version_read["text"]})
    data = ok(env, "POST", "/item/import", dict(place_other, item=item_large, versionList=version_list))
    check([one["hash"] for one in data["item"]["versionList"]] == [one["hash"] for one in item_large["versionList"]], "an item with a large version is imported: every hash is the same")
    version_read = item_read(env, place_other, state["itemIdLarge"], item_large["versionList"][0]["versionId"])[1]
    check(sha1(env.download(version_read["dataUrl"])[1]) == item_large["versionList"][0]["hash"], "and its bytes are read at the other partition")


def flow_concurrent(env, state):
    step("writers at the same time")
    place = state["place"]
    revision = ok(env, "GET", "/partition/get", place)["partition"]["revision"]
    count = 6
    result_list = [None] * count

    def run(index, method, path, args):
        result_list[index] = call(env, method, path, args, "a")

    def run_all(args_list):
        thread_list = [threading.Thread(target=run, args=(index, "POST", path, args)) for index, (path, args) in enumerate(args_list)]
        for thread in thread_list:
            thread.start()
        for thread in thread_list:
            thread.join()
        return list(result_list)

    answer_list = run_all([("/item/create", dict(place, lang="md", text=f"writer {index}", groupPath="race")) for index in range(count)])
    check(all(status == 200 and answer["code"] == 0 for status, answer in answer_list), f"{count} creates at once are all done")
    revision_list = sorted(answer["data"]["revision"] for _status, answer in answer_list)
    check(revision_list == list(range(revision + 1, revision + count + 1)), f"each got a revision of its own, {revision + 1} to {revision + count}: no write was lost")
    index = ok(env, "GET", "/partition/get", place)
    check(index["partition"]["revision"] == revision + count and len([one for one in index["itemList"] if one["groupPath"] == "race"]) == count,
          "the partition has every item and the last revision")
    check(index["partition"]["itemCount"] == len(index["itemList"]), "and counts them all")

    item_id = answer_list[0][1]["data"]["item"]["itemId"]
    hash_base = answer_list[0][1]["data"]["version"]["hash"]
    answer_list = run_all([("/item/update", dict(place, itemId=item_id, hashBase=hash_base, text=f"update {index}", mode="newVersion")) for index in range(count)])
    code_list = sorted(answer["code"] for _status, answer in answer_list)
    check(code_list == [-2] * (count - 1) + [0], f"{count} updates from the same head at once: one is done, the others are conflicts (-2)")
    item = item_read(env, place, item_id)[0]
    check(len(item["versionList"]) == 2 and ok(env, "GET", "/partition/get", place)["partition"]["revision"] == revision + count + 1, "one version was made, one write counted")
    state["revision"] = revision + count + 1


def flow_remove_and_purge(env, state):
    step("removing for good")
    place, place_other = state["place"], state["placeOther"]
    item_id = state["itemId"]
    index = ok(env, "GET", "/partition/get", place)
    item = [one for one in index["itemList"] if one["itemId"] == item_id][0]
    data = ok(env, "POST", "/item/remove", dict(place, itemId=item_id))
    revision_step(env, state, data, "item/remove")
    check(list(data) == ["revision"], "item/remove answers the revision only")
    index_after = ok(env, "GET", "/partition/get", place)
    check(item_id not in [one["itemId"] for one in index_after["itemList"]] and "book-1" not in [one["key"] for one in index_after["recordList"]],
          "the item is gone, with its record")
    check(index_after["partition"]["itemCount"] == index["partition"]["itemCount"] - 1
          and index_after["partition"]["size"] == index["partition"]["size"] - sum(one["size"] for one in item["versionList"]), "the partition no longer counts it")
    refused(env, -3, 404, "removing it again", "POST", "/item/remove", dict(place, itemId=item_id))
    answer = ok(env, "POST", "/item/get/list", dict(place, requestList=[{"itemId": item_id}]))["answerList"][0]
    check(answer["code"] == -3, "it is not read any more")
    check(item_read(env, place_other, item_id)[1]["text"] == state["text4"], "its copy in the other partition is its own")

    step("purging")
    space = ok(env, "GET", "/space/get", {"space": SPACE})["space"]
    size_other = ok(env, "GET", "/partition/get", place_other)["partition"]["size"]
    count_other = ok(env, "GET", "/partition/get", place_other)["partition"]["itemCount"]
    check(ok(env, "POST", "/partition/delete", dict(place_other, isPurged=True)) == {}, "partition/delete with isPurged answers no partition")
    refused(env, -3, 404, "the purged partition", "GET", "/partition/get", place_other)
    space_after = ok(env, "GET", "/space/get", {"space": SPACE})["space"]
    check(space_after["partitionCount"] == space["partitionCount"] - 1 and space_after["size"] == space["size"] - size_other
          and space_after["itemCount"] == space["itemCount"] - count_other, "the space no longer counts it")
    prefix_other = f"/{place_other['partitionId']}/"
    check(not [key for key in env.object_key_list() if prefix_other in key], "its bytes are gone from the bucket")
    data = ok(env, "POST", "/partition/create", {"space": SPACE, "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "example"})
    check(data["isCreated"] is True and data["partition"]["partitionId"] != place_other["partitionId"] and data["partition"]["itemCount"] == 0,
          "its identity is free again: a new, empty partition")

    refused(env, -1, 400, "a space that holds partitions", "POST", "/space/delete", {"space": SPACE})
    check(ok(env, "POST", "/space/delete", {"space": SPACE, "isPurged": True}) == {}, "space/delete with isPurged")
    refused(env, -3, 404, "the purged space", "GET", "/space/get", {"space": SPACE})
    check(ok(env, "GET", "/account")["usage"] == {"spaceCount": 0, "size": 0}, "the account is empty again")
    check(ok(env, "GET", "/partition/get", state["placeB"], user="b")["partition"]["partitionId"] == state["placeB"]["partitionId"], "the space of the other account is untouched")
    ok(env, "POST", "/space/delete", {"space": SPACE, "isPurged": True}, user="b")
    check(env.object_key_list() == [], "the bucket is empty")
    row_count = env.row_count()
    check(row_count == 2, f"the table holds the two account rows only: {row_count}")


# ------------------------------------------------------------- notifications


def notification_list_of(frame_list):
    """the notifications among the frames of a channel, as their data."""
    return [frame["data"] for frame in frame_list if (frame.get("data") or {}).get("kind") == "notification"]


def frame_check(frame, text):
    """a frame of the service is in the one format, like every answer."""
    problem = envelope_problem_get(200 if frame.get("code") == 0 else 400, frame)
    if problem:
        raise TestFail(f"{text}: the frame is not {{ code, message, data }}: {problem}: {frame}")
    ENVELOPE_COUNT[0] += 1


def flow_notify(env):
    """the notification channel (notify-contract.md, storage-contract.md#notifications):
    a ticket, channels of two tabs of one account and of another account,
    the notifications of every kind of write with their actor, the frames of
    the page, a ticket used twice."""
    header_a1 = {"X-Client-Instance-Id": INSTANCE_A1}
    header_a2 = {"x-client-instance-id": INSTANCE_A2}
    step("notify: the client instance of a request")
    refused(env, -1, 400, "a client instance id out of its grammar", "GET", "/account", header_dict={"X-Client-Instance-Id": "Not-An-Id"})
    ok(env, "GET", "/account", header_dict=header_a1)
    if not env.is_notify:
        step("notify: a deployment without the channel")
        refused(env, -3, 404, "a ticket of a deployment without the channel", "POST", "/notify/ticket", {"space": "notify"})
        return

    step("notify: tickets")
    refused(env, -7, 401, "a ticket without a token", "POST", "/notify/ticket", {"space": "notify"}, user=None)
    refused(env, -8, 403, "a ticket of an account without the group", "POST", "/notify/ticket", {"space": "notify"}, user="nogroup", reason="groupRequired")
    refused(env, -1, 400, "a topic of no form", "POST", "/notify/ticket", {"topicList": ["space/Not A Key"]})
    refused(env, -1, 400, "a topic the service does not have", "POST", "/notify/ticket", {"topicList": ["account/me"]})
    refused(env, -1, 400, "a topic twice", "POST", "/notify/ticket", {"topicList": ["space/x", "space/x"]})
    refused(env, -10, 413, "more topics than a channel hears", "POST", "/notify/ticket",
            {"topicList": [f"space/s{index}" for index in range(NOTIFY_TOPIC_MAX_TEST + 1)]}, limit="notifyTopicMax")
    ticket_a1 = ok(env, "POST", "/notify/ticket", {"space": "notify"}, header_dict=header_a1)
    check(sorted(ticket_a1) == ["pingIntervalSec", "ticket", "timeExpire", "topicList", "url"], f"a ticket: {sorted(ticket_a1)}")
    check(ticket_a1["topicList"] == ["space/notify"] and ticket_a1["url"].startswith(("wss://", "memory://")) and len(ticket_a1["ticket"]) == 32,
          "space alone stands for the topic space/{key}; the url of the channel; 32 characters")
    ticket_a2 = ok(env, "POST", "/notify/ticket", {"topicList": ["space/notify"]}, header_dict=header_a2)
    ticket_b = ok(env, "POST", "/notify/ticket", {"space": "notify"}, user="b", header_dict={"X-Client-Instance-Id": INSTANCE_B})
    ticket_empty = ok(env, "POST", "/notify/ticket", {})
    check(ticket_empty["topicList"] == [], "a ticket naming no topic")

    step("notify: channels")
    channel_a1 = env.channel_open(ticket_a1["ticket"])
    channel_a2 = env.channel_open(ticket_a2["ticket"])
    channel_b = env.channel_open(ticket_b["ticket"])
    check(None not in (channel_a1, channel_a2, channel_b), "three channels open: two tabs of account a, one of account b, each on its space notify")
    check(env.channel_open(ticket_a1["ticket"]) is None, "a ticket opens one channel: used again, the handshake is refused")
    check(env.channel_open("0" * 32) is None and env.channel_open("not a ticket") is None, "a ticket nobody made, or of no form: refused")
    channel_empty = env.channel_open(ticket_empty["ticket"])

    try:
        step("notify: the frames of the page")
        answer = env.channel_send(channel_a1, {"action": "ping", "requestId": "r1"})
        frame_check(answer, "ping")
        check(answer["code"] == 0 and answer["data"]["kind"] == "answer" and answer["data"]["requestId"] == "r1" and answer["data"]["action"] == "ping",
              "ping is answered with its requestId")
        answer = env.channel_send(channel_a1, {"action": "dance", "requestId": "r2"})
        frame_check(answer, "an unknown action")
        check(answer["code"] == -3 and answer["data"]["requestId"] == "r2", f"an unknown action: -3 ({answer.get('message')})")
        answer = env.channel_send(channel_empty, {"action": "subscribe", "requestId": "r3", "topicList": ["space/other"]})
        frame_check(answer, "subscribe")
        check(answer["code"] == 0 and answer["data"]["topicList"] == ["space/other"], "subscribe: the topics of the channel after it")
        answer = env.channel_send(channel_empty, {"action": "subscribe", "topicList": [f"space/s{index}" for index in range(NOTIFY_TOPIC_MAX_TEST)]})
        check(answer["code"] == -10, f"subscribe past notifyTopicMax: -10 ({answer.get('message')})")
        answer = env.channel_send(channel_empty, {"action": "subscribe", "topicList": ["space/Bad Key"]})
        check(answer["code"] == -1, "subscribe to a topic of no form: -1")
        answer = env.channel_send(channel_empty, {"action": "unsubscribe", "topicList": ["space/other", "space/never"]})
        check(answer["code"] == 0 and answer["data"]["topicList"] == [], "unsubscribe: none left (a topic it did not hear is no error)")
        answer = env.channel_send(channel_empty, {"action": "subscribe", "requestId": "r4", "topicList": ["space/notify"]})
        check(answer["code"] == 0 and answer["data"]["topicList"] == ["space/notify"], "subscribed to space/notify after it opened")

        step("notify: a write tells every channel of its space, with its actor")
        identity = {"space": "notify", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
        partition = ok(env, "POST", "/partition/create", identity, header_dict=header_a1)["partition"]
        place = {"space": "notify", "partitionId": partition["partitionId"]}
        for channel, text in ((channel_a1, "the writing tab"), (channel_a2, "the other tab"), (channel_empty, "the channel subscribed later")):
            notification_list = notification_list_of(env.channel_wait(channel, 1, 10))
            check(len(notification_list) == 1, f"{text} is told: {len(notification_list)} notification")
            one = notification_list[0]
            check(one["topic"] == "space/notify" and one["event"] == "partitionCreated" and one["detail"]["partitionId"] == partition["partitionId"]
                  and one["detail"]["revision"] == 0 and one["actor"] == {"userId": one["actor"]["userId"], "clientInstanceId": INSTANCE_A1},
                  f"  partitionCreated, revision 0, the actor is the tab a1: {one}")
        data = ok(env, "POST", "/item/create", dict(place, lang="md", text="one", record={"key": "one", "kind": "note"}), header_dict=header_a2)
        item_id = data["item"]["itemId"]
        for channel in (channel_a1, channel_a2):
            frame_list = env.channel_wait(channel, 1, 10)
            for frame in frame_list:
                frame_check(frame, "a notification")
            one = notification_list_of(frame_list)[0]
            check(one["event"] == "partitionChanged" and one["detail"]["revision"] == data["revision"] and one["detail"]["itemIdList"] == [item_id]
                  and one["detail"]["isItemIdListComplete"] is True and one["actor"]["clientInstanceId"] == INSTANCE_A2
                  and one["detail"]["ownerRef"] == OWNER_REF and one["detail"]["partition"] == "real" and one["detail"]["isDeleted"] is False,
                  f"item/create of the tab a2: partitionChanged, revision {data['revision']}, the item, the actor a2")
        check(notification_list_of(env.channel_wait(channel_b, 1, 3)) == [], "account b, on a space of the same key of its own, is told nothing")
        env.channel_wait(channel_empty, 1, 10)

        step("notify: what tells nothing, what tells once")
        ok(env, "POST", "/item/lock/set", dict(place, itemId=item_id, isLocked=False))
        refused(env, -3, 404, "a refused write", "POST", "/item/update", dict(place, itemId="w4zzzzzzzzz", hashBase="x", text="y"))
        check(notification_list_of(env.channel_wait(channel_a1, 1, 3)) == [], "a write that changed nothing and a refused one tell nothing")
        ok(env, "POST", "/record/set", dict(place, key="one", name="One"))
        one = notification_list_of(env.channel_wait(channel_a1, 1, 10))[0]
        check(one["detail"]["itemIdList"] == [item_id] and one["actor"]["clientInstanceId"] == "",
              "a record changed names its item; a request naming no client instance has the actor ''")
        ok(env, "POST", "/partition/rename", dict(place, partition="renamed"))
        one = notification_list_of(env.channel_wait(channel_a1, 1, 10))[0]
        check(one["event"] == "partitionChanged" and one["detail"]["partition"] == "renamed" and one["detail"]["itemIdList"] == [], "a rename")
        ok(env, "POST", "/partition/delete", place)
        one = notification_list_of(env.channel_wait(channel_a1, 1, 10))[0]
        check(one["detail"]["isDeleted"] is True, "a deletion mark")
        ok(env, "POST", "/partition/delete", dict(place, isPurged=True))
        event_list = [one["event"] for one in notification_list_of(env.channel_wait(channel_a1, 2, 10))]
        check(event_list == ["partitionChanged", "partitionRemoved"], f"a purge: its mark, then the partition removed: {event_list}")
        ok(env, "POST", "/space/delete", {"space": "notify"})
        one = notification_list_of(env.channel_wait(channel_a1, 1, 10))[0]
        check(one["event"] == "spaceRemoved" and one["detail"] == {"key": "notify"}, "the space removed")
        for channel in (channel_a2, channel_empty):
            env.channel_wait(channel, 6, 3)
    finally:
        for channel in (channel_a1, channel_a2, channel_b, channel_empty):
            if channel is not None:
                env.channel_close(channel)

