# the check of a DEPLOYED service of react-doc's remote backend, as far as it
# is the same for every such service: what its api answers without an
# account, the access rule walked with real sessions of a throwaway account,
# that account made ready for a look at the portal, and what the service still
# holds of accounts that are gone. the check_deploy.py of a sub-project adds
# what its service does (the work), and how what an account holds is removed.
#
#   ctx = check_context_make(config, api_endpoint, access, cognito_gen)
#   check_https(ctx, service_name, route_write)     reads only
#   check_access_flow(ctx, work, data_remove)       the access rules (a role served as it is, a
#                                                   role served with MFA only), then work(page)
#                                                   as an account that is served
#   account_print(ctx)                              a throwaway account made ready, printed
#   account_remove_named(ctx, args, data_remove)    that account removed
#   orphan_check(ctx, table_name, bucket_name_list, is_remove)
#   check_main(...)                                 the command line of check_deploy.py
#
# a throwaway account is named {name_prefix of _0_auth_cognito}-temp-{time},
# has an @example.com address, and no message is sent for it; the configured
# users of the pool are never touched. `python3 test.py --clean` of
# _0_auth_cognito removes every one that is left.
#
# for scripts only, and not exported by the package:
#
#   from aws_utils.service_check_util import check_context_make, ...

import argparse
import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import yaml

from aws_utils import (
    CLIENT_INSTANCE_CORS_HEADER,
    TestFail,
    aws_client_make,
    check,
    check_count,
    cognito_public_call,
    denied_report,
    mfa_turn_on,
    pool_user_get,
    pool_user_make,
    session_refresh,
    session_start,
    session_start_mfa,
    step,
    step_try,
    timestamp_resource_make,
    totp_code_fresh,
    user_rows_delete,
)

ORIGIN_PAGE = "https://page.example.com"
ACTION_WAIT_SEC = 600
from aws_utils.service_architect_util import access_text, service_access_build, shared_access_get  # noqa: E402

DIR_COGNITO = Path(__file__).resolve().parent.parent / "_0_auth_cognito"
PART_COMMON_LIST = ["all", "https", "flow", "account", "account-remove", "orphan"]


def http_call(method, url, token=None, body=None, header_dict=None, data=None):
    """one request -> (http status, the headers, the body as json or None).
    data: bytes sent as they are (an upload to a signed url)."""
    header_dict = dict(header_dict or {})
    if token:
        header_dict["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        header_dict["Content-Type"] = "application/json"
    request = Request(url, data=data, method=method, headers=header_dict)
    try:
        with urlopen(request, timeout=120) as response:
            status, headers, raw = response.status, response.headers, response.read()
    except HTTPError as error:
        status, headers, raw = error.code, error.headers, error.read()
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = None
    return status, headers, payload


def check_context_make(config, api_endpoint, access, cognito_gen):
    """what a check needs: the api, the access rules the service must hold
    ({ use: [rule], system: [rule] }: those of the shared config when the
    deployment has one, else those of the sub-project's own config), the user
    pool and its account service, the user table, and the name prefix of
    throwaway accounts.
    role_mfa: the first role of use whose rule asks MFA; role_plain: the
    first whose rule asks none ('' when the rules have no such role)."""
    if not api_endpoint:
        raise SystemExit("config_gen.yaml has no api endpoint: run ensure_architect.py first")
    auth_provider = cognito_gen.get("auth_provider") or {}
    prefix_auth = ""
    for name in ("config.yaml", "config.0.yaml"):
        if (DIR_COGNITO / name).exists():
            with open(DIR_COGNITO / name) as f:
                prefix_auth = (yaml.safe_load(f) or {}).get("name_prefix", prefix_auth)
    return {
        "config": config,
        "api": api_endpoint,
        "access": access,
        "role_mfa": next((rule["role"] for rule in access["use"] if rule["isMfaRequired"]), ""),
        "role_plain": next((rule["role"] for rule in access["use"] if not rule["isMfaRequired"]), ""),
        "account_api": auth_provider.get("accountApiUrl") or "",
        "region": auth_provider["region"],
        "client_id": auth_provider["clientId"],
        "pool_id": auth_provider["userPoolId"],
        "cognito": aws_client_make(config, "cognito-idp"),
        "dynamodb": aws_client_make(config, "dynamodb"),
        "table_user": cognito_gen["user_table"]["table_name"],
        "prefix": f"{prefix_auth}-temp-",
    }


def access_expected_get(config, access_config, service_key):
    """the access rules a deployed service must hold: those the shared config
    holds for it now, else those of the config of its sub-project."""
    return shared_access_get(config, service_key) or service_access_build(access_config)


# ---------------------------------------------------------------------- https


def check_https(ctx, service_name, route_write, route_account="/overview"):
    step("https: what the api answers without an account")
    status, headers, payload = http_call("GET", f"{ctx['api']}/status", header_dict={"Origin": ORIGIN_PAGE})
    check(status == 200 and payload["code"] == 0 and set(payload) <= {"code", "message", "data"}, "GET /status: 200, in the response format")
    data = payload["data"]
    check(data["service"] == service_name, "it says the service")
    check(data["access"] == ctx["access"], f"and its access rules, as the deployment says them ({access_text(ctx['access'])})")
    check(data["auth"]["userPoolId"] == ctx["pool_id"] and ctx["client_id"] in data["auth"]["clientIdList"], "and the user pool and app clients of _0_auth_cognito")
    check(headers.get("access-control-allow-origin") == "*" and not headers.get("set-cookie"), "a page of another origin may read it; no cookie")
    status, headers, _payload = http_call(
        "OPTIONS", f"{ctx['api']}{route_write}",
        header_dict={"Origin": ORIGIN_PAGE, "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": f"authorization,content-type,{CLIENT_INSTANCE_CORS_HEADER}"},
    )
    allowed = (headers.get("access-control-allow-headers") or "").lower()
    check(status in (200, 204) and all(name in allowed for name in ("authorization", "content-type", CLIENT_INSTANCE_CORS_HEADER)), "the cors preflight of a write is answered without a token")
    status, _headers, _payload = http_call("GET", f"{ctx['api']}{route_account}")
    check(status == 401, "no token: http 401 (answered by api gateway)")
    status, _headers, _payload = http_call("GET", f"{ctx['api']}{route_account}", token="not-a-token")
    check(status == 401, "a token that is none: http 401")
    return data


# ----------------------------------------------------------------------- flow


class ServicePage:
    """the requests of the throwaway account, as a page sends them."""

    def __init__(self, ctx, user):
        self.ctx = ctx
        self.user = user

    def call(self, method, path, args=None):
        url = f"{self.ctx['api']}{path}"
        if method == "GET" and args:
            url += "?" + "&".join(f"{key}={quote(str(value), safe='')}" for key, value in args.items())
        _status, _headers, payload = http_call(
            method, url, token=self.user["token"]["AccessToken"], body=args if method == "POST" else None
        )
        if not isinstance(payload, dict) or "code" not in payload:
            raise TestFail(f"{method} {path} was not answered in the response format: {payload}")
        return payload

    def data(self, method, path, args=None):
        answer = self.call(method, path, args)
        if answer["code"] != 0:
            raise TestFail(f"{method} {path} answered {answer['code']}: {answer.get('message')}")
        return answer["data"]

    def action_wait(self, action):
        """asks for an action until it has ended."""
        time_end = time.time() + ACTION_WAIT_SEC
        while action["status"] in ("queued", "running"):
            if time.time() > time_end:
                raise TestFail(f"the action {action['kind']} did not end within {ACTION_WAIT_SEC} sec")
            time.sleep(2)
            action = self.data("GET", "/action/get", {"actionId": action["actionId"]})["action"]
        for line in action["logList"]:
            print(f"      {line['time']}  {line['text']}")
        return action

    def overview_settled_get(self):
        """the overview once no action is open any more."""
        overview = self.data("GET", "/overview")
        time_end = time.time() + ACTION_WAIT_SEC
        while overview["actionOpenCount"] and time.time() < time_end:
            time.sleep(3)
            overview = self.data("GET", "/overview")
        return overview


def account_make(ctx, group_list):
    user = pool_user_make(ctx, f"{ctx['prefix']}{timestamp_resource_make()}", group_list)
    print(f"  throwaway account: {user['username']}")
    return user


def account_me_read(ctx, user):
    """GET /me of the account service: it reads the account in the pool, and
    keeps in the user table whether its authenticator app is on, which is
    where every service knows it from."""
    status, _headers, payload = http_call("GET", f"{ctx['account_api']}/me", token=user["token"]["AccessToken"])
    if status != 200 or payload["code"] != 0:
        raise TestFail(f"GET /me of the account service: {status} {payload}")
    return payload["data"]["user"]


def account_ready_make(ctx):
    """an account in a role of the service (the one whose rule asks MFA,
    where the rules have one), its password set, its app on, signed in with a
    session that passed MFA."""
    user = account_make(ctx, [ctx["role_mfa"] or ctx["role_plain"]])
    session_start(ctx, user)
    mfa_turn_on(ctx, user)
    account_me_read(ctx, user)
    time.sleep(1.5)  # a session is dated in whole seconds: the next one is then after the app
    session_start_mfa(ctx, user)
    return user


def account_remove(ctx, user, data_remove):
    """what the account holds at the service (data_remove(page, overview)),
    then the account itself and its rows of the user table."""
    if user.get("token"):
        page = ServicePage(ctx, user)
        answer = page.call("GET", "/overview")
        if answer["code"] == 0:
            data_remove(page, page.overview_settled_get())
    sub = (pool_user_get(ctx, user["username"]) or {}).get("sub") or user.get("sub")
    is_removed = False
    if user.get("token"):
        try:
            cognito_public_call(ctx["region"], "DeleteUser", {"AccessToken": user["token"]["AccessToken"]})
            is_removed = True
        except Exception as error:  # the session ended meanwhile: the deploying iam user removes it
            print(f"  the account could not remove itself: {error}")
    if not is_removed:
        is_removed, _value = step_try(
            f"{user['username']} deleted from the user pool by the deploying iam user",
            ctx["cognito"].admin_delete_user, UserPoolId=ctx["pool_id"], Username=user["username"],
        )
    if is_removed and sub:
        user_rows_delete(ctx["dynamodb"], ctx["table_user"], sub)
        print(f"  throwaway account removed: {user['username']}")


def check_access_flow(ctx, work, data_remove, key_empty="docPageList"):
    """the access rules walked with real sessions of throwaway accounts, then
    work(page) as an account that is served. key_empty: a list of the
    overview a new account has empty. the accounts are removed afterwards,
    with what they hold (data_remove)."""
    step("flow: the access rules, with real sessions")
    user = account_make(ctx, [])
    role_mfa, role_plain = ctx["role_mfa"], ctx["role_plain"]
    try:
        page = ServicePage(ctx, user)
        session_start(ctx, user)
        answer = page.call("GET", "/overview")
        check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired", "an account holding the role of no rule: -8 roleRequired")
        role = role_mfa or role_plain
        ctx["cognito"].admin_add_user_to_group(UserPoolId=ctx["pool_id"], Username=user["username"], GroupName=role)
        answer = page.call("GET", "/overview")
        check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired", f"given the role {role}, its token of before still says none")
        user["token"].update(session_refresh(ctx, user)["AuthenticationResult"])
        if role_mfa:
            answer = page.call("GET", "/overview")
            check(answer["code"] == -8 and answer["data"]["reason"] == "mfaSetupRequired", f"a token made anew says the role; {role_mfa} is served with MFA only, and without an authenticator app: -8 mfaSetupRequired")
            mfa_turn_on(ctx, user)
            me = account_me_read(ctx, user)
            check(me["isMfaEnabled"] is True, "the account service has seen the app turned on")
            answer = page.call("GET", "/overview")
            check(answer["code"] == -7 and answer["data"]["reason"] == "mfaSignInRequired", "the session that turned the app on began before it: -7 mfaSignInRequired")
            time.sleep(1.5)
            session_start_mfa(ctx, user)
        overview = page.data("GET", "/overview")
        check(overview[key_empty] == [] and overview["account"]["userId"], "a session that passed what its rule asks is served; the account starts empty")
        if role_mfa and role_plain:
            check_access_plain(ctx, data_remove, key_empty)
        work(page)
    finally:
        account_remove(ctx, user, data_remove)


def check_access_plain(ctx, data_remove, key_empty):
    """the role whose rule asks no MFA: an account holding it is served as it
    is, without an authenticator app."""
    user = account_make(ctx, [ctx["role_plain"]])
    try:
        page = ServicePage(ctx, user)
        session_start(ctx, user)
        overview = page.data("GET", "/overview")
        check(overview[key_empty] == [] and overview["account"]["userId"], f"an account holding {ctx['role_plain']}, whose rule asks no MFA, is served without an authenticator app")
    finally:
        account_remove(ctx, user, data_remove)


# -------------------------------------------------------------------- account


def account_print(ctx):
    user = account_ready_make(ctx)
    print(f"user name      {user['username']}")
    print(f"password       {user['password']}")
    print(f"totp secret    {user['totp_secret']}")
    print("a sign-in asks for the code of the app: the 6 digits of that key now (any authenticator app, or")
    print("aws_utils totp_code_build). remove it when done:")
    print(f"  python3 check_deploy.py account-remove --username {user['username']} --password '{user['password']}' --totp-secret {user['totp_secret']}")


def account_session_start(ctx, username, password, totp_secret):
    """a session that passed MFA of an account whose password and key are known."""
    user = {"username": username, "password": password, "totp_secret": totp_secret}
    totp_code_fresh(user)  # the key is read: a code of it must be made before a sign-in asks
    user.pop("totp_counter_used", None)
    session_start_mfa(ctx, user)
    return user


def account_remove_named(ctx, args, data_remove):
    if not args.username:
        raise SystemExit("account-remove needs --username")
    if not args.username.startswith(ctx["prefix"]):
        raise SystemExit(f"{args.username} is no throwaway account (they are named {ctx['prefix']}…): left alone")
    user = {"username": args.username, "password": args.password, "totp_secret": args.totp_secret}
    if args.password and args.totp_secret:
        user = account_session_start(ctx, args.username, args.password, args.totp_secret)
    account_remove(ctx, user, data_remove)


# --------------------------------------------------------------------- orphan


# the partitions of a service that are an account's: {letter}#{userId}… (the rows of an account,
# its actions, the files of its roots). every other partition is the service's own (the key of a
# target, a host, a queue, what every account shares) and names no user id in its key
PK_LETTER_ACCOUNT_LIST = ("u", "a", "f")
# a user id of the user table (user_identity_util.user_id_generate)
USER_ID_PATTERN = re.compile(r"^[0-9a-z]{16}$")


def orphan_check(ctx, table_name, bucket_name_list, is_remove, pk_letter_list=PK_LETTER_ACCOUNT_LIST):
    """the data of user ids without a profile row in the user table (an
    account deleted in the account console leaves the data other services
    hold under its user id). the rows of a service are found by a scan of its
    keys: a pk {letter}#{userId}… whose letter is one of pk_letter_list is an
    account's; the partitions the service keeps for itself are left alone
    (their key is no user id: taking one for an orphan would remove what a
    live account stands on). its objects are found by their first segment."""
    dynamodb = ctx["dynamodb"]
    s3 = aws_client_make(ctx["config"], "s3")
    key_list_by_user = {}
    for page in dynamodb.get_paginator("scan").paginate(TableName=table_name, ProjectionExpression="pk, sk"):
        for item in page["Items"]:
            part_list = item["pk"]["S"].split("#")
            if len(part_list) < 2 or part_list[0] not in pk_letter_list:
                continue
            user_id = part_list[1]
            key_list_by_user.setdefault(user_id, []).append({"pk": item["pk"], "sk": item["sk"]})
    object_count_by_user = {}
    for bucket_name in bucket_name_list:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket_name):
            for one in page.get("Contents", []):
                user_id = one["Key"].split("/", 1)[0]
                # a first segment that is no user id is the service's own (_system/…): left alone
                if not USER_ID_PATTERN.match(user_id):
                    continue
                object_count_by_user[user_id] = object_count_by_user.get(user_id, 0) + 1
    user_id_list = sorted(set(key_list_by_user) | set(object_count_by_user))
    orphan_list = []
    for user_id in user_id_list:
        profile = dynamodb.get_item(
            TableName=ctx["table_user"], Key={"user_id": {"S": user_id}, "auth_id": {"S": "profile"}}, ConsistentRead=True
        ).get("Item")
        if profile is None:
            orphan_list.append(user_id)
    print(f"user ids holding something at the service: {len(user_id_list)}; without an account: {len(orphan_list)}")
    for user_id in orphan_list:
        key_list = key_list_by_user.get(user_id, [])
        print(f"  {user_id}: {len(key_list)} row(s), {object_count_by_user.get(user_id, 0)} object(s)")
        if not is_remove:
            continue
        for key in key_list:
            dynamodb.delete_item(TableName=table_name, Key=key)
        for bucket_name in bucket_name_list:
            while True:
                page = s3.list_objects_v2(Bucket=bucket_name, Prefix=f"{user_id}/")
                object_list = [{"Key": one["Key"]} for one in page.get("Contents", [])]
                if not object_list:
                    break
                s3.delete_objects(Bucket=bucket_name, Delete={"Objects": object_list, "Quiet": True})
        print("    removed")
    if orphan_list and not is_remove:
        print("run again with --remove to remove them")


# ---------------------------------------------------------------- command line


def check_main(description, ctx_make, https, flow, data_remove, orphan, args_add=None):
    """the command line of a check_deploy.py.
      ctx_make()               the context of the check
      https(ctx)               what the api answers without an account
      flow(ctx, args)          the access rule and the work of the service
      data_remove(page, overview)   everything an account holds, removed
      orphan(ctx, is_remove)   what the service holds of accounts that are gone
      args_add(parser)         more arguments
    exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
    check was denied to the deploying iam user (listed, with the iam policy)."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("part", nargs="?", default="all", choices=PART_COMMON_LIST)
    parser.add_argument("--remove", action="store_true", help="orphan: remove what is listed")
    parser.add_argument("--username")
    parser.add_argument("--password")
    parser.add_argument("--totp-secret")
    if args_add is not None:
        args_add(parser)
    args = parser.parse_args()
    ctx = ctx_make()
    try:
        if args.part == "account":
            account_print(ctx)
        elif args.part == "orphan":
            step_try("the data of user ids without an account read (and removed)", orphan, ctx, args.remove)
        elif args.part == "account-remove":
            account_remove_named(ctx, args, data_remove)
        else:
            if args.part in ("all", "https"):
                https(ctx)
            if args.part in ("all", "flow"):
                flow(ctx, args)
            print(f"\nall {check_count()} checks passed")
    except TestFail as error:
        denied_report()
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    return 2 if denied_report() else 0
