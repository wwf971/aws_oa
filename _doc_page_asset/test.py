# test of the share service. the contract is exercised by flows (test_flow.py,
# route by route); the items say where they run:
#
#   local    (default) no aws at all: the service on in-memory stand-ins of the
#            bucket and of cloudfront (test_memory.py), then the public links of a
#            canvas (test_link.py: the link service on in-memory stand-ins of its
#            table and scheduler, over the real storage service of
#            /_doc_page_storage in memory, through its peer door). every route and every
#            state (cloudfront's minutes are a call there), the answer shapes of
#            the contract, the paths, sizes, limits and states that are refused,
#            a step of aws that fails, cloudfront in states the service did not
#            make, the lambda handler without its environment. fast: what to run
#            while changing the backend.
#   backend  a TEMPORARY stack on aws, under the prefix {prefix}-temp-{timestamp}:
#            the share bucket (cors, lifecycle, policy), the origin access
#            control, a user table of its own, the lambda (no http api: the
#            lambda is invoked with the events api gateway would hand it, with
#            fabricated authorizer claims). one real share is created, its files
#            PUT over https to the signed urls, published through a real
#            distribution (deploying), then revoked: its files are gone, its
#            distribution is disabled, an invalidation is made. then every temp
#            resource is removed but two: the disabled distribution and the
#            origin access control it names, which cloudfront lets go only once
#            it has deployed the disabling (minutes): `test.py --clean` finds and
#            finishes them.
#            with --ready the test waits until cloudfront has deployed the share
#            (minutes) and reads it over https as anyone holding the link would,
#            before revoking it.
#            the users are fabricated: the temp stack has its own user table (the
#            schema of the one of _0_auth_cognito), so no real account is touched
#            and no cognito user is needed.
#            exception to the from-zero rule: the lambda execution role has a
#            STABLE name ({prefix}-temp-stable--api-role, with the -temp- marker
#            so --clean finds it) and is kept across runs
#            (/doc/aws_oa_impl.md#iam-propagation); only its inline policy is
#            rewritten each run for the current temp resources.
#   api      the DEPLOYED http api (ensure_architect.py must have been run), over
#            https: the https part of check_deploy.py.
#   link     the public links of the DEPLOYED service over https (test_link.py
#            flow_link_live), as a page and a visitor reach them: a throwaway account
#            of the user pool (groups doc-storage, asset-service) keeps a small drive
#            at the storage service, issues a link of a canvas, and the visitor door is
#            read and written through it without an account; a validity of a minute is
#            waited for (two to three minutes in all). the account, its links, its
#            space and its rows of the user table are removed at the end, also when
#            a check failed.
#
# everything on aws is made and removed by this script and ensure_architect.py
# (the temp stack through the same functions as the real one); an aws call
# denied to the deploying iam user is listed at the end with the iam policy to
# attach (exit code 2).
#
# run the default item:   python3 test.py
# run selected items:     python3 test.py backend [--ready]
#                         python3 test.py local api
# clean test residue:     python3 test.py --clean      (waits for cloudfront: minutes)
# clean old-prefix residue:
#                         python3 test.py --clean --assume-prefix old-prefix

import argparse
import base64
import contextlib
import gzip
import io
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "backend"))
sys.path.insert(0, str(DIR_SELF.parent / "aws_utils"))

from aws_utils import (
    TestFail,
    bucket_delete,
    bucket_policy_ensure,
    check,
    check_count,
    denied_record,
    denied_report,
    distribution_list_by_comment,
    distribution_list_delete,
    id_ms48_generate,
    lambda_delete,
    lambda_log_group_delete,
    lambda_role_delete,
    oac_delete,
    oac_ensure,
    oac_find,
    step,
    table_delete,
    table_ensure,
    timestamp_resource_make,
    user_ensure,
)
from botocore.exceptions import ClientError
from config_gen import (
    aws_client_make,
    cognito_gen_load,
    config_load,
    names_build,
    service_config_build,
)
from test_flow import (
    AUTH_TIME_SEC,
    GROUP_ACCESS,
    LIMIT_TEST,
    TEMPLATE_CONTENT_TYPE,
    TEMPLATE_HTML,
    URL_PUT_EXPIRE_SEC_TEST,
    FlowEnv,
    envelope_problem_get,
    flow_backend,
    flow_backend_revoke,
    flow_local,
    share_ok,
)

ITEM_LIST = ["local", "backend", "api", "link"]
ITEM_LIST_DEFAULT = ["local"]

# the role is reused, with its inline policy rewritten for the temp
# resources of this run; granting is quick, but not instant
IAM_PROPAGATE_SEC = 10
# how long --ready waits for cloudfront to deploy the share
READY_WAIT_SEC = 1500
READY_POLL_SEC = 20

# the people of the flow: two accounts in the group, a token without the
# group, an account turned off, an account the flow requires MFA of and
# lifts it again, and claims no token has, on which the service itself fails
# (a failure nobody foresaw, made on purpose)
USER_NAME_LIST = ["a", "b", "nogroup", "disabled", "mfa", "broken"]


def claims_build(user_name, sub):
    """the claims of an access token, as the jwt authorizer of api gateway
    hands them to the lambda (every claim as text: a list claim arrives as
    "[a b]", a number such as auth_time as its digits)."""
    claims = {
        "sub": sub,
        "username": f"test-{user_name}",
        "token_use": "access",
        "auth_time": str(AUTH_TIME_SEC),
        "cognito:groups": "[other]" if user_name == "nogroup" else f"[{GROUP_ACCESS} other]",
    }
    if user_name == "broken":
        # groups that are neither a text nor a list: reading them raises
        claims["cognito:groups"] = 5
    return claims


def service_config_test_build(service_config):
    """the config of a stack under test: the small limits of the flow."""
    service_config = dict(service_config)
    service_config["groupAccess"] = GROUP_ACCESS
    service_config["limit"] = dict(LIMIT_TEST)
    service_config["urlPutExpireSec"] = URL_PUT_EXPIRE_SEC_TEST
    return service_config


def test_run(args):
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    if args.clean:
        test_resources_clean(config)
        return
    item_list = args.items or ITEM_LIST_DEFAULT
    if "local" in item_list:
        test_local()
    if "api" in item_list:
        test_api()
    if "link" in item_list:
        from test_link import flow_link_live

        flow_link_live(config)
    if "backend" in item_list:
        test_backend(config, args.ready)
    denied_count = denied_report()
    print(f"\nall {check_count()} checks passed" + (f"; {denied_count} aws call(s) denied, see above" if denied_count else ""))
    if denied_count:
        raise SystemExit(2)


# ---------------------------------------------------------------- item: local


class FlowEnvLocal(FlowEnv):
    """the service on in-memory stand-ins; a request and its answer still
    pass through json, as over the wire."""

    is_local = True

    def __init__(self):
        from share_service import ShareService
        from test_memory import MemoryBucket, MemoryCloudFront

        self.bucket = MemoryBucket()
        self.cloudfront = MemoryCloudFront()
        self.claims_by_user = {name: claims_build(name, f"sub-{name}") for name in USER_NAME_LIST}
        self.user_by_sub = user_by_sub = {
            f"sub-{name}": {
                "user_id": f"user{index}000000000000", "name": f"Test {name}", "username": f"test-{name}",
                "status": "disabled" if name == "disabled" else "active",
            }
            for index, name in enumerate(USER_NAME_LIST)
        }
        self.service_config = service_config_test_build({
            "auth": {"kind": "cognito", "region": "local", "userPoolId": "local_pool", "clientIdList": ["local-client"]},
            "namePrefix": "local-2026-asset-service",
            "distribution": {
                "originDomain": "local-2026-asset-service--share.s3.local.amazonaws.com",
                "oacId": "E2LOCALOAC0000",
                "priceClass": "PriceClass_200",
            },
        })
        self.service = ShareService(
            self.bucket, self.cloudfront, self.service_config,
            group_list_get=lambda claims: claims.get("cognito:groups", "").strip("[]").split(),
            user_get=lambda claims: user_by_sub[claims["sub"]],
            id_make=lambda is_used: id_ms48_generate(is_used),
        )
        self.object_put("template/index.html", TEMPLATE_HTML, TEMPLATE_CONTENT_TYPE)

    def call(self, method, path, args=None, user="a"):
        args = json.loads(json.dumps(args if args is not None else {}))
        query = {key: str(value) for key, value in args.items()} if method == "GET" and isinstance(args, dict) else {}
        # the service prints the trace of a failure nobody foresaw; the ones
        # the flow makes on purpose are not shown
        with contextlib.redirect_stderr(io.StringIO() if user == "broken" else sys.stderr):
            status, answer = self.service.request(
                method, path, query, args if method != "GET" else {}, self.claims_by_user.get(user)
            )
        return status, json.loads(json.dumps(answer))

    def upload(self, url, header_map, data):
        return self.bucket.url_put_send(url, header_map, data)

    def object_key_list(self, prefix=""):
        return self.bucket.key_list(prefix)

    def object_get(self, key):
        one = self.bucket.object_by_key.get(key)
        return {"data": one["data"], "contentType": one["contentType"]} if one else None

    def object_put(self, key, data, content_type):
        self.bucket.put(key, data, content_type)

    def distribution_view(self, distribution_id):
        distribution = self.cloudfront.distribution_by_id.get(distribution_id)
        if distribution is None:
            return None
        return {
            "config": distribution["config"], "tagDict": distribution["tagDict"],
            "isEnabled": distribution["config"]["Enabled"], "status": distribution["status"],
        }

    def invalidation_path_list(self, distribution_id):
        return [one["pathList"] for one in self.cloudfront.invalidation_list if one["distributionId"] == distribution_id]

    def profile_set(self, user, field_dict):
        self.user_by_sub[self.claims_by_user[user]["sub"]].update(field_dict)


def test_local():
    step("local: the contract flow against the service on in-memory stand-ins")
    flow_local(FlowEnvLocal())
    test_local_door()
    # the public links of a canvas (doc/link-contract.md): the link service on in-memory
    # stand-ins, over the real storage service in memory (test_link.py)
    from test_link import flow_link_local

    flow_link_local()


def test_local_door():
    """the handler of the lambda, run here without its environment: the
    making of the service fails (no bucket is named), and the answer is still
    in the response format."""
    step("local: the lambda handler answers in the response format when the service cannot even be made")
    import lambda_function

    def handler_answer(event):
        with contextlib.redirect_stderr(io.StringIO()):
            response = lambda_function.lambda_handler(event, None)
        answer = json.loads(response["body"])
        problem = envelope_problem_get(response["statusCode"], answer)
        if problem:
            raise TestFail(f"the event {event} is not answered as {{ code, message, data }}: {problem}: {answer}")
        return response["statusCode"], answer

    status, answer = handler_answer({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/status"})
    check(status == 500 and answer["code"] < 0 and answer["message"] == "the service failed: KeyError",
          f"no environment: http 500, code {answer['code']}, \"{answer['message']}\"")
    status, answer = handler_answer({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/share/create", "body": "{not json"})
    check(status == 400 and answer["code"] == -1, "a body that is not json: -1 / http 400")
    for event in ([], "text", None, {"headers": 5}):
        status, answer = handler_answer(event)
        check(status == 500 and answer["code"] < 0, f"the event {json.dumps(event)}: http 500, code {answer['code']}")


def test_api():
    """the deployed http api over https: the https part of check_deploy.py."""
    from check_deploy import check_https

    check_https()


# -------------------------------------------------------------- item: backend


def http_request(url, header_dict=None, method="GET", data=None):
    """(status, headers in lower case, body bytes) of a request over https."""
    request = Request(url, headers=header_dict or {}, method=method, data=data)
    try:
        with urlopen(request, timeout=60) as response:
            return response.status, {key.lower(): value for key, value in response.headers.items()}, response.read()
    except HTTPError as error:
        return error.code, {key.lower(): value for key, value in error.headers.items()}, error.read()


class FlowEnvAws(FlowEnv):
    """the temp stack: requests are invocations of the temp lambda with the
    event api gateway would hand it; the signed urls are used over https."""

    def __init__(self, clients, names, claims_by_user, service_config):
        self.lambda_client = clients["lambda"]
        self.s3 = clients["s3"]
        self.cloudfront = clients["cloudfront"]
        self.dynamodb = clients["dynamodb"]
        self.names = names
        self.claims_by_user = claims_by_user
        self.service_config = service_config

    def invoke(self, event):
        response = self.lambda_client.invoke(
            FunctionName=self.names["lambda_function"], InvocationType="RequestResponse", Payload=json.dumps(event).encode(),
        )
        payload = json.loads(response["Payload"].read())
        if response.get("FunctionError") or not isinstance(payload, dict) or "statusCode" not in payload:
            raise TestFail(f"the lambda let its own error shape out for the event {json.dumps(event)[:200]}: {payload}")
        return payload

    def call(self, method, path, args=None, user="a", header_dict=None):
        event = {
            "version": "2.0",
            "rawPath": path,
            "headers": header_dict or {},
            "requestContext": {"http": {"method": method, "path": path}},
        }
        if user is not None:
            event["requestContext"]["authorizer"] = {"jwt": {"claims": self.claims_by_user[user]}}
        if method == "GET":
            event["queryStringParameters"] = {key: str(value) for key, value in (args or {}).items()}
        else:
            event["body"] = json.dumps(args if args is not None else {})
        payload = self.invoke(event)
        body = payload["body"]
        if payload.get("isBase64Encoded"):
            body = gzip.decompress(base64.b64decode(body)).decode("utf-8")
        return payload["statusCode"], json.loads(body)

    def upload(self, url, header_map, data):
        status, _header_dict, _body = http_request(url, header_map, "PUT", data)
        return status

    def object_key_list(self, prefix=""):
        key_list = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.names["bucket_share"], Prefix=prefix):
            key_list.extend(one["Key"] for one in page.get("Contents", []))
        return sorted(key_list)

    def object_get(self, key):
        try:
            answer = self.s3.get_object(Bucket=self.names["bucket_share"], Key=key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                return None
            raise
        return {"data": answer["Body"].read(), "contentType": answer.get("ContentType")}

    def object_put(self, key, data, content_type):
        self.s3.put_object(Bucket=self.names["bucket_share"], Key=key, Body=data, ContentType=content_type, CacheControl="no-cache")

    def distribution_view(self, distribution_id):
        try:
            answer = self.cloudfront.get_distribution(Id=distribution_id)
        except self.cloudfront.exceptions.NoSuchDistribution:
            return None
        distribution = answer["Distribution"]
        tag_list = self.cloudfront.list_tags_for_resource(Resource=distribution["ARN"])["Tags"].get("Items") or []
        return {
            "config": distribution["DistributionConfig"], "tagDict": {tag["Key"]: tag["Value"] for tag in tag_list},
            "isEnabled": distribution["DistributionConfig"]["Enabled"], "status": distribution["Status"],
        }

    def invalidation_path_list(self, distribution_id):
        path_list_list = []
        for item in self.cloudfront.list_invalidations(DistributionId=distribution_id)["InvalidationList"].get("Items") or []:
            batch = self.cloudfront.get_invalidation(DistributionId=distribution_id, Id=item["Id"])["Invalidation"]["InvalidationBatch"]
            path_list_list.append(batch["Paths"].get("Items") or [])
        return path_list_list

    def profile_set(self, user, field_dict):
        user_profile_set(self.dynamodb, self.names["table_user"], self.claims_by_user[user], field_dict)


def names_temp_build(config, prefix_temp):
    names = names_build({"name_prefix": prefix_temp})
    names["table_user"] = f"{prefix_temp}--user"
    # the execution role keeps a stable name and is reused across runs
    names["lambda_role"] = f"{config['name_prefix']}-temp-stable--api-role"
    return names


def user_table_temp_ensure(dynamodb, table_name):
    """a user table of its own for the temp stack, with the schema of the one
    of _0_auth_cognito (ensure_user_table.py: PK user_id, SK auth_id, a
    KEYS_ONLY gsi on auth_id), so the fabricated users of the test never
    reach the real one."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "user_id", "AttributeType": "S"},
            {"AttributeName": "auth_id", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "user_id", "KeyType": "HASH"},
            {"AttributeName": "auth_id", "KeyType": "RANGE"},
        ],
        gsi_list=[
            {
                "IndexName": "gsi_auth_id",
                "KeySchema": [{"AttributeName": "auth_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )


def user_profile_set(dynamodb, table_name, claims, field_dict):
    """fields of the profile row of a fabricated user in the temp user
    table, written as the account service writes them: status (text),
    mfa_required (bool), mfa_required_time and mfa_enabled_time (unix ms; 0
    removes it). the user is made when the table does not know it yet. the
    lambda reads the row for every request, so a change shows at the next one."""
    profile, _is_created = user_ensure(dynamodb, table_name, "cognito", claims["sub"], username=claims["username"])
    name_dict, value_dict, set_list, remove_list = {}, {}, [], []
    for key, value in field_dict.items():
        name_dict[f"#{key}"] = key
        if isinstance(value, bool):
            value_dict[f":{key}"] = {"BOOL": value}
        elif key.endswith("_time") and value:
            value_dict[f":{key}"] = {"N": str(value)}
        elif key.endswith("_time"):
            remove_list.append(f"#{key}")
            continue
        else:
            value_dict[f":{key}"] = {"S": value}
        set_list.append(f"#{key} = :{key}")
    expression = ""
    if set_list:
        expression += "SET " + ", ".join(set_list)
    if remove_list:
        expression += " REMOVE " + ", ".join(remove_list)
    params = {"ExpressionAttributeValues": value_dict} if value_dict else {}
    dynamodb.update_item(
        TableName=table_name,
        Key={"user_id": {"S": profile["user_id"]}, "auth_id": {"S": "profile"}},
        UpdateExpression=expression.strip(),
        ExpressionAttributeNames=name_dict,
        **params,
    )


def test_backend(config, is_ready_waited):
    """create the temp architecture from zero -> one share published and
    revoked through the temp lambda -> remove what cloudfront lets go now."""
    from ensure_architect import (
        api_lambda_ensure,
        api_role_ensure,
        share_bucket_ensure,
        share_bucket_policy_build,
    )

    prefix_temp = f"{config['name_prefix']}-temp-{timestamp_resource_make()}"
    names = names_temp_build(config, prefix_temp)
    region = config["aws"]["region_name"]
    clients = {name: aws_client_make(config, name) for name in ("dynamodb", "iam", "lambda", "logs", "s3", "sts", "cloudfront")}

    temp_resources_absent_check(clients, names)
    sub_suffix = timestamp_resource_make()
    claims_by_user = {name: claims_build(name, f"test-{name}-{sub_suffix}") for name in USER_NAME_LIST}
    distribution_id = None
    try:
        step(f"backend: create temp architecture, prefix {prefix_temp}")
        account_id = clients["sts"].get_caller_identity()["Account"]
        user_table_temp_ensure(clients["dynamodb"], names["table_user"])
        share_bucket_ensure(clients["s3"], names["bucket_share"], region, prefix_temp)
        bucket_policy_ensure(clients["s3"], names["bucket_share"], share_bucket_policy_build(names["bucket_share"], account_id))
        oac_id = oac_ensure(clients["cloudfront"], names["oac"])
        service_config = service_config_test_build(service_config_build(config, cognito_gen_load(), names, oac_id))
        service_config["namePrefix"] = prefix_temp
        role_arn = api_role_ensure(clients["iam"], names, region, account_id)
        # on the first run ever the role is made here: the creation of the
        # lambda is tried again until lambda can assume it (minutes)
        api_lambda_ensure(clients["lambda"], names, config, role_arn, service_config)
        clients["lambda"].get_waiter("function_active_v2").wait(FunctionName=names["lambda_function"])
        user_profile_set(clients["dynamodb"], names["table_user"], claims_by_user["disabled"], {"status": "disabled"})
        clients["s3"].put_object(
            Bucket=names["bucket_share"], Key="template/index.html", Body=TEMPLATE_HTML,
            ContentType=TEMPLATE_CONTENT_TYPE, CacheControl="no-cache",
        )
        # the reused role had its inline policy rewritten above for the temp
        # resources of this run; give iam a moment to propagate it
        time.sleep(IAM_PROPAGATE_SEC)

        env = FlowEnvAws(clients, names, claims_by_user, service_config)
        test_lambda_door(env)
        state = flow_backend(env)
        distribution_id = state["share"]["distributionId"]
        if is_ready_waited:
            share_ready_read(env, state)
        flow_backend_revoke(env, state)
        if is_ready_waited:
            share_revoked_read(env, state)
    finally:
        step("backend: remove temp architecture")
        error_list = temp_resource_set_delete(clients, names)
        if distribution_id:
            print(f"  left for `test.py --clean`: the disabled distribution {distribution_id} and the origin access control "
                  f"{names['oac']} it names (cloudfront deletes a distribution once it has deployed its disabling: minutes)")
        else:
            resource_list_delete([(oac_delete, clients["cloudfront"], names["oac"])])
        if error_list and sys.exc_info()[0] is None:
            raise error_list[0]


def test_lambda_door(env):
    """what the lambda does around the service: the event of api gateway in,
    an http response out."""
    step("backend: the lambda")
    status, answer = env.call("GET", "/status", user=None)
    check(status == 200 and answer["code"] == 0, f"the temp lambda answers GET /status: {answer.get('code')}")

    def event_answer(event):
        payload = env.invoke(event)
        answer = json.loads(payload["body"])
        problem = envelope_problem_get(payload["statusCode"], answer)
        if problem:
            raise TestFail(f"the event {event} is not answered as {{ code, message, data }}: {problem}: {answer}")
        return payload, answer

    event = {"version": "2.0", "rawPath": "/share/create", "body": "{not json", "requestContext": {
        "http": {"method": "POST"}, "authorizer": {"jwt": {"claims": env.claims_by_user["a"]}}}}
    payload, answer = event_answer(event)
    check(payload["statusCode"] == 400 and answer["code"] == -1, "a body that is not json: -1 / http 400, in the response format")
    check(payload["headers"]["content-type"].startswith("application/json"), "answers are json")
    for event in ({}, [], "text", None, {"requestContext": "text"}, {"requestContext": {"http": {"method": "POST"}}, "body": 5},
                  {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/account", "headers": "text"},
                  {"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": "text"}}}, "rawPath": "/account"}):
        payload, answer = event_answer(event)
        check(answer["code"] < 0 and payload["statusCode"] >= 400,
              f"the event {json.dumps(event)[:60]}: http {payload['statusCode']}, code {answer['code']}, in the response format")
    payload, answer = event_answer({"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": env.claims_by_user["broken"]}}},
                                    "rawPath": "/account"})
    check(payload["statusCode"] == 500 and answer["code"] < 0 and answer["message"].startswith("the service failed"),
          f"a failure inside the service: http 500, code {answer['code']}, \"{answer['message']}\"")


def share_ready_read(env, state):
    """--ready: wait until cloudfront has deployed the share, then read it
    over https as anyone with the link."""
    share = state["share"]
    step(f"backend: wait until cloudfront has deployed {share['distributionId']} (minutes)")
    time_end = time.time() + READY_WAIT_SEC
    while share["state"] != "ready":
        if time.time() > time_end:
            raise TestFail(f"the share is not ready after {READY_WAIT_SEC} sec: {share['state']}")
        time.sleep(READY_POLL_SEC)
        share = share_ok(env, "GET", "/share/get", {"shareId": share["shareId"]}, "get")
        print(f"  {share['state']}")
    state["share"] = share
    url = share["url"]
    step(f"backend: the share over https, without a token: {url}")
    status, header_dict, body = http_request(url)
    check(status == 200 and body == TEMPLATE_HTML and header_dict.get("content-type") == TEMPLATE_CONTENT_TYPE,
          f"/ is the share page, text/html: http {status}")
    check(header_dict.get("x-content-type-options") == "nosniff", "served with X-Content-Type-Options: nosniff")
    type_by_path = {"share.json": "application/json", "cipher/aes-gcm-password.js": "text/plain; charset=utf-8", "data/blob-1": "application/octet-stream"}
    for path, content_type in type_by_path.items():
        status, header_dict, body = http_request(f"{url}{path}")
        check(status == 200 and body == state["fileDict"][path] and header_dict.get("content-type") == content_type
              and header_dict.get("x-content-type-options") == "nosniff", f"/{path}: http {status}, {header_dict.get('content-type')}, nosniff")
    status, _header_dict, _body = http_request(f"{url}nothing/here")
    check(status in (403, 404), f"a path the share does not have: http {status}")
    from check_deploy import http_request as http_request_unredirected

    status, header_dict, _body = http_request_unredirected(url.replace("https://", "http://"))
    check(status in (301, 302, 307, 308) and header_dict.get("location", "").startswith("https://"),
          f"http is redirected to https: http {status}")


def share_revoked_read(env, state):
    """--ready: once revoked, the files are gone from the origin and the
    edges are told to forget them: the link serves nothing."""
    url = state["share"]["url"]
    step("backend: the share over https once revoked (the invalidation takes a moment)")
    time_end = time.time() + 300
    while True:
        status, _header_dict, _body = http_request(f"{url}share.json")
        if status in (403, 404) or time.time() > time_end:
            break
        time.sleep(10)
    check(status in (403, 404), f"share.json is no longer served: http {status}")


# ------------------------------------------------------------ cleanup helpers


def resource_list_delete(operation_list):
    """try every delete even if one fails, so one failure does not prevent
    the cleanup of the rest. operation_list: [(delete function, client,
    resource name)]. a delete denied to the deploying iam user is recorded
    (reported at the end) and the resource left behind; any other failure is
    returned."""
    error_list = []
    for operation, client, resource_name in operation_list:
        try:
            operation(client, resource_name)
        except Exception as error:
            text_need = f"remove a test resource: {operation.__name__} {resource_name}"
            if isinstance(error, ClientError) and denied_record(error, text_need):
                continue
            error_list.append(error)
            print(f"cleanup failed for {resource_name}: {error}")
    return error_list


def temp_resource_set_delete(clients, names):
    """the temp stack of one run, but the distribution and the origin access
    control (see the head of this file) and the execution role (reused across
    runs); --clean removes them together with everything else."""
    return resource_list_delete([
        (lambda_delete, clients["lambda"], names["lambda_function"]),
        (lambda_log_group_delete, clients["logs"], names["lambda_function"]),
        (table_delete, clients["dynamodb"], names["table_user"]),
        (bucket_delete, clients["s3"], names["bucket_share"]),
    ])


def test_resources_clean(config):
    """locate test resources by the configured prefix + '-temp-' marker and
    remove all of them: distributions (disabled, then deleted once cloudfront
    has deployed that: the script waits), origin access controls, lambdas,
    their log groups, roles, tables, buckets."""
    name_marker = f"{config['name_prefix']}-temp-"
    clients = {name: aws_client_make(config, name) for name in ("dynamodb", "iam", "lambda", "logs", "s3", "cloudfront")}

    distribution_list = distribution_list_by_comment(
        clients["cloudfront"],
        lambda comment: comment.startswith(name_marker) and ("--share-" in comment or comment.endswith("--site")),
    )
    oac_name_list = []
    params = {}
    while True:
        page = clients["cloudfront"].list_origin_access_controls(**params)["OriginAccessControlList"]
        oac_name_list.extend(
            item["Name"] for item in page.get("Items") or [] if item["Name"].startswith(name_marker) and item["Name"].endswith("--oac")
        )
        if not page.get("IsTruncated") or not page.get("NextMarker"):
            break
        params["Marker"] = page["NextMarker"]
    function_name_list = [
        function["FunctionName"]
        for page in clients["lambda"].get_paginator("list_functions").paginate()
        for function in page["Functions"]
        if function["FunctionName"].startswith(name_marker) and function["FunctionName"].endswith("--api")
    ]
    role_name_list = [
        role["RoleName"]
        for page in clients["iam"].get_paginator("list_roles").paginate()
        for role in page["Roles"]
        if role["RoleName"].startswith(name_marker) and role["RoleName"].endswith("--api-role")
    ]
    table_name_list = [
        table_name
        for page in clients["dynamodb"].get_paginator("list_tables").paginate()
        for table_name in page["TableNames"]
        if table_name.startswith(name_marker) and table_name.endswith("--user")
    ]
    bucket_name_list = [
        bucket["Name"]
        for bucket in clients["s3"].list_buckets()["Buckets"]
        if bucket["Name"].startswith(name_marker) and bucket["Name"].endswith(("--share", "--site"))
    ]
    log_group_prefix = f"/aws/lambda/{name_marker}"
    log_function_name_list = [
        group["logGroupName"][len("/aws/lambda/"):]
        for page in clients["logs"].get_paginator("describe_log_groups").paginate(logGroupNamePrefix=log_group_prefix)
        for group in page["logGroups"]
        if group["logGroupName"].endswith("--api")
    ]

    resource_count = (
        len(distribution_list) + len(oac_name_list) + len(function_name_list) + len(role_name_list)
        + len(table_name_list) + len(bucket_name_list) + len(log_function_name_list)
    )
    step(f"clean test resources matching {name_marker}*")
    if resource_count == 0:
        print("  no matching test resources found")
        return
    print(f"  found {resource_count} resource(s)")
    for item in distribution_list:
        print(f"  distribution {item['Id']}: {item['Comment']} ({item['Status']}, {'enabled' if item['Enabled'] else 'disabled'})")

    error_list = resource_list_delete(
        [(lambda_delete, clients["lambda"], name) for name in function_name_list]
        + [(lambda_log_group_delete, clients["logs"], name) for name in log_function_name_list]
        + [(lambda_role_delete, clients["iam"], name) for name in role_name_list]
        + [(table_delete, clients["dynamodb"], name) for name in table_name_list]
        + [(bucket_delete, clients["s3"], name) for name in bucket_name_list]
    )
    left_list = []
    if distribution_list:
        print("  the distributions are disabled, then deleted once cloudfront has deployed that (minutes)")
        try:
            left_list = distribution_list_delete(clients["cloudfront"], [item["Id"] for item in distribution_list])
        except ClientError as error:
            if not denied_record(error, "remove the test distributions", ["cloudfront:GetDistributionConfig", "cloudfront:UpdateDistribution",
                                                                          "cloudfront:GetDistribution", "cloudfront:DeleteDistribution"]):
                raise
            left_list = [item["Id"] for item in distribution_list]
    if left_list:
        print(f"  origin access controls kept while a distribution may name them: {', '.join(oac_name_list)}")
    else:
        error_list += resource_list_delete([(oac_delete, clients["cloudfront"], name) for name in oac_name_list])
    if error_list:
        raise error_list[0]
    if denied_report():
        print("  the resources named above are left behind")
        raise SystemExit(2)
    if left_list:
        raise SystemExit(f"distribution(s) still being disabled: {', '.join(left_list)}; run test.py --clean again later")
    print("  all matching test resources removed or scheduled for deletion")


def temp_resources_absent_check(clients, names):
    """suspend the test if a resource instance with the name and type of a
    temp resource to be created exists already. the execution role is not
    checked: it is expected to persist across runs."""
    try:
        clients["dynamodb"].describe_table(TableName=names["table_user"])
        raise SystemExit(f"test suspended: table already exists: {names['table_user']}")
    except clients["dynamodb"].exceptions.ResourceNotFoundException:
        pass
    try:
        clients["lambda"].get_function(FunctionName=names["lambda_function"])
        raise SystemExit(f"test suspended: lambda already exists: {names['lambda_function']}")
    except clients["lambda"].exceptions.ResourceNotFoundException:
        pass
    try:
        clients["s3"].head_bucket(Bucket=names["bucket_share"])
        raise SystemExit(f"test suspended: bucket already exists: {names['bucket_share']}")
    except clients["s3"].exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchBucket", "NotFound"):
            raise
    if oac_find(clients["cloudfront"], names["oac"]) is not None:
        raise SystemExit(f"test suspended: origin access control already exists: {names['oac']}")


def args_parse():
    parser = argparse.ArgumentParser(description="test the share service")
    parser.add_argument(
        "items",
        nargs="*",
        help=f"test items, defaults to: {', '.join(ITEM_LIST_DEFAULT)}. 'local' needs no aws; 'backend' creates a temp"
        " stack on aws and removes it (but the disabled distribution: --clean); 'api' needs the deployed architecture",
    )
    parser.add_argument("--ready", action="store_true", help="backend: wait until the share is deployed and read it over https (minutes)")
    parser.add_argument("--clean", action="store_true", help="remove resources left by previous backend test runs (waits for cloudfront)")
    parser.add_argument("--assume-prefix", help="with --clean, find residue under this prefix instead of local config")
    args = parser.parse_args()
    if args.clean and args.items:
        parser.error("--clean cannot be combined with test items")
    if args.assume_prefix is not None and not args.clean:
        parser.error("--assume-prefix can only be used with --clean")
    item_invalid_list = [item for item in args.items if item not in ITEM_LIST]
    if item_invalid_list:
        parser.error(f"invalid test item: {item_invalid_list[0]!r}; choose from {', '.join(ITEM_LIST)}")
    if args.ready and "backend" not in args.items:
        parser.error("--ready is an option of the backend item")
    return args


if __name__ == "__main__":
    try:
        test_run(args_parse())
    except TestFail as error:
        print(f"\nTEST FAILED: {error}")
        denied_report()
        raise SystemExit(1)
