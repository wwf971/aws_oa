# account service api, runs in lambda behind api gateway http api. it answers
# the auth contract of react-doc (package/aws-utils/doc/auth-contract.md, the
# source of truth of the routes and answers): an account admin issues,
# changes and revokes accounts of ONE cognito user pool, and a person without
# an account asks for one. what the service is built of and why:
# ../auth_cognito_impl.md#account-service
#
# START READING HERE: lambda_handler -> request_answer -> the api_* function
# of the route. the details live in the other modules:
#   user_pool.py      the cognito user pool: password state, MFA, groups
#   user_table.py     the user table: user_id, profile, identities
#                     (+ user_identity_util.py, shared with every service)
#   request_table.py  requests for an account
#   service_shared.py settings, answer shape and codes, value checks
#
# routes (answers are {code, data, message}; code 0 = done):
#   for everyone, no token
#     GET  /status                      what this service is, what to sign in with
#     POST /register/request            {email, name, note?} -> {requestId}
#   for a signed-in person (Authorization: Bearer {access token})
#     GET  /me                          {user} (with mfaAccess)
#     POST /me/name/set                 {name} -> {user}
#   for an account admin (in the admin group, MFA turned on)
#     GET  /admin/user/list             {userList}
#     POST /admin/user/create           {userName?, email, name?, groupList?} -> {user}
#     POST /admin/user/update           {userId, name?, groupList?} -> {user}
#     POST /admin/user/disable          {userId} -> {user}
#     POST /admin/user/enable           {userId} -> {user}
#     POST /admin/user/delete           {userId} -> {}
#     POST /admin/user/password/reset   {userId} -> {user}
#     POST /admin/user/session/revoke   {userId} -> {user}
#     POST /admin/user/mfa/reset        {userId} -> {user}
#     POST /admin/user/mfa/require      {userId, isRequired} -> {user}
#     GET  /admin/group/list            {groupList} (isAdminGroup, isDefault)
#     GET  /admin/request/list          {requestList}
#     POST /admin/request/approve       {requestId, userName?, groupList?} -> {user}
#     POST /admin/request/reject        {requestId} -> {}
#
# an account an admin requires MFA of is served by every route under /me and
# /admin only with a session that passed MFA (the rule shared with every
# service: user_identity_util.mfa_refusal_get); GET /me answers it anyway,
# saying in mfaAccess what the services make of the session.
#
# a password never passes through this service: a person gives it to cognito
# directly, and an invitation or a reset code is emailed by cognito.

import time
import traceback

import request_table
import user_pool
import user_table
from service_shared import (
    CLIENT_ID,
    CODE_BAD_REQUEST,
    CODE_NOT_FOUND,
    CODE_NOT_SIGNED_IN,
    CODE_OK,
    CONTRACT_VERSION,
    GROUP_ADMIN,
    GROUP_DEFAULT_LIST,
    IS_EMAIL_SENT,
    IS_REGISTER_REQUEST_OFFERED,
    NAME_LENGTH_MAX,
    NOTE_LENGTH_MAX,
    REASON_ACCOUNT_DISABLED,
    REASON_ADMIN_REQUIRED,
    REASON_MFA_REQUIRED,
    REASON_REGISTER_REQUEST_NOT_OFFERED,
    REASON_SELF_LOCKOUT,
    REGION,
    SERVICE_NAME,
    TABLE_USER,
    USER_POOL_ID,
    ApiError,
    body_parse,
    bool_parse,
    email_parse,
    group_list_parse,
    log_write,
    not_allowed,
    resp,
    text_parse,
    time_now_ms,
    time_text_from_iso,
    time_text_from_ms,
    user_name_parse,
)
from user_identity_util import (
    AUTH_SYSTEM_COGNITO,
    STATUS_ACTIVE,
    STATUS_DISABLED,
    auth_id_build,
    claims_group_list,
    mfa_access_get,
    mfa_refusal_get,
    profile_get,
    user_ensure,
    user_id_find,
)

# origin of a profile row: how the user table came to know the user
ORIGIN_ADMIN = "admin"
ORIGIN_AUTO = "auto"

# how long a passed admin check of a caller is trusted in one execution
# environment. a failed check is never remembered, so turning MFA on works
# at the next request
ADMIN_CHECK_CACHE_SEC = 60

admin_check_time_by_username = {}


# -------------------------------------------------------------------- handler


def lambda_handler(event, context):
    try:
        return resp(CODE_OK, request_answer(event))
    except ApiError as error:
        return resp(error.code, error.data, error.message)
    except Exception:
        # the contract names no code for a failure inside the service: it is
        # answered as http 500 with the code -1, the detail stays in the log
        traceback.print_exc()
        return resp(CODE_BAD_REQUEST, message="the account service failed", http_status=500)


def request_answer(event):
    """who may call a route is decided here, before the route runs."""
    route_key = (event["requestContext"]["http"]["method"], event["rawPath"].rstrip("/"))
    body = body_parse(event)

    if route_key in ROUTE_PUBLIC:
        return ROUTE_PUBLIC[route_key](body)

    if route_key in ROUTE_ME:
        caller = caller_resolve(claims_get(event))
        # GET /me answers a session the MFA rule refuses too (mfaAccess):
        # turning the authenticator app on is what is left to it
        if route_key != ROUTE_KEY_ME:
            mfa_rule_apply(caller)
        return ROUTE_ME[route_key](caller, body)

    if route_key in ROUTE_ADMIN:
        claims = claims_get(event)
        # refused from the token alone: nothing is read or written for a
        # caller who is not an admin
        if GROUP_ADMIN not in claims_group_list(claims):
            raise not_allowed(REASON_ADMIN_REQUIRED, f"this needs the group {GROUP_ADMIN}")
        caller = caller_resolve(claims)
        mfa_rule_apply(caller)
        admin_check(caller)
        return ROUTE_ADMIN[route_key](caller, body)

    raise ApiError(CODE_NOT_FOUND, f"no such route: {route_key[0]} {route_key[1]}")


# --------------------------------------------------------------------- caller


def claims_get(event):
    """the claims of the access token, which api gateway has verified
    (signature, expiry, issued by the pool to an accepted app client)."""
    claims = event["requestContext"].get("authorizer", {}).get("jwt", {}).get("claims")
    if not claims or not claims.get("sub"):
        raise ApiError(CODE_NOT_SIGNED_IN, "not signed in")
    if claims.get("token_use") != "access":
        raise ApiError(CODE_NOT_SIGNED_IN, "the access token is needed, not the id token")
    return claims


def caller_resolve(claims):
    """the user of the request: token subject -> user_id (the user table),
    its profile read for this request. a person the table does not know yet
    (an account made in the aws console) is added, with what the pool says
    about it. a disabled account is refused.
    returns {user_id, username, sub, profile, claims}."""
    username = claims.get("username", "")
    sub = claims["sub"]
    user_id = user_id_find(user_table.dynamodb, TABLE_USER, auth_id_build(AUTH_SYSTEM_COGNITO, sub))
    profile = profile_get(user_table.dynamodb, TABLE_USER, user_id) if user_id else None
    if profile is None:
        # the token of an account that was deleted meanwhile is still valid
        # until it expires: it must not bring the user back
        pool_user = user_pool.user_get(username)
        if pool_user is None or pool_user["sub"] != sub or not pool_user["is_enabled"]:
            raise not_allowed(REASON_ACCOUNT_DISABLED, "the account does not exist any more")
        profile, _ = user_ensure(
            user_table.dynamodb,
            TABLE_USER,
            AUTH_SYSTEM_COGNITO,
            sub,
            username=username,
            email=pool_user["email"],
            name=pool_user["name"],
            origin=ORIGIN_AUTO,
        )
    if profile["status"] != STATUS_ACTIVE:
        raise not_allowed(REASON_ACCOUNT_DISABLED, "the account is disabled")
    return {"user_id": profile["user_id"], "username": username, "sub": sub, "profile": profile, "claims": claims}


def mfa_rule_apply(caller):
    """an account an admin requires MFA of is served only with a session
    that passed MFA, by the rule every service shares: no authenticator app
    on (the profile row) -8 mfaSetupRequired, a session signed in before the
    requirement or before the app was turned on -7 mfaSignInRequired."""
    refusal = mfa_refusal_get(caller["profile"], caller["claims"])
    if refusal is not None:
        code, reason, message = refusal
        raise ApiError(code, message, {"reason": reason})


def admin_check(caller):
    """the caller is an account admin NOW: the pool still has it in the admin
    group (the token may be an hour old), and it has MFA turned on, which
    means every one of its sessions passed the code of its authenticator app."""
    username = caller["username"]
    time_now = time.time()
    time_checked = admin_check_time_by_username.get(username)
    if time_checked is not None and time_now - time_checked < ADMIN_CHECK_CACHE_SEC:
        return
    pool_user = user_pool.user_get(username)
    is_admin = (
        pool_user is not None
        and pool_user["sub"] == caller["sub"]
        and pool_user["is_enabled"]
        and GROUP_ADMIN in user_pool.user_group_list(username)
    )
    if not is_admin:
        raise not_allowed(REASON_ADMIN_REQUIRED, f"this needs the group {GROUP_ADMIN}")
    if not pool_user["is_mfa_enabled"]:
        raise not_allowed(REASON_MFA_REQUIRED, "an account admin must have MFA turned on")
    admin_check_time_by_username[username] = time_now


def admin_check_forget(username):
    """after this service changed what the check reads of a user."""
    admin_check_time_by_username.pop(username, None)


# ----------------------------------------------------------------------- user
# a user record is what the service knows of one user, from both sources:
#   { profile, identity_list }   the user table
#   { pool_user, group_list }    the user pool; pool_user None = the user has
#                                no identity in this pool (any more)


def user_record_get(user_id):
    """the record of a user; -3 when the user table has no such user. the
    profile row is brought in step with the pool on the way (the time its
    authenticator app was turned on), so the other services read it right."""
    profile, identity_list = user_table.user_get(user_id)
    if profile is None:
        raise ApiError(CODE_NOT_FOUND, "no such user")
    pool_user = None
    for identity in identity_list:
        if identity["auth_system_type"] == AUTH_SYSTEM_COGNITO:
            pool_user = user_pool.user_find(identity["user_id_from_auth"], profile["username"])
    group_list = []
    if pool_user is not None:
        profile = user_table.profile_mfa_enabled_sync(profile, pool_user["is_mfa_enabled"])
        group_list = user_pool.user_group_list(pool_user["username"])
    return {
        "profile": profile,
        "identity_list": identity_list,
        "pool_user": pool_user,
        "group_list": group_list,
    }


def user_record_target_get(body):
    """the record of the user an admin route names with userId."""
    return user_record_get(text_parse(body, "userId", 64))


def user_answer_build(record):
    """a user record in the shape of the contract (the user of every route;
    GET /me adds mfaAccess)."""
    profile = record["profile"]
    pool_user = record["pool_user"] or {}
    is_disabled = profile["status"] != STATUS_ACTIVE or not pool_user.get("is_enabled", True)
    is_mfa_required = profile["mfa_required"]
    return {
        "userId": profile["user_id"],
        "userName": pool_user.get("username") or profile["username"],
        "name": profile["name"],
        "email": pool_user.get("email") or profile["email"],
        "status": STATUS_DISABLED if is_disabled else STATUS_ACTIVE,
        "groupList": record["group_list"],
        "isAdmin": GROUP_ADMIN in record["group_list"],
        "isMfaEnabled": pool_user.get("is_mfa_enabled", False),
        "isMfaRequired": is_mfa_required,
        "timeMfaRequired": (
            time_text_from_ms(profile["mfa_required_time"])
            if is_mfa_required and profile["mfa_required_time"] else ""
        ),
        "cognitoStatus": pool_user.get("status", ""),
        "timeCreated": time_text_from_iso(profile["created_at"]),
        "identityList": [
            {
                "authSystemType": identity["auth_system_type"],
                "userIdFromAuth": identity["user_id_from_auth"],
            }
            for identity in record["identity_list"]
        ],
    }


def user_answer(user_id):
    return {"user": user_answer_build(user_record_get(user_id))}


def pool_user_need(record):
    """the identity of the user in the pool, for a route that acts on it."""
    if record["pool_user"] is None:
        raise ApiError(CODE_BAD_REQUEST, "the user has no account in the user pool")
    return record["pool_user"]


def group_list_check(group_list):
    """every named group exists in the pool."""
    name_known_list = [group["name"] for group in user_pool.group_list()]
    name_unknown_list = [name for name in group_list if name not in name_known_list]
    if name_unknown_list:
        raise ApiError(CODE_BAD_REQUEST, f"no such group: {', '.join(name_unknown_list)}")


def self_check(caller, record, text_action):
    """an admin cannot lock itself out."""
    if record["profile"]["user_id"] == caller["user_id"]:
        raise not_allowed(REASON_SELF_LOCKOUT, f"an account admin cannot {text_action}")


def account_create(caller, username, email, name, group_list):
    """a new account: the user in the pool (cognito emails the invitation
    with a temporary password), its groups, its rows in the user table.
    returns the user_id."""
    if group_list is None:
        group_list = GROUP_DEFAULT_LIST
    group_list_check(group_list)
    pool_user = user_pool.user_create(username, email, name)
    user_pool.user_group_list_set(pool_user["username"], group_list)
    profile, _ = user_ensure(
        user_table.dynamodb,
        TABLE_USER,
        AUTH_SYSTEM_COGNITO,
        pool_user["sub"],
        username=pool_user["username"],
        email=email,
        name=name,
        origin=ORIGIN_ADMIN,
    )
    log_write(
        "account create", admin=caller["user_id"], user=profile["user_id"],
        username=pool_user["username"], group_list=group_list,
    )
    return profile["user_id"]


# -------------------------------------------------------- apis: for everyone


def api_status(body):
    return {
        "service": SERVICE_NAME,
        "contractVersion": CONTRACT_VERSION,
        "auth": {
            "kind": "cognito",
            "region": REGION,
            "userPoolId": USER_POOL_ID,
            "clientId": CLIENT_ID,
        },
        "isRegisterRequestOffered": IS_REGISTER_REQUEST_OFFERED,
    }


def api_register_request(body):
    """the one write without a token. the answer is the same for any
    well-formed email: it tells nobody which emails have an account or a
    request (see request_table.request_create)."""
    if not IS_REGISTER_REQUEST_OFFERED:
        raise not_allowed(
            REASON_REGISTER_REQUEST_NOT_OFFERED, "this service takes no requests for an account"
        )
    email = email_parse(body)
    name = text_parse(body, "name", NAME_LENGTH_MAX)
    note = text_parse(body, "note", NOTE_LENGTH_MAX, is_required=False)
    return {"requestId": request_table.request_create(email, name, note or "")}


# ------------------------------------------------- apis: for a signed-in person


def api_me(caller, body):
    """the user, and what the services make of the session that asked
    (mfaAccess). answered also when the MFA rule refuses the session. the
    pool is read again on the way (user_record_get), so an authenticator app
    the person just turned on is recorded: the session that did it began
    before, so it is told to sign in again."""
    record = user_record_get(caller["user_id"])
    user = user_answer_build(record)
    user["mfaAccess"] = mfa_access_get(record["profile"], caller["claims"])
    return {"user": user}


def api_me_name_set(caller, body):
    name = text_parse(body, "name", NAME_LENGTH_MAX)
    user_name_set(user_record_get(caller["user_id"]), name)
    return user_answer(caller["user_id"])


def user_name_set(record, name):
    """the name a person is shown with: kept in the user table, and in the
    pool so the id token carries it."""
    if record["pool_user"] is not None:
        user_pool.user_name_set(record["pool_user"]["username"], name)
    user_table.profile_update(record["profile"]["user_id"], name=name)


# --------------------------------------------------- apis: for an account admin


def api_user_list(caller, body):
    """every account: the users of the pool joined with the user table. a
    pool user the table does not know yet is added, so it has a user_id to be
    managed by; a user of the table without an identity in this pool is
    listed too (cognitoStatus ''). the profile of every pool user is brought
    in step with the pool (the time its authenticator app was turned on)."""
    table_all = user_table.user_all_get()
    group_list_dict = user_pool.group_list_by_username()
    record_list = []
    user_id_listed_list = []
    for pool_user in user_pool.user_list():
        auth_id = auth_id_build(AUTH_SYSTEM_COGNITO, pool_user["sub"])
        user_id = table_all["user_id_by_auth_id"].get(auth_id)
        profile = table_all["profile_by_user_id"].get(user_id)
        identity_list = table_all["identity_list_by_user_id"].get(user_id)
        if profile is None:
            profile, _ = user_ensure(
                user_table.dynamodb,
                TABLE_USER,
                AUTH_SYSTEM_COGNITO,
                pool_user["sub"],
                username=pool_user["username"],
                email=pool_user["email"],
                name=pool_user["name"],
                origin=ORIGIN_AUTO,
            )
            _, identity_list = user_table.user_get(profile["user_id"])
        profile = user_table.profile_mfa_enabled_sync(profile, pool_user["is_mfa_enabled"])
        user_id_listed_list.append(profile["user_id"])
        record_list.append(
            {
                "profile": profile,
                "identity_list": identity_list,
                "pool_user": pool_user,
                "group_list": group_list_dict.get(pool_user["username"], []),
            }
        )
    for user_id, profile in table_all["profile_by_user_id"].items():
        if user_id in user_id_listed_list:
            continue
        record_list.append(
            {
                "profile": profile,
                "identity_list": table_all["identity_list_by_user_id"].get(user_id, []),
                "pool_user": None,
                "group_list": [],
            }
        )
    user_list = [user_answer_build(record) for record in record_list]
    return {"userList": sorted(user_list, key=lambda user: user["userName"].lower())}


def api_user_create(caller, body):
    email = email_parse(body)
    username = user_name_parse(body, value_default=email)
    name = text_parse(body, "name", NAME_LENGTH_MAX, is_required=False) or ""
    return user_answer(account_create(caller, username, email, name, group_list_parse(body)))


def api_user_update(caller, body):
    """groupList replaces the groups of the user."""
    record = user_record_target_get(body)
    name = text_parse(body, "name", NAME_LENGTH_MAX, is_required=False)
    group_list = group_list_parse(body)
    if group_list is not None:
        if GROUP_ADMIN not in group_list:
            self_check(caller, record, f"take the group {GROUP_ADMIN} from itself")
        group_list_check(group_list)
        username = pool_user_need(record)["username"]
        user_pool.user_group_list_set(username, group_list)
        admin_check_forget(username)
    if name:
        user_name_set(record, name)
    user_id = record["profile"]["user_id"]
    log_write("account update", admin=caller["user_id"], user=user_id, name=name, group_list=group_list)
    return user_answer(user_id)


def api_user_disable(caller, body):
    """the person cannot sign in, every session of it is ended, and every
    service of ours refuses it: the user table is marked first, because a
    service reads it for every request while an issued token lasts an hour."""
    record = user_record_target_get(body)
    self_check(caller, record, "disable itself")
    user_id = record["profile"]["user_id"]
    user_table.profile_update(user_id, status=STATUS_DISABLED)
    if record["pool_user"] is not None:
        username = record["pool_user"]["username"]
        user_pool.user_disable(username)
        user_pool.user_session_revoke(username)
        admin_check_forget(username)
    log_write("account disable", admin=caller["user_id"], user=user_id)
    return user_answer(user_id)


def api_user_enable(caller, body):
    record = user_record_target_get(body)
    user_id = record["profile"]["user_id"]
    if record["pool_user"] is not None:
        user_pool.user_enable(record["pool_user"]["username"])
    user_table.profile_update(user_id, status=STATUS_ACTIVE)
    log_write("account enable", admin=caller["user_id"], user=user_id)
    return user_answer(user_id)


def api_user_delete(caller, body):
    """the identity in the pool and the rows of the user table are removed.
    the data other services hold under the user_id stays."""
    record = user_record_target_get(body)
    self_check(caller, record, "delete itself")
    user_id = record["profile"]["user_id"]
    if record["pool_user"] is not None:
        username = record["pool_user"]["username"]
        user_pool.user_session_revoke(username)
        user_pool.user_delete(username)
        admin_check_forget(username)
    user_table.user_delete(user_id)
    log_write("account delete", admin=caller["user_id"], user=user_id)
    return {}


def api_user_password_reset(caller, body):
    """while the first sign-in is pending: a new invitation (a fresh
    temporary password). else: the password stops working and a reset code
    is emailed. both are emails of cognito, so a deployment that sends no
    email refuses."""
    record = user_record_target_get(body)
    pool_user = pool_user_need(record)
    if not IS_EMAIL_SENT:
        raise ApiError(CODE_BAD_REQUEST, "this service sends no email, so it cannot reset a password")
    if pool_user["status"] == user_pool.STATUS_PASSWORD_TEMPORARY:
        user_pool.user_invitation_resend(pool_user["username"])
    else:
        user_pool.user_password_reset(pool_user["username"])
    user_id = record["profile"]["user_id"]
    log_write("account password reset", admin=caller["user_id"], user=user_id)
    return user_answer(user_id)


def api_user_session_revoke(caller, body):
    record = user_record_target_get(body)
    user_pool.user_session_revoke(pool_user_need(record)["username"])
    user_id = record["profile"]["user_id"]
    log_write("account session revoke", admin=caller["user_id"], user=user_id)
    return user_answer(user_id)


def api_user_mfa_reset(caller, body):
    """MFA turned off, for a lost device. the person turns it on again with
    a new device after signing in with the password alone. an account that
    must use MFA stays required: with the time of its app cleared from the
    profile row, the services refuse it (mfaSetupRequired) until it turns an
    app on again."""
    record = user_record_target_get(body)
    username = pool_user_need(record)["username"]
    user_pool.user_mfa_off(username)
    admin_check_forget(username)
    user_id = record["profile"]["user_id"]
    user_table.profile_update(user_id, mfa_enabled_time=0)
    log_write("account mfa reset", admin=caller["user_id"], user=user_id)
    return user_answer(user_id)


def api_user_mfa_require(caller, body):
    """isRequired true: the requirement and the time are written to the
    profile row first (every service refuses a session of before at its next
    request), then every refresh token of the account is ended (as
    session/revoke). requiring an account that is required already records
    the time anew, so every session of it ends again. false: the requirement
    is lifted, no session is ended. an admin may require MFA of itself: its
    own sessions end too, and it signs in again with its code."""
    user_id = text_parse(body, "userId", 64)
    is_required = bool_parse(body, "isRequired")
    record = user_record_get(user_id)
    if is_required:
        user_table.profile_update(user_id, mfa_required=True, mfa_required_time=time_now_ms())
        if record["pool_user"] is not None:
            user_pool.user_session_revoke(record["pool_user"]["username"])
    else:
        user_table.profile_update(user_id, mfa_required=False, mfa_required_time=0)
    log_write("account mfa require", admin=caller["user_id"], user=user_id, is_required=is_required)
    return user_answer(user_id)


def api_group_list(caller, body):
    """isDefault marks the groups a new account gets when the admin names
    none (group_default_list of the service config)."""
    return {
        "groupList": [
            {
                "name": group["name"],
                "description": group["description"],
                "isAdminGroup": group["name"] == GROUP_ADMIN,
                "isDefault": group["name"] in GROUP_DEFAULT_LIST,
            }
            for group in sorted(user_pool.group_list(), key=lambda group: group["name"])
        ]
    }


def request_answer_build(request):
    return {
        "requestId": request["request_id"],
        "email": request["email"],
        "name": request["name"],
        "note": request["note"],
        "timeCreated": time_text_from_ms(request["time_created"]),
    }


def request_target_get(body):
    request = request_table.request_get(text_parse(body, "requestId", 64))
    if request is None:
        raise ApiError(CODE_NOT_FOUND, "no such request")
    return request


def api_request_list(caller, body):
    return {"requestList": [request_answer_build(r) for r in request_table.request_list()]}


def api_request_approve(caller, body):
    """the account is created as by user/create, from the email and the name
    of the request; then the request is gone."""
    request = request_target_get(body)
    username = user_name_parse(body, value_default=request["email"])
    user_id = account_create(caller, username, request["email"], request["name"], group_list_parse(body))
    request_table.request_delete(request)
    return user_answer(user_id)


def api_request_reject(caller, body):
    request = request_target_get(body)
    request_table.request_delete(request)
    log_write("request reject", admin=caller["user_id"], request=request["request_id"])
    return {}


# --------------------------------------------------------------------- routes

ROUTE_PUBLIC = {
    ("GET", "/status"): api_status,
    ("POST", "/register/request"): api_register_request,
}

# the one route the MFA rule does not refuse (it answers mfaAccess instead)
ROUTE_KEY_ME = ("GET", "/me")

ROUTE_ME = {
    ROUTE_KEY_ME: api_me,
    ("POST", "/me/name/set"): api_me_name_set,
}

ROUTE_ADMIN = {
    ("GET", "/admin/user/list"): api_user_list,
    ("POST", "/admin/user/create"): api_user_create,
    ("POST", "/admin/user/update"): api_user_update,
    ("POST", "/admin/user/disable"): api_user_disable,
    ("POST", "/admin/user/enable"): api_user_enable,
    ("POST", "/admin/user/delete"): api_user_delete,
    ("POST", "/admin/user/password/reset"): api_user_password_reset,
    ("POST", "/admin/user/session/revoke"): api_user_session_revoke,
    ("POST", "/admin/user/mfa/reset"): api_user_mfa_reset,
    ("POST", "/admin/user/mfa/require"): api_user_mfa_require,
    ("GET", "/admin/group/list"): api_group_list,
    ("GET", "/admin/request/list"): api_request_list,
    ("POST", "/admin/request/approve"): api_request_approve,
    ("POST", "/admin/request/reject"): api_request_reject,
}
