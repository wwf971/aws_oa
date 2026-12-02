# the maintenance door of the deployed deployment service, from this machine:
# the api function invoked directly with a maintenance event
# (/aws_utils/lambda_door_util.py: maintain_invoke), as the account --user-id
# names. nobody signs in; whoever may invoke the function may ask.
#
#   python3 deploy_maintain.py account                              who holds something
#   python3 deploy_maintain.py call GET /overview --user-id U       any route of the contract, as that account
#   python3 deploy_maintain.py call POST /deployment/access/set --user-id U --args '{"deploymentId": "…", "view": {"audience": "public"}}'
#   python3 deploy_maintain.py edge-sync                            what every target answers, written again
#                                                                   from what the service knows
#
# a builder is the other user of this door: builder_run.py.

import argparse
import json
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import maintain_invoke
from config_gen import CONFIG_KEY, aws_client_make, config_gen_load, config_load


def args_parse():
    parser = argparse.ArgumentParser(description="the maintenance door of the deployed deployment service")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("account", help="every account that holds something")
    sub.add_parser("edge-sync", help="what every target answers, written again from the rows")
    call = sub.add_parser("call", help="one route of the contract, as an account")
    call.add_argument("method", choices=["GET", "POST"])
    call.add_argument("path")
    call.add_argument("--user-id", default="", help="the account the route is asked as")
    call.add_argument("--args", default="{}", help="the arguments of the route, json")
    call.add_argument("--time-zone", default="+09")
    return parser.parse_args()


def main():
    args = args_parse()
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("api_function"):
        raise SystemExit("config_gen.yaml names no api function: run ensure_architect.py first")
    lambda_client = aws_client_make(config, "lambda")
    if args.command == "account":
        answer = maintain_invoke(lambda_client, gen["api_function"], "", "GET", "/maintain/account/list")
    elif args.command == "edge-sync":
        answer = maintain_invoke(lambda_client, gen["api_function"], "", "POST", "/maintain/edge/sync")
    else:
        answer = maintain_invoke(lambda_client, gen["api_function"], args.user_id, args.method, args.path, json.loads(args.args), time_zone=args.time_zone)
    print(json.dumps(answer, indent=1, ensure_ascii=False))
    if answer.get("code") != 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
