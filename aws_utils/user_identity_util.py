# user identity of lambda backends: token claims -> the user of our own user
# table (/_0_auth_cognito/auth_cognito_impl.md#user-table). every service keys
# its data by user_id, never by the id an auth service gave (cognito sub), so
# one user can be linked to several identities later without moving data.
#
# this module must stay standalone (stdlib + boto3 only, no imports from the
# rest of aws_utils), because lambda backends do not have the aws_utils
# package: the ensure scripts zip THIS FILE into the deployment zip at the top
# level (lambda_zip_build(..., [PATH_USER_IDENTITY_UTIL])), and the backend
# imports it as a top level module:
#
#   from user_identity_util import mfa_refusal_get, user_resolve
#
# rows of the user table (PK user_id, SK auth_id, gsi_auth_id on auth_id):
#
#   user_id   auth_id                   what
#   {id}      cognito#{sub}             one identity of the user in an auth service
#   {id}      profile                   the user itself: name, email, status, origin, and
#                                       whether it must use MFA: mfa_required (bool),
#                                       mfa_required_time (unix ms: since when),
#                                       mfa_enabled_time (unix ms: since when its
#                                       authenticator app is on; absent while it is off)
#   {id}      script                    legacy marker: the user was made by the ensure script
#   auth-lock#cognito#{sub}  auth-lock  which user_id an identity belongs to, read
#                                       consistently (a gsi is eventually consistent),
#                                       and what stops two first requests of one
#                                       person from making two users
#
# the dynamodb argument is a low level boto3 client (boto3.client("dynamodb")).
#
# what every service does with a request (the auth contract of react-doc,
# package/aws-utils/doc/auth-contract.md#an-account-that-must-use-mfa):
#
#   profile = user_resolve(dynamodb, table_name, claims)
#   profile["status"] != STATUS_ACTIVE          -> -8 accountDisabled
#   mfa_refusal_get(profile, claims)            -> None: served
#                                                  (code, reason, message): refused
#
# a service that is used with MFA only, whatever the account
# (/_6_remote_code), asks the same with is_required_by_service=True: every
# account is then treated as one that must use MFA.
#
# the profile is read for every request, never from a cache, so an account
# disabled or required to use MFA is refused at its very next request. the
# MFA fields are written by the account service of _0_auth_cognito only.

import secrets
import string
import time
from datetime import datetime, timezone
from pathlib import Path

AUTH_SYSTEM_COGNITO = "cognito"

SK_PROFILE = "profile"
SK_AUTH_LOCK = "auth-lock"
PK_AUTH_LOCK_PREFIX = "auth-lock#"
GSI_AUTH_ID = "gsi_auth_id"

STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"

USER_ID_LENGTH = 16
USER_ID_CHARS = string.digits + string.ascii_lowercase

# how long the user id of an identity is trusted inside one lambda execution
# environment. only the mapping is cached, which changes when a user is
# deleted (then its profile is gone and the identity is resolved anew); the
# profile is read for every request
USER_ID_CACHE_SEC = 300

# mfa_access_get: what the services make of a session of an account (the
# mfaAccess of GET /me of the account service)
MFA_ACCESS_OK = "ok"
MFA_ACCESS_SETUP_REQUIRED = "setupRequired"
MFA_ACCESS_SIGN_IN_REQUIRED = "signInRequired"

# how a service answers a session the MFA rule refuses: the codes of the
# storage contract, with data.reason
CODE_NOT_SIGNED_IN = -7
CODE_NOT_ALLOWED = -8
REASON_MFA_SIGN_IN_REQUIRED = "mfaSignInRequired"
REASON_MFA_SETUP_REQUIRED = "mfaSetupRequired"

# for lambda_zip_build path_list_extra of sub-projects whose backend resolves users
PATH_USER_IDENTITY_UTIL = Path(__file__).resolve()

_cache_by_auth_id = {}


def auth_id_build(auth_system_type, user_id_from_auth):
    return f"{auth_system_type}#{user_id_from_auth}"


def time_now_text():
    return datetime.now(timezone.utc).isoformat()


def _text(item, key, value_default=""):
    return item.get(key, {}).get("S", value_default)


def _number(item, key):
    """a number attribute as an int; 0 when it is absent."""
    value = item.get(key, {}).get("N")
    return int(value) if value else 0


def profile_parse(item):
    """a profile row as a plain dict. the MFA times are unix ms, 0 when the
    row has none."""
    return {
        "user_id": _text(item, "user_id"),
        "name": _text(item, "name"),
        "email": _text(item, "email"),
        "username": _text(item, "username"),
        "status": _text(item, "status", STATUS_ACTIVE),
        "origin": _text(item, "origin"),
        "created_at": _text(item, "created_at"),
        "updated_at": _text(item, "updated_at"),
        "mfa_required": item.get("mfa_required", {}).get("BOOL", False),
        "mfa_required_time": _number(item, "mfa_required_time"),
        "mfa_enabled_time": _number(item, "mfa_enabled_time"),
    }


def profile_get(dynamodb, table_name, user_id):
    """the profile row of a user, or None."""
    item = dynamodb.get_item(
        TableName=table_name,
        Key={"user_id": {"S": user_id}, "auth_id": {"S": SK_PROFILE}},
        ConsistentRead=True,
    ).get("Item")
    return profile_parse(item) if item else None


def profile_item_build(user_id, name="", email="", username="", status=STATUS_ACTIVE, origin="auto", created_at=None):
    time_now = time_now_text()
    item = {
        "user_id": {"S": user_id},
        "auth_id": {"S": SK_PROFILE},
        "status": {"S": status},
        "origin": {"S": origin},
        "created_at": {"S": created_at or time_now},
        "updated_at": {"S": time_now},
    }
    for key, value in (("name", name), ("email", email), ("username", username)):
        if value:
            item[key] = {"S": value}
    return item


def identity_item_build(user_id, auth_system_type, user_id_from_auth, username="", email=""):
    item = {
        "user_id": {"S": user_id},
        "auth_id": {"S": auth_id_build(auth_system_type, user_id_from_auth)},
        "auth_system_type": {"S": auth_system_type},
        "user_id_from_auth": {"S": user_id_from_auth},
        "created_at": {"S": time_now_text()},
    }
    for key, value in (("username", username), ("email", email)):
        if value:
            item[key] = {"S": value}
    return item


def auth_lock_item_build(user_id, auth_id):
    return {
        "user_id": {"S": f"{PK_AUTH_LOCK_PREFIX}{auth_id}"},
        "auth_id": {"S": SK_AUTH_LOCK},
        "user_id_value": {"S": user_id},
    }


def user_id_find(dynamodb, table_name, auth_id):
    """the user_id an identity is mapped to, or None. the lock row is read
    first (consistent); users made before lock rows are found by the gsi."""
    item = dynamodb.get_item(
        TableName=table_name,
        Key={"user_id": {"S": f"{PK_AUTH_LOCK_PREFIX}{auth_id}"}, "auth_id": {"S": SK_AUTH_LOCK}},
        ConsistentRead=True,
    ).get("Item")
    if item:
        return _text(item, "user_id_value") or None
    page = dynamodb.query(
        TableName=table_name,
        IndexName=GSI_AUTH_ID,
        KeyConditionExpression="auth_id = :auth_id",
        ExpressionAttributeValues={":auth_id": {"S": auth_id}},
        Limit=1,
    )
    if not page.get("Items"):
        return None
    return _text(page["Items"][0], "user_id") or None


def user_id_generate():
    return "".join(secrets.choice(USER_ID_CHARS) for _ in range(USER_ID_LENGTH))


def user_ensure(dynamodb, table_name, auth_system_type, user_id_from_auth, username="", email="", name="", origin="auto"):
    """the user an identity belongs to, made when the table does not know the
    identity yet. returns (profile, is_created)."""
    auth_id = auth_id_build(auth_system_type, user_id_from_auth)
    user_id = user_id_find(dynamodb, table_name, auth_id)
    if user_id is None:
        user_id = user_id_generate()
        try:
            dynamodb.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": table_name,
                            "Item": auth_lock_item_build(user_id, auth_id),
                            "ConditionExpression": "attribute_not_exists(user_id)",
                        }
                    },
                    {"Put": {"TableName": table_name, "Item": identity_item_build(user_id, auth_system_type, user_id_from_auth, username, email)}},
                    {"Put": {"TableName": table_name, "Item": profile_item_build(user_id, name, email, username, origin=origin)}},
                ]
            )
            return profile_get(dynamodb, table_name, user_id), True
        except dynamodb.exceptions.TransactionCanceledException:
            # another request of the same person made the user meanwhile
            user_id = user_id_find(dynamodb, table_name, auth_id)
            if user_id is None:
                raise
    profile = profile_get(dynamodb, table_name, user_id)
    if profile is None:
        # a user from before profile rows: it gets one, and its lock row
        dynamodb.put_item(TableName=table_name, Item=profile_item_build(user_id, name, email, username, origin="legacy"))
        dynamodb.put_item(TableName=table_name, Item=auth_lock_item_build(user_id, auth_id))
        profile = profile_get(dynamodb, table_name, user_id)
    return profile, False


def user_resolve(dynamodb, table_name, claims, is_cached=True):
    """the user of a request, from the jwt claims api gateway passes
    (event.requestContext.authorizer.jwt.claims): its profile as a dict
    { user_id, name, email, username, status, mfa_required, ... }, read from
    the table for this request. an identity the table does not know yet
    becomes a new user. the caller refuses a user whose status is not
    STATUS_ACTIVE, then asks mfa_refusal_get."""
    auth_id = auth_id_build(AUTH_SYSTEM_COGNITO, claims["sub"])
    time_now = time.time()
    cached = _cache_by_auth_id.get(auth_id)
    if is_cached and cached and time_now - cached["time"] < USER_ID_CACHE_SEC:
        profile = profile_get(dynamodb, table_name, cached["user_id"])
        if profile is not None:
            return profile
    profile, _is_created = user_ensure(
        dynamodb,
        table_name,
        AUTH_SYSTEM_COGNITO,
        claims["sub"],
        username=claims.get("username") or claims.get("cognito:username") or "",
        email=claims.get("email") or "",
    )
    _cache_by_auth_id[auth_id] = {"time": time_now, "user_id": profile["user_id"]}
    return profile


def user_cache_clear():
    _cache_by_auth_id.clear()


def claims_auth_time_ms(claims):
    """when the session of a token signed in, in unix ms: the claim auth_time
    (unix seconds; a refresh keeps it, so it is the sign-in that began the
    session). api gateway passes a claim as text. 0 when the token says
    nothing readable."""
    try:
        return int(float(claims.get("auth_time"))) * 1000
    except (TypeError, ValueError):
        return 0


def mfa_access_get(profile, claims, is_required_by_service=False):
    """what the services make of the session of a token (the claims) of an
    account (its profile row): MFA_ACCESS_OK when the account need not use
    MFA, or its session passed it; MFA_ACCESS_SETUP_REQUIRED when it must and
    has no authenticator app on (as the account service last read the pool);
    MFA_ACCESS_SIGN_IN_REQUIRED when the session signed in before MFA was
    required, or before the app was turned on. a session signed in after both
    passed MFA: the pool asks the code at every sign-in of an account with the
    app on. auth_time is whole seconds, so a sign-in within the second of the
    requirement counts as before it.
    is_required_by_service: the service asking is used with MFA only, so the
    account must use it there whether or not an admin requires it of the
    account; the requirement then has no time of its own, and the session
    only has to be younger than the app."""
    is_required_of_account = bool(profile.get("mfa_required"))
    if not is_required_of_account and not is_required_by_service:
        return MFA_ACCESS_OK
    time_enabled = profile.get("mfa_enabled_time") or 0
    if not time_enabled:
        return MFA_ACCESS_SETUP_REQUIRED
    time_auth = claims_auth_time_ms(claims)
    time_required = (profile.get("mfa_required_time") or 0) if is_required_of_account else 0
    if time_auth < time_required or time_auth < time_enabled:
        return MFA_ACCESS_SIGN_IN_REQUIRED
    return MFA_ACCESS_OK


def mfa_refusal_get(profile, claims, is_required_by_service=False):
    """the MFA rule every service applies to a request, after the disabled
    check: None when the session is served, else (code, reason, message) to
    answer as { code, message, data: { reason } }. is_required_by_service: as
    in mfa_access_get."""
    access = mfa_access_get(profile, claims, is_required_by_service)
    subject = "the account" if profile.get("mfa_required") or not is_required_by_service else "an account using this service"
    if access == MFA_ACCESS_SETUP_REQUIRED:
        return (
            CODE_NOT_ALLOWED,
            REASON_MFA_SETUP_REQUIRED,
            f"{subject} must use MFA: turn on an authenticator app",
        )
    if access == MFA_ACCESS_SIGN_IN_REQUIRED:
        return (
            CODE_NOT_SIGNED_IN,
            REASON_MFA_SIGN_IN_REQUIRED,
            f"{subject} must use MFA: sign in again, with the code of the authenticator app",
        )
    return None


def claims_group_list(claims):
    """cognito:groups of jwt claims as a list. api gateway http api passes a
    list claim as the string "[a b c]"."""
    groups = claims.get("cognito:groups", [])
    if isinstance(groups, str):
        groups = groups.strip("[]").split()
    return list(groups)
