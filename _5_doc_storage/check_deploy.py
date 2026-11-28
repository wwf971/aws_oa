# the check of the DEPLOYED storage service (ensure_architect.py must have
# been run). it only reads: nothing on aws is made or changed by it.
#
#   python3 check_deploy.py            both parts
#   python3 check_deploy.py https      what the api answers over https
#   python3 check_deploy.py resource   that the stack is the one ensure_architect.py makes
#
#   https      as a page reaches the service, from another origin:
#                GET {endpoint}/status     200 without a token, the response format
#                                          { code, message, data }, the cors header, no cookie,
#                                          the user pool and the app clients of _0_auth_cognito
#                the cors preflight        answered without a token: GET, POST, OPTIONS and the
#                                          headers authorization, content-type, x-client-instance-id
#                the notification channel  (where the config turns it on) its websocket refuses a
#                                          handshake without a ticket
#                no token, a bad token     http 401, with the cors header
#                what aws answers itself   the bodies that are not in the response format,
#                                          because api gateway answers before the lambda runs
#                                          (doc_storage_impl.md#what-aws-answers-itself)
#   resource   every resource, read back and held against what ensure_architect.py
#              would make now from the config (describe / get calls only): the table, the
#              bucket, the role with its trust and its policy, the lambda with its code and
#              environment, the http api with its cors, authorizer, routes and rate limit;
#              the notification channel: its table, its websocket api with its routes and
#              stage, the permission to invoke the lambda (or that none of it is there, where
#              the config turns it off).
#              a difference means the stack was changed outside the scripts, or the config
#              or the code changed since the last ensure: run ensure_architect.py.
#
# exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
# check was denied to the deploying iam user (listed, with the iam policy).

import argparse
import hashlib
import json
import sys
from base64 import b64encode
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    PATH_CLIENT_INSTANCE_UTIL,
    PATH_ID_UTIL,
    PATH_NOTIFY_CHANNEL_UTIL,
    PATH_USER_IDENTITY_UTIL,
    TRUST_POLICY_LAMBDA,
    TestFail,
    check,
    check_count,
    denied_report,
    http_api_find,
    lambda_zip_build,
    step,
    step_try,
)
from config_gen import (
    NOTIFY_STAGE,
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_gen_load,
    config_load,
    names_build,
    notify_is_enabled,
    service_config_build,
)
from ensure_architect import (
    CORS_CONFIG_API,
    DIR_BACKEND,
    ROUTE_KEY_LIST,
    ROUTE_KEY_STATUS,
    lambda_env_build,
    role_policy_build,
)

PART_LIST = ["https", "resource"]
ORIGIN = "http://localhost:5173"
ENVELOPE_KEY_SET = {"code", "message", "data"}


def http_request(url, header_dict=None, method="GET", data=None):
    """(status, headers in lower case, body text) of a request over https."""
    request = Request(url, headers=header_dict or {}, method=method, data=data)
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, {key.lower(): value for key, value in response.headers.items()}, response.read().decode()
    except HTTPError as error:
        return error.code, {key.lower(): value for key, value in error.headers.items()}, error.read().decode()


def deploy_gen_load():
    config_gen = config_gen_load().get("doc_storage")
    if config_gen is None or not config_gen.get("api_endpoint"):
        raise SystemExit("doc_storage.api_endpoint not found in config_gen.yaml: run ensure_architect.py first")
    return config_gen


# ---------------------------------------------------------------- part: https


def check_https():
    endpoint = deploy_gen_load()["api_endpoint"]
    cognito_gen = cognito_gen_load()

    step(f"https: GET {endpoint}/status, without a token")
    status, header_dict, body = http_request(f"{endpoint}/status", {"Origin": ORIGIN})
    answer = json.loads(body)
    check(status == 200 and header_dict.get("content-type", "").startswith("application/json"), "http 200, json")
    check(set(answer) <= ENVELOPE_KEY_SET and type(answer.get("code")) is int and answer["code"] == 0,
          f"the response format {{ code, message, data }}: keys {sorted(answer)}, code {answer.get('code')}")
    data = answer["data"]
    config = config_load()
    deploy_gen = deploy_gen_load()
    is_notify = notify_is_enabled(config)
    check(data["service"] == "react-doc-storage" and data["contractVersion"] == 1, "service react-doc-storage, contractVersion 1")
    check(("notify" in data["apiSetList"]) == is_notify, f"apiSetList {'lists' if is_notify else 'does not list'} notify, as the config says: {data['apiSetList']}")
    check(data.get("clientInstanceHeader") == "X-Client-Instance-Id", "it says it takes the header of the client instance")
    check(header_dict.get("access-control-allow-origin") == "*", "the cors header allows any origin")
    check("set-cookie" not in header_dict and "access-control-allow-credentials" not in header_dict, "no cookie, no credentials")
    check(data["auth"]["userPoolId"] == cognito_gen["cognito"]["user_pool_id"] and data["auth"]["clientIdList"] == client_id_list_get(cognito_gen),
          f"it names the user pool and every app client of _0_auth_cognito: {data['auth']['clientIdList']}")
    limit = dict(service_config_build(config, cognito_gen)["limit"])
    if is_notify:
        limit["notifyTopicMax"] = int(config["doc_storage"]["notify"]["topic_max"])
    check(data["limit"] == limit, f"its limits are the config of the deployment: {data['limit']}")

    step("https: the cors preflight")
    status, header_dict, _body = http_request(
        f"{endpoint}/item/create",
        {"Origin": ORIGIN, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization,content-type,x-client-instance-id"},
        method="OPTIONS",
    )
    check(status in (200, 204) and header_dict.get("access-control-allow-origin") == "*", f"answered without a token: http {status}")
    method_list = sorted(one.strip() for one in header_dict.get("access-control-allow-methods", "").split(","))
    header_list = sorted(one.strip().lower() for one in header_dict.get("access-control-allow-headers", "").split(","))
    check(method_list == ["GET", "OPTIONS", "POST"], f"it allows GET, POST, OPTIONS: {method_list}")
    check(header_list == ["authorization", "content-type", "x-client-instance-id"],
          f"and the headers authorization, content-type, x-client-instance-id: {header_list}")

    step("https: a request without a token, or with a bad one")
    for method, path in (("GET", "/account"), ("GET", "/space/list"), ("POST", "/item/create"), ("GET", "/nothing/here")):
        status, header_dict, body = http_request(f"{endpoint}{path}", {"Origin": ORIGIN}, method=method, data=b"{}" if method == "POST" else None)
        check(status == 401, f"{method} {path}: http 401")
        check(header_dict.get("access-control-allow-origin") == "*", "  with the cors header, so a page reads the 401")
    status, _header_dict, _body = http_request(f"{endpoint}/account", {"Authorization": "Bearer not.a.token", "Origin": ORIGIN})
    check(status == 401, "a token that is none: http 401")

    step("https: what aws answers itself (not in the response format)")
    status, _header_dict, body = http_request(f"{endpoint}/account", {"Origin": ORIGIN})
    check(status == 401 and json.loads(body) == {"message": "Unauthorized"}, f"the 401 of the jwt authorizer: {body.strip()}")
    status, _header_dict, body = http_request(f"{endpoint}/item/create", {"Origin": ORIGIN}, method="PUT", data=b"{}")
    check(status == 404 and json.loads(body) == {"message": "Not Found"}, f"a method the api has no route for (PUT): http {status} {body.strip()}")
    status, _header_dict, body = http_request(f"{endpoint}/", {"Origin": ORIGIN})
    check(status == 401, f"the bare url is a route like the others (it asks a token): http {status} {body.strip()}")

    if is_notify:
        step(f"https: the notification channel {deploy_gen.get('notify_url')}")
        check(bool(deploy_gen.get("notify_url")), "config_gen.yaml names its endpoint")
        try:
            from websockets.sync.client import connect
        except ImportError:
            print("  (the python package websockets is not installed: the handshake is not tried)")
            return
        for query, text in (("", "without a ticket"), ("?ticket=" + "0" * 32, "with a ticket nobody made")):
            try:
                connect(f"{deploy_gen['notify_url']}{query}", open_timeout=15).close()
                check(False, f"a handshake {text} is refused")
            except Exception as error:
                check("401" in str(error), f"a handshake {text} is refused: {error}")


# ------------------------------------------------------------- part: resource


def check_resource():
    config = config_load()
    names = names_build(config)
    cognito_gen = cognito_gen_load()
    names["table_user"] = cognito_gen["user_table"]["table_name"]
    region = config["aws"]["region_name"]
    service = config["doc_storage"]
    account_id = aws_client_make(config, "sts").get_caller_identity()["Account"]
    deploy_gen = deploy_gen_load()

    step(f"resource: the table {names['table_data']}")
    step_try("read the table", check_table, aws_client_make(config, "dynamodb"), names)
    step(f"resource: the bucket {names['bucket_data']}")
    step_try("read the bucket and its rules", check_bucket, aws_client_make(config, "s3"), names, config["name_prefix"], service)
    step(f"resource: the role {names['lambda_role']}")
    step_try("read the role and its policy", check_role, aws_client_make(config, "iam"), names, region, account_id)
    step(f"resource: the lambda {names['lambda_function']}")
    step_try(
        "read the lambda", check_lambda, aws_client_make(config, "lambda"), names, config,
        service_config_build(config, cognito_gen, deploy_gen.get("notify_url") or ""), region, account_id, deploy_gen,
    )
    step(f"resource: the http api {names['http_api']}")
    step_try(
        "read the http api", check_http_api, aws_client_make(config, "apigatewayv2"), names, service,
        f"https://cognito-idp.{region}.amazonaws.com/{cognito_gen['cognito']['user_pool_id']}",
        client_id_list_get(cognito_gen), deploy_gen,
    )
    step(f"resource: the notification channel ({'on' if notify_is_enabled(config) else 'off'} in the config)")
    step_try(
        "read the notification channel", check_notify, config, names, region, account_id, deploy_gen,
    )


def check_notify(config, names, region, account_id, deploy_gen):
    """with the channel on: its table (time to live on ttl), its websocket
    api (the routes, two-way where a frame is answered, the stage), the
    permission to invoke the lambda. off: none of it is there."""
    from ensure_architect import PERMISSION_ID_NOTIFY, WEBSOCKET_ROUTE_LIST

    dynamodb = aws_client_make(config, "dynamodb")
    apigw = aws_client_make(config, "apigatewayv2")
    lambda_client = aws_client_make(config, "lambda")
    api = http_api_find(apigw, names["websocket_api"])
    policy = json.loads(lambda_client.get_policy(FunctionName=names["lambda_function"])["Policy"])
    statement_list = [one for one in policy["Statement"] if one.get("Sid") == PERMISSION_ID_NOTIFY]
    try:
        table = dynamodb.describe_table(TableName=names["table_notify"])["Table"]
    except dynamodb.exceptions.ResourceNotFoundException:
        table = None
    if not notify_is_enabled(config):
        check(api is None and table is None and not statement_list, "no websocket api, no notify table, no permission")
        return
    check(table is not None and table["TableStatus"] == "ACTIVE" and table.get("BillingModeSummary", {}).get("BillingMode") == "PAY_PER_REQUEST",
          f"the table {names['table_notify']} is active, billed per request")
    ttl = dynamodb.describe_time_to_live(TableName=names["table_notify"])["TimeToLiveDescription"]
    check(ttl.get("TimeToLiveStatus") == "ENABLED" and ttl.get("AttributeName") == "ttl", "its rows end by themselves (time to live on ttl)")
    check(api is not None and api.get("ProtocolType") == "WEBSOCKET" and api["ApiId"] == deploy_gen.get("websocket_api_id")
          and api.get("RouteSelectionExpression") == "$request.body.action",
          f"the websocket api {names['websocket_api']} is the one config_gen.yaml names, routed by action")
    route_dict = {route["RouteKey"]: route for route in apigw.get_routes(ApiId=api["ApiId"])["Items"]}
    check(sorted(route_dict) == sorted(key for key, _is_answered in WEBSOCKET_ROUTE_LIST), f"its routes: {sorted(route_dict)}")
    for route_key, is_answered in WEBSOCKET_ROUTE_LIST:
        response_list = apigw.get_route_responses(ApiId=api["ApiId"], RouteId=route_dict[route_key]["RouteId"])["Items"]
        check(bool(response_list) == is_answered, f"  {route_key}: {'its answer goes back to the page' if is_answered else 'one way'}")
    stage_list = apigw.get_stages(ApiId=api["ApiId"])["Items"]
    check(any(stage["StageName"] == NOTIFY_STAGE and stage.get("DeploymentId") for stage in stage_list), f"the stage {NOTIFY_STAGE} is deployed")
    source_arn = f"arn:aws:execute-api:{region}:{account_id}:{api['ApiId']}/*"
    check(len(statement_list) == 1 and statement_list[0].get("Condition", {}).get("ArnLike", {}).get("AWS:SourceArn") == source_arn,
          "the websocket api may invoke the lambda")


def check_table(dynamodb, names):
    table = dynamodb.describe_table(TableName=names["table_data"])["Table"]
    check(table["TableStatus"] == "ACTIVE", "the table is active")
    check(table["KeySchema"] == [{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}], "its key is pk + sk")
    check(table.get("BillingModeSummary", {}).get("BillingMode") == "PAY_PER_REQUEST", "it is billed per request")
    check(not table.get("GlobalSecondaryIndexes") and not table.get("LocalSecondaryIndexes"), "it has no index")


def check_bucket(s3, names, name_prefix, service):
    bucket_name = names["bucket_data"]
    block = s3.get_public_access_block(Bucket=bucket_name)["PublicAccessBlockConfiguration"]
    check(all(block.get(key) for key in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")),
          "the bucket is private: every public access is blocked")
    check(s3.get_bucket_versioning(Bucket=bucket_name).get("Status") != "Enabled", "versioning is off")
    rule_list = s3.get_bucket_cors(Bucket=bucket_name)["CORSRules"]
    check(len(rule_list) == 1 and rule_list[0]["AllowedOrigins"] == ["*"] and sorted(rule_list[0]["AllowedMethods"]) == ["GET", "HEAD", "PUT"],
          "its cors lets a browser GET and PUT from any origin")
    rule_list = s3.get_bucket_lifecycle_configuration(Bucket=bucket_name)["Rules"]
    rule_by_id = {rule["ID"]: rule for rule in rule_list}
    keep_day = service["data"]["upload_keep_day"]
    check(sorted(rule_by_id) == ["abort-multipart", "expire-temp", "expire-upload"] and all(rule["Status"] == "Enabled" for rule in rule_list),
          "its lifecycle has the three rules, enabled")
    check(rule_by_id["expire-upload"]["Expiration"] == {"Days": keep_day} and rule_by_id["expire-upload"]["Filter"] == {"Prefix": "upload/"}
          and rule_by_id["expire-temp"]["Expiration"] == {"Days": keep_day} and rule_by_id["expire-temp"]["Filter"] == {"Prefix": "temp/"},
          f"upload/ and temp/ are removed after {keep_day} day(s)")
    tag_dict = {tag["Key"]: tag["Value"] for tag in s3.get_bucket_tagging(Bucket=bucket_name)["TagSet"]}
    check(tag_dict.get("name-prefix") == name_prefix, f"it is tagged with its name prefix: {tag_dict}")


def check_role(iam, names, region, account_id):
    role_name = names["lambda_role"]
    role = iam.get_role(RoleName=role_name)["Role"]
    check(role["AssumeRolePolicyDocument"] == TRUST_POLICY_LAMBDA, "its trust policy is the one of a lambda execution role, nothing else")
    check(role["Path"] == "/" and role.get("MaxSessionDuration") == 3600 and not role.get("Description")
          and "PermissionsBoundary" not in role and not role.get("Tags"),
          "path, session duration, description, boundary, tags: as iam makes a role that is given none")
    check(iam.list_role_policies(RoleName=role_name)["PolicyNames"] == [f"{role_name}-policy"], f"it has one inline policy, {role_name}-policy")
    check(iam.list_attached_role_policies(RoleName=role_name)["AttachedPolicies"] == [], "and no managed policy")
    policy = iam.get_role_policy(RoleName=role_name, PolicyName=f"{role_name}-policy")["PolicyDocument"]
    deploy_gen = deploy_gen_load()
    check(policy == role_policy_build(names, region, account_id, deploy_gen.get("websocket_api_id")),
          "the policy is the one ensure_architect.py writes")


def check_lambda(lambda_client, names, config, service_config, region, account_id, deploy_gen):
    function = lambda_client.get_function(FunctionName=names["lambda_function"])["Configuration"]
    lambda_config = config["doc_storage"]["lambda"]
    check(function["State"] == "Active" and function.get("LastUpdateStatus") == "Successful", "the lambda is active")
    check(function["Runtime"] == lambda_config["runtime"] and function["MemorySize"] == lambda_config["memory_mb"]
          and function["Timeout"] == lambda_config["timeout_sec"] and function["Handler"] == "lambda_function.lambda_handler",
          f"runtime {function['Runtime']}, {function['MemorySize']} MB, {function['Timeout']} sec: the config")
    check(function["Role"] == f"arn:aws:iam::{account_id}:role/{names['lambda_role']}", "it runs as the role of the service")
    check(function.get("Environment", {}).get("Variables") == lambda_env_build(names, service_config, deploy_gen.get("notify_endpoint")),
          "its environment is the config of the deployment")
    zip_bytes = lambda_zip_build(
        DIR_BACKEND, [PATH_ID_UTIL, PATH_USER_IDENTITY_UTIL, PATH_CLIENT_INSTANCE_UTIL, PATH_NOTIFY_CHANNEL_UTIL]
    )
    check(function["CodeSha256"] == b64encode(hashlib.sha256(zip_bytes).digest()).decode(), "its code is the backend folder as it is now")
    check(function["FunctionArn"] == deploy_gen["lambda_arn"], "config_gen.yaml names it")
    policy = json.loads(lambda_client.get_policy(FunctionName=names["lambda_function"])["Policy"])
    source_arn = f"arn:aws:execute-api:{region}:{account_id}:{deploy_gen['api_id']}/*"
    check(any(statement.get("Sid") == "apigateway-invoke" and statement.get("Condition", {}).get("ArnLike", {}).get("AWS:SourceArn") == source_arn
              for statement in policy["Statement"]), "api gateway may invoke it, from this http api")


def check_http_api(apigw, names, service, issuer, client_id_list, deploy_gen):
    api = http_api_find(apigw, names["http_api"])
    check(api is not None and api["ApiId"] == deploy_gen["api_id"] and api["ApiEndpoint"] == deploy_gen["api_endpoint"],
          f"the http api is the one config_gen.yaml names: {deploy_gen['api_endpoint']}")
    api_id = api["ApiId"]
    cors = api.get("CorsConfiguration", {})
    check(all(sorted(cors.get(key, [])) == sorted(value) if isinstance(value, list) else cors.get(key) == value for key, value in CORS_CONFIG_API.items())
          and not cors.get("AllowCredentials"), "its cors is the one of the contract")
    authorizer_list = apigw.get_authorizers(ApiId=api_id)["Items"]
    check(len(authorizer_list) == 1 and authorizer_list[0]["AuthorizerType"] == "JWT"
          and authorizer_list[0]["JwtConfiguration"] == {"Audience": client_id_list, "Issuer": issuer},
          f"one jwt authorizer: the user pool, and every app client of it ({len(client_id_list)})")
    route_dict = {route["RouteKey"]: route for route in apigw.get_routes(ApiId=api_id)["Items"]}
    check(sorted(route_dict) == sorted([ROUTE_KEY_STATUS] + ROUTE_KEY_LIST), f"its routes: {sorted(route_dict)}")
    check(route_dict[ROUTE_KEY_STATUS]["AuthorizationType"] == "NONE", f"{ROUTE_KEY_STATUS} asks no token")
    check(all(route_dict[key]["AuthorizationType"] == "JWT" and route_dict[key].get("AuthorizerId") == authorizer_list[0]["AuthorizerId"] for key in ROUTE_KEY_LIST),
          "every other route asks a token of the authorizer")
    integration_list = apigw.get_integrations(ApiId=api_id)["Items"]
    check(len(integration_list) == 1 and integration_list[0]["IntegrationUri"] == deploy_gen["lambda_arn"]
          and integration_list[0]["PayloadFormatVersion"] == "2.0", "every route goes to the lambda")
    stage = apigw.get_stage(ApiId=api_id, StageName="$default")
    setting = stage.get("DefaultRouteSettings", {})
    check(stage.get("AutoDeploy") is True and setting.get("ThrottlingRateLimit") == float(service["throttle"]["rate_limit"])
          and setting.get("ThrottlingBurstLimit") == int(service["throttle"]["burst_limit"]),
          f"the stage deploys by itself and limits the rate: {setting.get('ThrottlingRateLimit')} per sec, {setting.get('ThrottlingBurstLimit')} at once")


def main():
    parser = argparse.ArgumentParser(description="check the deployed storage service (read only)")
    parser.add_argument("parts", nargs="*", help=f"what to check, defaults to all: {', '.join(PART_LIST)}")
    args = parser.parse_args()
    part_invalid_list = [part for part in args.parts if part not in PART_LIST]
    if part_invalid_list:
        parser.error(f"invalid part: {part_invalid_list[0]!r}; choose from {', '.join(PART_LIST)}")
    part_list = args.parts or PART_LIST
    try:
        if "https" in part_list:
            check_https()
        if "resource" in part_list:
            check_resource()
    except TestFail as error:
        print(f"\nCHECK FAILED: {error}")
        denied_report()
        raise SystemExit(1)
    count_denied = denied_report()
    print(f"\nall {check_count()} checks passed" + (f"; {count_denied} aws call(s) denied, see above" if count_denied else ""))
    if count_denied:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
