# the architecture of a service of react-doc's remote backend on aws, as far as
# it is the same for every such service: an http api in front of one function
# that answers requests, a second function that does the long work, one table
# (PK pk + SK sk), private buckets, a group of the user pool as its role. the
# ensure_architect.py of a sub-project composes these steps and adds what is
# its own (which buckets, their rules, the policies of its two roles).
#
#   access_group_ensure        a role a service asks for: a group of the user pool
#   access_group_list_ensure   every role of its access rules
#   shared_config_gen_load     the shared config of the deployment, when it has one
#                              (/_doc_page_config): its table, the rules it holds for a service
#   service_access_build       the rules a service is given (its own config), and the
#                              roles it must find in the user pool
#   service_auth_build         who signs people in, as a service is told: the pool, its
#                              app clients, which of them sign in through another provider
#   data_table_ensure/delete   the one table of a service
#   data_bucket_ensure         a private bucket with its rules (lifecycle, cors, tag)
#   statement_*                the statements a role policy is made of
#                              (statement_peer_invoke: a service that asks another one)
#   worker_ensure              the worker function: one action each, tried once
#   http_api_service_ensure    cors, jwt authorizer, routes, stage, rate limit, permission
#   architecture_delete        everything of a service, removed
#   ensure_args_parse          the command line of ensure_architect.py
#
# 'ensure' means: create if missing, update if config differs, never recreate
# (/doc/aws_oa.md#arthitecture-ensurement). an aws call denied to the deploying
# iam user does not stop a script: step_try records it.
#
# for scripts only, and not exported by the package:
#
#   from aws_utils.service_architect_util import access_group_ensure, ...

import argparse
from pathlib import Path

import yaml

from aws_utils import (
    CLIENT_INSTANCE_CORS_HEADER,
    SECTION_ACCESS,
    access_from_config,
    access_read,
    access_role_all_list,
    api_route_ensure,
    api_stage_ensure,
    api_stage_throttle_ensure,
    aws_client_make,
    bucket_delete,
    bucket_ensure,
    delete_confirm,
    http_api_delete,
    http_api_ensure,
    jwt_authorizer_ensure,
    lambda_async_retry_ensure,
    lambda_delete,
    lambda_function_ensure,
    lambda_integration_ensure,
    lambda_invoke_permission_ensure,
    lambda_log_group_delete,
    lambda_role_delete,
    step_try,
    table_delete,
    table_ensure,
)

# the one route answered without a token, and the routes of everything else.
# the methods are named one by one (no ANY), so an OPTIONS request matches no
# route and is answered by the cors configuration of the api
ROUTE_KEY_STATUS = "GET /status"
ROUTE_KEY_LIST = ["GET /{proxy+}", "POST /{proxy+}"]
# the key door of every service (remote_service_util.request_key): a program sends a key of an
# account, not a token of the user pool, so these routes have no authorizer and the service reads
# the key itself. a route named more exactly wins over /{proxy+}
ROUTE_KEY_KEY_DOOR_LIST = ["GET /k/{proxy+}", "POST /k/{proxy+}"]

# the cors of a contract of the remote backend: any origin, GET / POST /
# OPTIONS, the headers authorization, content-type and the client instance of
# a request, no credentials (no cookie)
CORS_CONFIG_API = {
    "AllowOrigins": ["*"],
    "AllowMethods": ["GET", "POST", "OPTIONS"],
    "AllowHeaders": ["authorization", "content-type", CLIENT_INSTANCE_CORS_HEADER],
    "MaxAge": 3600,
}

# how long the creation of a lambda waits for a role iam has just made
# (/doc/aws_oa_impl.md#iam-propagation: measured up to more than 6 minutes)
ROLE_ASSUME_WAIT_SEC = 600


def ensure_args_parse(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--delete", choices=["all"], help="delete all maintained AWS resources")
    parser.add_argument("--assume-prefix", help="use this resource name prefix instead of the prefix in local config")
    args = parser.parse_args()
    if args.assume_prefix is not None and args.delete != "all":
        parser.error("--assume-prefix can only be used with --delete all")
    return args


# ----------------------------------------------------------------------- role


def access_group_ensure(cognito, pool_id, group_name, description):
    """the role a service asks for is a group of the user pool: made when
    the pool has none of that name. who holds it is not decided here: an
    account admin gives it in the account console, and the accounts the
    config of _0_auth_cognito names get it there (its ensure script sets
    their groups to what that config says)."""
    try:
        cognito.get_group(UserPoolId=pool_id, GroupName=group_name)
        print(f"group already exists: {group_name}")
    except cognito.exceptions.ResourceNotFoundException:
        cognito.create_group(UserPoolId=pool_id, GroupName=group_name, Description=description)
        print(f"group created: {group_name}")


def access_group_list_ensure(cognito, pool_id, role_list, description):
    """every role the access rules of a service name, as a group of the pool."""
    for role in role_list:
        step_try(
            f"the group {role} of the user pool (a role the service asks for; without it nobody can be given the role)",
            access_group_ensure, cognito, pool_id, role, description,
        )


# -------------------------------------------------------------- shared config

DIR_PROJECT = Path(__file__).resolve().parent.parent
PATH_SHARED_CONFIG_GEN = DIR_PROJECT / "_doc_page_config" / "config_gen.yaml"
ENV_TABLE_CONFIG = "TABLE_CONFIG"


def shared_config_gen_load():
    """what the ensure script of /_doc_page_config recorded: { table_config,
    section_list }, or {} for a deployment without a shared config (the
    services then hold the rules of their own config)."""
    if not PATH_SHARED_CONFIG_GEN.exists():
        return {}
    with open(PATH_SHARED_CONFIG_GEN) as f:
        return (yaml.safe_load(f) or {}).get("doc_page_config") or {}


def shared_config_env_build():
    """the environment a lambda finds the shared config by: nothing for a
    deployment without one."""
    table_name = shared_config_gen_load().get("table_config")
    return {ENV_TABLE_CONFIG: table_name} if table_name else {}


def statement_shared_config(region, account_id):
    """a function reads the sections of the shared config. [] for a
    deployment without one."""
    table_name = shared_config_gen_load().get("table_config")
    if not table_name:
        return []
    return [{
        "Sid": "SharedConfig",
        "Effect": "Allow",
        "Action": ["dynamodb:GetItem"],
        "Resource": f"arn:aws:dynamodb:{region}:{account_id}:table/{table_name}",
    }]


def shared_access_get(config, service_key):
    """the access rules the shared config holds for a service NOW, read from
    its table, or None (no shared config, no section, the service not named
    there). for what an ensure or check script prints and prepares: a service
    reads them itself while it runs."""
    table_name = shared_config_gen_load().get("table_config")
    if not table_name:
        return None
    from aws_utils import section_row_get

    row = section_row_get(aws_client_make(config, "dynamodb"), table_name, SECTION_ACCESS)
    value = ((row or {}).get("value") or {}).get("serviceByName", {}).get(service_key)
    return access_read(value, f"shared config access.serviceByName.{service_key}") if value is not None else None


def service_access_build(access_config):
    """the rules of a service as its own config says them (config.yaml:
    access: { use: [{ role, is_mfa_required }], system? }), in the shape of the
    contract: what the service holds when the deployment has no shared config."""
    return access_from_config(access_config, "access")


def access_role_list_of(access):
    """every role the rules of one service name, sorted."""
    return access_role_all_list({"serviceByName": {"service": access}})


def access_text(access):
    """the rules of a service in one line, for what a script prints."""
    return "; ".join(
        f"{level}: " + ", ".join(f"{rule['role'] or 'any account'}{' with MFA' if rule['isMfaRequired'] else ''}" for rule in rule_list)
        for level, rule_list in access.items()
    )


def client_id_list_get(cognito_gen):
    """every app client of the user pool a service accepts a token of (the
    audience list of its jwt authorizer): the clients a person signs in to
    directly, and the ones that sign in through another identity provider.
    sorted, so the list does not change with the order of the file."""
    return sorted(set(cognito_gen["cognito"]["app_client_ids"].values()) | set(client_id_federated_list_get(cognito_gen)))


def client_id_federated_list_get(cognito_gen):
    """the app clients that sign in through another identity provider
    (Google): a session of one never passed the MFA of the pool, which a
    service that accepts their tokens must know (user_identity_util.claims_is_federated)."""
    return sorted((cognito_gen["cognito"].get("app_client_federated_ids") or {}).values())


def service_auth_build(config, cognito_gen):
    """who signs people in, as a service is told (config.auth, answered by
    its status). cognito_gen None: a service run on this machine, with no user
    pool behind it."""
    if cognito_gen is None:
        return {"kind": "none"}
    return {
        "kind": "cognito",
        "region": config["aws"]["region_name"],
        "userPoolId": cognito_gen["cognito"]["user_pool_id"],
        "clientIdList": client_id_list_get(cognito_gen),
        "clientIdFederatedList": client_id_federated_list_get(cognito_gen),
    }


# ---------------------------------------------------------------------- table


def data_table_ensure(dynamodb, table_name):
    """the one table of a service: PK pk + SK sk, both texts, no index."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
    )


def data_table_delete(dynamodb, table_name):
    """the table, gone when this returns: an ensure run right after finds no
    table of that name half removed."""
    table_delete(dynamodb, table_name)
    dynamodb.get_waiter("table_not_exists").wait(TableName=table_name)


# --------------------------------------------------------------------- bucket


def data_bucket_ensure(s3, bucket_name, region, name_prefix, expire_day=None, cors_rule_list=None):
    """a private bucket of a service, with its rules:
      lifecycle   an upload in parts that never ended is removed after a day;
                  expire_day: every object is removed after that many days (a
                  bucket of what is on its way, never of what is kept)
      cors        cors_rule_list: what a browser of another origin may do with
                  a signed url of the bucket; None: nothing (a download a
                  browser opens as an address needs none)
      tag         name-prefix: the name of a bucket holds no '_', so the bucket
                  of a test stack does not carry its prefix letter for letter"""
    bucket_ensure(s3, bucket_name, region)
    rule_list = [{
        "ID": "abort-multipart",
        "Filter": {"Prefix": ""},
        "Status": "Enabled",
        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
    }]
    if expire_day:
        rule_list.append({"ID": "expire", "Filter": {"Prefix": ""}, "Status": "Enabled", "Expiration": {"Days": int(expire_day)}})
    s3.put_bucket_lifecycle_configuration(Bucket=bucket_name, LifecycleConfiguration={"Rules": rule_list})
    print("  lifecycle (an upload in parts left unfinished removed after 1 day"
          + (f"; every object removed after {expire_day} day(s)" if expire_day else "") + "): ok")
    if cors_rule_list:
        s3.put_bucket_cors(Bucket=bucket_name, CORSConfiguration={"CORSRules": cors_rule_list})
        print(f"  cors ({', '.join(sorted({method for rule in cors_rule_list for method in rule['AllowedMethods']}))} from any origin, by a signed url): ok")
    step_try(
        f"tag the bucket {bucket_name} with its name prefix (identification only, nothing depends on it)",
        s3.put_bucket_tagging,
        Bucket=bucket_name,
        Tagging={"TagSet": [{"Key": "name-prefix", "Value": name_prefix}]},
    )


# ----------------------------------------------------------- policy statements


def statement_logs():
    return {
        "Sid": "Logs",
        "Effect": "Allow",
        "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
        "Resource": "*",
    }


def statement_data_table(table_name, region, account_id, is_scan=False):
    """the rows of the table of a service. is_scan: also every key of it (a
    maintenance route that lists the accounts)."""
    action_list = [
        "dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query", "dynamodb:PutItem",
        "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem",
    ] + (["dynamodb:Scan"] if is_scan else [])
    return {
        "Sid": "DataTable",
        "Effect": "Allow",
        "Action": action_list,
        "Resource": f"arn:aws:dynamodb:{region}:{account_id}:table/{table_name}",
    }


def statement_bucket_list(bucket_name, sid):
    """the objects of a bucket, and their listing: two statements."""
    arn_bucket = f"arn:aws:s3:::{bucket_name}"
    return [
        {
            "Sid": f"{sid}Objects",
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
            "Resource": f"{arn_bucket}/*",
        },
        {"Sid": f"{sid}List", "Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": arn_bucket},
    ]


def statement_user_table(table_name, region, account_id):
    """the user table of _0_auth_cognito: to find the user of a token and to
    add a person it does not know yet."""
    arn_table_user = f"arn:aws:dynamodb:{region}:{account_id}:table/{table_name}"
    return {
        "Sid": "UserTable",
        "Effect": "Allow",
        "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem"],
        "Resource": [arn_table_user, f"{arn_table_user}/index/*"],
    }


def statement_user_pool_group_read(pool_id, region, account_id):
    """the groups of a user of the pool: the roles of the account of a key,
    read at the key door of a service (a key carries no token that says them)."""
    return {
        "Sid": "UserPoolGroupRead",
        "Effect": "Allow",
        "Action": ["cognito-idp:AdminListGroupsForUser"],
        "Resource": f"arn:aws:cognito-idp:{region}:{account_id}:userpool/{pool_id}",
    }


def statement_peer_invoke(function_arn_list):
    """the door between subsystems: the api functions of the services a
    service asks, as an account (/aws_utils/lambda_door_util.py: peer_invoke)."""
    return {"Sid": "PeerDoor", "Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": list(function_arn_list)}


def statement_worker_start(function_name, region, account_id):
    return {
        "Sid": "WorkerStart",
        "Effect": "Allow",
        "Action": ["lambda:InvokeFunction"],
        "Resource": f"arn:aws:lambda:{region}:{account_id}:function:{function_name}",
    }


def policy_build(statement_list):
    return {"Version": "2012-10-17", "Statement": statement_list}


# -------------------------------------------------------------------- lambdas


def function_ensure(lambda_client, function_name, lambda_config, role_arn, env, zip_bytes, assume_wait_sec=ROLE_ASSUME_WAIT_SEC):
    return lambda_function_ensure(
        lambda_client, function_name, lambda_config, role_arn, env, zip_bytes, assume_wait_sec=assume_wait_sec
    )


def worker_ensure(lambda_client, function_name, lambda_config, role_arn, env, zip_bytes, assume_wait_sec=ROLE_ASSUME_WAIT_SEC):
    """the worker function. an action is carried out once: lambda does not
    try a failed start again (the action row says how it ended), and a start
    that waited longer than a minute is dropped (the action is then ended as
    one whose worker never came)."""
    worker_arn = function_ensure(lambda_client, function_name, lambda_config, role_arn, env, zip_bytes, assume_wait_sec)
    lambda_async_retry_ensure(lambda_client, function_name, retry_attempt_max=0, event_age_max_sec=60)
    return worker_arn


# ------------------------------------------------------------------- http api


def http_api_routes_ensure(apigw, api_id, lambda_arn, issuer, client_id_list, route_key_public_list=()):
    """the jwt authorizer (access tokens of every app client of the user
    pool), the lambda behind every route, GET /status without a token, and
    so every route of route_key_public_list (what a contract answers to
    anybody: a route named exactly wins over the ones of every path)."""
    authorizer_id = jwt_authorizer_ensure(apigw, api_id, issuer, client_id_list)
    integration_id = lambda_integration_ensure(apigw, api_id, lambda_arn)
    for route_key in [ROUTE_KEY_STATUS] + list(route_key_public_list) + ROUTE_KEY_KEY_DOOR_LIST:
        api_route_ensure(apigw, api_id, route_key, integration_id, None)
    for route_key in ROUTE_KEY_LIST:
        api_route_ensure(apigw, api_id, route_key, integration_id, authorizer_id)
    api_stage_ensure(apigw, api_id)


def http_api_service_ensure(apigw, lambda_client, api_name, function_name, lambda_arn, region, account_id, issuer, client_id_list, throttle, route_key_public_list=()):
    """the http api of a service: its cors, and (once the api function is
    there) its authorizer, routes, stage, rate limit, and the permission of
    api gateway to invoke the function. returns (api id, endpoint), or (None,
    None) when the api could not be ensured."""
    is_api_ok, api = step_try(f"the http api {api_name}", http_api_ensure, apigw, api_name, CORS_CONFIG_API)
    if not is_api_ok:
        return None, None
    api_id, api_endpoint = api
    if lambda_arn:
        is_route_ok, _value = step_try(
            "the authorizer, the lambda integration, the routes and the stage of the http api",
            http_api_routes_ensure, apigw, api_id, lambda_arn, issuer, client_id_list, route_key_public_list,
        )
        if is_route_ok:
            step_try("the request rate limit of the http api", api_stage_throttle_ensure, apigw, api_id, throttle)
        step_try(
            "the permission of api gateway to invoke the lambda",
            lambda_invoke_permission_ensure, lambda_client, function_name, region, account_id, api_id,
        )
    return api_id, api_endpoint


# --------------------------------------------------------------------- delete


def architecture_delete(config, names, text_warning, bucket_key_list=("bucket_data",)):
    """the http api, both functions with their log groups and roles, the
    table, and the buckets of bucket_key_list with their objects."""
    delete_confirm(text_warning)
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    logs = aws_client_make(config, "logs")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")

    step_try(f"delete the http api {names['http_api']}", http_api_delete, apigw, names["http_api"])
    for function_key, role_key in (("api_function", "api_role"), ("worker_function", "worker_role")):
        step_try(f"delete the lambda {names[function_key]}", lambda_delete, lambda_client, names[function_key])
        step_try(
            f"delete the log group of the lambda {names[function_key]} (it stays, with the logs it holds)",
            lambda_log_group_delete, logs, names[function_key],
        )
        step_try(f"delete the role {names[role_key]}", lambda_role_delete, iam, names[role_key])
    step_try(f"delete the table {names['table_data']}", data_table_delete, dynamodb, names["table_data"])
    for bucket_key in bucket_key_list:
        step_try(f"delete the bucket {names[bucket_key]} with its objects", bucket_delete, s3, names[bucket_key])
