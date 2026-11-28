# the site of the portal: the doc page of the deployment (script-page/page-create.mjs: the portal
# Code of the service and the account of the person), built as one html file and served by a
# cloudfront distribution from a private bucket.
#
#   python3 ensure_frontend.py            the site ensured and the page placed:
#                                           site bucket -> origin access control -> distribution
#                                           -> bucket policy (that distribution only)
#                                           -> the page made (generated/run-*/site-page), built
#                                              (react-doc build), put as index.html, the edges told
#   python3 ensure_frontend.py --delete   the site removed: the distribution (disabled, then
#                                         deleted once cloudfront has it so: minutes), the origin
#                                         access control, the bucket
#
# run ensure_architect.py first: the page names the api endpoint it wrote to config_gen.yaml. the
# page holds nothing secret (a pool id, a client id, urls): who may do what is decided by the
# service at every request, not by who can open the page.
#
# a new distribution takes a few minutes to be deployed by cloudfront; its domain is printed and
# saved to config_gen.yaml (site) at once. the distribution config is the one the asset service
# serves its site with (/_1_asset_service/backend/share_cloudfront.py), used as it is.
#
# an aws call denied to the deploying iam user is recorded and listed at the end with the iam
# statements to attach (exit code 2); then run again.

import argparse
import gzip
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF.parent / "_1_asset_service" / "backend"))

from aws_utils import (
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
from config_gen import aws_client_make, config_gen_load, config_gen_save, config_load, names_build, react_doc_dir_get
from share_cloudfront import distribution_config_build  # /_1_asset_service/backend/share_cloudfront.py
from site_page import site_page_made

CONFIG_GEN_KEY = "site"
KEY_INDEX = "index.html"
CONTENT_TYPE_HTML = "text/html; charset=utf-8"
# the page is asked again by the browser each time (it is one file)
CACHE_CONTROL_HTML = "no-cache"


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


def site_bucket_ensure(s3, bucket_name, region, name_prefix):
    bucket_ensure(s3, bucket_name, region)
    step_try(
        f"tag the bucket {bucket_name} with its name prefix (identification only, nothing depends on it)",
        s3.put_bucket_tagging, Bucket=bucket_name, Tagging={"TagSet": [{"Key": "name-prefix", "Value": name_prefix}]},
    )


def site_ensure(config, names):
    """the bucket, the origin access control, the distribution and the bucket
    policy of the site. returns what config_gen.yaml keeps of it, or None
    when a call was denied on the way."""
    region = config["aws"]["region_name"]
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")
    is_bucket_ok, _value = step_try(
        f"the site bucket {names['bucket_site']}", site_bucket_ensure, s3, names["bucket_site"], region, config["name_prefix"]
    )
    is_oac_ok, oac_id = step_try(f"the origin access control {names['site_oac']}", oac_ensure, cloudfront, names["site_oac"])
    if not (is_bucket_ok and is_oac_ok):
        return None

    def config_build(caller_reference):
        return distribution_config_build(
            names["site_distribution"], caller_reference, f"{names['bucket_site']}.s3.{region}.amazonaws.com", "", oac_id,
            config["remote_code"]["frontend"]["price_class"],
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


def doc_page_build(config, dir_page, dir_scratch):
    """the doc page of dir_page as one html file -> its bytes."""
    path_cli = react_doc_dir_get(config) / "main" / "frontend" / "cli" / "doc-cli.js"
    if not path_cli.is_file():
        raise SystemExit(f"the cli of react-doc is not at {path_cli} (config remote_code.frontend.react_doc_dir)")
    path_out = Path(dir_scratch) / "page.html"
    print(f"building {dir_page} (react-doc build)...")
    subprocess.run(["node", str(path_cli), "build", str(dir_page), "--out", str(path_out)], check=True)
    if not path_out.is_file():
        raise SystemExit(f"the build wrote no {path_out}")
    return path_out.read_bytes()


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


def page_place(config, names, site):
    """the page of the deployment made, built and put as index.html of the site."""
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")
    with site_page_made(config) as dir_page, tempfile.TemporaryDirectory(prefix="remote-code-build-") as dir_scratch:
        data = doc_page_build(config, dir_page, dir_scratch)
    is_ok, is_written = step_try(f"the page put as {KEY_INDEX} of {names['bucket_site']}", object_ensure, s3, names["bucket_site"], KEY_INDEX, data)
    if is_ok and is_written:
        step_try(
            "the edges of cloudfront told that the page changed",
            invalidation_create, cloudfront, site["site_distribution_id"], ["/", f"/{KEY_INDEX}"],
        )


def site_delete(config, names):
    delete_confirm(f"The site of the portal of {config['name_prefix']!r} will be deleted: its distribution, its bucket.")
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")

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
    config_gen = config_gen_load()
    config_gen.pop(CONFIG_GEN_KEY, None)
    config_gen_save(config_gen)


def main():
    parser = argparse.ArgumentParser(description="ensure the site of the portal and place its page, or delete the site")
    parser.add_argument("--delete", action="store_true", help="delete the site (distribution, origin access control, bucket)")
    args = parser.parse_args()
    config = config_load()
    names = names_build(config)
    if args.delete:
        site_delete(config, names)
    else:
        if not (config_gen_load().get("remote_code") or {}).get("api_endpoint"):
            raise SystemExit("config_gen.yaml has no api endpoint: run ensure_architect.py first")
        site = site_ensure(config, names)
        if site is not None:
            config_gen = config_gen_load()
            config_gen[CONFIG_GEN_KEY] = site
            config_gen_save(config_gen)
            page_place(config, names, site)
            print(f"the portal: {site['site_url']} (a new distribution is deployed by cloudfront in a few minutes)")
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
