# the two pages of the deployment service, each a doc page of react-doc made
# for the deployment:
#
#   the portal     script-page/page-create.mjs: the portal Deploy and the account of the
#                  person. built as one html file and served by a cloudfront distribution of
#                  its own from a private bucket, as the portal of every service
#                  (/aws_utils/site_util.py: PortalSite)
#   the way in     script-page/gate-create.mjs: what a visitor of a target that not everybody
#                  sees is sent to. built as a folder and put below _system/gate/ of the edge
#                  bucket: the edge answers it at {target}/__gate/ of every target
#
#   python3 ensure_frontend.py               both ensured and placed
#   python3 ensure_frontend.py --part gate   only the way in (portal: only the portal)
#   python3 ensure_frontend.py --delete      the site of the portal removed, and the page of the
#                                            way in taken out of the edge bucket
#
# run ensure_architect.py first: the pages name the api endpoint it wrote to
# config_gen.yaml, and the way in lies in the edge bucket it made.

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import bucket_objects_delete, denied_report, invalidation_create, step_try  # noqa: F401
from config_gen import CONFIG_KEY, aws_client_make, config_gen_load, config_gen_save, config_load, names_build, react_doc_dir_get

from aws_utils.site_util import CONFIG_GEN_KEY, PortalSite, folder_place, page_folder_build

import deploy_edge_path  # noqa: E402  the prefix of the way in, as the edge has it

GATE_CREATE_SCRIPT = "script-page/gate-create.mjs"
# the alias of the page in its links: the name of its folder
GATE_DIR_NAME = "gate-page"


def gate_place(config, names, dir_react_doc, gen):
    """the page of the way in made, built as a folder, and put below the
    prefix of the edge bucket the edge answers the way in from."""
    dir_generated = DIR_SELF / "generated"
    dir_generated.mkdir(exist_ok=True)
    dir_temp = Path(tempfile.mkdtemp(prefix="run-", dir=str(dir_generated)))
    try:
        dir_page = dir_temp / GATE_DIR_NAME
        print(f"making the page of the way in in {dir_page} ({GATE_CREATE_SCRIPT})...")
        subprocess.run(
            [
                "node", "--import", "tsx", "--import", "./src/lib/node-test-register.js",
                str(DIR_SELF / GATE_CREATE_SCRIPT), "--out", str(dir_page), "--react-doc", str(dir_react_doc),
            ],
            cwd=dir_react_doc / "main" / "frontend", check=True,
        )
        with tempfile.TemporaryDirectory(prefix="gate-build-") as dir_scratch:
            dir_out = Path(dir_scratch) / "out"
            page_folder_build(dir_react_doc, dir_page, dir_out)
            s3 = aws_client_make(config, "s3")
            is_ok, counts = step_try(
                f"the page of the way in put below {deploy_edge_path.PREFIX_GATE}/ of {names['bucket_edge']}",
                folder_place, s3, names["bucket_edge"], deploy_edge_path.PREFIX_GATE, dir_out,
            )
        if is_ok and (counts[0] or counts[1]):
            step_try(
                "the edges of cloudfront told that the way in changed",
                invalidation_create, aws_client_make(config, "cloudfront"), gen["edge_distribution_id"], [f"/{deploy_edge_path.PREFIX_GATE}/*"],
            )
    finally:
        shutil.rmtree(dir_temp, ignore_errors=True)


def gate_remove(config, names):
    s3 = aws_client_make(config, "s3")

    def remove():
        key_list = []
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=names["bucket_edge"], Prefix=f"{deploy_edge_path.PREFIX_GATE}/"):
            key_list += [one["Key"] for one in page.get("Contents", [])]
        for index in range(0, len(key_list), 1000):
            s3.delete_objects(Bucket=names["bucket_edge"], Delete={"Objects": [{"Key": key} for key in key_list[index:index + 1000]], "Quiet": True})
        print(f"the page of the way in removed from {names['bucket_edge']} ({len(key_list)} files)")

    step_try("remove the page of the way in from the edge bucket", remove)


def main():
    parser = argparse.ArgumentParser(description="ensure the portal site and the way in of the deployment service, or remove them")
    parser.add_argument("--part", choices=["portal", "gate"], help="only one of the two")
    parser.add_argument("--delete", action="store_true", help="remove the site of the portal and the page of the way in")
    args = parser.parse_args()
    config = config_load()
    names = names_build(config)
    dir_react_doc = react_doc_dir_get(config)
    site = PortalSite(
        DIR_SELF, config, names, config[CONFIG_KEY]["frontend"]["price_class"], dir_react_doc, config_gen_load, config_gen_save,
    )
    if args.delete:
        if args.part != "gate":
            site.delete()
        if args.part != "portal":
            gate_remove(config, names)
    else:
        gen = config_gen_load().get(CONFIG_KEY) or {}
        if not gen.get("api_endpoint") or not gen.get("edge_distribution_id"):
            raise SystemExit("config_gen.yaml has no api endpoint or no edge: run ensure_architect.py first")
        if args.part != "gate":
            site_gen = site.ensure()
            if site_gen is not None:
                config_gen = config_gen_load()
                config_gen[CONFIG_GEN_KEY] = site_gen
                config_gen_save(config_gen)
                site.page_place(site_gen)
                print(f"the portal: {site_gen['site_url']} (a new distribution is deployed by cloudfront in a few minutes)")
        if args.part != "portal":
            gate_place(config, names, dir_react_doc, gen)
            print(f"the way in: {gen['edge_url']}/{{key of a target}}/__gate/")
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
