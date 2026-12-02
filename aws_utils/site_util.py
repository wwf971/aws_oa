# the site of the portal of a service: a doc page of react-doc made for the
# deployment, built as one html file and served by a cloudfront distribution
# from a private bucket. written once for every service that hosts such a page
# (/_doc_page_code, /_doc_page_vault); the ensure_frontend.py of a sub-project
# only says which sub-project it is.
#
#   site = PortalSite(dir_sub, config, names, price_class, dir_react_doc, config_gen_load, config_gen_save)
#   site.main(is_ready, label)            the command line of ensure_frontend.py:
#     (no flag)   the site ensured and the page placed:
#                   site bucket -> origin access control -> distribution
#                   -> bucket policy (that distribution only)
#                   -> the page made ({dir_sub}/generated/run-*/site-page), built
#                      (react-doc build), put as index.html, the edges told
#     --delete    the site removed: the distribution (disabled, then deleted once
#                 cloudfront has it so: minutes), the origin access control, the bucket
#
# the page is made by script-page/page-create.mjs of the sub-project, into
# generated/ of the sub-project (ignored by git), from the config_gen.yaml of
# the backends, with the ids of its objects recorded in the sub-project's
# config_gen.yaml (site_page): the same page every time, and nothing of it is
# kept. it holds nothing secret (a pool id, a client id, urls): who may do what
# is decided by the service at every request, not by who can open the page.
#
# names (of names_build of the sub-project): bucket_site, site_oac,
# site_distribution. a new distribution takes a few minutes to be deployed by
# cloudfront; its domain is printed and saved to config_gen.yaml (site) at
# once. the distribution config is the one the asset service serves its site
# with (/_doc_page_asset/backend/share_cloudfront.py), used as it is.
#
# an aws call denied to the deploying iam user is recorded and listed at the
# end with the iam statements to attach (exit code 2); then run again.
#
# for scripts only, and not exported by the package (it reaches into
# /_doc_page_asset for the distribution config):
#
#   from aws_utils.site_util import PortalSite
#
# a page that is placed as a folder of files instead of one html file (the way
# in of the deployment service, at a prefix of its edge bucket) uses the two
# functions at the end: page_folder_build, folder_place.

import argparse
import gzip
import hashlib
import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

DIR_UTIL = Path(__file__).resolve().parent
_DIR_DOC_PAGE_ASSET_BACKEND = DIR_UTIL.parent / "_doc_page_asset" / "backend"
if str(_DIR_DOC_PAGE_ASSET_BACKEND) not in sys.path:
    sys.path.append(str(_DIR_DOC_PAGE_ASSET_BACKEND))

from share_cloudfront import distribution_config_build  # noqa: E402  /_doc_page_asset/backend/share_cloudfront.py

from aws_utils import (  # noqa: E402
    aws_client_make,
    bucket_delete,
    bucket_ensure,
    bucket_policy_ensure,
    delete_confirm,
    denied_report,
    distribution_ensure,
    distribution_find,
    distribution_list_delete,
    invalidation_create,
    oac_delete,
    oac_ensure,
    step_try,
)

CONFIG_GEN_KEY = "site"
KEY_INDEX = "index.html"
CONTENT_TYPE_HTML = "text/html; charset=utf-8"
# the page is asked again by the browser each time (it is one file)
CACHE_CONTROL_HTML = "no-cache"
# the alias of the page in its links: the name of its folder
PAGE_DIR_NAME = "site-page"
PAGE_CREATE_SCRIPT = "script-page/page-create.mjs"


def site_bucket_policy_build(bucket_name, distribution_arn):
    """cloudfront reads the site bucket for the site distribution only."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "CloudFrontReadSite",
                "Effect": "Allow",
                "Principal": {"Service": "cloudfront.amazonaws.com"},
                "Action": "s3:GetObject",
                "Resource": f"arn:aws:s3:::{bucket_name}/*",
                "Condition": {"StringEquals": {"AWS:SourceArn": distribution_arn}},
            }
        ],
    }


def bucket_tagged_ensure(s3, bucket_name, region, name_prefix):
    """a private bucket, tagged with the name prefix of its sub-project: the
    name of a bucket holds no '_', so the bucket of a test stack does not
    carry its prefix letter for letter, and the tag does."""
    bucket_ensure(s3, bucket_name, region)
    step_try(
        f"tag the bucket {bucket_name} with its name prefix (identification only, nothing depends on it)",
        s3.put_bucket_tagging, Bucket=bucket_name, Tagging={"TagSet": [{"Key": "name-prefix", "Value": name_prefix}]},
    )


def object_ensure(s3, bucket_name, key, data):
    """the object holds data, as html asked again each time. it is kept
    gzipped (Content-Encoding gzip): the page is one large file, and
    cloudfront compresses nothing above 10 MB itself. True when it was
    written (it was missing or differed)."""
    # mtime 0: the same page gives the same bytes, so an unchanged page is not uploaded again
    data_gzip = gzip.compress(data, 9, mtime=0)
    md5_local = hashlib.md5(data_gzip).hexdigest()
    try:
        head = s3.head_object(Bucket=bucket_name, Key=key)
        is_same = (
            head["ETag"].strip('"') == md5_local
            and head.get("ContentType") == CONTENT_TYPE_HTML
            and head.get("CacheControl") == CACHE_CONTROL_HTML
            and head.get("ContentEncoding") == "gzip"
        )
    except s3.exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
            raise
        is_same = False
    if is_same:
        print(f"  ok      : s3://{bucket_name}/{key} ({len(data)} bytes, {len(data_gzip)} gzipped)")
        return False
    s3.put_object(
        Bucket=bucket_name, Key=key, Body=data_gzip, ContentType=CONTENT_TYPE_HTML, CacheControl=CACHE_CONTROL_HTML,
        ContentEncoding="gzip",
    )
    print(f"  uploaded: s3://{bucket_name}/{key} ({len(data)} bytes, {len(data_gzip)} gzipped)")
    return True


class PortalSite:
    """dir_sub: the folder of the sub-project. names: bucket_site, site_oac,
    site_distribution. price_class: of the distribution. dir_react_doc: the
    react-doc checkout that makes and builds the page. config_gen_load,
    config_gen_save: of the sub-project."""

    def __init__(self, dir_sub, config, names, price_class, dir_react_doc, config_gen_load, config_gen_save):
        self.dir_sub = Path(dir_sub)
        self.config = config
        self.names = names
        self.price_class = price_class
        self.dir_react_doc = Path(dir_react_doc)
        self.config_gen_load = config_gen_load
        self.config_gen_save = config_gen_save

    # -------------------------------------------------------------- the page

    def page_create(self, dir_page):
        """the page written into dir_page (which must not hold a doc page
        yet). page-create.mjs runs from react-doc's main/frontend (where tsx
        is), as its header says."""
        subprocess.run(
            [
                "node", "--import", "tsx", "--import", "./src/lib/node-test-register.js",
                str(self.dir_sub / PAGE_CREATE_SCRIPT), "--out", str(dir_page), "--react-doc", str(self.dir_react_doc),
            ],
            cwd=self.dir_react_doc / "main" / "frontend", check=True,
        )

    @contextmanager
    def page_made(self):
        """the page made in a folder of its own under generated/ (a folder
        for each run, so a script never removes the page site-dev.mjs
        serves), removed when the block ends, also on an error."""
        dir_generated = self.dir_sub / "generated"
        dir_generated.mkdir(exist_ok=True)
        dir_temp = Path(tempfile.mkdtemp(prefix="run-", dir=str(dir_generated)))
        try:
            dir_page = dir_temp / PAGE_DIR_NAME
            print(f"making the doc page of the deployment in {dir_page} ({PAGE_CREATE_SCRIPT})...")
            self.page_create(dir_page)
            yield dir_page
        finally:
            shutil.rmtree(dir_temp, ignore_errors=True)

    def page_build(self, dir_page, dir_scratch):
        """the doc page of dir_page as one html file -> its bytes."""
        path_cli = self.dir_react_doc / "main" / "frontend" / "cli" / "doc-cli.js"
        if not path_cli.is_file():
            raise SystemExit(f"the cli of react-doc is not at {path_cli} (config frontend.react_doc_dir)")
        path_out = Path(dir_scratch) / "page.html"
        print(f"building {dir_page} (react-doc build)...")
        subprocess.run(["node", str(path_cli), "build", str(dir_page), "--out", str(path_out)], check=True)
        if not path_out.is_file():
            raise SystemExit(f"the build wrote no {path_out}")
        return path_out.read_bytes()

    # -------------------------------------------------------------- the site

    def ensure(self):
        """the bucket, the origin access control, the distribution and the
        bucket policy of the site. returns what config_gen.yaml keeps of it,
        or None when a call was denied on the way."""
        config, names = self.config, self.names
        region = config["aws"]["region_name"]
        s3 = aws_client_make(config, "s3")
        cloudfront = aws_client_make(config, "cloudfront")
        is_bucket_ok, _value = step_try(
            f"the site bucket {names['bucket_site']}", bucket_tagged_ensure, s3, names["bucket_site"], region, config["name_prefix"]
        )
        is_oac_ok, oac_id = step_try(f"the origin access control {names['site_oac']}", oac_ensure, cloudfront, names["site_oac"])
        if not (is_bucket_ok and is_oac_ok):
            return None

        def config_build(caller_reference):
            return distribution_config_build(
                names["site_distribution"], caller_reference, f"{names['bucket_site']}.s3.{region}.amazonaws.com", "", oac_id,
                self.price_class,
            )

        is_ok, site = step_try(
            f"the site distribution {names['site_distribution']}",
            distribution_ensure, cloudfront, names["site_distribution"], config_build, {"name-prefix": config["name_prefix"]},
        )
        if not is_ok:
            return None
        site_id, site_domain, site_arn, _status = site
        step_try(
            "the policy of the site bucket (the site distribution reads it)",
            bucket_policy_ensure, s3, names["bucket_site"], site_bucket_policy_build(names["bucket_site"], site_arn),
        )
        return {
            "bucket_site": names["bucket_site"],
            "site_distribution_id": site_id,
            "site_distribution_arn": site_arn,
            "site_domain": site_domain,
            "site_url": f"https://{site_domain}/",
        }

    def page_place(self, site):
        """the page of the deployment made, built and put as index.html of the site."""
        s3 = aws_client_make(self.config, "s3")
        cloudfront = aws_client_make(self.config, "cloudfront")
        with self.page_made() as dir_page, tempfile.TemporaryDirectory(prefix="site-build-") as dir_scratch:
            data = self.page_build(dir_page, dir_scratch)
        bucket_site = self.names["bucket_site"]
        is_ok, is_written = step_try(f"the page put as {KEY_INDEX} of {bucket_site}", object_ensure, s3, bucket_site, KEY_INDEX, data)
        if is_ok and is_written:
            step_try(
                "the edges of cloudfront told that the page changed",
                invalidation_create, cloudfront, site["site_distribution_id"], ["/", f"/{KEY_INDEX}"],
            )

    def delete(self):
        names = self.names
        delete_confirm(f"The site of the portal of {self.config['name_prefix']!r} will be deleted: its distribution, its bucket.")
        s3 = aws_client_make(self.config, "s3")
        cloudfront = aws_client_make(self.config, "cloudfront")

        def distribution_delete():
            summary = distribution_find(cloudfront, names["site_distribution"])
            if summary is None:
                print(f"no distribution with the comment {names['site_distribution']}")
                return
            print("the distribution is disabled, then deleted once cloudfront has it so (minutes)...")
            left_list = distribution_list_delete(cloudfront, [summary["Id"]])
            if left_list:
                raise SystemExit(f"the distribution {left_list[0]} is not deleted yet: run this again in a few minutes")

        step_try(f"delete the distribution {names['site_distribution']}", distribution_delete)
        step_try(f"delete the origin access control {names['site_oac']}", oac_delete, cloudfront, names["site_oac"])
        step_try(f"delete the bucket {names['bucket_site']} with its objects", bucket_delete, s3, names["bucket_site"])
        config_gen = self.config_gen_load()
        config_gen.pop(CONFIG_GEN_KEY, None)
        self.config_gen_save(config_gen)

    # ---------------------------------------------------------- command line

    def main(self, is_ready, text_not_ready):
        """is_ready(config_gen): whether the backend the page names is
        deployed (its api endpoint recorded); text_not_ready: what to say when not."""
        parser = argparse.ArgumentParser(description="ensure the site of the portal and place its page, or delete the site")
        parser.add_argument("--delete", action="store_true", help="delete the site (distribution, origin access control, bucket)")
        args = parser.parse_args()
        if args.delete:
            self.delete()
        else:
            if not is_ready(self.config_gen_load()):
                raise SystemExit(text_not_ready)
            site = self.ensure()
            if site is not None:
                config_gen = self.config_gen_load()
                config_gen[CONFIG_GEN_KEY] = site
                self.config_gen_save(config_gen)
                self.page_place(site)
                print(f"the portal: {site['site_url']} (a new distribution is deployed by cloudfront in a few minutes)")
        if denied_report():
            raise SystemExit(2)


# ------------------------------------------------- a page placed as a folder

CONTENT_TYPE_BY_EXT = {
    ".html": CONTENT_TYPE_HTML, ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml", ".woff2": "font/woff2",
    ".woff": "font/woff", ".ttf": "font/ttf", ".wasm": "application/wasm", ".map": "application/json",
}


def page_folder_build(dir_react_doc, dir_page, dir_out):
    """the doc page of dir_page built as a folder (index.html and what it
    loads beside it, by relative paths: it opens below any path)."""
    path_cli = Path(dir_react_doc) / "main" / "frontend" / "cli" / "doc-cli.js"
    if not path_cli.is_file():
        raise SystemExit(f"the cli of react-doc is not at {path_cli} (config frontend.react_doc_dir)")
    print(f"building {dir_page} as a folder (react-doc build)...")
    subprocess.run(["node", str(path_cli), "build", str(dir_page), "--out", str(dir_out), "--force"], check=True)
    if not (Path(dir_out) / KEY_INDEX).is_file():
        raise SystemExit(f"the build wrote no {KEY_INDEX} into {dir_out}")


def folder_place(s3, bucket_name, prefix, dir_from):
    """the files of a folder put below a prefix of a bucket, each with its
    type: one that is there with the same bytes is left, one the folder no
    longer has is removed. the html last, so a page never names a file that
    is not there yet. returns (written, removed)."""
    prefix = prefix.strip("/") + "/"
    key_existing = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket_name, Prefix=prefix):
        for one in page.get("Contents", []):
            key_existing[one["Key"]] = one["ETag"].strip('"')
    path_list = []
    for dir_path, _dir_name_list, file_name_list in os.walk(dir_from):
        path_list += [os.path.join(dir_path, name) for name in file_name_list]
    path_list.sort(key=lambda path: (path.endswith(".html"), path))
    key_kept_set, written_count = set(), 0
    for path in path_list:
        key = prefix + os.path.relpath(path, dir_from).replace(os.sep, "/")
        key_kept_set.add(key)
        with open(path, "rb") as f:
            data = f.read()
        if key_existing.get(key) == hashlib.md5(data).hexdigest():
            continue
        ext = os.path.splitext(path)[1].lower()
        params = {"ContentType": CONTENT_TYPE_BY_EXT.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"}
        if ext == ".html":
            params["CacheControl"] = CACHE_CONTROL_HTML
        s3.put_object(Bucket=bucket_name, Key=key, Body=data, **params)
        written_count += 1
    key_gone_list = [key for key in key_existing if key not in key_kept_set]
    for index in range(0, len(key_gone_list), 1000):
        s3.delete_objects(Bucket=bucket_name, Delete={"Objects": [{"Key": key} for key in key_gone_list[index:index + 1000]], "Quiet": True})
    print(f"  s3://{bucket_name}/{prefix}: {len(path_list)} files, {written_count} written, {len(key_gone_list)} removed")
    return written_count, len(key_gone_list)
