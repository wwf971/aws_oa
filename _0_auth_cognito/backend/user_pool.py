# the cognito user pool as the account service uses it: who a person is
# (user name, email, password state, MFA, groups). every call is an admin
# call on the ONE pool of the settings; the role of the function allows
# nothing else. users are answered as plain dicts (user_parse), cognito
# errors as ApiError where the caller of the service can do something about
# them.

import re
import secrets
import string
from concurrent.futures import ThreadPoolExecutor

import boto3
from botocore.exceptions import ClientError

from service_shared import (
    CODE_BAD_REQUEST,
    CODE_NOT_FOUND,
    CODE_OVER_LIMIT,
    IS_EMAIL_SENT,
    LIMIT_USER_POOL,
    USER_POOL_ID,
    ApiError,
)

cognito = boto3.client("cognito-idp")

# UserMFASettingList value of a user who turned on an authenticator app
MFA_TOTP = "SOFTWARE_TOKEN_MFA"

# UserStatus of an issued account whose temporary password is not replaced yet
STATUS_PASSWORD_TEMPORARY = "FORCE_CHANGE_PASSWORD"

# how many users are asked about at once when the whole pool is read
USER_GET_WORKER_COUNT = 8

SUB_PATTERN = re.compile(r"^[0-9a-fA-F-]{1,64}$")

ERROR_BAD_REQUEST_LIST = (
    "InvalidParameterException",
    "InvalidPasswordException",
    "UnsupportedUserStateException",
    "NotAuthorizedException",
    "ResourceNotFoundException",
    "CodeDeliveryFailureException",
    "InvalidEmailRoleAccessPolicyException",
)
ERROR_LIMIT_LIST = ("TooManyRequestsException", "LimitExceededException")


def pool_call(operation, **params):
    """one call on the pool. errors a caller can act on become ApiError."""
    try:
        return getattr(cognito, operation)(UserPoolId=USER_POOL_ID, **params)
    except ClientError as error:
        code = error.response["Error"]["Code"]
        message = error.response["Error"].get("Message", "")
        if code == "UserNotFoundException":
            raise ApiError(CODE_NOT_FOUND, "the user pool has no such user")
        if code == "UsernameExistsException":
            raise ApiError(CODE_BAD_REQUEST, "an account with this user name exists already")
        if code in ERROR_BAD_REQUEST_LIST:
            raise ApiError(CODE_BAD_REQUEST, f"the user pool refused: {message}")
        if code in ERROR_LIMIT_LIST:
            raise ApiError(
                CODE_OVER_LIMIT, f"the user pool is over a limit: {message}", {"limit": LIMIT_USER_POOL}
            )
        raise


def pool_page_list(operation, key_result, **params):
    """every item of a paged list call."""
    item_list = []
    paginator = cognito.get_paginator(operation)
    for page in paginator.paginate(UserPoolId=USER_POOL_ID, **params):
        item_list.extend(page[key_result])
    return item_list


# ----------------------------------------------------------------------- read


def user_parse(user_raw):
    """a user as cognito answers it (AdminGetUser, AdminCreateUser) as a plain
    dict. is_mfa_enabled: an authenticator app is turned on, so every sign-in
    of this user passed its code."""
    attribute_list = user_raw.get("UserAttributes") or user_raw.get("Attributes") or []
    attribute_dict = {attribute["Name"]: attribute["Value"] for attribute in attribute_list}
    return {
        "username": user_raw["Username"],
        "sub": attribute_dict.get("sub", ""),
        "email": attribute_dict.get("email", ""),
        "is_email_verified": attribute_dict.get("email_verified", "") == "true",
        "name": attribute_dict.get("name", ""),
        "status": user_raw.get("UserStatus", ""),
        "is_enabled": user_raw.get("Enabled", True),
        "is_mfa_enabled": MFA_TOTP in (user_raw.get("UserMFASettingList") or []),
    }


def user_get(username):
    """the user of that user name, or None."""
    if not username:
        return None
    try:
        return user_parse(cognito.admin_get_user(UserPoolId=USER_POOL_ID, Username=username))
    except cognito.exceptions.UserNotFoundException:
        return None


def user_find(sub, username_hint=""):
    """the user of that subject (the id cognito gave it), or None. the user
    name the user table remembers is tried first; a user name never changes."""
    user = user_get(username_hint)
    if user is not None and user["sub"] == sub:
        return user
    if not SUB_PATTERN.match(sub or ""):
        return None
    page = cognito.list_users(UserPoolId=USER_POOL_ID, Filter=f'sub = "{sub}"', Limit=1)
    if not page["Users"]:
        return None
    return user_get(page["Users"][0]["Username"])


def user_list():
    """every user of the pool. the list call does not tell the MFA state, so
    each user is asked about, a few at once."""
    username_list = [user_raw["Username"] for user_raw in pool_page_list("list_users", "Users")]
    with ThreadPoolExecutor(max_workers=USER_GET_WORKER_COUNT) as executor:
        user_found_list = list(executor.map(user_get, username_list))
    return [user for user in user_found_list if user is not None]


def user_group_list(username):
    group_raw_list = pool_page_list("admin_list_groups_for_user", "Groups", Username=username)
    return sorted(group_raw["GroupName"] for group_raw in group_raw_list)


def group_list():
    """the groups of the pool: [{name, description}]."""
    return [
        {"name": group_raw["GroupName"], "description": group_raw.get("Description", "")}
        for group_raw in pool_page_list("list_groups", "Groups")
    ]


def group_list_by_username():
    """{user name: [group name]} of the whole pool, read group by group."""
    group_list_dict = {}
    for group in group_list():
        member_list = pool_page_list("list_users_in_group", "Users", GroupName=group["name"])
        for user_raw in member_list:
            group_list_dict.setdefault(user_raw["Username"], []).append(group["name"])
    return {username: sorted(name_list) for username, name_list in group_list_dict.items()}


# ---------------------------------------------------------------------- write


def user_create(username, email, name):
    """a new account. cognito makes a temporary password and emails it with
    the user name (the invitation); the person replaces it at the first
    sign-in. with IS_EMAIL_SENT off nothing is emailed."""
    attribute_list = [
        {"Name": "email", "Value": email},
        # the admin vouches for the address: a reset code can be sent to it
        {"Name": "email_verified", "Value": "true"},
    ]
    if name:
        attribute_list.append({"Name": "name", "Value": name})
    params = {"Username": username, "UserAttributes": attribute_list}
    if IS_EMAIL_SENT:
        params["DesiredDeliveryMediums"] = ["EMAIL"]
    else:
        params["MessageAction"] = "SUPPRESS"
    return user_parse(pool_call("admin_create_user", **params)["User"])


PASSWORD_UNKNOWN_LENGTH = 40
PASSWORD_CLASS_LIST = [string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#$%^&*()-_=+"]


def password_unknown_make():
    """a password nobody is told: long, and with a character of every class a
    password policy can ask for."""
    character_list = [secrets.choice(one) for one in PASSWORD_CLASS_LIST]
    character_list += [secrets.choice("".join(PASSWORD_CLASS_LIST)) for _ in range(PASSWORD_UNKNOWN_LENGTH - len(character_list))]
    secrets.SystemRandom().shuffle(character_list)
    return "".join(character_list)


def user_create_confirmed(username, email, name):
    """an account made for a person another identity provider vouches for
    (pool_trigger.sign_up_external): its address counts as confirmed, no
    message is sent, and its password is one nobody knows, set for good so
    the account is a full one (CONFIRMED): the person signs in through the
    provider, and may choose a password later through "forgot the password"."""
    attribute_list = [{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}]
    if name:
        attribute_list.append({"Name": "name", "Value": name})
    try:
        pool_call("admin_create_user", Username=username, UserAttributes=attribute_list, MessageAction="SUPPRESS")
    except ApiError as error:
        # made a moment ago by a first try of the same sign-in: taken as it is
        if "exists already" not in error.message:
            raise
    pool_call("admin_set_user_password", Username=username, Password=password_unknown_make(), Permanent=True)
    return user_get(username)


def user_confirm(username):
    """a registration confirmed without its link: what the maintenance door
    does for a check of the deployment (the person's click, stood in for).
    as the link does, it leaves the address of the account confirmed too
    (the pool marks it only for a confirmation by the code of the email)."""
    try:
        pool_call("admin_confirm_sign_up", Username=username)
    except ApiError as error:
        # confirmed already (asked twice): its address is still marked below
        if "CONFIRMED" not in error.message:
            raise
    pool_call("admin_update_user_attributes", Username=username, UserAttributes=[{"Name": "email_verified", "Value": "true"}])


def user_group_add(username, group_name):
    pool_call("admin_add_user_to_group", Username=username, GroupName=group_name)


def provider_link(username, provider_name, provider_user_id):
    """an identity of another provider bound to an account of the pool: a
    sign-in through that provider is from now on a sign-in to this account
    (its subject, its groups). an identity bound already is left as it is."""
    try:
        cognito.admin_link_provider_for_user(
            UserPoolId=USER_POOL_ID,
            DestinationUser={"ProviderName": "Cognito", "ProviderAttributeValue": username},
            SourceUser={"ProviderName": provider_name, "ProviderAttributeName": "Cognito_Subject", "ProviderAttributeValue": provider_user_id},
        )
    except ClientError as error:
        message = error.response["Error"].get("Message", "")
        if error.response["Error"]["Code"] == "InvalidParameterException" and "already" in message.lower():
            return
        raise


def user_invitation_resend(username):
    """a new temporary password by email, for an account whose first sign-in
    is still pending (the old one may have expired)."""
    pool_call(
        "admin_create_user",
        Username=username,
        MessageAction="RESEND",
        DesiredDeliveryMediums=["EMAIL"],
    )


def user_password_reset(username):
    """the password stops working and cognito emails a code, with which the
    person sets a new one (ConfirmForgotPassword)."""
    pool_call("admin_reset_user_password", Username=username)


def user_name_set(username, name):
    pool_call(
        "admin_update_user_attributes",
        Username=username,
        UserAttributes=[{"Name": "name", "Value": name}],
    )


def user_group_list_set(username, group_list_desired):
    """the groups of the user become exactly group_list_desired."""
    group_list_current = user_group_list(username)
    for group_name in sorted(set(group_list_desired) - set(group_list_current)):
        pool_call("admin_add_user_to_group", Username=username, GroupName=group_name)
    for group_name in sorted(set(group_list_current) - set(group_list_desired)):
        pool_call("admin_remove_user_from_group", Username=username, GroupName=group_name)


def user_disable(username):
    pool_call("admin_disable_user", Username=username)


def user_enable(username):
    pool_call("admin_enable_user", Username=username)


def user_session_revoke(username):
    """every refresh token of the user ends: no session can be continued.
    an access token already issued is still accepted by a service until it
    expires, which is why disabling also marks the user table."""
    pool_call("admin_user_global_sign_out", Username=username)


def user_mfa_off(username):
    """the authenticator app of the user is no longer asked for."""
    pool_call(
        "admin_set_user_mfa_preference",
        Username=username,
        SoftwareTokenMfaSettings={"Enabled": False, "PreferredMfa": False},
    )


def user_delete(username):
    pool_call("admin_delete_user", Username=username)
