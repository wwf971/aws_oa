# requests for an account: what a person without an account sends, kept until
# an account admin approves or rejects it, or until it expires.
#
# rows of the request table (PK row_type, SK row_key):
#
#   row_type  row_key        what
#   request   {request_id}   one open request: email, name, note, time_created
#   email     {email}        which request an email has open. it is what keeps
#                            one open request per email (written with a
#                            condition, read consistently)
#
# all open requests are the one partition "request", so listing and counting
# them is one query. both rows of a request carry expire_at (unix seconds):
# dynamodb removes them some time after it (time to live), and a row past it
# is already treated as gone here.

import time

import boto3

from id_util import id_generate
from service_shared import (
    CODE_OVER_LIMIT,
    LIMIT_REQUEST_OPEN_COUNT,
    REQUEST_OPEN_COUNT_MAX,
    REQUEST_TTL_DAY,
    TABLE_REQUEST,
    ApiError,
    time_now_ms,
)

dynamodb = boto3.client("dynamodb")

ROW_TYPE_REQUEST = "request"
ROW_TYPE_EMAIL = "email"

DAY_SEC = 24 * 60 * 60


def time_now_sec():
    return int(time.time())


def request_parse(item):
    return {
        "request_id": item["row_key"]["S"],
        "email": item.get("email", {}).get("S", ""),
        "name": item.get("name", {}).get("S", ""),
        "note": item.get("note", {}).get("S", ""),
        "time_created": int(item.get("time_created", {}).get("N", "0")),
    }


def request_open_query(is_count_only=False):
    """the open (not expired) requests: their items, or only how many."""
    item_list = []
    count = 0
    params = {
        "TableName": TABLE_REQUEST,
        "KeyConditionExpression": "row_type = :row_type",
        "FilterExpression": "expire_at > :time_now",
        "ExpressionAttributeValues": {
            ":row_type": {"S": ROW_TYPE_REQUEST},
            ":time_now": {"N": str(time_now_sec())},
        },
        "ConsistentRead": True,
    }
    if is_count_only:
        params["Select"] = "COUNT"
    while True:
        page = dynamodb.query(**params)
        count += page["Count"]
        item_list.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return count if is_count_only else item_list


def request_list():
    """the open requests, oldest first."""
    request_found_list = [request_parse(item) for item in request_open_query()]
    return sorted(request_found_list, key=lambda request: request["time_created"])


def request_get(request_id):
    """an open request, or None."""
    item = dynamodb.get_item(
        TableName=TABLE_REQUEST,
        Key={"row_type": {"S": ROW_TYPE_REQUEST}, "row_key": {"S": request_id}},
        ConsistentRead=True,
    ).get("Item")
    if item is None or int(item["expire_at"]["N"]) <= time_now_sec():
        return None
    return request_parse(item)


def request_id_of_email(email):
    """the id of the open request of an email, or None."""
    item = dynamodb.get_item(
        TableName=TABLE_REQUEST,
        Key={"row_type": {"S": ROW_TYPE_EMAIL}, "row_key": {"S": email}},
        ConsistentRead=True,
    ).get("Item")
    if item is None or int(item["expire_at"]["N"]) <= time_now_sec():
        return None
    return item["request_id"]["S"]


def request_create(email, name, note):
    """record a request and return its id. an email that has an open request
    keeps that one (its id is returned, nothing is written). the table full
    refuses every email alike, before the email is looked at, so the answer
    never tells whether an email is known."""
    if request_open_query(is_count_only=True) >= REQUEST_OPEN_COUNT_MAX:
        raise ApiError(
            CODE_OVER_LIMIT,
            "too many requests for an account are waiting for an answer",
            {"limit": LIMIT_REQUEST_OPEN_COUNT},
        )
    request_id = request_id_of_email(email)
    if request_id is not None:
        return request_id

    request_id = id_generate()
    time_now = time_now_sec()
    expire_at = {"N": str(time_now + REQUEST_TTL_DAY * DAY_SEC)}
    item_request = {
        "row_type": {"S": ROW_TYPE_REQUEST},
        "row_key": {"S": request_id},
        "email": {"S": email},
        "name": {"S": name},
        "time_created": {"N": str(time_now_ms())},
        # the service is not told the zone of the person: times are kept in +00
        "time_created_timezone": {"N": "0"},
        "expire_at": expire_at,
    }
    if note:
        item_request["note"] = {"S": note}
    item_email = {
        "row_type": {"S": ROW_TYPE_EMAIL},
        "row_key": {"S": email},
        "request_id": {"S": request_id},
        "expire_at": expire_at,
    }
    try:
        dynamodb.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": TABLE_REQUEST,
                        "Item": item_email,
                        # free, or held by a request that has expired
                        "ConditionExpression": "attribute_not_exists(row_type) OR expire_at <= :time_now",
                        "ExpressionAttributeValues": {":time_now": {"N": str(time_now)}},
                    }
                },
                {"Put": {"TableName": TABLE_REQUEST, "Item": item_request}},
            ]
        )
    except dynamodb.exceptions.TransactionCanceledException:
        # another request of the same email was recorded meanwhile
        request_id_other = request_id_of_email(email)
        if request_id_other is None:
            raise
        return request_id_other
    return request_id


def request_delete(request):
    """remove a request that was answered (approved or rejected)."""
    dynamodb.delete_item(
        TableName=TABLE_REQUEST,
        Key={"row_type": {"S": ROW_TYPE_REQUEST}, "row_key": {"S": request["request_id"]}},
    )
    try:
        dynamodb.delete_item(
            TableName=TABLE_REQUEST,
            Key={"row_type": {"S": ROW_TYPE_EMAIL}, "row_key": {"S": request["email"]}},
            # the email may hold a newer request already
            ConditionExpression="request_id = :request_id",
            ExpressionAttributeValues={":request_id": {"S": request["request_id"]}},
        )
    except dynamodb.exceptions.ConditionalCheckFailedException:
        pass
