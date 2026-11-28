# ensure all aws resource instances of the code service, in dependency order:
#   the role of the service in the user pool (a group)
#   -> data table -> data bucket
#   -> worker role -> worker function (one action each, tried once)
#   -> api role (it may start the worker) -> api function
#   -> http api (cors, jwt authorizer, routes, throttle)
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# what was made is saved to config_gen.yaml (the api endpoint, the names).
# the design of every resource is in
# @react-doc/backend_remote/aws/remote-code-aws.md; what the scripts are and
# the iam policy they need: remote_code_impl.md.
#
# generic ensure/delete logic lives in /aws_utils/; this script only holds
# what is specific to this service: the table schema, the bucket rules, the
# role policies, the lambda env, the routes. both functions run the same zip:
# backend/*.py, the standalone modules they share with other services
# (config_gen.PATH_MODULE_SHARED_LIST), and the packages of dep_build.py.
#
# the user pool, its app clients and the user table come from
# ../_0_auth_cognito/config_gen.yaml (run its ensure scripts first). EVERY
# app client listed there is accepted by the api.
#
# an aws call denied to the deploying iam user does not stop the script: it
# is recorded, the steps that do not depend on it go on, and the list is
# printed at the end with the iam statements to attach (exit code 2); then
# run again.
#
# ensure everything:            python3 ensure_architect.py
# delete everything:            python3 ensure_architect.py --delete all
# delete under an old prefix:   python3 ensure_architect.py --delete all --assume-prefix xxx

import argparse
import json
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    CLIENT_INSTANCE_CORS_HEADER,
    api_route_ensure,
    api_stage_ensure,
    api_stage_throttle_ensure,
    bucket_delete,
    bucket_ensure,
    delete_confirm,
    denied_report,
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
    lambda_role_ensure,
    lambda_zip_build,
    step_try,
    table_delete,
    table_ensure,
)
from config_gen import (
    DIR_BACKEND,
    PATH_MODULE_SHARED_LIST,
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_gen_load,
    config_gen_save,
    config_load,
    names_build,
    service_config_build,
)
from dep_build import dep_dir_ensure

# the one route answered without a token, and the routes of everything else.
# the methods are named one by one (no ANY), so an OPTIONS request matches no
# route and is answered by the cors configuration of the api
ROUTE_KEY_STATUS = "GET /status"
ROUTE_KEY_LIST = ["GET /{proxy+}", "POST /{proxy+}"]

# the cors of the code contract: any origin, GET / POST / OPTIONS, the
# headers authorization, content-type and the client instance of a request,
# no credentials (no cookie)
CORS_CONFIG_API = {
    "AllowOrigins": ["*"],
    "AllowMethods": ["GET", "POST", "OPTIONS"],
    "AllowHeaders": ["authorization", "content-type", CLIENT_INSTANCE_CORS_HEADER],
    "MaxAge": 3600,
}

GROUP_DESCRIPTION = "May use the code service (repositories, commits, parses, libraries); it is used with MFA only"

# how long the creation of a lambda waits for a role iam has just made
# (/doc/aws_oa_impl.md#iam-propagation: measured up to more than 6 minutes)
ROLE_ASSUME_WAIT_SEC = 600


def args_parse():
    parser = argparse.ArgumentParser(description="ensure or delete the code service architecture")
    parser.add_argument("--delete", choices=["all"], help="delete all maintained AWS resources")
    parser.add_argument("--assume-prefix", help="use this resource name prefix instead of the prefix in local config")
    args = parser.parse_args()
    if args.assume_prefix is not None and args.delete != "all":
        parser.error("--assume-prefix can only be used with --delete all")
    return args


# ----------------------------------------------------------------------- role


def access_group_ensure(cognito, pool_id, group_name):
    """the role the service asks for is a group of the user pool: made when
    the pool has none of that name. who holds it is not decided here: an
    account admin gives it in the account console, and the accounts the
    config of _0_auth_cognito names get it there (its ensure script sets
    their groups to what that config says)."""
    try:
        cognito.get_group(UserPoolId=pool_id, GroupName=group_name)
        print(f"group already exists: {group_name}")
    except cognito.exceptions.ResourceNotFoundException:
        cognito.create_group(UserPoolId=pool_id, GroupName=group_name, Description=GROUP_DESCRIPTION)
        print(f"group created: {group_name}")


# ---------------------------------------------------------------------- table


def data_table_ensure(dynamodb, table_name):
    """the one table of the service: PK pk + SK sk, both texts, no index.
    what its rows are: remote-code-aws.md#the-table."""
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


def data_bucket_ensure(s3, bucket_name, region, name_prefix):
    """the private bucket of the zips and results
    (remote-code-aws.md#the-bucket). a zip is downloaded by a signed url a
    browser opens, which needs no cors; an upload in parts that never ended
    is removed after a day."""
    bucket_ensure(s3, bucket_name, region)
    s3.put_bucket_lifecycle_configuration(
        Bucket=bucket_name,
        LifecycleConfiguration={
            "Rules": [
                {
                    "ID": "abort-multipart",
                    "Filter": {"Prefix": ""},
                    "Status": "Enabled",
                    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
                }
            ]
        },
    )
    print("  lifecycle (an upload in parts left unfinished removed after 1 day): ok")
    # the name of a bucket holds no '_', so the bucket of a test stack does
    # not carry its prefix letter for letter: the tag does
    step_try(
        f"tag the bucket {bucket_name} with its name prefix (identification only, nothing depends on it)",
        s3.put_bucket_tagging,
        Bucket=bucket_name,
        Tagging={"TagSet": [{"Key": "name-prefix", "Value": name_prefix}]},
    )


# -------------------------------------------------------------- roles/lambdas


def data_statement_list(names, region, account_id):
    """what both functions do with the data of the service: the rows of the
    data table, the objects of the data bucket."""
    arn_bucket = f"arn:aws:s3:::{names['bucket_data']}"
    return [
        {
            "Sid": "Logs",
            "Effect": "Allow",
            "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
            "Resource": "*",
        },
        {
            "Sid": "DataTable",
            "Effect": "Allow",
            "Action": [
                "dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query", "dynamodb:PutItem",
                "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem",
            ],
            "Resource": f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_data']}",
        },
        {
            "Sid": "DataBucketObjects",
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
            "Resource": f"{arn_bucket}/*",
        },
        {"Sid": "DataBucketList", "Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": arn_bucket},
    ]


def worker_role_policy_build(names, region, account_id):
    """the worker: the data of the service, nothing else. it reaches the
    hosts of repositories over the internet, which needs no permission."""
    return {"Version": "2012-10-17", "Statement": data_statement_list(names, region, account_id)}


def api_role_policy_build(names, region, account_id):
    """the api function: the data of the service; the user table of
    _0_auth_cognito, to find the user of a token and to add a person it does
    not know yet; starting the worker function."""
    arn_table_user = f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_user']}"
    return {
        "Version": "2012-10-17",
        "Statement": data_statement_list(names, region, account_id) + [
            {
                "Sid": "UserTable",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem"],
                "Resource": [arn_table_user, f"{arn_table_user}/index/*"],
            },
            {
                "Sid": "WorkerStart",
                "Effect": "Allow",
                "Action": ["lambda:InvokeFunction"],
                "Resource": f"arn:aws:lambda:{region}:{account_id}:function:{names['worker_function']}",
            },
        ],
    }


def lambda_env_build(names, service_config):
    return {
        "TABLE_DATA": names["table_data"],
        "BUCKET_DATA": names["bucket_data"],
        "TABLE_USER": names["table_user"],
        "FUNCTION_WORKER": names["worker_function"],
        "SERVICE_CONFIG": json.dumps(service_config, separators=(",", ":"), sort_keys=True),
    }


def service_zip_build(config):
    """the one zip both functions run: the backend, the standalone modules
    it shares with other services, and its packages (dep_build.py)."""
    dir_dep = dep_dir_ensure(config["remote_code"]["lambda"]["worker"]["runtime"])
    return lambda_zip_build(DIR_BACKEND, PATH_MODULE_SHARED_LIST, [dir_dep])


def function_ensure(lambda_client, function_name, lambda_config, role_arn, env, zip_bytes, assume_wait_sec=ROLE_ASSUME_WAIT_SEC):
    return lambda_function_ensure(
        lambda_client, function_name, lambda_config, role_arn, env, zip_bytes, assume_wait_sec=assume_wait_sec
    )


def worker_ensure(lambda_client, names, config, role_arn, env, zip_bytes, assume_wait_sec=ROLE_ASSUME_WAIT_SEC):
    """the worker function. an action is carried out once: lambda does not
    try a failed start again (the action row says how it ended), and a start
    that waited longer than a minute is dropped (the action is then ended as
    one whose worker never came)."""
    worker_arn = function_ensure(
        lambda_client, names["worker_function"], config["remote_code"]["lambda"]["worker"], role_arn, env, zip_bytes,
        assume_wait_sec,
    )
    lambda_async_retry_ensure(lambda_client, names["worker_function"], retry_attempt_max=0, event_age_max_sec=60)
    return worker_arn


# ------------------------------------------------------------------- http api


def http_api_routes_ensure(apigw, api_id, lambda_arn, issuer, client_id_list):
    """the jwt authorizer (access tokens of every app client of the user
    pool), the lambda behind every route, GET /status without a token."""
    authorizer_id = jwt_authorizer_ensure(apigw, api_id, issuer, client_id_list)
    integration_id = lambda_integration_ensure(apigw, api_id, lambda_arn)
    api_route_ensure(apigw, api_id, ROUTE_KEY_STATUS, integration_id, None)
    for route_key in ROUTE_KEY_LIST:
        api_route_ensure(apigw, api_id, route_key, integration_id, authorizer_id)
    api_stage_ensure(apigw, api_id)


# --------------------------------------------------------------------- delete


def architecture_delete(config, names):
    delete_confirm(
        f"All code service AWS resources with prefix {config['name_prefix']!r} will be deleted, with every "
        "repository, commit, parse and library the service holds. The site of its portal is removed by "
        "ensure_frontend.py --delete; the group of the user pool stays."
    )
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
    step_try(f"delete the bucket {names['bucket_data']} with its objects", bucket_delete, s3, names["bucket_data"])


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]
    service = config["remote_code"]

    cognito_gen = cognito_gen_load()
    pool_id = cognito_gen["cognito"]["user_pool_id"]
    client_id_list = client_id_list_get(cognito_gen)
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    # the user table belongs to _0_auth_cognito (own name prefix), so its
    # actual name is read from that sub-project's generated config
    names["table_user"] = cognito_gen["user_table"]["table_name"]
    service_config = service_config_build(config, cognito_gen)

    cognito = aws_client_make(config, "cognito-idp")
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")
    sts = aws_client_make(config, "sts")
    account_id = sts.get_caller_identity()["Account"]

    if service["access"]["role"]:
        step_try(
            f"the group {service['access']['role']} of the user pool (the role the service asks for; without it nobody can be given the role)",
            access_group_ensure, cognito, pool_id, service["access"]["role"],
        )
    step_try(f"the data table {names['table_data']}", data_table_ensure, dynamodb, names["table_data"])
    step_try(
        f"the data bucket {names['bucket_data']} with its lifecycle",
        data_bucket_ensure, s3, names["bucket_data"], region, config["name_prefix"],
    )

    zip_bytes = service_zip_build(config)
    print(f"deployment zip of both functions: {len(zip_bytes)} bytes")
    env = lambda_env_build(names, service_config)

    is_worker_role_ok, worker_role_arn = step_try(
        f"the worker role {names['worker_role']}",
        lambda_role_ensure, iam, names["worker_role"], worker_role_policy_build(names, region, account_id),
    )
    worker_arn = None
    if is_worker_role_ok:
        _is_ok, worker_arn = step_try(
            f"the worker lambda {names['worker_function']}",
            worker_ensure, lambda_client, names, config, worker_role_arn, env, zip_bytes,
        )
    is_api_role_ok, api_role_arn = step_try(
        f"the api role {names['api_role']}",
        lambda_role_ensure, iam, names["api_role"], api_role_policy_build(names, region, account_id),
    )
    lambda_arn = None
    if is_api_role_ok:
        _is_ok, lambda_arn = step_try(
            f"the api lambda {names['api_function']}",
            function_ensure, lambda_client, names["api_function"], service["lambda"]["api"], api_role_arn, env, zip_bytes,
        )

    is_api_ok, api = step_try(f"the http api {names['http_api']}", http_api_ensure, apigw, names["http_api"], CORS_CONFIG_API)
    api_id, api_endpoint = api if is_api_ok else (None, None)
    if is_api_ok and lambda_arn:
        is_route_ok, _value = step_try(
            "the authorizer, the lambda integration, the routes and the stage of the http api",
            http_api_routes_ensure, apigw, api_id, lambda_arn, issuer, client_id_list,
        )
        if is_route_ok:
            step_try("the request rate limit of the http api", api_stage_throttle_ensure, apigw, api_id, service["throttle"])
        step_try(
            "the permission of api gateway to invoke the lambda",
            lambda_invoke_permission_ensure, lambda_client, names["api_function"], region, account_id, api_id,
        )

    config_gen = config_gen_load()
    config_gen["remote_code"] = {
        "api_endpoint": api_endpoint,
        "api_id": api_id,
        "api_function": names["api_function"],
        "api_function_arn": lambda_arn,
        "api_role": names["api_role"],
        "worker_function": names["worker_function"],
        "worker_function_arn": worker_arn,
        "worker_role": names["worker_role"],
        "table_data": names["table_data"],
        "bucket_data": names["bucket_data"],
        "table_user": names["table_user"],
        "role_access": service["access"]["role"],
        "cognito_issuer": issuer,
        "cognito_client_id_list": client_id_list,
    }
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: api endpoint {api_endpoint}")
    print(f"accepted app clients ({len(client_id_list)}): {', '.join(client_id_list)}")
    print(f"the service is used by an account holding the role {service['access']['role']!r}"
          + (", with MFA" if service["access"]["is_mfa_required"] else ""))


def main():
    args = args_parse()
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)

    if args.delete == "all":
        architecture_delete(config, names)
    else:
        architecture_ensure(config, names)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
