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
#   key_value_store_ensure / _delete          a key value store by name, waited for until ready
#   function_ensure / function_delete         a cloudfront function by name: its code, the store it
#                                             reads, published
#   function_test                             one event run by the published function, at cloudfront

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


# ------------------------------------------- functions and key value stores
#
# a cloudfront function decides at the edge, at every request, before the
# cache is asked; a key value store holds what it decides by, changed without
# deploying anything. /_doc_page_deploy is the first user (its edge).

FUNCTION_RUNTIME = "cloudfront-js-2.0"
KEY_VALUE_STORE_WAIT_SEC = 300
KEY_VALUE_STORE_POLL_SEC = 5


def key_value_store_ensure(cloudfront, store_name, comment=""):
    """the key value store of that name, created when missing and waited for
    until cloudfront says it is ready. returns (id, arn)."""
    try:
        store = cloudfront.describe_key_value_store(Name=store_name)["KeyValueStore"]
        print(f"key value store already exists: {store_name}")
    except cloudfront.exceptions.EntityNotFound:
        store = cloudfront.create_key_value_store(Name=store_name, Comment=comment)["KeyValueStore"]
        print(f"key value store created: {store_name}")
    time_end = time.time() + KEY_VALUE_STORE_WAIT_SEC
    while store.get("Status") != "READY":
        if time.time() > time_end:
            raise RuntimeError(f"the key value store {store_name} is not ready after {KEY_VALUE_STORE_WAIT_SEC} sec ({store.get('Status')}): run again")
        time.sleep(KEY_VALUE_STORE_POLL_SEC)
        store = cloudfront.describe_key_value_store(Name=store_name)["KeyValueStore"]
    return store["Id"], store["ARN"]


def key_value_store_delete(cloudfront, store_name):
    """the key value store of that name. cloudfront refuses while a function
    still names it (CannotDeleteEntityWhileInUse)."""
    try:
        fetched = cloudfront.describe_key_value_store(Name=store_name)
    except cloudfront.exceptions.EntityNotFound:
        print(f"key value store does not exist: {store_name}")
        return
    cloudfront.delete_key_value_store(Name=store_name, IfMatch=fetched["ETag"])
    print(f"key value store deleted: {store_name}")


def function_ensure(cloudfront, function_name, code, comment="", store_arn=None):
    """the cloudfront function of that name holds this code (bytes), with the
    key value store it reads when one is given, and is published: what the
    edges run is what was ensured. created when missing; updated and published
    again only when its code or its store differs. returns its arn."""
    config = {"Comment": comment, "Runtime": FUNCTION_RUNTIME}
    if store_arn:
        config["KeyValueStoreAssociations"] = {"Quantity": 1, "Items": [{"KeyValueStoreARN": store_arn}]}
    try:
        described = cloudfront.describe_function(Name=function_name, Stage="DEVELOPMENT")
    except cloudfront.exceptions.NoSuchFunctionExists:
        created = cloudfront.create_function(Name=function_name, FunctionConfig=config, FunctionCode=code)
        cloudfront.publish_function(Name=function_name, IfMatch=created["ETag"])
        print(f"cloudfront function created and published: {function_name}")
        return created["FunctionSummary"]["FunctionMetadata"]["FunctionARN"]
    summary = described["FunctionSummary"]
    store_arn_list = [one["KeyValueStoreARN"] for one in (summary["FunctionConfig"].get("KeyValueStoreAssociations") or {}).get("Items") or []]
    code_existing = cloudfront.get_function(Name=function_name, Stage="DEVELOPMENT")["FunctionCode"].read()
    etag = described["ETag"]
    is_changed = code_existing != code or store_arn_list != ([store_arn] if store_arn else []) or summary["FunctionConfig"].get("Runtime") != FUNCTION_RUNTIME
    if is_changed:
        etag = cloudfront.update_function(Name=function_name, IfMatch=etag, FunctionConfig=config, FunctionCode=code)["ETag"]
    is_live = True
    try:
        is_live = cloudfront.get_function(Name=function_name, Stage="LIVE")["FunctionCode"].read() == code
    except cloudfront.exceptions.NoSuchFunctionExists:
        is_live = False
    if is_changed or not is_live:
        cloudfront.publish_function(Name=function_name, IfMatch=etag)
        print(f"cloudfront function already exists: {function_name}\n  updated and published")
    else:
        print(f"cloudfront function already exists: {function_name}\n  code ok, published")
    return summary["FunctionMetadata"]["FunctionARN"]


def function_delete(cloudfront, function_name):
    """the cloudfront function of that name. cloudfront refuses while a
    distribution still runs it (FunctionInUse)."""
    try:
        described = cloudfront.describe_function(Name=function_name, Stage="DEVELOPMENT")
    except cloudfront.exceptions.NoSuchFunctionExists:
        print(f"cloudfront function does not exist: {function_name}")
        return
    cloudfront.delete_function(Name=function_name, IfMatch=described["ETag"])
    print(f"cloudfront function deleted: {function_name}")


def function_test(cloudfront, function_name, event):
    """one event given to the published function, run by cloudfront itself
    (its runtime is not the one of node: what a local run accepts it may
    refuse). returns the output of the function, parsed; raises with what
    cloudfront says when the function could not run."""
    import json

    described = cloudfront.describe_function(Name=function_name, Stage="LIVE")
    result = cloudfront.test_function(
        Name=function_name, IfMatch=described["ETag"], Stage="LIVE", EventObject=json.dumps(event).encode("utf-8"),
    )["TestResult"]
    if result.get("FunctionErrorMessage"):
        raise RuntimeError(f"the cloudfront function {function_name} does not run: {result['FunctionErrorMessage']}")
    return json.loads(result.get("FunctionOutput") or "{}")
