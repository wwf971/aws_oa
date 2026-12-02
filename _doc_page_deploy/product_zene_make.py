# the music community zene as a doc page with VERSIONS, a template and a
# product of the DEPLOYED remote backend
# (@react-doc/backend_remote/version/doc/README.md#a-walk-through-zene). the
# folder of the package zene is pushed by the command line of react-doc
# (react-doc remote push) with a KEY made for this run, through the key door of
# the vault service, as a program does; the rest is asked at the maintenance
# doors of the vault service and the deployment service as the account named.
#
#   python3 product_zene_make.py push --user-id U --zene DIR [--note TEXT] [--force]
#       the folder DIR pushed as the next version of the doc page Zene of the
#       default vault of U (made when there is none): a key that pushes that doc
#       page only, made for one day, handed to the command line in its
#       environment, revoked after
#
#   python3 product_zene_make.py make --user-id U
#       around the latest version: the workspace "Zene workspace" mounting it,
#       the template "Zene community" frozen of it (offered to every account,
#       one instance each), the deployment "Zene" naming the latest version and
#       showing the web portal only, the product "Zene" (role product-zene, ways
#       in join and signin under the sign-up policy zene, entry the web portal),
#       a target of the product. the first time it is built by a builder of THIS
#       machine and placed; later: the product upgraded (built, then placed)
#
#   python3 product_zene_make.py upgrade --user-id U
#       the product brought to the latest version: built here, then placed
#
#   python3 product_zene_make.py remove --user-id U
#       the target, the product, the deployment, the template and the workspace;
#       the doc page and its versions stay (remove them in the console)
#
# U is the user id of an account at the user table (the operator). what this
# script does not make (the deployment's own files): the role product-zene (a
# group of the user pool, /_0_auth_cognito), the sign-up policy zene
# (/_doc_page_config). needs node and the checkout the config names
# (builder.react_doc_dir).

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "builder"))

from aws_utils import maintain_invoke
from builder_core import Builder, HttpTransfer, package_own_find, react_doc_build_make, toolchain_read
from config_gen import CONFIG_KEY, SUB_NAME_VAULT, aws_client_make, config_gen_load, config_load, peer_gen_load, react_doc_dir_get
from demo_make import WAIT_SEC, Door, by_name

PAGE_NAME = "Zene"
PAGE_ALIAS = "zene"
WORKSPACE_NAME = "Zene workspace"
TEMPLATE_NAME = "Zene community"
TEMPLATE_SAYS = "A music community of your own: groups, events, spaces and the people in them, with the example community to start from."
DEPLOYMENT_NAME = "Zene"
PRODUCT_NAME = "Zene"
PRODUCT_SAYS = "Join music groups and organize music events."
ROLE = "product-zene"
POLICY = "zene"
# the object of the doc page that brings the web portal (its id in the package zene)
OBJECT_ID = "w64o374jrp5"
PORTAL_WEB = f"frontend:{OBJECT_ID}/web"
BUILD_WAIT_SEC = 1800


def doc_page_ensure(vault):
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], PAGE_NAME)
    page = page or vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": PAGE_NAME, "alias": PAGE_ALIAS, "scaffold": "empty", "note": "the package zene; pushed by react-doc remote push"})["docPage"]
    return vault_id, page


def push(vault, dir_zene, note, is_forced, dir_react_doc):
    """the folder pushed by the command line, with a key made for this run."""
    vault_id, page = doc_page_ensure(vault)
    made = vault.data("POST", "/key/create", {
        "name": "product_zene_make.py", "expireDay": 1,
        "grantList": [{"permission": "version.push", "vaultId": vault_id, "docPageId": page["docPageId"]}],
    })
    print(f"a key that pushes the doc page {PAGE_NAME} only, for this run: {made['key']['tokenHint']}")
    try:
        with tempfile.TemporaryDirectory(prefix="zene-push-") as dir_config:
            env = dict(
                os.environ, REACT_DOC_CONFIG_DIR=dir_config,
                REACT_DOC_REMOTE_URL=peer_gen_load(SUB_NAME_VAULT)["api_endpoint"], REACT_DOC_REMOTE_VAULT=vault_id,
                REACT_DOC_REMOTE_DOC_PAGE=page["docPageId"], REACT_DOC_REMOTE_KEY=made["token"],
            )
            command = ["node", str(Path(dir_react_doc) / "main" / "frontend" / "cli" / "doc-cli.js"), "remote", "push", str(dir_zene), "--note", note]
            if is_forced:
                command.append("--force")
            print(f"$ react-doc remote push {dir_zene} --note {note!r}" + (" --force" if is_forced else ""))
            done = subprocess.run(command, env=env, timeout=900)
            if done.returncode != 0:
                raise SystemExit("the push failed (above)")
    finally:
        vault.data("POST", "/key/revoke", {"keyId": made["key"]["keyId"]})
        print("the key is revoked")


def builder_make(config, gen, lambda_client, dir_react_doc):
    return Builder(
        lambda user_id, method, path, call_args: maintain_invoke(lambda_client, gen["api_function"], user_id, method, path, call_args),
        HttpTransfer(), react_doc_build_make(dir_react_doc, int(config[CONFIG_KEY]["builder"]["build_timeout_sec"])), "product-zene",
        toolchain_read(dir_react_doc), package_own_find=lambda name: package_own_find(dir_react_doc, name, []), say=lambda text: print(f"  {text}"),
    )


def builds_wait(deploy, builder, build_id_list):
    """the builds made by the builder of this machine -> their rows, once ended."""
    time_end = time.time() + BUILD_WAIT_SEC
    while True:
        builder.take_one()
        build_list = [deploy.data("GET", "/build/get", {"buildId": one})["build"] for one in build_id_list]
        if all(one["status"] not in ("sourcing", "queued", "building") for one in build_list) or time.time() > time_end:
            return build_list
        time.sleep(3)


def actions_wait(deploy):
    time_end = time.time() + WAIT_SEC
    while deploy.data("GET", "/overview")["actionOpenCount"] and time.time() < time_end:
        time.sleep(2)


def product_place_or_upgrade(deploy, builder, product, target):
    """the product placed the first time; upgraded after."""
    if target.get("release"):
        upgraded = deploy.data("POST", "/product/upgrade", {"productId": product["productId"]})["product"]["upgrade"]
        print(f"upgrading {PRODUCT_NAME} to " + ", ".join(f"v{one}" for one in upgraded["versionByDocPageId"].values()) + f": {len(upgraded['buildIdList'])} build(s)")
        for build in builds_wait(deploy, builder, upgraded["buildIdList"]):
            print(f"  build {build['buildId']}: {build['status']} {build['message']}")
        product = deploy.data("GET", "/overview") and deploy.data("GET", "/product/get", {"productId": product["productId"]})["product"]
        print(f"  the upgrade: {product['upgrade']['status']} {product['upgrade']['message']}")
    else:
        deployment_id = product["partList"][0]["deploymentId"]
        created = deploy.data("POST", "/build/create", {"deploymentId": deployment_id})
        build = builds_wait(deploy, builder, [created["build"]["buildId"]])[0]
        if build["status"] != "built":
            raise SystemExit(f"the build did not come out: {build['status']} {build['message']}")
        print(f"built: {build['result']['fileCount']} files, of " + ", ".join(f"{one['alias']} v{one['version']}" for one in build["source"]["mountList"]))
        deploy.data("POST", "/release/create", {"targetId": target["targetId"]})
    actions_wait(deploy)
    product = deploy.data("GET", "/product/get", {"productId": product["productId"]})["product"]
    for place in product["placeList"]:
        print(f"{PRODUCT_NAME} at {place['url']}: " + ", ".join(f"v{one}" for part in place["partList"] for one in part["versionByDocPageId"].values()))


def make(vault, deploy, builder):
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], PAGE_NAME)
    if page is None or not page["version"]["last"]:
        raise SystemExit(f"the doc page {PAGE_NAME} has no version: push it first (push --zene DIR)")
    print(f"the doc page {PAGE_NAME} ({page['docPageId']}) is at version {page['version']['last']}" + (", and changed since" if page["version"]["isChanged"] else ""))
    workspace = by_name([one for one in held["workspaceList"] if one["vaultId"] == vault_id], WORKSPACE_NAME)
    workspace = workspace or vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": WORKSPACE_NAME, "note": "the doc page Zene, as the template and the product are made of it"})["workspace"]
    if [(one["alias"], one["docPageId"]) for one in workspace.get("mountList") or []] != [(PAGE_ALIAS, page["docPageId"])]:
        vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "mountList": [{"alias": PAGE_ALIAS, "docPageId": page["docPageId"]}]})

    # the template: frozen of the workspace, offered to every account
    root = {"vaultId": vault_id, "rootId": workspace["workspaceId"]}
    template = next((one for one in held.get("templateList") or [] if one.get("isOwn") and one["name"] == TEMPLATE_NAME), None)
    made = vault.data("POST", "/template/create", dict(root, name=TEMPLATE_NAME, says=TEMPLATE_SAYS)) if template is None else vault.data("POST", "/template/version/create", dict(root, templateId=template["templateId"], note="frozen again by product_zene_make.py"))
    vault.action_wait(made["action"])
    template_id = made["template"]["templateId"]
    template = vault.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "account", "instanceCountMax": 1}})["template"]
    frozen = template["versionList"][-1]["rootList"]
    print(f"the template {TEMPLATE_NAME}: version {template['version']}, frozen of " + ", ".join(f"{one['key']} v{one['docPageVersion']}" for one in frozen if one["kind"] == "docPage") + "; offered to every account")

    # the deployment: the latest version, the web portal only
    overview = deploy.data("GET", "/overview")
    deployment = by_name(overview["deploymentList"], DEPLOYMENT_NAME)
    deployment = deployment or deploy.data("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "name": DEPLOYMENT_NAME, "note": "the part of the product Zene; made by product_zene_make.py"})["deployment"]
    deployment_id = deployment["deploymentId"]
    deploy.data("POST", "/deployment/portal/set", {"deploymentId": deployment_id, "portal": {"mode": "listed", "shownList": [PORTAL_WEB], "defaultId": PORTAL_WEB, "isSwitcherOn": False}})
    product = by_name(overview["productList"], PRODUCT_NAME)
    target = next((one for one in overview["targetList"] if product and (one.get("product") or {}).get("productId") == product["productId"]), None)
    if not (target and target.get("release")):
        # a product placed for the first time names the latest version here; later an upgrade does
        deploy.data("POST", "/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "isLatest": True})
    product = product or deploy.data("POST", "/product/create", {"name": PRODUCT_NAME, "says": PRODUCT_SAYS, "note": "made by product_zene_make.py"})["product"]
    product_id = product["productId"]
    deploy.data("POST", "/product/part/set", {"productId": product_id, "partList": [{"path": "", "deploymentId": deployment_id}]})
    deploy.data("POST", "/product/permission/set", {"productId": product_id, "permission": {"role": ROLE}})
    deploy.data("POST", "/product/gate/set", {"productId": product_id, "gateList": [
        {"key": "join", "title": "Join Zene", "says": "Register with your email to join music groups and their events.", "intent": "signUp", "policy": POLICY, "isDefault": False},
        {"key": "signin", "title": "Zene", "says": PRODUCT_SAYS, "intent": "signIn", "policy": POLICY, "isDefault": True},
    ]})
    deploy.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": PORTAL_WEB}})
    target = target or deploy.data("POST", "/target/create", {"targetType": "product", "productId": product_id})["target"]
    product = deploy.data("GET", "/product/get", {"productId": product_id})["product"]
    product_place_or_upgrade(deploy, builder, product, target)
    check = deploy.data("GET", "/product/check", {"productId": product_id})["check"]
    for problem in check["problemList"]:
        print(f"  to look at: {problem['message']}")
    print(f"  to register        {target['url']}join")
    print(f"  to sign in         {target['url']}signin")


def remove(vault, deploy):
    overview = deploy.data("GET", "/overview")
    product = by_name(overview["productList"], PRODUCT_NAME)
    for target in overview["targetList"]:
        if product and (target.get("product") or {}).get("productId") == product["productId"]:
            deploy.action_wait(deploy.data("POST", "/target/delete", {"targetId": target["targetId"]})["action"])
    if product:
        deploy.data("POST", "/product/delete", {"productId": product["productId"]})
    for deployment in overview["deploymentList"]:
        if deployment["name"] == DEPLOYMENT_NAME:
            deploy.data("POST", "/deployment/delete", {"deploymentId": deployment["deploymentId"]})
    held = vault.data("GET", "/overview")
    for template in held.get("templateList") or []:
        if template.get("isOwn") and template["name"] == TEMPLATE_NAME:
            vault.data("POST", "/template/delete", {"templateId": template["templateId"]})
    for workspace in held["workspaceList"]:
        if workspace["name"] == WORKSPACE_NAME:
            vault.action_wait(vault.data("POST", "/workspace/delete", {"vaultId": workspace["vaultId"], "workspaceId": workspace["workspaceId"]})["action"])
    print(f"removed the product {PRODUCT_NAME}, its target and deployment, the template and the workspace. the doc page {PAGE_NAME} and its versions stay")


def main():
    parser = argparse.ArgumentParser(description="zene as a doc page with versions, a template and a product of the deployed remote backend")
    sub = parser.add_subparsers(dest="command")
    for command, text in (("push", "push the folder as the next version"), ("make", "the workspace, template, deployment, product; placed or upgraded"),
                          ("upgrade", "the product brought to the latest version"), ("remove", "remove what make made")):
        one = sub.add_parser(command, help=text)
        one.add_argument("--user-id", required=True, help="the user id of the account at the user table (the operator)")
        one.add_argument("--user-name", default="", help="what the account is called")
        if command == "push":
            one.add_argument("--zene", required=True, metavar="DIR", help="the folder of the package zene (doc-page/)")
            one.add_argument("--note", default="pushed by product_zene_make.py", help="what the version is, in one line")
            one.add_argument("--force", action="store_true", help="replace what the doc page holds beyond its latest version")
    args = parser.parse_args()
    if not args.command:
        parser.error("say what to do: push, make, upgrade or remove")
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    lambda_client = aws_client_make(config, "lambda")
    vault = Door(lambda_client, peer_gen_load(SUB_NAME_VAULT)["api_function"], args.user_id, "vault", args.user_name)
    deploy = Door(lambda_client, gen["api_function"], args.user_id, "deployment", args.user_name)
    dir_react_doc = str(react_doc_dir_get(config, "builder"))
    if args.command == "push":
        push(vault, Path(args.zene).resolve(), args.note, args.force, dir_react_doc)
    elif args.command == "make":
        make(vault, deploy, builder_make(config, gen, lambda_client, dir_react_doc))
    elif args.command == "upgrade":
        overview = deploy.data("GET", "/overview")
        product = by_name(overview["productList"], PRODUCT_NAME)
        target = next((one for one in overview["targetList"] if product and (one.get("product") or {}).get("productId") == product["productId"]), None)
        if product is None or target is None:
            raise SystemExit("no product Zene placed yet: make it first")
        product_place_or_upgrade(deploy, builder_make(config, gen, lambda_client, dir_react_doc), product, target)
    else:
        remove(vault, deploy)


if __name__ == "__main__":
    main()
