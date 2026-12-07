# the console of the livestream (/livestream: the react-doc package in its
# package/ folder, the portal Livestream) as a doc page with VERSIONS, a
# template and a product of the DEPLOYED remote backend
# (@react-doc/backend_remote/product/doc/README.md, /livestream/livestream_impl.md).
# what every product script does the same way (push, make, upgrade, remove,
# prune) is product_page_util.py; here: what the product Livestream is.
#
#   python3 product_livestream_make.py push --user-id U [--note TEXT] [--force]
#       the page made (script-page/product-page.mjs of /livestream) and pushed as
#       the next version of the doc page Livestream of the default vault of U
#
#   python3 product_livestream_make.py make --user-id U
#       around the latest version: the workspace "Livestream workspace", the
#       template "Livestream studio" frozen of it (offered to every account, one
#       instance each), the deployment "Livestream" showing the portal
#       Livestream only, the product "Livestream" (role product-livestream, ways
#       in join and signin under the sign-up policy livestream, entry the portal
#       Livestream), a target of the product; built here and placed, or upgraded
#
#   python3 product_livestream_make.py upgrade | remove | prune --user-id U
#
# U is the user id of an account at the user table (the operator). the page
# names ONE address of a backend: the backend service subsystem (/_doc_page_service), in
# its .doc-page/service.yaml, with the template it relies on (livestream).
# where the livestream itself runs is nowhere in the page.
#
# what this script does not make (the deployment's own files): the role
# product-livestream (a group of the user pool, /_0_auth_cognito/config.0.yaml:
# it is also what the audience of the service template lists, so who registers
# at the product may make channels), and the sign-up policy livestream
# (/_doc_page_config/config.0.yaml) that gives it. the packages the builder
# finds as links in generated/package-link-livestream/: the console
# (livestream), and what it stands on in react-doc outside its package/ folder
# (remote-service, which brings the kit of the consoles). the ids of the objects of the page
# are kept in /livestream/page-id.yaml (productPage). needs node and the
# checkout the config names (builder.react_doc_dir).

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from config_gen import config_load, react_doc_dir_get
from product_page_util import ProductPage, main, page_script_run

PRODUCT_SAYS = "Stream from OBS or a browser to the people you give a link. The machine of a stream runs only while you are on air."
POLICY = "livestream"
PORTAL_NAME = "studio"
DIR_LIVESTREAM = DIR_SELF.parent / "livestream"
PATH_PAGE_ID = DIR_LIVESTREAM / "page-id.yaml"
DIR_PACKAGE_LINK = DIR_SELF / "generated" / "package-link-livestream"


def package_link_dict_get():
    """the packages of the page that react-doc's package/ folder does not
    hold, each under the name of its link. the kit of the consoles
    (remote-console) comes with remote-service, which names the folder beside
    it: react-doc reads that from where remote-service really lies."""
    dir_react_doc = Path(react_doc_dir_get(config_load(), "builder"))
    return {
        "livestream": DIR_LIVESTREAM / "package",
        "remote-service": dir_react_doc / "backend_remote" / "service",
    }


def portal_id_get():
    """the portal Livestream of the studio of the page: its id is kept in
    page-id.yaml of /livestream (productPage), written by the first page made."""
    held = (yaml.safe_load(PATH_PAGE_ID.read_text(encoding="utf-8")) or {}) if PATH_PAGE_ID.is_file() else {}
    studio_id = str((held.get("productPage") or {}).get("studioObjectId") or "")
    if not studio_id:
        raise SystemExit(f"{PATH_PAGE_ID} names no studio of the page Livestream (productPage): push the page first")
    return f"frontend:{studio_id}/{PORTAL_NAME}"


def page_make(dir_react_doc, dir_page):
    """the doc page made in dir_page by the page script of /livestream. it
    reads where the subsystem and the user pool are from the config_gen.yaml of
    their sub-projects."""
    page_script_run(
        dir_react_doc, DIR_LIVESTREAM / "script-page" / "product-page.mjs",
        ["--out", dir_page, "--package-dir", DIR_PACKAGE_LINK, "--react-doc", dir_react_doc],
    )


SPEC = ProductPage(
    script_name="product_livestream_make.py",
    page_name="Livestream",
    page_alias="livestream",
    page_note="the console of the livestream (the package of /livestream); pushed by react-doc remote push",
    workspace_name="Livestream workspace",
    workspace_note="the doc page Livestream, as the template and the product are made of it",
    template_name="Livestream studio",
    template_says="A studio of your own: channels to stream to from OBS or a browser, each on air only while you say so.",
    # the page keeps nothing of its own: every account that opens it has channels of its own at the backend service subsystem
    template_use={"audience": "account", "instanceCountMax": 1},
    deployment_name="Livestream",
    deployment_note="the part of the product Livestream; made by product_livestream_make.py",
    product_name="Livestream",
    product_says=PRODUCT_SAYS,
    role="product-livestream",
    policy=POLICY,
    gate_list=[
        {"key": "join", "title": "Join Livestream", "says": "Register with your email: your channels are kept for your account alone.", "intent": "signUp", "policy": POLICY, "isDefault": False},
        {"key": "signin", "title": "Livestream", "says": PRODUCT_SAYS, "intent": "signIn", "policy": POLICY, "isDefault": True},
    ],
    portal_name=PORTAL_NAME,
    package_link_dict=package_link_dict_get(),
    dir_package_link=DIR_PACKAGE_LINK,
    page_make=page_make,
    portal_id_get=portal_id_get,
)


if __name__ == "__main__":
    main(SPEC, "the console of the livestream as a doc page with versions, a template and a product of the deployed remote backend")
