# ensure the dynamodb user table (source of truth of who a user is) and the
# rows of the users listed in config. see auth_cognito_impl.md#user-table
#
#   ensure table -> for each config user: ensure its rows -> save user ids
#
# the rows are the ones of the shared module /aws_utils/user_identity_util.py
# (identity row, profile row, lock row), written through that module, so this
# script, the account service and every other service agree on them. a user
# from before profile rows keeps its user_id and its rows, and gets the
# profile and lock row it lacks.
#
# table name is {name_prefix}-user, prefix from ./config.yaml (each service
# has its own prefix). other services find this table name via config_gen.yaml.
# run ensure_cognito.py first: this script reads user pool id from config_gen.yaml.

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_utils import AUTH_SYSTEM_COGNITO, aws_client_make, table_ensure, user_ensure
from ensure_cognito import (
    cognito_client_make,
    config_gen_load,
    config_gen_save,
    config_load,
)

GSI_AUTH_ID = "gsi_auth_id"

# origin of a profile row made by this script
ORIGIN_SCRIPT = "script"


def table_user_name_build(config):
    """the user table keeps the name it was created with, from before the
    '--' separator rule (/doc/aws_oa.md#sub-project-namespace)."""
    return f"{config['name_prefix']}-user"


# ---------------------------------------------------------------------- table


def user_table_ensure(dynamodb, table_name):
    """dynamodb: a low level client (boto3.client("dynamodb")), as everywhere
    in this script and in the shared module."""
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
                "IndexName": GSI_AUTH_ID,
                "KeySchema": [{"AttributeName": "auth_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )


# ----------------------------------------------------------------------- rows


def cognito_sub_get(cognito, pool_id, username):
    user = cognito.admin_get_user(UserPoolId=pool_id, Username=username)
    for attr in user["UserAttributes"]:
        if attr["Name"] == "sub":
            return attr["Value"]
    raise ValueError(f"user {username} has no sub attribute")


def user_rows_ensure(dynamodb, table_name, pool_id, cognito, user_config):
    """ensure the rows of one config user: its identity in the pool mapped to
    a user_id, a profile row, a lock row. returns the user_id."""
    username = user_config["username"]
    sub = cognito_sub_get(cognito, pool_id, username)
    profile, is_created = user_ensure(
        dynamodb,
        table_name,
        AUTH_SYSTEM_COGNITO,
        sub,
        username=username,
        email=user_config["email"],
        name=user_config.get("name", ""),
        origin=ORIGIN_SCRIPT,
    )
    user_id = profile["user_id"]
    if is_created:
        print(f"user {username}: rows created (user_id {user_id}, sub {sub})")
    else:
        print(f"user {username}: rows ok (user_id {user_id}, status {profile['status']})")
    return user_id


# ----------------------------------------------------------------------- main


def user_table_rows_ensure():
    """ensure the table and the rows of the config users, then save the table
    name and the user ids to config_gen.yaml."""
    config = config_load()
    table_name = table_user_name_build(config)

    config_gen = config_gen_load()
    pool_id = config_gen.get("cognito", {}).get("user_pool_id")
    if pool_id is None:
        raise SystemExit("user pool id not found in config_gen.yaml, run ensure_cognito.py first")

    dynamodb = aws_client_make(config, "dynamodb")
    cognito = cognito_client_make(config)

    user_table_ensure(dynamodb, table_name)

    user_ids = {}
    for user_config in config["cognito"]["user_pool"].get("users", []):
        username = user_config["username"]
        user_ids[username] = user_rows_ensure(dynamodb, table_name, pool_id, cognito, user_config)

    config_gen["user_table"] = {"table_name": table_name, "user_ids": user_ids}
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: user table {table_name}, user ids {user_ids}")
    return config_gen["user_table"]


def main():
    user_table_rows_ensure()


if __name__ == "__main__":
    main()
