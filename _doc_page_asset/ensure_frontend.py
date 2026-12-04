# place the pages of the doc page asset service in their buckets:
#
#   the share page   the page every share serves as its index.html: the doc
#                    page share-page/ of the package, built as one html
#                    file, kept as template/index.html of the share bucket.
#                    share/publish copies it into each share it publishes, so a
#                    new one reaches the shares published from then on; a share
#                    already published keeps the copy it got, unless
#                    --refresh-shares copies it into every share still served
#                    (ready or deploying) and invalidates its distribution
#   the site         one doc page built as one html file, index.html of the
#                    site bucket, served by the site distribution (then an
#                    invalidation, so the edges fetch it again)
#   the link page    the page every public link of a canvas opens
#                    (link-contract.md of the package): the doc page
#                    script-page/link-page.mjs of the package makes (its drive
#                    reached through the visitor door of the share service, with
#                    the ids of config_gen.yaml link_page, handed over by
#                    page_backend.py),
#                    built as one html file, link-page/index.html of the share
#                    bucket, served by the link distribution (then an
#                    invalidation of everything)
#
# the package is react-doc-apps/file-transfer (config share.frontend.package_dir:
# @react-doc-apps/file-transfer/doc/README.md#the-backend). a doc page is built by
# the cli of react-doc (config share.frontend.react_doc_dir):
#   node {react_doc_dir}/main/frontend/cli/doc-cli.js build {doc page dir} --out {scratch}/page.html
# into a scratch folder outside this repository, removed afterwards.
#
# an object is written only when it changed (the md5 of the file against the
# etag of the object), with its type and cache-control.
#
# the buckets and the site distribution are made by ensure_architect.py: run it first.
#
#   python3 ensure_frontend.py                          build share-page/ -> template/index.html
#   python3 ensure_frontend.py --template-file x.html   place x.html as the share page instead
#   python3 ensure_frontend.py --refresh-shares         also into the shares already published
#   python3 ensure_frontend.py --site                   the doc page of the deployment -> the site (only the site):
#                                                       made in generated/run-* of the package (site_page.py), built, removed
#   python3 ensure_frontend.py --site <doc page dir>    another doc page folder -> the site
#   python3 ensure_frontend.py --site-file x.html       place x.html as the site's index.html
#   python3 ensure_frontend.py --link-page              the link page (only it): made in generated/run-*, built, placed, removed
#   python3 ensure_frontend.py --link-page-file x.html  place x.html as the link page instead

import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import denied_report, invalidation_create, step_try
from config_gen import aws_client_make, config_gen_load, config_load, names_build, package_dir_get, react_doc_dir_get, CONFIG_GEN_KEY
from page_backend import page_backend_write
from site_page import site_page_made

KEY_TEMPLATE = "template/index.html"
# the records of the shares (one json per share, record/{userId}/{shareId}.json) and
# their files (share/{shareId}/…): doc_page_asset_impl.md#the-bucket
PREFIX_RECORD = "record/"
STATE_SERVED_LIST = ("ready", "deploying")
KEY_SITE_INDEX = "index.html"
# the link page: the origin path of the link distribution is /link-page (ensure_architect.py LINK_PAGE_PREFIX)
KEY_LINK_PAGE = "link-page/index.html"
DIR_GENERATED = DIR_SELF / "generated"
# a folder of packages where the script making the page and the build find the package by its
# name (file-transfer): a link of that name to it, so they see no other folder beside it
DIR_PACKAGE_LINK = DIR_GENERATED / "package-link"
PACKAGE_NAME = "file-transfer"
LINK_PAGE_DIR_NAME = "link-page"

CONTENT_TYPE_HTML = "text/html; charset=utf-8"
# a page is asked again by the browser each time (it is one small file)
CACHE_CONTROL_HTML = "no-cache"


def doc_page_build(config, dir_page, dir_scratch, package_dir=None):
    """the doc page of dir_page as one html file -> its bytes. package_dir: a
    folder where the packages the page names by name are found."""
    dir_page = Path(dir_page).resolve()
    if not dir_page.is_dir():
        raise SystemExit(f"not a folder: {dir_page}")
    path_cli = react_doc_dir_get(config) / "main" / "frontend" / "cli" / "doc-cli.js"
    if not path_cli.is_file():
        raise SystemExit(f"the cli of react-doc is not at {path_cli} (config share.frontend.react_doc_dir)")
    path_out = Path(dir_scratch) / "page.html"
    print(f"building {dir_page} (react-doc build)...")
    subprocess.run(
        ["node", str(path_cli), "build", str(dir_page), "--out", str(path_out)] + (["--package-dir", str(package_dir)] if package_dir else []),
        check=True,
    )
    if not path_out.is_file():
        raise SystemExit(f"the build wrote no {path_out}")
    return path_out.read_bytes()


def file_read(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise SystemExit(f"not a file: {path}")
    return path.read_bytes()


def object_ensure(s3, bucket_name, key, data, content_type=CONTENT_TYPE_HTML, cache_control=CACHE_CONTROL_HTML, is_gzipped=False):
    """the object holds data, with that type and cache-control. True when it
    was written (it was missing or differed). is_gzipped: kept compressed
    (Content-Encoding gzip), for a page too large for cloudfront to compress
    by itself (it compresses up to 10 MB): every browser takes it so. the
    same bytes compress to the same bytes (no time in the gzip header), so a
    page that did not change is not written again."""
    size_plain = len(data)
    if is_gzipped:
        data = gzip.compress(data, compresslevel=9, mtime=0)
    md5_local = hashlib.md5(data).hexdigest()
    try:
        head = s3.head_object(Bucket=bucket_name, Key=key)
        is_same = (
            head["ETag"].strip('"') == md5_local
            and head.get("ContentType") == content_type
            and head.get("CacheControl") == cache_control
            and (head.get("ContentEncoding") == "gzip") == is_gzipped
        )
    except s3.exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
            raise
        is_same = False
    if is_same:
        print(f"  ok      : s3://{bucket_name}/{key} ({len(data)} bytes)")
        return False
    s3.put_object(Bucket=bucket_name, Key=key, Body=data, ContentType=content_type, CacheControl=cache_control, **({"ContentEncoding": "gzip"} if is_gzipped else {}))
    print(f"  uploaded: s3://{bucket_name}/{key} ({len(data)} bytes{f', {size_plain} before gzip' if is_gzipped else ''})")
    return True


def template_place(config, s3, names, data):
    print(f"the share page -> {KEY_TEMPLATE} of {names['bucket_share']}")
    object_ensure(s3, names["bucket_share"], KEY_TEMPLATE, data)
    print("  shares published from now on serve it; a published share keeps its copy (--refresh-shares replaces it)")


def share_record_list(s3, bucket_name):
    """every record of a share in the share bucket, of every account."""
    record_list = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket_name, Prefix=PREFIX_RECORD):
        for one in page.get("Contents", []):
            if not one["Key"].endswith(".json"):
                continue
            body = s3.get_object(Bucket=bucket_name, Key=one["Key"])["Body"].read()
            record_list.append(json.loads(body))
    return record_list


def shares_refresh(config, s3, names, data):
    """the share page placed into every share still served, its distribution
    invalidated where the page changed."""
    bucket_name = names["bucket_share"]
    record_list = [record for record in share_record_list(s3, bucket_name) if record.get("state") in STATE_SERVED_LIST]
    print(f"the share page -> {len(record_list)} published share(s)")
    cloudfront = aws_client_make(config, "cloudfront")
    for record in record_list:
        share_id = record["shareId"]
        is_changed = object_ensure(s3, bucket_name, f"share/{share_id}/index.html", data)
        distribution_id = record.get("distributionId")
        if is_changed and distribution_id:
            step_try(
                f"the invalidation of the share {share_id}",
                invalidation_create, cloudfront, distribution_id, ["/", "/index.html"],
            )


def site_place(config, s3, names, data):
    print(f"the site -> {KEY_SITE_INDEX} of {names['bucket_site']}")
    is_changed = object_ensure(s3, names["bucket_site"], KEY_SITE_INDEX, data)
    share_gen = config_gen_load().get(CONFIG_GEN_KEY) or {}
    distribution_id = share_gen.get("site_distribution_id")
    if not distribution_id:
        print("  the site distribution is not in config_gen.yaml: run ensure_architect.py to serve the site")
        return
    if is_changed:
        step_try(
            "the invalidation of the site (the edges keep the old page until it expires)",
            invalidation_create, aws_client_make(config, "cloudfront"), distribution_id, ["/", f"/{KEY_SITE_INDEX}"],
        )
    else:
        print("  nothing changed, no invalidation needed")
    print(f"site url: {share_gen.get('site_url')}")


def package_link_ensure(config):
    """generated/package-link/file-transfer -> the folder of the package."""
    DIR_PACKAGE_LINK.mkdir(parents=True, exist_ok=True)
    link = DIR_PACKAGE_LINK / PACKAGE_NAME
    target = os.path.relpath(package_dir_get(config), DIR_PACKAGE_LINK)
    if link.is_symlink() and os.readlink(link) == target:
        return DIR_PACKAGE_LINK
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(target)
    return DIR_PACKAGE_LINK


def link_page_build(config, dir_scratch):
    """the link page made by script-page/link-page.mjs of the package in a
    folder of its own under generated/ (removed after), then built as one html
    file -> its bytes. the script runs from react-doc's main/frontend (where tsx
    is), as transfer-page.mjs does, and reads the ids of the page's objects and
    the url of the visitor door from the backend written beside it
    (page_backend.py: link_page and share of config_gen.yaml)."""
    path_link_page_create = package_dir_get(config) / "script-page" / "link-page.mjs"
    if not path_link_page_create.is_file():
        raise SystemExit(f"the script making the link page is not there: {path_link_page_create}")
    dir_react_doc = react_doc_dir_get(config)
    dir_package_search = package_link_ensure(config)
    DIR_GENERATED.mkdir(exist_ok=True)
    dir_temp = Path(tempfile.mkdtemp(prefix="run-", dir=str(DIR_GENERATED)))
    try:
        path_backend = page_backend_write(dir_temp / "backend.yaml")
        dir_page = dir_temp / LINK_PAGE_DIR_NAME
        print(f"making the link page in {dir_page} (script-page/link-page.mjs of the package)...")
        subprocess.run(
            [
                "node", "--import", "tsx", "--import", "./src/lib/node-test-register.js", str(path_link_page_create),
                "--out", str(dir_page), "--package-dir", str(dir_package_search), "--backend", str(path_backend), "--react-doc", str(dir_react_doc),
            ],
            cwd=dir_react_doc / "main" / "frontend", check=True,
        )
        return doc_page_build(config, dir_page, dir_scratch, dir_package_search)
    finally:
        shutil.rmtree(dir_temp, ignore_errors=True)


def link_page_place(config, s3, names, data):
    print(f"the link page -> {KEY_LINK_PAGE} of {names['bucket_share']}")
    # one html file of some 24 MB: kept gzipped (about a quarter), since cloudfront compresses none that large
    is_changed = object_ensure(s3, names["bucket_share"], KEY_LINK_PAGE, data, is_gzipped=True)
    share_gen = config_gen_load().get(CONFIG_GEN_KEY) or {}
    distribution_id = share_gen.get("link_distribution_id")
    if not distribution_id:
        print("  the link distribution is not in config_gen.yaml: run ensure_architect.py to serve the link page")
        return
    if is_changed:
        step_try(
            "the invalidation of the link page (the edges keep the old page until it expires)",
            invalidation_create, aws_client_make(config, "cloudfront"), distribution_id, ["/*"],
        )
    else:
        print("  nothing changed, no invalidation needed")
    print(f"link page url: {share_gen.get('link_url')}?link={{token}}")


def args_parse():
    parser = argparse.ArgumentParser(description="place the share page and the site of the doc page asset service")
    parser.add_argument("--template-file", help="an html file to place as the share page, instead of building share-page/ of the package")
    parser.add_argument("--site", nargs="?", const="", help="build the doc page of the deployment (made for it, removed after) and place it as the site; with a folder, that doc page instead")
    parser.add_argument("--site-file", help="an html file to place as the site, instead of building one")
    parser.add_argument("--refresh-shares", action="store_true", help="also place the share page into the shares already published")
    parser.add_argument("--link-page", action="store_true", help="make the link page (script-page/link-page.mjs of the package), build it and place it")
    parser.add_argument("--link-page-file", help="an html file to place as the link page, instead of building one")
    args = parser.parse_args()
    if args.site is not None and args.site_file:
        parser.error("--site and --site-file name the same page: give one")
    if args.link_page and args.link_page_file:
        parser.error("--link-page and --link-page-file name the same page: give one")
    return args


def main():
    args = args_parse()
    config = config_load()
    names = names_build(config)
    s3 = aws_client_make(config, "s3")
    is_site = args.site is not None or bool(args.site_file)
    is_link_page = args.link_page or bool(args.link_page_file)
    is_template = args.template_file is not None or not (is_site or is_link_page)
    dir_scratch = tempfile.mkdtemp(prefix="asset-share-build-")
    try:
        if is_template:
            data = file_read(args.template_file) if args.template_file else doc_page_build(config, package_dir_get(config) / "share-page", dir_scratch)
            step_try("place the share page", template_place, config, s3, names, data)
            if args.refresh_shares:
                step_try("place the share page into the published shares", shares_refresh, config, s3, names, data)
        if is_site:
            if args.site_file:
                data = file_read(args.site_file)
            elif args.site:
                data = doc_page_build(config, args.site, dir_scratch)
            else:
                with site_page_made(config) as dir_page:
                    data = doc_page_build(config, dir_page, dir_scratch)
            step_try("place the site", site_place, config, s3, names, data)
        if is_link_page:
            data = file_read(args.link_page_file) if args.link_page_file else link_page_build(config, dir_scratch)
            step_try("place the link page", link_page_place, config, s3, names, data)
    finally:
        shutil.rmtree(dir_scratch, ignore_errors=True)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
