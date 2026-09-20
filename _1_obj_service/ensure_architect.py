# ensure all aws resource instances of the obj service, in dependency order:
#   2 dag tables + 2 timeline tables + rel-head table -> lambda role
#   -> lambda function -> http api (jwt authorizer, route)
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# generated ids are saved to config_gen.yaml. no frontend resources
# (no web bucket / cloudfront); clients call the http api endpoint directly.
#
# generic ensure/delete logic lives in /aws_utils/ (see
# /doc/aws_oa_impl.md#shared-utilities-aws_utils); this script only holds
# what is specific to this service: table schemas, role policy, lambda env.
#
# cognito ids come from ../_0_auth_cognito/config_gen.yaml (run
# ensure_cognito.py + ensure_user_table.py there first).
#
# delete everything:            python ensure_architect.py --delete all
# delete under an old prefix:   python ensure_architect.py --delete all --assume-prefix xxx

import argparse
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    PATH_ID_UTIL,
    api_route_ensure,
    api_stage_ensure,
    delete_confirm,
    http_api_delete,
    http_api_ensure,
    jwt_authorizer_ensure,
    lambda_delete,
    lambda_function_ensure,
    lambda_integration_ensure,
    lambda_invoke_permission_ensure,
    lambda_role_delete,
    lambda_role_ensure,
    lambda_zip_build,
    table_delete,
    table_ensure,
)
from config_gen import (
    TABLE_KEY_LIST,
    aws_client_make,
    cognito_gen_load,
    config_gen_load,
    config_gen_save,
    config_load,
    names_build,
)

DIR_BACKEND = DIR_SELF / "backend"

ROUTE_KEY_API = "ANY /api/{proxy+}"


def args_parse():
    parser = argparse.ArgumentParser(
        description="ensure or delete the obj service architecture"
    )
    parser.add_argument(
        "--delete", choices=["all"], help="delete all maintained AWS resources"
    )
    parser.add_argument(
        "--assume-prefix",
        help="use this resource name prefix instead of the prefix in local config",
    )
    args = parser.parse_args()
    if args.assume_prefix is not None and args.delete != "all":
        parser.error("--assume-prefix can only be used with --delete all")
    return args


# --------------------------------------------------------------------- tables


def obj_table_ensure(dynamodb, table_name):
    """object metadata of one history model, one row per object, keyed by
    owner. holds type_id, deleted status, times, and (dag model) the HEAD
    version id."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "user_id", "AttributeType": "S"},
            {"AttributeName": "obj_id", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "user_id", "KeyType": "HASH"},
            {"AttributeName": "obj_id", "KeyType": "RANGE"},
        ],
    )


def version_dag_table_ensure(dynamodb, table_name):
    """version items of the dag model, one partition per object, keyed by a
    random version id. the graph structure lives in the parent_dict attribute
    of each item."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "obj_id", "AttributeType": "S"},
            {"AttributeName": "version_id", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "obj_id", "KeyType": "HASH"},
            {"AttributeName": "version_id", "KeyType": "RANGE"},
        ],
    )


def version_timeline_table_ensure(dynamodb, table_name):
    """version items of the timeline model, one partition per object, keyed
    by the unix ms time stamp (a number sort key), so range queries and
    'latest = HEAD' are plain sort key conditions."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "obj_id", "AttributeType": "S"},
            {"AttributeName": "time_stamp", "AttributeType": "N"},
        ],
        key_schema=[
            {"AttributeName": "obj_id", "KeyType": "HASH"},
            {"AttributeName": "time_stamp", "KeyType": "RANGE"},
        ],
    )


def rel_head_table_ensure(dynamodb, table_name):
    """relationships between objects, one row per relationship, as logged by
    the HEAD version of the host object (historical relationship states live
    in the version items, not here). the partition key answers 'which guests
    does this host point at'; gsi_guest_obj_id answers the reverse direction,
    KEYS_ONLY + a second lookup per row (aws_oa gsi preference)."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "host_obj_id", "AttributeType": "S"},
            {"AttributeName": "rel_id", "AttributeType": "S"},
            {"AttributeName": "guest_obj_id", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "host_obj_id", "KeyType": "HASH"},
            {"AttributeName": "rel_id", "KeyType": "RANGE"},
        ],
        gsi_list=[
            {
                "IndexName": "gsi_guest_obj_id",
                "KeySchema": [{"AttributeName": "guest_obj_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )


def obj_tables_ensure(dynamodb, names):
    """the table pair of the dag model, the table pair of the timeline model,
    and the shared rel-head table. objects of different history models are
    stored in different tables."""
    obj_table_ensure(dynamodb, names["table_obj_dag"])
    version_dag_table_ensure(dynamodb, names["table_version_dag"])
    obj_table_ensure(dynamodb, names["table_obj_timeline"])
    version_timeline_table_ensure(dynamodb, names["table_version_timeline"])
    rel_head_table_ensure(dynamodb, names["table_rel_head"])


# ---------------------------------------------------------------- role/lambda


def role_policy_build(names, region, account_id, is_version_delete_allowed=True):
    """policy of the api lambda execution role: cloudwatch logs, read of the
    user table (owned by _0_auth_cognito), item access on the four obj
    tables. DeleteItem on the version tables is optional so the test script
    can build a second role proving transaction rollback (a permanent
    removal whose version deletes are denied must leave everything intact)."""
    version_actions = [
        "dynamodb:Query",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
    ]
    if is_version_delete_allowed:
        version_actions.append("dynamodb:DeleteItem")
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "Logs",
                "Effect": "Allow",
                "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                "Resource": "*",
            },
            {
                "Sid": "UserTableRead",
                "Effect": "Allow",
                "Action": ["dynamodb:Query"],
                "Resource": [
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_user']}",
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_user']}/index/*",
                ],
            },
            {
                "Sid": "ObjTables",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:Query",
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                ],
                "Resource": [
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_obj_dag']}",
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_obj_timeline']}",
                ],
            },
            {
                "Sid": "VersionTables",
                "Effect": "Allow",
                "Action": version_actions,
                "Resource": [
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_version_dag']}",
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_version_timeline']}",
                ],
            },
            {
                "Sid": "RelHeadTable",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:Query",
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                ],
                "Resource": [
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_rel_head']}",
                    f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_rel_head']}/index/*",
                ],
            },
        ],
    }


def api_role_ensure(iam, names, region, account_id):
    return lambda_role_ensure(
        iam, names["lambda_role"], role_policy_build(names, region, account_id)
    )


def lambda_env_build(names, config):
    service_config = config["obj_service"]
    return {
        "TABLE_OBJ_DAG": names["table_obj_dag"],
        "TABLE_VERSION_DAG": names["table_version_dag"],
        "TABLE_OBJ_TIMELINE": names["table_obj_timeline"],
        "TABLE_VERSION_TIMELINE": names["table_version_timeline"],
        "TABLE_REL_HEAD": names["table_rel_head"],
        "TABLE_USER": names["table_user"],
        "GROUP_ACCESS": service_config["cognito"]["group_access"],
        "GROUP_ADMIN": service_config["cognito"]["group_admin"],
    }


def api_lambda_ensure(lambda_client, names, config, role_arn):
    return lambda_function_ensure(
        lambda_client,
        names["lambda_function"],
        config["obj_service"]["lambda"],
        role_arn,
        lambda_env_build(names, config),
        lambda_zip_build(DIR_BACKEND, [PATH_ID_UTIL]),
    )


# --------------------------------------------------------------------- delete


def architecture_delete(config, names):
    delete_confirm(
        f"All obj service AWS resources with prefix {config['name_prefix']!r} "
        "will be deleted."
    )

    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")

    http_api_delete(apigw, names["http_api"])
    lambda_delete(lambda_client, names["lambda_function"])
    lambda_role_delete(iam, names["lambda_role"])
    for table_key in TABLE_KEY_LIST:
        table_delete(dynamodb, names[table_key])


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]

    cognito_gen = cognito_gen_load()
    pool_id = cognito_gen["cognito"]["user_pool_id"]
    app_client = config["obj_service"]["cognito"]["app_client"]
    client_id = cognito_gen["cognito"]["app_client_ids"][app_client]
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"

    # the user table belongs to _0_auth_cognito (own name prefix), so its
    # actual name is read from that sub-project's generated config
    if "user_table" not in cognito_gen:
        raise SystemExit(
            "user_table not found in _0_auth_cognito/config_gen.yaml, "
            "run _0_auth_cognito/ensure_user_table.py first"
        )
    names["table_user"] = cognito_gen["user_table"]["table_name"]

    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    sts = aws_client_make(config, "sts")
    account_id = sts.get_caller_identity()["Account"]

    obj_tables_ensure(dynamodb, names)

    role_arn = api_role_ensure(iam, names, region, account_id)
    lambda_arn = api_lambda_ensure(lambda_client, names, config, role_arn)

    api_id, api_endpoint = http_api_ensure(apigw, names["http_api"])
    authorizer_id = jwt_authorizer_ensure(apigw, api_id, issuer, client_id)
    integration_id = lambda_integration_ensure(apigw, api_id, lambda_arn)
    api_route_ensure(apigw, api_id, ROUTE_KEY_API, integration_id, authorizer_id)
    api_stage_ensure(apigw, api_id)
    lambda_invoke_permission_ensure(
        lambda_client, names["lambda_function"], region, account_id, api_id
    )

    config_gen = config_gen_load()
    config_gen["obj_service"] = {
        **{table_key: names[table_key] for table_key in TABLE_KEY_LIST},
        "lambda_arn": lambda_arn,
        "api_id": api_id,
        "api_endpoint": api_endpoint,
        "cognito_client_id": client_id,
        "cognito_issuer": issuer,
    }
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: api endpoint {api_endpoint}")


def main():
    args = args_parse()
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)

    if args.delete == "all":
        architecture_delete(config, names)
        return
    architecture_ensure(config, names)


if __name__ == "__main__":
    main()
