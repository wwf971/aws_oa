# ensure the aws resource instances of the account service, in dependency order:
#   request table -> lambda role -> lambda function
#   -> http api (jwt authorizer, routes, stage, rate limits)
#
# the account service is the http api + lambda through which an account
# admin issues, changes and revokes accounts of the user pool, and a person
# asks for an account: auth_cognito_impl.md#account-service. it needs the
# user pool and the user table, so ensure_cognito.py and ensure_user_table.py
# run first (ensure_architect.py runs all three in order).
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# generic ensure/delete logic lives in /aws_utils/; this script only holds
# what is specific to the service: table schema, role policy, lambda env,
# routes. the generated ids, and the four values a doc page needs for an auth
# provider, are saved to config_gen.yaml.
#
# an aws call the deploying iam user is denied is recorded, the steps that do
# not depend on it still run, and a re-run after the permission is added
# does the rest (aws_utils.step_try).

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    PATH_ID_UTIL,
    PATH_USER_IDENTITY_UTIL,
    api_route_ensure,
    api_stage_ensure,
    api_stage_throttle_ensure,
    aws_client_make,
    denied_report,
    http_api_delete,
    http_api_ensure,
    jwt_authorizer_ensure,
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
    table_ttl_ensure,
)
from ensure_cognito import config_gen_load, config_gen_save, config_load
from ensure_user_table import table_user_name_build

DIR_BACKEND = DIR_SELF / "backend"

# the routes of api gateway. the lambda tells the single routes of the
# contract apart (backend/lambda_function.py); api gateway only decides which
# ones need a token
ROUTE_REGISTER_REQUEST = "POST /register/request"
ROUTE_PUBLIC_LIST = ["GET /status", ROUTE_REGISTER_REQUEST]
ROUTE_TOKEN_LIST = [
    "GET /me",
    "POST /me/{proxy+}",
    "GET /admin/{proxy+}",
    "POST /admin/{proxy+}",
]

# the page calls the api from any origin (a development server, a static
# page), with a bearer token and no cookie
CORS_CONFIG = {
    "AllowOrigins": ["*"],
    "AllowMethods": ["GET", "POST", "OPTIONS"],
    "AllowHeaders": ["authorization", "content-type"],
    "MaxAge": 3600,
}

# attribute of the request table holding the unix time (seconds) after which
# dynamodb removes a row
REQUEST_TTL_ATTRIBUTE = "expire_at"

# a role made a moment ago can take minutes until lambda can assume it
# (/doc/aws_oa_impl.md#iam-propagation)
ROLE_ASSUME_WAIT_SEC = 600


def names_build(config):
    """names of the aws resource instances of the account service, built from
    the name prefix of this sub-project and terminated by the '--' separator
    (/doc/aws_oa.md#sub-project-namespace): {prefix}--{resource-name}. the
    user table is older than that rule and keeps its name."""
    prefix = config["name_prefix"]
    return {
        "table_user": table_user_name_build(config),
        "table_request": f"{prefix}--account-request",
        "lambda_role": f"{prefix}--account-api-role",
        "lambda_function": f"{prefix}--account-api",
        "http_api": f"{prefix}--account-api",
    }


# ---------------------------------------------------------------------- table


def table_request_ensure(dynamodb, table_name):
    """requests for an account. row_type 'request' holds the open requests
    (one partition: listed and counted with one query), row_type 'email'
    holds which request an email has open. rows expire by time to live.
    see backend/request_table.py."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "row_type", "AttributeType": "S"},
            {"AttributeName": "row_key", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "row_type", "KeyType": "HASH"},
            {"AttributeName": "row_key", "KeyType": "RANGE"},
        ],
    )
    # without time to live the service still treats an expired request as
    # gone; the rows are only not removed from the table
    step_try(
        f"time to live of the table {table_name} turned on (expired requests are "
        "hidden by the service, their rows stay in the table)",
        table_ttl_ensure, dynamodb, table_name, REQUEST_TTL_ATTRIBUTE,
    )


# ---------------------------------------------------------------- role/lambda


def role_policy_build(names, region, account_id, pool_id):
    """policy of the lambda execution role, which is everything an account
    admin can reach through the service: its own log, admin calls on ONE
    user pool, the rows of the user table and of the request table."""
    arn_log_group = (
        f"arn:aws:logs:{region}:{account_id}:log-group:/aws/lambda/{names['lambda_function']}"
    )
    arn_table_user = f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_user']}"
    arn_table_request = f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_request']}"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "Logs",
                "Effect": "Allow",
                "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                "Resource": [arn_log_group, f"{arn_log_group}:*"],
            },
            {
                "Sid": "UserPool",
                "Effect": "Allow",
                "Action": [
                    "cognito-idp:AdminGetUser",
                    "cognito-idp:ListUsers",
                    "cognito-idp:ListGroups",
                    "cognito-idp:ListUsersInGroup",
                    "cognito-idp:AdminListGroupsForUser",
                    "cognito-idp:AdminCreateUser",
                    "cognito-idp:AdminUpdateUserAttributes",
                    "cognito-idp:AdminAddUserToGroup",
                    "cognito-idp:AdminRemoveUserFromGroup",
                    "cognito-idp:AdminDisableUser",
                    "cognito-idp:AdminEnableUser",
                    "cognito-idp:AdminUserGlobalSignOut",
                    "cognito-idp:AdminResetUserPassword",
                    "cognito-idp:AdminSetUserMFAPreference",
                    "cognito-idp:AdminDeleteUser",
                ],
                "Resource": f"arn:aws:cognito-idp:{region}:{account_id}:userpool/{pool_id}",
            },
            {
                "Sid": "UserTable",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:GetItem",
                    "dynamodb:Query",
                    "dynamodb:Scan",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                ],
                "Resource": [arn_table_user, f"{arn_table_user}/index/*"],
            },
            {
                "Sid": "RequestTable",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:GetItem",
                    "dynamodb:Query",
                    "dynamodb:PutItem",
                    "dynamodb:DeleteItem",
                ],
                "Resource": arn_table_request,
            },
        ],
    }


def lambda_env_build(names, config, pool_id, client_id):
    """the settings of the service, read by backend/service_shared.py."""
    service_config = config["account_service"]
    request_config = service_config["register_request"]
    return {
        "USER_POOL_ID": pool_id,
        "CLIENT_ID": client_id,
        "TABLE_USER": names["table_user"],
        "TABLE_REQUEST": names["table_request"],
        "GROUP_ADMIN": service_config["cognito"]["group_admin"],
        "GROUP_DEFAULT_LIST": ",".join(service_config["cognito"]["group_default_list"]),
        "IS_REGISTER_REQUEST_OFFERED": "true" if request_config["is_offered"] else "false",
        "REQUEST_OPEN_COUNT_MAX": str(request_config["open_count_max"]),
        "REQUEST_TTL_DAY": str(request_config["ttl_day"]),
        "IS_EMAIL_SENT": "true" if service_config["is_email_sent"] else "false",
    }


def account_role_ensure(iam, names, region, account_id, pool_id):
    return lambda_role_ensure(
        iam, names["lambda_role"], role_policy_build(names, region, account_id, pool_id)
    )


def account_lambda_ensure(lambda_client, names, config, role_arn, pool_id, client_id):
    """the backend folder plus the two shared modules it imports as top level
    modules (the user table rows, id issuing)."""
    return lambda_function_ensure(
        lambda_client,
        names["lambda_function"],
        config["account_service"]["lambda"],
        role_arn,
        lambda_env_build(names, config, pool_id, client_id),
        lambda_zip_build(DIR_BACKEND, [PATH_USER_IDENTITY_UTIL, PATH_ID_UTIL]),
        assume_wait_sec=ROLE_ASSUME_WAIT_SEC,
    )


# ------------------------------------------------------------------- http api


def account_api_ensure(apigw, lambda_client, names, region, account_id, lambda_arn, issuer, client_id_list):
    """the http api in front of the lambda: /status and /register/request
    are answered without a token, /me... and /admin/... only with an access
    token the pool issued to one of the accepted app clients. returns
    (api_id, api_endpoint)."""
    api_id, api_endpoint = http_api_ensure(apigw, names["http_api"], cors_config=CORS_CONFIG)
    authorizer_id = jwt_authorizer_ensure(apigw, api_id, issuer, client_id_list)
    integration_id = lambda_integration_ensure(apigw, api_id, lambda_arn)
    for route_key in ROUTE_PUBLIC_LIST:
        api_route_ensure(apigw, api_id, route_key, integration_id)
    for route_key in ROUTE_TOKEN_LIST:
        api_route_ensure(apigw, api_id, route_key, integration_id, authorizer_id)
    api_stage_ensure(apigw, api_id)
    lambda_invoke_permission_ensure(
        lambda_client, names["lambda_function"], region, account_id, api_id
    )
    return api_id, api_endpoint


def account_api_throttle_ensure(apigw, api_id, config):
    """rate limits of api gateway: one for every route, and a low one for
    the one write that needs no token."""
    throttle_config = config["account_service"]["throttle"]
    api_stage_throttle_ensure(
        apigw,
        api_id,
        throttle_default=throttle_config["default"],
        throttle_by_route={ROUTE_REGISTER_REQUEST: throttle_config["register_request"]},
    )


# ----------------------------------------------------------------------- main


def auth_provider_text_build(auth_provider):
    """the block to paste into the entry of an auth provider object of a doc
    page (type aws-utils.auth-cognito), under metadata."""
    return yaml.safe_dump({"auth": auth_provider}, sort_keys=False).rstrip()


def account_service_ensure():
    """ensure the account service, then save what was made, and the four
    values of an auth provider, to config_gen.yaml."""
    config = config_load()
    names = names_build(config)
    region = config["aws"]["region_name"]
    service_config = config["account_service"]

    config_gen = config_gen_load()
    cognito_gen = config_gen.get("cognito", {})
    if "user_pool_id" not in cognito_gen or "user_table" not in config_gen:
        raise SystemExit(
            "user pool id or user table not found in config_gen.yaml, "
            "run ensure_cognito.py and ensure_user_table.py first"
        )
    pool_id = cognito_gen["user_pool_id"]
    client_ids = cognito_gen["app_client_ids"]
    client_id = client_ids[service_config["cognito"]["app_client"]]
    client_id_list = [client_ids[name] for name in service_config["cognito"]["app_client_accepted_list"]]
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    # the user table has its name saved by ensure_user_table.py
    names["table_user"] = config_gen["user_table"]["table_name"]

    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    account_id = aws_client_make(config, "sts").get_caller_identity()["Account"]

    service_gen = dict(config_gen.get("account_service", {}))
    service_gen.update(
        {
            "table_request": names["table_request"],
            "lambda_role": names["lambda_role"],
            "lambda_function": names["lambda_function"],
        }
    )

    step_try(
        f"request table {names['table_request']} ensured (requests for an account cannot be kept)",
        table_request_ensure, dynamodb, names["table_request"],
    )
    is_role_done, role_arn = step_try(
        f"lambda role {names['lambda_role']} ensured (no lambda, no http api: no account service)",
        account_role_ensure, iam, names, region, account_id, pool_id,
    )
    is_lambda_done, lambda_arn = False, None
    if is_role_done:
        is_lambda_done, lambda_arn = step_try(
            f"lambda function {names['lambda_function']} ensured (no http api: no account service)",
            account_lambda_ensure, lambda_client, names, config, role_arn, pool_id, client_id,
        )
    is_api_done, api = False, None
    if is_lambda_done:
        service_gen["lambda_arn"] = lambda_arn
        is_api_done, api = step_try(
            f"http api {names['http_api']} ensured (the account service cannot be reached)",
            account_api_ensure,
            apigw, lambda_client, names, region, account_id, lambda_arn, issuer, client_id_list,
        )
    if is_api_done:
        service_gen["api_id"], service_gen["api_endpoint"] = api
        step_try(
            "rate limits of the http api set (requests are not throttled by api gateway)",
            account_api_throttle_ensure, apigw, api[0], config,
        )

    auth_provider = {"region": region, "userPoolId": pool_id, "clientId": client_id}
    if "api_endpoint" in service_gen:
        auth_provider["accountApiUrl"] = service_gen["api_endpoint"]
    config_gen["account_service"] = service_gen
    config_gen["auth_provider"] = auth_provider
    config_gen_save(config_gen)
    print("saved to config_gen.yaml: account service, auth provider")
    return auth_provider


def auth_provider_print(auth_provider):
    print("\nauth provider of a doc page (metadata of an object of the type aws-utils.auth-cognito):\n")
    print(auth_provider_text_build(auth_provider))
    if "accountApiUrl" not in auth_provider:
        print("\naccountApiUrl is missing: the http api of the account service is not ensured yet")


def account_service_delete(config, names):
    """remove the aws resource instances of the account service, and the
    log group lambda made for the function. the user pool and the user table
    are not part of it."""
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    logs = aws_client_make(config, "logs")
    for text_need, operation, client, resource_name in [
        ("http api deleted", http_api_delete, apigw, names["http_api"]),
        ("lambda function deleted", lambda_delete, lambda_client, names["lambda_function"]),
        ("log group of the lambda function deleted", lambda_log_group_delete, logs, names["lambda_function"]),
        ("lambda role deleted", lambda_role_delete, iam, names["lambda_role"]),
        ("request table deleted", table_delete, dynamodb, names["table_request"]),
    ]:
        step_try(f"{text_need}: {resource_name}", operation, client, resource_name)


def main():
    auth_provider_print(account_service_ensure())
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
