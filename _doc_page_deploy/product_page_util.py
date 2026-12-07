# a doc page of a package as a doc page with VERSIONS, a template and a product
# of the DEPLOYED remote backend (@react-doc/backend_remote/product/doc/README.md):
# what the product scripts of this folder do the same way, written once. a
# script (product_transfer_make.py, product_livestream_make.py) says what its
# product is (a ProductPage) and calls main().
#
# the doc page is made on this machine by a script of its package, in a folder
# of the system's temporary place, OUTSIDE any git work tree (the command line
# pushes what git would track), pushed by the command line of react-doc
# (react-doc remote push) with a KEY made for this run, then removed. the rest
# is asked at the maintenance doors of the vault service and the deployment
# service as the account named.
#
#   push     the page made and pushed as the next version of its doc page in the
#            default vault of the account (made when there is none): a key that
#            pushes that doc page only, made for one day, handed to the command
#            line in its environment, revoked after
#   make     around the latest version: the workspace mounting it, the template
#            frozen of it, the deployment naming the latest version and showing
#            the portal of the product only, the product (its role, its ways in
#            under its sign-up policy, its entry), a target of the product. the
#            first time it is built by a builder of THIS machine and placed;
#            later: the product upgraded (built, then placed)
#   upgrade  the product brought to the latest version: built here, then placed
#   remove   the target, the product, the deployment, the template and the
#            workspace; the doc page and its versions stay
#   prune    what no target can show any more: the versions of the doc page but
#            its latest and those a deployment pins, and the builds of the
#            deployment but its latest and those a release shows
#
# what no script here makes (the deployment's own files): the role of a product
# (a group of the user pool) and its sign-up policy (/_doc_page_config/config.0.yaml).

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "builder"))

from config_gen import CONFIG_KEY, SUB_NAME_VAULT, aws_client_make, config_gen_load, config_load, peer_gen_load, react_doc_dir_get
from demo_make import Door, by_name
from product_zene_make import actions_wait, builds_wait
from template_cv_make import builder_make


class ProductPage:
    """what one product is, for the functions below.

    script_name        the script that makes it (what a key and a note are named after)
    page_name, page_alias, page_note            the doc page in the vault
    workspace_name, workspace_note              the workspace mounting it
    template_name, template_says, template_use  the template frozen of the workspace, and who may make an instance of it
    deployment_name, deployment_note            the deployment that is the part of the product
    product_name, product_says                  the product
    role, policy       the role that is its permission, the sign-up policy of its ways in
    gate_list          its ways in: [{ key, title, says, intent, policy, isDefault }]
    portal_name        the portal its address opens
    package_link_dict  { package name: its folder }: the packages the builder (and the script making the page)
                       find by their names, as links in a folder of their own
    dir_package_link   that folder
    page_make(dir_react_doc, dir_page)   the doc page made in dir_page
    portal_id_get()    the id of the portal ("frontend:{id}/{portal_name}"), known once a page was made
    """

    def __init__(self, **value):
        for key, one in value.items():
            setattr(self, key, one)


def package_link_ensure(spec):
    """the links of the packages of a product, each named after its package;
    a link of a package the product no longer names is taken away."""
    spec.dir_package_link.mkdir(parents=True, exist_ok=True)
    for link in spec.dir_package_link.iterdir():
        if link.name not in spec.package_link_dict and link.is_symlink():
            link.unlink()
    for name, dir_package in spec.package_link_dict.items():
        if not (Path(dir_package) / "doc-package.yaml").is_file():
            raise SystemExit(f"no package at {dir_package} (the package {name})")
        link = spec.dir_package_link / name
        target = os.path.relpath(dir_package, spec.dir_package_link)
        if link.is_symlink() and os.readlink(link) == target:
            continue
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(target)
    return spec.dir_package_link


def page_script_run(dir_react_doc, script_page, arg_list, timeout=300):
    """a page script of a package run in node, from react-doc's main/frontend (where the plugin's loader is)."""
    done = subprocess.run(
        ["node", "--import", "tsx", "--import", "./src/lib/node-test-register.js", str(script_page)] + [str(one) for one in arg_list],
        cwd=str(Path(dir_react_doc) / "main" / "frontend"), capture_output=True, text=True, timeout=timeout,
    )
    if done.returncode != 0:
        raise SystemExit(f"the page was not made: {(done.stderr or done.stdout).strip()}")
    print(f"  {done.stdout.strip().splitlines()[-1]}")


def doc_page_ensure(spec, vault):
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], spec.page_name)
    page = page or vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": spec.page_name, "alias": spec.page_alias, "scaffold": "empty", "note": spec.page_note})["docPage"]
    return vault_id, page


def push(spec, vault, note, is_forced, dir_react_doc):
    """the page made here, then pushed by the command line with a key made for this run."""
    package_link_ensure(spec)
    vault_id, page = doc_page_ensure(spec, vault)
    with tempfile.TemporaryDirectory(prefix=f"{spec.page_alias}-page-") as dir_temp:
        dir_page = Path(dir_temp) / spec.page_alias
        print(f"the doc page {spec.page_name}, made on this machine:")
        spec.page_make(dir_react_doc, dir_page)
        # what the asset store keeps of an earlier write of a file is not the page's
        for path in dir_page.rglob("*.bak"):
            path.unlink()
        made = vault.data("POST", "/key/create", {
            "name": spec.script_name, "expireDay": 1,
            "grantList": [{"permission": "version.push", "vaultId": vault_id, "docPageId": page["docPageId"]}],
        })
        print(f"a key that pushes the doc page {spec.page_name} only, for this run: {made['key']['tokenHint']}")
        try:
            with tempfile.TemporaryDirectory(prefix=f"{spec.page_alias}-push-") as dir_config:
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


def product_place_or_upgrade(spec, deploy, builder, product, target):
    """the product placed the first time; upgraded after."""
    if target.get("release"):
        upgraded = deploy.data("POST", "/product/upgrade", {"productId": product["productId"]})["product"]["upgrade"]
        print(f"upgrading {spec.product_name} to " + ", ".join(f"v{one}" for one in upgraded["versionByDocPageId"].values()) + f": {len(upgraded['buildIdList'])} build(s)")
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
        print(f"{spec.product_name} at {place['url']}: " + ", ".join(f"v{one}" for part in place["partList"] for one in part["versionByDocPageId"].values()))


def make(spec, vault, deploy, builder, is_template_renewed=False):
    portal_id = spec.portal_id_get()
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], spec.page_name)
    if page is None or not page["version"]["last"]:
        raise SystemExit(f"the doc page {spec.page_name} has no version: push it first")
    print(f"the doc page {spec.page_name} ({page['docPageId']}) is at version {page['version']['last']}" + (", and changed since" if page["version"]["isChanged"] else ""))
    workspace = by_name([one for one in held["workspaceList"] if one["vaultId"] == vault_id], spec.workspace_name)
    workspace = workspace or vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": spec.workspace_name, "note": spec.workspace_note})["workspace"]
    if [(one["alias"], one["docPageId"]) for one in workspace.get("mountList") or []] != [(spec.page_alias, page["docPageId"])]:
        vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "mountList": [{"alias": spec.page_alias, "docPageId": page["docPageId"]}]})

    # the template: frozen of the workspace, offered as the product says
    root = {"vaultId": vault_id, "rootId": workspace["workspaceId"]}
    check = vault.data("GET", "/template/check", root)["check"]
    for one in check["partitionList"]:
        print(f"  partition {one['partition']} of {one['objectName']}: {one['fate']}" + (f", {one['itemCount']} item(s)" if one["fate"] == "copied" else f", at the storage point {one['storagePoint']}"))
    template = next((one for one in held.get("templateList") or [] if one.get("isOwn") and one["name"] == spec.template_name), None)
    if template is not None and is_template_renewed:
        vault.data("POST", "/template/delete", {"templateId": template["templateId"]})
        print(f"the template {spec.template_name} removed with its {template['version']} version(s), to be made again")
        template = None
    if template is None:
        made = vault.data("POST", "/template/create", dict(root, name=spec.template_name, says=spec.template_says))
    else:
        made = vault.data("POST", "/template/version/create", dict(root, templateId=template["templateId"], note=f"frozen again by {spec.script_name}"))
    vault.action_wait(made["action"])
    template_id = made["template"]["templateId"]
    template = vault.data("POST", "/template/access/set", {"templateId": template_id, "use": spec.template_use})["template"]
    frozen = template["versionList"][-1]["rootList"]
    print(f"the template {spec.template_name}: version {template['version']}, frozen of " + ", ".join(f"{one['key']} v{one['docPageVersion']}" for one in frozen if one["kind"] == "docPage") + f"; who may make an instance: {spec.template_use['audience']}")

    # the deployment: the latest version, the portal of the product only
    overview = deploy.data("GET", "/overview")
    deployment = by_name(overview["deploymentList"], spec.deployment_name)
    deployment = deployment or deploy.data("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "name": spec.deployment_name, "note": spec.deployment_note})["deployment"]
    deployment_id = deployment["deploymentId"]
    deploy.data("POST", "/deployment/portal/set", {"deploymentId": deployment_id, "portal": {"mode": "listed", "shownList": [portal_id], "defaultId": portal_id, "isSwitcherOn": False}})
    product = by_name(overview["productList"], spec.product_name)
    target = next((one for one in overview["targetList"] if product and (one.get("product") or {}).get("productId") == product["productId"]), None)
    if not (target and target.get("release")):
        deploy.data("POST", "/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "isLatest": True})
    product = product or deploy.data("POST", "/product/create", {"name": spec.product_name, "says": spec.product_says, "note": f"made by {spec.script_name}"})["product"]
    product_id = product["productId"]
    deploy.data("POST", "/product/meta/set", {"productId": product_id, "says": spec.product_says})
    deploy.data("POST", "/product/part/set", {"productId": product_id, "partList": [{"path": "", "deploymentId": deployment_id}]})
    deploy.data("POST", "/product/permission/set", {"productId": product_id, "permission": {"role": spec.role}})
    deploy.data("POST", "/product/gate/set", {"productId": product_id, "gateList": spec.gate_list})
    deploy.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": portal_id}})
    target = target or deploy.data("POST", "/target/create", {"targetType": "product", "productId": product_id})["target"]
    product = deploy.data("GET", "/product/get", {"productId": product_id})["product"]
    product_place_or_upgrade(spec, deploy, builder, product, target)
    check = deploy.data("GET", "/product/check", {"productId": product_id})["check"]
    for problem in check["problemList"]:
        print(f"  to look at: {problem['message']}")
    for gate in spec.gate_list:
        print(f"  {'to register' if gate['intent'] == 'signUp' else 'to sign in':18} {target['url']}{gate['key']}")


def remove(spec, vault, deploy):
    overview = deploy.data("GET", "/overview")
    product = by_name(overview["productList"], spec.product_name)
    for target in overview["targetList"]:
        if product and (target.get("product") or {}).get("productId") == product["productId"]:
            deploy.action_wait(deploy.data("POST", "/target/delete", {"targetId": target["targetId"]})["action"])
    if product:
        deploy.data("POST", "/product/delete", {"productId": product["productId"]})
    for deployment in overview["deploymentList"]:
        if deployment["name"] == spec.deployment_name:
            deploy.data("POST", "/deployment/delete", {"deploymentId": deployment["deploymentId"]})
    held = vault.data("GET", "/overview")
    for template in held.get("templateList") or []:
        if template.get("isOwn") and template["name"] == spec.template_name:
            vault.data("POST", "/template/delete", {"templateId": template["templateId"]})
    for workspace in held["workspaceList"]:
        if workspace["name"] == spec.workspace_name:
            vault.action_wait(vault.data("POST", "/workspace/delete", {"vaultId": workspace["vaultId"], "workspaceId": workspace["workspaceId"]})["action"])
    print(f"removed the product {spec.product_name}, its target and deployment, the template and the workspace. the doc page {spec.page_name} and its versions stay")


def prune(spec, vault, deploy, is_dry):
    """the versions and builds of the product that no target can show any more."""
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], spec.page_name)
    if page is None:
        raise SystemExit(f"no doc page {spec.page_name}")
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
    deployment = by_name(overview["deploymentList"], spec.deployment_name)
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


def main(spec, description):
    parser = argparse.ArgumentParser(description=description)
    sub = parser.add_subparsers(dest="command")
    for command, text in (("push", "make the page and push it as the next version"), ("make", "the workspace, template, deployment, product; placed or upgraded"),
                          ("upgrade", "the product brought to the latest version"), ("remove", "remove what make made"),
                          ("prune", "remove the versions and builds no target can show any more")):
        one = sub.add_parser(command, help=text)
        one.add_argument("--user-id", required=True, help="the user id of the account at the user table (the operator)")
        one.add_argument("--user-name", default="", help="what the account is called")
        if command == "push":
            one.add_argument("--note", default=f"made and pushed by {spec.script_name}", help="what the version is, in one line")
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
        push(spec, vault, args.note, args.force, dir_react_doc)
        return
    if args.command == "remove":
        remove(spec, vault, deploy)
        return
    if args.command == "prune":
        prune(spec, vault, deploy, args.dry_run)
        return
    builder = builder_make(config, gen, lambda_client, dir_react_doc, package_link_ensure(spec) / next(iter(spec.package_link_dict)), name=spec.script_name.replace("_make.py", "").replace("_", "-"))
    if args.command == "make":
        make(spec, vault, deploy, builder, args.template_renew)
        return
    overview = deploy.data("GET", "/overview")
    product = by_name(overview["productList"], spec.product_name)
    target = next((one for one in overview["targetList"] if product and (one.get("product") or {}).get("productId") == product["productId"]), None)
    if product is None or target is None:
        raise SystemExit(f"no product {spec.product_name} placed yet: make it first")
    product_place_or_upgrade(spec, deploy, builder, product, target)
