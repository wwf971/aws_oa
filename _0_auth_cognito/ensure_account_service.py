# ensure the aws resource instances of the account service, in dependency order:
#   request table -> lambda role -> lambda function
#   -> the pool trigger (the pool may invoke the function; the pool asks it
#      while a person registers) -> public signup of the pool, when configured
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

import json
import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    PATH_ID_UTIL,
    PATH_SHARED_CONFIG_UTIL,
    PATH_SIGNUP_POLICY_UTIL,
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
    lambda_permission_ensure,
    lambda_role_delete,
    lambda_role_ensure,
    lambda_zip_build,
    section_row_get,
    signup_policy_read,
    step_try,
    table_delete,
    table_ensure,
    table_ttl_ensure,
)
from ensure_cognito import (
    IDENTITY_PROVIDER_SPEC,
    cognito_client_make,
    config_gen_load,
    config_gen_save,
    config_load,
    group_name_list,
    pool_arn_get,
    pool_trigger_ensure,
    public_signup_ensure,
)
from ensure_user_table import table_user_name_build

from aws_utils.service_architect_util import shared_config_env_build, shared_config_gen_load, statement_shared_config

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

# what the pool asks the function while a person registers
# (backend/pool_trigger.py): who may, the email of the confirmation link, the
# roles and rows of an account whose address is confirmed
POOL_TRIGGER_SOURCE_LIST = ["PreSignUp", "CustomMessage", "PostConfirmation"]
POOL_TRIGGER_STATEMENT_ID = "cognito-trigger-invoke"

# where the sign-up policy is read from (account_service.signup.policy_source)
POLICY_SOURCE_SHARED = "shared"
POLICY_SOURCE_CONFIG = "config"
SECTION_SIGN_UP = "signUp"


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
                    # registering (backend/pool_trigger.py): an account made for a person another
                    # identity provider vouches for, that identity bound to it; a registration
                    # confirmed at the maintenance door
                    "cognito-idp:AdminSetUserPassword",
                    "cognito-idp:AdminLinkProviderForUser",
                    "cognito-idp:AdminConfirmSignUp",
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
                    # an identity bound to a user that must still be there
                    "dynamodb:ConditionCheckItem",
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
        ] + statement_shared_config(region, account_id),
    }


def return_url_pattern_list_read(value):
    """account_service.signup.return_url_pattern_list as the service is told
    it: each entry a pattern, or { pattern, label }."""
    pattern_list = []
    for one in value or []:
        entry = {"pattern": one} if isinstance(one, str) else dict(one) if isinstance(one, dict) else {}
        pattern = entry.get("pattern")
        if not isinstance(pattern, str) or not pattern.startswith(("https://", "http://localhost:")) or "*" not in pattern.partition("://")[2].partition("/")[2] and "*" in pattern:
            raise SystemExit(f"account_service.signup.return_url_pattern_list: a pattern is an https address whose path may hold '*' (one run without '/'), never its host: {one!r}")
        pattern_list.append({"pattern": pattern, "label": str(entry.get("label") or "")})
    return pattern_list


def signup_setting_build(config, cognito_gen=None):
    """what the service is told of registering (env SIGNUP_SETTING, read by
    backend/service_shared.py). the policy here is the one of this
    sub-project's own config, in the shape of the section signUp of the
    shared config (@react-doc/backend_remote/config/doc/README.md#signup):
    it holds when the deployment has no shared config, or policy_source is
    "config". cognito_gen: what ensure_cognito.py recorded (the federated
    client, the domain), None for a stack without them."""
    signup_config = config["account_service"].get("signup") or {}
    source = signup_config.get("policy_source") or POLICY_SOURCE_CONFIG
    if source not in (POLICY_SOURCE_SHARED, POLICY_SOURCE_CONFIG):
        raise SystemExit(f"account_service.signup.policy_source: {POLICY_SOURCE_SHARED} or {POLICY_SOURCE_CONFIG}")
    try:
        policy = signup_policy_read(signup_config.get("policy"), "account_service.signup.policy")
    except ValueError as error:
        raise SystemExit(f"the config does not read: {error}")
    return {
        "policy": policy,
        "isPolicyShared": source == POLICY_SOURCE_SHARED,
        "returnUrlList": list(signup_config.get("return_url_list") or []),
        "returnUrlPatternList": return_url_pattern_list_read(signup_config.get("return_url_pattern_list")),
        "serviceLabel": str(signup_config.get("service_label") or ""),
        "federated": federated_build(config, cognito_gen or {}),
    }


def federated_build(config, cognito_gen):
    """the identity providers a person may sign in through, as a page is told
    (auth.federated of GET /status, and of the auth provider block): the
    hosted domain of the pool, the app client such a session belongs to, the
    providers. {} for a pool without one."""
    name_federated = config["account_service"]["cognito"].get("app_client_federated")
    client_id = (cognito_gen.get("app_client_federated_ids") or {}).get(name_federated)
    if not client_id or not cognito_gen.get("domain"):
        return {}
    spec_by_name = {spec["name"]: key for key, spec in IDENTITY_PROVIDER_SPEC.items()}
    client_config = config["cognito"]["user_pool"]["app_clients"][name_federated]
    provider_list = [
        {"id": name, "way": spec_by_name[name], "label": name}
        for name in client_config.get("identity_providers") or []
        if name in spec_by_name and name in (cognito_gen.get("identity_provider_list") or [])
    ]
    if not provider_list:
        return {}
    return {
        "domain": cognito_gen["domain"],
        "clientId": client_id,
        "scopeList": list((client_config.get("oauth") or {}).get("scopes") or []),
        "providerList": provider_list,
    }


def lambda_env_build(names, config, pool_id, client_id, cognito_gen=None):
    """the settings of the service, read by backend/service_shared.py."""
    service_config = config["account_service"]
    request_config = service_config["register_request"]
    signup_setting = signup_setting_build(config, cognito_gen)
    return dict({
        "SIGNUP_SETTING": json.dumps(signup_setting, separators=(",", ":"), sort_keys=True),
    }, **(shared_config_env_build() if signup_setting["isPolicyShared"] else {}), **{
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
    })


def account_role_ensure(iam, names, region, account_id, pool_id):
    return lambda_role_ensure(
        iam, names["lambda_role"], role_policy_build(names, region, account_id, pool_id)
    )


def account_lambda_ensure(lambda_client, names, config, role_arn, pool_id, client_id, cognito_gen=None):
    """the backend folder plus the shared modules it imports as top level
    modules (the user table rows, id issuing, the shared config, the sign-up
    policy)."""
    return lambda_function_ensure(
        lambda_client,
        names["lambda_function"],
        config["account_service"]["lambda"],
        role_arn,
        lambda_env_build(names, config, pool_id, client_id, cognito_gen),
        lambda_zip_build(DIR_BACKEND, [PATH_USER_IDENTITY_UTIL, PATH_ID_UTIL, PATH_SHARED_CONFIG_UTIL, PATH_SIGNUP_POLICY_UTIL]),
        assume_wait_sec=ROLE_ASSUME_WAIT_SEC,
    )


def account_pool_trigger_ensure(config, lambda_client, names, lambda_arn, pool_id):
    """the pool asks the function while a person registers: the pool may
    invoke it, then it is named as the trigger of the pool, and only then the
    pool takes registrations (when the config says so): who may register is
    decided by the trigger, so the pool never takes one without it."""
    cognito = cognito_client_make(config)
    lambda_permission_ensure(
        lambda_client, names["lambda_function"], POOL_TRIGGER_STATEMENT_ID, "cognito-idp.amazonaws.com",
        pool_arn_get(cognito, pool_id), "the user pool",
    )
    pool_trigger_ensure(cognito, pool_id, lambda_arn, POOL_TRIGGER_SOURCE_LIST)
    public_signup_ensure(cognito, pool_id, config["cognito"]["user_pool"], is_enable_allowed=True)


def signup_report(config, signup_setting):
    """what holds for registering, said at the end of the script; and what
    would not work: a role of the policy the pool has no group for."""
    policy, source_text = signup_setting["policy"], "the config of this sub-project"
    if signup_setting["isPolicyShared"]:
        table_name = shared_config_gen_load().get("table_config")
        if not table_name:
            print("sign-up: policy_source is shared, and the deployment has no shared config yet (run the ensure script of /_doc_page_config): the policy of this config holds until then")
        else:
            row = section_row_get(aws_client_make(config, "dynamodb"), table_name, SECTION_SIGN_UP)
            if row is None:
                print(f"sign-up: the shared config has no section {SECTION_SIGN_UP}: the policy of this config holds")
            else:
                policy, source_text = signup_policy_read(row["value"]), f"the shared config, revision {row['revision']}"
    way_list = [way for way in policy["wayList"] if way == "password" or signup_setting["federated"]]
    print(f"sign-up ({source_text}): mode {policy['mode']}; ways {', '.join(way_list) or 'none'}; "
          f"{len(policy['allowList'])} on the allow list; a new account is given {', '.join(policy['roleList']) or 'no role'}")
    if not config["cognito"]["user_pool"]["self_signup_enabled"] and policy["mode"] != "closed":
        print("  the pool takes no registration (cognito.user_pool.self_signup_enabled is false): whatever the policy says, nobody registers")
    if policy["mode"] != "closed" and not signup_setting["returnUrlList"]:
        print("  account_service.signup.return_url_list is empty: a confirmation email carries a code and no link back to a page")
    role_missing_list = sorted(set(policy["roleList"]) - set(group_name_list(config["cognito"]["user_pool"].get("groups", []))))
    if role_missing_list:
        print(f"  the config of the pool names no group {', '.join(role_missing_list)}: an account that registers is not given it")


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
    signup_setting = signup_setting_build(config, cognito_gen)
    # a session another identity provider signed in is accepted too: the service knows it
    # for one that never passed MFA (backend/service_shared.py CLIENT_ID_FEDERATED_LIST)
    if signup_setting["federated"]:
        client_id_list.append(signup_setting["federated"]["clientId"])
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
            account_lambda_ensure, lambda_client, names, config, role_arn, pool_id, client_id, cognito_gen,
        )
    is_api_done, api = False, None
    if is_lambda_done:
        service_gen["lambda_arn"] = lambda_arn
        step_try(
            "the pool trigger attached, then public signup of the pool as configured (nobody registers by themselves)",
            account_pool_trigger_ensure, config, lambda_client, names, lambda_arn, pool_id,
        )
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
    if signup_setting["federated"]:
        auth_provider["federated"] = signup_setting["federated"]
    step_try("what holds for registering read (it is not said here)", signup_report, config, signup_setting)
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
