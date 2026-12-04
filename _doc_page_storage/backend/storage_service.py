# the storage service: every route of the storage contract
# (@react-doc/package/aws-utils/doc/storage-contract.md), over a table and a
# bucket it is handed (storage_db.Db, storage_s3.Bucket, or their in-memory
# stand-ins in the local test). no boto3 here. the rules of an item are in
# item_logic.py; the design is in ../doc_page_storage_impl.md.
#
# START READING HERE: StorageService.request(), what one request goes through.
#
#   request(method, path, query, body, claims)
#     -> the route                    ROUTE_DICT; none: -3
#     -> GET /status                  answered without an account
#     -> the account                  context_build(): the group the service asks for,
#                                     then the user of the token (user table, its profile
#                                     row read for this request): disabled -8; an account
#                                     that must use MFA, without a session that passed it,
#                                     -8 / -7 (user_identity_util.mfa_refusal_get)
#     -> the space                    (user id, key) -> the space row of that account.
#                                     the rows of a space are reached through its row
#                                     only, so nothing of another account is ever read
#     -> the partition                looked up inside that space only: an id of
#                                     another space is "not found" (-3)
#     -> a read                       the rows, as the contract shapes them
#     -> a write into a partition     partition_write(), the one way items and records
#                                     are written:
#          read the partition row (its revision)
#          -> change(): read the items it needs, change them in memory (item_logic)
#          -> ONE transaction: the partition row with revision + 1, on the condition
#             that the revision is still the one read; the items, records and small
#             bytes; the counters of the space and the account
#          -> the condition failed (somebody else wrote): read again, try again
#
# the bytes of a version are a blob named by a dataId, never rewritten: a row
# of the table or an object of the bucket, as the storagePreference of the
# item wishes and as far as a row holds them (item_logic.data_place_choose),
# and a version names its blob. new bytes are a new blob; the blob nothing
# names any more is removed after the write (PartitionWrite.data_set, commit).
# how bytes travel does not depend on where they are kept: small ones go
# inline both ways, larger ones by an upload and a signed url, or by an upload
# in parts (the api set upload, when the deployment has it): s3 multipart
# straight to the key the version will name, each part signed for its size and
# its SHA-1, a session row keeping the upload until one write names it.
#
# notifications (doc_page_storage_impl.md#notifications), when the deployment has
# the channel: every write records what it changed in the context of the
# request (Context.change_add); once the route is done, whatever it answered,
# request() tells the channels of each space changed, one notification per
# partition, with the actor of the request: its user id and the client
# instance it named (header X-Client-Instance-Id).
#
# every answer is one json object { code, message, data }: code an integer (0
# done, negative a failure), message a text, data what the route answers;
# message and data may be left out, and no other key stands beside them.
# request() is the only place an answer is made, whatever happened inside:
# a refusal (ApiError, ItemError) and a failure nobody foresaw alike.

import base64
import binascii
import json
import random
import re
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import item_logic
from client_instance_util import CLIENT_INSTANCE_HEADER, actor_build, client_instance_id_read
from item_logic import ItemError
from notify_channel_util import NotifyRefusal
from storage_db import TRANSACT_ACTION_MAX, DbConflict
from time_text import time_text_get, time_zone_parse
from user_identity_util import mfa_refusal_get

SERVICE_NAME = "react-doc-storage"
CONTRACT_VERSION = 1
API_SET_LIST = ["item", "partition", "cache", "auth"]
API_SET_NOTIFY = "notify"
API_SET_UPLOAD = "upload"
# an upload in parts (the api set upload): its status, and what a page may keep
# with it (a file's name and size, to find it again when the page resumes)
UPLOAD_PARTED_OPEN = "open"
UPLOAD_PARTED_COMPLETE = "complete"
UPLOAD_META_SIZE_MAX = 1024
# the parts one request of /data/upload/parted/target signs
UPLOAD_PART_TARGET_MAX = 100
DAY_MS = 86400000
SHA1_BASE64_REGEX = re.compile(r"^[A-Za-z0-9+/]{27}=$")
SHA1_HEX_REGEX = re.compile(r"^[0-9a-f]{40}$")
# the topic of a space, as a page names it: space/{key} of its account
TOPIC_SPACE_PREFIX = "space/"
# the items a notification names, at most
NOTIFY_ITEM_ID_MAX = 100

HTTP_STATUS_BY_CODE = {0: 200, -1: 400, -2: 409, -3: 404, -7: 401, -8: 403, -10: 413}
# a failure of the service itself (not of the request) is answered in the
# same shape, with this code and a 5xx status: 500 for what nobody foresaw,
# 503 when a write could not get through the writes of others
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500
HTTP_STATUS_BUSY = 503

STATUS_ACTIVE = "active"

SPACE_KEY_REGEX = re.compile(r"^[a-z0-9._-]{1,64}$")
# an upload and a blob are named by a random id (id-format.md), not an ms_48
# one: two made in the same millisecond must never meet
ID_RANDOM_REGEX = re.compile(r"^[0-9a-z]{16}$")
PARTITION_REGEX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
RECORD_KEY_REGEX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

# what a row key holds (a dynamodb sort key is at most 1024 bytes), and what
# keeps a record a small row
PARTITION_LENGTH_MAX = 100
OWNER_REF_LENGTH_MAX = 200
OWNER_TYPE_ID_LENGTH_MAX = 200
LABEL_LENGTH_MAX = 200
RECORD_KEY_LENGTH_MAX = 200
RECORD_KIND_LENGTH_MAX = 200
RECORD_NAME_LENGTH_MAX = 400
RECORD_PATH_LENGTH_MAX = 1000
RECORD_PATH_COUNT_MAX = 100

# how often a write is tried again when somebody else wrote meanwhile
WRITE_ATTEMPT_MAX = 8
# a transaction holds 100 actions and 4 MB. the rows a write changes beyond
# these go in more than one transaction (group/move, record/order/set), and
# bytes beyond them are written before the transaction that names them
TRANSACT_ACTION_ROOM = TRANSACT_ACTION_MAX - 10
TRANSACT_SIZE_ROOM = 3000000
CHUNK_ROW_MAX = 60
PURGE_PAGE_ROW_MAX = 200
# small bytes kept in the bucket are read by the lambda to be answered
# inline: this many objects at once
OBJECT_GET_PARALLEL_MAX = 8

CONTENT_TYPE_UPLOAD_DEFAULT = "application/octet-stream"

SCOPE_PUBLIC = "public"
SCOPE_ACCOUNT = "account"

ROUTE_DICT = {
    ("GET", "/status"): ("status_get", SCOPE_PUBLIC),
    ("GET", "/account"): ("account_get", SCOPE_ACCOUNT),
    ("GET", "/space/list"): ("space_list", SCOPE_ACCOUNT),
    ("GET", "/space/get"): ("space_get", SCOPE_ACCOUNT),
    ("POST", "/space/ensure"): ("space_ensure", SCOPE_ACCOUNT),
    ("POST", "/space/meta/set"): ("space_meta_set", SCOPE_ACCOUNT),
    ("POST", "/space/delete"): ("space_delete", SCOPE_ACCOUNT),
    ("GET", "/partition/list"): ("partition_list", SCOPE_ACCOUNT),
    ("GET", "/partition/get"): ("partition_get", SCOPE_ACCOUNT),
    ("POST", "/partition/create"): ("partition_create", SCOPE_ACCOUNT),
    ("POST", "/partition/rename"): ("partition_rename", SCOPE_ACCOUNT),
    ("POST", "/partition/delete"): ("partition_delete", SCOPE_ACCOUNT),
    ("POST", "/partition/restore"): ("partition_restore", SCOPE_ACCOUNT),
    ("POST", "/item/get/list"): ("item_get_list", SCOPE_ACCOUNT),
    ("POST", "/item/create"): ("item_create", SCOPE_ACCOUNT),
    ("POST", "/item/update"): ("item_update", SCOPE_ACCOUNT),
    ("POST", "/item/meta/set"): ("item_meta_set", SCOPE_ACCOUNT),
    ("POST", "/item/move"): ("item_move", SCOPE_ACCOUNT),
    ("POST", "/item/delete"): ("item_delete", SCOPE_ACCOUNT),
    ("POST", "/item/restore"): ("item_restore", SCOPE_ACCOUNT),
    ("POST", "/item/lock/set"): ("item_lock_set", SCOPE_ACCOUNT),
    ("POST", "/item/remove"): ("item_remove", SCOPE_ACCOUNT),
    ("POST", "/item/import"): ("item_import", SCOPE_ACCOUNT),
    ("POST", "/version/checkout"): ("version_checkout", SCOPE_ACCOUNT),
    ("POST", "/version/delete"): ("version_delete", SCOPE_ACCOUNT),
    ("POST", "/version/lock/set"): ("version_lock_set", SCOPE_ACCOUNT),
    ("POST", "/version/metadata/set"): ("version_metadata_set", SCOPE_ACCOUNT),
    ("POST", "/dependency/set"): ("dependency_set", SCOPE_ACCOUNT),
    ("POST", "/dependency/add"): ("dependency_add", SCOPE_ACCOUNT),
    ("POST", "/dependency/remove"): ("dependency_remove", SCOPE_ACCOUNT),
    ("POST", "/group/move"): ("group_move", SCOPE_ACCOUNT),
    ("POST", "/record/set"): ("record_set", SCOPE_ACCOUNT),
    ("POST", "/record/remove"): ("record_remove", SCOPE_ACCOUNT),
    ("POST", "/record/order/set"): ("record_order_set", SCOPE_ACCOUNT),
    ("POST", "/data/upload/begin"): ("data_upload_begin", SCOPE_ACCOUNT),
    ("POST", "/data/upload/parted/begin"): ("data_upload_parted_begin", SCOPE_ACCOUNT),
    ("POST", "/data/upload/parted/target"): ("data_upload_parted_target", SCOPE_ACCOUNT),
    ("GET", "/data/upload/parted/get"): ("data_upload_parted_get", SCOPE_ACCOUNT),
    ("POST", "/data/upload/parted/complete"): ("data_upload_parted_complete", SCOPE_ACCOUNT),
    ("POST", "/data/upload/parted/abort"): ("data_upload_parted_abort", SCOPE_ACCOUNT),
    ("GET", "/data/upload/parted/list"): ("data_upload_parted_list", SCOPE_ACCOUNT),
    ("POST", "/notify/ticket"): ("notify_ticket", SCOPE_ACCOUNT),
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


# ------------------------------------------------------------------- row keys
#
# the table: ../doc_page_storage_impl.md#the-table


def pk_user(user_id):
    return f"u#{user_id}"


SK_ACCOUNT = "account"


def sk_space(key):
    return f"s#{key}"


def pk_space(space_id):
    return f"s#{space_id}"


SK_SPACE_OWNER = "owner"


def sk_partition(partition_id):
    return f"p#{partition_id}"


def sk_identity(partition, owner_ref):
    # the name of a partition holds no '#', so the two parts never run together
    return f"y#{partition}#{owner_ref}"


def pk_partition(space_id, partition_id):
    return f"p#{space_id}#{partition_id}"


def sk_item(item_id):
    return f"i#{item_id}"


def sk_record(key):
    return f"r#{key}"


def sk_data(data_id):
    return f"d#{data_id}"


def sk_upload_parted(upload_id):
    return f"m#{upload_id}"


# the bucket: ../doc_page_storage_impl.md#the-bucket


def key_data(space_id, partition_id, data_id):
    return f"data/{space_id}/{partition_id}/{data_id}"


def key_upload(space_id, partition_id, upload_id):
    return f"upload/{space_id}/{partition_id}/{upload_id}"


def key_temp(space_id, partition_id, data_id):
    return f"temp/{space_id}/{partition_id}/{data_id}"


# ------------------------------------------------------------------ arguments


def arg_text(args, name, length_max, is_required=True):
    """a text argument. '' when it is absent and not required."""
    value = args.get(name)
    if value is None:
        if is_required:
            raise ApiError(-1, f"{name} is required")
        return ""
    if not isinstance(value, str):
        raise ApiError(-1, f"{name} must be a text")
    if len(value) > length_max:
        raise ApiError(-1, f"{name} is longer than {length_max} characters")
    return value


def arg_id(args, name):
    """an id argument (ms_48)."""
    value = args.get(name)
    if value is None or value == "":
        raise ApiError(-1, f"{name} is required")
    if not item_logic.id_is(value):
        raise ApiError(-1, f"{name} is not an id: {json.dumps(value)}")
    return value


def arg_bool(args, name):
    """a true / false argument, false when absent. a query string says it as text."""
    value = args.get(name)
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if value in ("true", "false"):
        return value == "true"
    raise ApiError(-1, f"{name} must be true or false")


def arg_number(args, name, is_required=True):
    """a whole number argument that is not negative; None when it is absent
    and not required. a query string says it as text."""
    value = args.get(name)
    if value is None or value == "":
        if is_required:
            raise ApiError(-1, f"{name} is required")
        return None
    if isinstance(value, str) and re.match(r"^\d{1,18}$", value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ApiError(-1, f"{name} must be a whole number")
    return value


def arg_pick(args, name_list):
    """the arguments of a request an item rule takes, those present only: a
    rule tells an absent key from one that says null."""
    return {name: args[name] for name in name_list if name in args}


def record_normalize(value):
    """a record as a request says it: { key, kind?, name?, pathList? }. the
    grammar of a path belongs to the page; here a path is a text."""
    if not isinstance(value, dict):
        raise ApiError(-1, "record must be a mapping { key, kind, name?, pathList? }")
    key = arg_text(value, "key", RECORD_KEY_LENGTH_MAX)
    if not RECORD_KEY_REGEX.match(key):
        raise ApiError(-1, f"not a record key ([A-Za-z0-9][A-Za-z0-9_.-]*): {json.dumps(key)}")
    record = {"key": key, "kind": arg_text(value, "kind", RECORD_KIND_LENGTH_MAX, is_required=False)}
    record_field_apply(record, value)
    return record


def record_field_apply(record, value):
    """name and pathList of a request put on a record: an absent key keeps
    what the record has, null (or nothing in it) removes it."""
    if "name" in value:
        name = arg_text(value, "name", RECORD_NAME_LENGTH_MAX, is_required=False)
        if name:
            record["name"] = name
        else:
            record.pop("name", None)
    if "pathList" in value:
        path_list_input = value["pathList"]
        if path_list_input is None:
            path_list_input = []
        if not isinstance(path_list_input, list):
            raise ApiError(-1, "pathList is a list of paths")
        path_list = []
        for path in path_list_input:
            if not isinstance(path, str) or path == "" or len(path) > RECORD_PATH_LENGTH_MAX:
                raise ApiError(-1, f"a path is a text of at most {RECORD_PATH_LENGTH_MAX} characters")
            if path not in path_list:
                path_list.append(path)
        if len(path_list) > RECORD_PATH_COUNT_MAX:
            raise ApiError(-1, f"a record has at most {RECORD_PATH_COUNT_MAX} paths")
        if path_list:
            record["pathList"] = path_list
        else:
            record.pop("pathList", None)


def record_public(row):
    record = {"key": row["key"], "kind": row["kind"], "itemId": row["itemId"]}
    if row.get("name"):
        record["name"] = row["name"]
    if row.get("pathList"):
        record["pathList"] = row["pathList"]
    return record


def space_public(row):
    return {
        "spaceId": row["spaceId"],
        "key": row["key"],
        "label": row.get("label", ""),
        "timeCreated": time_text_get(row["timeCreated"], row["timeCreatedZone"]),
        "partitionCount": row.get("partitionCount", 0),
        "itemCount": row.get("itemCount", 0),
        "size": row.get("size", 0),
    }


def partition_public(row):
    return {
        "partitionId": row["partitionId"],
        "ownerRef": row["ownerRef"],
        "ownerTypeId": row["ownerTypeId"],
        "partition": row["partition"],
        "revision": row["revision"],
        "isDeleted": row.get("isDeleted", False),
        "itemCount": row.get("itemCount", 0),
        "size": row.get("size", 0),
        "timeCreated": time_text_get(row["timeCreated"], row["timeCreatedZone"]),
        "timeUpdated": time_text_get(row["timeUpdated"], row["timeUpdatedZone"]),
    }


def item_of_row(row):
    return json.loads(row["itemJson"])


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# -------------------------------------------------------------------- context


def notify_topic_resolve(user_id, topic):
    """a topic of this service -> the key its channels are filed under (the
    topic_resolve of notify_channel_util.NotifyChannel). space/{key}: a space
    of the account of the channel, whether it exists yet or not, so its first
    write is heard, and a space made again under the key is heard again."""
    if not topic.startswith(TOPIC_SPACE_PREFIX) or not SPACE_KEY_REGEX.match(topic[len(TOPIC_SPACE_PREFIX):]):
        raise NotifyRefusal(-1, f"not a topic of this service (space/{{key}}): {json.dumps(topic[:80])}")
    return notify_key_of_space(user_id, topic[len(TOPIC_SPACE_PREFIX):])


def notify_key_of_space(user_id, key):
    return f"space#{user_id}#{key}"


class Context:
    """who asks, and when: the account of the token, the client instance the
    request names, the time of the request in the zone it names. it collects
    what the request changed, for the notifications told after it."""

    def __init__(self, user_id, user_name, group_list, time_ms, zone_min, is_time_left, id_make, id_random_make,
                 client_instance_id=""):
        self.user_id = user_id
        self.client_instance_id = client_instance_id
        # what the request changed: [{ event, spaceKey, partitionId?, detail }], in order
        self.change_list = []
        self.user_name = user_name
        self.group_list = group_list
        self.time_ms = time_ms
        self.zone_min = zone_min
        self.time_text = time_text_get(time_ms, zone_min)
        # False once the request has to stop long work (a purge) and answer
        self.is_time_left = is_time_left
        self.id_make = id_make
        self.id_random_make = id_random_make

    def env(self):
        """what an item rule needs of a write (item_logic)."""
        return {"time": self.time_text, "userId": self.user_id, "idMake": self.id_make}

    def change_add(self, event, space_row, detail, partition_id=""):
        """one change the request made, for the notification told after it."""
        self.change_list.append({"event": event, "spaceKey": space_row["key"], "partitionId": partition_id, "detail": detail})

    def partition_change_add(self, space_row, partition_row, item_id_list=None, event="partitionChanged"):
        """a write grew the revision of a partition (partition_row: as it is
        after the write)."""
        self.change_add(event, space_row, {
            "partitionId": partition_row["partitionId"],
            "ownerRef": partition_row["ownerRef"],
            "partition": partition_row["partition"],
            "revision": partition_row["revision"],
            "isDeleted": bool(partition_row.get("isDeleted")),
            "itemIdList": list(item_id_list or []),
        }, partition_row["partitionId"])


class DataInput:
    """the bytes a request brings for one version: said in the request (text,
    dataBase64) or uploaded before it (uploadId).
      info         { size, hash, isText }
      data         the bytes, when they are small enough for a row (at most
                   dataInlineMax), however they came: the item decides where
                   they are kept
      key_upload   the object of the upload, when the bytes came by one
      data_id, key_staged   set once the bytes are placed (PartitionWrite.data_set):
                   a second attempt of the same write uses the same blob. an
                   upload in parts comes with both set: its object is the blob
      parted_row   the session of an upload in parts the write uses: removed by
                   the transaction of the write, on the condition it is still
                   complete, so one write only names it"""

    def __init__(self, info, data=None, key_upload=None):
        self.info = info
        self.data = data
        self.key_upload = key_upload
        self.data_id = None
        self.key_staged = None
        self.parted_row = None


# -------------------------------------------------------------------- service


class StorageService:
    """config: the json of config_gen.service_config_build().
    group_list_get(claims): the cognito groups of a token.
    user_get(claims): the user of a token in the user table, read for this
    request: a dict with user_id, name, username, status and the MFA fields of
    the profile row (aws_utils user_identity_util.user_resolve).
    id_make(): a new ms_48 id (spaces, partitions, items, versions).
    id_random_make(): a new random id (uploads, blobs).
    time_ms_get(): the clock."""

    def __init__(self, db, bucket, config, group_list_get, user_get, id_make, id_random_make, time_ms_get=None,
                 notify=None, user_by_id_get=None):
        """notify: the notification channel (notify_channel_util.NotifyChannel)
        of a deployment that has one, else None: the service then offers no
        api set notify. user_by_id_get(user_id): the profile of an account by
        its user id, or None (user_identity_util.profile_get): what the peer
        door reads; without it the door refuses every route of an account."""
        self.user_by_id_get = user_by_id_get
        self.db = db
        self.bucket = bucket
        self.config = config
        self.notify = notify
        self.limit = config["limit"]
        # uploads in parts: None where the deployment has them off
        parted = config.get("uploadParted") or {}
        self.upload_parted = parted if parted.get("isEnabled") else None
        self.group_list_get = group_list_get
        self.user_get = user_get
        self.id_make = id_make
        self.id_random_make = id_random_make
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))

    # ------------------------------------------------------------ the request

    def request(self, method, path, query, body, claims, is_time_left=None, header_dict=None):
        """one request -> (http status, { code, message?, data? }). nothing
        else ever leaves the service: a refusal and a failure nobody foresaw
        are answered in the same shape. header_dict: the headers of the
        request (the client instance it names). what the request changed is
        told to the notification channels after it, whatever it answers: a
        request failing after some of its writes (a large group/move) has
        changed what it has."""
        holder = {}
        try:
            data = self.request_route(
                method, path, query, body, claims, is_time_left or (lambda: True), header_dict or {}, holder
            )
            return 200, {"code": 0, "data": data}
        except (ItemError, ApiError) as error:
            answer = {"code": error.code, "message": str(error.message)}
            if error.data is not None:
                answer["data"] = error.data
            return getattr(error, "http_status", None) or HTTP_STATUS_BY_CODE.get(error.code, HTTP_STATUS_FAILURE), answer
        except Exception as error:  # a failure of the service itself, not of the request
            traceback.print_exc()
            return HTTP_STATUS_FAILURE, {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}
        finally:
            if holder.get("ctx") is not None:
                self.notify_publish(holder["ctx"])

    def request_peer(self, user_id, method, path, args=None, time_zone=None, client_instance_id="", is_time_left=None):
        """one request at the peer door (../doc_page_storage_impl.md#the-peer-door):
        a route of the account user_id, asked by another service of the backend
        working for it, never by a page. nobody is signed in here: only a role
        allowed to invoke the function reaches this door (the platform decides
        who may), so the group the service asks of a token and the MFA rule of
        a session are not asked; the account must exist and be active. the
        client instance the asking service names (the page it works for) is
        the actor of what the request changes. -> (http status, answer), and
        the notifications told after it, as for a request of a page."""
        holder = {}
        try:
            data = self.request_peer_route(
                str(user_id or ""), method, path, args if args is not None else {}, time_zone, client_instance_id,
                is_time_left or (lambda: True), holder,
            )
            return 200, {"code": 0, "data": data}
        except (ItemError, ApiError) as error:
            answer = {"code": error.code, "message": str(error.message)}
            if error.data is not None:
                answer["data"] = error.data
            return getattr(error, "http_status", None) or HTTP_STATUS_BY_CODE.get(error.code, HTTP_STATUS_FAILURE), answer
        except Exception as error:  # a failure of the service itself, not of the request
            traceback.print_exc()
            return HTTP_STATUS_FAILURE, {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}
        finally:
            if holder.get("ctx") is not None:
                self.notify_publish(holder["ctx"])

    def request_peer_route(self, user_id, method, path, args, time_zone, client_instance_id, is_time_left, holder):
        route = ROUTE_DICT.get((method, path))
        if route is None:
            raise ApiError(-3, f"no such route: {method} {path}")
        handler_name, scope = route
        if not isinstance(args, dict):
            raise ApiError(-1, "args must be a json mapping")
        if scope == SCOPE_PUBLIC:
            return getattr(self, handler_name)(args)
        if not re.match(r"^[0-9a-z]{1,64}$", user_id):
            raise ApiError(-1, "the peer door asks as an account: name its user id")
        if client_instance_id:
            try:
                client_instance_id = client_instance_id_read({CLIENT_INSTANCE_HEADER.lower(): client_instance_id})
            except ValueError as error:
                raise ApiError(-1, str(error))
        user = self.user_by_id_get(user_id) if self.user_by_id_get is not None else None
        if user is None:
            raise ApiError(-8, "no such account", {"reason": "accountUnknown"})
        if user.get("status") != STATUS_ACTIVE:
            raise ApiError(-8, "the account is disabled", {"reason": "accountDisabled"})
        zone_min = 0
        if time_zone is not None:
            zone_min = time_zone_parse(time_zone)
            if zone_min is None:
                raise ApiError(-1, f'timeZone must be like "+09": {json.dumps(time_zone)}')
        ctx = Context(
            user_id,
            user.get("name") or user.get("username") or "",
            [],
            self.time_ms_get(),
            zone_min,
            is_time_left,
            self.id_make,
            self.id_random_make,
            client_instance_id or "",
        )
        holder["ctx"] = ctx
        return getattr(self, handler_name)(ctx, args)

    def request_route(self, method, path, query, body, claims, is_time_left, header_dict=None, holder=None):
        route = ROUTE_DICT.get((method, path))
        if route is None:
            raise ApiError(-3, f"no such route: {method} {path}")
        handler_name, scope = route
        args = query if method == "GET" else body
        if not isinstance(args, dict):
            raise ApiError(-1, "the body must be a json mapping")
        if scope == SCOPE_PUBLIC:
            return getattr(self, handler_name)(args)
        ctx = self.context_build(claims, args, is_time_left, header_dict or {})
        if holder is not None:
            holder["ctx"] = ctx
        return getattr(self, handler_name)(ctx, args)

    def context_build(self, claims, args, is_time_left, header_dict=None):
        """the account of a request. api gateway has checked the token; here:
        the group the service asks for, then the user of the token: refused
        when disabled, and, when it must use MFA, unless its session passed it
        (the rule of the auth contract every service shares). the client
        instance the request names is read here too: one out of its grammar
        is refused like any value."""
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise ApiError(-7, "no token")
        try:
            client_instance_id = client_instance_id_read(header_dict)
        except ValueError as error:
            raise ApiError(-1, str(error))
        group_list = self.group_list_get(claims)
        group_access = self.config.get("groupAccess") or ""
        if group_access and group_access not in group_list:
            raise ApiError(-8, f"the account is not in the group {group_access}", {"reason": "groupRequired"})
        user = self.user_get(claims)
        if user.get("status") != STATUS_ACTIVE:
            raise ApiError(-8, "the account is disabled", {"reason": "accountDisabled"})
        # a session another identity provider signed in never passed MFA: the app clients of
        # such sessions are named by the deployment (config auth.clientIdFederatedList)
        refusal = mfa_refusal_get(user, claims, client_id_federated_list=(self.config.get("auth") or {}).get("clientIdFederatedList") or [])
        if refusal is not None:
            code, reason, message = refusal
            raise ApiError(code, message, {"reason": reason})
        zone_min = 0
        if args.get("timeZone") is not None:
            zone_min = time_zone_parse(args["timeZone"])
            if zone_min is None:
                raise ApiError(-1, f'timeZone must be like "+09": {json.dumps(args["timeZone"])}')
        return Context(
            user["user_id"],
            user.get("name") or user.get("username") or "",
            group_list,
            self.time_ms_get(),
            zone_min,
            is_time_left,
            self.id_make,
            self.id_random_make,
            client_instance_id,
        )

    # ------------------------------------------------ the service, the account

    def limit_public(self):
        """the limits as /status and /account answer them: the config of the
        deployment, and the one of its notification channel when it has one."""
        limit = dict(self.limit)
        if self.notify is not None:
            limit["notifyTopicMax"] = int(self.notify.config["topicMax"])
        return limit

    def status_get(self, args):
        api_set_list = list(API_SET_LIST)
        if self.notify is not None:
            api_set_list.append(API_SET_NOTIFY)
        answer = {
            "service": SERVICE_NAME,
            "contractVersion": CONTRACT_VERSION,
            "apiSetList": api_set_list,
            "auth": self.config["auth"],
            "clientInstanceHeader": CLIENT_INSTANCE_HEADER,
            "limit": self.limit_public(),
        }
        if self.upload_parted is not None:
            api_set_list.append(API_SET_UPLOAD)
            answer["upload"] = self.upload_parted_public()
        return answer

    def upload_parted_public(self):
        parted = self.upload_parted
        return {
            "partSizeMin": int(parted["partSizeMin"]),
            "partSizeDefault": int(parted["partSizeDefault"]),
            "partSizeMax": int(parted["partSizeMax"]),
            "partCountMax": int(parted["partCountMax"]),
            "expireDay": int(parted["expireDay"]),
        }

    def account_get(self, ctx, args):
        row = self.db.get(pk_user(ctx.user_id), SK_ACCOUNT) or {}
        return {
            "userId": ctx.user_id,
            "name": ctx.user_name,
            "groupList": ctx.group_list,
            "limit": self.limit_public(),
            "usage": {"spaceCount": row.get("spaceCount", 0), "size": row.get("size", 0)},
        }

    # ------------------------------------------------------------------ spaces

    def space_key_get(self, args):
        key = arg_text(args, "space", 64)
        if not SPACE_KEY_REGEX.match(key):
            raise ApiError(-1, f"not a space key (lower case letters, digits, . _ -, at most 64): {json.dumps(key)}")
        return key

    def space_row_find(self, ctx, args):
        """the space a request names, of the account that asks; None when the
        account has none of that key."""
        return self.db.get(pk_user(ctx.user_id), sk_space(self.space_key_get(args)))

    def space_row_need(self, ctx, args):
        row = self.space_row_find(ctx, args)
        if row is None:
            raise ApiError(-3, f"no space {args.get('space')} in the account")
        return row

    def space_row_ensure(self, ctx, key, label=""):
        """the space of that key, made when the account has none: (row, is_created).
        everything a space holds is keyed by its id, so the id is claimed in
        the same transaction (the owner row): two spaces, of any two
        accounts, never get the same one."""
        for _attempt in range(WRITE_ATTEMPT_MAX):
            row = self.db.get(pk_user(ctx.user_id), sk_space(key))
            if row is not None:
                return row, False
            space_id = self.id_make()
            row = {
                "pk": pk_user(ctx.user_id),
                "sk": sk_space(key),
                "spaceId": space_id,
                "key": key,
                "label": label,
                "timeCreated": ctx.time_ms,
                "timeCreatedZone": ctx.zone_min,
                "partitionCount": 0,
                "itemCount": 0,
                "size": 0,
            }
            try:
                self.db.transact([
                    {"op": "put", "row": row, "cond": [("absent",)]},
                    {
                        "op": "update", "pk": pk_user(ctx.user_id), "sk": SK_ACCOUNT,
                        "add": {"spaceCount": 1},
                        "cond": [("absent_or_lt", "spaceCount", self.limit["spaceCountMax"])],
                    },
                    {
                        "op": "put",
                        "row": {"pk": pk_space(space_id), "sk": SK_SPACE_OWNER, "userId": ctx.user_id, "key": key},
                        "cond": [("absent",)],
                    },
                ])
                return row, True
            except DbConflict as conflict:
                if conflict.index_list == [1]:
                    raise ApiError(
                        -10, f"an account has at most {self.limit['spaceCountMax']} spaces", {"limit": "spaceCountMax"}
                    )
                self.attempt_wait(_attempt)
        raise self.error_busy()

    def space_list(self, ctx, args):
        row_list = self.db.query(pk_user(ctx.user_id), "s#")
        return {"spaceList": [space_public(row) for row in row_list]}

    def space_get(self, ctx, args):
        return {"space": space_public(self.space_row_need(ctx, args))}

    def space_ensure(self, ctx, args):
        key = self.space_key_get(args)
        label = arg_text(args, "label", LABEL_LENGTH_MAX, is_required=False)
        row, is_created = self.space_row_ensure(ctx, key, label)
        return {"space": space_public(row), "isCreated": is_created}

    def space_meta_set(self, ctx, args):
        row = self.space_row_need(ctx, args)
        label = arg_text(args, "label", LABEL_LENGTH_MAX)
        try:
            self.db.transact([
                {"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"label": label}, "cond": [("exists",)]}
            ])
        except DbConflict:
            raise ApiError(-3, f"no space {row['key']} in the account")
        return {"space": space_public(self.space_row_need(ctx, args))}

    def space_delete(self, ctx, args):
        """refused while the space holds partitions (the ones marked deleted
        count: their data is still there), unless isPurged: then every
        partition is purged first. a purge that does not finish in the time
        of one request answers the space, which is still there: ask again."""
        is_purged = arg_bool(args, "isPurged")
        for _attempt in range(WRITE_ATTEMPT_MAX):
            row = self.space_row_need(ctx, args)
            partition_row_list = self.db.query(pk_space(row["spaceId"]), "p#")
            if partition_row_list and not is_purged:
                raise ApiError(
                    -1, f"the space holds {len(partition_row_list)} partition(s); delete them for good first, or say isPurged"
                )
            for partition_row in partition_row_list:
                if not self.partition_purge(ctx, row, partition_row):
                    return {"space": space_public(self.space_row_need(ctx, args))}
            self.upload_parted_sweep(ctx, row, is_all=True)
            try:
                self.db.transact([
                    {"op": "delete", "pk": row["pk"], "sk": row["sk"], "cond": [("exists",), ("eq", "partitionCount", 0)]},
                    {"op": "update", "pk": pk_user(ctx.user_id), "sk": SK_ACCOUNT, "add": {"spaceCount": -1}},
                    {"op": "delete", "pk": pk_space(row["spaceId"]), "sk": SK_SPACE_OWNER},
                ])
                ctx.change_add("spaceRemoved", row, {"key": row["key"]})
                return {}
            except DbConflict:
                # a partition was made meanwhile, or the space is gone
                self.attempt_wait(_attempt)
        raise self.error_busy()

    # -------------------------------------------------------------- partitions

    def partition_row_need(self, space_row, partition_id):
        row = self.db.get(pk_space(space_row["spaceId"]), sk_partition(partition_id))
        if row is None:
            raise ApiError(-3, f"no partition {partition_id} in the space {space_row['key']}")
        return row

    def partition_place_need(self, ctx, args):
        """(space row, partition id) of a request into a partition."""
        partition_id = arg_id(args, "partitionId")
        space_row = self.space_row_find(ctx, args)
        if space_row is None:
            raise ApiError(-3, f"no partition {partition_id} in the space {args.get('space')}")
        return space_row, partition_id

    def partition_list(self, ctx, args):
        space_row = self.space_row_find(ctx, args)
        if space_row is None:
            return {"partitionList": []}
        row_list = self.db.query(pk_space(space_row["spaceId"]), "p#")
        return {"partitionList": [partition_public(row) for row in row_list]}

    def partition_get(self, ctx, args):
        """the whole index of a partition: its records in their order and the
        metadata of every item. with revisionKnown equal to its revision,
        nothing but the partition. the partition row is read before and after
        the index, so the index answered is the one of the revision answered."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        revision_known = arg_number(args, "revisionKnown", is_required=False)
        pk = pk_partition(space_row["spaceId"], partition_id)
        for _attempt in range(WRITE_ATTEMPT_MAX):
            row = self.partition_row_need(space_row, partition_id)
            if revision_known is not None and revision_known == row["revision"]:
                return {"partition": partition_public(row), "isSame": True}
            item_row_list = self.db.query(pk, "i#")
            record_row_list = sorted(self.db.query(pk, "r#"), key=lambda one: one["order"])
            row_after = self.partition_row_need(space_row, partition_id)
            if row_after["revision"] != row["revision"]:
                continue
            return {
                "partition": partition_public(row_after),
                "isSame": False,
                "recordList": [record_public(one) for one in record_row_list],
                "itemList": [item_logic.item_public(item_of_row(one)) for one in item_row_list],
            }
        raise self.error_busy()

    def partition_create(self, ctx, args):
        """the partition of an identity { ownerRef, partition }: the one the
        space has, or a new one. the space is made when missing."""
        key = self.space_key_get(args)
        owner_ref = arg_text(args, "ownerRef", OWNER_REF_LENGTH_MAX)
        if not item_logic.OWNER_REF_REGEX.match(owner_ref):
            raise ApiError(-1, "ownerRef must be a reference {namespace}:{local}")
        owner_type_id = arg_text(args, "ownerTypeId", OWNER_TYPE_ID_LENGTH_MAX)
        partition = self.partition_name_get(args)
        space_row, _is_created = self.space_row_ensure(ctx, key)
        pk = pk_space(space_row["spaceId"])
        for _attempt in range(WRITE_ATTEMPT_MAX):
            identity_row = self.db.get(pk, sk_identity(partition, owner_ref))
            if identity_row is not None:
                row = self.db.get(pk, sk_partition(identity_row["partitionId"]))
                if row is not None:
                    return {"partition": partition_public(row), "isCreated": False}
            partition_id = self.id_make()
            row = {
                "pk": pk,
                "sk": sk_partition(partition_id),
                "partitionId": partition_id,
                "ownerRef": owner_ref,
                "ownerTypeId": owner_type_id,
                "partition": partition,
                "revision": 0,
                "isDeleted": False,
                "itemCount": 0,
                "size": 0,
                "recordOrderNext": 0,
                "timeCreated": ctx.time_ms,
                "timeCreatedZone": ctx.zone_min,
                "timeUpdated": ctx.time_ms,
                "timeUpdatedZone": ctx.zone_min,
            }
            try:
                self.db.transact([
                    {
                        "op": "put",
                        "row": {"pk": pk, "sk": sk_identity(partition, owner_ref), "partitionId": partition_id},
                        "cond": [("absent",)],
                    },
                    {"op": "put", "row": row, "cond": [("absent",)]},
                    {
                        "op": "update", "pk": space_row["pk"], "sk": space_row["sk"],
                        "add": {"partitionCount": 1}, "cond": [("exists",)],
                    },
                ])
                ctx.partition_change_add(space_row, row, event="partitionCreated")
                return {"partition": partition_public(row), "isCreated": True}
            except DbConflict as conflict:
                if conflict.index_list == [2]:
                    raise ApiError(-3, f"no space {key} in the account")
                self.attempt_wait(_attempt)
        raise self.error_busy()

    def partition_name_get(self, args):
        partition = arg_text(args, "partition", PARTITION_LENGTH_MAX)
        if not PARTITION_REGEX.match(partition):
            raise ApiError(-1, f"not a partition name ([A-Za-z0-9][A-Za-z0-9_.-]*): {json.dumps(partition)}")
        return partition

    def partition_row_write(self, ctx, space_row, partition_id, change):
        """a write of the partition row itself (its name, its deletion mark).
        change(row) -> the attributes to set, plus the other actions of the
        same transaction: (set dict, action list), or None when there is
        nothing to write. like every write into the partition it grows the
        revision, on the condition that nobody else wrote meanwhile."""
        for _attempt in range(WRITE_ATTEMPT_MAX):
            row = self.partition_row_need(space_row, partition_id)
            changed = change(row)
            if changed is None:
                return row
            set_dict, action_list = changed
            set_dict = dict(
                set_dict, revision=row["revision"] + 1, timeUpdated=ctx.time_ms, timeUpdatedZone=ctx.zone_min
            )
            try:
                self.db.transact([
                    {
                        "op": "update", "pk": row["pk"], "sk": row["sk"], "set": set_dict,
                        "cond": [("eq", "revision", row["revision"])],
                    }
                ] + action_list)
                row_after = dict(row, **set_dict)
                ctx.partition_change_add(space_row, row_after)
                return row_after
            except DbConflict as conflict:
                if 0 not in conflict.index_list and conflict.index_list:
                    raise ApiError(-1, "the object has a partition of that name already")
                self.attempt_wait(_attempt)
        raise self.error_busy()

    def partition_rename(self, ctx, args):
        """the name of the partition; no item is touched (groupPath is the
        place inside the partition)."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        partition = self.partition_name_get(args)
        pk = pk_space(space_row["spaceId"])

        def change(row):
            self.partition_live_check(row)
            if row["partition"] == partition:
                return None
            return {"partition": partition}, [
                {"op": "put", "row": {"pk": pk, "sk": sk_identity(partition, row["ownerRef"]), "partitionId": partition_id},
                 "cond": [("absent",)]},
                {"op": "delete", "pk": pk, "sk": sk_identity(row["partition"], row["ownerRef"])},
            ]

        return {"partition": partition_public(self.partition_row_write(ctx, space_row, partition_id, change))}

    def partition_delete(self, ctx, args):
        """the deletion mark: the partition stays with everything in it. with
        isPurged its rows and bytes are removed for good; a purge that does
        not finish in the time of one request answers the partition, which is
        still there (marked deleted): ask again."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        if arg_bool(args, "isPurged"):
            row = self.partition_row_need(space_row, partition_id)
            if self.partition_purge(ctx, space_row, row):
                return {}
            return {"partition": partition_public(self.partition_row_need(space_row, partition_id))}

        def change(row):
            return None if row.get("isDeleted") else ({"isDeleted": True}, [])

        return {"partition": partition_public(self.partition_row_write(ctx, space_row, partition_id, change))}

    def partition_restore(self, ctx, args):
        space_row, partition_id = self.partition_place_need(ctx, args)

        def change(row):
            if row.get("isPurging"):
                raise ApiError(-1, "the partition is being removed for good; it cannot be restored")
            return ({"isDeleted": False}, []) if row.get("isDeleted") else None

        return {"partition": partition_public(self.partition_row_write(ctx, space_row, partition_id, change))}

    def partition_live_check(self, row):
        if row.get("isDeleted"):
            raise ApiError(-1, f"the partition {row['partitionId']} is deleted; restore it first")

    def partition_purge(self, ctx, space_row, row):
        """the rows and the bytes of a partition removed for good. the order
        makes it safe to stop anywhere and ask again: the partition is marked
        first (nothing is written into it any more), its content goes, and
        its own row goes last, with its part of the counters. returns False
        when the time of the request ran out before the end."""
        space_id = space_row["spaceId"]
        partition_id = row["partitionId"]
        if not row.get("isPurging"):
            row = self.partition_row_write(
                ctx, space_row, partition_id,
                lambda one: None if one.get("isPurging") else ({"isDeleted": True, "isPurging": True}, []),
            )
        pk = pk_partition(space_id, partition_id)
        while True:
            key_list, _cursor = self.db.query_key_page(pk, PURGE_PAGE_ROW_MAX)
            if not key_list:
                break
            self.db.batch_delete(key_list)
            if not ctx.is_time_left():
                return False
        # its uploads in parts first: an unfinished one holds parts no prefix lists
        self.upload_parted_sweep(ctx, space_row, partition_id=partition_id, is_all=True)
        for prefix in ("data", "upload", "temp"):
            if not self.bucket.delete_prefix(f"{prefix}/{space_id}/{partition_id}/", ctx.is_time_left):
                return False
        action_list = [
            {"op": "delete", "pk": row["pk"], "sk": row["sk"], "cond": [("exists",)]},
            {"op": "delete", "pk": row["pk"], "sk": sk_identity(row["partition"], row["ownerRef"])},
            {
                "op": "update", "pk": space_row["pk"], "sk": space_row["sk"],
                "add": {"partitionCount": -1, "itemCount": -row.get("itemCount", 0), "size": -row.get("size", 0)},
                "cond": [("exists",)],
            },
        ]
        if row.get("size", 0):
            action_list.append(
                {"op": "update", "pk": pk_user(ctx.user_id), "sk": SK_ACCOUNT, "add": {"size": -row["size"]}}
            )
        try:
            self.db.transact(action_list)
            ctx.change_add("partitionRemoved", space_row, {
                "partitionId": partition_id, "ownerRef": row["ownerRef"], "partition": row["partition"],
            }, partition_id)
        except DbConflict:
            # another request finished the same purge (and told it)
            pass
        return True

    # --------------------------------------------------- writing into a partition

    def partition_write(self, ctx, space_row, partition_id, change):
        """the one way items and records are written.
        change(unit) reads what it needs through the unit (a PartitionWrite),
        changes it, hands it back to the unit, and returns the answer.
        everything the unit was handed is written in one transaction with the
        revision of the partition + 1, on the condition that the revision is
        still the one read: when somebody else wrote meanwhile, nothing is
        written and the whole is done again on what is there now. the answer
        gets the revision of the partition after the write."""
        session = {"keyStagedList": [], "rowStagedList": [], "isDone": False}
        try:
            for attempt in range(WRITE_ATTEMPT_MAX):
                partition_row = self.partition_row_need(space_row, partition_id)
                self.partition_live_check(partition_row)
                unit = PartitionWrite(self, ctx, space_row, partition_row, session)
                answer = change(unit)
                if not unit.is_changed():
                    answer["revision"] = partition_row["revision"]
                    return answer
                try:
                    unit.commit()
                except DbConflict:
                    self.attempt_wait(attempt)
                    continue
                session["isDone"] = True
                unit.commit_after()
                ctx.partition_change_add(
                    space_row, dict(partition_row, revision=unit.revision_next), unit.item_id_changed_list()
                )
                answer["revision"] = unit.revision_next
                return answer
            raise self.error_busy()
        finally:
            if not session["isDone"]:
                self.staged_remove(session)

    def staged_remove(self, session):
        """the bytes placed for a write that was not applied: nothing names them."""
        try:
            if session["keyStagedList"]:
                self.bucket.delete(session["keyStagedList"])
            if session["rowStagedList"]:
                self.db.batch_delete(session["rowStagedList"])
        except Exception as error:  # they are unreachable either way; a purge removes them
            print(f"staged bytes not removed: {error}")

    def attempt_wait(self, attempt):
        time.sleep(random.uniform(0.005, 0.03) * (attempt + 1))

    def error_busy(self):
        return ApiError(CODE_FAILURE, "others are writing the same data; try again", http_status=HTTP_STATUS_BUSY)

    def data_input_read(self, space_row, partition_id, source):
        """the bytes a request brings for one version: text | dataBase64 |
        uploadId, exactly one of them."""
        name_list = [name for name in ("text", "dataBase64", "uploadId") if source.get(name) is not None]
        if len(name_list) != 1:
            raise ApiError(-1, "the data of a version is one of text, dataBase64, uploadId")
        name = name_list[0]
        value = source[name]
        if not isinstance(value, str):
            raise ApiError(-1, f"{name} must be a text")
        if name == "uploadId":
            return self.data_input_upload_read(space_row, partition_id, value)
        if name == "text":
            try:
                data = value.encode("utf-8")
            except UnicodeEncodeError:
                raise ApiError(-1, "text is not valid unicode")
        else:
            try:
                data = base64.b64decode(value, validate=True)
            except (binascii.Error, ValueError):
                raise ApiError(-1, "dataBase64 is not base64")
        if len(data) > self.limit["dataInlineMax"]:
            raise ApiError(
                -10,
                f"data of {len(data)} bytes does not travel in a request (at most {self.limit['dataInlineMax']}): upload it",
                {"limit": "dataInlineMax"},
            )
        return DataInput(item_logic.data_info_get(data), data=data)

    def data_input_upload_read(self, space_row, partition_id, upload_id):
        """the bytes of an upload: read once, a chunk at a time, for their
        size, hash and whether they are text. small ones are kept, to go in a
        row like bytes said in a request when the item keeps them there."""
        if not ID_RANDOM_REGEX.match(upload_id):
            raise ApiError(-1, f"uploadId is not the id of an upload: {json.dumps(upload_id)}")
        if self.upload_parted is not None:
            row = self.db.get(pk_space(space_row["spaceId"]), sk_upload_parted(upload_id))
            if row is not None:
                return self.data_input_parted_read(space_row, partition_id, row)
        key = key_upload(space_row["spaceId"], partition_id, upload_id)
        size = self.bucket.head(key)
        if size is None:
            raise ApiError(-3, f"no upload {upload_id} in the partition (not sent yet, or expired)")
        if size > self.limit["dataSizeMax"]:
            raise ApiError(-10, f"a version is at most {self.limit['dataSizeMax']} bytes", {"limit": "dataSizeMax"})
        is_small = size <= self.limit["dataInlineMax"]
        builder = item_logic.DataInfoBuilder()
        chunk_list = []
        for chunk in self.bucket.chunk_iter(key):
            builder.update(chunk)
            if is_small:
                chunk_list.append(chunk)
        return DataInput(builder.result(), data=b"".join(chunk_list) if is_small else None, key_upload=key)

    def data_input_parted_read(self, space_row, partition_id, row):
        """the bytes of an upload in parts: its object is already where the
        version will keep it, and its size and hash are known from its parts,
        so nothing of the bytes is read. it loses the tag that would expire it;
        the write that names it removes its session (data.parted_row)."""
        if row["partitionId"] != partition_id:
            raise ApiError(-3, f"no upload {row['uploadId']} in the partition (not sent yet, or expired)")
        if row["status"] != UPLOAD_PARTED_COMPLETE:
            raise ApiError(-1, f"the upload {row['uploadId']} is not complete: send its parts, then complete it")
        if row["timeExpireMs"] <= self.time_ms_get():
            raise ApiError(-3, f"no upload {row['uploadId']} in the partition (not sent yet, or expired)")
        key = key_data(space_row["spaceId"], partition_id, row["dataId"])
        self.bucket.tag_clear(key)
        data = DataInput({"size": int(row["size"]), "hash": row["hash"], "isText": False})
        data.data_id = row["dataId"]
        data.key_staged = key
        data.parted_row = row
        return data

    # ------------------------------------------------------------------- items

    def item_change(self, ctx, args, operate):
        """a write of one item that exists. operate(unit, item) changes the
        item by a rule and returns what the answer gets beside the item, or
        False when the rule wrote nothing (the lock is that already, ...)."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        item_id = arg_id(args, "itemId")

        def change(unit):
            item = unit.item_get(item_id)
            extra = operate(unit, item)
            if extra is False:
                return {"item": item_logic.item_public(item)}
            unit.item_put(item)
            return dict({"item": item_logic.item_public(item)}, **extra)

        return self.partition_write(ctx, space_row, partition_id, change)

    def item_get_list(self, ctx, args):
        """versions with their data, each answered on its own. the data is
        inline while it is small and the answer has room (answerInlineMax),
        a signed url otherwise, wherever it is kept: small bytes of an item
        that prefers object storage are read from the bucket by the lambda."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        self.partition_row_need(space_row, partition_id)
        request_list = args.get("requestList")
        if not isinstance(request_list, list):
            raise ApiError(-1, "requestList must be a list of { itemId, versionId }")
        if len(request_list) > self.limit["requestListMax"]:
            raise ApiError(
                -10, f"requestList holds at most {self.limit['requestListMax']} requests", {"limit": "requestListMax"}
            )
        space_id = space_row["spaceId"]
        pk = pk_partition(space_id, partition_id)

        item_id_list = [
            one["itemId"] for one in request_list if isinstance(one, dict) and item_logic.id_is(one.get("itemId"))
        ]
        row_by_key = self.db.batch_get([(pk, sk_item(item_id)) for item_id in item_id_list])
        item_by_id = {item_of_row(row)["itemId"]: item_of_row(row) for row in row_by_key.values()}

        # what each request names: (answer of an error) or (item, version)
        found_list = []
        for one in request_list:
            if not isinstance(one, dict) or not item_logic.id_is(one.get("itemId")):
                found_list.append({"code": -1, "message": "a request is { itemId, versionId }"})
                continue
            item = item_by_id.get(one["itemId"])
            if item is None:
                found_list.append({"code": -3, "message": f"asset item not found: {one['itemId']}"})
                continue
            try:
                version = item_logic.version_get(item, item_logic.version_id_resolve(item, one.get("versionId")))
            except ItemError as error:
                found_list.append({"code": error.code, "message": error.message})
                continue
            found_list.append((item, version))

        # the small bytes, read together as far as the answer has room for
        # them: the rows by one batch, the small objects a few at once
        room = self.config["answerInlineMax"]
        key_wanted_list = []
        key_object_wanted_list = []
        for found in found_list:
            if not isinstance(found, tuple) or room <= 0:
                continue
            version = found[1]
            if version.get("dataPlace") == item_logic.DATA_PLACE_ROW:
                key_wanted_list.append((pk, sk_data(version["dataId"])))
            elif version["size"] <= self.limit["dataInlineMax"]:
                key_object_wanted_list.append(key_data(space_id, partition_id, version["dataId"]))
            else:
                continue
            room -= version["size"]
        data_row_by_key = self.db.batch_get(key_wanted_list)
        data_object_by_key = self.object_get_many(key_object_wanted_list)
        key_object_wanted_set = set(key_object_wanted_list)

        answer_list = []
        size_inline = 0
        for found in found_list:
            if not isinstance(found, tuple):
                answer_list.append(found)
                continue
            item, version = found
            version_answer = item_logic.version_public(version)
            is_row = version.get("dataPlace") == item_logic.DATA_PLACE_ROW
            key_object = key_data(space_id, partition_id, version["dataId"])
            if is_row:
                key = (pk, sk_data(version["dataId"]))
                data_row = data_row_by_key.get(key) or self.db.get(*key)
                data = data_row["data"] if data_row is not None else None
            else:
                # None: large, or past the room of the answer; answered by a url
                data = data_object_by_key.get(key_object)
            if data is None and (is_row or key_object in key_object_wanted_set):
                answer_list.append(
                    {"code": -3, "message": f"the data of version {version['versionId']} of item {item['itemId']} is missing"}
                )
                continue
            is_inline = False
            if data is not None:
                if version["isText"]:
                    field, value = "text", data.decode("utf-8")
                else:
                    field, value = "dataBase64", base64.b64encode(data).decode("ascii")
                size_value = len(json_text(value))
                if size_inline == 0 or size_inline + size_value <= self.config["answerInlineMax"]:
                    version_answer[field] = value
                    size_inline += size_value
                    is_inline = True
            if not is_inline:
                key_url = key_object
                if is_row:
                    # no room left: a copy of the row in the bucket, for a url
                    key_url = key_temp(space_id, partition_id, version["dataId"])
                    self.bucket.put(key_url, data, item["contentType"])
                version_answer["dataUrl"] = self.bucket.url_get(key_url, self.config["urlGetExpireSec"], item["contentType"])
            answer_list.append({"code": 0, "data": {"item": item_logic.item_public(item), "version": version_answer}})
        return {"answerList": answer_list}

    def object_get_many(self, key_list):
        """the bytes of small objects, a few requests at once: { key: bytes };
        a key without an object is left out. a version asked twice is read once."""
        key_list = list(dict.fromkeys(key_list))
        if not key_list:
            return {}
        with ThreadPoolExecutor(max_workers=min(OBJECT_GET_PARALLEL_MAX, len(key_list))) as pool:
            data_list = list(pool.map(self.bucket.get, key_list))
        return {key: data for key, data in zip(key_list, data_list) if data is not None}

    def item_create(self, ctx, args):
        """a new item with its first version; with record, the item and its
        record, or neither."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        if "lang" not in args:
            raise ApiError(-1, "lang is required ('' for data no component reads)")
        input = arg_pick(args, (
            "itemId", "versionId", "name", "lang", "contentType", "fileExt", "component", "owner", "saveMode",
            "storagePreference", "groupPath", "note", "dependencyList", "versionMetadata",
        ))
        record_input = record_normalize(args["record"]) if args.get("record") is not None else None
        data = self.data_input_read(space_row, partition_id, args)
        is_item_id_brought = bool(args.get("itemId"))

        def change(unit):
            item = item_logic.item_create(input, data.info, ctx.env())
            while unit.item_find(item["itemId"]) is not None:
                if is_item_id_brought:
                    raise ApiError(-1, f"the partition has an item {item['itemId']} already")
                item["itemId"] = ctx.id_make()
            version = item["versionList"][0]
            unit.data_set(item, version, data)
            answer = {}
            if record_input is not None:
                answer["record"] = record_public(unit.record_add(record_input, item["itemId"]))
            unit.item_put(item)
            return dict({"item": item_logic.item_public(item), "version": item_logic.version_public(version)}, **answer)

        return self.partition_write(ctx, space_row, partition_id, change)

    def item_update(self, ctx, args):
        """the head rewritten in place, or a new version made from it."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        input = arg_pick(args, ("hashBase", "mode", "note", "dependencyList", "versionMetadata"))
        data = self.data_input_read(space_row, partition_id, args)

        def operate(unit, item):
            result = item_logic.item_update(item, input, data.info, ctx.env())
            version = item_logic.version_get(item, result["versionId"])
            # kept as the item prefers now: the versions before stay where they are
            unit.data_set(item, version, data)
            return {"version": item_logic.version_public(version)}

        return self.item_change(ctx, args, operate)

    def item_meta_set(self, ctx, args):
        """the metadata of the item; a new storagePreference moves no bytes."""
        change = arg_pick(args, ("name", "lang", "contentType", "component", "owner", "saveMode", "storagePreference"))

        def operate(unit, item):
            item_logic.item_meta_set(item, change, ctx.env())
            return {}

        return self.item_change(ctx, args, operate)

    def item_move(self, ctx, args):
        if "groupPath" not in args:
            raise ApiError(-1, "groupPath is required ('' for the top of the partition)")

        def operate(unit, item):
            return {} if item_logic.item_move(item, args["groupPath"], ctx.env()) else False

        return self.item_change(ctx, args, operate)

    def item_delete(self, ctx, args):
        """the deletion mark; with isRecordRemoved the record of the item
        goes in the same write."""
        is_record_removed = arg_bool(args, "isRecordRemoved")

        def operate(unit, item):
            item_logic.item_delete(item, ctx.env())
            if is_record_removed:
                unit.record_of_item_remove(item["itemId"])
            return {}

        return self.item_change(ctx, args, operate)

    def item_restore(self, ctx, args):
        def operate(unit, item):
            item_logic.item_restore(item, ctx.env())
            return {}

        return self.item_change(ctx, args, operate)

    def item_lock_set(self, ctx, args):
        def operate(unit, item):
            return {} if item_logic.item_lock_set(item, args.get("isLocked"), ctx.env()) else False

        return self.item_change(ctx, args, operate)

    def item_remove(self, ctx, args):
        """the item removed for good, with its versions and its record. a
        locked item accepts only its unlocking."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        item_id = arg_id(args, "itemId")

        def change(unit):
            item = unit.item_get(item_id)
            item_logic.item_unlocked_check(item)
            unit.item_remove(item)
            return {}

        return self.partition_write(ctx, space_row, partition_id, change)

    def item_import(self, ctx, args):
        """an item written with the history it is given; an item of that id
        in the partition is replaced, whatever its locks (a transfer that
        stopped halfway is run again). the record of a replaced item stays
        unless the request brings one. every version is placed by the
        storagePreference the item brings, however its bytes travelled."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        item_input = args.get("item")
        if not isinstance(item_input, dict):
            raise ApiError(-1, "item must be a mapping")
        version_list_input = args.get("versionList")
        if not isinstance(version_list_input, list):
            raise ApiError(-1, "versionList must be a list of { versionId, text | dataBase64 | uploadId, metadata? }")
        record_input = record_normalize(args["record"]) if args.get("record") is not None else None
        data_by_id = {}
        version_input_by_id = {}
        for one in version_list_input:
            if not isinstance(one, dict):
                raise ApiError(-1, "a version of versionList must be a mapping")
            version_id = arg_id(one, "versionId")
            if version_id in data_by_id:
                raise ApiError(-1, f"version {version_id} is twice in versionList")
            data_by_id[version_id] = self.data_input_read(space_row, partition_id, one)
            version_input_by_id[version_id] = {"dataInfo": data_by_id[version_id].info, "metadata": one.get("metadata")}
        is_item_id_brought = bool(item_input.get("itemId"))

        def change(unit):
            item = item_logic.item_import(item_input, version_input_by_id, ctx.env())
            item_before = unit.item_find(item["itemId"])
            while item_before is not None and not is_item_id_brought:
                item["itemId"] = ctx.id_make()
                item_before = unit.item_find(item["itemId"])
            if item_before is not None:
                for version in item_before["versionList"]:
                    unit.data_drop(version)
            for version in item["versionList"]:
                unit.data_set(item, version, data_by_id[version["versionId"]])
            answer = {}
            if record_input is not None:
                answer["record"] = record_public(unit.record_replace(record_input, item["itemId"]))
            unit.item_put(item)
            return dict({"item": item_logic.item_public(item)}, **answer)

        return self.partition_write(ctx, space_row, partition_id, change)

    def version_checkout(self, ctx, args):
        version_id = arg_text(args, "versionId", 20)

        def operate(unit, item):
            item_logic.version_checkout(item, version_id, ctx.env())
            return {}

        return self.item_change(ctx, args, operate)

    def version_delete(self, ctx, args):
        version_id = arg_text(args, "versionId", 20)

        def operate(unit, item):
            unit.data_drop(item_logic.version_delete(item, version_id, ctx.env()))
            return {}

        return self.item_change(ctx, args, operate)

    def version_lock_set(self, ctx, args):
        version_id = arg_text(args, "versionId", 20)

        def operate(unit, item):
            return {} if item_logic.version_lock_set(item, version_id, args.get("isLocked"), ctx.env()) else False

        return self.item_change(ctx, args, operate)

    def version_metadata_set(self, ctx, args):
        if "versionMetadata" not in args:
            raise ApiError(-1, "versionMetadata is required")

        def operate(unit, item):
            version_id = item_logic.version_metadata_set(item, args.get("versionId"), args["versionMetadata"], ctx.env())
            return {"version": item_logic.version_public(item_logic.version_get(item, version_id))}

        return self.item_change(ctx, args, operate)

    def dependency_set(self, ctx, args):
        def operate(unit, item):
            item_logic.dependency_list_set(item, args.get("versionId"), args.get("dependencyList"), ctx.env())
            return {}

        return self.item_change(ctx, args, operate)

    def dependency_add(self, ctx, args):
        def operate(unit, item):
            return {} if item_logic.dependency_add(item, args.get("versionId"), args.get("dependency"), ctx.env()) else False

        return self.item_change(ctx, args, operate)

    def dependency_remove(self, ctx, args):
        def operate(unit, item):
            is_changed = item_logic.dependency_remove(item, args.get("versionId"), args.get("dependency"), ctx.env())
            return {} if is_changed else False

        return self.item_change(ctx, args, operate)

    def group_move(self, ctx, args):
        """a group renamed or moved: every item inside goes with it. the
        items of one transaction are limited, so a large group moves in
        several writes, each growing the revision."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        for name in ("groupPathFrom", "groupPathTo"):
            if name not in args:
                raise ApiError(-1, f"{name} is required")
        item_public_list = []
        state = {"isFirst": True}

        def change(unit):
            move_list = item_logic.group_move_list_get(
                unit.item_list(), args["groupPathFrom"], args["groupPathTo"], is_target_checked=state["isFirst"]
            )
            # a target inside the group itself holds the items moved before: they are there already
            item_id_moved_set = {one["itemId"] for one in item_public_list}
            move_list = [(item, group_path) for item, group_path in move_list if item["itemId"] not in item_id_moved_set]
            item_moved_list = []
            size = 0
            for item, group_path in move_list:
                size_item = len(json_text(item))
                if item_moved_list and (len(item_moved_list) >= CHUNK_ROW_MAX or size + size_item > TRANSACT_SIZE_ROOM):
                    break
                size += size_item
                item_logic.item_group_set(item, group_path, ctx.env())
                unit.item_put(item)
                item_moved_list.append(item_logic.item_public(item))
            return {"itemList": item_moved_list, "isMore": len(item_moved_list) < len(move_list)}

        while True:
            answer = self.partition_write(ctx, space_row, partition_id, change)
            item_public_list.extend(answer["itemList"])
            state["isFirst"] = False
            if not answer["isMore"]:
                return {"itemList": item_public_list, "revision": answer["revision"]}

    # ----------------------------------------------------------------- records

    def record_set(self, ctx, args):
        """the record of a key changed: kind, name, pathList, each kept when
        absent (name: null removes it). a key the partition does not have
        makes a new record, of the item the request names."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        record_input = record_normalize(args)
        key = record_input["key"]

        def change(unit):
            row = unit.record_find(key)
            if row is None:
                if not args.get("itemId"):
                    raise ApiError(-3, f"no record {key} in the partition; an itemId makes one")
                item = unit.item_get(arg_id(args, "itemId"))
                return {"record": record_public(unit.record_add(record_input, item["itemId"]))}
            if args.get("itemId") and args["itemId"] != row["itemId"]:
                raise ApiError(-1, f"the key {key} is the record of item {row['itemId']}")
            row_next = dict(row)
            if "kind" in args and args["kind"] is not None:
                row_next["kind"] = record_input["kind"]
            record_field_apply(row_next, args)
            if row_next != row:
                unit.record_put(row_next)
            return {"record": record_public(row_next)}

        return self.partition_write(ctx, space_row, partition_id, change)

    def record_remove(self, ctx, args):
        """the record only; its item stays."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        key = arg_text(args, "key", RECORD_KEY_LENGTH_MAX)

        def change(unit):
            row = unit.record_find(key)
            if row is None:
                raise ApiError(-3, f"no record {key} in the partition")
            unit.record_delete(row)
            return {}

        return self.partition_write(ctx, space_row, partition_id, change)

    def record_order_set(self, ctx, args):
        """the order of the record list: the keys named come first, in the
        order given; the records not named follow, in the order they had. a
        long list is reordered in several writes, each growing the revision."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        key_list = args.get("keyList")
        if not isinstance(key_list, list) or not all(isinstance(key, str) for key in key_list):
            raise ApiError(-1, "keyList must be a list of record keys")
        if len(set(key_list)) != len(key_list):
            raise ApiError(-1, "a key is twice in keyList")
        state = {"orderList": None}

        def change(unit):
            row_list = unit.record_list()
            row_by_key = {row["key"]: row for row in row_list}
            order_list = state["orderList"]
            if order_list is None:
                for key in key_list:
                    if key not in row_by_key:
                        raise ApiError(-3, f"no record {key} in the partition")
                order_list = key_list + [row["key"] for row in row_list if row["key"] not in set(key_list)]
            count = 0
            is_more = False
            for order, key in enumerate(order_list):
                row = row_by_key.get(key)
                if row is None or row["order"] == order:
                    continue
                if count >= CHUNK_ROW_MAX:
                    is_more = True
                    break
                unit.record_put(dict(row, order=order))
                count += 1
            return {"orderList": order_list, "isMore": is_more}

        while True:
            answer = self.partition_write(ctx, space_row, partition_id, change)
            state["orderList"] = answer["orderList"]
            if not answer["isMore"]:
                return {"revision": answer["revision"]}

    # -------------------------------------------------------------- large data

    def data_upload_begin(self, ctx, args):
        """a signed url the page PUTs the bytes of one version to; the write
        that follows names the uploadId. the url takes a body of exactly the
        size said and the type said, for a few minutes. an upload no write
        names is removed by the bucket after a day."""
        space_row, partition_id = self.partition_place_need(ctx, args)
        self.partition_live_check(self.partition_row_need(space_row, partition_id))
        size = arg_number(args, "size")
        if size > self.limit["dataSizeMax"]:
            raise ApiError(-10, f"a version is at most {self.limit['dataSizeMax']} bytes", {"limit": "dataSizeMax"})
        if space_row.get("size", 0) + size > self.limit["spaceSizeMax"]:
            raise ApiError(-10, f"a space holds at most {self.limit['spaceSizeMax']} bytes", {"limit": "spaceSizeMax"})
        content_type = arg_text(args, "contentType", 200, is_required=False).strip() or CONTENT_TYPE_UPLOAD_DEFAULT
        upload_id = self.id_random_make()
        expire_sec = self.config["urlPutExpireSec"]
        url = self.bucket.url_put(
            key_upload(space_row["spaceId"], partition_id, upload_id), expire_sec, size, content_type
        )
        return {
            "uploadId": upload_id,
            "url": url,
            "method": "PUT",
            "headerMap": {"Content-Type": content_type},
            "timeExpire": time_text_get(ctx.time_ms + expire_sec * 1000, ctx.zone_min),
        }

    # ---------------------------------------------------------- uploads in parts
    #
    # ../doc_page_storage_impl.md#uploads-in-parts. a session row per upload
    # (s#{spaceId} / m#{uploadId}); the object is s3's multipart upload straight
    # to data/{spaceId}/{partitionId}/{dataId}, the key the version will name.

    def upload_parted_need(self):
        if self.upload_parted is None:
            raise ApiError(-3, "this deployment takes no upload in parts (the api set upload is off)")
        return self.upload_parted

    def upload_parted_row_need(self, ctx, args):
        """(space row, session row) of a request naming an upload in parts of
        its space; an expired session is gone (-3)."""
        space_row = self.space_row_need(ctx, args)
        upload_id = arg_text(args, "uploadId", 40)
        if not ID_RANDOM_REGEX.match(upload_id):
            raise ApiError(-1, f"uploadId is not the id of an upload: {json.dumps(upload_id)}")
        row = self.db.get(pk_space(space_row["spaceId"]), sk_upload_parted(upload_id))
        if row is None or row["timeExpireMs"] <= ctx.time_ms:
            raise ApiError(-3, f"no upload {upload_id} in the space (never begun, named by a write, aborted or expired)")
        return space_row, row

    def upload_parted_public_row(self, ctx, row):
        answer = {
            "uploadId": row["uploadId"],
            "partitionId": row["partitionId"],
            "size": int(row["size"]),
            "contentType": row["contentType"],
            "partSize": int(row["partSize"]),
            "partCount": int(row["partCount"]),
            "meta": json.loads(row.get("metaJson") or "null"),
            "status": row["status"],
            "timeBegun": time_text_get(int(row["timeBegunMs"]), ctx.zone_min),
            "timeExpire": time_text_get(int(row["timeExpireMs"]), ctx.zone_min),
        }
        if row.get("hash"):
            answer["hash"] = row["hash"]
        return answer

    def upload_parted_part_size_get(self, row, part_number):
        """the size the part of that number has: every part the size of the
        session, the last what is left."""
        part_count = int(row["partCount"])
        part_size = int(row["partSize"])
        return int(row["size"]) - part_size * (part_count - 1) if part_number == part_count else part_size

    def upload_parted_drop(self, space_row, row):
        """an upload in parts gone: its parts or its object, then its row."""
        key = key_data(space_row["spaceId"], row["partitionId"], row["dataId"])
        if row["status"] == UPLOAD_PARTED_COMPLETE:
            self.bucket.delete([key])
        else:
            self.bucket.parted_abort(key, row["uploadIdS3"])
        self.db.batch_delete([(row["pk"], row["sk"])])

    def upload_parted_sweep(self, ctx, space_row, partition_id=None, is_all=False):
        """the sessions of a space that expired (is_all: every one; partition_id:
        only those of that partition) removed with their parts or objects:
        nothing runs on its own, so a space is swept when it is asked about its
        uploads, and when a partition or the space is removed."""
        if self.upload_parted is None and not is_all:
            return
        for row in self.db.query(pk_space(space_row["spaceId"]), "m#"):
            if partition_id is not None and row["partitionId"] != partition_id:
                continue
            if is_all or row["timeExpireMs"] <= ctx.time_ms:
                try:
                    self.upload_parted_drop(space_row, row)
                except Exception as error:  # what is left is removed by the rules of the bucket
                    print(f"upload {row['uploadId']} not removed: {error}")

    def data_upload_parted_begin(self, ctx, args):
        """an upload in parts begun: the bytes of one version, sent later part
        by part. the part size asked is held within the bounds of the
        deployment, and made larger when the parts would be too many."""
        parted = self.upload_parted_need()
        space_row, partition_id = self.partition_place_need(ctx, args)
        self.partition_live_check(self.partition_row_need(space_row, partition_id))
        size = arg_number(args, "size")
        if size < 1:
            raise ApiError(-1, "an upload in parts has a size of 1 byte at least (an empty version is said inline)")
        if size > self.limit["dataSizeMax"]:
            raise ApiError(-10, f"a version is at most {self.limit['dataSizeMax']} bytes", {"limit": "dataSizeMax"})
        if space_row.get("size", 0) + size > self.limit["spaceSizeMax"]:
            raise ApiError(-10, f"a space holds at most {self.limit['spaceSizeMax']} bytes", {"limit": "spaceSizeMax"})
        content_type = arg_text(args, "contentType", 200, is_required=False).strip() or CONTENT_TYPE_UPLOAD_DEFAULT
        part_size_asked = arg_number(args, "partSize", is_required=False) or int(parted["partSizeDefault"])
        part_size = max(int(parted["partSizeMin"]), min(int(parted["partSizeMax"]), int(part_size_asked)))
        part_count_max = int(parted["partCountMax"])
        if -(-size // part_size) > part_count_max:
            part_size = -(-size // part_count_max)
            if part_size > int(parted["partSizeMax"]):
                raise ApiError(-10, f"{size} bytes need more than {part_count_max} parts of at most {parted['partSizeMax']} bytes", {"limit": "dataSizeMax"})
        part_count = max(1, -(-size // part_size))
        meta = args.get("meta")
        meta_json = ""
        if meta is not None:
            if not isinstance(meta, dict):
                raise ApiError(-1, "meta must be a mapping")
            meta_json = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
            if len(meta_json.encode("utf-8")) > UPLOAD_META_SIZE_MAX:
                raise ApiError(-1, f"meta is at most {UPLOAD_META_SIZE_MAX} bytes as json")
        self.upload_parted_sweep(ctx, space_row)
        upload_id = self.id_random_make()
        data_id = self.id_random_make()
        upload_id_s3 = self.bucket.parted_create(key_data(space_row["spaceId"], partition_id, data_id), content_type)
        row = {
            "pk": pk_space(space_row["spaceId"]), "sk": sk_upload_parted(upload_id),
            "uploadId": upload_id, "uploadIdS3": upload_id_s3, "partitionId": partition_id, "dataId": data_id,
            "size": size, "contentType": content_type, "partSize": part_size, "partCount": part_count,
            "metaJson": meta_json, "status": UPLOAD_PARTED_OPEN,
            "timeBegunMs": ctx.time_ms, "timeExpireMs": ctx.time_ms + int(parted["expireDay"]) * DAY_MS,
        }
        self.db.batch_put([row])
        answer = self.upload_parted_public_row(ctx, row)
        return {key: answer[key] for key in ("uploadId", "partSize", "partCount", "timeExpire")}

    def data_upload_parted_target(self, ctx, args):
        """signed urls to PUT parts to, each for the size of its part and the
        SHA-1 the page says of it (base64), which s3 checks."""
        self.upload_parted_need()
        space_row, row = self.upload_parted_row_need(ctx, args)
        if row["status"] != UPLOAD_PARTED_OPEN:
            raise ApiError(-1, f"the upload {row['uploadId']} is complete: it takes no more parts")
        part_list = args.get("partList")
        if not isinstance(part_list, list) or not part_list or len(part_list) > UPLOAD_PART_TARGET_MAX:
            raise ApiError(-1, f"partList is a list of 1 to {UPLOAD_PART_TARGET_MAX} {{ partNumber, sha1 }}")
        expire_sec = self.config["urlPutExpireSec"]
        key = key_data(space_row["spaceId"], row["partitionId"], row["dataId"])
        answer_list = []
        for one in part_list:
            if not isinstance(one, dict):
                raise ApiError(-1, "a part of partList is { partNumber, sha1 }")
            number = one.get("partNumber")
            if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= int(row["partCount"]):
                raise ApiError(-1, f"partNumber is 1 to {row['partCount']}: {json.dumps(number)}")
            sha1 = one.get("sha1")
            if not isinstance(sha1, str) or not SHA1_BASE64_REGEX.match(sha1):
                raise ApiError(-1, f"sha1 of part {number} is the base64 of its SHA-1 (20 bytes)")
            size = self.upload_parted_part_size_get(row, number)
            answer_list.append({
                "partNumber": number, "size": size, "method": "PUT",
                "url": self.bucket.parted_url_part(key, row["uploadIdS3"], number, size, sha1, expire_sec),
                "headerMap": {"x-amz-checksum-sha1": sha1},
            })
        return {"partList": answer_list, "timeExpire": time_text_get(ctx.time_ms + expire_sec * 1000, ctx.zone_min)}

    def data_upload_parted_get(self, ctx, args):
        """an upload in parts and the parts s3 holds of it now: what a page
        resuming it does not send again."""
        self.upload_parted_need()
        space_row, row = self.upload_parted_row_need(ctx, args)
        if row["status"] == UPLOAD_PARTED_COMPLETE:
            part_list = [
                {"partNumber": number, "size": self.upload_parted_part_size_get(row, number)}
                for number in range(1, int(row["partCount"]) + 1)
            ]
        else:
            held = self.bucket.parted_part_list(key_data(space_row["spaceId"], row["partitionId"], row["dataId"]), row["uploadIdS3"])
            if held is None:
                self.db.batch_delete([(row["pk"], row["sk"])])
                raise ApiError(-3, f"no upload {row['uploadId']} in the space (its parts are gone)")
            part_list = [{"partNumber": one["partNumber"], "size": one["size"], "sha1": one.get("sha1") or ""} for one in held]
        return {"upload": self.upload_parted_public_row(ctx, row), "partList": part_list}

    def data_upload_parted_complete(self, ctx, args):
        """the parts made one object: every part 1..partCount, each of its
        size. its hash is the one the page says (args hash: the SHA-1 of the
        whole bytes, hex), as every version's is the SHA-1 of its bytes: the
        bytes are more than this function reads in its time, and s3 checked
        each part against the SHA-1 the page said of it as it came. asked
        again with the same hash, the complete upload is answered as it is."""
        self.upload_parted_need()
        space_row, row = self.upload_parted_row_need(ctx, args)
        digest = args.get("hash")
        if not isinstance(digest, str) or not SHA1_HEX_REGEX.match(digest):
            raise ApiError(-1, "hash is the SHA-1 of the whole bytes, in hex (40 lower case digits)")
        if row["status"] == UPLOAD_PARTED_COMPLETE:
            if row["hash"] != digest:
                raise ApiError(-1, f"the upload {row['uploadId']} was completed with another hash")
            return {"uploadId": row["uploadId"], "size": int(row["size"]), "hash": row["hash"]}
        key = key_data(space_row["spaceId"], row["partitionId"], row["dataId"])
        held = self.bucket.parted_part_list(key, row["uploadIdS3"])
        if held is None:
            self.db.batch_delete([(row["pk"], row["sk"])])
            raise ApiError(-3, f"no upload {row['uploadId']} in the space (its parts are gone)")
        held_by_number = {one["partNumber"]: one for one in held}
        missing_list = []
        wrong_list = []
        for number in range(1, int(row["partCount"]) + 1):
            one = held_by_number.get(number)
            if one is None:
                missing_list.append(number)
            elif one["size"] != self.upload_parted_part_size_get(row, number) or not one.get("sha1"):
                wrong_list.append(number)
        if missing_list or wrong_list:
            said = []
            if missing_list:
                said.append(f"part(s) not sent: {', '.join(str(one) for one in missing_list[:20])}{' ...' if len(missing_list) > 20 else ''}")
            if wrong_list:
                said.append(f"part(s) of another size: {', '.join(str(one) for one in wrong_list[:20])}")
            raise ApiError(-1, f"the upload {row['uploadId']} is not whole: " + "; ".join(said), {"partMissingList": missing_list, "partWrongList": wrong_list})
        part_list = [held_by_number[number] for number in range(1, int(row["partCount"]) + 1)]
        self.bucket.parted_complete(key, row["uploadIdS3"], part_list)
        try:
            self.db.transact([{
                "op": "update", "pk": row["pk"], "sk": row["sk"],
                "set": {"status": UPLOAD_PARTED_COMPLETE, "hash": digest, "timeCompletedMs": ctx.time_ms},
                "cond": [("exists",)],
            }])
        except DbConflict:
            raise ApiError(-3, f"no upload {row['uploadId']} in the space (aborted meanwhile)")
        return {"uploadId": row["uploadId"], "size": int(row["size"]), "hash": digest}

    def data_upload_parted_abort(self, ctx, args):
        """an upload in parts given up: its parts (or its object) removed."""
        self.upload_parted_need()
        space_row, row = self.upload_parted_row_need(ctx, args)
        self.upload_parted_drop(space_row, row)
        return {}

    def data_upload_parted_list(self, ctx, args):
        """the uploads in parts of a space not named by a write yet: open, or
        complete. the expired ones are removed first."""
        self.upload_parted_need()
        space_row = self.space_row_find(ctx, args)
        if space_row is None:
            return {"uploadList": []}
        self.upload_parted_sweep(ctx, space_row)
        row_list = self.db.query(pk_space(space_row["spaceId"]), "m#")
        row_list.sort(key=lambda one: one["timeBegunMs"])
        return {"uploadList": [self.upload_parted_public_row(ctx, row) for row in row_list]}

    # ------------------------------------------------------------ notifications

    def notify_ticket(self, ctx, args):
        """a ticket opening one notification channel of this account and the
        client instance of the request (notify-contract.md#opening-a-channel).
        space alone stands for the topic space/{space}."""
        if self.notify is None:
            raise ApiError(-3, "this deployment of the storage service has no notification channel")
        topic_list = args.get("topicList")
        if topic_list is not None and not isinstance(topic_list, list):
            raise ApiError(-1, "topicList must be a list of topics")
        topic_list = list(topic_list or [])
        if args.get("space") is not None:
            topic_space = f"{TOPIC_SPACE_PREFIX}{self.space_key_get(args)}"
            if topic_space not in topic_list:
                topic_list.append(topic_space)
        try:
            ticket = self.notify.ticket_make(ctx.user_id, ctx.client_instance_id, topic_list)
        except NotifyRefusal as refusal:
            raise ApiError(refusal.code, refusal.message, refusal.data)
        return {
            "ticket": ticket["ticket"],
            "url": ticket["url"],
            "timeExpire": time_text_get(ticket["timeExpireMs"], ctx.zone_min),
            "topicList": ticket["topicList"],
            "pingIntervalSec": ticket["pingIntervalSec"],
        }

    def notify_publish(self, ctx):
        """what a request changed, told to the channels of each space: one
        notification per partition (the last revision, the items of every
        step together), in the order the changes were made. never fails the
        request: a notification is a hint, and one lost is caught by the
        next read of the page."""
        if self.notify is None or not ctx.change_list:
            return
        try:
            merged_list = []
            merged_by_key = {}
            for change in ctx.change_list:
                key = (change["event"], change["spaceKey"], change["partitionId"])
                held = merged_by_key.get(key) if change["event"] == "partitionChanged" else None
                if held is None:
                    held = dict(change, detail=dict(change["detail"]))
                    merged_by_key[key] = held
                    merged_list.append(held)
                    continue
                item_id_list = list(dict.fromkeys(held["detail"]["itemIdList"] + change["detail"]["itemIdList"]))
                held["detail"] = dict(change["detail"], itemIdList=item_id_list)
            actor = actor_build(ctx.user_id, ctx.client_instance_id)
            for change in merged_list:
                detail = change["detail"]
                if "itemIdList" in detail:
                    item_id_list = detail["itemIdList"]
                    detail = dict(
                        detail,
                        itemIdList=item_id_list[:NOTIFY_ITEM_ID_MAX],
                        isItemIdListComplete=len(item_id_list) <= NOTIFY_ITEM_ID_MAX,
                    )
                self.notify.publish(
                    notify_key_of_space(ctx.user_id, change["spaceKey"]), change["event"], detail, actor, ctx.time_text
                )
        except Exception as error:  # the write is done; its notification is only a hint
            traceback.print_exc()
            print(f"notify: not told: {type(error).__name__}: {error}")


# ------------------------------------------------------- one write, one attempt


class PartitionWrite:
    """what one attempt of partition_write() reads and is handed to write.
    nothing reaches the table before commit(): the items and records handed
    over are kept here, with what they add to the counters."""

    def __init__(self, service, ctx, space_row, partition_row, session):
        self.service = service
        self.db = service.db
        self.bucket = service.bucket
        self.ctx = ctx
        self.space_row = space_row
        self.partition_row = partition_row
        self.session = session
        self.space_id = space_row["spaceId"]
        self.partition_id = partition_row["partitionId"]
        self.pk = pk_partition(self.space_id, self.partition_id)
        self.revision = partition_row["revision"]
        self.revision_next = self.revision + 1
        self.record_order_next = partition_row.get("recordOrderNext", 0)

        # as read: { itemId: row | None }, { key: row | None }
        self.item_row_by_id = {}
        self.record_row_by_key = {}
        # as handed over to be written
        self.item_put_by_id = {}
        self.item_remove_id_list = []
        self.record_put_by_key = {}
        self.record_delete_key_list = []
        # the record an item has after this write, where it changes: { itemId: key | None }
        self.record_key_by_item_id = {}
        # blobs: the small ones to write, the ones nothing names any more, the uploads used
        self.data_row_list = []
        self.data_drop_list = []
        self.upload_key_list = []
        # the sessions of uploads in parts this write names: removed by its transaction
        self.parted_row_list = []

    def is_changed(self):
        return bool(
            self.item_put_by_id or self.item_remove_id_list or self.record_put_by_key
            or self.record_delete_key_list or self.record_key_by_item_id
        )

    def item_id_changed_list(self):
        """the items this write touched: written, removed, or whose record
        changed, for the notification of the write."""
        id_list = list(self.item_put_by_id) + list(self.item_remove_id_list) + list(self.record_key_by_item_id)
        id_list += [row.get("itemId") for row in self.record_put_by_key.values()]
        for key in self.record_delete_key_list:
            row = self.record_row_by_key.get(key)
            if row:
                id_list.append(row.get("itemId"))
        return [one for one in dict.fromkeys(id_list) if one]

    # ------------------------------------------------------------------ items

    def item_row_get(self, item_id):
        if item_id not in self.item_row_by_id:
            self.item_row_by_id[item_id] = self.db.get(self.pk, sk_item(item_id))
        return self.item_row_by_id[item_id]

    def item_find(self, item_id):
        row = self.item_row_get(item_id)
        return item_of_row(row) if row else None

    def item_get(self, item_id):
        item = self.item_find(item_id)
        if item is None:
            raise ApiError(-3, f"asset item not found: {item_id}")
        return item

    def item_list(self):
        """every item of the partition."""
        row_list = self.db.query(self.pk, "i#")
        item_list = []
        for row in row_list:
            item = item_of_row(row)
            self.item_row_by_id[item["itemId"]] = row
            item_list.append(item)
        return item_list

    def item_put(self, item):
        """an item this write touched: it gets the revision of the write."""
        item["revision"] = self.revision_next
        size_meta = len(json_text(item).encode("utf-8"))
        size_max = self.service.limit["itemMetaSizeMax"]
        if size_meta > size_max:
            raise ApiError(
                -10,
                f"the metadata of item {item['itemId']} would be {size_meta} bytes (at most {size_max}): "
                "it has too many versions, or too much in their notes, dependencies and metadata",
                {"limit": "itemMetaSizeMax"},
            )
        self.item_put_by_id[item["itemId"]] = item

    def item_remove(self, item):
        """the item for good: its row, the bytes of its versions, its record."""
        for version in item["versionList"]:
            self.data_drop(version)
        self.record_of_item_remove(item["itemId"])
        self.record_key_by_item_id.pop(item["itemId"], None)
        self.item_remove_id_list.append(item["itemId"])

    # ---------------------------------------------------------------- records

    def record_find(self, key):
        if key not in self.record_row_by_key:
            self.record_row_by_key[key] = self.db.get(self.pk, sk_record(key))
        return self.record_row_by_key[key]

    def record_list(self):
        """every record of the partition, in the order of the list."""
        row_list = sorted(self.db.query(self.pk, "r#"), key=lambda row: row["order"])
        for row in row_list:
            self.record_row_by_key[row["key"]] = row
        return row_list

    def record_key_of_item(self, item_id):
        """the key of the record of an item, None when it has none."""
        if item_id in self.record_key_by_item_id:
            return self.record_key_by_item_id[item_id]
        row = self.item_row_get(item_id)
        return row.get("recordKey") if row else None

    def record_add(self, record_input, item_id):
        """a new record, at the end of the list. a key is unique in the
        partition, and an item has one record at most."""
        key = record_input["key"]
        if self.record_find(key) is not None:
            raise ApiError(-1, f"the partition has a record {key} already")
        key_of_item = self.record_key_of_item(item_id)
        if key_of_item:
            raise ApiError(-1, f"item {item_id} is recorded already, under the key {key_of_item}")
        row = dict(record_input, pk=self.pk, sk=sk_record(key), itemId=item_id, order=self.record_order_next)
        self.record_order_next += 1
        self.record_put_by_key[key] = row
        self.record_key_by_item_id[item_id] = key
        return row

    def record_replace(self, record_input, item_id):
        """the record an imported item brings: it takes the place of the one
        the item had."""
        key = record_input["key"]
        row = self.record_find(key)
        if row is not None and row["itemId"] != item_id:
            raise ApiError(-1, f"the key {key} is the record of item {row['itemId']}")
        key_of_item = self.record_key_of_item(item_id)
        if key_of_item and key_of_item != key:
            self.record_delete_key_list.append(key_of_item)
        if row is None:
            self.record_key_by_item_id[item_id] = None
            return self.record_add(record_input, item_id)
        row_next = dict(record_input, pk=self.pk, sk=row["sk"], itemId=item_id, order=row["order"])
        self.record_put_by_key[key] = row_next
        return row_next

    def record_put(self, row):
        self.record_put_by_key[row["key"]] = row

    def record_delete(self, row):
        self.record_delete_key_list.append(row["key"])
        self.record_key_by_item_id[row["itemId"]] = None

    def record_of_item_remove(self, item_id):
        key = self.record_key_of_item(item_id)
        if key:
            self.record_delete_key_list.append(key)
            self.record_key_by_item_id[item_id] = None

    # ------------------------------------------------------------------ bytes

    def data_set(self, item, version, data):
        """the bytes of a version: a new blob, which the version names, kept
        where the storagePreference of the item wishes, as far as a row holds
        them (item_logic.data_place_choose):
          row   written with the item, by the transaction
          s3    an object of the bucket, made now (nothing names it until the
                write is applied): copied by s3 from its upload, or put from
                the bytes the request said
        the blob the version named before is dropped.
        an attempt of the same write before this one may have put the blob
        into the bucket when the item preferred it there, and the preference
        was changed meanwhile (item/update reads it from the item): that
        object is dropped once this attempt is applied. the other way round
        does not happen: a row is written before the transaction only by an
        import too large for one, whose preference comes with the request."""
        self.data_drop(version)
        if data.data_id is None:
            data.data_id = self.ctx.id_random_make()
        place = item_logic.data_place_choose(item.get("storagePreference", ""), data.info["size"], self.service.limit)
        # bytes the request does not hold (an upload in parts, already an object) stay an object
        if data.data is None and data.key_staged is not None:
            place = item_logic.DATA_PLACE_S3
        if data.parted_row is not None and all(one["sk"] != data.parted_row["sk"] for one in self.parted_row_list):
            self.parted_row_list.append(data.parted_row)
        version["dataId"] = data.data_id
        version["dataPlace"] = place
        if place == item_logic.DATA_PLACE_ROW:
            # a row only ever holds bytes that came small (data_input_read keeps them)
            self.data_row_list.append({"pk": self.pk, "sk": sk_data(data.data_id), "data": data.data})
            if data.key_staged is not None:
                self.data_drop_list.append((item_logic.DATA_PLACE_S3, data.data_id))
        else:
            if data.key_staged is None:
                key = key_data(self.space_id, self.partition_id, data.data_id)
                if data.key_upload:
                    self.bucket.copy(data.key_upload, key)
                else:
                    self.bucket.put(key, data.data, item["contentType"])
                data.key_staged = key
                self.session["keyStagedList"].append(key)
        if data.key_upload:
            self.upload_key_list.append(data.key_upload)

    def data_drop(self, version):
        """the blob of a version nothing names after this write."""
        if version.get("dataId"):
            self.data_drop_list.append((version.get("dataPlace"), version["dataId"]))

    # ----------------------------------------------------------------- commit

    def commit(self):
        """everything handed over, in one transaction (DbConflict when the
        partition was written meanwhile: nothing is applied)."""
        limit = self.service.limit
        item_count_delta = 0
        size_delta = 0
        action_list = []

        for item_id, item in self.item_put_by_id.items():
            row_before = self.item_row_get(item_id)
            size = item_logic.item_size_get(item)
            row = {"pk": self.pk, "sk": sk_item(item_id), "itemJson": json_text(item), "size": size}
            record_key = self.record_key_of_item(item_id)
            if record_key:
                row["recordKey"] = record_key
            action_list.append({"op": "put", "row": row, "cond": [("exists",)] if row_before else [("absent",)]})
            size_delta += size - (row_before["size"] if row_before else 0)
            item_count_delta += 0 if row_before else 1
        for item_id in self.item_remove_id_list:
            row_before = self.item_row_get(item_id)
            action_list.append({"op": "delete", "pk": self.pk, "sk": sk_item(item_id), "cond": [("exists",)]})
            size_delta -= row_before["size"]
            item_count_delta -= 1
        # an item whose record changed while the item itself was not written
        for item_id, record_key in self.record_key_by_item_id.items():
            if item_id in self.item_put_by_id or item_id in self.item_remove_id_list:
                continue
            action = {"op": "update", "pk": self.pk, "sk": sk_item(item_id), "cond": [("exists",)]}
            if record_key:
                action["set"] = {"recordKey": record_key}
            else:
                action["remove"] = ["recordKey"]
            action_list.append(action)
        for key in dict.fromkeys(self.record_delete_key_list):
            if key not in self.record_put_by_key:
                action_list.append({"op": "delete", "pk": self.pk, "sk": sk_record(key)})
        for row in self.record_put_by_key.values():
            action_list.append({"op": "put", "row": row})

        if size_delta > 0 and self.space_row.get("size", 0) + size_delta > limit["spaceSizeMax"]:
            raise self.error_space_full()

        head_list = [{
            "op": "update", "pk": self.partition_row["pk"], "sk": self.partition_row["sk"],
            "set": {
                "revision": self.revision_next,
                "timeUpdated": self.ctx.time_ms,
                "timeUpdatedZone": self.ctx.zone_min,
                "recordOrderNext": self.record_order_next,
            },
            "add": {"itemCount": item_count_delta, "size": size_delta},
            "cond": [("eq", "revision", self.revision)],
        }]
        index_space = None
        if item_count_delta or size_delta:
            cond = [("exists",)]
            if size_delta > 0:
                cond.append(("le", "size", limit["spaceSizeMax"] - size_delta))
            index_space = len(head_list)
            head_list.append({
                "op": "update", "pk": self.space_row["pk"], "sk": self.space_row["sk"],
                "add": {"itemCount": item_count_delta, "size": size_delta}, "cond": cond,
            })
        if size_delta:
            head_list.append({
                "op": "update", "pk": pk_user(self.ctx.user_id), "sk": SK_ACCOUNT, "add": {"size": size_delta},
            })
        action_list = head_list + action_list
        # an upload in parts is named by one write: its session goes with it, on the condition it is
        # still there and complete (two writes naming it at once: one of them is applied)
        index_parted_list = []
        for row in self.parted_row_list:
            index_parted_list.append(len(action_list))
            action_list.append({"op": "delete", "pk": row["pk"], "sk": row["sk"], "cond": [("eq", "status", "complete")]})

        # the small blobs go with the transaction while it has room for them;
        # else they are written before it (nothing names them yet)
        size_data = sum(len(row["data"]) for row in self.data_row_list)
        size_row = sum(len(json_text(item)) for item in self.item_put_by_id.values())
        is_data_with = (
            len(action_list) + len(self.data_row_list) <= TRANSACT_ACTION_ROOM
            and size_data + size_row <= TRANSACT_SIZE_ROOM
        )
        if is_data_with:
            action_list += [{"op": "put", "row": row} for row in self.data_row_list]
        else:
            key_staged_set = set(self.session["rowStagedList"])
            row_new_list = [row for row in self.data_row_list if (row["pk"], row["sk"]) not in key_staged_set]
            self.session["rowStagedList"].extend((row["pk"], row["sk"]) for row in row_new_list)
            self.db.batch_put(row_new_list)

        # the dropped small blobs go with the transaction while it has room;
        # the rest after it (nothing names them any more)
        self.data_drop_after_list = []
        for place, data_id in dict.fromkeys(self.data_drop_list):
            if place == "row" and len(action_list) < TRANSACT_ACTION_ROOM:
                action_list.append({"op": "delete", "pk": self.pk, "sk": sk_data(data_id)})
            else:
                self.data_drop_after_list.append((place, data_id))

        try:
            self.db.transact(action_list)
        except DbConflict as conflict:
            if index_space is not None and conflict.index_list == [index_space]:
                raise self.error_space_full()
            if conflict.index_list and set(conflict.index_list) <= set(index_parted_list):
                raise ApiError(-3, "the upload was named by another write (an upload in parts is named once)")
            raise

    def error_space_full(self):
        size_max = self.service.limit["spaceSizeMax"]
        return ApiError(-10, f"a space holds at most {size_max} bytes", {"limit": "spaceSizeMax"})

    def commit_after(self):
        """what nothing names any more, once the write is applied: the blobs
        dropped, the uploads used. a failure here leaves bytes nobody reaches
        (removed with the partition), never a version without its bytes."""
        try:
            row_key_list = [(self.pk, sk_data(data_id)) for place, data_id in self.data_drop_after_list if place == "row"]
            if row_key_list:
                self.db.batch_delete(row_key_list)
            key_list = [
                key_data(self.space_id, self.partition_id, data_id)
                for place, data_id in self.data_drop_after_list if place == "s3"
            ]
            key_list += self.upload_key_list
            if key_list:
                self.bucket.delete(key_list)
        except Exception as error:
            print(f"bytes no version names were not removed: {error}")
