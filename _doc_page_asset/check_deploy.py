# the check of the DEPLOYED asset service (ensure_architect.py must have been
# run). it only reads: nothing on aws is made or changed by it.
#
#   python3 check_deploy.py            both parts
#   python3 check_deploy.py https      what the api and the site answer over https
#   python3 check_deploy.py resource   that the stack is the one ensure_architect.py makes
#
#   https      as a page reaches the service, from another origin:
#                GET {endpoint}/status     200 without a token, the response format
#                                          { code, message, data }, the cors header, no cookie,
#                                          the user pool and the app clients of _0_auth_cognito,
#                                          the group and the limits of the config
#                the cors preflight        answered without a token: GET, POST, OPTIONS and the
#                                          headers authorization, content-type
#                no token, a bad token     http 401, with the cors header
#                the site                  https://{site domain}/: its page (200, text/html,
#                                          nosniff) once ensure_frontend.py --site placed one,
#                                          else 403 (a private bucket with nothing in it); http
#                                          is redirected to https
#   resource   every resource, read back and held against what ensure_architect.py
#              would make now from the config (describe / get calls only): the buckets
#              with their rules and policies, the share page (template/index.html), the
#              origin access control, the role with its trust and its policy, the lambda
#              with its code and environment, the http api with its cors, authorizer,
#              routes and rate limit, the site distribution, and the form of every share
#              distribution there is. a difference means the stack was changed outside the
#              scripts, or the config or the code changed since the last ensure: run
#              ensure_architect.py.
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
from urllib.request import HTTPRedirectHandler, Request, build_opener

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "backend"))

from aws_utils import (
    OAC_CONFIG_S3,
    TRUST_POLICY_LAMBDA,
    TestFail,
    check,
    check_count,
    denied_report,
    distribution_find,
    distribution_list_by_comment,
    distribution_managed_get,
    http_api_find,
    oac_find,
    step,
    step_try,
)
from config_gen import (
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_load,
    names_build,
    origin_domain_get,
    service_config_build,
    share_gen_load,
)
from ensure_architect import (
    CORS_CONFIG_API,
    CORS_RULE_SHARE,
    LIFECYCLE_RULE_LIST_SHARE,
    ROUTE_KEY_LIST,
    ROUTE_KEY_STATUS,
    lambda_env_build,
    lambda_zip_get,
    role_policy_build,
    share_bucket_policy_build,
    site_bucket_policy_build,
    site_distribution_config_build,
)
from share_cloudfront import distribution_config_build

PART_LIST = ["https", "resource"]
ORIGIN = "http://localhost:5173"
ENVELOPE_KEY_SET = {"code", "message", "data"}
KEY_TEMPLATE = "template/index.html"
CONTENT_TYPE_HTML = "text/html; charset=utf-8"


class RedirectRefuse(HTTPRedirectHandler):
    """a redirect is answered as it is, not followed."""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = build_opener(RedirectRefuse)


def http_request(url, header_dict=None, method="GET", data=None):
    """(status, headers in lower case, body text) of a request, redirects not followed."""
    request = Request(url, headers=header_dict or {}, method=method, data=data)
    try:
        with OPENER.open(request, timeout=30) as response:
            return response.status, {key.lower(): value for key, value in response.headers.items()}, response.read().decode("utf-8", "replace")
    except HTTPError as error:
        return error.code, {key.lower(): value for key, value in error.headers.items()}, error.read().decode("utf-8", "replace")


def object_exists(s3, bucket_name, key):
    try:
        s3.head_object(Bucket=bucket_name, Key=key)
        return True
    except s3.exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


# ---------------------------------------------------------------- part: https


def check_https():
    config = config_load()
    share_gen = share_gen_load()
    endpoint = share_gen["api_endpoint"]
    if not endpoint:
        raise TestFail("share.api_endpoint is empty in config_gen.yaml: run ensure_architect.py")
    cognito_gen = cognito_gen_load()

    step(f"https: GET {endpoint}/status, without a token")
    status, header_dict, body = http_request(f"{endpoint}/status", {"Origin": ORIGIN})
    answer = json.loads(body)
    check(status == 200 and header_dict.get("content-type", "").startswith("application/json"), "http 200, json")
    check(set(answer) <= ENVELOPE_KEY_SET and type(answer.get("code")) is int and answer["code"] == 0,
          f"the response format {{ code, message, data }}: keys {sorted(answer)}, code {answer.get('code')}")
    data = answer["data"]
    check(data["service"] == "asset-share" and data["contractVersion"] == 1, "service asset-share, contractVersion 1")
    check(header_dict.get("access-control-allow-origin") == "*", "the cors header allows any origin")
    check("set-cookie" not in header_dict and "access-control-allow-credentials" not in header_dict, "no cookie, no credentials")
    check(data["auth"]["userPoolId"] == cognito_gen["cognito"]["user_pool_id"] and data["auth"]["clientIdList"] == client_id_list_get(cognito_gen),
          f"it names the user pool and every app client of _0_auth_cognito ({len(data['auth']['clientIdList'])})")
    service_config = service_config_build(config, cognito_gen, names_build(config), share_gen.get("oac_id"))
    check(data["limit"] == service_config["limit"], f"its limits are the config of the deployment: {data['limit']}")
    check(data["groupRequired"] == service_config["groupAccess"], f"the group it asks for: {data['groupRequired']}")

    step("https: the cors preflight")
    status, header_dict, _body = http_request(
        f"{endpoint}/share/create",
        {"Origin": ORIGIN, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization,content-type"},
        method="OPTIONS",
    )
    check(status in (200, 204) and header_dict.get("access-control-allow-origin") == "*", f"answered without a token: http {status}")
    method_list = sorted(one.strip() for one in header_dict.get("access-control-allow-methods", "").split(","))
    header_list = sorted(one.strip().lower() for one in header_dict.get("access-control-allow-headers", "").split(","))
    check(method_list == ["GET", "OPTIONS", "POST"], f"it allows GET, POST, OPTIONS: {method_list}")
    check(header_list == ["authorization", "content-type"], f"and the headers authorization, content-type: {header_list}")

    step("https: a request without a token, or with a bad one")
    for method, path in (("GET", "/account"), ("GET", "/share/list"), ("GET", "/share/get"), ("POST", "/share/create"),
                         ("POST", "/share/revoke"), ("GET", "/nothing/here")):
        status, header_dict, body = http_request(f"{endpoint}{path}", {"Origin": ORIGIN}, method=method, data=b"{}" if method == "POST" else None)
        check(status == 401 and header_dict.get("access-control-allow-origin") == "*", f"{method} {path}: http 401, with the cors header")
    status, _header_dict, _body = http_request(f"{endpoint}/account", {"Authorization": "Bearer not.a.token", "Origin": ORIGIN})
    check(status == 401, "a token that is none: http 401")
    status, _header_dict, body = http_request(f"{endpoint}/share/create", {"Origin": ORIGIN}, method="PUT", data=b"{}")
    check(status == 404 and json.loads(body) == {"message": "Not Found"}, f"a method the api has no route for (PUT): http {status}, aws's own body")

    site_domain = share_gen.get("site_domain")
    step(f"https: the site https://{site_domain}/")
    if not site_domain:
        raise TestFail("share.site_domain is empty in config_gen.yaml: run ensure_architect.py")
    s3 = aws_client_make(config, "s3")
    is_placed = object_exists(s3, share_gen["bucket_site"], "index.html")
    status, header_dict, body = http_request(f"https://{site_domain}/")
    if is_placed:
        check(status == 200 and header_dict.get("content-type", "").startswith("text/html"), f"its page: http {status}, {header_dict.get('content-type')}")
    else:
        check(status == 403, f"no page placed yet (ensure_frontend.py --site): http {status} from the private bucket")
    check(header_dict.get("x-content-type-options") == "nosniff" and "strict-transport-security" in header_dict,
          "the security headers (nosniff, strict-transport-security)")
    status, header_dict, _body = http_request(f"http://{site_domain}/")
    check(status in (301, 302, 307, 308) and header_dict.get("location", "").startswith("https://"), f"http is redirected to https: http {status}")


# ------------------------------------------------------------- part: resource


def check_resource():
    config = config_load()
    names = names_build(config)
    cognito_gen = cognito_gen_load()
    names["table_user"] = cognito_gen["user_table"]["table_name"]
    region = config["aws"]["region_name"]
    share = config["share"]
    account_id = aws_client_make(config, "sts").get_caller_identity()["Account"]
    share_gen = share_gen_load()
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")

    step(f"resource: the share bucket {names['bucket_share']}")
    step_try("read the share bucket and its rules", check_share_bucket, s3, names, config["name_prefix"], account_id)
    step(f"resource: the site bucket {names['bucket_site']}")
    step_try("read the site bucket", check_site_bucket, s3, names, config["name_prefix"], share_gen)
    step(f"resource: the origin access control {names['oac']}")
    step_try("read the origin access control", check_oac, cloudfront, names, share_gen)
    step(f"resource: the role {names['lambda_role']}")
    step_try("read the role and its policy", check_role, aws_client_make(config, "iam"), names, region, account_id)
    step(f"resource: the lambda {names['lambda_function']}")
    step_try(
        "read the lambda", check_lambda, aws_client_make(config, "lambda"), names, config,
        service_config_build(config, cognito_gen, names, share_gen.get("oac_id")), region, account_id, share_gen,
    )
    step(f"resource: the http api {names['http_api']}")
    step_try(
        "read the http api", check_http_api, aws_client_make(config, "apigatewayv2"), names, share,
        f"https://cognito-idp.{region}.amazonaws.com/{cognito_gen['cognito']['user_pool_id']}",
        client_id_list_get(cognito_gen), share_gen,
    )
    step(f"resource: the site distribution {names['site_comment']}")
    step_try("read the site distribution", check_site_distribution, cloudfront, names, config, share_gen)
    step(f"resource: the share distributions {names['share_comment_prefix']}*")
    step_try("read the share distributions", check_share_distribution_list, cloudfront, names, config, share_gen)


def check_bucket_private(s3, bucket_name, name_prefix):
    block = s3.get_public_access_block(Bucket=bucket_name)["PublicAccessBlockConfiguration"]
    check(all(block.get(key) for key in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")),
          "the bucket is private: every public access is blocked")
    check(s3.get_bucket_versioning(Bucket=bucket_name).get("Status") != "Enabled", "versioning is off")
    tag_dict = {tag["Key"]: tag["Value"] for tag in s3.get_bucket_tagging(Bucket=bucket_name)["TagSet"]}
    check(tag_dict.get("name-prefix") == name_prefix, f"it is tagged with its name prefix: {tag_dict}")


def check_share_bucket(s3, names, name_prefix, account_id):
    bucket_name = names["bucket_share"]
    check_bucket_private(s3, bucket_name, name_prefix)
    rule_list = s3.get_bucket_cors(Bucket=bucket_name)["CORSRules"]
    rule_list = [{key: value for key, value in rule.items() if key != "ID"} for rule in rule_list]
    check(rule_list == [CORS_RULE_SHARE], "its cors lets a browser PUT, GET, HEAD from any origin")
    rule_list = s3.get_bucket_lifecycle_configuration(Bucket=bucket_name)["Rules"]
    check(rule_list == LIFECYCLE_RULE_LIST_SHARE, "its lifecycle removes unfinished multipart uploads after 1 day")
    policy = json.loads(s3.get_bucket_policy(Bucket=bucket_name)["Policy"])
    check(policy == share_bucket_policy_build(bucket_name, account_id),
          "its policy: cloudfront reads share/ only, for a distribution of this account")
    head = s3.head_object(Bucket=bucket_name, Key=KEY_TEMPLATE) if object_exists(s3, bucket_name, KEY_TEMPLATE) else None
    check(head is not None and head.get("ContentType") == CONTENT_TYPE_HTML,
          f"the share page is placed: {KEY_TEMPLATE}, {CONTENT_TYPE_HTML}" if head else f"the share page {KEY_TEMPLATE} is not placed: run ensure_frontend.py")
    print(f"  ({len(s3.list_objects_v2(Bucket=bucket_name, Prefix='record/').get('Contents', []))} record(s) of shares)")


def check_site_bucket(s3, names, name_prefix, share_gen):
    bucket_name = names["bucket_site"]
    check_bucket_private(s3, bucket_name, name_prefix)
    policy = json.loads(s3.get_bucket_policy(Bucket=bucket_name)["Policy"])
    check(policy == site_bucket_policy_build(bucket_name, share_gen["site_distribution_arn"]),
          "its policy: the site distribution reads it, nothing else")
    print(f"  (index.html {'placed' if object_exists(s3, bucket_name, 'index.html') else 'not placed yet: ensure_frontend.py --site'})")


def check_oac(cloudfront, names, share_gen):
    item = oac_find(cloudfront, names["oac"])
    check(item is not None and item["Id"] == share_gen["oac_id"], "it exists, and config_gen.yaml names it")
    check(all(item.get(key) == value for key, value in OAC_CONFIG_S3.items()), "for s3 origins, signing every request with sigv4")


def check_role(iam, names, region, account_id):
    role_name = names["lambda_role"]
    role = iam.get_role(RoleName=role_name)["Role"]
    check(role["AssumeRolePolicyDocument"] == TRUST_POLICY_LAMBDA, "its trust policy is the one of a lambda execution role, nothing else")
    check(iam.list_role_policies(RoleName=role_name)["PolicyNames"] == [f"{role_name}-policy"], f"it has one inline policy, {role_name}-policy")
    check(iam.list_attached_role_policies(RoleName=role_name)["AttachedPolicies"] == [], "and no managed policy")
    policy = iam.get_role_policy(RoleName=role_name, PolicyName=f"{role_name}-policy")["PolicyDocument"]
    check(policy == role_policy_build(names, region, account_id), "the policy is the one ensure_architect.py writes")


def check_lambda(lambda_client, names, config, service_config, region, account_id, share_gen):
    function = lambda_client.get_function(FunctionName=names["lambda_function"])["Configuration"]
    lambda_config = config["share"]["lambda"]
    check(function["State"] == "Active" and function.get("LastUpdateStatus") == "Successful", "the lambda is active")
    check(function["Runtime"] == lambda_config["runtime"] and function["MemorySize"] == lambda_config["memory_mb"]
          and function["Timeout"] == lambda_config["timeout_sec"] and function["Handler"] == "lambda_function.lambda_handler",
          f"runtime {function['Runtime']}, {function['MemorySize']} MB, {function['Timeout']} sec: the config")
    check(function["Role"] == f"arn:aws:iam::{account_id}:role/{names['lambda_role']}", "it runs as the role of the service")
    check(function.get("Environment", {}).get("Variables") == lambda_env_build(names, service_config), "its environment is the config of the deployment")
    check(function["CodeSha256"] == b64encode(hashlib.sha256(lambda_zip_get()).digest()).decode(), "its code is the backend folder as it is now")
    check(function["FunctionArn"] == share_gen["lambda_arn"], "config_gen.yaml names it")
    policy = json.loads(lambda_client.get_policy(FunctionName=names["lambda_function"])["Policy"])
    source_arn = f"arn:aws:execute-api:{region}:{account_id}:{share_gen['api_id']}/*"
    check(any(statement.get("Sid") == "apigateway-invoke" and statement.get("Condition", {}).get("ArnLike", {}).get("AWS:SourceArn") == source_arn
              for statement in policy["Statement"]), "api gateway may invoke it, from this http api")


def check_http_api(apigw, names, share, issuer, client_id_list, share_gen):
    api = http_api_find(apigw, names["http_api"])
    check(api is not None and api["ApiId"] == share_gen["api_id"] and api["ApiEndpoint"] == share_gen["api_endpoint"],
          "the http api is the one config_gen.yaml names")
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
    check(len(integration_list) == 1 and integration_list[0]["IntegrationUri"] == share_gen["lambda_arn"]
          and integration_list[0]["PayloadFormatVersion"] == "2.0", "every route goes to the lambda")
    stage = apigw.get_stage(ApiId=api_id, StageName="$default")
    setting = stage.get("DefaultRouteSettings", {})
    check(stage.get("AutoDeploy") is True and setting.get("ThrottlingRateLimit") == float(share["throttle"]["rate_limit"])
          and setting.get("ThrottlingBurstLimit") == int(share["throttle"]["burst_limit"]),
          f"the stage deploys by itself and limits the rate: {setting.get('ThrottlingRateLimit')} per sec, {setting.get('ThrottlingBurstLimit')} at once")


def check_site_distribution(cloudfront, names, config, share_gen):
    summary = distribution_find(cloudfront, names["site_comment"])
    check(summary is not None and summary["Id"] == share_gen["site_distribution_id"] and summary["DomainName"] == share_gen["site_domain"],
          "it exists, and config_gen.yaml names it")
    fetched = cloudfront.get_distribution_config(Id=summary["Id"])["DistributionConfig"]
    managed = distribution_managed_get(fetched)
    managed_expected = distribution_managed_get(site_distribution_config_build(names, config, share_gen["oac_id"])(fetched["CallerReference"]))
    key_diff_list = [key for key in managed_expected if managed.get(key) != managed_expected[key]]
    check(not key_diff_list, "the form ensure_architect.py makes: the site bucket through the origin access control, CachingOptimized, "
          "https, SecurityHeadersPolicy, index.html" + (f"; differs in {key_diff_list}" if key_diff_list else ""))
    print(f"  ({summary['Status']}, {'enabled' if summary['Enabled'] else 'disabled'})")
    check(summary["Enabled"], "it is enabled")
    tag_dict = {tag["Key"]: tag["Value"] for tag in cloudfront.list_tags_for_resource(Resource=summary["ARN"])["Tags"].get("Items") or []}
    check(tag_dict.get("name-prefix") == config["name_prefix"], f"it is tagged with its name prefix: {tag_dict}")


def check_share_distribution_list(cloudfront, names, config, share_gen):
    """the distribution of every share there is, in the form the lambda makes."""
    found_list = distribution_list_by_comment(cloudfront, lambda comment: comment.startswith(names["share_comment_prefix"]))
    if not found_list:
        print("  (no share is published)")
        return
    origin_domain = origin_domain_get(names["bucket_share"], config["aws"]["region_name"])
    for summary in found_list:
        share_id = summary["Comment"][len(names["share_comment_prefix"]):]
        fetched = cloudfront.get_distribution_config(Id=summary["Id"])["DistributionConfig"]
        managed = distribution_managed_get(fetched)
        managed_expected = distribution_managed_get(distribution_config_build(
            summary["Comment"], fetched["CallerReference"], origin_domain, f"/share/{share_id}",
            share_gen["oac_id"], config["share"]["cloudfront"]["price_class"],
        ))
        key_diff_list = [key for key in managed_expected if key != "Enabled" and managed.get(key) != managed_expected[key]]
        check(not key_diff_list, f"{summary['Id']} (share {share_id}, {summary['Status']}, {'enabled' if summary['Enabled'] else 'disabled'}): "
              "the form of a share" + (f"; differs in {key_diff_list}" if key_diff_list else ""))


def main():
    parser = argparse.ArgumentParser(description="check the deployed asset service (read only)")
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
