# the board Transfer (the package file-transfer: a board between one's devices,
# with encrypted tunnels) as a doc page with VERSIONS, a template and a product
# of the DEPLOYED remote backend (@react-doc/backend_remote/product/doc/README.md,
# @react-doc-apps/file-transfer/doc/README.md#the-product-transfer). the doc page
# is made on this machine (script-page/transfer-page.mjs of the package, with the
# backend /_doc_page_asset/page_backend.py writes) in a folder of
# the system's temporary place, OUTSIDE any git work tree (the command line
# pushes what git would track), pushed by the command line of react-doc
# (react-doc remote push) with a KEY made for this run, then removed. the rest is
# asked at the maintenance doors of the vault service and the deployment
# service as the account named.
#
#   python3 product_transfer_make.py push --user-id U [--note TEXT] [--force]
#       the page made and pushed as the next version of the doc page Transfer
#       of the default vault of U (made when there is none): a key that pushes
#       that doc page only, made for one day, handed to the command line in its
#       environment, revoked after
#
#   python3 product_transfer_make.py make --user-id U
#       around the latest version: the workspace "Transfer workspace" mounting
#       it, the template "Transfer board" frozen of it (offered to every
#       account, one instance each: an instance keeps its board in a space of
#       its own), the deployment "Transfer" naming the latest version and
#       showing the portal Transfer only, the product "Transfer" (role
#       product-transfer, ways in join and signin under the sign-up policy
#       transfer, entry the portal Transfer), a target of the product. the
#       first time it is built by a builder of THIS machine and placed; later:
#       the product upgraded (built, then placed)
#
#   python3 product_transfer_make.py make --user-id U --template-renew
#       the same, the template "Transfer board" removed first with its versions
#       and made again: when its older versions can no longer be built (the
#       package they name was renamed). what was made of it stays
#
#   python3 product_transfer_make.py upgrade --user-id U
#       the product brought to the latest version: built here, then placed
#
#   python3 product_transfer_make.py remove --user-id U
#       the target, the product, the deployment, the template and the
#       workspace; the doc page and its versions stay (remove them in the console)
#
#   python3 product_transfer_make.py prune --user-id U [--dry-run]
#       what no target can show any more: the versions of the doc page Transfer
#       but its latest and those a deployment pins, and the builds of the
#       deployment Transfer but its latest and those a release shows. the way
#       back to an older version goes with them (a version is kept by the vault
#       as a zip of its files, a build by the deployment service as its bundle,
#       its source and its log). the templates keep their own copies
#
# U is the user id of an account at the user table (the operator). what this
# script does not make (the deployment's own files): the role product-transfer
# (a group of the user pool, /_0_auth_cognito/config.0.yaml), the sign-up policy
# transfer (/_doc_page_config/config.0.yaml). the package is the folder the
# config of /_doc_page_asset names (share.frontend.package_dir:
# react-doc-apps/file-transfer); the builder finds it by its name, file-transfer,
# in generated/package-link/ (a link to it, made here). the ids of the objects of
# the page are kept in page-id.yaml of the package (transferPage). needs node
# and the checkout the config names (builder.react_doc_dir).

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "builder"))

from config_gen import CONFIG_KEY, SUB_NAME_VAULT, aws_client_make, config_gen_load, config_load, peer_gen_load, react_doc_dir_get
from demo_make import Door, by_name
from product_zene_make import actions_wait, builds_wait
from template_cv_make import builder_make

PAGE_NAME = "Transfer"
PAGE_ALIAS = "transfer"
WORKSPACE_NAME = "Transfer workspace"
TEMPLATE_NAME = "Transfer board"
TEMPLATE_SAYS = "A board between your devices, with encrypted tunnels: a board of your own, kept in a space of your workspace."
DEPLOYMENT_NAME = "Transfer"
PRODUCT_NAME = "Transfer"
PRODUCT_SAYS = "Paste, drop or pick anything on one device, take it on another. Tunnels encrypt it with a key only your devices hold."
ROLE = "product-transfer"
POLICY = "transfer"
PORTAL_NAME = "transfer"
# the sub-project of the share service: its config names the package, and it writes the backend
# a page of the package is made with (page_backend.py)
DIR_ASSET = DIR_SELF.parent / "_doc_page_asset"
PATH_PAGE_BACKEND = DIR_ASSET / "page_backend.py"
# a folder of packages where the builder (and the script making the page) find file-transfer by its
# name: a link of that name to it stands here, so the builder sees no other folder beside it
DIR_PACKAGE_LINK = DIR_SELF / "generated" / "package-link"


def package_dir_get():
    """the package file-transfer (react-doc-apps/file-transfer), as the config
    of /_doc_page_asset names it (share.frontend.package_dir)."""
    from aws_utils import config_load as sub_config_load

    held = sub_config_load(DIR_ASSET)
    dir_package = (DIR_ASSET / held["share"]["frontend"]["package_dir"]).resolve()
    if not (dir_package / "doc-package.yaml").is_file():
        raise SystemExit(f"no package at {dir_package} (share.frontend.package_dir of /_doc_page_asset)")
    return dir_package


def package_link_ensure():
    """generated/package-link/file-transfer -> the folder of the package."""
    DIR_PACKAGE_LINK.mkdir(parents=True, exist_ok=True)
    link = DIR_PACKAGE_LINK / "file-transfer"
    target = os.path.relpath(package_dir_get(), DIR_PACKAGE_LINK)
    if link.is_symlink() and os.readlink(link) == target:
        return link
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(target)
    return link


def portal_id_get():
    """the portal Transfer of the drive of the page: its id is kept in
    page-id.yaml of the package (transferPage), written by the first page made."""
    path = package_dir_get() / "page-id.yaml"
    held = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
    drive_id = str((held.get("transferPage") or {}).get("driveObjectId") or "")
    if not drive_id:
        raise SystemExit(f"{path} names no drive of the page Transfer (transferPage): push the page first")
    return f"frontend:{drive_id}/{PORTAL_NAME}"


def page_make(dir_react_doc, dir_page):
    """the doc page made in dir_page by the script of the package, with the
    backend of this deployment written beside it (outside the page)."""
    path_backend = Path(dir_page).parent / "backend.yaml"
    written = subprocess.run([sys.executable, str(PATH_PAGE_BACKEND), "--out", str(path_backend)], cwd=str(DIR_ASSET), capture_output=True, text=True, timeout=60)
    if written.returncode != 0:
        raise SystemExit(f"the backend of the page was not written: {(written.stderr or written.stdout).strip()}")
    script_page = package_dir_get() / "script-page" / "transfer-page.mjs"
    done = subprocess.run(
        ["node", "--import", "tsx", "--import", "./src/lib/node-test-register.js", str(script_page), "--out", str(dir_page), "--package-dir", str(DIR_PACKAGE_LINK), "--backend", str(path_backend), "--react-doc", str(dir_react_doc)],
        cwd=str(Path(dir_react_doc) / "main" / "frontend"), capture_output=True, text=True, timeout=300,
    )
    if done.returncode != 0:
        raise SystemExit(f"the page was not made: {(done.stderr or done.stdout).strip()}")
    print(f"  {done.stdout.strip().splitlines()[-1]}")
    # what the asset store keeps of an earlier write of a file is not the page's
    for path in dir_page.rglob("*.bak"):
        path.unlink()


def doc_page_ensure(vault):
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], PAGE_NAME)
    page = page or vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": PAGE_NAME, "alias": PAGE_ALIAS, "scaffold": "empty", "note": "the board Transfer of the package file-transfer; pushed by react-doc remote push"})["docPage"]
    return vault_id, page


def push(vault, note, is_forced, dir_react_doc):
    """the page made here, then pushed by the command line with a key made for this run."""
    package_link_ensure()
    vault_id, page = doc_page_ensure(vault)
    with tempfile.TemporaryDirectory(prefix="transfer-page-") as dir_temp:
        dir_page = Path(dir_temp) / PAGE_ALIAS
        print("the doc page Transfer, made on this machine:")
        page_make(dir_react_doc, dir_page)
        made = vault.data("POST", "/key/create", {
            "name": "product_transfer_make.py", "expireDay": 1,
            "grantList": [{"permission": "version.push", "vaultId": vault_id, "docPageId": page["docPageId"]}],
        })
        print(f"a key that pushes the doc page {PAGE_NAME} only, for this run: {made['key']['tokenHint']}")
        try:
            with tempfile.TemporaryDirectory(prefix="transfer-push-") as dir_config:
                env = dict(
                    os.environ, REACT_DOC_CONFIG_DIR=dir_config,
                    REACT_DOC_REMOTE_URL=peer_gen_load(SUB_NAME_VAULT)["api_endpoint"], REACT_DOC_REMOTE_VAULT=vault_id,
                    REACT_DOC_REMOTE_DOC_PAGE=page["docPageId"], REACT_DOC_REMOTE_KEY=made["token"],
                )
                command = ["node", str(Path(dir_react_doc) / "main" / "frontend" / "cli" / "doc-cli.js"), "remote", "push", str(dir_page), "--note", note]
                if is_forced:
                    command.append("--force")
                print(f"$ react-doc remote push {dir_page.name} --note {note!r}" + (" --force" if is_forced else ""))
                done = subprocess.run(command, env=env, timeout=900)
                if done.returncode != 0:
                    raise SystemExit("the push failed (above)")
        finally:
            vault.data("POST", "/key/revoke", {"keyId": made["key"]["keyId"]})
            print("the key is revoked")


def product_place_or_upgrade(deploy, builder, product, target):
    """the product placed the first time; upgraded after."""
    if target.get("release"):
        upgraded = deploy.data("POST", "/product/upgrade", {"productId": product["productId"]})["product"]["upgrade"]
        print(f"upgrading {PRODUCT_NAME} to " + ", ".join(f"v{one}" for one in upgraded["versionByDocPageId"].values()) + f": {len(upgraded['buildIdList'])} build(s)")
        for build in builds_wait(deploy, builder, upgraded["buildIdList"]):
            print(f"  build {build['buildId']}: {build['status']} {build['message']}")
        product = deploy.data("GET", "/product/get", {"productId": product["productId"]})["product"]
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


def make(vault, deploy, builder, is_template_renewed=False):
    portal_id = portal_id_get()
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], PAGE_NAME)
    if page is None or not page["version"]["last"]:
        raise SystemExit(f"the doc page {PAGE_NAME} has no version: push it first")
    print(f"the doc page {PAGE_NAME} ({page['docPageId']}) is at version {page['version']['last']}" + (", and changed since" if page["version"]["isChanged"] else ""))
    workspace = by_name([one for one in held["workspaceList"] if one["vaultId"] == vault_id], WORKSPACE_NAME)
    workspace = workspace or vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": WORKSPACE_NAME, "note": "the doc page Transfer, as the template and the product are made of it"})["workspace"]
    if [(one["alias"], one["docPageId"]) for one in workspace.get("mountList") or []] != [(PAGE_ALIAS, page["docPageId"])]:
        vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "mountList": [{"alias": PAGE_ALIAS, "docPageId": page["docPageId"]}]})

    # the template: frozen of the workspace, offered to every account, one instance each
    root = {"vaultId": vault_id, "rootId": workspace["workspaceId"]}
    check = vault.data("GET", "/template/check", root)["check"]
    for one in check["partitionList"]:
        print(f"  partition {one['partition']} of {one['objectName']}: {one['fate']}" + (f", {one['itemCount']} item(s)" if one["fate"] == "copied" else f", at the storage point {one['storagePoint']}"))
    template = next((one for one in held.get("templateList") or [] if one.get("isOwn") and one["name"] == TEMPLATE_NAME), None)
    if template is not None and is_template_renewed:
        vault.data("POST", "/template/delete", {"templateId": template["templateId"]})
        print(f"the template {TEMPLATE_NAME} removed with its {template['version']} version(s), to be made again")
        template = None
    made = vault.data("POST", "/template/create", dict(root, name=TEMPLATE_NAME, says=TEMPLATE_SAYS)) if template is None else vault.data("POST", "/template/version/create", dict(root, templateId=template["templateId"], note="frozen again by product_transfer_make.py"))
    vault.action_wait(made["action"])
    template_id = made["template"]["templateId"]
    template = vault.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "account", "instanceCountMax": 1}})["template"]
    frozen = template["versionList"][-1]["rootList"]
    print(f"the template {TEMPLATE_NAME}: version {template['version']}, frozen of " + ", ".join(f"{one['key']} v{one['docPageVersion']}" for one in frozen if one["kind"] == "docPage") + "; offered to every account")

    # the deployment: the latest version, the portal Transfer only
    overview = deploy.data("GET", "/overview")
    deployment = by_name(overview["deploymentList"], DEPLOYMENT_NAME)
    deployment = deployment or deploy.data("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "name": DEPLOYMENT_NAME, "note": "the part of the product Transfer; made by product_transfer_make.py"})["deployment"]
    deployment_id = deployment["deploymentId"]
    deploy.data("POST", "/deployment/portal/set", {"deploymentId": deployment_id, "portal": {"mode": "listed", "shownList": [portal_id], "defaultId": portal_id, "isSwitcherOn": False}})
    product = by_name(overview["productList"], PRODUCT_NAME)
    target = next((one for one in overview["targetList"] if product and (one.get("product") or {}).get("productId") == product["productId"]), None)
    if not (target and target.get("release")):
        deploy.data("POST", "/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "isLatest": True})
    product = product or deploy.data("POST", "/product/create", {"name": PRODUCT_NAME, "says": PRODUCT_SAYS, "note": "made by product_transfer_make.py"})["product"]
    product_id = product["productId"]
    deploy.data("POST", "/product/meta/set", {"productId": product_id, "says": PRODUCT_SAYS})
    deploy.data("POST", "/product/part/set", {"productId": product_id, "partList": [{"path": "", "deploymentId": deployment_id}]})
    deploy.data("POST", "/product/permission/set", {"productId": product_id, "permission": {"role": ROLE}})
    deploy.data("POST", "/product/gate/set", {"productId": product_id, "gateList": [
        {"key": "join", "title": "Join Transfer", "says": "Register with your email: your board is kept for your account alone, on every device you sign in on.", "intent": "signUp", "policy": POLICY, "isDefault": False},
        {"key": "signin", "title": "Transfer", "says": PRODUCT_SAYS, "intent": "signIn", "policy": POLICY, "isDefault": True},
    ]})
    deploy.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": portal_id}})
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


def prune(vault, deploy, is_dry):
    """the versions and builds of Transfer that no target can show any more (see the head of this file)."""
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], PAGE_NAME)
    if page is None:
        raise SystemExit(f"no doc page {PAGE_NAME}")
    overview = deploy.data("GET", "/overview")
    # the latest version, and every version a deployment of the account pins
    version_keep_set = {page["version"]["last"]}
    for deployment in overview["deploymentList"]:
        version = ((deployment.get("pin") or {}).get("versionByDocPageId") or {}).get(page["docPageId"])
        if version:
            version_keep_set.add(version)
    word = "would remove" if is_dry else "removed"
    size_freed = 0
    version_list = vault.data("GET", "/version/list", {"vaultId": vault_id, "docPageId": page["docPageId"]})["versionList"]
    for version in sorted(version_list, key=lambda one: one["version"]):
        if version["version"] in version_keep_set:
            print(f"  kept the version v{version['version']} ({'the latest' if version['version'] == page['version']['last'] else 'a deployment pins it'})")
            continue
        if not is_dry:
            vault.data("POST", "/version/delete", {"vaultId": vault_id, "docPageId": page["docPageId"], "version": version["version"]})
        size_freed += version.get("zipSize") or 0
        print(f"  {word} the version v{version['version']}: {version.get('note', '')[:60]}")
    deployment = by_name(overview["deploymentList"], DEPLOYMENT_NAME)
    if deployment is not None:
        build_list = deploy.data("GET", "/build/list", {"deploymentId": deployment["deploymentId"]})["buildList"]
        built_list = [one for one in build_list if one["status"] == "built"]
        build_latest = max(built_list, key=lambda one: one["timeCreated"]) if built_list else None
        for build in sorted(build_list, key=lambda one: one["timeCreated"]):
            versions = ", ".join(f"{one.get('alias')} v{one.get('version')}" for one in (build.get("source") or {}).get("mountList") or [])
            if build_latest is not None and build["buildId"] == build_latest["buildId"]:
                print(f"  kept the build {build['buildId']} ({versions}: the latest)")
                continue
            if not is_dry:
                answer = deploy.call("POST", "/build/delete", {"buildId": build["buildId"]})
                if answer.get("code") == -2:
                    print(f"  kept the build {build['buildId']} ({versions}): a release shows it")
                    continue
                if answer.get("code") != 0:
                    raise SystemExit(f"the deployment service answered build/delete with {answer.get('code')}: {answer.get('message')}")
            size_freed += (build.get("result") or {}).get("zipSize") or 0
            print(f"  {word} the build {build['buildId']} ({versions})")
    print(f"{word} about {size_freed / 1e6:.1f} MB of zips (a build's source and log besides)")


def main():
    parser = argparse.ArgumentParser(description="the board Transfer as a doc page with versions, a template and a product of the deployed remote backend")
    sub = parser.add_subparsers(dest="command")
    for command, text in (("push", "make the page and push it as the next version"), ("make", "the workspace, template, deployment, product; placed or upgraded"),
                          ("upgrade", "the product brought to the latest version"), ("remove", "remove what make made"),
                          ("prune", "remove the versions and builds no target can show any more")):
        one = sub.add_parser(command, help=text)
        one.add_argument("--user-id", required=True, help="the user id of the account at the user table (the operator)")
        one.add_argument("--user-name", default="", help="what the account is called")
        if command == "push":
            one.add_argument("--note", default="made and pushed by product_transfer_make.py", help="what the version is, in one line")
            one.add_argument("--force", action="store_true", help="replace what the doc page holds beyond its latest version")
        if command == "prune":
            one.add_argument("--dry-run", action="store_true", help="say what would be removed, remove nothing")
        if command == "make":
            one.add_argument("--template-renew", action="store_true", help="remove the template with its versions first and make it again (its older versions can no longer be built)")
    args = parser.parse_args()
    if not args.command:
        parser.error("say what to do: push, make, upgrade, remove or prune")
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("api_function"):
        raise SystemExit("config_gen.yaml names no api function: run ensure_architect.py first")
    lambda_client = aws_client_make(config, "lambda")
    vault = Door(lambda_client, peer_gen_load(SUB_NAME_VAULT)["api_function"], args.user_id, "vault", args.user_name)
    deploy = Door(lambda_client, gen["api_function"], args.user_id, "deployment", args.user_name)
    dir_react_doc = str(react_doc_dir_get(config, "builder"))
    if args.command == "push":
        push(vault, args.note, args.force, dir_react_doc)
        return
    if args.command == "remove":
        remove(vault, deploy)
        return
    if args.command == "prune":
        prune(vault, deploy, args.dry_run)
        return
    builder = builder_make(config, gen, lambda_client, dir_react_doc, package_link_ensure(), name="product-transfer")
    if args.command == "make":
        make(vault, deploy, builder, args.template_renew)
        return
    overview = deploy.data("GET", "/overview")
    product = by_name(overview["productList"], PRODUCT_NAME)
    target = next((one for one in overview["targetList"] if product and (one.get("product") or {}).get("productId") == product["productId"]), None)
    if product is None or target is None:
        raise SystemExit("no product Transfer placed yet: make it first")
    product_place_or_upgrade(deploy, builder, product, target)


if __name__ == "__main__":
    main()
