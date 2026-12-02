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
#   {id}      cognito#{sub}             one identity of the user in an auth service. a user
#   {id}      google#{id at google}     has as many as it signs in with: the one a token is
#                                       resolved by (the auth system that issues our tokens)
#                                       and those of the identity providers bound to it
#                                       (identity_link; "via" names the auth system that
#                                       holds the binding)
#   {id}      profile                   the user itself: name, email, status, origin, and
#                                       whether it must use MFA: mfa_required (bool),
#                                       mfa_required_time (unix ms: since when),
#                                       mfa_enabled_time (unix ms: since when its
#                                       authenticator app is on; absent while it is off)
#   {id}      script                    legacy marker: the user was made by the ensure script
#   auth-lock#cognito#{sub}  auth-lock  which user_id an identity belongs to, read
#                                       consistently (a gsi is eventually consistent),
#                                       and what stops two first requests of one
#                                       person from making two users, and one identity
#                                       from being bound to two users
#   counter#{name}  counter             a count kept by the table: count (counter_add)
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
# (/_doc_page_code), asks the same with is_required_by_service=True: every
# account is then treated as one that must use MFA.
#
# the profile is read for every request, never from a cache, so an account
# disabled or required to use MFA is refused at its very next request. the
# MFA fields are written by the account service of _0_auth_cognito only.

import json
import re
import secrets
import string
import time
from datetime import datetime, timezone
from pathlib import Path

AUTH_SYSTEM_COGNITO = "cognito"
# an identity provider bound to a user through the auth system (the user pool
# federates it): its identity is a row of the user too
AUTH_SYSTEM_GOOGLE = "google"

SK_PROFILE = "profile"
SK_AUTH_LOCK = "auth-lock"
PK_AUTH_LOCK_PREFIX = "auth-lock#"
SK_COUNTER = "counter"
PK_COUNTER_PREFIX = "counter#"
# how many accounts registered by themselves (the cap of the sign-up mode "open")
COUNTER_SIGN_UP = "signup"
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
        # what the account was given beside its roles: { name: { key: value } }
        "allowance": allowance_parse(_text(item, ATTR_ALLOWANCE)),
    }


# ------------------------------------------------------------------ allowances
#
# an allowance is something an account was given beside its roles: a name and
# a small mapping, written by whoever manages accounts (the account service)
# and read by the service the name belongs to, with the profile it reads for
# every request anyway. what a name means is its reader's:
#
#   template/{templateId}   { isAllowed?, instanceCountMax? }   the vault service: this template,
#   template/*                                                  or every template, for this account
#
# an allowance says what an account MAY: how much it holds now is never kept
# here. the service that keeps the things counts them (its GET /account says
# so), since a copy of that count would only drift.
#
# kept as one json text on the profile row (the attribute "allowance"), so a
# service has it without another read, and no service needs to know its shape
# in the table.

ATTR_ALLOWANCE = "allowance"
ALLOWANCE_COUNT_MAX = 50
ALLOWANCE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._/*-]{0,127}$")
ALLOWANCE_KEY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,63}$")
ALLOWANCE_KEY_COUNT_MAX = 20
ALLOWANCE_TEXT_LENGTH_MAX = 200


def allowance_parse(text):
    """the allowances of a profile row -> { name: mapping }; a text that does
    not read is none (a service never guesses that an account was given something)."""
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    return {name: one for name, one in value.items() if isinstance(name, str) and isinstance(one, dict)}


def allowance_name_read(value):
    """the name of an allowance as a request gives it, or ValueError."""
    if not isinstance(value, str) or not ALLOWANCE_NAME_PATTERN.match(value):
        raise ValueError('the name of an allowance is lower case letters, digits and ". _ / * -", at most 128, like template/*')
    return value


def allowance_value_read(value):
    """what an allowance says, as a request gives it: a mapping of a few keys
    whose values are true, false, a whole number or a short text. ValueError
    otherwise."""
    if not isinstance(value, dict) or len(value) > ALLOWANCE_KEY_COUNT_MAX:
        raise ValueError(f"an allowance is a mapping of at most {ALLOWANCE_KEY_COUNT_MAX} keys")
    for key, one in value.items():
        if not isinstance(key, str) or not ALLOWANCE_KEY_PATTERN.match(key):
            raise ValueError(f"a key of an allowance is a word of letters and digits: {key!r}")
        if isinstance(one, bool) or isinstance(one, int):
            continue
        if isinstance(one, str) and len(one) <= ALLOWANCE_TEXT_LENGTH_MAX:
            continue
        raise ValueError(f"the value of {key} is true, false, a whole number or a short text")
    return dict(value)


def allowance_set(dynamodb, table_name, user_id, name, value):
    """one allowance of an account written (value None: taken away) -> the
    allowances of the account as they are then. written on the condition that
    they are still what was read, so two writers never lose each other's.
    raises ValueError for a name or a value that is none, KeyError when the
    table has no such user."""
    name = allowance_name_read(name)
    value = allowance_value_read(value) if value is not None else None
    key = {"user_id": {"S": user_id}, "auth_id": {"S": SK_PROFILE}}
    for _attempt in range(5):
        item = dynamodb.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
        if item is None:
            raise KeyError(user_id)
        text_before = _text(item, ATTR_ALLOWANCE)
        allowance = allowance_parse(text_before)
        if value is None:
            allowance.pop(name, None)
        else:
            allowance[name] = value
        if len(allowance) > ALLOWANCE_COUNT_MAX:
            raise ValueError(f"an account holds at most {ALLOWANCE_COUNT_MAX} allowances")
        text_after = json.dumps(allowance, sort_keys=True, separators=(",", ":"))
        params = {
            "TableName": table_name, "Key": key,
            "UpdateExpression": "SET #allowance = :after, #updated_at = :updated_at",
            "ExpressionAttributeNames": {"#allowance": ATTR_ALLOWANCE, "#updated_at": "updated_at"},
            "ExpressionAttributeValues": {":after": {"S": text_after}, ":updated_at": {"S": time_now_text()}},
        }
        if text_before:
            params["ConditionExpression"] = "#allowance = :before"
            params["ExpressionAttributeValues"][":before"] = {"S": text_before}
        else:
            params["ConditionExpression"] = "attribute_exists(user_id) AND attribute_not_exists(#allowance)"
        try:
            dynamodb.update_item(**params)
        except Exception as error:  # botocore is not imported here: the code says which error
            if getattr(error, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            raise
        return allowance
    raise RuntimeError("the allowances of the account kept changing")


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


def identity_item_build(user_id, auth_system_type, user_id_from_auth, username="", email="", via=""):
    item = {
        "user_id": {"S": user_id},
        "auth_id": {"S": auth_id_build(auth_system_type, user_id_from_auth)},
        "auth_system_type": {"S": auth_system_type},
        "user_id_from_auth": {"S": user_id_from_auth},
        "created_at": {"S": time_now_text()},
    }
    for key, value in (("username", username), ("email", email), ("via", via)):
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


def identity_link(dynamodb, table_name, user_id, auth_system_type, user_id_from_auth, username="", email="", via=""):
    """one more identity bound to a user that exists: a person who signs in
    with a second identity provider is the same user, so no data moves. the
    lock row is written on the condition that the identity is free, in one
    transaction with the identity row. returns "linked", "already" (it is
    bound to this user) or "taken" (it is bound to another user: nothing is
    written, and the caller refuses)."""
    auth_id = auth_id_build(auth_system_type, user_id_from_auth)
    user_id_bound = user_id_find(dynamodb, table_name, auth_id)
    if user_id_bound is not None:
        return "already" if user_id_bound == user_id else "taken"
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
                {"Put": {"TableName": table_name, "Item": identity_item_build(user_id, auth_system_type, user_id_from_auth, username, email, via)}},
                {
                    "ConditionCheck": {
                        "TableName": table_name,
                        "Key": {"user_id": {"S": user_id}, "auth_id": {"S": SK_PROFILE}},
                        "ConditionExpression": "attribute_exists(user_id)",
                    }
                },
            ]
        )
        return "linked"
    except dynamodb.exceptions.TransactionCanceledException:
        user_id_bound = user_id_find(dynamodb, table_name, auth_id)
        if user_id_bound is None:
            raise  # the user itself is gone
        return "already" if user_id_bound == user_id else "taken"


def identity_unlink(dynamodb, table_name, user_id, auth_system_type, user_id_from_auth):
    """an identity taken from a user: its row and its lock row, in one
    transaction. the identity a user is resolved by is never taken this way
    (the caller decides which one that is)."""
    auth_id = auth_id_build(auth_system_type, user_id_from_auth)
    dynamodb.transact_write_items(
        TransactItems=[
            {"Delete": {"TableName": table_name, "Key": {"user_id": {"S": user_id}, "auth_id": {"S": auth_id}}}},
            {"Delete": {"TableName": table_name, "Key": {"user_id": {"S": f"{PK_AUTH_LOCK_PREFIX}{auth_id}"}, "auth_id": {"S": SK_AUTH_LOCK}}}},
        ]
    )


def counter_get(dynamodb, table_name, name):
    """a count the table keeps (COUNTER_*); 0 when it was never counted."""
    item = dynamodb.get_item(
        TableName=table_name,
        Key={"user_id": {"S": f"{PK_COUNTER_PREFIX}{name}"}, "auth_id": {"S": SK_COUNTER}},
        ConsistentRead=True,
    ).get("Item")
    return _number(item or {}, "count")


def counter_add(dynamodb, table_name, name, delta=1):
    """a count raised (or lowered) by delta, atomically. returns the count."""
    answer = dynamodb.update_item(
        TableName=table_name,
        Key={"user_id": {"S": f"{PK_COUNTER_PREFIX}{name}"}, "auth_id": {"S": SK_COUNTER}},
        UpdateExpression="ADD #count :delta",
        ExpressionAttributeNames={"#count": "count"},
        ExpressionAttributeValues={":delta": {"N": str(int(delta))}},
        ReturnValues="UPDATED_NEW",
    )
    return _number(answer.get("Attributes", {}), "count")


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


def claims_is_federated(claims, client_id_federated_list=()):
    """whether the session of a token was signed in by an external identity
    provider (Google), not by the auth system itself: the token was issued to
    an app client that signs in through such a provider only. the auth system
    asks its second factor of no such sign-in (the provider is trusted with
    it), so a session of this kind never passed the MFA of ours."""
    return bool(client_id_federated_list) and claims.get("client_id") in client_id_federated_list


def mfa_access_get(profile, claims, is_required_by_service=False, client_id_federated_list=()):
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
    only has to be younger than the app.
    client_id_federated_list: the app clients of external identity providers
    (claims_is_federated): a session of one never passed MFA, whatever its
    time, so where MFA is asked it must sign in again, with the password and
    the code."""
    is_required_of_account = bool(profile.get("mfa_required"))
    if not is_required_of_account and not is_required_by_service:
        return MFA_ACCESS_OK
    time_enabled = profile.get("mfa_enabled_time") or 0
    if not time_enabled:
        return MFA_ACCESS_SETUP_REQUIRED
    if claims_is_federated(claims, client_id_federated_list):
        return MFA_ACCESS_SIGN_IN_REQUIRED
    time_auth = claims_auth_time_ms(claims)
    time_required = (profile.get("mfa_required_time") or 0) if is_required_of_account else 0
    if time_auth < time_required or time_auth < time_enabled:
        return MFA_ACCESS_SIGN_IN_REQUIRED
    return MFA_ACCESS_OK


def mfa_refusal_get(profile, claims, is_required_by_service=False, client_id_federated_list=()):
    """the MFA rule every service applies to a request, after the disabled
    check: None when the session is served, else (code, reason, message) to
    answer as { code, message, data: { reason } }. is_required_by_service,
    client_id_federated_list: as in mfa_access_get."""
    access = mfa_access_get(profile, claims, is_required_by_service, client_id_federated_list)
    subject = "the account" if profile.get("mfa_required") or not is_required_by_service else "an account using this service"
    if access == MFA_ACCESS_SETUP_REQUIRED:
        return (
            CODE_NOT_ALLOWED,
            REASON_MFA_SETUP_REQUIRED,
            f"{subject} must use MFA: turn on an authenticator app",
        )
    if access == MFA_ACCESS_SIGN_IN_REQUIRED:
        if claims_is_federated(claims, client_id_federated_list):
            return (
                CODE_NOT_SIGNED_IN,
                REASON_MFA_SIGN_IN_REQUIRED,
                f"{subject} must use MFA, which a sign-in through another identity provider does not pass: "
                "sign in with the password and the code of the authenticator app",
            )
        return (
            CODE_NOT_SIGNED_IN,
            REASON_MFA_SIGN_IN_REQUIRED,
            f"{subject} must use MFA: sign in again, with the code of the authenticator app",
        )
    return None


# the roles of an account read from the user pool, for a request without a token (the key door of
# a service): kept a little while per execution environment, so a program pushing in a loop costs
# one read of the pool a minute
ROLE_CACHE_SEC = 60
_role_list_by_username = {}


def user_role_list_from_pool(cognito_client, pool_id, username, time_now_sec=None):
    """the groups of a user of the pool: the roles it holds NOW (a token says
    the ones it had when it was made). [] for a user the pool has not."""
    time_now_sec = time.time() if time_now_sec is None else time_now_sec
    cached = _role_list_by_username.get((pool_id, username))
    if cached is not None and time_now_sec - cached[0] < ROLE_CACHE_SEC:
        return list(cached[1])
    group_list = []
    try:
        params = {"UserPoolId": pool_id, "Username": username, "Limit": 60}
        while True:
            page = cognito_client.admin_list_groups_for_user(**params)
            group_list += [one["GroupName"] for one in page.get("Groups") or []]
            if not page.get("NextToken"):
                break
            params["NextToken"] = page["NextToken"]
    except Exception as error:  # a user the pool has not: no role. anything else is a failure
        if "UserNotFoundException" not in type(error).__name__ + str(error):
            raise
    _role_list_by_username[(pool_id, username)] = (time_now_sec, list(group_list))
    return group_list


def claims_group_list(claims):
    """cognito:groups of jwt claims as a list. api gateway http api passes a
    list claim as the string "[a b c]"."""
    groups = claims.get("cognito:groups", [])
    if isinstance(groups, str):
        groups = groups.strip("[]").split()
    return list(groups)
