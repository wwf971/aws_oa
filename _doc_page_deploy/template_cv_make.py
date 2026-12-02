# a template of the DEPLOYED remote backend, start to end: a CV workspace made
# by one account, offered to every account, and an instance of it made by
# another account, built by a builder of THIS machine and placed where that
# account opens it (@react-doc/backend_remote/template/doc/README.md
# #a-walk-through-a-cv-workspace). everything is asked at the maintenance
# doors of the vault service and the deployment service, as the account named
# (nobody signs in: whoever may invoke their api functions may ask).
#
#   python3 template_cv_make.py owner --user-id U --cv DIR
#       the owner's side. a doc page is made on this machine for the package
#       cv (script-page/template-cv-page.mjs: its Profile and Documents
#       objects with the example data as files, their partition "real" bound to
#       the storage service, the auth provider of this deployment), put into
#       the default vault of U, mounted by a workspace, and frozen as the
#       template "CV workspace", offered to every account, one instance each.
#       asked again: the doc page is written again and a new version frozen.
#
#   python3 template_cv_make.py instance --user-id U --cv DIR [--name NAME] [--audience owner]
#       the side of whoever takes it. an instance of the template is made in
#       the default vault of U, a deployment of it built and placed at a target
#       of its own: its address is printed. asked again: what is there is kept,
#       and it is built and placed again.
#
#   python3 template_cv_make.py remove --user-id U --side owner|instance
#       what this script made for U on that side is removed, by its names.
#
# U is the user id of an account at the user table. DIR is the folder of the
# package cv; its PARENT is handed to the builder as a folder of packages it
# brings itself (the package is built from that folder as it is: no library of
# the code service is asked for it). needs node and the checkout the config
# names (builder.react_doc_dir).

import argparse
import io
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "builder"))

from aws_utils import maintain_invoke
from builder_core import Builder, HttpTransfer, package_own_find, react_doc_build_make, toolchain_read
from config_gen import CONFIG_KEY, SUB_NAME_VAULT, aws_client_make, config_gen_load, config_load, peer_gen_load, react_doc_dir_get
from demo_make import WAIT_SEC, Door, by_name

TEMPLATE_NAME = "CV workspace"
TEMPLATE_SAYS = "Your application documents (履歴書, 職務経歴書) drawn from one profile: the forms and an example are copied, your own data starts empty and is yours alone."
PAGE_NAME = "CV"
PAGE_ALIAS = "cv-space"
# the workspace the template is frozen of. its name is also the title its workspace file says, which
# every instance shows at the top of its page: named as the thing is, not as what it is for here
WORKSPACE_NAME = "CV workspace"
INSTANCE_NAME = "My CV workspace"
SCRIPT_PAGE = DIR_SELF / "script-page" / "template-cv-page.mjs"
DIR_RUN = DIR_SELF / "generated" / "run-template-cv"


def page_zip_make(dir_react_doc, dir_cv):
    """the doc page of a CV workspace made on this machine -> the bytes of a
    zip of its folder. the folder is made for this run and removed after."""
    if DIR_RUN.exists():
        shutil.rmtree(DIR_RUN)
    dir_page = DIR_RUN / "page"
    try:
        done = subprocess.run(
            ["node", "--import", "tsx", "--import", "./src/lib/node-test-register.js", str(SCRIPT_PAGE), "--out", str(dir_page), "--cv", str(dir_cv), "--react-doc", str(dir_react_doc)],
            cwd=str(Path(dir_react_doc) / "main" / "frontend"), capture_output=True, text=True, timeout=300,
        )
        if done.returncode != 0:
            raise SystemExit(f"the page was not made: {(done.stderr or done.stdout).strip()}")
        print(f"  {done.stdout.strip()}")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for dir_path, _dir_name_list, file_name_list in os.walk(dir_page):
                for name in sorted(file_name_list):
                    path = os.path.join(dir_path, name)
                    zip_file.write(path, os.path.relpath(path, dir_page).replace(os.sep, "/"))
        return buffer.getvalue()
    finally:
        shutil.rmtree(DIR_RUN, ignore_errors=True)


def page_put(vault, vault_id, page_id, data):
    """the zip of a doc page folder written into a doc page of the vault: sent
    to the address the service answers, then imported in the place of what it holds."""
    begun = vault.data("POST", "/upload/begin", {"size": len(data), "contentType": "application/zip"})
    path_zip = DIR_SELF / "generated" / "template-cv-page.zip"
    path_zip.parent.mkdir(parents=True, exist_ok=True)
    path_zip.write_bytes(data)
    try:
        status = HttpTransfer().put_file(begun["url"], begun["headerMap"], str(path_zip))
    finally:
        path_zip.unlink()
    if status not in (200, 201, 204):
        raise SystemExit(f"the zip of the page was refused where it was sent: {status}")
    vault.action_wait(vault.data("POST", "/file/import", {"vaultId": vault_id, "rootId": page_id, "uploadId": begun["uploadId"], "mode": "replace"})["action"])


def workspace_ensure(vault, dir_react_doc, dir_cv, is_page_written=True):
    """the CV workspace of an account, in its default vault: its doc page
    (made on this machine and written into the vault) mounted by a workspace
    -> (held, vault id, workspace, the bytes of the page zipped: 0 when the
    page was left as it is). what a template is frozen of
    (owner_make), and what a product shows as it is (product_cv_make.py).
    is_page_written False: a workspace that is there is left as it is."""
    held = vault.data("GET", "/overview")
    vault_id = held["account"]["vaultIdDefault"]
    workspace = by_name([one for one in held["workspaceList"] if one["vaultId"] == vault_id], WORKSPACE_NAME)
    if workspace is not None and not is_page_written:
        return held, vault_id, workspace, 0
    print("the doc page of a CV workspace, made on this machine:")
    data = page_zip_make(dir_react_doc, dir_cv)
    page = by_name([one for one in held["docPageList"] if one["vaultId"] == vault_id], PAGE_NAME)
    page = page or vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": PAGE_NAME, "scaffold": "empty", "note": "made by template_cv_make.py of _doc_page_deploy"})["docPage"]
    page_put(vault, vault_id, page["docPageId"], data)
    workspace = workspace or vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": WORKSPACE_NAME, "note": "what the template CV workspace is frozen of"})["workspace"]
    mount_list = [{"alias": PAGE_ALIAS, "docPageId": page["docPageId"]}]
    if [(one["alias"], one["docPageId"]) for one in workspace.get("mountList") or []] != [(PAGE_ALIAS, page["docPageId"])]:
        vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "mountList": mount_list})
    return held, vault_id, workspace, len(data)


def owner_make(vault, dir_react_doc, dir_cv):
    held, vault_id, workspace, data_size = workspace_ensure(vault, dir_react_doc, dir_cv)
    data = b"x" * data_size
    root = {"vaultId": vault_id, "rootId": workspace["workspaceId"]}
    check = vault.data("GET", "/template/check", root)["check"]
    print(f"in the vault: the doc page {PAGE_NAME} ({len(data)} bytes zipped), mounted by the workspace {WORKSPACE_NAME}")
    for one in check["partitionList"]:
        print(f"  partition {one['partition']} of {one['objectName']}: {one['fate']}" + (f", {one['itemCount']} item(s)" if one["fate"] == "copied" else f", at the storage point {one['storagePoint']}"))
    for problem in check["problemList"]:
        print(f"  to look at: {problem['message']}")
    template = next((one for one in held.get("templateList") or [] if one.get("isOwn") and one["name"] == TEMPLATE_NAME), None)
    if template is None:
        made = vault.data("POST", "/template/create", dict(root, name=TEMPLATE_NAME, says=TEMPLATE_SAYS))
    else:
        made = vault.data("POST", "/template/version/create", dict(root, templateId=template["templateId"], note="frozen again by template_cv_make.py"))
    action = vault.action_wait(made["action"])
    template_id = made["template"]["templateId"]
    # what it is for, and (when the account was named: --user-name) who offers it, as others read them
    vault.data("POST", "/template/meta/set", {"templateId": template_id, "says": TEMPLATE_SAYS})
    template = vault.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "account", "instanceCountMax": 1}})["template"]
    print(f"the template {TEMPLATE_NAME} ({template_id}): version {action['result']['version']}, {action['result']['fileCount']} files; offered to every account, {template['access']['use']['instanceCountMax']} instance each")


def build_wait(deploy, builder, deployment_id, name):
    """one build of a deployment, made by the builder of this machine -> the
    build, once it is built."""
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
        raise SystemExit(f"the build of {name} did not come out: {build['status']} {build['message']}")
    for note in build["noteList"]:
        print(f"  note of the build: {note}")
    return build


def builder_make(config, gen, lambda_client, dir_react_doc, dir_cv, name="template-cv"):
    """a builder of this machine that brings the package cv itself: the
    folder that holds it is one of its folders of packages."""
    dir_package_own_list = [str(dir_cv.parent)]
    return Builder(
        lambda user_id, method, path, call_args: maintain_invoke(lambda_client, gen["api_function"], user_id, method, path, call_args),
        HttpTransfer(), react_doc_build_make(dir_react_doc, int(config[CONFIG_KEY]["builder"]["build_timeout_sec"]), dir_package_own_list), name,
        toolchain_read(dir_react_doc), package_own_find=lambda package_name: package_own_find(dir_react_doc, package_name, dir_package_own_list), say=lambda text: print(f"  {text}"),
    )


def instance_make(vault, deploy, builder, name, audience):
    template = next((one for one in vault.data("GET", "/template/list")["templateList"] if one["name"] == TEMPLATE_NAME), None)
    if template is None:
        raise SystemExit(f"no template {TEMPLATE_NAME} is offered to this account: make it first (owner), or it is not of its audience")
    held = vault.data("GET", "/overview")
    workspace = next((one for one in held["workspaceList"] if (one.get("from") or {}).get("templateId") == template["templateId"] and one["name"] == name), None)
    if workspace is None:
        made = vault.data("POST", "/template/instantiate", {"templateId": template["templateId"], "name": name})
        action = vault.action_wait(made["action"])
        workspace = vault.data("GET", "/workspace/get", {"vaultId": made["instance"]["vaultId"], "workspaceId": made["instance"]["instanceId"]})["workspace"]
        print(f"an instance of {TEMPLATE_NAME} (version {action['result']['version']}): the workspace {name} ({workspace['workspaceId']}) and {len(action['result']['docPageIdList'])} doc page(s)")
    else:
        print(f"the instance is there: the workspace {name} ({workspace['workspaceId']})")
    for one in (workspace.get("from") or {}).get("storageList") or []:
        print(f"  its storage point {one['pointId']} has the space {one['space']}")
    overview = deploy.data("GET", "/overview")
    deployment = by_name(overview["deploymentList"], name)
    deployment = deployment or deploy.data("POST", "/deployment/create", {"vaultId": workspace["vaultId"], "workspaceId": workspace["workspaceId"], "name": name})["deployment"]
    deployment_id = deployment["deploymentId"]
    owner = deployment.get("environmentOwner")
    print(f"the deployment {name}: under the environment {deployment['environmentName']}" + (f" of {owner['userName'] or owner['userId']}, offered to it" if owner else " of its own account"))
    target = by_name(overview["targetList"], name) or deploy.data("POST", "/target/create", {"name": name})["target"]
    build = build_wait(deploy, builder, deployment_id, name)
    build_id = build["buildId"]
    deploy.action_wait(deploy.data("POST", "/release/create", {"deploymentId": deployment_id, "targetId": target["targetId"], "buildId": build_id})["action"])
    deploy.data("POST", "/deployment/access/set", {"deploymentId": deployment_id, "view": {"audience": audience}})
    print(f"{name}: built ({build['result']['fileCount']} files), placed, seen by {audience}: {target['url']}")


def remove(vault, deploy, side, name):
    if side == "instance":
        overview = deploy.data("GET", "/overview")
        for target in overview["targetList"]:
            if target["name"] == name:
                deploy.action_wait(deploy.data("POST", "/target/delete", {"targetId": target["targetId"]})["action"])
        for deployment in overview["deploymentList"]:
            if deployment["name"] == name:
                deploy.data("POST", "/deployment/delete", {"deploymentId": deployment["deploymentId"]})
        for instance in vault.data("GET", "/instance/list")["instanceList"]:
            if instance["name"] == name and instance["from"]["templateName"] == TEMPLATE_NAME:
                vault.action_wait(vault.data("POST", "/workspace/delete", {"vaultId": instance["vaultId"], "workspaceId": instance["rootId"]})["action"])
                for page in instance["docPageList"]:
                    vault.action_wait(vault.data("POST", "/doc-page/delete", {"vaultId": instance["vaultId"], "docPageId": page["docPageId"]})["action"])
                for one in instance["from"].get("storageList") or []:
                    print(f"  what it kept at the storage point {one['pointId']} is in the space {one['space']} of the account: removed at the storage service")
        print(f"removed the instance {name}: its target, its deployment, its workspace and doc pages")
        return
    held = vault.data("GET", "/overview")
    for template in held.get("templateList") or []:
        if template.get("isOwn") and template["name"] == TEMPLATE_NAME:
            vault.data("POST", "/template/delete", {"templateId": template["templateId"]})
    for workspace in held["workspaceList"]:
        if workspace["name"] == WORKSPACE_NAME:
            vault.action_wait(vault.data("POST", "/workspace/delete", {"vaultId": workspace["vaultId"], "workspaceId": workspace["workspaceId"]})["action"])
    for page in held["docPageList"]:
        if page["name"] == PAGE_NAME and not page.get("from"):
            vault.action_wait(vault.data("POST", "/doc-page/delete", {"vaultId": page["vaultId"], "docPageId": page["docPageId"]})["action"])
    print(f"removed the template {TEMPLATE_NAME}, its workspace and its doc page. what was made of it stays")


def main():
    parser = argparse.ArgumentParser(description="a CV workspace as a template of the deployed remote backend, and an instance of it")
    sub = parser.add_subparsers(dest="command")
    for command, text in (("owner", "make the template for one account"), ("instance", "make, build and place an instance for one account"), ("remove", "remove what this script made")):
        one = sub.add_parser(command, help=text)
        one.add_argument("--user-id", required=True, help="the user id of the account at the user table")
        one.add_argument("--user-name", default="", help="what the account is called: the owner of a template is said by it to the accounts it is offered to")
        if command != "remove":
            one.add_argument("--cv", required=True, metavar="DIR", help="the folder of the package cv")
        if command != "owner":
            one.add_argument("--name", default=INSTANCE_NAME, help="the name of the instance")
        if command == "instance":
            one.add_argument("--audience", default="owner", help="who sees what is placed: owner (the default), account, public")
        if command == "remove":
            one.add_argument("--side", required=True, choices=["owner", "instance"])
    args = parser.parse_args()
    if not args.command:
        parser.error("say what to do: owner, instance or remove")
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("api_function"):
        raise SystemExit("config_gen.yaml names no api function: run ensure_architect.py first")
    lambda_client = aws_client_make(config, "lambda")
    vault = Door(lambda_client, peer_gen_load(SUB_NAME_VAULT)["api_function"], args.user_id, "vault", args.user_name)
    deploy = Door(lambda_client, gen["api_function"], args.user_id, "deployment", args.user_name)
    if args.command == "remove":
        remove(vault, deploy, args.side, args.name)
        return
    dir_cv = Path(args.cv).resolve()
    if not (dir_cv / "doc-package.yaml").is_file():
        raise SystemExit(f"{dir_cv} is no package: it has no doc-package.yaml")
    dir_react_doc = str(react_doc_dir_get(config, "builder"))
    if args.command == "owner":
        owner_make(vault, dir_react_doc, dir_cv)
        return
    instance_make(vault, deploy, builder_make(config, gen, lambda_client, dir_react_doc, dir_cv), args.name, args.audience)


if __name__ == "__main__":
    main()
