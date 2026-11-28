# the notification channel of a service: a websocket a page keeps open to
# the service, on which the service tells it of changes as they happen.
# contract: @react-doc/package/aws-utils/doc/notify-contract.md; the id a
# page names itself with: @react-doc/main/doc_page_impl_client_instance.md
#
# generic: the service brings what its topics mean (topic_resolve: a topic
# the account may hear -> the key its subscribers are filed under) and what
# it tells (publish(key, topic, event, detail, actor, time text)); this
# module keeps the tickets, the channels and their topics, answers the frames
# of a page, and posts the notifications.
#
#   POST /notify/ticket (a route of the service, checked like every route)
#     -> ticket_make(user_id, client_instance_id, topic_list)
#   the page opens wss://…?ticket=…        -> handle(event): $connect
#     -> connect(): the ticket used up; the channel bound to the account and
#        the client instance of the ticket; its topics subscribed
#   a frame of the page                      -> handle(event): message()
#     subscribe | unsubscribe | ping, answered { code, message?, data }
#   a write of the service                   -> publish(): every channel of
#     the key gets { code: 0, data: { kind: "notification", ... } }; a channel
#     that is gone is forgotten
#   the page closes, or api gateway does     -> handle(event): $disconnect
#
# the rows (one table, pk + sk texts, a time to live on the attribute "ttl":
# rows of a channel whose $disconnect never came end by themselves):
#
#   k#{ticket}           ticket          userId, clientInstanceId, topicList [{ topic, key }], timeExpire
#   c#{connectionId}     connection      userId, clientInstanceId, timeConnected
#   c#{connectionId}     t#{topic}       key                     (the topics of a channel)
#   s#{key}              c#{connectionId}  userId, clientInstanceId, topic   (the channels of a key)
#
# this module must stay standalone (stdlib only), like id_util.py: the ensure
# scripts zip THIS FILE into the deployment zip at the top level
# (lambda_zip_build(..., [PATH_NOTIFY_CHANNEL_UTIL])). the table and the
# poster are handed in: NotifyTableDynamo / ConnectionPoster over boto3
# clients on aws, NotifyTableMemory / PosterMemory in a local test.

import json
import re
import secrets
import string
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

PATH_NOTIFY_CHANNEL_UTIL = Path(__file__).resolve()

TICKET_LENGTH = 32
TICKET_CHARS = string.digits + string.ascii_lowercase
TICKET_REGEX = re.compile(r"^[0-9a-z]{32}$")
# the grammar every topic has; what a topic means is the service's
TOPIC_REGEX = re.compile(r"^[A-Za-z][A-Za-z0-9]*(/[A-Za-z0-9._-]{1,128}){0,8}$")
TOPIC_LENGTH_MAX = 400
REQUEST_ID_LENGTH_MAX = 64
POST_PARALLEL_MAX = 8

CONFIG_DEFAULT = {
    # the endpoint a page opens a channel at (wss://…)
    "url": "",
    # how long a ticket can open a channel
    "ticketExpireSec": 60,
    # the topics one channel hears
    "topicMax": 20,
    # how often a page pings an idle channel (api gateway closes one idle for
    # 10 minutes)
    "pingIntervalSec": 300,
    # how long the rows of a channel are kept: longer than a channel lives
    # (2 hours), so the time to live removes those whose $disconnect never came
    "connectionKeepSec": 3 * 3600,
}

ACTION_LIST = ("subscribe", "unsubscribe", "ping")


class NotifyRefusal(Exception):
    """a request of the channel refused: answered { code, message, data? }."""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def ticket_generate():
    return "".join(secrets.choice(TICKET_CHARS) for _ in range(TICKET_LENGTH))


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def answer_frame(code, action, request_id, data=None, message=None):
    """an answer to a frame of the page, in the one shape of every answer."""
    frame = {"code": code}
    if message:
        frame["message"] = message
    frame["data"] = dict({"kind": "answer", "action": action, "requestId": request_id}, **(data or {}))
    return frame


def notification_frame(topic, event, time_text, actor, detail):
    return {
        "code": 0,
        "data": {
            "kind": "notification",
            "topic": topic,
            "event": event,
            "time": time_text,
            "actor": actor,
            "detail": detail,
        },
    }


class NotifyChannel:
    """table: get(pk, sk), query(pk, sk_prefix), batch_put(rows),
    batch_delete([(pk, sk)]), delete_existing(pk, sk) -> bool.
    poster: post(connection_id, text) -> "sent" | "gone" | "failed".
    config: the keys of CONFIG_DEFAULT.
    topic_resolve(user_id, topic): the key the subscribers of a topic are
    filed under, or NotifyRefusal for a topic the account may not hear."""

    def __init__(self, table, poster, config, topic_resolve, time_ms_get=None):
        self.table = table
        self.poster = poster
        self.config = dict(CONFIG_DEFAULT, **(config or {}))
        self.topic_resolve = topic_resolve
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))

    # ---------------------------------------------------------------- topics

    def topic_list_resolve(self, user_id, topic_list):
        """[{ topic, key }] of topics a page names; refused when one is not a
        topic, is twice, or the account may not hear it."""
        if topic_list is None:
            return []
        if not isinstance(topic_list, list) or not all(isinstance(one, str) for one in topic_list):
            raise NotifyRefusal(-1, "topicList must be a list of topics")
        if len(set(topic_list)) != len(topic_list):
            raise NotifyRefusal(-1, "a topic is twice in topicList")
        resolved_list = []
        for topic in topic_list:
            if len(topic) > TOPIC_LENGTH_MAX or not TOPIC_REGEX.match(topic):
                raise NotifyRefusal(-1, f"not a topic: {json.dumps(topic[:80])}")
            resolved_list.append({"topic": topic, "key": self.topic_resolve(user_id, topic)})
        return resolved_list

    def topic_max_check(self, count):
        if count > self.config["topicMax"]:
            raise NotifyRefusal(
                -10, f"a channel hears at most {self.config['topicMax']} topics", {"limit": "notifyTopicMax"}
            )

    # ---------------------------------------------------------------- ticket

    def ticket_make(self, user_id, client_instance_id, topic_list):
        """a ticket opening one channel of this account and client instance,
        with these topics, within ticketExpireSec. the caller has checked the
        account as for every route. -> { ticket, url, timeExpireMs, topicList,
        pingIntervalSec } (the service writes timeExpireMs as its time text)."""
        resolved_list = self.topic_list_resolve(user_id, topic_list)
        self.topic_max_check(len(resolved_list))
        if not self.config["url"]:
            raise NotifyRefusal(-1, "the channel of this service has no endpoint")
        time_ms = self.time_ms_get()
        time_expire_ms = time_ms + int(self.config["ticketExpireSec"]) * 1000
        ticket = ticket_generate()
        self.table.batch_put([{
            "pk": f"k#{ticket}",
            "sk": "ticket",
            "userId": user_id,
            "clientInstanceId": client_instance_id or "",
            "topicList": resolved_list,
            "timeExpire": time_expire_ms,
            "ttl": time_expire_ms // 1000 + 3600,
        }])
        return {
            "ticket": ticket,
            "url": self.config["url"],
            "timeExpireMs": time_expire_ms,
            "topicList": [one["topic"] for one in resolved_list],
            "pingIntervalSec": int(self.config["pingIntervalSec"]),
        }

    # -------------------------------------------------------------- channels

    def ttl_get(self):
        return self.time_ms_get() // 1000 + int(self.config["connectionKeepSec"])

    def connect(self, connection_id, ticket):
        """$connect: True when the ticket opens the channel (it is used up),
        False when it does not (absent, used, expired)."""
        if not connection_id or not isinstance(ticket, str) or not TICKET_REGEX.match(ticket):
            return False
        row = self.table.get(f"k#{ticket}", "ticket")
        if row is None or int(row.get("timeExpire", 0)) < self.time_ms_get():
            return False
        # used once: of two connections with one ticket, one removes the row
        if not self.table.delete_existing(f"k#{ticket}", "ticket"):
            return False
        ttl = self.ttl_get()
        row_list = [{
            "pk": f"c#{connection_id}",
            "sk": "connection",
            "userId": row["userId"],
            "clientInstanceId": row.get("clientInstanceId", ""),
            "timeConnected": self.time_ms_get(),
            "ttl": ttl,
        }]
        row_list += self.topic_row_list_build(connection_id, row, row.get("topicList") or [], ttl)
        self.table.batch_put(row_list)
        return True

    def topic_row_list_build(self, connection_id, connection_row, resolved_list, ttl):
        row_list = []
        for one in resolved_list:
            row_list.append({"pk": f"c#{connection_id}", "sk": f"t#{one['topic']}", "key": one["key"], "ttl": ttl})
            row_list.append({
                "pk": f"s#{one['key']}",
                "sk": f"c#{connection_id}",
                "userId": connection_row["userId"],
                "clientInstanceId": connection_row.get("clientInstanceId", ""),
                "topic": one["topic"],
                "ttl": ttl,
            })
        return row_list

    def disconnect(self, connection_id):
        """$disconnect, or a channel found gone: every row of it."""
        if not connection_id:
            return
        row_list = self.table.query(f"c#{connection_id}", "")
        key_list = [(row["pk"], row["sk"]) for row in row_list]
        for row in row_list:
            if row["sk"].startswith("t#") and row.get("key"):
                key_list.append((f"s#{row['key']}", f"c#{connection_id}"))
        if key_list:
            self.table.batch_delete(key_list)

    def topic_list_of(self, connection_id):
        return [row["sk"][2:] for row in self.table.query(f"c#{connection_id}", "t#")]

    # ---------------------------------------------------------------- frames

    def message(self, connection_id, body):
        """one frame of the page -> the frame answering it."""
        action = ""
        request_id = ""
        try:
            try:
                payload = json.loads(body) if isinstance(body, str) and body else None
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                raise NotifyRefusal(-1, "a frame is a json object { action, requestId?, ... }")
            action = payload.get("action") if isinstance(payload.get("action"), str) else ""
            request_id = payload.get("requestId") if isinstance(payload.get("requestId"), str) else ""
            request_id = request_id[:REQUEST_ID_LENGTH_MAX]
            if action not in ACTION_LIST:
                raise NotifyRefusal(-3, f"no such action: {json.dumps(action[:80])} (subscribe, unsubscribe, ping)")
            if action == "ping":
                return answer_frame(0, action, request_id, {"time": self.time_ms_get()})
            connection_row = self.table.get(f"c#{connection_id}", "connection")
            if connection_row is None:
                raise NotifyRefusal(-7, "the channel is not open any more: open a new one")
            if action == "subscribe":
                topic_list = self.subscribe(connection_id, connection_row, payload.get("topicList"))
            else:
                topic_list = self.unsubscribe(connection_id, payload.get("topicList"))
            return answer_frame(0, action, request_id, {"topicList": topic_list})
        except NotifyRefusal as refusal:
            return answer_frame(refusal.code, action, request_id, refusal.data, refusal.message)
        except Exception as error:  # a failure of the service itself
            traceback.print_exc()
            return answer_frame(-1, action, request_id, None, f"the service failed: {type(error).__name__}")

    def subscribe(self, connection_id, connection_row, topic_list):
        resolved_list = self.topic_list_resolve(connection_row["userId"], topic_list)
        topic_held_list = self.topic_list_of(connection_id)
        resolved_new_list = [one for one in resolved_list if one["topic"] not in topic_held_list]
        self.topic_max_check(len(topic_held_list) + len(resolved_new_list))
        if resolved_new_list:
            self.table.batch_put(self.topic_row_list_build(connection_id, connection_row, resolved_new_list, self.ttl_get()))
        return topic_held_list + [one["topic"] for one in resolved_new_list]

    def unsubscribe(self, connection_id, topic_list):
        if not isinstance(topic_list, list) or not all(isinstance(one, str) for one in topic_list):
            raise NotifyRefusal(-1, "topicList must be a list of topics")
        row_by_topic = {row["sk"][2:]: row for row in self.table.query(f"c#{connection_id}", "t#")}
        key_list = []
        for topic in topic_list:
            row = row_by_topic.pop(topic, None)
            if row is None:
                continue
            key_list += [(row["pk"], row["sk"]), (f"s#{row['key']}", f"c#{connection_id}")]
        if key_list:
            self.table.batch_delete(key_list)
        return list(row_by_topic)

    # --------------------------------------------------------------- publish

    def publish(self, key, event, detail, actor, time_text):
        """tells every channel subscribed under key. a channel that is gone
        (closed without $disconnect, or past its time to live) is forgotten.
        -> the number of channels it was sent to."""
        row_list = self.table.query(f"s#{key}", "c#")
        if not row_list:
            return 0
        time_s = self.time_ms_get() // 1000
        target_list = []
        gone_list = []
        for row in row_list:
            connection_id = row["sk"][2:]
            if int(row.get("ttl", 0)) and int(row["ttl"]) < time_s:
                gone_list.append(connection_id)
                continue
            frame = notification_frame(row.get("topic", ""), event, time_text, actor, detail)
            target_list.append((connection_id, json_text(frame)))

        def post_one(target):
            connection_id, text = target
            try:
                return connection_id, self.poster.post(connection_id, text)
            except Exception as error:  # one channel failing does not stop the others
                print(f"notify: post to {connection_id} failed: {type(error).__name__}: {error}")
                return connection_id, "failed"

        if len(target_list) == 1:
            result_list = [post_one(target_list[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(POST_PARALLEL_MAX, len(target_list))) as pool:
                result_list = list(pool.map(post_one, target_list))
        count = 0
        for connection_id, result in result_list:
            if result == "sent":
                count += 1
            elif result == "gone":
                gone_list.append(connection_id)
        for connection_id in gone_list:
            try:
                self.disconnect(connection_id)
            except Exception as error:
                print(f"notify: the rows of {connection_id} were not removed: {error}")
        return count

    # ------------------------------------------------------------ the door

    def handle(self, event):
        """one event of the websocket api -> the answer of the lambda.
        $connect accepts (200) or refuses (401) the handshake; a frame is
        answered with a frame (the routes are two-way)."""
        request_context = event.get("requestContext") or {}
        route_key = request_context.get("routeKey") or ""
        connection_id = request_context.get("connectionId") or ""
        if route_key == "$connect":
            ticket = (event.get("queryStringParameters") or {}).get("ticket", "")
            return {"statusCode": 200} if self.connect(connection_id, ticket) else {"statusCode": 401}
        if route_key == "$disconnect":
            self.disconnect(connection_id)
            return {"statusCode": 200}
        return {"statusCode": 200, "body": json_text(self.message(connection_id, event.get("body")))}


# ------------------------------------------------------------------ on aws


def value_plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: value_plain(one) for key, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [value_plain(one) for one in value]
    return value


class NotifyTableDynamo:
    """client: the client of a boto3 dynamodb resource
    (boto3.resource("dynamodb").meta.client): plain python values."""

    BATCH_WRITE_MAX = 25

    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name

    def get(self, pk, sk):
        row = self.client.get_item(TableName=self.table_name, Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")
        return value_plain(row) if row else None

    def query(self, pk, sk_prefix):
        params = {
            "TableName": self.table_name,
            "KeyConditionExpression": "pk = :pk",
            "ExpressionAttributeValues": {":pk": pk},
            "ConsistentRead": True,
        }
        if sk_prefix:
            params["KeyConditionExpression"] += " AND begins_with(sk, :prefix)"
            params["ExpressionAttributeValues"][":prefix"] = sk_prefix
        row_list = []
        while True:
            page = self.client.query(**params)
            row_list += [value_plain(row) for row in page.get("Items", [])]
            if not page.get("LastEvaluatedKey"):
                return row_list
            params["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _batch_write(self, request_list):
        for index in range(0, len(request_list), self.BATCH_WRITE_MAX):
            request = {self.table_name: request_list[index:index + self.BATCH_WRITE_MAX]}
            for attempt in range(8):
                answer = self.client.batch_write_item(RequestItems=request)
                request = answer.get("UnprocessedItems") or {}
                if not request:
                    break
                time.sleep(0.05 * (attempt + 1))

    def batch_put(self, row_list):
        self._batch_write([{"PutRequest": {"Item": row}} for row in row_list])

    def batch_delete(self, key_list):
        unique_list = list(dict.fromkeys((pk, sk) for pk, sk in key_list))
        self._batch_write([{"DeleteRequest": {"Key": {"pk": pk, "sk": sk}}} for pk, sk in unique_list])

    def delete_existing(self, pk, sk):
        try:
            self.client.delete_item(
                TableName=self.table_name, Key={"pk": pk, "sk": sk}, ConditionExpression="attribute_exists(pk)"
            )
            return True
        except self.client.exceptions.ConditionalCheckFailedException:
            return False


class ConnectionPoster:
    """client: boto3.client("apigatewaymanagementapi", endpoint_url=the https
    endpoint of the stage), with short timeouts: a write of the service waits
    for its posts."""

    def __init__(self, client):
        self.client = client

    def post(self, connection_id, text):
        try:
            self.client.post_to_connection(ConnectionId=connection_id, Data=text.encode("utf-8"))
            return "sent"
        except self.client.exceptions.GoneException:
            return "gone"


# ------------------------------------------------------- in a local test


class NotifyTableMemory:
    def __init__(self):
        self.row_by_key = {}
        self.lock = threading.Lock()

    def get(self, pk, sk):
        with self.lock:
            row = self.row_by_key.get((pk, sk))
            return json.loads(json.dumps(row)) if row else None

    def query(self, pk, sk_prefix):
        with self.lock:
            key_list = sorted(key for key in self.row_by_key if key[0] == pk and key[1].startswith(sk_prefix))
            return [json.loads(json.dumps(self.row_by_key[key])) for key in key_list]

    def batch_put(self, row_list):
        with self.lock:
            for row in row_list:
                self.row_by_key[(row["pk"], row["sk"])] = json.loads(json.dumps(row))

    def batch_delete(self, key_list):
        with self.lock:
            for key in key_list:
                self.row_by_key.pop(tuple(key), None)

    def delete_existing(self, pk, sk):
        with self.lock:
            return self.row_by_key.pop((pk, sk), None) is not None


class PosterMemory:
    """what was posted to each channel, as frames; a channel in gone_set
    answers as one api gateway closed."""

    def __init__(self):
        self.frame_list_by_id = {}
        self.gone_set = set()
        self.lock = threading.Lock()

    def post(self, connection_id, text):
        with self.lock:
            if connection_id in self.gone_set:
                return "gone"
            self.frame_list_by_id.setdefault(connection_id, []).append(json.loads(text))
            return "sent"

    def frame_list_take(self, connection_id):
        with self.lock:
            return self.frame_list_by_id.pop(connection_id, [])
