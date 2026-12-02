# check of the DEPLOYED auth backend, the way a doc page uses it: over https,
# with nothing but what a person holds (a password, tokens). run it after
# ensure_architect.py:
#
#   python check_deploy.py
#
#   -> the account api of config_gen.yaml (auth_provider.accountApiUrl):
#        /status answers, with CORS for any origin; a preflight is allowed
#        what api gateway answers by itself: no token (401), no such route
#        (404), over the rate limit (429)
#   -> a TEMPORARY user of the real pool, made for this run:
#        created with MessageAction SUPPRESS (no message is sent) and an
#        @example.com address, in no group, named {name_prefix}-temp-{time}
#        -> signs in through the doc client over the public json api of
#           cognito (no aws credentials): the temporary password is replaced
#        -> GET /me with its access token answers the user
#        -> an admin route refuses it; its id token is refused
#   -> a TEMPORARY account admin, made the same way in the group account-admin:
#      an account that must use MFA, through the deployed api (what only the
#      deployed stack shows: how api gateway passes auth_time to the lambda)
#        -> turns its authenticator app on, signs in again with its code
#        -> requires MFA of itself: its session of before is refused (-7
#           mfaSignInRequired), a session begun with its code is served
#        -> lifts the requirement
#   -> registering, when the deployment offers it (GET /status signUp): a
#      TEMPORARY account registers itself, as a page does it, with an address of
#      the mailbox simulator of aws (success+…@simulator.amazonses.com: the
#      confirmation email is taken and read by nobody)
#        -> an address the sign-up policy does not let in is refused by the
#           pool trigger, before anything is made
#        -> the registration is not usable before its address is confirmed
#        -> the email the trigger writes is a link to a page the deployment lists
#        -> confirmed at the maintenance door of the function (what stands in
#           for the click on the link), it signs in, and has the roles of the
#           policy and its rows of the user table
#      the sign-up policy must let that address in: in the mode allowList, the
#      list names "@simulator.amazonses.com"
#   -> ALWAYS, also when a check failed: each temporary user removes itself
#      (DeleteUser with its own token) and its rows of the user table are
#      deleted
#
# the configured users of the pool are never touched: not their password, not
# their MFA, not their groups. if the temporary user cannot be removed (its
# sign-in failed, so it has no token, and the deploying iam user may not
# delete users), the script says so; `python test.py --clean` removes it
# later.
#
# every answer of the service itself must be the one answer format
# {code, message, data}; the bodies api gateway makes are checked to be what
# auth_cognito_impl.md#answers lists.

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_utils import (
    AUTH_SYSTEM_COGNITO,
    TestFail,
    auth_id_build,
    aws_client_make,
    check,
    check_count,
    denied_report,
    maintain_invoke,
    password_make,
    signup_decide,
    step,
    step_try,
    timestamp_resource_make,
    user_id_find,
)
from ensure_cognito import cognito_client_make, config_gen_load, config_load
from test import (
    ENVELOPE_KEY_LIST,
    CognitoRefusal,
    cognito_public_call,
    mfa_turn_on,
    pool_user_get,
    pool_user_make,
    second_after_wait,
    session_start,
    session_start_mfa,
    user_rows_delete,
)

ORIGIN = "https://page.example.com"

# the rate limit of POST /register/request is a few requests per second. api
# gateway enforces a limit on a best-effort basis: of a short burst most
# requests still get through. so the check sends rounds of requests, several
# at once, until one is throttled
THROTTLE_REQUEST_COUNT = 40
THROTTLE_WORKER_COUNT = 8
THROTTLE_ROUND_COUNT = 4

# how long the user list of the pool is given to follow a deletion
LIST_SETTLE_SEC = 60

# the mailbox simulator of aws takes a message for this address and delivers it to nobody:
# what a check registers with, so no person is sent a confirmation email, and no address
# that bounces is written to
SIGN_UP_ADDRESS = "success+{label}@simulator.amazonses.com"
WAY_PASSWORD = "password"


def deploy_check():
    config = config_load()
    config_gen = config_gen_load()
    auth_provider = config_gen.get("auth_provider", {})
    url = auth_provider.get("accountApiUrl")
    if url is None:
        raise SystemExit(
            "accountApiUrl not found in config_gen.yaml: the account service is not "
            "deployed, run ensure_architect.py first"
        )
    api_check(url, auth_provider)
    api_gateway_answer_check(url)
    sign_in_check(config, config_gen, url, auth_provider)
    mfa_require_check(config, config_gen, url, auth_provider)
    sign_up_check(config, config_gen, url, auth_provider)

    if denied_report():
        print(f"\ncheck INCOMPLETE: {check_count()} checks passed, see above for what was denied")
        raise SystemExit(2)
    print(f"\nall {check_count()} checks passed")


# --------------------------------------------------------------------- checks


def api_check(url, auth_provider):
    step(f"the account service answers over https: {url}")
    status, header_dict, answer = http_call("GET", f"{url}/status", origin=ORIGIN)
    check(status == 200 and answer.get("code") == 0, f"GET /status answers: {status} {answer}")
    check(envelope_is(answer), "in the one answer format {code, message, data}")
    check(
        answer["data"]["service"] == "react-doc-account" and answer["data"]["contractVersion"] == 1,
        "it is the account service, contract version 1",
    )
    auth = dict(answer["data"]["auth"])
    federated = auth.pop("federated", None)
    check(
        auth == {"kind": "cognito", "region": auth_provider["region"],
                 "userPoolId": auth_provider["userPoolId"], "clientId": auth_provider["clientId"]},
        "it names the pool and the doc client of config_gen.yaml",
    )
    check(
        federated == auth_provider.get("federated"),
        "and the identity providers a person may sign in through, as config_gen.yaml has them"
        + (f": {', '.join(one['id'] for one in federated['providerList'])}" if federated else " (none)"),
    )
    sign_up = answer["data"]["signUp"]
    check(
        sign_up["mode"] in ("closed", "allowList", "open") and isinstance(sign_up["wayList"], list) and isinstance(sign_up["isRequestOffered"], bool),
        f"it says whether and how a person registers: mode {sign_up['mode']}, ways {', '.join(sign_up['wayList']) or 'none'}",
    )
    check(header_dict.get("access-control-allow-origin") == "*", "the answer allows any origin (CORS)")
    status, header_dict, _ = http_call(
        "OPTIONS", f"{url}/me", origin=ORIGIN,
        header_dict={"Access-Control-Request-Method": "GET",
                     "Access-Control-Request-Headers": "authorization,content-type"},
    )
    check(
        status in (200, 204)
        and header_dict.get("access-control-allow-origin") == "*"
        and "authorization" in header_dict.get("access-control-allow-headers", "").lower(),
        f"a preflight of /me is allowed, with the authorization header: http {status}",
    )
    status, _, answer = http_call(
        "POST", f"{url}/register/request", origin=ORIGIN, body={"email": "not-an-email", "name": "x"}
    )
    check(
        status == 400 and answer.get("code") == -1 and envelope_is(answer),
        f"a malformed request for an account is refused in the format (-1), nothing is recorded: {answer}",
    )


def api_gateway_answer_check(url):
    """the answers api gateway makes before the code of the service runs.
    they are not in the answer format: a client maps them by http status."""
    step("what api gateway answers by itself")
    status, header_dict, answer = http_call("GET", f"{url}/me", origin=ORIGIN)
    check(status == 401 and answer == {"message": "Unauthorized"}, f"/me without a token: http 401 {answer}")
    check(header_dict.get("access-control-allow-origin") == "*", "the 401 carries the CORS header too")
    status, _, answer = http_call("GET", f"{url}/me", token="not.a.token")
    check(status == 401 and "code" not in answer, f"/me with a token that is none: http 401 {answer}")
    status, _, answer = http_call("GET", f"{url}/admin/user/list")
    check(status == 401, "/admin/user/list without a token: http 401")
    status, _, answer = http_call("GET", f"{url}/no/such/route")
    check(status == 404 and answer == {"message": "Not Found"}, f"a path no route matches: http 404 {answer}")

    # over the rate limit of the one write without a token. the body is
    # malformed on purpose, so a request that gets through records nothing
    def request_send(_):
        status, _, answer = http_call(
            "POST", f"{url}/register/request", body={"email": "not-an-email", "name": "x"}
        )
        return status, answer

    result_list = []
    for _ in range(THROTTLE_ROUND_COUNT):
        with ThreadPoolExecutor(max_workers=THROTTLE_WORKER_COUNT) as executor:
            result_list.extend(executor.map(request_send, range(THROTTLE_REQUEST_COUNT)))
        if any(status == 429 for status, _ in result_list):
            break
    status_list = [status for status, _ in result_list]
    answer_throttle_list = [answer for status, answer in result_list if status == 429]
    check(
        bool(answer_throttle_list)
        and all(answer == {"message": "Too Many Requests"} for answer in answer_throttle_list),
        f"requests for an account sent {THROTTLE_WORKER_COUNT} at once run into the rate limit: "
        f"http 429 {{'message': 'Too Many Requests'}} for {len(answer_throttle_list)} of {len(status_list)}",
    )
    check(
        set(status_list) <= {400, 429},
        "every one of them was either refused as malformed (400) or throttled (429)",
    )


def sign_in_check(config, config_gen, url, auth_provider):
    step("a temporary user of the real pool signs in through the doc client")
    cognito = cognito_client_make(config)
    dynamodb = aws_client_make(config, "dynamodb")
    table_name = config_gen["user_table"]["table_name"]
    ctx = {
        "region": auth_provider["region"],
        "client_id": auth_provider["clientId"],
        "cognito": cognito,
        "pool_id": auth_provider["userPoolId"],
    }
    username = f"{config['name_prefix']}-temp-{timestamp_resource_make()}"
    user = None
    try:
        user = pool_user_make(ctx, username, [])
        check(
            pool_user_get(ctx, username)["status"] == "FORCE_CHANGE_PASSWORD",
            f"the temporary user starts as an issued account: {username}",
        )
        session_start(ctx, user)
        check("AccessToken" in user.get("token", {}), "it gets tokens (the temporary password replaced)")
        token = user["token"]["AccessToken"]
        status, _, answer = http_call("GET", f"{url}/me", token=token, origin=ORIGIN)
        check(
            status == 200 and answer.get("code") == 0 and envelope_is(answer),
            f"GET /me with its access token answers: {status} {answer}",
        )
        me = answer["data"]["user"]
        check(
            me["userName"] == username and me["email"] == user["email"] and me["status"] == "active"
            and me["isAdmin"] is False and me["groupList"] == []
            and me["identityList"] == [{"authSystemType": "cognito", "userIdFromAuth": user["sub"], "via": ""}],
            "the answer is the user: its name, email, no groups, its cognito subject",
        )
        check(
            me["isMfaRequired"] is False and me["timeMfaRequired"] == "" and me["mfaAccess"] == "ok",
            "MFA is not required of it, and its session is served (mfaAccess ok)",
        )
        status, _, answer = http_call("GET", f"{url}/admin/user/list", token=token)
        check(
            status == 403 and answer.get("code") == -8 and answer["data"] == {"reason": "adminRequired"}
            and envelope_is(answer),
            f"an admin route refuses it: http 403, -8 adminRequired: {answer}",
        )
        status, _, answer = http_call("GET", f"{url}/admin/no/such/route", token=token)
        check(
            status == 404 and answer.get("code") == -3 and envelope_is(answer),
            f"an unknown route under /admin is answered by the service, in the format (-3): {answer}",
        )
        status, _, answer = http_call("GET", f"{url}/me", token=user["token"]["IdToken"])
        check(
            status == 401 and answer.get("code") == -7 and envelope_is(answer),
            f"its id token is not accepted for /me: http 401, -7: {answer}",
        )
    finally:
        step("remove the temporary user and its rows")
        if user is not None:
            temp_user_remove(ctx, dynamodb, table_name, user)
            check(pool_user_get(ctx, username) is None, "the temporary user is gone from the pool")
            auth_id = auth_id_build(AUTH_SYSTEM_COGNITO, user["sub"])
            check(user_id_find(dynamodb, table_name, auth_id) is None, "and from the user table")
            check(
                not temp_user_is_listed_wait(ctx, username),
                "and from the list of users of the pool",
            )


def sign_up_check(config, config_gen, url, auth_provider):
    """registering, through the deployed pool, its trigger and the api: what
    only the deployed stack shows (the trigger attached to the pool, the pool
    taking registrations, the shared config read by the function)."""
    step("registering: a person makes an account by itself")
    cognito = cognito_client_make(config)
    dynamodb = aws_client_make(config, "dynamodb")
    lambda_client = aws_client_make(config, "lambda")
    table_name = config_gen["user_table"]["table_name"]
    function_name = config_gen["account_service"]["lambda_function"]
    region, client_id = auth_provider["region"], auth_provider["clientId"]
    ctx = {"region": region, "client_id": client_id, "cognito": cognito, "pool_id": auth_provider["userPoolId"]}
    _status, _headers, answer = http_call("GET", f"{url}/status")
    sign_up = answer["data"]["signUp"]
    is_done, policy_answer = step_try(
        "the sign-up policy read at the maintenance door of the function (registering is not checked)",
        maintain_invoke, lambda_client, function_name, "", "GET", "/maintain/signup/policy",
    )
    if not is_done:
        return
    check(policy_answer.get("code") == 0, f"the function says its sign-up policy at the maintenance door: {policy_answer.get('message', 'ok')}")
    policy = policy_answer["data"]["policy"]
    check(policy["mode"] == sign_up["mode"], f"the mode GET /status says is the one of the policy ({policy['mode']})")

    def sign_up_call(username, email, password):
        return cognito_public_call(region, "SignUp", {
            "ClientId": client_id, "Username": username, "Password": password,
            "UserAttributes": [{"Name": "email", "Value": email}],
            "ClientMetadata": {"returnUrl": "https://elsewhere.example.net/"},
        })

    def refusal_get(username, email):
        try:
            sign_up_call(username, email, password_make())
        except CognitoRefusal as error:
            return error.error_type, str(error)
        return None, ""

    label = timestamp_resource_make().replace("_", "-")
    email = SIGN_UP_ADDRESS.format(label=label)
    if WAY_PASSWORD not in sign_up["wayList"]:
        error_type, text = refusal_get(email, email)
        check(error_type is not None, f"registering by a password is not offered, and the pool refuses a registration: {text}")
        check(pool_user_get(ctx, email) is None, "nothing is made of it")
        return
    error_type, text = refusal_get(f"not-the-address-{label}", email)
    check(
        error_type == "UserLambdaValidationException" and "signUpRefused:userNameNotEmail" in text,
        "a registration whose user name is not its address is refused by the pool trigger",
    )
    if policy["mode"] == "allowList":
        stranger = f"stranger-{label}@example.net"
        error_type, text = refusal_get(stranger, stranger)
        check(
            error_type == "UserLambdaValidationException" and "signUpRefused:notListed" in text,
            f"an address that is not on the allow list is refused by the pool trigger: {text}",
        )
        check(pool_user_get(ctx, stranger) is None, "nothing is made of it, and no email is sent")
    reason = signup_decide(policy, email, WAY_PASSWORD)
    if reason is not None:
        print(f"  the sign-up policy does not let the address of a check in ({reason}): a registration is not walked through.")
        print('  in the mode allowList, name "@simulator.amazonses.com" on the list (the mailbox simulator of aws: nobody reads its mail)')
        return

    user = {"username": email, "email": email, "password": password_make(), "sub": ""}
    try:
        answer = sign_up_call(email, email, user["password"])
        user["sub"] = answer["UserSub"]
        check(
            answer["UserConfirmed"] is False and answer["CodeDeliveryDetails"]["DeliveryMedium"] == "EMAIL",
            f"an address the policy lets in registers; its confirmation email is sent ({email})",
        )
        check(pool_user_get(ctx, email)["status"] == "UNCONFIRMED", "the registration waits for its address to be confirmed")
        check(user_id_find(dynamodb, table_name, auth_id_build(AUTH_SYSTEM_COGNITO, user["sub"])) is None, "it is no user yet")
        try:
            session_start(ctx, user)
            error_type = None
        except CognitoRefusal as error:
            error_type = error.error_type
        check(error_type == "UserNotConfirmedException", "and cannot sign in: the pool says it is not confirmed")
        check(refusal_get(email, email)[0] == "UsernameExistsException", "the same address again: the pool says the user name is taken")
        # the email the trigger writes, asked of the function as the pool asks it
        return_url_list = config["account_service"].get("signup", {}).get("return_url_list") or []
        event = {
            "triggerSource": "CustomMessage_SignUp", "userName": email, "callerContext": {"clientId": client_id},
            "request": {"userAttributes": {"email": email}, "codeParameter": "{####}", "clientMetadata": {"returnUrl": "https://elsewhere.example.net/"}},
            "response": {},
        }
        answered = json.loads(lambda_client.invoke(FunctionName=function_name, Payload=json.dumps(event).encode())["Payload"].read())
        message = answered.get("response", {}).get("emailMessage", "")
        if return_url_list:
            check(
                f'href="{return_url_list[0]}?auth=cognito.confirm&client={client_id}&user=' in message and "{####}" in message
                and "elsewhere.example.net" not in message,
                f"the confirmation email is a link to a page the deployment lists ({return_url_list[0]}), never to one a page made up",
            )
        else:
            check(message == "", "no page is listed to lead back to: the confirmation email is the one of the pool, with its code")
        answer = maintain_invoke(lambda_client, function_name, "", "POST", "/maintain/signup/confirm", {"userName": email})
        check(answer.get("code") == 0, f"the address is confirmed at the maintenance door, which stands in for the click on the link: {answer.get('message', 'ok')}")
        session_start(ctx, user)
        check("AccessToken" in user.get("token", {}), "confirmed, it signs in with the password it chose")
        status, _headers, answer = http_call("GET", f"{url}/me", token=user["token"]["AccessToken"])
        me = answer["data"]["user"]
        check(
            status == 200 and me["userName"] == email and me["email"] == email and me["status"] == "active" and me["cognitoStatus"] == "CONFIRMED",
            "GET /me answers the account: its user name is its address",
        )
        check(
            me["groupList"] == sorted(policy["roleList"]),
            f"it holds the roles the policy gives an account that registered ({', '.join(policy['roleList']) or 'none'}), and its first token says them",
        )
        check(
            me["identityList"] == [{"authSystemType": "cognito", "userIdFromAuth": user["sub"], "via": ""}] and me["isSessionFederated"] is False,
            "one identity so far; its session was signed in by the pool itself",
        )
    finally:
        step("remove the registered account and its rows")
        if pool_user_get(ctx, email) is not None:
            temp_user_remove(ctx, dynamodb, table_name, user)
            check(pool_user_get(ctx, email) is None, "the registered account is gone from the pool")
        if user["sub"]:
            check(user_id_find(dynamodb, table_name, auth_id_build(AUTH_SYSTEM_COGNITO, user["sub"])) is None, "and from the user table")


def mfa_require_check(config, config_gen, url, auth_provider):
    """an account that must use MFA, through the deployed api. the rule
    reads auth_time of the token as api gateway hands it to the lambda, which
    only the deployed stack shows: a temporary account admin requires MFA of
    itself, and a session it begins with its code must be served."""
    step("an account that must use MFA: a temporary account admin requires it of itself")
    cognito = cognito_client_make(config)
    dynamodb = aws_client_make(config, "dynamodb")
    table_name = config_gen["user_table"]["table_name"]
    ctx = {
        "region": auth_provider["region"],
        "client_id": auth_provider["clientId"],
        "cognito": cognito,
        "pool_id": auth_provider["userPoolId"],
    }
    username = f"{config['name_prefix']}-temp-{timestamp_resource_make()}"
    user = None
    try:
        user = pool_user_make(ctx, username, [config["account_service"]["cognito"]["group_admin"]])
        session_start(ctx, user)
        mfa_turn_on(ctx, user)
        status, _, answer = http_call("GET", f"{url}/me", token=user["token"]["AccessToken"])
        me = answer.get("data", {}).get("user", {})
        check(
            status == 200 and me.get("isMfaEnabled") is True and me.get("isMfaRequired") is False
            and me.get("mfaAccess") == "ok",
            f"its GET /me: the app on, MFA not required: {status} {answer.get('message', '')}",
        )
        check("AuthenticationResult" in session_start_mfa(ctx, user), "it signs in again, with its code")
        token_before = user["token"]["AccessToken"]
        body = {"userId": me["userId"], "isRequired": True}
        status, _, answer = http_call("POST", f"{url}/admin/user/mfa/require", token=token_before, body=body)
        check(
            status == 200 and answer.get("code") == 0 and answer["data"]["user"]["isMfaRequired"] is True,
            f"it requires MFA of itself: {status} {answer.get('message', '')}",
        )
        time_required_ms = int(time.time() * 1000)
        status, _, answer = http_call("GET", f"{url}/admin/group/list", token=token_before)
        check(
            status == 401 and answer.get("code") == -7 and answer.get("data") == {"reason": "mfaSignInRequired"}
            and envelope_is(answer),
            f"its session of before is refused at its next request: http 401, -7 mfaSignInRequired: {answer}",
        )
        status, _, answer = http_call("GET", f"{url}/me", token=token_before)
        check(
            status == 200 and answer["data"]["user"]["mfaAccess"] == "signInRequired",
            "GET /me answers that session: mfaAccess signInRequired",
        )
        second_after_wait(time_required_ms)
        check("AuthenticationResult" in session_start_mfa(ctx, user), "it signs in again, with its code")
        token = user["token"]["AccessToken"]
        status, _, answer = http_call("GET", f"{url}/me", token=token)
        check(
            status == 200 and answer["data"]["user"]["mfaAccess"] == "ok",
            f"GET /me of that session: mfaAccess ok (auth_time, as api gateway passes it, is read): {answer}",
        )
        status, _, answer = http_call("GET", f"{url}/admin/group/list", token=token)
        check(status == 200 and answer.get("code") == 0, "and an admin route serves it")
        body = {"userId": me["userId"], "isRequired": False}
        status, _, answer = http_call("POST", f"{url}/admin/user/mfa/require", token=token, body=body)
        check(
            status == 200 and answer["data"]["user"]["isMfaRequired"] is False,
            f"it lifts the requirement: {status} {answer.get('message', '')}",
        )
    finally:
        step("remove the temporary account admin and its rows")
        if user is not None:
            temp_user_remove(ctx, dynamodb, table_name, user)
            check(pool_user_get(ctx, username) is None, "the temporary account admin is gone from the pool")
            auth_id = auth_id_build(AUTH_SYSTEM_COGNITO, user["sub"])
            check(user_id_find(dynamodb, table_name, auth_id) is None, "and from the user table")


# -------------------------------------------------------------------- helpers


def temp_user_remove(ctx, dynamodb, table_name, user):
    """the temporary user removes itself with its own token (the public api
    of cognito); without a token an admin delete is tried. then its rows of
    the user table are deleted."""
    token = user.get("token", {}).get("AccessToken")
    is_removed = False
    if token:
        try:
            cognito_public_call(ctx["region"], "DeleteUser", {"AccessToken": token})
            is_removed = True
            print(f"temporary user removed itself: {user['username']}")
        except CognitoRefusal as error:
            print(f"temporary user could not remove itself: {error}")
    if not is_removed:
        step_try(
            f"temporary user {user['username']} deleted from the user pool (it is left "
            "there: remove it with test.py --clean once the permission is there)",
            ctx["cognito"].admin_delete_user, UserPoolId=ctx["pool_id"], Username=user["username"],
        )
    user_rows_delete(dynamodb, table_name, user["sub"])


def temp_user_is_listed_wait(ctx, username):
    """whether the list of users of the pool still has the user. the list
    follows a deletion with a short delay, so an entry is waited out. other
    throwaway accounts the pool may hold (test_user.py) are not looked at."""
    time_end = time.time() + LIST_SETTLE_SEC
    while True:
        user_raw_list = ctx["cognito"].list_users(
            UserPoolId=ctx["pool_id"], Filter=f'username = "{username}"'
        )["Users"]
        if not user_raw_list or time.time() > time_end:
            return bool(user_raw_list)
        time.sleep(3)


def envelope_is(answer):
    """an answer of the service itself: the keys code, message, data and no
    other, code an integer."""
    return (
        isinstance(answer, dict)
        and all(key in ENVELOPE_KEY_LIST for key in answer)
        and type(answer.get("code")) is int
    )


def http_call(method, url, token=None, origin=None, header_dict=None, body=None):
    """one https request as a browser page sends it. returns
    (http status, headers in lower case, json body or {})."""
    header_all = dict(header_dict or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        header_all["Content-Type"] = "application/json"
    if token is not None:
        header_all["Authorization"] = f"Bearer {token}"
    if origin is not None:
        header_all["Origin"] = origin
    request = Request(url, data=data, method=method, headers=header_all)
    try:
        with urlopen(request, timeout=30) as response:
            status, header_list, raw = response.status, response.getheaders(), response.read()
    except HTTPError as error:
        status, header_list, raw = error.code, error.headers.items(), error.read()
    try:
        answer = json.loads(raw) if raw else {}
    except ValueError:
        answer = {}
    return status, {key.lower(): value for key, value in header_list}, answer


if __name__ == "__main__":
    try:
        deploy_check()
    except TestFail as error:
        denied_report()
        raise SystemExit(f"\ncheck FAILED: {error}")
