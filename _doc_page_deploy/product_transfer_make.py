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
# service as the account named. what every product script does the same way
# (push, make, upgrade, remove, prune) is product_page_util.py; here: what the
# product Transfer is.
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

import subprocess
import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from product_page_util import ProductPage, main, page_script_run

PAGE_NAME = "Transfer"
PRODUCT_SAYS = "Paste, drop or pick anything on one device, take it on another. Tunnels encrypt it with a key only your devices hold."
POLICY = "transfer"
PORTAL_NAME = "transfer"
PACKAGE_NAME = "file-transfer"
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
    page_script_run(
        dir_react_doc, package_dir_get() / "script-page" / "transfer-page.mjs",
        ["--out", dir_page, "--package-dir", DIR_PACKAGE_LINK, "--backend", path_backend, "--react-doc", dir_react_doc],
    )


SPEC = ProductPage(
    script_name="product_transfer_make.py",
    page_name=PAGE_NAME,
    page_alias="transfer",
    page_note="the board Transfer of the package file-transfer; pushed by react-doc remote push",
    workspace_name="Transfer workspace",
    workspace_note="the doc page Transfer, as the template and the product are made of it",
    template_name="Transfer board",
    template_says="A board between your devices, with encrypted tunnels: a board of your own, kept in a space of your workspace.",
    # offered to every account, one instance each: an instance keeps its board in a space of its own
    template_use={"audience": "account", "instanceCountMax": 1},
    deployment_name="Transfer",
    deployment_note="the part of the product Transfer; made by product_transfer_make.py",
    product_name="Transfer",
    product_says=PRODUCT_SAYS,
    role="product-transfer",
    policy=POLICY,
    gate_list=[
        {"key": "join", "title": "Join Transfer", "says": "Register with your email: your board is kept for your account alone, on every device you sign in on.", "intent": "signUp", "policy": POLICY, "isDefault": False},
        {"key": "signin", "title": "Transfer", "says": PRODUCT_SAYS, "intent": "signIn", "policy": POLICY, "isDefault": True},
    ],
    portal_name=PORTAL_NAME,
    package_link_dict={PACKAGE_NAME: package_dir_get()},
    dir_package_link=DIR_PACKAGE_LINK,
    page_make=page_make,
    portal_id_get=portal_id_get,
)


if __name__ == "__main__":
    main(SPEC, "the board Transfer as a doc page with versions, a template and a product of the deployed remote backend")
