# something to look at in the DEPLOYED remote backend, made for one account
# through the maintenance doors of the vault service and the deployment
# service (nobody signs in: whoever may invoke their api functions may ask):
#
#   the vault service         a vault "Demo vault" with two doc pages the service scaffolds
#                             (Guide, Notes) and two workspaces: "Demo site" mounting both,
#                             "Demo notes" mounting Notes alone (one doc page in two workspaces)
#   the deployment service    a deployment of each workspace, built by a builder of THIS
#                             machine, each placed at a target of its own:
#                               Demo site    seen by anybody: its address opens for everyone
#                               Demo notes   seen by anybody signed in: its address leads to
#                                            the way in
#
#   python3 demo_make.py --user-id U            make it (asked again: what is there is kept,
#                                               what is missing is made, both are built and
#                                               placed again)
#   python3 demo_make.py --user-id U --remove   remove what this script made, by its names
#
# U is the user id of the account at the user table (config_gen.yaml of
# _0_auth_cognito lists the ones its config names: user_table.user_ids). the
# account then finds all of it in its portals, and removes it there too.
# needs node and the checkout the config names (builder.react_doc_dir).

import argparse
import sys
import time
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "builder"))

from aws_utils import maintain_invoke
from builder_core import Builder, HttpTransfer, package_own_find, react_doc_build_make, toolchain_read
from config_gen import CONFIG_KEY, SUB_NAME_VAULT, aws_client_make, config_gen_load, config_load, peer_gen_load, react_doc_dir_get

VAULT_NAME = "Demo vault"
PAGE_NAME_LIST = ["Guide", "Notes"]
# a workspace, the doc pages it mounts (alias -> doc page), who sees its deployment
SITE_LIST = [
    {"name": "Demo site", "mountList": [("guide", "Guide"), ("notes", "Notes")], "audience": "public"},
    {"name": "Demo notes", "mountList": [("notes", "Notes")], "audience": "account"},
]
WAIT_SEC = 900


class Door:
    """one service at its maintenance door, as one account."""

    def __init__(self, lambda_client, function_name, user_id, word, user_name=""):
        self.lambda_client = lambda_client
        self.function_name = function_name
        self.user_id = user_id
        self.word = word
        # what the account is called, where a service writes it into what others read (the owner of a template)
        self.user_name = user_name

    def call(self, method, path, args=None):
        return maintain_invoke(self.lambda_client, self.function_name, self.user_id, method, path, args or {}, user_name=self.user_name, time_zone="+09")

    def data(self, method, path, args=None):
        answer = self.call(method, path, args)
        if answer.get("code") != 0:
            raise SystemExit(f"the {self.word} service answered {method} {path} with {answer.get('code')}: {answer.get('message')}")
        return answer.get("data") or {}

    def action_wait(self, action):
        time_end = time.time() + WAIT_SEC
        while action["status"] in ("queued", "running"):
            if time.time() > time_end:
                raise SystemExit(f"the action {action['kind']} of the {self.word} service did not end in time")
            time.sleep(2)
            action = self.data("GET", "/action/get", {"actionId": action["actionId"]})["action"]
        if action["status"] != "done":
            raise SystemExit(f"the action {action['kind']} of the {self.word} service failed: {action['message']}")
        return action


def by_name(item_list, name):
    return next((one for one in item_list if one.get("name") == name), None)


def make(vault, deploy, builder):
    held = vault.data("GET", "/overview")
    vault_row = by_name(held["vaultList"], VAULT_NAME) or vault.data("POST", "/vault/create", {"name": VAULT_NAME, "note": "made by demo_make.py of _doc_page_deploy"})["vault"]
    vault_id = vault_row["vaultId"]
    page_id_by_name = {}
    for name in PAGE_NAME_LIST:
        page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], name)
        page_id_by_name[name] = (page or vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": name})["docPage"])["docPageId"]
    print(f"the vault {VAULT_NAME}: {', '.join(PAGE_NAME_LIST)}")
    for site in SITE_LIST:
        workspace = by_name([one for one in held["workspaceList"] if one["vaultId"] == vault_id], site["name"])
        workspace = workspace or vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": site["name"]})["workspace"]
        mount_list = [{"alias": alias, "docPageId": page_id_by_name[name]} for alias, name in site["mountList"]]
        if [(one["alias"], one["docPageId"]) for one in workspace.get("mountList") or []] != [(one["alias"], one["docPageId"]) for one in mount_list]:
            vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "mountList": mount_list})
        site["workspaceId"] = workspace["workspaceId"]

    overview = deploy.data("GET", "/overview")
    for site in SITE_LIST:
        deployment = by_name(overview["deploymentList"], site["name"])
        deployment = deployment or deploy.data("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": site["workspaceId"], "name": site["name"]})["deployment"]
        deployment_id = deployment["deploymentId"]
        target = by_name(overview["targetList"], site["name"]) or deploy.data("POST", "/target/create", {"name": site["name"]})["target"]
        created = deploy.data("POST", "/build/create", {"deploymentId": deployment_id})
        deploy.action_wait(created["action"])
        build_id = created["build"]["buildId"]
        time_end = time.time() + WAIT_SEC
        while True:
            builder.take_one()
            build = deploy.data("GET", "/build/get", {"buildId": build_id})["build"]
            if build["status"] not in ("queued", "building") or time.time() > time_end:
                break
            time.sleep(3)
        if build["status"] != "built":
            raise SystemExit(f"the build of {site['name']} did not come out: {build['status']} {build['message']}")
        deploy.action_wait(deploy.data("POST", "/release/create", {"deploymentId": deployment_id, "targetId": target["targetId"], "buildId": build_id})["action"])
        deploy.data("POST", "/deployment/access/set", {"deploymentId": deployment_id, "view": {"audience": site["audience"]}})
        print(f"{site['name']}: built ({build['result']['fileCount']} files), placed, seen by {site['audience']}: {target['url']}")


def remove(vault, deploy):
    overview = deploy.data("GET", "/overview")
    name_list = [site["name"] for site in SITE_LIST]
    for target in overview["targetList"]:
        if target["name"] in name_list:
            deploy.action_wait(deploy.data("POST", "/target/delete", {"targetId": target["targetId"]})["action"])
    for deployment in overview["deploymentList"]:
        if deployment["name"] in name_list:
            deploy.data("POST", "/deployment/delete", {"deploymentId": deployment["deploymentId"]})
    held = vault.data("GET", "/overview")
    vault_row = by_name(held["vaultList"], VAULT_NAME)
    if vault_row is not None:
        vault_id = vault_row["vaultId"]
        for workspace in held["workspaceList"]:
            if workspace["vaultId"] == vault_id and workspace["name"] in name_list:
                vault.action_wait(vault.data("POST", "/workspace/delete", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"]})["action"])
        for page in held["docPageList"]:
            if page["vaultId"] == vault_id and page["name"] in PAGE_NAME_LIST:
                vault.action_wait(vault.data("POST", "/doc-page/delete", {"vaultId": vault_id, "docPageId": page["docPageId"]})["action"])
        answer = vault.call("POST", "/vault/delete", {"vaultId": vault_id})
        if answer.get("code") != 0:
            print(f"the vault {VAULT_NAME} is kept: {answer.get('message')}")
    print("removed what demo_make.py made")


def main():
    parser = argparse.ArgumentParser(description="something to look at in the deployed remote backend, for one account")
    parser.add_argument("--user-id", required=True, help="the user id of the account at the user table")
    parser.add_argument("--remove", action="store_true", help="remove what this script made")
    args = parser.parse_args()
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("api_function"):
        raise SystemExit("config_gen.yaml names no api function: run ensure_architect.py first")
    lambda_client = aws_client_make(config, "lambda")
    vault = Door(lambda_client, peer_gen_load(SUB_NAME_VAULT)["api_function"], args.user_id, "vault")
    deploy = Door(lambda_client, gen["api_function"], args.user_id, "deployment")
    if args.remove:
        remove(vault, deploy)
        return
    dir_react_doc = str(react_doc_dir_get(config, "builder"))
    builder = Builder(
        lambda user_id, method, path, call_args: maintain_invoke(lambda_client, gen["api_function"], user_id, method, path, call_args),
        HttpTransfer(), react_doc_build_make(dir_react_doc, int(config[CONFIG_KEY]["builder"]["build_timeout_sec"])), "demo",
        toolchain_read(dir_react_doc), package_own_find=lambda name: package_own_find(dir_react_doc, name), say=lambda text: print(f"  {text}"),
    )
    make(vault, deploy, builder)


if __name__ == "__main__":
    main()
