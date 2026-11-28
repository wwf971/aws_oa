# the check of the DEPLOYED code service (ensure_architect.py must have been run).
#
#   python3 check_deploy.py            both parts: https, flow
#   python3 check_deploy.py https      what the api answers over https without an account:
#                                      GET /status in the response format, the cors of a page of
#                                      another origin, 401 without a token. reads only
#   python3 check_deploy.py flow       a throwaway account of the user pool works the service as a
#                                      page does, over https, with real sessions:
#                                        the role rule      refused without the role, served once
#                                                           the account holds it and its token says so
#                                        the MFA rule       refused without an authenticator app,
#                                                           refused with a session older than the app,
#                                                           served with a session that passed MFA
#                                        the work           a small public repository fetched from its
#                                                           host by the worker, a commit taken out and
#                                                           parsed, a library, a zip downloaded
#                                      then everything it made is removed, and the account
#                                      (--url: another repository to fetch)
#   python3 check_deploy.py account    a throwaway account made ready for the portal (in the role,
#                                      its password set, its authenticator app on): prints its user
#                                      name, its password and the key of its app, for a look at the
#                                      portal by hand or from a browser test. nothing is kept on disk
#   python3 check_deploy.py account-remove --username N --password P --totp-secret S
#                                      that account removed, with what it holds at the service
#   python3 check_deploy.py orphan     what the service still holds of user ids the user table knows
#                                      no more (an account deleted in the account console leaves the
#                                      data other services hold under its user id): listed, by user id.
#                                      --remove: their rows and objects removed
#
# a throwaway account is named {name_prefix of _0_auth_cognito}-temp-{time},
# has an @example.com address, and no message is sent for it; the configured
# users of the pool are never touched. `python3 test.py --clean` of
# _0_auth_cognito removes every one that is left.
#
# exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
# check was denied to the deploying iam user (listed, with the iam policy).

import argparse
import io
import json
import sys
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    CLIENT_INSTANCE_CORS_HEADER,
    TestFail,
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
from config_gen import PATH_COGNITO_CONFIG_GEN, aws_client_make, cognito_gen_load, config_gen_load, config_load

URL_REPO_DEFAULT = "https://github.com/octocat/Hello-World"
ORIGIN_PAGE = "https://page.example.com"
ACTION_WAIT_SEC = 600
PATH_COGNITO_CONFIG = PATH_COGNITO_CONFIG_GEN.parent


def http_call(method, url, token=None, body=None, header_dict=None):
    """one request -> (http status, the headers, the body as json or None)."""
    header_dict = dict(header_dict or {})
    data = None
    if token:
        header_dict["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        header_dict["Content-Type"] = "application/json"
    request = Request(url, data=data, method=method, headers=header_dict)
    try:
        with urlopen(request, timeout=60) as response:
            status, headers, raw = response.status, response.headers, response.read()
    except HTTPError as error:
        status, headers, raw = error.code, error.headers, error.read()
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = None
    return status, headers, payload


def context_make():
    config = config_load()
    deploy = config_gen_load().get("remote_code") or {}
    if not deploy.get("api_endpoint"):
        raise SystemExit("config_gen.yaml has no api endpoint: run ensure_architect.py first")
    cognito_gen = cognito_gen_load()
    auth_provider = cognito_gen.get("auth_provider") or {}
    with open(PATH_COGNITO_CONFIG / "config.yaml") as f:
        prefix_auth = (yaml.safe_load(f) or {}).get("name_prefix", "")
    path_auth_0 = PATH_COGNITO_CONFIG / "config.0.yaml"
    if path_auth_0.exists():
        with open(path_auth_0) as f:
            prefix_auth = (yaml.safe_load(f) or {}).get("name_prefix", prefix_auth)
    return {
        "config": config,
        "api": deploy["api_endpoint"],
        "role": config["remote_code"]["access"]["role"],
        "account_api": auth_provider.get("accountApiUrl") or "",
        "region": auth_provider["region"],
        "client_id": auth_provider["clientId"],
        "pool_id": auth_provider["userPoolId"],
        "cognito": aws_client_make(config, "cognito-idp"),
        "dynamodb": aws_client_make(config, "dynamodb"),
        "table_user": cognito_gen["user_table"]["table_name"],
        "prefix": f"{prefix_auth}-temp-",
    }


# ---------------------------------------------------------------------- https


def check_https(ctx):
    step("https: what the api answers without an account")
    status, headers, payload = http_call("GET", f"{ctx['api']}/status", header_dict={"Origin": ORIGIN_PAGE})
    check(status == 200 and payload["code"] == 0 and set(payload) <= {"code", "message", "data"}, "GET /status: 200, in the response format")
    data = payload["data"]
    check(data["service"] == "react-doc-code" and data["roleAccess"] == ctx["role"], f"it says the service and the role it asks for ({ctx['role']})")
    check(data["isMfaRequired"] is bool(ctx["config"]["remote_code"]["access"]["is_mfa_required"]), "and whether it is used with MFA only")
    check(data["auth"]["userPoolId"] == ctx["pool_id"] and ctx["client_id"] in data["auth"]["clientIdList"], "and the user pool and app clients of _0_auth_cognito")
    check(headers.get("access-control-allow-origin") == "*" and not headers.get("set-cookie"), "a page of another origin may read it; no cookie")
    status, headers, _payload = http_call(
        "OPTIONS", f"{ctx['api']}/repo/add",
        header_dict={"Origin": ORIGIN_PAGE, "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": f"authorization,content-type,{CLIENT_INSTANCE_CORS_HEADER}"},
    )
    allowed = (headers.get("access-control-allow-headers") or "").lower()
    check(status in (200, 204) and all(name in allowed for name in ("authorization", "content-type", CLIENT_INSTANCE_CORS_HEADER)), "the cors preflight of a write is answered without a token")
    status, _headers, _payload = http_call("GET", f"{ctx['api']}/overview")
    check(status == 401, "no token: http 401 (answered by api gateway)")
    status, _headers, _payload = http_call("GET", f"{ctx['api']}/overview", token="not-a-token")
    check(status == 401, "a token that is none: http 401")


# ----------------------------------------------------------------------- flow


class Page:
    """the requests of the throwaway account, as a page sends them."""

    def __init__(self, ctx, user):
        self.ctx = ctx
        self.user = user

    def call(self, method, path, args=None):
        url = f"{self.ctx['api']}{path}"
        if method == "GET" and args:
            url += "?" + "&".join(f"{key}={value}" for key, value in args.items())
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
    """an account in the role, its password set, its app on, signed in with
    a session that passed MFA."""
    user = account_make(ctx, [ctx["role"]])
    session_start(ctx, user)
    mfa_turn_on(ctx, user)
    account_me_read(ctx, user)
    time.sleep(1.5)  # a session is dated in whole seconds: the next one is then after the app
    session_start_mfa(ctx, user)
    return user


def account_remove(ctx, user):
    """what the account holds at the service, then the account itself and its
    rows of the user table."""
    if user.get("token"):
        page = Page(ctx, user)
        answer = page.call("GET", "/overview")
        if answer["code"] == 0:
            data_remove(page, answer["data"])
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


def data_remove(page, overview):
    """everything an account holds at the service, in the order of what holds what."""
    time_end = time.time() + ACTION_WAIT_SEC
    while overview["actionOpenCount"] and time.time() < time_end:
        time.sleep(3)
        overview = page.data("GET", "/overview")
    for library in overview["libraryList"]:
        page.call("POST", "/library/delete", {"libraryId": library["libraryId"]})
    for parse in overview["parseList"]:
        page.call("POST", "/parse/delete", {"parseId": parse["parseId"]})
    for commit in overview["commitList"]:
        page.call("POST", "/commit/delete", {"commitId": commit["commitId"]})
    for repo in overview["repoList"]:
        page.call("POST", "/repo/delete", {"repoId": repo["repoId"]})
    page.call("POST", "/action/clear", {})


def check_flow(ctx, url_repo):
    step("flow: the role rule and the MFA rule, with real sessions")
    user = account_make(ctx, [])
    try:
        page = Page(ctx, user)
        session_start(ctx, user)
        answer = page.call("GET", "/overview")
        check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired", "an account without the role: -8 roleRequired")
        ctx["cognito"].admin_add_user_to_group(UserPoolId=ctx["pool_id"], Username=user["username"], GroupName=ctx["role"])
        answer = page.call("GET", "/overview")
        check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired", "given the role, its token of before still says none")
        user["token"].update(session_refresh(ctx, user)["AuthenticationResult"])
        answer = page.call("GET", "/overview")
        check(answer["code"] == -8 and answer["data"]["reason"] == "mfaSetupRequired", "a token made anew says the role; without an authenticator app: -8 mfaSetupRequired")
        mfa_turn_on(ctx, user)
        me = account_me_read(ctx, user)
        check(me["isMfaEnabled"] is True, "the account service has seen the app turned on")
        answer = page.call("GET", "/overview")
        check(answer["code"] == -7 and answer["data"]["reason"] == "mfaSignInRequired", "the session that turned the app on began before it: -7 mfaSignInRequired")
        time.sleep(1.5)
        session_start_mfa(ctx, user)
        overview = page.data("GET", "/overview")
        check(overview["repoList"] == [] and overview["account"]["userId"], "a session that passed MFA is served; the account starts empty")
        flow_work(page, url_repo)
    finally:
        account_remove(ctx, user)


def flow_work(page, url_repo):
    step(f"flow: {url_repo} fetched by the worker, a commit taken out and parsed")
    added = page.data("POST", "/repo/add", {"url": url_repo})
    repo_id = added["repo"]["repoId"]
    check(added["repo"]["status"] == "adding" and added["action"]["status"] in ("queued", "running"), "the repository is added, its fetch an action")
    action = page.action_wait(added["action"])
    check(action["status"] == "done", f"the worker fetched it ({action.get('message')})")
    repo = page.data("GET", "/repo/get", {"repoId": repo_id})["repo"]
    check(repo["status"] == "ready" and repo["zip"]["size"] > 0 and repo["headSha"], f"it has a zip of {repo['zip']['size']} bytes, and is at {repo['headSha'][:10]} of {repo['refDefault']}")
    url = page.data("POST", "/repo/url", {"repoId": repo_id})
    with urlopen(url["url"], timeout=120) as response:
        data = response.read()
    with zipfile.ZipFile(io.BytesIO(data)) as zip_file:
        check(len(data) == repo["zip"]["size"] and "HEAD" in zip_file.namelist(), "its zip is downloaded by a signed url: what a .git folder holds")
    action = page.action_wait(page.data("POST", "/commit/extract", {"repoId": repo_id})["action"])
    check(action["status"] == "done" and action["result"]["sha"] == repo["headSha"], f"a commit is taken out ({action.get('message')})")
    commit_id = action["result"]["commitId"]
    commit = page.data("GET", "/commit/get", {"commitId": commit_id})["commit"]
    check(commit["fileCount"] > 0 and commit["source"]["repoId"] == repo_id, f"{commit['fileCount']} file(s): {commit['summary']}")
    item_list = page.data("GET", "/commit/file/list", {"commitId": commit_id})["itemList"]
    check(len(item_list) > 0, f"its files are listed: {', '.join(one['name'] for one in item_list[:5])}")
    url = page.data("POST", "/commit/url", {"commitId": commit_id})
    with urlopen(url["url"], timeout=120) as response:
        with zipfile.ZipFile(io.BytesIO(response.read())) as zip_file:
            check(len(zip_file.namelist()) == len([1 for one in zip_file.infolist() if not one.is_dir()]) > 0, "its zip is downloaded: one zip of its files")
    action = page.action_wait(page.data("POST", "/parse/run", {"commitId": commit_id})["action"])
    check(action["status"] == "done", f"the commit is parsed ({action.get('message')})")
    parse_id = action["result"]["parseId"]
    parse = page.data("GET", "/parse/get", {"parseId": parse_id})["parse"]
    print(f"      found: {json.dumps(parse['countByKind'])}, {parse['problemCount']} problem(s)")
    library = page.data("POST", "/library/create", {"libraryType": "comp-mdx"})["library"]
    resolved = page.data("POST", "/library/import/set", {"libraryId": library["libraryId"], "importList": [{"parseId": parse_id}]})
    check(resolved["library"]["revision"] == 1 and len(resolved["entryList"]) == parse["countByKind"]["comp-mdx"], "a library imports the parse")
    fetched = page.data("POST", "/repo/fetch", {"repoId": repo_id})
    check(page.action_wait(fetched["action"])["status"] == "done", "the repository is fetched again")
    step("flow: removal")
    page.data("POST", "/repo/delete", {"repoId": repo_id})
    check(page.data("GET", "/commit/get", {"commitId": commit_id})["commit"]["sha"] == repo["headSha"], "the repository is removed, its commit stays")
    data_remove(page, page.data("GET", "/overview"))
    account = page.data("GET", "/overview")["account"]
    check(account["commitCount"] == 0 and account["libraryCount"] == 0 and account["size"] == 0, "everything the account held is removed")


# -------------------------------------------------------------------- account


def account_print(ctx):
    user = account_ready_make(ctx)
    print(f"user name      {user['username']}")
    print(f"password       {user['password']}")
    print(f"totp secret    {user['totp_secret']}")
    print("a sign-in asks for the code of the app: the 6 digits of that key now (any authenticator app, or")
    print("aws_utils totp_code_build). remove it when done:")
    print(f"  python3 check_deploy.py account-remove --username {user['username']} --password '{user['password']}' --totp-secret {user['totp_secret']}")


def account_remove_named(ctx, args):
    if not args.username.startswith(ctx["prefix"]):
        raise SystemExit(f"{args.username} is no throwaway account (they are named {ctx['prefix']}…): left alone")
    user = {"username": args.username, "password": args.password, "totp_secret": args.totp_secret}
    if args.password and args.totp_secret:
        totp_code_fresh(user)  # the key is read: a code of it must be made before a sign-in asks
        user.pop("totp_counter_used", None)
        session_start_mfa(ctx, user)
    account_remove(ctx, user)


# --------------------------------------------------------------------- orphan


def orphan_check(ctx, is_remove):
    """the data of user ids without a profile row in the user table. the rows
    of the service are found by a scan of its keys (pk u#{userId} and
    a#{userId}), its objects by their first segment."""
    from config_gen import names_build

    names = names_build(ctx["config"])
    dynamodb = ctx["dynamodb"]
    s3 = aws_client_make(ctx["config"], "s3")
    key_list_by_user = {}
    for page in dynamodb.get_paginator("scan").paginate(TableName=names["table_data"], ProjectionExpression="pk, sk"):
        for item in page["Items"]:
            user_id = item["pk"]["S"].split("#", 1)[1]
            key_list_by_user.setdefault(user_id, []).append({"pk": item["pk"], "sk": item["sk"]})
    object_count_by_user = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=names["bucket_data"]):
        for one in page.get("Contents", []):
            user_id = one["Key"].split("/", 1)[0]
            object_count_by_user[user_id] = object_count_by_user.get(user_id, 0) + 1
    orphan_list = []
    for user_id in sorted(set(key_list_by_user) | set(object_count_by_user)):
        profile = dynamodb.get_item(
            TableName=ctx["table_user"], Key={"user_id": {"S": user_id}, "auth_id": {"S": "profile"}}, ConsistentRead=True
        ).get("Item")
        if profile is None:
            orphan_list.append(user_id)
    print(f"user ids holding something at the service: {len(set(key_list_by_user) | set(object_count_by_user))}; without an account: {len(orphan_list)}")
    for user_id in orphan_list:
        key_list = key_list_by_user.get(user_id, [])
        print(f"  {user_id}: {len(key_list)} row(s), {object_count_by_user.get(user_id, 0)} object(s)")
        if not is_remove:
            continue
        for key in key_list:
            dynamodb.delete_item(TableName=names["table_data"], Key=key)
        while True:
            page = s3.list_objects_v2(Bucket=names["bucket_data"], Prefix=f"{user_id}/")
            object_list = [{"Key": one["Key"]} for one in page.get("Contents", [])]
            if not object_list:
                break
            s3.delete_objects(Bucket=names["bucket_data"], Delete={"Objects": object_list, "Quiet": True})
        print("    removed")
    if orphan_list and not is_remove:
        print("run again with --remove to remove them")


def args_parse():
    parser = argparse.ArgumentParser(description="check the deployed code service")
    parser.add_argument("part", nargs="?", default="all", choices=["all", "https", "flow", "account", "account-remove", "orphan"])
    parser.add_argument("--remove", action="store_true", help="orphan: remove what is listed")
    parser.add_argument("--url", default=URL_REPO_DEFAULT, help="flow: the repository fetched")
    parser.add_argument("--username")
    parser.add_argument("--password")
    parser.add_argument("--totp-secret")
    return parser.parse_args()


def main():
    args = args_parse()
    ctx = context_make()
    try:
        if args.part == "account":
            account_print(ctx)
        elif args.part == "orphan":
            step_try("the data of user ids without an account read (and removed)", orphan_check, ctx, args.remove)
        elif args.part == "account-remove":
            if not args.username:
                raise SystemExit("account-remove needs --username")
            account_remove_named(ctx, args)
        else:
            if args.part in ("all", "https"):
                check_https(ctx)
            if args.part in ("all", "flow"):
                check_flow(ctx, args.url)
            print(f"\nall {check_count()} checks passed")
    except TestFail as error:
        denied_report()
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    return 2 if denied_report() else 0


if __name__ == "__main__":
    sys.exit(main())
