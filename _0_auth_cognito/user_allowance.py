# the allowances of an account of the DEPLOYED user table: what it was given
# beside its roles (auth_cognito_impl.md#allowances), read and written at the
# maintenance door of the account service. an account admin does the same
# from a page (POST /admin/user/allowance/set); this is the way of whoever
# runs the backend.
#
#   python3 user_allowance.py list   --user-name ada@example.com
#   python3 user_allowance.py set    --user-name ada@example.com --name "template/*" --value '{"instanceCountMax": 3}'
#   python3 user_allowance.py set    --user-id w6x0... --name template/w6x1... --value '{"isAllowed": true}'
#   python3 user_allowance.py remove --user-name ada@example.com --name "template/*"
#
# an allowance is a name and a small mapping. what a name means is its
# reader's:
#
#   template/{templateId}   { isAllowed?, instanceCountMax? }   the vault service: whether this
#   template/*                                                  account may make instances of a
#                                                               template (or of every one), and
#                                                               how many it may hold
#
# it holds at the next request of the account: a service reads the profile row
# for every request, and nothing of a session ends.

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_utils import aws_client_make, maintain_invoke
from ensure_cognito import config_gen_load, config_load


def args_parse():
    parser = argparse.ArgumentParser(description="the allowances of an account of the deployed user table")
    sub = parser.add_subparsers(dest="command")
    for name, text in (("list", "the allowances of an account"), ("set", "write one allowance"), ("remove", "take one allowance away")):
        one = sub.add_parser(name, help=text)
        one.add_argument("--user-name", default="", help="the user name the account signs in with")
        one.add_argument("--user-id", default="", help="its user id of the user table")
        if name != "list":
            one.add_argument("--name", required=True, help='the name of the allowance, e.g. "template/*"')
        if name == "set":
            one.add_argument("--value", required=True, help='a json mapping, e.g. \'{"instanceCountMax": 3}\'')
    args = parser.parse_args()
    if not args.command:
        parser.error("say what to do: list, set or remove")
    if not args.user_name and not args.user_id:
        parser.error("name the account: --user-name or --user-id")
    return args


def main():
    args = args_parse()
    config = config_load()
    function_name = config_gen_load()["account_service"]["lambda_function"]
    lambda_client = aws_client_make(config, "lambda")
    who = {"userId": args.user_id} if args.user_id else {"userName": args.user_name}
    if args.command == "list":
        answer = maintain_invoke(lambda_client, function_name, "", "GET", "/maintain/user/get", who)
    else:
        try:
            value = json.loads(args.value) if args.command == "set" else None
        except ValueError:
            print("--value is not json")
            return 1
        answer = maintain_invoke(lambda_client, function_name, "", "POST", "/maintain/user/allowance/set", dict(who, name=args.name, value=value))
    if answer.get("code") != 0:
        print(f"refused ({answer.get('code')}): {answer.get('message')}")
        return 1
    user = answer["data"]["user"]
    print(f"{user['userName']}  (user id {user['userId']}, roles: {', '.join(user['groupList']) or 'none'})")
    for one in user["allowanceList"]:
        print(f"  {one['name']}: {json.dumps(one['value'])}")
    if not user["allowanceList"]:
        print("  no allowance: what the account may is what its roles and each template say")
    return 0


if __name__ == "__main__":
    sys.exit(main())
