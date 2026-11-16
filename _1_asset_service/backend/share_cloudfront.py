# the distributions of the share service in cloudfront: a thin layer that
# knows nothing of shares or accounts. share_service.py talks to cloudfront
# through these few calls only, so the same service runs against an in-memory
# cloudfront in the local test (../test_memory.py has the same calls). an
# error of aws reaches the service as CloudFrontError with the code aws gave.
#
# distribution_config_build() is the one form of a distribution of this
# sub-project: the lambda makes the one of a share with it, ensure_architect.py
# the one of the site. what it is: ../asset_service_impl.md#the-life-of-a-distribution.

from botocore.exceptions import ClientError

# aws managed policies (the same ids in every account)
CACHE_POLICY_CACHING_OPTIMIZED = "658327ea-f89d-4fab-a63d-7e88639e58f6"
RESPONSE_HEADERS_POLICY_SECURITY_HEADERS = "67f7725c-6f97-4210-82d7-5512b31e9d03"

ORIGIN_ID = "bucket"
STATUS_DEPLOYED = "Deployed"

CODE_NO_SUCH_DISTRIBUTION = "NoSuchDistribution"


class CloudFrontError(Exception):
    """an aws error of a call to cloudfront: code is the code aws gave
    (NoSuchDistribution, PreconditionFailed, AccessDenied, ...)."""

    def __init__(self, code, message=""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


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


class CloudFront:
    """client: a boto3 cloudfront client. no call here waits for cloudfront
    to deploy anything: a lambda has 29 seconds, a deployment takes minutes."""

    def __init__(self, client):
        self.client = client

    def call(self, name, **kwargs):
        try:
            return getattr(self.client, name)(**kwargs)
        except ClientError as error:
            info = error.response.get("Error", {})
            print(f"cloudfront {name} failed: {info.get('Code')}: {info.get('Message')}")
            raise CloudFrontError(info.get("Code") or "Error", info.get("Message") or "")

    def create(self, distribution_config, tag_dict):
        """a new distribution with these tags -> { distributionId, domain, arn }.
        a second call with the same CallerReference and config answers the
        same distribution."""
        distribution = self.call(
            "create_distribution_with_tags",
            DistributionConfigWithTags={
                "DistributionConfig": distribution_config,
                "Tags": {"Items": [{"Key": key, "Value": value} for key, value in tag_dict.items()]},
            },
        )["Distribution"]
        return {"distributionId": distribution["Id"], "domain": distribution["DomainName"], "arn": distribution["ARN"]}

    def get(self, distribution_id):
        """-> { status: InProgress | Deployed, isEnabled, etag }."""
        answer = self.call("get_distribution", Id=distribution_id)
        distribution = answer["Distribution"]
        return {
            "status": distribution["Status"],
            "isEnabled": distribution["DistributionConfig"]["Enabled"],
            "etag": answer["ETag"],
        }

    def disable(self, distribution_id):
        """the distribution turned off; nothing when it is off already."""
        fetched = self.call("get_distribution_config", Id=distribution_id)
        config = fetched["DistributionConfig"]
        if not config["Enabled"]:
            return
        config["Enabled"] = False
        self.call("update_distribution", Id=distribution_id, IfMatch=fetched["ETag"], DistributionConfig=config)

    def delete(self, distribution_id, etag):
        """cloudfront refuses a distribution that is on or not deployed yet
        (DistributionNotDisabled), or changed since etag (PreconditionFailed)."""
        self.call("delete_distribution", Id=distribution_id, IfMatch=etag)

    def invalidate(self, distribution_id, path_list, caller_reference):
        self.call(
            "create_invalidation",
            DistributionId=distribution_id,
            InvalidationBatch={
                "Paths": {"Quantity": len(path_list), "Items": list(path_list)},
                "CallerReference": caller_reference,
            },
        )
