# helpers shared by lambda_function.py and the two history model modules
# (history_dag.py / history_timeline.py): response/error shape, request
# parsing, id/time values, and dynamodb transaction actions. this module
# must not import the other backend modules (they all import it).

import base64
import json
import time
from decimal import Decimal

import boto3
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

# shared id issuing of /aws_utils/, zipped into the deployment zip at the top
# level by the ensure script; re-exported here for the other backend modules
from id_util import id_generate  # noqa: F401

# standard list of parent relationship types of a version's parent_list.
# 'base' is the version this one was made from, 'merge' a second parent
# merged in, 'reference' a loose link to a related version. the timeline
# model only uses 'base' (the previous version in the timeline)
PARENT_TYPE_LIST = ["base", "merge", "reference"]

TIME_STAMP_DIGITS = 16
TIMEZONE_MINUTES_MAX = 14 * 60

# hard limit of one dynamodb TransactWriteItems call. an api whose atomic
# procedure would need more actions fails instead of silently splitting it
TRANSACT_ACTION_MAX = 100

dynamodb = boto3.resource("dynamodb")
dynamodb_client = boto3.client("dynamodb")
serializer = TypeSerializer()


class ApiError(Exception):
    def __init__(self, code, message, http_status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def resp(http_status, code, data=None, message=""):
    body = {"code": code, "data": data, "message": message}
    return {
        "statusCode": http_status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body, default=json_default),
    }


def resp_ok(data=None, message=""):
    return resp(200, 0, data=data, message=message)


def json_default(value):
    if isinstance(value, Decimal):
        return int(value) if value == int(value) else float(value)
    raise TypeError(f"not json serializable: {type(value)}")


def body_parse(event):
    raw = event.get("body")
    if not raw:
        return {}
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    # version data is arbitrary json; floats must become Decimal, the only
    # number type the dynamodb resource layer accepts
    try:
        body = json.loads(raw, parse_float=Decimal)
    except ValueError:
        raise ApiError(-1, "the request body is not json")
    if not isinstance(body, dict):
        raise ApiError(-1, "the request body is a json object")
    return body


# ---------------------------------------------------------------------- values


def now_ms():
    return int(time.time() * 1000)


def time_stamp_parse(value, name):
    try:
        time_stamp = int(value)
    except (TypeError, ValueError):
        raise ApiError(-1, f"{name} must be an integer of unix milliseconds")
    if time_stamp < 0 or time_stamp >= 10 ** TIME_STAMP_DIGITS:
        raise ApiError(-1, f"{name} out of supported range: {time_stamp}")
    return time_stamp


def timezone_parse(value, name):
    try:
        timezone_minutes = int(value)
    except (TypeError, ValueError):
        raise ApiError(-1, f"{name} must be an integer of minutes, e.g. 540 for +09:00")
    if abs(timezone_minutes) > TIMEZONE_MINUTES_MAX:
        raise ApiError(-1, f"{name} out of range: {timezone_minutes}")
    return timezone_minutes


def bool_parse(source, name, default):
    """a boolean parameter, either from a json body (true / false) or from a
    query string ('true' / 'false')."""
    value = source.get(name, default)
    if isinstance(value, bool):
        return value
    if value == "true":
        return True
    if value == "false":
        return False
    raise ApiError(-1, f"{name} must be a boolean (true / false)")


def data_parse(body):
    """the data of a version: an arbitrary json object (stored as a dynamodb
    Map). what shape it has and how to interpret it is the job of the
    application layer using this service."""
    data = body.get("data")
    if not isinstance(data, dict):
        raise ApiError(-1, "data is required and must be a json object")
    return data


def alias_parse(value):
    """the optional alias of a version: an easy to understand name, assigned
    at creation or later (PATCH). free text, no uniqueness enforced: naming
    schemes are the job of the application layer."""
    if not isinstance(value, str):
        raise ApiError(-1, "alias must be a string")
    return value


def parent_entry_normalize(entry, user_id_default):
    """one entry of a version's parent_list: {parent_id, parent_type,
    change_log, user_id}. change_log defaults to '', user_id defaults to the
    owner of the object (recorded per entry for future extensibility).
    existence of the parent is checked by the history model, not here."""
    if not isinstance(entry, dict):
        raise ApiError(-1, "each parent_list entry must be a json object")
    parent_id = entry.get("parent_id")
    if not isinstance(parent_id, str) or not parent_id:
        raise ApiError(-1, "parent_id of a parent_list entry must be a non-empty string")
    parent_type = entry.get("parent_type")
    if parent_type not in PARENT_TYPE_LIST:
        raise ApiError(
            -1,
            f"unknown parent_type {parent_type!r}, standard types: "
            f"{', '.join(PARENT_TYPE_LIST)}",
        )
    change_log = entry.get("change_log", "")
    if not isinstance(change_log, str):
        raise ApiError(-1, "change_log of a parent_list entry must be a string")
    user_id = entry.get("user_id", user_id_default)
    if not isinstance(user_id, str) or not user_id:
        raise ApiError(-1, "user_id of a parent_list entry must be a non-empty string")
    return {
        "parent_id": parent_id,
        "parent_type": parent_type,
        "change_log": change_log,
        "user_id": user_id,
    }


def parent_entry_build(parent_id, change_log, user_id):
    """the standard 'base' parent entry, used for automatically created
    versions (default dag parent = HEAD, timeline parent = previous version,
    relationship-triggered versions)."""
    return {
        "parent_id": parent_id,
        "parent_type": "base",
        "change_log": change_log,
        "user_id": user_id,
    }


# --------------------------------------------------------------------- object


def obj_get(model, user_id, obj_id):
    """object metadata by (user_id, obj_id): the metadata table is
    partitioned by user first, so one user can never reach another user's
    objects."""
    item = model["table_obj"].get_item(
        Key={"user_id": user_id, "obj_id": obj_id}
    ).get("Item")
    if item is None:
        raise ApiError(-2, f"object not found: {obj_id}", http_status=404)
    return item


def obj_deleted_check(obj):
    """a deleted (not permanently removed) object refuses version and
    relationship writes; restore it first. reads are still served."""
    if obj.get("is_deleted"):
        raise ApiError(
            -7,
            f"object is marked deleted: {obj['obj_id']}, restore it first "
            "(PATCH with is_deleted false) or remove it permanently",
        )


# ---------------------------------------------------------------- transactions


def item_typed(item):
    """resource-layer item -> typed attribute values of the low-level client
    (transact_write_items only exists on the low-level client)."""
    return {key: serializer.serialize(value) for key, value in item.items()}


def transact_put(table_name, item, condition=None):
    action = {"Put": {"TableName": table_name, "Item": item_typed(item)}}
    if condition is not None:
        action["Put"]["ConditionExpression"] = condition
    return action


def transact_delete(table_name, key):
    return {"Delete": {"TableName": table_name, "Key": item_typed(key)}}


def transact_run(action_list, message_condition_fail=None):
    """execute one atomic TransactWriteItems call. a cancelled transaction
    changed nothing (all actions rolled back); a failed condition becomes an
    ApiError with the caller's message, any other cancellation reason (e.g. a
    denied action) becomes a plain api failure."""
    if len(action_list) > TRANSACT_ACTION_MAX:
        raise ApiError(
            -1,
            f"operation needs {len(action_list)} actions, more than the "
            f"{TRANSACT_ACTION_MAX} one dynamodb transaction allows: "
            "delete some versions first",
        )
    try:
        dynamodb_client.transact_write_items(TransactItems=action_list)
    except ClientError as error:
        error_code = error.response["Error"]["Code"]
        if error_code == "TransactionCanceledException":
            if message_condition_fail and "ConditionalCheckFailed" in str(error):
                raise ApiError(-1, message_condition_fail)
            raise ApiError(
                -5, f"transaction cancelled, nothing was changed: {error}",
                http_status=500,
            )
        # a denied call (AccessDeniedException) never executed anything
        if error_code == "AccessDeniedException":
            raise ApiError(
                -5, f"transaction denied, nothing was changed: {error}",
                http_status=500,
            )
        raise


def obj_touch_build(model, obj, time_stamp, time_zone):
    """transact Update action bumping the object's modify time. every version
    write joins one of these into its transaction, so obj metadata always
    tells when the object was last touched."""
    return {"Update": {
        "TableName": model["table_obj_name"],
        "Key": item_typed({"user_id": obj["user_id"], "obj_id": obj["obj_id"]}),
        "UpdateExpression": "SET modify_at = :t, modify_at_timezone = :z",
        "ExpressionAttributeValues": {
            ":t": {"N": str(time_stamp)},
            ":z": {"N": str(time_zone)},
        },
    }}
