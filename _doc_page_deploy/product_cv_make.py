# a product of the DEPLOYED remote backend, start to end: the CV workspace of
# one account (the operator) placed as an application for other people, who
# register and sign in at its own ways in and land in its Desk, never in the
# consoles (@react-doc/backend_remote/product/doc/README.md
# #a-walk-through-a-cv-application). everything is asked at the maintenance
# doors of the vault service and the deployment service, as the account named
# (nobody signs in: whoever may invoke their api functions may ask).
#
#   python3 product_cv_make.py make --user-id U --cv DIR [--role product-cv] [--policy cv] [--page]
#       the CV workspace of U (the one a CV template is frozen of:
#       template_cv_make.py; made here when U has none, written again with
#       --page), a deployment of it built by a builder of THIS machine, the
#       product "CV" (that deployment at /, the role as its permission, the
#       Desk as its entry, a way in "join" that registers under the sign-up
#       policy and a way in "signin"), and a target of the product, placed.
#       asked again: what is there is kept, built and placed again.
#
#   python3 product_cv_make.py remove --user-id U
#       the target, the product and the deployment this script made for U.
#       the workspace stays (a template may be frozen of it).
#
# what this script does NOT make, since they are the deployment's own files:
#   the role               a group of the user pool (/_0_auth_cognito/config.0.yaml: groups)
#   the sign-up policy     signUp.policyByName.{policy} of the shared config
#                          (/_doc_page_config/config.0.yaml), which gives the role
#   the link of an email   /_0_auth_cognito/config.0.yaml account_service.signup
#                          .return_url_pattern_list: {edge}/*/__gate/
# it says what of them is missing (the check of the product).
#
# U is the user id of an account at the user table. DIR is the folder of the
# package cv; its PARENT is handed to the builder as a folder of packages it
# brings itself. needs node and the checkout the config names
# (builder.react_doc_dir).

import argparse
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "builder"))

from config_gen import CONFIG_KEY, SUB_NAME_VAULT, aws_client_make, config_gen_load, config_load, peer_gen_load, react_doc_dir_get
from demo_make import Door, by_name
from template_cv_make import PAGE_ALIAS, WORKSPACE_NAME, build_wait, builder_make, workspace_ensure

PRODUCT_NAME = "CV"
PRODUCT_SAYS = "Your application documents (履歴書, 職務経歴書), drawn from one profile you fill in once."
DEPLOYMENT_NAME = "CV"
ROLE_DEFAULT = "product-cv"
POLICY_DEFAULT = "cv"
# the object of the package cv whose type brings the portal Desk: the documents object, which the
# page of a CV workspace has with the id the package gave it (script-page/template-cv-page.mjs)
TYPE_DOCUMENTS = "cv.jp"
PORTAL_DESK = "desk"
GATE_JOIN = "join"
GATE_SIGN_IN = "signin"


def entry_portal_find(vault, vault_id, workspace):
    """the portal the product opens: the Desk of the documents object of the
    doc page the workspace mounts, read from the model of that doc page."""
    mount = next((one for one in workspace.get("mountList") or [] if one["alias"] == PAGE_ALIAS), None)
    if mount is None:
        raise SystemExit(f"the workspace {WORKSPACE_NAME} does not mount a doc page as {PAGE_ALIAS}")
    model = vault.data("GET", "/model/get", {"vaultId": vault_id, "rootId": mount["docPageId"]})["model"]
    documents = next((one for one in model.get("objectFrontendList") or [] if one.get("type") == TYPE_DOCUMENTS), None)
    if documents is None:
        raise SystemExit(f"the doc page mounted as {PAGE_ALIAS} has no object of the type {TYPE_DOCUMENTS}: its Desk is not found")
    return f"frontend:{documents['objectId']}/{PORTAL_DESK}"


def make(vault, deploy, builder, dir_react_doc, dir_cv, role, policy, is_page_written):
    _held, vault_id, workspace, data_size = workspace_ensure(vault, dir_react_doc, dir_cv, is_page_written=is_page_written)
    workspace = vault.data("GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"]})["workspace"]
    print(f"the workspace {WORKSPACE_NAME} ({workspace['workspaceId']}): " + (f"its doc page written ({data_size} bytes zipped)" if data_size else "as it is in the vault"))
    portal_id = entry_portal_find(vault, vault_id, workspace)
    overview = deploy.data("GET", "/overview")
    deployment = by_name(overview["deploymentList"], DEPLOYMENT_NAME)
    deployment = deployment or deploy.data("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "name": DEPLOYMENT_NAME, "note": "the part of the product CV; made by product_cv_make.py"})["deployment"]
    deployment_id = deployment["deploymentId"]
    build = build_wait(deploy, builder, deployment_id, DEPLOYMENT_NAME)
    print(f"the deployment {DEPLOYMENT_NAME} ({deployment_id}): built, {build['result']['fileCount']} files")
    product = by_name(overview["productList"], PRODUCT_NAME) or deploy.data("POST", "/product/create", {"name": PRODUCT_NAME, "says": PRODUCT_SAYS, "note": "made by product_cv_make.py of _doc_page_deploy"})["product"]
    product_id = product["productId"]
    deploy.data("POST", "/product/meta/set", {"productId": product_id, "says": PRODUCT_SAYS})
    deploy.data("POST", "/product/part/set", {"productId": product_id, "partList": [{"path": "", "deploymentId": deployment_id}]})
    deploy.data("POST", "/product/permission/set", {"productId": product_id, "permission": {"role": role}})
    deploy.data("POST", "/product/gate/set", {"productId": product_id, "gateList": [
        {"key": GATE_JOIN, "title": "Make your CV", "says": "Register with your email: your documents are kept for your account alone.", "intent": "signUp", "policy": policy, "isDefault": False},
        {"key": GATE_SIGN_IN, "title": "CV", "says": PRODUCT_SAYS, "intent": "signIn", "policy": policy, "isDefault": True},
    ]})
    deploy.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": portal_id}})
    target = next((one for one in overview["targetList"] if (one.get("product") or {}).get("productId") == product_id), None)
    target = target or deploy.data("POST", "/target/create", {"targetType": "product", "productId": product_id})["target"]
    action = deploy.action_wait(deploy.data("POST", "/release/create", {"targetId": target["targetId"]})["action"])
    check = deploy.data("GET", "/product/check", {"productId": product_id})["check"]
    print(f"the product {PRODUCT_NAME} ({product_id}): permission the role {role}; entry {portal_id}; placed, {action['result']['fileCount']} files")
    print(f"  its address        {target['url']}")
    print(f"  to register        {target['url']}{GATE_JOIN}")
    print(f"  to sign in         {target['url']}{GATE_SIGN_IN}")
    print(f"  its way in         {target['url']}__gate/   (where the link of a confirmation email leads: listed by a pattern of the account service)")
    for problem in check["problemList"]:
        print(f"  to look at: {problem['message']}")
    if not check["policyList"]:
        print("  to look at: the backend says no named sign-up policy (no shared config, or no policyByName in its section signUp)")


def remove(deploy):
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
    print(f"removed the product {PRODUCT_NAME}: its target, itself and the deployment {DEPLOYMENT_NAME}. the workspace {WORKSPACE_NAME} stays; who holds the role keeps it")


def main():
    parser = argparse.ArgumentParser(description="a CV workspace placed as a product of the deployed remote backend")
    sub = parser.add_subparsers(dest="command")
    for command, text in (("make", "make, build and place the product for one account"), ("remove", "remove what this script made")):
        one = sub.add_parser(command, help=text)
        one.add_argument("--user-id", required=True, help="the user id of the account at the user table (the operator)")
        one.add_argument("--user-name", default="", help="what the account is called")
        if command == "make":
            one.add_argument("--cv", required=True, metavar="DIR", help="the folder of the package cv")
            one.add_argument("--role", default=ROLE_DEFAULT, help=f"the role that is the permission of the product (default {ROLE_DEFAULT})")
            one.add_argument("--policy", default=POLICY_DEFAULT, help=f"the named sign-up policy its ways in register under (default {POLICY_DEFAULT})")
            one.add_argument("--page", action="store_true", help="write the doc page of the workspace again, when the workspace is there already")
    args = parser.parse_args()
    if not args.command:
        parser.error("say what to do: make or remove")
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("api_function"):
        raise SystemExit("config_gen.yaml names no api function: run ensure_architect.py first")
    lambda_client = aws_client_make(config, "lambda")
    vault = Door(lambda_client, peer_gen_load(SUB_NAME_VAULT)["api_function"], args.user_id, "vault", args.user_name)
    deploy = Door(lambda_client, gen["api_function"], args.user_id, "deployment", args.user_name)
    if args.command == "remove":
        remove(deploy)
        return
    dir_cv = Path(args.cv).resolve()
    if not (dir_cv / "doc-package.yaml").is_file():
        raise SystemExit(f"{dir_cv} is no package: it has no doc-package.yaml")
    dir_react_doc = str(react_doc_dir_get(config, "builder"))
    builder = builder_make(config, gen, lambda_client, dir_react_doc, dir_cv, name="product-cv")
    make(vault, deploy, builder, dir_react_doc, dir_cv, args.role, args.policy, args.page)


if __name__ == "__main__":
    main()
