# ensure the whole auth backend, in dependency order:
#   user pool (ensure_cognito.py)
#   -> user table and the rows of the config users (ensure_user_table.py)
#   -> account service (ensure_account_service.py)
#
# what these are and how they work together: auth_cognito_impl.md.
# at the end the script prints the four values a doc page needs for an auth
# provider (also saved to config_gen.yaml under auth_provider), and every aws
# call the deploying iam user was denied, with the iam policy that allows
# them: the steps depending on a denied call are left undone, and running the
# script again after the permission is added does them.
#
# ensure everything:            python ensure_architect.py
# delete everything:            python ensure_architect.py --delete all
# delete under an old prefix:   python ensure_architect.py --delete all --assume-prefix xxx

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_utils import aws_client_make, delete_confirm, denied_report, step, step_try, table_delete
from ensure_account_service import (
    account_service_delete,
    account_service_ensure,
    auth_provider_print,
    names_build,
)
from ensure_cognito import (
    cognito_client_make,
    cognito_ensure,
    config_gen_load,
    config_load,
    user_pool_find,
)
from ensure_user_table import user_table_rows_ensure


def args_parse():
    parser = argparse.ArgumentParser(
        description="ensure or delete the auth backend (user pool, user table, account service)"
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


def user_pool_delete(cognito, pool_name):
    pool_id = user_pool_find(cognito, pool_name)
    if pool_id is None:
        print(f"user pool does not exist: {pool_name}")
        return
    pool = cognito.describe_user_pool(UserPoolId=pool_id)["UserPool"]
    domain = pool.get("Domain")
    if domain is not None:
        cognito.delete_user_pool_domain(UserPoolId=pool_id, Domain=domain)
        print(f"user pool domain deleted: {domain}")
    cognito.delete_user_pool(UserPoolId=pool_id)
    print(f"user pool deleted: {pool_name} ({pool_id})")


def architecture_delete(config):
    """the account service first (it uses the other two), then the user
    table, then the user pool with every account in it."""
    prefix = config["name_prefix"]
    pool_name = config["cognito"]["user_pool"]["name"]
    names = names_build(config)
    delete_confirm(
        f"All auth AWS resources will be deleted: the account service and the user "
        f"table of the prefix {prefix!r}, and the user pool {pool_name!r} with every "
        "account in it."
    )

    account_service_delete(config, names)
    step_try(
        f"user table deleted: {names['table_user']}",
        table_delete, aws_client_make(config, "dynamodb"), names["table_user"],
    )
    step_try(
        f"user pool deleted: {pool_name}",
        user_pool_delete, cognito_client_make(config), pool_name,
    )


def architecture_ensure():
    """each stage needs what the stage before it saved to config_gen.yaml. a
    stage that was denied an aws call it cannot go on without is recorded;
    the next stage still runs when an earlier run left it what it needs."""
    step("user pool")
    step_try("the user pool and what is in it ensured", cognito_ensure)
    if "user_pool_id" not in config_gen_load().get("cognito", {}):
        return

    step("user table")
    step_try("the user table and the rows of the config users ensured", user_table_rows_ensure)
    if "user_table" not in config_gen_load():
        return

    step("account service")
    auth_provider_print(account_service_ensure())


def main():
    args = args_parse()
    if args.delete == "all":
        config = config_load()
        if args.assume_prefix is not None:
            config["name_prefix"] = args.assume_prefix
        architecture_delete(config)
    else:
        architecture_ensure()
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
