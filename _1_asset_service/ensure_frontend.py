# place the pages of the asset service in their buckets:
#
#   the share page   the page every share serves as its index.html: the doc
#                    page share-page/ of this sub-project, built as one html
#                    file, kept as template/index.html of the share bucket.
#                    share/publish copies it into each share it publishes, so a
#                    new one reaches the shares published from then on; a share
#                    already published keeps the copy it got, unless
#                    --refresh-shares copies it into every share still served
#                    (ready or deploying) and invalidates its distribution
#   the site         one doc page built as one html file, index.html of the
#                    site bucket, served by the site distribution (then an
#                    invalidation, so the edges fetch it again)
#
# a doc page is built by the cli of react-doc (config share.frontend.react_doc_dir):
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
#                                                       made in a temporary folder (site_page.py), built, removed
#   python3 ensure_frontend.py --site <doc page dir>    another doc page folder -> the site
#   python3 ensure_frontend.py --site-file x.html       place x.html as the site's index.html

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import denied_report, invalidation_create, step_try
from config_gen import aws_client_make, config_gen_load, config_load, names_build, react_doc_dir_get, CONFIG_GEN_KEY
from site_page import site_page_made

DIR_SHARE_PAGE = DIR_SELF / "share-page"
KEY_TEMPLATE = "template/index.html"
# the records of the shares (one json per share, record/{userId}/{shareId}.json) and
# their files (share/{shareId}/…): asset_service_impl.md#the-bucket
PREFIX_RECORD = "record/"
STATE_SERVED_LIST = ("ready", "deploying")
KEY_SITE_INDEX = "index.html"

CONTENT_TYPE_HTML = "text/html; charset=utf-8"
# a page is asked again by the browser each time (it is one small file)
CACHE_CONTROL_HTML = "no-cache"


def doc_page_build(config, dir_page, dir_scratch):
    """the doc page of dir_page as one html file -> its bytes."""
    dir_page = Path(dir_page).resolve()
    if not dir_page.is_dir():
        raise SystemExit(f"not a folder: {dir_page}")
    path_cli = react_doc_dir_get(config) / "main" / "frontend" / "cli" / "doc-cli.js"
    if not path_cli.is_file():
        raise SystemExit(f"the cli of react-doc is not at {path_cli} (config share.frontend.react_doc_dir)")
    path_out = Path(dir_scratch) / "page.html"
    print(f"building {dir_page} (react-doc build)...")
    subprocess.run(["node", str(path_cli), "build", str(dir_page), "--out", str(path_out)], check=True)
    if not path_out.is_file():
        raise SystemExit(f"the build wrote no {path_out}")
    return path_out.read_bytes()


def file_read(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise SystemExit(f"not a file: {path}")
    return path.read_bytes()


def object_ensure(s3, bucket_name, key, data, content_type=CONTENT_TYPE_HTML, cache_control=CACHE_CONTROL_HTML):
    """the object holds data, with that type and cache-control. True when it
    was written (it was missing or differed)."""
    md5_local = hashlib.md5(data).hexdigest()
    try:
        head = s3.head_object(Bucket=bucket_name, Key=key)
        is_same = (
            head["ETag"].strip('"') == md5_local
            and head.get("ContentType") == content_type
            and head.get("CacheControl") == cache_control
        )
    except s3.exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
            raise
        is_same = False
    if is_same:
        print(f"  ok      : s3://{bucket_name}/{key} ({len(data)} bytes)")
        return False
    s3.put_object(Bucket=bucket_name, Key=key, Body=data, ContentType=content_type, CacheControl=cache_control)
    print(f"  uploaded: s3://{bucket_name}/{key} ({len(data)} bytes)")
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


def args_parse():
    parser = argparse.ArgumentParser(description="place the share page and the site of the asset service")
    parser.add_argument("--template-file", help="an html file to place as the share page, instead of building share-page/")
    parser.add_argument("--site", nargs="?", const="", help="build the doc page of the deployment (made for it, removed after) and place it as the site; with a folder, that doc page instead")
    parser.add_argument("--site-file", help="an html file to place as the site, instead of building one")
    parser.add_argument("--refresh-shares", action="store_true", help="also place the share page into the shares already published")
    args = parser.parse_args()
    if args.site is not None and args.site_file:
        parser.error("--site and --site-file name the same page: give one")
    return args


def main():
    args = args_parse()
    config = config_load()
    names = names_build(config)
    s3 = aws_client_make(config, "s3")
    is_site = args.site is not None or bool(args.site_file)
    is_template = args.template_file is not None or not is_site
    dir_scratch = tempfile.mkdtemp(prefix="asset-share-build-")
    try:
        if is_template:
            data = file_read(args.template_file) if args.template_file else doc_page_build(config, DIR_SHARE_PAGE, dir_scratch)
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
    finally:
        shutil.rmtree(dir_scratch, ignore_errors=True)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
