# the user table as the account service uses it: who a user is for our own
# services (a user_id, a profile, its identities in auth systems). the rows
# and how an identity is resolved are defined by the shared module
# user_identity_util.py, which every service uses to read this table; this
# module adds what only the account service does: reading all users, changing
# a profile (the MFA fields of it too: the account service is the one writer
# of them), removing a user.

import boto3

from service_shared import TABLE_USER, time_now_ms
from user_identity_util import (
    PK_AUTH_LOCK_PREFIX,
    SK_AUTH_LOCK,
    SK_PROFILE,
    profile_parse,
    time_now_text,
)

dynamodb = boto3.client("dynamodb")


def identity_parse(item):
    """an identity row as {auth_system_type, user_id_from_auth}, or None for
    a row that is not an identity (profile, legacy script marker)."""
    user_id_from_auth = item.get("user_id_from_auth", {}).get("S")
    if not user_id_from_auth:
        return None
    return {
        "auth_system_type": item.get("auth_system_type", {}).get("S", ""),
        "user_id_from_auth": user_id_from_auth,
        "auth_id": item["auth_id"]["S"],
        # the auth system that holds the binding of an identity of another provider ('' for its own)
        "via": item.get("via", {}).get("S", ""),
    }


def row_list_parse(item_list):
    """the rows of ONE user as (profile or None, [identity])."""
    profile = None
    identity_list = []
    for item in item_list:
        if item["auth_id"]["S"] == SK_PROFILE:
            profile = profile_parse(item)
            continue
        identity = identity_parse(item)
        if identity is not None:
            identity_list.append(identity)
    return profile, identity_list


def user_row_list(user_id):
    """every row of a user, as dynamodb items."""
    item_list = []
    params = {
        "TableName": TABLE_USER,
        "KeyConditionExpression": "user_id = :user_id",
        "ExpressionAttributeValues": {":user_id": {"S": user_id}},
        "ConsistentRead": True,
    }
    while True:
        page = dynamodb.query(**params)
        item_list.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return item_list
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def user_get(user_id):
    """(profile, [identity]) of a user; profile None when there is no such user."""
    if not user_id or user_id.startswith(PK_AUTH_LOCK_PREFIX):
        return None, []
    return row_list_parse(user_row_list(user_id))


def user_all_get():
    """the whole table at once, for the list of all users:
    { profile_by_user_id, identity_list_by_user_id, user_id_by_auth_id }."""
    profile_by_user_id = {}
    identity_list_by_user_id = {}
    user_id_by_auth_id = {}
    params = {"TableName": TABLE_USER, "ConsistentRead": True}
    while True:
        page = dynamodb.scan(**params)
        for item in page["Items"]:
            user_id = item["user_id"]["S"]
            if user_id.startswith(PK_AUTH_LOCK_PREFIX):
                continue
            if item["auth_id"]["S"] == SK_PROFILE:
                profile_by_user_id[user_id] = profile_parse(item)
                continue
            identity = identity_parse(item)
            if identity is not None:
                identity_list_by_user_id.setdefault(user_id, []).append(identity)
                user_id_by_auth_id[identity["auth_id"]] = user_id
        if "LastEvaluatedKey" not in page:
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return {
        "profile_by_user_id": profile_by_user_id,
        "identity_list_by_user_id": identity_list_by_user_id,
        "user_id_by_auth_id": user_id_by_auth_id,
    }


def profile_update(
    user_id, name=None, status=None, mfa_required=None, mfa_required_time=None, mfa_enabled_time=None
):
    """change fields of a profile; a field given None is left as it is. the
    status and the MFA fields are what every service reads to refuse an
    account (user_identity_util.mfa_refusal_get). the MFA times are unix ms; a
    time of 0 removes it from the row."""
    name_dict = {"#updated_at": "updated_at"}
    value_dict = {":updated_at": {"S": time_now_text()}}
    set_list = ["#updated_at = :updated_at"]
    remove_list = []
    value_typed_list = [
        ("name", None if name is None else {"S": name}),
        ("status", None if status is None else {"S": status}),
        ("mfa_required", None if mfa_required is None else {"BOOL": bool(mfa_required)}),
    ]
    for key, time_ms in (("mfa_required_time", mfa_required_time), ("mfa_enabled_time", mfa_enabled_time)):
        if time_ms is None:
            continue
        if time_ms:
            value_typed_list.append((key, {"N": str(int(time_ms))}))
        else:
            name_dict[f"#{key}"] = key
            remove_list.append(f"#{key}")
    for key, value_typed in value_typed_list:
        if value_typed is None:
            continue
        name_dict[f"#{key}"] = key
        value_dict[f":{key}"] = value_typed
        set_list.append(f"#{key} = :{key}")
    expression = "SET " + ", ".join(set_list)
    if remove_list:
        expression += " REMOVE " + ", ".join(remove_list)
    dynamodb.update_item(
        TableName=TABLE_USER,
        Key={"user_id": {"S": user_id}, "auth_id": {"S": SK_PROFILE}},
        UpdateExpression=expression,
        ExpressionAttributeNames=name_dict,
        ExpressionAttributeValues=value_dict,
        ConditionExpression="attribute_exists(user_id)",
    )


def profile_mfa_enabled_sync(profile, is_mfa_enabled):
    """the profile row kept in step with the pool, whenever the service reads
    a user there: mfa_enabled_time is the time the authenticator app was first
    seen turned on, and is removed once the app is seen off. the other
    services know the app from it. the row is written only when it differs.
    returns the profile as it is now."""
    is_enabled_in_row = bool(profile["mfa_enabled_time"])
    if bool(is_mfa_enabled) == is_enabled_in_row:
        return profile
    time_enabled = time_now_ms() if is_mfa_enabled else 0
    profile_update(profile["user_id"], mfa_enabled_time=time_enabled)
    return dict(profile, mfa_enabled_time=time_enabled)


def user_delete(user_id):
    """remove every row of a user and the lock rows of its identities, in one
    transaction. the data other services keep under the user_id is not
    touched."""
    item_list = user_row_list(user_id)
    key_list = [{"user_id": item["user_id"], "auth_id": item["auth_id"]} for item in item_list]
    for item in item_list:
        if identity_parse(item) is None:
            continue
        key_list.append(
            {
                "user_id": {"S": f"{PK_AUTH_LOCK_PREFIX}{item['auth_id']['S']}"},
                "auth_id": {"S": SK_AUTH_LOCK},
            }
        )
    if not key_list:
        return
    dynamodb.transact_write_items(
        TransactItems=[{"Delete": {"TableName": TABLE_USER, "Key": key}} for key in key_list]
    )
