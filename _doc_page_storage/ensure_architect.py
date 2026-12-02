# ensure all aws resource instances of the storage service, in dependency
# order:
#   data table -> data bucket (cors, lifecycle) -> lambda role -> lambda
#   function -> http api (cors, jwt authorizer, routes, throttle)
# and, when the config turns the notification channel on (doc_page_storage.notify.
# enabled, doc_page_storage_impl.md#notifications):
#   notify table (time to live) and websocket api before the role (the role
#   names them), its routes, stage and invoke permission after the lambda.
# with it off, what an earlier run made of the channel is removed, and the
# lambda is given no channel: the service is deployed without notifications.
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# what was made is saved to config_gen.yaml (the api endpoint, the names).
# the design of every resource is in doc_page_storage_impl.md.
#
# generic ensure/delete logic lives in /aws_utils/ (see
# /doc/aws_oa_impl.md#shared-utilities-aws_utils); this script only holds
# what is specific to this service: the table schema, the bucket rules, the
# role policy, the lambda env, the routes.
#
# the user pool, its app clients and the user table come from
# ../_0_auth_cognito/config_gen.yaml (run its ensure scripts first). EVERY
# app client listed there is accepted by the api, so after an app client is
# added there, run this script again.
#
# everything the service has on aws is made, changed and removed by this
# script (and, for the temp stack of the test, by test.py through the same
# functions): nothing is made by hand, so running it on an account that has
# nothing gives the same stack. the lambda role is made here too; iam needs
# minutes before lambda can assume a role it has just made, and the creation
# of the lambda waits for that (ROLE_ASSUME_WAIT_SEC).
#
# an aws call denied to the deploying iam user does not stop the script: it
# is recorded, the steps that do not depend on it go on, and the list is
# printed at the end with the iam statements to attach (exit code 2); then
# run again.
#
# ensure everything:            python3 ensure_architect.py
# check what was deployed:      python3 check_deploy.py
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
    PATH_CLIENT_INSTANCE_UTIL,
    PATH_ID_UTIL,
    PATH_NOTIFY_CHANNEL_UTIL,
    PATH_USER_IDENTITY_UTIL,
    api_route_ensure,
    api_stage_ensure,
    api_stage_throttle_ensure,
    bucket_delete,
    bucket_ensure,
    delete_confirm,
    denied_report,
    http_api_delete,
    http_api_ensure,
    http_api_find,
    jwt_authorizer_ensure,
    lambda_delete,
    lambda_function_ensure,
    lambda_integration_ensure,
    lambda_invoke_permission_ensure,
    lambda_invoke_permission_remove,
    lambda_log_group_delete,
    lambda_role_delete,
    lambda_role_ensure,
    lambda_zip_build,
    step_try,
    table_delete,
    table_ensure,
    table_ttl_ensure,
    websocket_api_ensure,
    websocket_endpoint_build,
    websocket_lambda_integration_ensure,
    websocket_route_ensure,
    websocket_stage_ensure,
)
from config_gen import (
    NOTIFY_STAGE,
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_gen_load,
    config_gen_save,
    config_load,
    names_build,
    notify_is_enabled,
    service_config_build,
)

DIR_BACKEND = DIR_SELF / "backend"
sys.path.insert(0, str(DIR_BACKEND))

# the tag of an object sent in parts until a write names it (backend/storage_s3.py)
from storage_s3 import UPLOAD_TAG_KEY, UPLOAD_TAG_VALUE  # noqa: E402

# the one route answered without a token, and the routes of everything else.
# the methods are named one by one (no ANY), so an OPTIONS request matches no
# route and is answered by the cors configuration of the api
ROUTE_KEY_STATUS = "GET /status"
ROUTE_KEY_LIST = ["GET /{proxy+}", "POST /{proxy+}"]

# the cors of the storage contract: any origin, GET / POST / OPTIONS, the
# headers authorization, content-type and the client instance of a request
# (@react-doc/main/doc_page_impl_client_instance.md), no credentials (no cookie)
CORS_CONFIG_API = {
    "AllowOrigins": ["*"],
    "AllowMethods": ["GET", "POST", "OPTIONS"],
    "AllowHeaders": ["authorization", "content-type", CLIENT_INSTANCE_CORS_HEADER],
    "MaxAge": 3600,
}

# the routes of the websocket api of the notification channel, and whether
# what the lambda answers goes back to the page (notify-contract.md#frames)
WEBSOCKET_ROUTE_LIST = [
    ("$connect", False),
    ("$disconnect", False),
    ("subscribe", True),
    ("unsubscribe", True),
    ("ping", True),
    ("$default", True),
]
# the permission of the websocket api to invoke the lambda, beside the one of
# the http api (apigateway-invoke)
PERMISSION_ID_NOTIFY = "apigateway-notify-invoke"
# the attribute the time to live of the notify table reads (unix seconds)
NOTIFY_TTL_ATTRIBUTE = "ttl"

# how long the creation of the lambda waits for a role iam has just made
# (/doc/aws_oa_impl.md#iam-propagation: measured up to more than 6 minutes)
ROLE_ASSUME_WAIT_SEC = 600


def args_parse():
    parser = argparse.ArgumentParser(description="ensure or delete the storage service architecture")
    parser.add_argument("--delete", choices=["all"], help="delete all maintained AWS resources")
    parser.add_argument(
        "--assume-prefix",
        help="use this resource name prefix instead of the prefix in local config",
    )
    args = parser.parse_args()
    if args.assume_prefix is not None and args.delete != "all":
        parser.error("--assume-prefix can only be used with --delete all")
    return args


# ---------------------------------------------------------------------- table


def data_table_ensure(dynamodb, table_name):
    """the one table of the service: PK pk + SK sk, both texts, no index.
    what its rows are: doc_page_storage_impl.md#the-table."""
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


# --------------------------------------------------------------------- bucket


def data_bucket_ensure(s3, bucket_name, region, name_prefix, upload_keep_day, upload_parted_expire_day=1):
    """the private bucket of the bytes of large versions
    (doc_page_storage_impl.md#the-bucket), with what a browser needs to PUT and
    GET through signed urls (cors: any header, so the SHA-1 a part is signed
    for, x-amz-checksum-sha1, passes), and the rules that remove what no
    version names (lifecycle): an unfinished upload in parts is aborted, and
    an object sent in parts that no write named (still tagged) removed, the
    day after its session expired."""
    bucket_ensure(s3, bucket_name, region)
    s3.put_bucket_cors(
        Bucket=bucket_name,
        CORSConfiguration={
            "CORSRules": [
                {
                    "AllowedOrigins": ["*"],
                    "AllowedMethods": ["GET", "PUT", "HEAD"],
                    "AllowedHeaders": ["*"],
                    "ExposeHeaders": ["ETag"],
                    "MaxAgeSeconds": 3600,
                }
            ]
        },
    )
    print("  cors (GET, PUT, HEAD from any origin): ok")
    s3.put_bucket_lifecycle_configuration(
        Bucket=bucket_name,
        LifecycleConfiguration={
            "Rules": [
                # an upload no write named, a copy made for one answer
                {
                    "ID": "expire-upload",
                    "Filter": {"Prefix": "upload/"},
                    "Status": "Enabled",
                    "Expiration": {"Days": upload_keep_day},
                },
                {
                    "ID": "expire-temp",
                    "Filter": {"Prefix": "temp/"},
                    "Status": "Enabled",
                    "Expiration": {"Days": upload_keep_day},
                },
                # an upload in parts not completed while its session lasts
                {
                    "ID": "abort-multipart",
                    "Filter": {"Prefix": ""},
                    "Status": "Enabled",
                    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": upload_parted_expire_day + 1},
                },
                # an object sent in parts no write named: it keeps the tag of an upload
                {
                    "ID": "expire-upload-parted",
                    "Filter": {"Tag": {"Key": UPLOAD_TAG_KEY, "Value": UPLOAD_TAG_VALUE}},
                    "Status": "Enabled",
                    "Expiration": {"Days": upload_parted_expire_day + 1},
                },
            ]
        },
    )
    print(
        f"  lifecycle (upload/ and temp/ removed after {upload_keep_day} day(s); "
        f"uploads in parts nobody named after {upload_parted_expire_day + 1}): ok"
    )
    # the name of a bucket holds no '_', so the bucket of a test stack does
    # not carry its prefix letter for letter: the tag does
    step_try(
        f"tag the bucket {bucket_name} with its name prefix (identification only, nothing depends on it)",
        s3.put_bucket_tagging,
        Bucket=bucket_name,
        Tagging={"TagSet": [{"Key": "name-prefix", "Value": name_prefix}]},
    )


# ---------------------------------------------------------------- role/lambda


def role_policy_build(names, region, account_id, notify_api_id=None):
    """policy of the lambda execution role: cloudwatch logs; the user table
    of _0_auth_cognito, to find the user of a token and to add a person it
    does not know yet; the rows of the data table; the objects of the data
    bucket; with the notification channel (notify_api_id: its websocket api),
    the rows of the notify table and posting to its channels."""
    arn_table_user = f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_user']}"
    arn_bucket = f"arn:aws:s3:::{names['bucket_data']}"
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "Logs",
                "Effect": "Allow",
                "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                "Resource": "*",
            },
            {
                "Sid": "UserTable",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem"],
                "Resource": [arn_table_user, f"{arn_table_user}/index/*"],
            },
            {
                "Sid": "DataTable",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:GetItem",
                    "dynamodb:BatchGetItem",
                    "dynamodb:Query",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:BatchWriteItem",
                ],
                "Resource": f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_data']}",
            },
            {
                "Sid": "DataBucketObjects",
                "Effect": "Allow",
                # PutObject covers the multipart upload (create, parts, complete); the tag
                # of an object sent in parts is set at its creation and removed when named
                "Action": [
                    "s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                    "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts",
                    "s3:PutObjectTagging", "s3:DeleteObjectTagging", "s3:GetObjectTagging",
                ],
                "Resource": f"{arn_bucket}/*",
            },
            {
                "Sid": "DataBucketList",
                "Effect": "Allow",
                "Action": ["s3:ListBucket"],
                "Resource": arn_bucket,
            },
        ],
    }
    if notify_api_id:
        policy["Statement"] += [
            {
                "Sid": "NotifyTable",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem",
                    "dynamodb:DeleteItem", "dynamodb:BatchWriteItem",
                ],
                "Resource": f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_notify']}",
            },
            {
                "Sid": "NotifyPost",
                "Effect": "Allow",
                "Action": ["execute-api:ManageConnections"],
                "Resource": f"arn:aws:execute-api:{region}:{account_id}:{notify_api_id}/*",
            },
        ]
    return policy


def api_role_ensure(iam, names, region, account_id, notify_api_id=None):
    return lambda_role_ensure(iam, names["lambda_role"], role_policy_build(names, region, account_id, notify_api_id))


def lambda_env_build(names, service_config, notify_endpoint=None):
    """notify_endpoint: the https endpoint of the stage of the websocket api,
    when the deployment has the notification channel."""
    env = {
        "TABLE_DATA": names["table_data"],
        "BUCKET_DATA": names["bucket_data"],
        "TABLE_USER": names["table_user"],
        "SERVICE_CONFIG": json.dumps(service_config, separators=(",", ":"), sort_keys=True),
    }
    if notify_endpoint:
        env["TABLE_NOTIFY"] = names["table_notify"]
        env["NOTIFY_ENDPOINT"] = notify_endpoint
    return env


def api_lambda_ensure(
    lambda_client, names, config, role_arn, service_config, assume_wait_sec=ROLE_ASSUME_WAIT_SEC, notify_endpoint=None
):
    """service_config: config_gen.service_config_build(); the test hands a
    variant of it (small limits). the creation is tried again while lambda
    can not assume the role yet."""
    return lambda_function_ensure(
        lambda_client,
        names["lambda_function"],
        config["doc_page_storage"]["lambda"],
        role_arn,
        lambda_env_build(names, service_config, notify_endpoint),
        lambda_zip_build(
            DIR_BACKEND, [PATH_ID_UTIL, PATH_USER_IDENTITY_UTIL, PATH_CLIENT_INSTANCE_UTIL, PATH_NOTIFY_CHANNEL_UTIL]
        ),
        assume_wait_sec=assume_wait_sec,
    )


# --------------------------------------------------------- notification channel


def notify_table_ensure(dynamodb, table_name):
    """the tickets, the channels and their topics
    (notify_channel_util.py): PK pk + SK sk, rows ending by themselves (the
    time to live of the attribute ttl)."""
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
    step_try(
        f"the time to live of {table_name} (rows of a channel that never said goodbye end by themselves; "
        "without it they stay, read by nobody)",
        table_ttl_ensure, dynamodb, table_name, NOTIFY_TTL_ATTRIBUTE,
    )


def notify_routes_ensure(apigw, api_id, lambda_arn, region, throttle):
    """the integration, the routes and the stage of the websocket api; a
    deployment when anything changed."""
    integration_id, is_changed = websocket_lambda_integration_ensure(apigw, api_id, lambda_arn, region)
    for route_key, is_answered in WEBSOCKET_ROUTE_LIST:
        is_changed = websocket_route_ensure(apigw, api_id, route_key, integration_id, is_answered) or is_changed
    websocket_stage_ensure(apigw, api_id, NOTIFY_STAGE, throttle, is_deploy_needed=is_changed)


def notify_remove(dynamodb, apigw, lambda_client, names):
    """what an earlier run made of the channel, now that the config turns it
    off: the websocket api, the permission, the table (channels only: no data
    of anyone is in it)."""
    if http_api_find(apigw, names["websocket_api"]) is not None:
        step_try(f"delete the websocket api {names['websocket_api']}", http_api_delete, apigw, names["websocket_api"])
    step_try(
        "remove the permission of the websocket api to invoke the lambda",
        lambda_invoke_permission_remove, lambda_client, names["lambda_function"], PERMISSION_ID_NOTIFY,
        action_also_list=["lambda:RemovePermission"],
    )
    try:
        dynamodb.describe_table(TableName=names["table_notify"])
        is_table = True
    except dynamodb.exceptions.ResourceNotFoundException:
        is_table = False
    if is_table:
        step_try(f"delete the table {names['table_notify']}", table_delete, dynamodb, names["table_notify"])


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
        f"All storage service AWS resources with prefix {config['name_prefix']!r} will be "
        "deleted, with every space, partition and item the service holds."
    )
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    logs = aws_client_make(config, "logs")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")

    step_try(f"delete the http api {names['http_api']}", http_api_delete, apigw, names["http_api"])
    step_try(f"delete the websocket api {names['websocket_api']}", http_api_delete, apigw, names["websocket_api"])
    step_try(f"delete the lambda {names['lambda_function']}", lambda_delete, lambda_client, names["lambda_function"])
    step_try(
        f"delete the log group of the lambda {names['lambda_function']} (it stays, with the logs it holds)",
        lambda_log_group_delete, logs, names["lambda_function"],
    )
    step_try(f"delete the role {names['lambda_role']}", lambda_role_delete, iam, names["lambda_role"])
    step_try(f"delete the table {names['table_data']}", data_table_delete, dynamodb, names["table_data"])
    step_try(f"delete the table {names['table_notify']}", table_delete, dynamodb, names["table_notify"])
    step_try(f"delete the bucket {names['bucket_data']} with its objects", bucket_delete, s3, names["bucket_data"])


def data_table_delete(dynamodb, table_name):
    """the table, gone when this returns: an ensure run right after finds no
    table of that name half removed."""
    table_delete(dynamodb, table_name)
    dynamodb.get_waiter("table_not_exists").wait(TableName=table_name)


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]
    service = config["doc_page_storage"]

    cognito_gen = cognito_gen_load()
    pool_id = cognito_gen["cognito"]["user_pool_id"]
    client_id_list = client_id_list_get(cognito_gen)
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    # the user table belongs to _0_auth_cognito (own name prefix), so its
    # actual name is read from that sub-project's generated config
    names["table_user"] = cognito_gen["user_table"]["table_name"]
    is_notify = notify_is_enabled(config)

    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")
    sts = aws_client_make(config, "sts")
    account_id = sts.get_caller_identity()["Account"]

    step_try(f"the data table {names['table_data']}", data_table_ensure, dynamodb, names["table_data"])
    step_try(
        f"the data bucket {names['bucket_data']} with its cors and lifecycle",
        data_bucket_ensure, s3, names["bucket_data"], region, config["name_prefix"], service["data"]["upload_keep_day"],
        int((service.get("upload_parted") or {}).get("expire_day", 1)),
    )

    # the notification channel: its table and its api before the role,
    # which names them; its routes after the lambda, which they invoke
    notify_api_id, notify_url, notify_endpoint = None, "", None
    if is_notify:
        step_try(f"the notify table {names['table_notify']}", notify_table_ensure, dynamodb, names["table_notify"])
        is_ws_ok, ws_api = step_try(
            f"the websocket api {names['websocket_api']}", websocket_api_ensure, apigw, names["websocket_api"]
        )
        if is_ws_ok:
            notify_api_id = ws_api[0]
            notify_url, notify_endpoint = websocket_endpoint_build(ws_api[1], NOTIFY_STAGE)
    else:
        print("notifications are off in the config (doc_page_storage.notify.enabled): deployed without the channel")
    service_config = service_config_build(config, cognito_gen, notify_url)

    is_role_ok, role_arn = step_try(
        f"the lambda role {names['lambda_role']}", api_role_ensure, iam, names, region, account_id, notify_api_id
    )
    lambda_arn = None
    if is_role_ok:
        _is_ok, lambda_arn = step_try(
            f"the lambda {names['lambda_function']}",
            api_lambda_ensure, lambda_client, names, config, role_arn, service_config, ROLE_ASSUME_WAIT_SEC,
            notify_endpoint,
        )

    is_api_ok, api = step_try(f"the http api {names['http_api']}", http_api_ensure, apigw, names["http_api"], CORS_CONFIG_API)
    api_id, api_endpoint = api if is_api_ok else (None, None)
    if is_api_ok and lambda_arn:
        is_route_ok, _value = step_try(
            "the authorizer, the lambda integration, the routes and the stage of the http api",
            http_api_routes_ensure, apigw, api_id, lambda_arn, issuer, client_id_list,
        )
        if is_route_ok:
            step_try(
                "the request rate limit of the http api",
                api_stage_throttle_ensure, apigw, api_id, service["throttle"],
            )
        step_try(
            "the permission of api gateway to invoke the lambda",
            lambda_invoke_permission_ensure, lambda_client, names["lambda_function"], region, account_id, api_id,
        )

    if is_notify and notify_api_id and lambda_arn:
        step_try(
            "the integration, the routes and the stage of the websocket api",
            notify_routes_ensure, apigw, notify_api_id, lambda_arn, region, service["notify"]["throttle"],
        )
        step_try(
            "the permission of the websocket api to invoke the lambda",
            lambda_invoke_permission_ensure, lambda_client, names["lambda_function"], region, account_id,
            notify_api_id, PERMISSION_ID_NOTIFY,
            action_also_list=["lambda:GetPolicy", "lambda:RemovePermission"],
        )
    elif not is_notify:
        notify_remove(dynamodb, apigw, lambda_client, names)

    config_gen = config_gen_load()
    config_gen["doc_page_storage"] = {
        "api_endpoint": api_endpoint,
        "api_id": api_id,
        "lambda_function": names["lambda_function"],
        "lambda_arn": lambda_arn,
        "lambda_role": names["lambda_role"],
        "table_data": names["table_data"],
        "bucket_data": names["bucket_data"],
        "table_user": names["table_user"],
        "cognito_issuer": issuer,
        "cognito_client_id_list": client_id_list,
        # the notification channel: absent values when the config turns it off
        "notify_url": notify_url or None,
        "notify_endpoint": notify_endpoint,
        "websocket_api_id": notify_api_id,
        "table_notify": names["table_notify"] if is_notify else None,
    }
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: api endpoint {api_endpoint}")
    if is_notify:
        print(f"notification channel: {notify_url or 'not made (see the denied calls)'}")
    print(f"accepted app clients ({len(client_id_list)}): {', '.join(client_id_list)}")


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
