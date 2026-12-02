# the maintenance door of the DEPLOYED vault service, from this machine: every
# route of the vault contract asked as an account, and the routes only this
# door has, by whoever may invoke the api function (the deploying iam user).
# nobody signs in: this is how an agent or a script works on what the service
# keeps (the items of every doc page rewritten after a format changed, a doc
# page of this machine put into a vault), through the same routes and the same
# checks a page goes through, never on the objects of a bucket.
# (@react-doc/backend_remote/vault/doc/README.md#the-maintenance-door)
#
#   python3 vault_maintain.py account                     the accounts that hold something
#   python3 vault_maintain.py call GET /overview --user-id U
#   python3 vault_maintain.py call POST /file/change --user-id U --args '{"vaultId": "…", …}'
#                                                         one route, its answer printed as json
#                                                         (--args-file F: the arguments from a file)
#   python3 vault_maintain.py check --user-id U [--repair]
#                                                         every root of the account: whether every
#                                                         file has its bytes, no bytes without a
#                                                         file, the counters right; --repair: the
#                                                         bytes no file names removed, the counters set
#   python3 vault_maintain.py push DIR --user-id U --vault-id V [--name N | --root-id R] [--mode replace|merge]
#                                                         a doc page folder of this machine put into
#                                                         a vault: zipped, sent, imported by the
#                                                         worker. --name: into a new doc page;
#                                                         --root-id: into that one
#   python3 vault_maintain.py pull DIR --user-id U --vault-id V --root-id R
#                                                         a root written into a folder of this
#                                                         machine: a snapshot taken, downloaded,
#                                                         unzipped, removed again
#
# the user id of an account: `account` lists them; the account console of
# _0_auth_cognito says whose each is.
#
# exit code: 0 done, 1 the service refused (its answer is printed), 2 an aws
# call was denied to the deploying iam user (listed, with the iam policy).

import argparse
import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path
from urllib.request import urlopen

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import aws_client_make, denied_report, id_generate, maintain_invoke, step_try
from config_gen import config_load, names_build

DIR_SKIP_LIST = ["node_modules", ".git", "dist", "__pycache__"]
FILE_SKIP_LIST = [".DS_Store"]
ACTION_WAIT_SEC = 900
CONTENT_TYPE_ZIP = "application/zip"


class Refused(Exception):
    """the service answered a code that is not 0."""

    def __init__(self, answer):
        super().__init__(answer.get("message") or "")
        self.answer = answer


class Door:
    """the maintenance door of the deployment, as one account."""

    def __init__(self, config, user_id=""):
        self.config = config
        self.names = names_build(config)
        self.user_id = user_id
        self.lambda_client = aws_client_make(config, "lambda")

    def call(self, method, path, args=None):
        return maintain_invoke(self.lambda_client, self.names["api_function"], self.user_id, method, path, args, user_name="maintenance")

    def data(self, method, path, args=None):
        answer = self.call(method, path, args)
        if answer["code"] != 0:
            raise Refused(answer)
        return answer["data"]

    def action_wait(self, action):
        time_end = time.time() + ACTION_WAIT_SEC
        while action["status"] in ("queued", "running") and time.time() < time_end:
            time.sleep(2)
            action = self.data("GET", "/action/get", {"actionId": action["actionId"]})["action"]
        for line in action["logList"]:
            print(f"  {line['time']}  {line['text']}")
        if action["status"] != "done":
            raise Refused({"code": -1, "message": f"the action {action['kind']} is {action['status']}: {action.get('message')}"})
        return action


def dir_zip(dir_page):
    """a folder of this machine as the bytes of a zip, its files at their paths."""
    buffer = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for dir_path, dir_name_list, file_name_list in os.walk(dir_page):
            dir_name_list[:] = sorted(name for name in dir_name_list if name not in DIR_SKIP_LIST)
            for name in sorted(file_name_list):
                if name in FILE_SKIP_LIST:
                    continue
                path = os.path.join(dir_path, name)
                zip_file.write(path, os.path.relpath(path, dir_page).replace(os.sep, "/"))
                count += 1
    return buffer.getvalue(), count


def account_run(door, args):
    for one in door.data("GET", "/maintain/account/list")["accountList"]:
        print(f"{one['userId']}  {one['vaultCount']} vault(s), {one['rootCount']} doc page(s) and workspace(s), {one['snapshotCount']} snapshot(s)")


def call_run(door, args):
    call_args = json.loads(Path(args.args_file).read_text()) if args.args_file else json.loads(args.args or "{}")
    answer = door.call(args.method.upper(), args.path, call_args)
    print(json.dumps(answer, ensure_ascii=False, indent=2))
    if answer["code"] != 0:
        raise Refused(answer)


def check_run(door, args):
    overview = door.data("GET", "/overview")
    is_whole = True
    for root, key in [(one, "docPageId") for one in overview["docPageList"]] + [(one, "workspaceId") for one in overview["workspaceList"]]:
        root_args = {"vaultId": root["vaultId"], "rootId": root[key]}
        check = door.data("GET", "/maintain/root/check", root_args)["check"]
        is_ok = check["isCounterRight"] and check["orphanCount"] == 0 and not check["missingList"]
        if not is_ok and args.repair and root["status"] == "ready":
            check = door.data("POST", "/maintain/root/repair", root_args)["check"]
            is_ok = not check["missingList"]
            print(f"repaired  {root['name']} ({root[key]})")
        is_whole = is_whole and is_ok
        print(
            f"{'whole   ' if is_ok else 'NOT WHOLE'}  {root['name']} ({root[key]}): {check['fileCount']} file(s), {check['size']} bytes"
            + ("" if check["isCounterRight"] else f"; its counters say {check['counter']['fileCount']} file(s), {check['counter']['size']} bytes")
            + (f"; {check['orphanCount']} object(s) no file names ({check['orphanSize']} bytes)" if check["orphanCount"] else "")
            + (f"; the bytes of {len(check['missingList'])} file(s) are gone: {', '.join(check['missingList'][:5])}" if check["missingList"] else "")
        )
    if not is_whole:
        raise Refused({"code": -1, "message": "a root is not whole" + ("" if args.repair else ": run again with --repair")})


def push_run(door, args):
    if not os.path.isdir(args.dir):
        raise SystemExit(f"{args.dir} is no folder")
    if bool(args.name) == bool(args.root_id):
        raise SystemExit("push names where the folder goes: --name (a new doc page) or --root-id (one that is there)")
    data, count = dir_zip(args.dir)
    print(f"{args.dir}: {count} file(s), {len(data)} bytes zipped")
    root_id = args.root_id
    if args.name:
        root_id = door.data("POST", "/doc-page/create", {"vaultId": args.vault_id, "name": args.name, "scaffold": "empty"})["docPage"]["docPageId"]
        print(f"doc page {args.name}: {root_id}")
    # the zip put where a page would have sent it: an upload of that account, in the transfer bucket
    upload_id = id_generate()
    s3 = aws_client_make(door.config, "s3")
    is_ok, _value = step_try(
        f"the zip put into the transfer bucket {door.names['bucket_transfer']} (s3:PutObject)",
        s3.put_object, Bucket=door.names["bucket_transfer"], Key=f"{door.user_id}/upload/{upload_id}", Body=data, ContentType=CONTENT_TYPE_ZIP,
    )
    if not is_ok:
        return
    started = door.data("POST", "/file/import", {"vaultId": args.vault_id, "rootId": root_id, "uploadId": upload_id, "mode": args.mode})
    result = door.action_wait(started["action"])["result"]
    print(f"imported into {root_id}: {result['fileCount']} file(s), {result['size']} bytes, at revision {result['revision']}")
    model = door.data("GET", "/model/get", {"vaultId": args.vault_id, "rootId": root_id})["model"]
    for problem in model["problemList"]:
        print(f"  problem: {problem['path']}: {problem['message']}")


def pull_run(door, args):
    root_args = {"vaultId": args.vault_id, "rootId": args.root_id}
    if os.path.exists(args.dir) and os.listdir(args.dir):
        raise SystemExit(f"{args.dir} holds something already: name an empty or a new folder")
    snapshot_id = door.action_wait(door.data("POST", "/snapshot/create", dict(root_args, note="pulled by vault_maintain.py"))["action"])["result"]["snapshotId"]
    try:
        url = door.data("POST", "/snapshot/url", {"vaultId": args.vault_id, "snapshotId": snapshot_id})
        with urlopen(url["url"], timeout=600) as response:
            with zipfile.ZipFile(io.BytesIO(response.read())) as zip_file:
                zip_file.extractall(args.dir)
                print(f"{args.dir}: {len(zip_file.namelist())} file(s)")
    finally:
        door.call("POST", "/snapshot/delete", {"vaultId": args.vault_id, "snapshotId": snapshot_id})


def args_parse():
    parser = argparse.ArgumentParser(description="the maintenance door of the deployed vault service")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("account", help="the accounts that hold something")
    one = sub.add_parser("call", help="one route, as an account")
    one.add_argument("method")
    one.add_argument("path")
    one.add_argument("--user-id", default="")
    one.add_argument("--args", help="the arguments, as json")
    one.add_argument("--args-file", help="the arguments, in a json file")
    one = sub.add_parser("check", help="whether every root of an account is whole")
    one.add_argument("--user-id", required=True)
    one.add_argument("--repair", action="store_true")
    one = sub.add_parser("push", help="a doc page folder of this machine put into a vault")
    one.add_argument("dir")
    one.add_argument("--user-id", required=True)
    one.add_argument("--vault-id", required=True)
    one.add_argument("--name")
    one.add_argument("--root-id")
    one.add_argument("--mode", default="replace", choices=["replace", "merge"])
    one = sub.add_parser("pull", help="a root written into a folder of this machine")
    one.add_argument("dir")
    one.add_argument("--user-id", required=True)
    one.add_argument("--vault-id", required=True)
    one.add_argument("--root-id", required=True)
    return parser.parse_args()


def main():
    args = args_parse()
    door = Door(config_load(), getattr(args, "user_id", ""))
    run = {"account": account_run, "call": call_run, "check": check_run, "push": push_run, "pull": pull_run}[args.command]
    try:
        is_ok, _value = step_try("the api function invoked as the maintenance door (lambda:InvokeFunction)", run, door, args)
    except Refused as error:
        print(f"refused: {error.answer.get('code')} {error.answer.get('message')}")
        return 1
    return 2 if denied_report() else 0


if __name__ == "__main__":
    sys.exit(main())
