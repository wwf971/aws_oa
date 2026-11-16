# a throwaway account of the DEPLOYED user pool, for trying a doc page by hand
# (or from a browser test) without touching a configured user:
#
#   python test_user.py create                       an account in no group
#   python test_user.py create --group doc-storage   in the groups named (repeat --group)
#   python test_user.py create --admin               an account admin: in account-admin (it turns its
#                                                    authenticator app on at its first use of the console)
#   python test_user.py group-add --username NAME --group doc-storage
#                                                    put an existing throwaway account in a group
#                                                    (to try what a page does when a role is given later)
#   python test_user.py list                         the throwaway accounts the pool holds
#   python test_user.py remove --username NAME --password PASSWORD [--totp-secret SECRET]
#   python test_user.py remove --username NAME       without a password: by the deploying iam user
#
# create: the account is named {name_prefix}-temp-{time}, has an @example.com
# address, and no message is sent for it (MessageAction SUPPRESS). it starts as
# an issued account does: with a temporary password, which the first sign-in
# replaces. the script prints the user name and that password, and nothing is
# kept on disk.
#
# remove: the account signs in and removes itself (DeleteUser with its own
# token), which needs its password as it is NOW, and the key of its
# authenticator app when it turned one on; then its rows of the user table are
# deleted. without a password the deploying iam user deletes it, when it may.
# `python test.py --clean` removes every throwaway account that is left.
#
# the configured users of the pool are never touched.

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_utils import aws_client_make, denied_report, step_try, timestamp_resource_make
from ensure_cognito import cognito_client_make, config_gen_load, config_load
from test import (
    CognitoRefusal,
    cognito_public_call,
    pool_user_get,
    pool_user_make,
    totp_code_build,
    user_rows_delete,
)

GROUP_ADMIN = "account-admin"


def args_parse():
    parser = argparse.ArgumentParser(description="a throwaway account of the deployed user pool")
    sub = parser.add_subparsers(dest="command")
    create = sub.add_parser("create", help="make a throwaway account and print its user name and temporary password")
    create.add_argument("--group", action="append", default=[], help="a group of the pool the account is put in")
    create.add_argument("--admin", action="store_true", help=f"put it in {GROUP_ADMIN}")
    group_add = sub.add_parser("group-add", help="put a throwaway account in a group of the pool")
    group_add.add_argument("--username", required=True)
    group_add.add_argument("--group", action="append", required=True, help="a group of the pool (repeat for several)")
    sub.add_parser("list", help="the throwaway accounts the pool holds")
    remove = sub.add_parser("remove", help="remove a throwaway account and its rows of the user table")
    remove.add_argument("--username", required=True)
    remove.add_argument("--password", help="its password as it is now: it signs in and removes itself")
    remove.add_argument("--totp-secret", help="the key of its authenticator app, when it turned one on")
    args = parser.parse_args()
    if not args.command:
        parser.error("say what to do: create, group-add, list or remove")
    return args


def context_make():
    config = config_load()
    config_gen = config_gen_load()
    auth_provider = config_gen.get("auth_provider")
    if not auth_provider:
        raise SystemExit("config_gen.yaml has no auth_provider: run ensure_architect.py first")
    ctx = {
        "region": auth_provider["region"],
        "client_id": auth_provider["clientId"],
        "cognito": cognito_client_make(config),
        "pool_id": auth_provider["userPoolId"],
        "prefix": f"{config['name_prefix']}-temp-",
        "dynamodb": aws_client_make(config, "dynamodb"),
        "table_name": config_gen["user_table"]["table_name"],
    }
    return ctx


def temp_user_name_list(ctx):
    return [
        user_raw["Username"]
        for page in ctx["cognito"].get_paginator("list_users").paginate(
            UserPoolId=ctx["pool_id"], Filter=f'username ^= "{ctx["prefix"]}"'
        )
        for user_raw in page["Users"]
    ]


def user_create(ctx, args):
    group_list = sorted(set(args.group + ([GROUP_ADMIN] if args.admin else [])))
    username = f"{ctx['prefix']}{timestamp_resource_make()}"
    user = pool_user_make(ctx, username, group_list)
    print(f"user name            {user['username']}")
    print(f"temporary password   {user['password']}")
    print(f"groups               {', '.join(group_list) or '(none)'}")
    print("the first sign-in replaces the temporary password. remove it when done:")
    print(f"  python test_user.py remove --username {user['username']} --password '<its password now>'")


def user_group_add(ctx, args):
    if not args.username.startswith(ctx["prefix"]):
        raise SystemExit(f"{args.username} is not a throwaway account ({ctx['prefix']}...): left alone")
    for group in args.group:
        ctx["cognito"].admin_add_user_to_group(UserPoolId=ctx["pool_id"], Username=args.username, GroupName=group)
        print(f"{args.username} added to group: {group}")


def user_remove(ctx, args):
    username = args.username
    if not username.startswith(ctx["prefix"]):
        raise SystemExit(f"{username} is no throwaway account of this script (they are named {ctx['prefix']}…)")
    user = pool_user_get(ctx, username)
    if user is None:
        raise SystemExit(f"the pool has no user {username}")
    is_removed = False
    if args.password:
        try:
            answer = cognito_public_call(
                ctx["region"], "InitiateAuth",
                {"AuthFlow": "USER_PASSWORD_AUTH", "ClientId": ctx["client_id"],
                 "AuthParameters": {"USERNAME": username, "PASSWORD": args.password}},
            )
            if answer.get("ChallengeName") == "SOFTWARE_TOKEN_MFA":
                if not args.totp_secret:
                    raise SystemExit("the account has an authenticator app: give its key with --totp-secret")
                answer = cognito_public_call(
                    ctx["region"], "RespondToAuthChallenge",
                    {"ChallengeName": "SOFTWARE_TOKEN_MFA", "ClientId": ctx["client_id"], "Session": answer["Session"],
                     "ChallengeResponses": {"USERNAME": username, "SOFTWARE_TOKEN_MFA_CODE": totp_code_build(args.totp_secret)}},
                )
            token = answer.get("AuthenticationResult", {}).get("AccessToken")
            if not token:
                raise SystemExit(f"the account did not sign in: cognito asks for {answer.get('ChallengeName')}")
            cognito_public_call(ctx["region"], "DeleteUser", {"AccessToken": token})
            is_removed = True
            print(f"the account removed itself: {username}")
        except CognitoRefusal as error:
            print(f"the account could not remove itself: {error}")
    if not is_removed:
        is_removed = step_try(
            f"{username} deleted from the user pool by the deploying iam user",
            ctx["cognito"].admin_delete_user, UserPoolId=ctx["pool_id"], Username=username,
        ) is not False and pool_user_get(ctx, username) is None
    if is_removed:
        user_rows_delete(ctx["dynamodb"], ctx["table_name"], user["sub"])
    else:
        print(f"{username} is still in the pool")


def main():
    args = args_parse()
    ctx = context_make()
    if args.command == "create":
        user_create(ctx, args)
    elif args.command == "group-add":
        user_group_add(ctx, args)
    elif args.command == "list":
        name_list = temp_user_name_list(ctx)
        print("\n".join(name_list) if name_list else "(none)")
    else:
        user_remove(ctx, args)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
