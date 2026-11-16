# cloudfront for the scripts of the sub-projects: origin access controls and
# distributions, ensure / delete. (a lambda that makes distributions has its
# own thin layer: it cannot import this package.)
#
# a distribution has no name of its own: a sub-project finds it by its
# comment, which it makes {prefix}--{name} like any other name
# (/doc/aws_oa.md#sub-project-namespace), and tags it name-prefix.
#
#   oac_ensure / oac_find / oac_delete        an origin access control (s3, sign always, sigv4) by name
#   distribution_ensure                       create if missing (with tags), else update what the caller
#                                             manages and differs; never recreated
#   distribution_managed_get                  the fields a caller manages, read from a whole config
#   distribution_list_by_comment              the summaries whose comment passes a test
#   distribution_list_delete                  disable, wait until cloudfront has deployed that, delete
#                                             (minutes: only for scripts)
#   invalidation_create                       an invalidation of a few paths

import copy
import time
import uuid
from datetime import datetime, timezone

from aws_utils.config_util import dict_update_deep

OAC_CONFIG_S3 = {
    "OriginAccessControlOriginType": "s3",
    "SigningBehavior": "always",
    "SigningProtocol": "sigv4",
}

# how long distribution_list_delete waits for cloudfront to deploy a disabled
# distribution before it gives up (it usually takes 2 to 15 minutes), and how
# often it asks
DISTRIBUTION_DELETE_WAIT_SEC = 1800
DISTRIBUTION_POLL_SEC = 20


# -------------------------------------------------------- origin access control


def oac_find(cloudfront, oac_name):
    """the summary of the origin access control of that name, or None."""
    params = {}
    while True:
        page = cloudfront.list_origin_access_controls(**params)["OriginAccessControlList"]
        for item in page.get("Items") or []:
            if item["Name"] == oac_name:
                return item
        if not page.get("IsTruncated") or not page.get("NextMarker"):
            return None
        params["Marker"] = page["NextMarker"]


def oac_ensure(cloudfront, oac_name):
    """an origin access control for s3 origins that signs every request
    (sigv4). returns its id."""
    item = oac_find(cloudfront, oac_name)
    config_desired = dict(OAC_CONFIG_S3, Name=oac_name)
    if item is None:
        oac_id = cloudfront.create_origin_access_control(OriginAccessControlConfig=config_desired)["OriginAccessControl"]["Id"]
        print(f"origin access control created: {oac_name}")
        return oac_id
    print(f"origin access control already exists: {oac_name}")
    if all(item.get(key) == value for key, value in OAC_CONFIG_S3.items()):
        print("  config ok")
        return item["Id"]
    fetched = cloudfront.get_origin_access_control_config(Id=item["Id"])
    config_desired["Description"] = fetched["OriginAccessControlConfig"].get("Description", "")
    cloudfront.update_origin_access_control(Id=item["Id"], IfMatch=fetched["ETag"], OriginAccessControlConfig=config_desired)
    print("  config updated: s3, sign always, sigv4")
    return item["Id"]


def oac_delete(cloudfront, oac_name):
    """the origin access control of that name. cloudfront refuses while a
    distribution still names it (OriginAccessControlInUse)."""
    item = oac_find(cloudfront, oac_name)
    if item is None:
        print(f"origin access control does not exist: {oac_name}")
        return
    fetched = cloudfront.get_origin_access_control(Id=item["Id"])
    cloudfront.delete_origin_access_control(Id=item["Id"], IfMatch=fetched["ETag"])
    print(f"origin access control deleted: {oac_name}")


# ------------------------------------------------------------------ distribution


def distribution_list_by_comment(cloudfront, is_match):
    """the summaries of the distributions of the account whose comment passes
    is_match(comment)."""
    found_list = []
    for page in cloudfront.get_paginator("list_distributions").paginate():
        for item in page["DistributionList"].get("Items") or []:
            if is_match(item.get("Comment", "")):
                found_list.append(item)
    return found_list


def distribution_find(cloudfront, comment):
    found_list = distribution_list_by_comment(cloudfront, lambda text: text == comment)
    return found_list[0] if found_list else None


def distribution_managed_get(distribution_config):
    """the fields of a distribution config a sub-project decides, from a whole
    config as cloudfront answers it (cloudfront fills in many more on read,
    so two whole configs never compare equal)."""
    behavior = distribution_config["DefaultCacheBehavior"]
    origin_list = []
    for origin in distribution_config["Origins"]["Items"]:
        origin_list.append({
            "Id": origin["Id"],
            "DomainName": origin["DomainName"],
            "OriginPath": origin.get("OriginPath", ""),
            "OriginAccessControlId": origin.get("OriginAccessControlId", ""),
            "OriginAccessIdentity": (origin.get("S3OriginConfig") or {}).get("OriginAccessIdentity"),
        })
    return {
        "Comment": distribution_config.get("Comment", ""),
        "Enabled": distribution_config.get("Enabled"),
        "DefaultRootObject": distribution_config.get("DefaultRootObject", ""),
        "PriceClass": distribution_config.get("PriceClass"),
        "Origins": origin_list,
        "TargetOriginId": behavior.get("TargetOriginId"),
        "ViewerProtocolPolicy": behavior.get("ViewerProtocolPolicy"),
        "AllowedMethods": sorted((behavior.get("AllowedMethods") or {}).get("Items") or []),
        "CachePolicyId": behavior.get("CachePolicyId"),
        "ResponseHeadersPolicyId": behavior.get("ResponseHeadersPolicyId"),
        "Compress": behavior.get("Compress"),
        "FunctionAssociationCount": (behavior.get("FunctionAssociations") or {}).get("Quantity", 0),
        "CacheBehaviorCount": (distribution_config.get("CacheBehaviors") or {}).get("Quantity", 0),
    }


def distribution_config_merge(config_existing, config_desired):
    """the desired fields put into the whole config fetched: update_distribution
    takes the COMPLETE config, with the fields cloudfront filled in at creation
    (timeouts and alike), so a block is never replaced by the shorter desired
    one. origins are matched by Id."""
    merged = copy.deepcopy(config_existing)
    for key, value in config_desired.items():
        if key == "CallerReference":
            continue
        if key == "Origins":
            origin_by_id = {origin["Id"]: origin for origin in config_existing["Origins"]["Items"]}
            item_list = []
            for origin in value["Items"]:
                item = copy.deepcopy(origin_by_id.get(origin["Id"], {}))
                dict_update_deep(item, copy.deepcopy(origin))
                item_list.append(item)
            merged["Origins"] = {"Quantity": len(item_list), "Items": item_list}
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            dict_update_deep(merged[key], copy.deepcopy(value))
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def distribution_tag_ensure(cloudfront, distribution_arn, tag_dict):
    """the tags of a distribution hold tag_dict (others are kept)."""
    tag_current = {
        tag["Key"]: tag["Value"]
        for tag in cloudfront.list_tags_for_resource(Resource=distribution_arn)["Tags"].get("Items") or []
    }
    if all(tag_current.get(key) == value for key, value in tag_dict.items()):
        print("  tags ok")
        return
    cloudfront.tag_resource(
        Resource=distribution_arn,
        Tags={"Items": [{"Key": key, "Value": value} for key, value in tag_dict.items()]},
    )
    print(f"  tags set: {', '.join(sorted(tag_dict))}")


def distribution_ensure(cloudfront, comment, config_build, tag_dict):
    """the distribution of that comment. config_build(caller_reference) is the
    whole desired config (its Comment is comment); a new one is created with
    tag_dict as its tags, an existing one is updated where its managed fields
    (distribution_managed_get) differ. returns (id, domain name, arn, status).
    cloudfront deploys a created or updated distribution in a few minutes;
    nothing here waits for it."""
    summary = distribution_find(cloudfront, comment)
    if summary is None:
        config_desired = config_build(str(uuid.uuid4()))
        distribution = cloudfront.create_distribution_with_tags(
            DistributionConfigWithTags={
                "DistributionConfig": config_desired,
                "Tags": {"Items": [{"Key": key, "Value": value} for key, value in tag_dict.items()]},
            }
        )["Distribution"]
        print(f"cloudfront distribution created: {comment} ({distribution['Id']}, {distribution['DomainName']})")
        print("  (cloudfront deploys it in a few minutes)")
        return distribution["Id"], distribution["DomainName"], distribution["ARN"], distribution["Status"]

    distribution_id = summary["Id"]
    print(f"cloudfront distribution already exists: {comment} ({distribution_id}, {summary['DomainName']})")
    fetched = cloudfront.get_distribution_config(Id=distribution_id)
    config_existing = fetched["DistributionConfig"]
    config_desired = config_build(config_existing["CallerReference"])
    managed_existing = distribution_managed_get(config_existing)
    managed_desired = distribution_managed_get(config_desired)
    key_diff_list = [key for key, value in managed_desired.items() if managed_existing.get(key) != value]
    status = summary["Status"]
    if not key_diff_list:
        print("  config ok")
    else:
        cloudfront.update_distribution(
            Id=distribution_id, IfMatch=fetched["ETag"],
            DistributionConfig=distribution_config_merge(config_existing, config_desired),
        )
        status = "InProgress"
        print(f"  updated: {', '.join(key_diff_list)} (cloudfront deploys it in a few minutes)")
    distribution_tag_ensure(cloudfront, summary["ARN"], tag_dict)
    return distribution_id, summary["DomainName"], summary["ARN"], status


def distribution_disable(cloudfront, distribution_id):
    """turn a distribution off (it stops serving once cloudfront has deployed
    that). True when it was on."""
    fetched = cloudfront.get_distribution_config(Id=distribution_id)
    config = fetched["DistributionConfig"]
    if not config["Enabled"]:
        return False
    config["Enabled"] = False
    cloudfront.update_distribution(Id=distribution_id, IfMatch=fetched["ETag"], DistributionConfig=config)
    return True


def distribution_list_delete(cloudfront, distribution_id_list, wait_sec=DISTRIBUTION_DELETE_WAIT_SEC, poll_sec=DISTRIBUTION_POLL_SEC):
    """delete distributions: each is disabled, then deleted once cloudfront
    says it is deployed so (a distribution that is on, or whose change is
    still being deployed, cannot be deleted). waits up to wait_sec; returns
    the ids not deleted by then."""
    pending_list = []
    for distribution_id in distribution_id_list:
        try:
            if distribution_disable(cloudfront, distribution_id):
                print(f"cloudfront distribution disabling: {distribution_id}")
            pending_list.append(distribution_id)
        except cloudfront.exceptions.NoSuchDistribution:
            print(f"cloudfront distribution does not exist: {distribution_id}")
    time_end = time.time() + wait_sec
    while pending_list:
        for distribution_id in list(pending_list):
            try:
                answer = cloudfront.get_distribution(Id=distribution_id)
            except cloudfront.exceptions.NoSuchDistribution:
                pending_list.remove(distribution_id)
                continue
            distribution = answer["Distribution"]
            if distribution["DistributionConfig"]["Enabled"]:
                distribution_disable(cloudfront, distribution_id)
            elif distribution["Status"] == "Deployed":
                cloudfront.delete_distribution(Id=distribution_id, IfMatch=answer["ETag"])
                print(f"cloudfront distribution deleted: {distribution_id}")
                pending_list.remove(distribution_id)
        if not pending_list:
            break
        if time.time() > time_end:
            print(f"  gave up waiting after {wait_sec} sec: {', '.join(pending_list)} still being disabled; run again later")
            break
        print(f"  waiting for cloudfront to deploy the disabled distribution(s): {', '.join(pending_list)}")
        time.sleep(poll_sec)
    return pending_list


def invalidation_create(cloudfront, distribution_id, path_list):
    """cloudfront forgets what its edges hold of these paths ("/*": all)."""
    cloudfront.create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": len(path_list), "Items": list(path_list)},
            "CallerReference": datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f"),
        },
    )
    print(f"cloudfront invalidation created: {', '.join(path_list)}")
