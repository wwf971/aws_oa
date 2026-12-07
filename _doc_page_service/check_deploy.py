# the check of the DEPLOYED backend service subsystem (ensure_architect.py must have been run).
#
#   python3 check_deploy.py            every part: https, flow
#   python3 check_deploy.py https      what the api answers over https without an account:
#                                      GET /status in the response format, the cors of a page of
#                                      another origin, 401 without a token, the route answered to
#                                      anybody reached without one. reads only
#   python3 check_deploy.py flow       a throwaway account of the user pool and a THROWAWAY PROVIDER
#                                      walk the subsystem as a page and a provider do, over https and
#                                      through the functions:
#                                        who is served      an account without any role is served;
#                                                           what changes what others find is refused
#                                        a provider         the sample service Probe (service_sample.py)
#                                                           deployed as a function, registered as a
#                                                           template (the permissions between the two,
#                                                           the declaration read from the provider)
#                                        the audience       the template hidden, then shown to the account
#                                        instances          two made (the hooks of the provider), a
#                                                           config changed, one disabled and enabled
#                                        calls              by a page with a real session (the script
#                                                           sees the account), by anybody (no token), a
#                                                           job carried out by the worker, an instance
#                                                           asking another one (the door between subsystems)
#                                      then everything it made is removed: the instances, the template,
#                                      the function, the account
#   python3 check_deploy.py account    a throwaway account made ready for the portal (in the role of
#                                      the level system, its password set, its authenticator app on):
#                                      prints its user name, its password and the key of its app
#   python3 check_deploy.py account-remove --username N --password P --totp-secret S
#                                      that account removed, with what it holds at the subsystem
#   python3 check_deploy.py orphan     what the subsystem still holds of user ids the user table knows
#                                      no more: listed, by user id. --remove: every instance of them
#                                      let go by its provider and removed (the maintenance route
#                                      /maintain/account/remove, never the rows themselves)
#   python3 check_deploy.py provider-remove
#                                      what a flow that ended halfway left: the throwaway provider
#                                      function and its template
#
# a throwaway account is named {name_prefix of _0_auth_cognito}-temp-{time},
# has an @example.com address, and no message is sent for it; the configured
# users of the pool are never touched. `python3 test.py --clean` of
# _0_auth_cognito removes every one that is left. the throwaway provider is
# the function {prefix}-temp-check--provider, run with the worker role of the
# subsystem (a role that exists is assumable at once; /doc/aws_oa_impl.md#iam-propagation).
#
# what every service of the remote backend is checked the same way for is
# /aws_utils/service_check_util.py. here: what the subsystem does.
#
# exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
# check was denied to the deploying iam user (listed, with the iam policy).

import sys
import time
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    PATH_ID_UTIL,
    PATH_LAMBDA_DOOR_UTIL,
    PATH_SERVICE_PROVIDER_UTIL,
    PATH_TIME_TEXT_UTIL,
    TestFail,
    aws_client_make,
    check,
    lambda_delete,
    lambda_log_group_delete,
    lambda_zip_build,
    maintain_invoke,
    session_start,
    step,
    step_try,
)
from config_gen import CONFIG_KEY, SERVICE_KEY, cognito_gen_load, config_gen_load, config_load, names_build, service_define_path_get

from aws_utils.service_architect_util import function_ensure
from aws_utils.service_check_util import (
    ORIGIN_PAGE,
    ServicePage,
    access_expected_get,
    account_make,
    account_remove,
    check_context_make,
    check_https,
    check_main,
    http_call,
)
from aws_utils.service_register_util import template_register, template_remove, template_use_set

SERVICE_NAME = "react-doc-service"
TEMPLATE_NAME_CHECK = "check-probe"
PROVIDER_LAMBDA_CONFIG = {"runtime": "python3.12", "memory_mb": 256, "timeout_sec": 60}
JOB_WAIT_SEC = 120
PK_LETTER_ACCOUNT_LIST = ("u", "a")


def subsystem_gen_get():
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("api_function"):
        raise SystemExit("config_gen.yaml has no api function: run ensure_architect.py first")
    return gen


def context_make():
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    access = access_expected_get(config, config[CONFIG_KEY]["access"], SERVICE_KEY)
    ctx = check_context_make(config, gen.get("api_endpoint"), access, cognito_gen_load())
    # the account of the part "account": one of the level system, which reads and sets the audiences
    ctx["role_mfa"] = next((rule["role"] for rule in access["system"] if rule["isMfaRequired"] and rule["role"]), "")
    ctx["role_plain"] = next((rule["role"] for rule in access["system"] if not rule["isMfaRequired"] and rule["role"]), ctx["role_plain"])
    return ctx


def data_remove(page, overview):
    """everything an account holds at the subsystem: the app instances before the infra instances they use."""
    for instance in sorted(overview["instanceList"], key=lambda one: 0 if one["kind"] == "app" else 1):
        page.call("POST", "/instance/delete", {"serviceId": instance["serviceId"]})
    page.call("POST", "/action/clear", {})


# ---------------------------------------------------------------------- https


def https(ctx):
    check_https(ctx, SERVICE_NAME, "/instance/create", route_account="/registry")
    status, headers, payload = http_call("POST", f"{ctx['api']}/public/api/call", body={"serviceId": "w0000000000", "api": "anything"}, header_dict={"Origin": ORIGIN_PAGE})
    check(status == 404 and payload["code"] == -3 and headers.get("access-control-allow-origin") == "*", "the route answered to anybody is reached without a token (an instance that is none: -3, http 404)")
    status, _headers, payload = http_call("POST", f"{ctx['api']}/public/api/call", data=b"not json", header_dict={"Content-Type": "application/json"})
    check(status == 400 and payload["code"] == -1, "a body that is not json: -1, in the response format")
    status, _headers, _payload = http_call("POST", f"{ctx['api']}/api/call", body={"target": {"serviceId": "w0000000000"}, "api": "anything"})
    check(status == 401, "the route of a page beside it asks a token: http 401")


# ------------------------------------------------------------------- provider


def provider_name_get(config):
    return f"{config['name_prefix']}-temp-check--provider"


def provider_ensure(ctx, subsystem_gen):
    """the throwaway provider: the sample service Probe as a function, zipped
    as a provider sub-project zips its own (its script, the frame, service_define.py)."""
    config = ctx["config"]
    lambda_client = aws_client_make(config, "lambda")
    zip_bytes = lambda_zip_build(DIR_SELF / "check_provider", [
        DIR_SELF / "service_sample.py", PATH_SERVICE_PROVIDER_UTIL, service_define_path_get(config), PATH_ID_UTIL, PATH_TIME_TEXT_UTIL, PATH_LAMBDA_DOOR_UTIL,
    ])
    function_name = provider_name_get(config)
    function_ensure(lambda_client, function_name, PROVIDER_LAMBDA_CONFIG, subsystem_gen["worker_role_arn"], {"FUNCTION_SUBSYSTEM": subsystem_gen["api_function"]}, zip_bytes)
    return function_name


def provider_remove(config, subsystem_gen):
    """the throwaway provider and its template, gone: its instances first
    (the maintenance door), so nothing stays listed of a template that is none."""
    lambda_client = aws_client_make(config, "lambda")
    logs = aws_client_make(config, "logs")
    function_name = provider_name_get(config)
    listed = maintain_invoke(lambda_client, subsystem_gen["api_function"], "", "GET", "/maintain/instance/list", {"templateName": TEMPLATE_NAME_CHECK})
    for instance in (listed.get("data") or {}).get("instanceList", []) if listed.get("code") == 0 else []:
        maintain_invoke(lambda_client, subsystem_gen["api_function"], instance["userId"], "POST", "/instance/delete", {"serviceId": instance["serviceId"], "isForced": True})
    template_remove(config, subsystem_gen, TEMPLATE_NAME_CHECK, function_name, subsystem_gen["worker_role_arn"])
    step_try(f"delete the throwaway provider {function_name}", lambda_delete, lambda_client, function_name)
    step_try(f"delete the log group of {function_name}", lambda_log_group_delete, logs, function_name)


# ----------------------------------------------------------------------- flow


def flow(ctx, args):
    subsystem_gen = subsystem_gen_get()
    step("flow: who is served, with a real session")
    user = account_make(ctx, [])
    page = ServicePage(ctx, user)
    try:
        session_start(ctx, user)
        registry = page.data("GET", "/registry")
        check(registry["instanceList"] == [] and registry["account"]["userId"] and registry["account"]["instanceCount"] == 0, "an account that holds no role is served, and starts with nothing")
        user_id = registry["account"]["userId"]
        answer = page.call("POST", "/template/use/set", {"templateName": TEMPLATE_NAME_CHECK, "use": {"audience": "account"}})
        check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired" and answer["data"]["level"] == "system", "what changes what other accounts find asks the level system: -8 roleRequired")
        answer = page.call("POST", "/maintain/template/list", {})
        check(answer["code"] in (-3, -8), "a route of the maintenance door is not a page's")
        flow_provider(ctx, subsystem_gen, page, user, user_id)
    finally:
        try:
            provider_remove(ctx["config"], subsystem_gen)
        finally:
            account_remove(ctx, user, data_remove)


def flow_provider(ctx, subsystem_gen, page, user, user_id):
    config = ctx["config"]
    lambda_client = aws_client_make(config, "lambda")

    def maintain(method, path, args=None, user_id_as=""):
        return maintain_invoke(lambda_client, subsystem_gen["api_function"], user_id_as, method, path, args or {})

    step("flow: a throwaway provider deployed and registered")
    function_name = provider_ensure(ctx, subsystem_gen)
    made = template_register(
        config, subsystem_gen, function_name, subsystem_gen["worker_role_arn"],
        {"name": TEMPLATE_NAME_CHECK, "description": "the throwaway service of check_deploy.py", "note": "check_deploy.py"}, {"audience": "none"},
    )
    template = made["template"]
    check(template["kind"] == "app" and template["provider"] == {"kind": "lambda", "functionName": function_name}, "the subsystem reached the function and kept its declaration: an app template, bound to the function")
    check(sorted(one["name"] for one in template["expose"]["apiList"]) == ["peerAsk", "slowJob", "whoAmI", "wordPublic"], "its apis, read from the provider itself")
    again = maintain("POST", "/maintain/template/register", {"template": {"name": TEMPLATE_NAME_CHECK}, "provider": {"kind": "lambda", "functionName": function_name}})
    check(again["code"] == 0 and not again["data"]["isVersionNew"], "registered again with the same declaration: no new version")
    answer = maintain("POST", "/maintain/template/register", {"template": {"name": "check-none"}, "provider": {"kind": "lambda", "functionName": f"{config['name_prefix']}-temp-check--none"}})
    check(answer["code"] == -4 and answer["data"]["reason"] == "providerUnreachable", "a function that is not there: -4 providerUnreachable, and nothing is kept")

    step("flow: the audience of the template")
    check(page.data("GET", "/template/list")["templateList"] == [] or all(one["name"] != TEMPLATE_NAME_CHECK for one in page.data("GET", "/template/list")["templateList"]), "audience none: the template is not shown to the account")
    answer = page.call("POST", "/instance/create", {"templateName": TEMPLATE_NAME_CHECK})
    check(answer["code"] == -8 and answer["data"]["reason"] == "audience", "making an instance of it: -8 audience")
    template_use_set(config, subsystem_gen, TEMPLATE_NAME_CHECK, {"audience": "member", "nameList": [user["username"]], "instanceCountMax": 2})
    shown = page.data("GET", "/template/get", {"templateName": TEMPLATE_NAME_CHECK})["template"]
    check(shown["usage"] == {"isAllowed": True, "instanceCount": 0, "instanceCountMax": 2} and shown["use"]["nameList"] == [], "listed by its user name: shown, with its usage; who else is listed is not answered")

    step("flow: instances, and calls carried to the provider function")
    first = page.data("POST", "/instance/create", {"templateName": TEMPLATE_NAME_CHECK})["instance"]
    second = page.data("POST", "/instance/create", {"templateName": TEMPLATE_NAME_CHECK, "name": "The other probe", "config": {"word": "abracadabra"}})["instance"]
    check(first["name"] == "Probe" and first["status"] == "ready" and first["template"]["versionId"] == template["versionId"], "an instance made at once: the provider answered onCreate and onStart through its function")
    check(page.call("POST", "/instance/create", {"templateName": TEMPLATE_NAME_CHECK})["data"] == {"limit": "instanceCountMax"}, "a third, where the template says two: -10 instanceCountMax")
    target = {"serviceId": first["serviceId"]}
    seen = page.data("POST", "/api/call", {"target": target, "api": "whoAmI", "params": {}, "timeZone": "+09"})
    check(seen["caller"]["kind"] == "page" and seen["caller"]["user"]["userId"] == user_id and seen["caller"]["user"]["userName"], "a call of a page: the script sees the account of the token")
    check(seen["owner"]["userId"] == user_id and seen["serviceId"] == first["serviceId"] and seen["config"] == {"word": "open sesame"} and seen["time"].endswith("+09"), "the holder of the instance, its config, the zone of the reader")
    page.data("POST", "/instance/update", {"serviceId": first["serviceId"], "config": {"word": "sesame two"}})
    check(page.data("POST", "/api/call", {"target": {"templateName": TEMPLATE_NAME_CHECK}, "api": "whoAmI"})["config"] == {"word": "sesame two"}, "a config changed: the next call hands it to the provider (a target by the name of the template: the oldest instance)")
    answer = page.call("POST", "/api/call", {"target": target, "api": "wordPublic", "params": {"word": "sesame two"}})
    check(answer["code"] == -8 and answer["data"]["reason"] == "callerNotAllowed", "an api answered to anybody only, asked by a page: -8 callerNotAllowed")
    check(page.call("POST", "/api/call", {"target": target, "api": "whoAmI", "params": {"extra": 1}})["code"] == -1, "a parameter the api has not: -1, before the provider is asked")

    status, _headers, payload = http_call("POST", f"{ctx['api']}/public/api/call", body={"serviceId": second["serviceId"], "api": "wordPublic", "params": {"word": "abracadabra"}})
    check(status == 200 and payload["code"] == 0 and payload["data"]["caller"] == {"kind": "public", "user": None, "serviceId": "", "chain": []} and payload["data"]["owner"]["userId"] == user_id, "the same api asked WITHOUT a token: the script sees a caller without an account, and whose the instance is")
    status, _headers, payload = http_call("POST", f"{ctx['api']}/public/api/call", body={"serviceId": second["serviceId"], "api": "wordPublic", "params": {"word": "wrong"}})
    check(status == 403 and payload["code"] == -8 and payload["data"] == {"reason": "wordWrong"}, "the api decides whom it answers: its refusal is the answer, unchanged (http 403)")
    status, _headers, payload = http_call("POST", f"{ctx['api']}/public/api/call", body={"serviceId": second["serviceId"], "api": "whoAmI"})
    check(status == 403 and payload["data"]["reason"] == "callerNotAllowed", "an api that is not answered to anybody stays closed without a token")

    asked = page.data("POST", "/api/call", {"target": target, "api": "peerAsk", "params": {"serviceId": second["serviceId"]}})
    check(asked["serviceId"] == second["serviceId"] and asked["caller"]["kind"] == "service" and asked["caller"]["serviceId"] == first["serviceId"] and asked["caller"]["user"]["userId"] == user_id, "an instance asks another one through the subsystem (the door between subsystems): the callee sees the instance that calls, and the account the chain began with")

    job = page.data("POST", "/api/call", {"target": target, "api": "slowJob", "params": {"second": 2}})["job"]
    check(job["status"] in ("queued", "running") and job["api"] == "slowJob", "an async api answers its job at once")
    time_end = time.time() + JOB_WAIT_SEC
    while job["status"] != "done":
        if time.time() > time_end:
            raise TestFail(f"the job did not end within {JOB_WAIT_SEC} sec")
        time.sleep(2)
        job = page.data("GET", "/job/get", {"serviceId": first["serviceId"], "jobId": job["jobId"]})["job"]
    check(job["result"] == {"code": 0, "data": {"second": 2, "jobId": job["jobId"]}}, f"the worker carried it out: done, its result the api's own answer ({job['timeQueued']} -> {job['timeDone']})")

    health = page.data("GET", "/instance/get", {"serviceId": first["serviceId"], "isHealthAsked": "true"})["instance"]
    check(health["health"] == "healthy" and health["resourceList"][0]["kind"] == "probe", "its health, asked of the provider: healthy, with what it holds")
    page.data("POST", "/instance/enable", {"serviceId": first["serviceId"], "isEnabled": False})
    answer = page.call("POST", "/api/call", {"target": target, "api": "whoAmI"})
    check(answer["code"] == -4 and answer["data"]["reason"] == "disabled", "disabled: its calls answer -4 disabled")
    page.data("POST", "/instance/enable", {"serviceId": first["serviceId"], "isEnabled": True})
    listed = maintain("GET", "/maintain/instance/list", {"templateName": TEMPLATE_NAME_CHECK})
    check(listed["code"] == 0 and sorted(one["userId"] for one in listed["data"]["instanceList"]) == [user_id, user_id], "the maintenance door lists the instances of every account")

    step("flow: removal")
    page.data("POST", "/instance/delete", {"serviceId": second["serviceId"]})
    removed = template_remove(config, subsystem_gen, TEMPLATE_NAME_CHECK)
    check(removed["instanceCount"] == 1, "the template removed from the registry: one instance of it is left")
    kept = page.data("GET", "/instance/get", {"serviceId": first["serviceId"]})["instance"]
    answer = page.call("POST", "/api/call", {"target": target, "api": "whoAmI"})
    check(kept["templateState"] == "gone" and answer["code"] == -4 and answer["data"]["reason"] == "templateGone", "the instance stays listed, and its calls answer -4 templateGone")
    page.data("POST", "/instance/delete", {"serviceId": first["serviceId"]})
    page.call("POST", "/action/clear", {})
    account = page.data("GET", "/overview")
    check(account["instanceList"] == [] and account["actionCount"] == 0, "everything the account held is removed")


# --------------------------------------------------------------------- orphan


def orphan(ctx, is_remove):
    """what the subsystem holds of user ids without an account. removed through
    the subsystem (every instance let go by its provider), never row by row."""
    config = ctx["config"]
    subsystem_gen = subsystem_gen_get()
    dynamodb = ctx["dynamodb"]
    lambda_client = aws_client_make(config, "lambda")
    count_by_user = {}
    for page in dynamodb.get_paginator("scan").paginate(TableName=names_build(config)["table_data"], ProjectionExpression="pk, sk"):
        for item in page["Items"]:
            part_list = item["pk"]["S"].split("#")
            if len(part_list) >= 2 and part_list[0] in PK_LETTER_ACCOUNT_LIST:
                count_by_user[part_list[1]] = count_by_user.get(part_list[1], 0) + 1
    orphan_list = [
        user_id for user_id in sorted(count_by_user)
        if dynamodb.get_item(TableName=ctx["table_user"], Key={"user_id": {"S": user_id}, "auth_id": {"S": "profile"}}, ConsistentRead=True).get("Item") is None
    ]
    print(f"user ids holding something at the subsystem: {len(count_by_user)}; without an account: {len(orphan_list)}")
    for user_id in orphan_list:
        print(f"  {user_id}: {count_by_user[user_id]} row(s)")
        if not is_remove:
            continue
        answer = maintain_invoke(lambda_client, subsystem_gen["api_function"], "", "POST", "/maintain/account/remove", {"userId": user_id, "isForced": True})
        print(f"    removed: {answer.get('data')}" if answer.get("code") == 0 else f"    not removed ({answer.get('code')}): {answer.get('message')}")
    if orphan_list and not is_remove:
        print("run again with --remove to remove them")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "provider-remove":
        provider_remove(config_load(), subsystem_gen_get())
        return 0
    return check_main("check the deployed backend service subsystem", context_make, https, flow, data_remove, orphan)


if __name__ == "__main__":
    sys.exit(main())
