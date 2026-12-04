# the one form of a cloudfront distribution serving a private bucket of a
# sub-project: a temporary page of the share service (made by its lambda), the
# site of a doc page (site_util.py: every sub-project hosting a built page), the
# edge of the deployment service. what it is:
# /_doc_page_asset/doc_page_asset_impl.md#the-life-of-a-distribution.
#
# this module must stay standalone (stdlib only, no imports from the rest of
# aws_utils), because lambda backends do not have the aws_utils package: the
# ensure scripts zip THIS FILE into the deployment zip at the top level
# (lambda_zip_build(..., [PATH_DISTRIBUTION_CONFIG_UTIL])), and the backend code
# imports it as a top level module:
#
#   from distribution_config_util import distribution_config_build

from pathlib import Path

# aws managed policies (the same ids in every account)
CACHE_POLICY_CACHING_OPTIMIZED = "658327ea-f89d-4fab-a63d-7e88639e58f6"
RESPONSE_HEADERS_POLICY_SECURITY_HEADERS = "67f7725c-6f97-4210-82d7-5512b31e9d03"

ORIGIN_ID = "bucket"

# for lambda_zip_build path_list_extra of sub-projects whose backend makes distributions
PATH_DISTRIBUTION_CONFIG_UTIL = Path(__file__).resolve()


def distribution_config_build(comment, caller_reference, origin_domain, origin_path, oac_id, price_class):
    """one origin, the private bucket read through the origin access control
    (origin_path: the folder of the bucket served, '' for its root); GET and
    HEAD only; CachingOptimized; http redirected to https; the managed
    SecurityHeadersPolicy (X-Content-Type-Options: nosniff and the other
    security headers); index.html at /."""
    return {
        "CallerReference": caller_reference,
        "Comment": comment,
        "Enabled": True,
        "DefaultRootObject": "index.html",
        "PriceClass": price_class,
        "HttpVersion": "http2and3",
        "IsIPV6Enabled": True,
        "Origins": {
            "Quantity": 1,
            "Items": [
                {
                    "Id": ORIGIN_ID,
                    "DomainName": origin_domain,
                    "OriginPath": origin_path,
                    "OriginAccessControlId": oac_id,
                    "S3OriginConfig": {"OriginAccessIdentity": ""},
                    "CustomHeaders": {"Quantity": 0},
                }
            ],
        },
        "DefaultCacheBehavior": {
            "TargetOriginId": ORIGIN_ID,
            "ViewerProtocolPolicy": "redirect-to-https",
            "AllowedMethods": {
                "Quantity": 2,
                "Items": ["GET", "HEAD"],
                "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]},
            },
            "CachePolicyId": CACHE_POLICY_CACHING_OPTIMIZED,
            "ResponseHeadersPolicyId": RESPONSE_HEADERS_POLICY_SECURITY_HEADERS,
            "Compress": True,
        },
    }
