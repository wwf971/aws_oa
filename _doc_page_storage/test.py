# test of the storage service. the contract is exercised by one flow
# (test_flow.py, route by route); the items say where it runs:
#
#   backend  (default) needs no deployed architecture: creates a TEMPORARY
#            stack from zero (table, bucket, user table, lambda, and the
#            notification channel: its table and websocket api) under the
#            prefix {prefix}-temp-{timestamp}, runs the flow through the temp
#            lambda with fabricated authorizer claims (what api gateway hands
#            the lambda after it checked a token), PUTs and GETs the signed s3
#            urls over https as a browser does, opens real websockets on the
#            channel and hears the writes of the flow, then removes every temp
#            resource. this reproduces ensurement, operation and removal of
#            the architecture.
#            the users are fabricated too: the temp stack has its own user
#            table (the schema of the one of _0_auth_cognito), so no real
#            account is touched and no cognito user is needed.
#            exception to the from-zero rule: the lambda execution role has a
#            STABLE name ({prefix}-temp-stable--api-role, with the -temp-
#            marker so --clean finds it) and is kept across runs, because a
#            freshly created role can stay un-assumable by lambda for
#            minutes (/doc/aws_oa_impl.md#iam-propagation); only its inline
#            policy is rewritten each run for the current temp resources.
#            the log group the temp lambda wrote to is removed with it; when
#            that is denied to the deploying iam user it is left behind, and
#            reported at the end with the iam statement to attach.
#   local    no aws at all: the same flow against the service running on
#            in-memory stand-ins of the table and the bucket (test_memory.py),
#            and what is too long to do on aws: writes that take more than
#            one transaction (a group of 130 items, a list of 130 records, an
#            item of 120 versions), a purge that runs out of time and is
#            asked again, a preference of where bytes are kept changed while
#            a write is tried again. fast; it is what to run while changing
#            the backend.
#   api      the DEPLOYED http api (ensure_architect.py must have been run),
#            over https: the first part of check_deploy.py (GET /status with
#            cors headers, the cors preflight, http 401 without a token).
#
# the flow holds EVERY answer against the one response format of the service
# ({ code, message, data }, code an integer, no other key), walks every route
# with requests that go wrong in every way, and makes the service fail on
# purpose (claims it cannot read) to see the same format with http 500.
#
# the pure rules of an item have their own unit test: test_item_logic.py.
# everything on aws is made and removed by this script and ensure_architect.py
# (the temp stack through the same functions as the real one); an aws call
# denied to the deploying iam user is listed at the end with the iam policy
# to attach (exit code 2).
#
# run the default item:   python3 test.py
# run selected items:     python3 test.py local
#                         python3 test.py api backend
# clean test residue:     python3 test.py --clean
# clean old-prefix residue:
#                         python3 test.py --clean --assume-prefix old-prefix

import argparse
import base64
import contextlib
import gzip
import io
import hashlib
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "backend"))
sys.path.insert(0, str(DIR_SELF.parent / "aws_utils"))

from aws_utils import (
    TestFail,
    bucket_delete,
    check,
    check_count,
    denied_record,
    denied_report,
    http_api_delete,
    id_generate,
    id_ms48_generate,
    lambda_delete,
    lambda_invoke_permission_ensure,
    lambda_log_group_delete,
    lambda_role_delete,
    step,
    table_delete,
    table_ensure,
    timestamp_resource_make,
    user_ensure,
    websocket_api_ensure,
    websocket_endpoint_build,
)
from config_gen import (
    NOTIFY_STAGE,
    aws_client_make,
    cognito_gen_load,
    config_load,
    names_build,
    service_config_build,
)
from botocore.exceptions import ClientError

from test_flow import (
    ANSWER_INLINE_MAX_TEST,
    AUTH_TIME_SEC,
    INSTANCE_A1,
    LIMIT_TEST,
    NOTIFY_TOPIC_MAX_TEST,
    OWNER_REF,
    OWNER_TYPE_ID,
    FlowEnv,
    SPACE,
    envelope_problem_get,
    flow_notify,
    flow_run,
    flow_status,
    flow_upload_parted,
    item_read,
    notification_list_of,
    ok,
    refused,
    sha1_base64,
)

ITEM_LIST = ["local", "backend", "api"]
ITEM_LIST_DEFAULT = ["backend"]

GROUP_ACCESS = "doc-storage"
# the role is reused, with its inline policy rewritten for the temp
# resources of this run; granting is quick, but not instant
IAM_PROPAGATE_SEC = 10

# the people of the flow: two accounts in the group, a token without the
# group, an account turned off, an account the flow requires MFA of and
# lifts it again, and claims no token has, on which the service itself fails
# (a failure nobody foresaw, made on purpose)
USER_NAME_LIST = ["a", "b", "nogroup", "disabled", "mfa", "broken"]


def claims_build(user_name, sub):
    """the claims of an access token, as the jwt authorizer of api gateway
    hands them to the lambda (every claim as text: a list claim arrives as
    "[a b]", a number such as auth_time as its digits)."""
    claims = {
        "sub": sub,
        "username": f"test-{user_name}",
        "token_use": "access",
        "auth_time": str(AUTH_TIME_SEC),
        "cognito:groups": "[other]" if user_name == "nogroup" else f"[{GROUP_ACCESS} other]",
    }
    if user_name == "broken":
        # groups that are neither a text nor a list: reading them raises
        claims["cognito:groups"] = 5
    return claims


def test_run(args):
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    if args.clean:
        test_resources_clean(config)
        return
    item_list = args.items or ITEM_LIST_DEFAULT
    if "local" in item_list:
        test_local()
    if "api" in item_list:
        test_api()
    if "backend" in item_list:
        test_backend(config)
    denied_count = denied_report()
    print(f"\nall {check_count()} checks passed" + (f"; {denied_count} aws call(s) denied, see above" if denied_count else ""))
    if denied_count:
        raise SystemExit(2)


# ---------------------------------------------------------------- item: local


class FlowEnvLocal(FlowEnv):
    """the service on in-memory stand-ins; a request and its answer still
    pass through json, as over the wire. is_notify: with the notification
    channel, its table and the channels in memory too (a channel is a
    connection id; what the service posts to it is kept by PosterMemory)."""

    def __init__(self, is_notify=True, upload_parted=None):
        from notify_channel_util import NotifyChannel, NotifyTableMemory, PosterMemory
        from storage_service import StorageService, notify_topic_resolve
        from test_memory import MemoryBucket, MemoryDb

        self.is_notify = is_notify
        if upload_parted is not None:
            self.upload_parted = upload_parted
        # what the clock of the channel and of the service is moved by (a ticket, a session left to expire)
        self.clock_offset_ms = 0
        self.connection_count = 0
        self.notify_table = NotifyTableMemory()
        self.poster = PosterMemory()
        self.notify = NotifyChannel(
            self.notify_table, self.poster,
            {"url": "memory://notify", "topicMax": NOTIFY_TOPIC_MAX_TEST},
            notify_topic_resolve,
            time_ms_get=lambda: int(time.time() * 1000) + self.clock_offset_ms,
        ) if is_notify else None
        self.db = MemoryDb()
        self.bucket = MemoryBucket()
        self.claims_by_user = {name: claims_build(name, f"sub-{name}") for name in USER_NAME_LIST}
        self.user_by_sub = user_by_sub = {
            f"sub-{name}": {
                "user_id": f"user{index}000000000000", "name": f"Test {name}", "username": f"test-{name}",
                "status": "disabled" if name == "disabled" else "active",
            }
            for index, name in enumerate(USER_NAME_LIST)
        }
        config = {
            "groupAccess": GROUP_ACCESS,
            "auth": {"kind": "cognito", "region": "local", "userPoolId": "local_pool", "clientIdList": ["local-client"]},
            "limit": dict(LIMIT_TEST),
            "answerInlineMax": ANSWER_INLINE_MAX_TEST,
            "urlGetExpireSec": 300,
            "urlPutExpireSec": 900,
            "uploadParted": dict(self.upload_parted),
        }
        self.service = StorageService(
            self.db, self.bucket, config,
            group_list_get=lambda claims: claims.get("cognito:groups", "").strip("[]").split(),
            user_get=lambda claims: user_by_sub[claims["sub"]],
            id_make=id_ms48_generate,
            id_random_make=id_generate,
            time_ms_get=lambda: int(time.time() * 1000) + self.clock_offset_ms,
            notify=self.notify,
            user_by_id_get=lambda user_id: next((dict(one) for one in user_by_sub.values() if one["user_id"] == user_id), None),
        )

    def user_id_of(self, user):
        return self.user_by_sub[self.claims_by_user[user]["sub"]]["user_id"]

    def call(self, method, path, args=None, user="a", is_time_left=None, header_dict=None):
        args = json.loads(json.dumps(args if args is not None else {}))
        query = {key: str(value) for key, value in args.items()} if method == "GET" and isinstance(args, dict) else {}
        # the service prints the trace of a failure nobody foresaw; the ones
        # the flow makes on purpose are not shown
        with contextlib.redirect_stderr(io.StringIO() if user == "broken" else sys.stderr):
            status, answer = self.service.request(
                method, path, query, args if method != "GET" else {}, self.claims_by_user.get(user), is_time_left,
                header_dict or {},
            )
        return status, json.loads(json.dumps(answer))

    def websocket_event(self, route_key, connection_id, **rest):
        return self.notify.handle(dict({"requestContext": {"routeKey": route_key, "connectionId": connection_id}}, **rest))

    def channel_open(self, ticket):
        self.connection_count += 1
        connection_id = f"conn{self.connection_count:04d}="
        answer = self.websocket_event("$connect", connection_id, queryStringParameters={"ticket": ticket})
        return connection_id if answer["statusCode"] == 200 else None

    def channel_wait(self, handle, count, sec):
        # the service posts within the request: what it posted is there already
        return self.poster.frame_list_take(handle)

    def channel_send(self, handle, frame):
        answer = self.websocket_event(frame.get("action") or "$default", handle, body=json.dumps(frame))
        return json.loads(answer["body"])

    def channel_close(self, handle):
        self.websocket_event("$disconnect", handle)

    def upload(self, url, header_map, data):
        return self.bucket.url_put_send(url, header_map, data)

    def download(self, url):
        return self.bucket.url_get_read(url)

    def object_key_list(self):
        return sorted(self.bucket.object_by_key)

    def object_tagged_list(self):
        return sorted(key for key in self.bucket.tag_by_key if key in self.bucket.object_by_key)

    def row_count(self):
        return len(self.db.row_by_key)

    def profile_set(self, user, field_dict):
        self.user_by_sub[self.claims_by_user[user]["sub"]].update(field_dict)


def test_local():
    step("local: the contract flow against the service on in-memory stand-ins")
    env = FlowEnvLocal()
    flow_run(env)
    flow_local_long(env)
    flow_local_id(env)
    flow_local_attempt(env)
    flow_local_notify(env)
    flow_local_upload_parted(env)
    flow_local_peer(env)
    test_local_door()
    step("local: a deployment without the notification channel, nor uploads in parts")
    env_plain = FlowEnvLocal(is_notify=False, upload_parted={"isEnabled": False})
    flow_status(env_plain)
    flow_notify(env_plain)
    flow_upload_parted(env_plain, {"place": {"space": SPACE, "partitionId": "w4zzzzzzzzz"}})


def flow_local_peer(env):
    """the peer door (doc_page_storage_impl.md#the-peer-door): a route of an
    account asked by another service of the backend, without a token: the
    account by its user id, no group asked, its writes told with the client
    instance the asking service names. the event of the lambda answers the
    answer itself."""
    step("local: the peer door: a route of an account, by its user id")

    def peer(user_id, method, path, args=None, client_instance_id="", time_zone=None):
        status, answer = env.service.request_peer(user_id, method, path, json.loads(json.dumps(args or {})), time_zone, client_instance_id)
        problem = envelope_problem_get(status, answer)
        if problem:
            raise TestFail(f"peer {method} {path}: not {{ code, message, data }}: {problem}: {answer}")
        return status, answer

    user_a = env.user_id_of("a")
    status, answer = peer("", "GET", "/status")
    check(status == 200 and answer["code"] == 0 and answer["data"]["service"] == "react-doc-storage", "GET /status at the peer door, without an account")
    identity = {"space": "peer", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    status, answer = peer(user_a, "POST", "/partition/create", identity)
    check(answer["code"] == 0 and answer["data"]["isCreated"] is True, "a partition made through the peer door, as the account a")
    partition_id = answer["data"]["partition"]["partitionId"]
    listed = ok(env, "GET", "/partition/list", {"space": "peer"})["partitionList"]
    check([one["partitionId"] for one in listed] == [partition_id], "the page of the account a sees it: one account, two doors")
    status, answer = peer(env.user_id_of("nogroup"), "GET", "/partition/list", {"space": "peer"})
    check(answer["code"] == 0 and answer["data"]["partitionList"] == [], "no group is asked at the peer door; another account sees nothing of a's")
    status, answer = peer("nobody0000000000", "GET", "/partition/list", {"space": "peer"})
    check(status == 403 and answer["code"] == -8 and answer["data"]["reason"] == "accountUnknown", "an account the user table does not know: -8 accountUnknown")
    status, answer = peer(env.user_id_of("disabled"), "GET", "/partition/list", {"space": "peer"})
    check(status == 403 and answer["data"]["reason"] == "accountDisabled", "a disabled account: -8 accountDisabled")
    status, answer = peer("", "GET", "/partition/list", {"space": "peer"})
    check(status == 400 and answer["code"] == -1, "a route of an account without a user id: -1")
    status, answer = peer(user_a, "GET", "/nothing")
    check(status == 404 and answer["code"] == -3, "no such route: -3")
    status, answer = peer(user_a, "POST", "/item/create", {"space": "peer", "partitionId": partition_id, "lang": "md", "text": "x"}, client_instance_id="NOT VALID")
    check(status == 400 and answer["code"] == -1, "a client instance out of the grammar: -1")
    status, answer = peer(user_a, "GET", "/partition/list", {"space": "peer"}, time_zone="+9")
    check(status == 400 and answer["code"] == -1, "a time zone out of the grammar: -1")

    step("local: the peer door: a write is told with the client instance the asking service names")
    channel = env.channel_open(ok(env, "POST", "/notify/ticket", {"space": "peer"})["ticket"])
    status, answer = peer(user_a, "POST", "/item/create", {"space": "peer", "partitionId": partition_id, "lang": "md", "text": "from a peer"},
                          client_instance_id=INSTANCE_A1, time_zone="+09")
    check(answer["code"] == 0 and answer["data"]["item"]["timeCreated"].endswith("+09"), "an item made through the peer door, its time in the zone asked")
    notification_list = notification_list_of(env.channel_wait(channel, 1, 0))
    check(len(notification_list) == 1 and notification_list[0]["actor"] == {"userId": user_a, "clientInstanceId": INSTANCE_A1},
          f"the channel of a's space is told, the actor the account and the client instance named: {notification_list}")
    env.channel_close(channel)

    step("local: the peer door: the event of the lambda")
    import lambda_function

    held = lambda_function._service
    lambda_function._service = env.service
    try:
        answer = lambda_function.lambda_handler({"kind": "peer", "userId": user_a, "method": "GET", "path": "/partition/list", "args": {"space": "peer"}}, None)
        check(answer.get("code") == 0 and len(answer["data"]["partitionList"]) == 1 and set(answer) <= {"code", "message", "data"},
              "an event { kind: peer } is answered with the answer itself")
        answer = lambda_function.lambda_handler({"kind": "peer", "userId": user_a, "method": "POST", "path": "/partition/create", "args": 5}, None)
        check(answer.get("code") == -1, "args that are not a mapping: -1")
    finally:
        lambda_function._service = held
    ok(env, "POST", "/space/delete", {"space": "peer", "isPurged": True})


def flow_local_upload_parted(env):
    """what takes days on aws: a session that expired is swept, its parts
    removed; a partition removed takes its open uploads with it."""
    identity = {"space": "parted", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    place = {"space": "parted", "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}
    step("local: uploads in parts: an expired session is swept")
    begun = ok(env, "POST", "/data/upload/parted/begin", dict(place, size=3000))
    target = ok(env, "POST", "/data/upload/parted/target", dict(place, uploadId=begun["uploadId"], partList=[{"partNumber": 1, "sha1": sha1_base64(b"\x01" * 2000)}]))
    check(env.upload(target["partList"][0]["url"], target["partList"][0]["headerMap"], b"\x01" * 2000) == 200, "a part is sent")
    env.clock_offset_ms = 3 * 86400000
    try:
        refused(env, -3, 404, "get of an expired session", "GET", "/data/upload/parted/get", dict(place, uploadId=begun["uploadId"]))
        check(ok(env, "GET", "/data/upload/parted/list", {"space": "parted"})["uploadList"] == [], "list sweeps it")
        check(env.bucket.parted_by_id == {}, "and its parts are gone")
    finally:
        env.clock_offset_ms = 0
    step("local: uploads in parts: a complete one nobody named is swept with its object")
    begun = ok(env, "POST", "/data/upload/parted/begin", dict(place, size=1500))
    target = ok(env, "POST", "/data/upload/parted/target", dict(place, uploadId=begun["uploadId"], partList=[{"partNumber": 1, "sha1": sha1_base64(b"\x02" * 1500)}]))
    env.upload(target["partList"][0]["url"], target["partList"][0]["headerMap"], b"\x02" * 1500)
    ok(env, "POST", "/data/upload/parted/complete", dict(place, uploadId=begun["uploadId"], hash=hashlib.sha1(b"\x02" * 1500).hexdigest()))
    check(len([key for key in env.object_key_list() if key.startswith("data/")]) == 1, "its object is there")
    env.clock_offset_ms = 3 * 86400000
    try:
        refused(env, -3, 404, "a write naming an expired upload", "POST", "/item/create", dict(place, lang="", uploadId=begun["uploadId"]))
        ok(env, "GET", "/data/upload/parted/list", {"space": "parted"})
        check(not [key for key in env.object_key_list() if key.startswith("data/")], "list sweeps it, its object removed")
    finally:
        env.clock_offset_ms = 0
    step("local: uploads in parts: a partition purged takes its open uploads")
    ok(env, "POST", "/data/upload/parted/begin", dict(place, size=3000))
    check(len(env.bucket.parted_by_id) == 1, "an upload is open")
    check(ok(env, "POST", "/partition/delete", dict(place, isPurged=True)) == {}, "the partition is purged")
    check(env.bucket.parted_by_id == {} and ok(env, "GET", "/data/upload/parted/list", {"space": "parted"})["uploadList"] == [], "its upload is aborted, its session gone")
    check(ok(env, "POST", "/space/delete", {"space": "parted"}) == {}, "the space is deleted")


def flow_local_notify(env):
    """what the notification channel does that the flow does not reach on aws
    in a few seconds: a request of many writes told once, a ticket expiring,
    a channel gone without saying goodbye, the rows of a channel removed."""
    step("local: notify: a write in several steps is told once")
    header = {"X-Client-Instance-Id": INSTANCE_A1}
    channel = env.channel_open(ok(env, "POST", "/notify/ticket", {"space": "many"})["ticket"])
    identity = {"space": "many", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    place = {"space": "many", "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}
    for index in range(130):
        ok(env, "POST", "/item/create", dict(place, lang="md", text=f"item {index}", groupPath="big"))
    check(len(notification_list_of(env.channel_wait(channel, 131, 0))) == 131, "131 writes, 131 notifications")
    data = ok(env, "POST", "/group/move", dict(place, groupPathFrom="big", groupPathTo="moved"), header_dict=header)
    notification_list = notification_list_of(env.channel_wait(channel, 3, 0))
    check(len(notification_list) == 1 and notification_list[0]["detail"]["revision"] == data["revision"],
          f"a group/move of 130 items in 3 transactions: one notification, of its last revision {data['revision']}")
    detail = notification_list[0]["detail"]
    check(len(detail["itemIdList"]) == 100 and detail["isItemIdListComplete"] is False, "the first 100 items, and it says there were more")

    step("local: notify: a channel gone without $disconnect is forgotten at the next notification")
    channel_gone = env.channel_open(ok(env, "POST", "/notify/ticket", {"space": "many"})["ticket"])
    env.poster.gone_set.add(channel_gone)
    row_count = len(env.notify_table.row_by_key)
    ok(env, "POST", "/item/create", dict(place, lang="md", text="one more"))
    check(len(notification_list_of(env.channel_wait(channel, 1, 0))) == 1, "the open channel is told")
    check(len(env.notify_table.row_by_key) == row_count - 3, "the rows of the gone one are removed: itself, its topic, its subscription")

    step("local: notify: a ticket expires")
    ticket = ok(env, "POST", "/notify/ticket", {"space": "many"})["ticket"]
    env.clock_offset_ms = 61000
    try:
        check(env.channel_open(ticket) is None, "a ticket older than ticketExpireSec opens nothing")
    finally:
        env.clock_offset_ms = 0

    step("local: notify: closing a channel removes its rows")
    env.channel_close(channel)
    ok(env, "POST", "/space/delete", {"space": "many", "isPurged": True})
    left_list = [key for key in env.notify_table.row_by_key if not key[0].startswith("k#")]
    check(left_list == [], f"no channel, topic or subscription row is left: {left_list}")
    check(env.poster.frame_list_by_id.get(channel) is None, "and nothing was posted to it after it closed")


def flow_local_attempt(env):
    """a write is tried again when somebody else wrote meanwhile. here the
    other writer changes where the item prefers its bytes, between the first
    attempt of an update (which put the bytes into the bucket) and its
    transaction: the update is applied by the second attempt, which keeps them
    in a row, and the object of the first attempt is not left behind."""
    step("local: the preference changed while a write is tried again")
    identity = {"space": "attempt", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    place = {"space": "attempt", "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}
    item = ok(env, "POST", "/item/create", dict(place, lang="md", text="one", storagePreference="objectStorage"))["item"]
    check([one["dataPlace"] for one in item["versionList"]] == ["objectStorage"] and len(env.object_key_list()) == 1, "the first version is in the bucket")
    transact_real = env.db.transact
    state = {"isArmed": True, "count": 0}

    def transact_other_first(action_list):
        state["count"] += 1
        if state["isArmed"]:
            state["isArmed"] = False
            ok(env, "POST", "/item/meta/set", dict(place, itemId=item["itemId"], storagePreference="database"))
        return transact_real(action_list)

    env.db.transact = transact_other_first
    try:
        data = ok(env, "POST", "/item/update", dict(place, itemId=item["itemId"], hashBase=item["versionList"][0]["hash"], text="two", mode="newVersion"))
    finally:
        env.db.transact = transact_real
    check(state["count"] == 3, f"the update took two attempts (the meta/set of the other writer between them): {state['count']} transactions")
    check(data["item"]["storagePreference"] == "database" and [one["dataPlace"] for one in data["item"]["versionList"]] == ["objectStorage", "database"],
          "the version follows the preference the applied attempt read: a row")
    check(len(env.object_key_list()) == 1, "the object the first attempt put is gone: only the first version's is there")
    check(item_read(env, place, item["itemId"])[1]["text"] == "two", "and the version is read back")
    ok(env, "POST", "/space/delete", {"space": "attempt", "isPurged": True})
    check(env.row_count() == 2 and env.object_key_list() == [], "nothing is left")


def flow_local_id(env):
    """two ms_48 ids made in the same millisecond can be the same. here the
    id source is made to give the same id twice: the service draws again."""
    step("local: an id that is taken is drawn again")
    id_list = []
    id_make_real = env.service.id_make
    env.service.id_make = lambda: id_list.pop(0) if id_list else id_make_real()
    try:
        id_list[:] = ["w4samespc0a", "w4samespc0a", "w4samespc0b"]
        space_a = ok(env, "POST", "/space/ensure", {"space": "one"})["space"]
        space_b = ok(env, "POST", "/space/ensure", {"space": "one"}, user="b")["space"]
        check(space_a["spaceId"] == "w4samespc0a" and space_b["spaceId"] == "w4samespc0b" and not id_list,
              "two accounts never get the same space id: the second one is drawn again")
        identity = {"space": "one", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID}
        id_list[:] = ["w4sameprt0a", "w4sameprt0a", "w4sameprt0b"]
        partition_1 = ok(env, "POST", "/partition/create", dict(identity, partition="real"))["partition"]
        partition_2 = ok(env, "POST", "/partition/create", dict(identity, partition="example"))["partition"]
        check(partition_1["partitionId"] == "w4sameprt0a" and partition_2["partitionId"] == "w4sameprt0b" and not id_list,
              "nor two partitions of a space the same id")
        place = {"space": "one", "partitionId": partition_1["partitionId"]}
        id_list[:] = ["w4sameitm0a", "w4version01", "w4sameitm0a", "w4version02", "w4sameitm0b"]
        item_1 = ok(env, "POST", "/item/create", dict(place, lang="md", text="one"))["item"]
        item_2 = ok(env, "POST", "/item/create", dict(place, lang="md", text="two"))["item"]
        check(item_1["itemId"] == "w4sameitm0a" and item_2["itemId"] == "w4sameitm0b" and not id_list,
              "nor two items of a partition")
        check(len(ok(env, "GET", "/partition/get", place)["itemList"]) == 2, "both items are there")
    finally:
        env.service.id_make = id_make_real
    ok(env, "POST", "/space/delete", {"space": "one", "isPurged": True})
    ok(env, "POST", "/space/delete", {"space": "one", "isPurged": True}, user="b")
    check(env.row_count() == 2 and env.object_key_list() == [], "nothing is left")


def test_local_door():
    """the handler of the lambda, run here without its environment: the
    making of the service fails (no table is named), and the answer is still
    in the response format."""
    step("local: the lambda handler answers in the response format when the service cannot even be made")
    import lambda_function

    def handler_answer(event):
        with contextlib.redirect_stderr(io.StringIO()):
            response = lambda_function.lambda_handler(event, None)
        answer = json.loads(response["body"])
        problem = envelope_problem_get(response["statusCode"], answer)
        if problem:
            raise TestFail(f"the event {event} is not answered as {{ code, message, data }}: {problem}: {answer}")
        return response["statusCode"], answer

    status, answer = handler_answer({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/status"})
    check(status == 500 and answer["code"] < 0 and answer["message"] == "the service failed: KeyError",
          f"no environment: http 500, code {answer['code']}, \"{answer['message']}\"")
    status, answer = handler_answer({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/item/create", "body": "{not json"})
    check(status == 400 and answer["code"] == -1, "a body that is not json: -1 / http 400")
    for event in ([], "text", None, {"headers": 5}):
        status, answer = handler_answer(event)
        check(status == 500 and answer["code"] < 0, f"the event {json.dumps(event)}: http 500, code {answer['code']}")


def flow_local_long(env):
    """what one transaction does not hold, and a purge cut short. run after
    the flow, which leaves the account empty."""
    identity = {"space": "long", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    place = {"space": "long", "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}
    count = 130

    step("local: a group of 130 items moves in several writes")
    for index in range(count):
        ok(env, "POST", "/item/create", dict(place, lang="md", text=f"item {index}", groupPath="big" if index % 2 else "big/inner",
                                            record={"key": f"key-{index:03d}", "kind": "note"}))
    data = ok(env, "POST", "/group/move", dict(place, groupPathFrom="big", groupPathTo="moved"))
    check(len(data["itemList"]) == count and len({one["itemId"] for one in data["itemList"]}) == count, f"all {count} items are answered, each once")
    check(data["revision"] == count + 3, f"in 3 writes of at most 60 items: the revision is {count} + 3")
    index = ok(env, "GET", "/partition/get", place)
    check(sorted({one["groupPath"] for one in index["itemList"]}) == ["moved", "moved/inner"], "every item is in the target")
    check(all(one["eventList"][-1]["eventType"] == "move" and len(one["eventList"]) == 2 for one in index["itemList"]), "each was moved once")
    data = ok(env, "POST", "/group/move", dict(place, groupPathFrom="moved", groupPathTo="moved/deeper"))
    index = ok(env, "GET", "/partition/get", place)
    check(sorted({one["groupPath"] for one in index["itemList"]}) == ["moved/deeper", "moved/deeper/inner"] and len(data["itemList"]) == count,
          "a target inside the group itself: every item goes one level down, once")

    step("local: a list of 130 records is reordered in several writes")
    key_list = [one["key"] for one in index["recordList"]]
    check(key_list == [f"key-{number:03d}" for number in range(count)], "the records are in the order they were made")
    revision = index["partition"]["revision"]
    data = ok(env, "POST", "/record/order/set", dict(place, keyList=list(reversed(key_list))))
    index = ok(env, "GET", "/partition/get", place)
    check([one["key"] for one in index["recordList"]] == list(reversed(key_list)), "the whole list is in the new order")
    check(data["revision"] == revision + 3 and index["partition"]["revision"] == revision + 3, "in 3 writes of at most 60 records")
    data = ok(env, "POST", "/record/order/set", dict(place, keyList=key_list[100:103]))
    check([one["key"] for one in ok(env, "GET", "/partition/get", place)["recordList"]][:5] == key_list[100:103] + [key_list[129], key_list[128]],
          "the keys named come first, the others keep their order")

    step("local: an item of 120 versions is imported, its bytes written before the write that names them")
    version_id_list = [id_ms48_generate(time_ms=1792493397410 + number) for number in range(120)]
    item = {
        "itemId": "w4ddddddddd", "lang": "md", "versionIdHead": version_id_list[-1],
        "versionList": [
            {"versionId": version_id, "versionIdPrevList": version_id_list[max(number - 1, 0):number], "time": "20250101_00000000+00", "note": f"v{number}"}
            for number, version_id in enumerate(version_id_list)
        ],
    }
    version_list = [{"versionId": version_id, "text": f"version {number}"} for number, version_id in enumerate(version_id_list)]
    row_count = env.row_count()
    data = ok(env, "POST", "/item/import", dict(place, item=item, versionList=version_list))
    check(len(data["item"]["versionList"]) == 120 and env.row_count() == row_count + 121, "the item is there: one row, and one per version for its bytes")
    answer_list = ok(env, "POST", "/item/get/list", dict(place, requestList=[
        {"itemId": "w4ddddddddd", "versionId": version_id_list[0]}, {"itemId": "w4ddddddddd", "versionId": "head"}]))["answerList"]
    check([one["data"]["version"]["text"] for one in answer_list] == ["version 0", "version 119"], "its versions are read")
    ok(env, "POST", "/item/import", dict(place, item=item, versionList=[dict(one, text=one["text"] + " again") for one in version_list]))
    check(env.row_count() == row_count + 121, "importing it again leaves no bytes of the item it replaced")
    refused(env, -10, 413, "an item whose metadata passes itemMetaSizeMax", "POST", "/item/import",
            dict(place, item=dict(item, versionList=[dict(one, note="n" * 200) for one in item["versionList"]]), versionList=version_list), limit="itemMetaSizeMax")
    check(env.row_count() == row_count + 121, "a refused import leaves no bytes behind")

    step("local: a purge that runs out of time is asked again")
    upload = ok(env, "POST", "/data/upload/begin", dict(place, size=5000))
    env.upload(upload["url"], upload["headerMap"], b"\x02" * 5000)
    ok(env, "POST", "/item/create", dict(place, lang="", uploadId=upload["uploadId"]))
    space = ok(env, "GET", "/space/get", {"space": "long"})["space"]
    check(space["itemCount"] == count + 2 and space["size"] > 5000, "the space counts the items")
    status, answer = env.call("POST", "/partition/delete", dict(place, isPurged=True), is_time_left=lambda: False)
    check(status == 200 and answer["code"] == 0 and answer["data"]["partition"]["isDeleted"] is True,
          "the purge did not finish: the partition is answered, marked deleted")
    refused(env, -1, 400, "restoring a partition that is being purged", "POST", "/partition/restore", place)
    refused(env, -1, 400, "a write into it", "POST", "/item/create", dict(place, lang="md", text="x"))
    check(ok(env, "GET", "/space/get", {"space": "long"})["space"]["partitionCount"] == 1, "the space still counts it")
    status, answer = env.call("POST", "/space/delete", {"space": "long", "isPurged": True}, is_time_left=lambda: False)
    check(status == 200 and answer["data"].get("space", {}).get("key") == "long", "space/delete with isPurged cut short answers the space")
    check(ok(env, "POST", "/partition/delete", dict(place, isPurged=True)) == {}, "asked again, the purge finishes")
    space = ok(env, "GET", "/space/get", {"space": "long"})["space"]
    check(space["partitionCount"] == 0 and space["itemCount"] == 0 and space["size"] == 0, "the space counts nothing any more")
    check(ok(env, "POST", "/space/delete", {"space": "long"}) == {}, "and is deleted")
    check(env.object_key_list() == [] and env.row_count() == 2 and ok(env, "GET", "/account")["usage"] == {"spaceCount": 0, "size": 0},
          "nothing is left: no object, the two account rows")


# ------------------------------------------------------------------ item: api


def test_api():
    """the deployed http api over https: the first part of check_deploy.py."""
    from check_deploy import check_https

    check_https()


# -------------------------------------------------------------- item: backend


class FlowEnvAws(FlowEnv):
    """the temp stack: requests are invocations of the temp lambda with the
    event api gateway would hand it; the signed urls are used over https; a
    channel is a real websocket on the websocket api of the temp stack."""

    is_notify = True

    def __init__(self, lambda_client, s3, dynamodb, names, claims_by_user):
        self.response_last = None
        # frames a channel got while an answer was waited for: { id(ws): [frame] }
        self.frame_held_by_id = {}
        self.lambda_client = lambda_client
        self.s3 = s3
        self.dynamodb = dynamodb
        self.names = names
        self.claims_by_user = claims_by_user

    def call(self, method, path, args=None, user="a", header_dict=None):
        event = {
            "version": "2.0",
            "rawPath": path,
            "headers": header_dict or {},
            "requestContext": {"http": {"method": method, "path": path}},
        }
        if user is not None:
            event["requestContext"]["authorizer"] = {"jwt": {"claims": self.claims_by_user[user]}}
        if method == "GET":
            event["queryStringParameters"] = {key: str(value) for key, value in (args or {}).items()}
        else:
            event["body"] = json.dumps(args if args is not None else {})
        response = self.lambda_client.invoke(
            FunctionName=self.names["lambda_function"],
            InvocationType="RequestResponse",
            Payload=json.dumps(event).encode(),
        )
        payload = json.loads(response["Payload"].read())
        if response.get("FunctionError"):
            raise TestFail(f"lambda invocation failed: {payload}")
        self.response_last = payload
        body = payload["body"]
        if payload.get("isBase64Encoded"):
            body = gzip.decompress(base64.b64decode(body)).decode("utf-8")
        return payload["statusCode"], json.loads(body)

    def upload(self, url, header_map, data):
        request = Request(url, data=data, headers=header_map, method="PUT")
        try:
            with urlopen(request, timeout=60) as response:
                return response.status
        except HTTPError as error:
            return error.code

    def download(self, url):
        try:
            with urlopen(url, timeout=60) as response:
                return response.status, response.read()
        except HTTPError as error:
            return error.code, b""

    def object_key_list(self):
        key_list = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.names["bucket_data"]):
            key_list.extend(one["Key"] for one in page.get("Contents", []))
        return sorted(key_list)

    def object_tagged_list(self):
        key_list = []
        for key in self.object_key_list():
            tag_list = self.s3.get_object_tagging(Bucket=self.names["bucket_data"], Key=key).get("TagSet", [])
            if any(one["Key"] == "react-doc-storage" and one["Value"] == "upload" for one in tag_list):
                key_list.append(key)
        return key_list

    def row_count(self):
        count = 0
        for page in self.dynamodb.get_paginator("scan").paginate(
            TableName=self.names["table_data"], Select="COUNT", ConsistentRead=True
        ):
            count += page["Count"]
        return count

    def profile_set(self, user, field_dict):
        user_profile_set(self.dynamodb, self.names["table_user"], self.claims_by_user[user], field_dict)

    def channel_open(self, ticket):
        from websockets.sync.client import connect

        try:
            return connect(f"{self.names['notify_url']}?ticket={ticket}", open_timeout=15)
        except Exception as error:
            # a refused handshake is what the flow asks for; anything else is shown
            if not any(code in str(error) for code in ("HTTP 400", "HTTP 401", "HTTP 403")):
                print(f"  (the handshake failed: {type(error).__name__}: {error})")
            return None

    def channel_wait(self, handle, count, sec):
        frame_list = self.frame_held_by_id.pop(id(handle), [])
        time_end = time.time() + sec
        while len(frame_list) < count:
            time_left = time_end - time.time()
            if time_left <= 0:
                break
            try:
                frame_list.append(json.loads(handle.recv(timeout=time_left)))
            except TimeoutError:
                break
        return frame_list

    def channel_send(self, handle, frame):
        request_id = frame.get("requestId") or f"t{time.time_ns()}"
        handle.send(json.dumps(dict(frame, requestId=request_id)))
        time_end = time.time() + 15
        while time.time() < time_end:
            frame_got = json.loads(handle.recv(timeout=max(0.1, time_end - time.time())))
            data = frame_got.get("data") or {}
            if data.get("kind") == "answer" and data.get("requestId") == request_id:
                return frame_got
            self.frame_held_by_id.setdefault(id(handle), []).append(frame_got)
        raise TestFail(f"the channel did not answer {frame}")

    def channel_close(self, handle):
        handle.close()


def names_temp_build(config, prefix_temp):
    names = names_build({"name_prefix": prefix_temp})
    names["table_user"] = f"{prefix_temp}--user"
    # the execution role keeps a stable name and is reused across runs
    names["lambda_role"] = f"{config['name_prefix']}-temp-stable--api-role"
    return names


def user_table_temp_ensure(dynamodb, table_name):
    """a user table of its own for the temp stack, with the schema of the one
    of _0_auth_cognito (ensure_user_table.py: PK user_id, SK auth_id, a
    KEYS_ONLY gsi on auth_id), so the fabricated users of the test never
    reach the real one."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "user_id", "AttributeType": "S"},
            {"AttributeName": "auth_id", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "user_id", "KeyType": "HASH"},
            {"AttributeName": "auth_id", "KeyType": "RANGE"},
        ],
        gsi_list=[
            {
                "IndexName": "gsi_auth_id",
                "KeySchema": [{"AttributeName": "auth_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )


def user_profile_set(dynamodb, table_name, claims, field_dict):
    """fields of the profile row of a fabricated user in the temp user
    table, written as the account service writes them: status (text),
    mfa_required (bool), mfa_required_time and mfa_enabled_time (unix ms; 0
    removes it). the user is made when the table does not know it yet. the
    lambda reads the row for every request, so a change shows at the next one."""
    profile, _is_created = user_ensure(dynamodb, table_name, "cognito", claims["sub"], username=claims["username"])
    name_dict, value_dict, set_list, remove_list = {}, {}, [], []
    for key, value in field_dict.items():
        name_dict[f"#{key}"] = key
        if isinstance(value, bool):
            value_dict[f":{key}"] = {"BOOL": value}
        elif key.endswith("_time") and value:
            value_dict[f":{key}"] = {"N": str(value)}
        elif key.endswith("_time"):
            remove_list.append(f"#{key}")
            continue
        else:
            value_dict[f":{key}"] = {"S": value}
        set_list.append(f"#{key} = :{key}")
    expression = ""
    if set_list:
        expression += "SET " + ", ".join(set_list)
    if remove_list:
        expression += " REMOVE " + ", ".join(remove_list)
    params = {"ExpressionAttributeValues": value_dict} if value_dict else {}
    dynamodb.update_item(
        TableName=table_name,
        Key={"user_id": {"S": profile["user_id"]}, "auth_id": {"S": "profile"}},
        UpdateExpression=expression.strip(),
        ExpressionAttributeNames=name_dict,
        **params,
    )


def test_backend(config):
    """create the temp architecture from zero -> run the contract flow ->
    remove it."""
    from ensure_architect import (
        PERMISSION_ID_NOTIFY,
        api_lambda_ensure,
        api_role_ensure,
        data_bucket_ensure,
        data_table_ensure,
        notify_routes_ensure,
        notify_table_ensure,
    )

    prefix_temp = f"{config['name_prefix']}-temp-{timestamp_resource_make()}"
    names = names_temp_build(config, prefix_temp)

    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    logs = aws_client_make(config, "logs")
    s3 = aws_client_make(config, "s3")
    sts = aws_client_make(config, "sts")
    apigw = aws_client_make(config, "apigatewayv2")

    temp_resources_absent_check(dynamodb, lambda_client, s3, names)
    sub_suffix = timestamp_resource_make()
    claims_by_user = {name: claims_build(name, f"test-{name}-{sub_suffix}") for name in USER_NAME_LIST}

    # the temp stack always has the notification channel, whatever the config
    # of the deployment says: the test is of the whole service
    config_notify = json.loads(json.dumps(config))
    config_notify["doc_page_storage"]["notify"] = dict(config["doc_page_storage"].get("notify") or {}, enabled=True)

    try:
        step(f"backend: create temp architecture, prefix {prefix_temp}")
        region = config["aws"]["region_name"]
        account_id = sts.get_caller_identity()["Account"]
        data_table_ensure(dynamodb, names["table_data"])
        user_table_temp_ensure(dynamodb, names["table_user"])
        notify_table_ensure(dynamodb, names["table_notify"])
        data_bucket_ensure(
            s3, names["bucket_data"], region, prefix_temp, config["doc_page_storage"]["data"]["upload_keep_day"],
            int(config["doc_page_storage"]["upload_parted"]["expire_day"]),
        )
        notify_api_id, notify_api_endpoint = websocket_api_ensure(apigw, names["websocket_api"])
        names["notify_url"], notify_endpoint = websocket_endpoint_build(notify_api_endpoint, NOTIFY_STAGE)
        # the limits of the temp stack are the small ones of the flow
        service_config = service_config_build(config_notify, cognito_gen_load(), names["notify_url"])
        service_config["groupAccess"] = GROUP_ACCESS
        service_config["limit"] = dict(LIMIT_TEST)
        service_config["answerInlineMax"] = ANSWER_INLINE_MAX_TEST
        service_config["notify"]["topicMax"] = NOTIFY_TOPIC_MAX_TEST
        role_arn = api_role_ensure(iam, names, region, account_id, notify_api_id)
        # on the first run ever the role is made here: the creation of the
        # lambda is tried again until lambda can assume it (minutes)
        lambda_arn = api_lambda_ensure(
            lambda_client, names, config, role_arn, service_config, notify_endpoint=notify_endpoint
        )
        lambda_client.get_waiter("function_active_v2").wait(FunctionName=names["lambda_function"])
        notify_routes_ensure(apigw, notify_api_id, lambda_arn, region, config_notify["doc_page_storage"]["notify"]["throttle"])
        lambda_invoke_permission_ensure(
            lambda_client, names["lambda_function"], region, account_id, notify_api_id, PERMISSION_ID_NOTIFY
        )
        user_profile_set(dynamodb, names["table_user"], claims_by_user["disabled"], {"status": "disabled"})
        # the reused role had its inline policy rewritten above for the temp
        # resources of this run; give iam a moment to propagate it
        time.sleep(IAM_PROPAGATE_SEC)

        env = FlowEnvAws(lambda_client, s3, dynamodb, names, claims_by_user)
        env.upload_parted = service_config["uploadParted"]
        test_lambda_door(env)
        flow_run(env)
    finally:
        step("backend: remove temp architecture")
        error_list = temp_resource_set_delete(dynamodb, lambda_client, logs, s3, names, apigw)
        if error_list and sys.exc_info()[0] is None:
            raise error_list[0]


def test_lambda_door(env):
    """what the lambda does around the service: the event of api gateway in,
    an http response out."""
    step("backend: the lambda")
    status, answer = env.call("GET", "/status", user=None)
    check(status == 200 and answer["code"] == 0, f"the temp lambda answers GET /status: {answer.get('code')}")
    def event_answer(event):
        """the answer of the lambda to a raw event: (response of the lambda, its body as json)."""
        response = env.lambda_client.invoke(FunctionName=env.names["lambda_function"], Payload=json.dumps(event).encode())
        payload = json.loads(response["Payload"].read())
        if response.get("FunctionError") or not isinstance(payload, dict) or "statusCode" not in payload:
            raise TestFail(f"the lambda let its own error shape out for the event {event}: {payload}")
        answer = json.loads(payload["body"])
        problem = envelope_problem_get(payload["statusCode"], answer)
        if problem:
            raise TestFail(f"the event {event} is not answered as {{ code, message, data }}: {problem}: {answer}")
        return payload, answer

    event = {"version": "2.0", "rawPath": "/item/create", "body": "{not json", "requestContext": {
        "http": {"method": "POST"}, "authorizer": {"jwt": {"claims": env.claims_by_user["a"]}}}}
    payload, answer = event_answer(event)
    check(payload["statusCode"] == 400 and answer["code"] == -1, "a body that is not json: -1 / http 400, in the response format")
    check(payload["headers"]["content-type"].startswith("application/json"), "answers are json")
    # events api gateway never sends: whatever reaches the handler, the
    # answer is in the response format, never the error shape of the runtime
    for event in ({}, [], "text", None, {"requestContext": "text"}, {"requestContext": {"http": {"method": "POST"}}, "body": 5},
                  {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/account", "headers": "text"},
                  {"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": "text"}}}, "rawPath": "/account"}):
        payload, answer = event_answer(event)
        check(answer["code"] < 0 and payload["statusCode"] >= 400,
              f"the event {json.dumps(event)[:60]}: http {payload['statusCode']}, code {answer['code']}, in the response format")
    payload, answer = event_answer({"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": env.claims_by_user["broken"]}}},
                                    "rawPath": "/account"})
    check(payload["statusCode"] == 500 and answer["code"] < 0 and answer["message"].startswith("the service failed"),
          f"a failure inside the service: http 500, code {answer['code']}, \"{answer['message']}\"")

    event = {"version": "2.0", "rawPath": "/status", "headers": {"Accept-Encoding": "gzip, br"}, "requestContext": {"http": {"method": "GET"}}}
    response = env.lambda_client.invoke(FunctionName=env.names["lambda_function"], Payload=json.dumps(event).encode())
    payload = json.loads(response["Payload"].read())
    check("content-encoding" not in payload["headers"] and not payload.get("isBase64Encoded"), "a short answer is sent as it is")

    identity = {"space": "door", "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": "real"}
    place = {"space": "door", "partitionId": ok(env, "POST", "/partition/create", identity)["partition"]["partitionId"]}
    item_id = ok(env, "POST", "/item/create", dict(place, lang="md", text="long answer " * 100))["item"]["itemId"]
    args = dict(place, requestList=[{"itemId": item_id}] * 2)
    status, answer = env.call("POST", "/item/get/list", args, header_dict={"accept-encoding": "gzip, deflate, br"})
    check(env.response_last["headers"].get("content-encoding") == "gzip" and env.response_last.get("isBase64Encoded") is True,
          "a long answer is sent gzip to a caller that takes it")
    check(status == 200 and [one["data"]["version"]["text"] for one in answer["data"]["answerList"]] == ["long answer " * 100] * 2, "and reads the same")
    status, answer_plain = env.call("POST", "/item/get/list", args)
    check("content-encoding" not in env.response_last["headers"] and answer_plain == answer, "and as it is to a caller that does not")
    ok(env, "POST", "/space/delete", {"space": "door", "isPurged": True})


# ------------------------------------------------------------ cleanup helpers


def resource_list_delete(operation_list):
    """try every delete even if one fails, so one failure does not prevent
    the cleanup of the rest. operation_list: [(delete function, client,
    resource name)]. a delete denied to the deploying iam user is recorded
    (reported at the end) and the resource left behind; any other failure is
    returned."""
    error_list = []
    for operation, client, resource_name in operation_list:
        try:
            operation(client, resource_name)
        except Exception as error:
            text_need = f"remove a test resource: {operation.__name__} {resource_name}"
            if isinstance(error, ClientError) and denied_record(error, text_need):
                continue
            error_list.append(error)
            print(f"cleanup failed for {resource_name}: {error}")
    return error_list


def temp_resource_set_delete(dynamodb, lambda_client, logs, s3, names, apigw):
    """the temp stack of one run. the execution role is intentionally NOT
    deleted: it is reused across runs (see the head of this file); --clean
    removes it together with everything else."""
    return resource_list_delete([
        (http_api_delete, apigw, names["websocket_api"]),
        (table_delete, dynamodb, names["table_notify"]),
        (lambda_delete, lambda_client, names["lambda_function"]),
        (lambda_log_group_delete, logs, names["lambda_function"]),
        (table_delete, dynamodb, names["table_data"]),
        (table_delete, dynamodb, names["table_user"]),
        (bucket_delete, s3, names["bucket_data"]),
    ])


def test_resources_clean(config):
    """locate test resources by the configured prefix + '-temp-' marker and
    remove all of them: lambdas, their log groups, roles, tables, buckets."""
    name_marker = f"{config['name_prefix']}-temp-"
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    logs = aws_client_make(config, "logs")
    s3 = aws_client_make(config, "s3")

    function_name_list = [
        function["FunctionName"]
        for page in lambda_client.get_paginator("list_functions").paginate()
        for function in page["Functions"]
        if function["FunctionName"].startswith(name_marker) and function["FunctionName"].endswith("--api")
    ]
    role_name_list = [
        role["RoleName"]
        for page in iam.get_paginator("list_roles").paginate()
        for role in page["Roles"]
        if role["RoleName"].startswith(name_marker) and role["RoleName"].endswith("--api-role")
    ]
    table_name_list = [
        table_name
        for page in dynamodb.get_paginator("list_tables").paginate()
        for table_name in page["TableNames"]
        if table_name.startswith(name_marker) and table_name.endswith(("--data", "--user", "--notify"))
    ]
    apigw = aws_client_make(config, "apigatewayv2")
    websocket_api_name_list = []
    params = {}
    while True:
        page = apigw.get_apis(**params)
        websocket_api_name_list += [
            api["Name"] for api in page["Items"] if api["Name"].startswith(name_marker) and api["Name"].endswith("--notify")
        ]
        if "NextToken" not in page:
            break
        params["NextToken"] = page["NextToken"]
    bucket_name_list = [
        bucket["Name"]
        for bucket in s3.list_buckets()["Buckets"]
        if bucket["Name"].startswith(name_marker) and bucket["Name"].endswith("--data")
    ]
    # the log group of a temp lambda outlives it when its removal was denied
    log_group_prefix = f"/aws/lambda/{name_marker}"
    log_function_name_list = [
        group["logGroupName"][len("/aws/lambda/"):]
        for page in logs.get_paginator("describe_log_groups").paginate(logGroupNamePrefix=log_group_prefix)
        for group in page["logGroups"]
        if group["logGroupName"].endswith("--api")
    ]

    resource_count = (
        len(function_name_list) + len(role_name_list) + len(table_name_list) + len(bucket_name_list)
        + len(log_function_name_list) + len(websocket_api_name_list)
    )
    step(f"clean test resources matching {name_marker}*")
    if resource_count == 0:
        print("  no matching test resources found")
        return

    print(f"  found {resource_count} resource(s)")
    error_list = resource_list_delete(
        [(http_api_delete, apigw, name) for name in websocket_api_name_list]
        + [(lambda_delete, lambda_client, name) for name in function_name_list]
        + [(lambda_log_group_delete, logs, name) for name in log_function_name_list]
        + [(lambda_role_delete, iam, name) for name in role_name_list]
        + [(table_delete, dynamodb, name) for name in table_name_list]
        + [(bucket_delete, s3, name) for name in bucket_name_list]
    )
    if error_list:
        raise error_list[0]
    if denied_report():
        print("  the resources named above are left behind")
        raise SystemExit(2)
    print("  all matching test resources removed or scheduled for deletion")


def temp_resources_absent_check(dynamodb, lambda_client, s3, names):
    """suspend the test if a resource instance with the name and type of a
    temp resource to be created exists already. the execution role is not
    checked: it is expected to persist across runs."""
    for table_name in (names["table_data"], names["table_user"], names["table_notify"]):
        try:
            dynamodb.describe_table(TableName=table_name)
            raise SystemExit(f"test suspended: table already exists: {table_name}")
        except dynamodb.exceptions.ResourceNotFoundException:
            pass
    try:
        lambda_client.get_function(FunctionName=names["lambda_function"])
        raise SystemExit(f"test suspended: lambda already exists: {names['lambda_function']}")
    except lambda_client.exceptions.ResourceNotFoundException:
        pass
    try:
        s3.head_bucket(Bucket=names["bucket_data"])
        raise SystemExit(f"test suspended: bucket already exists: {names['bucket_data']}")
    except s3.exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchBucket", "NotFound"):
            raise


def args_parse():
    parser = argparse.ArgumentParser(description="test the storage service")
    parser.add_argument(
        "items",
        nargs="*",
        help=f"test items, defaults to: {', '.join(ITEM_LIST_DEFAULT)}. 'backend' creates a temp stack on aws from"
        " zero and removes it; 'local' needs no aws; 'api' needs the deployed architecture (ensure_architect.py)",
    )
    parser.add_argument("--clean", action="store_true", help="remove resources left by previous backend test runs")
    parser.add_argument("--assume-prefix", help="with --clean, find residue under this prefix instead of local config")
    args = parser.parse_args()
    if args.clean and args.items:
        parser.error("--clean cannot be combined with test items")
    if args.assume_prefix is not None and not args.clean:
        parser.error("--assume-prefix can only be used with --clean")
    item_invalid_list = [item for item in args.items if item not in ITEM_LIST]
    if item_invalid_list:
        parser.error(f"invalid test item: {item_invalid_list[0]!r}; choose from {', '.join(ITEM_LIST)}")
    return args


if __name__ == "__main__":
    try:
        test_run(args_parse())
    except TestFail as error:
        print(f"\nTEST FAILED: {error}")
        denied_report()
        raise SystemExit(1)
