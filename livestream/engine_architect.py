# what the engines and the edge of the livestream need on aws
# (livestream_impl.md#the-engine, #the-edge), as steps ensure_architect.py
# composes, and runnable alone:
#
#   security_group_ensure / _delete   the security group of the engines in one region: what may
#                                     reach a machine of an engine from outside
#   edge_ensure / edge_delete         the edge: a private bucket (the watch page), an origin
#                                     access control, a key value store (which engine a channel
#                                     has on air), a function, ONE cloudfront distribution
#   watch_place                       the watch page and the player put into the bucket
#   LAMBDA_REQUIREMENT_LIST           the packages the provider function needs beyond its runtime
#
#   python3 engine_architect.py              the security group of every region of
#                                            engine.region_list, and the edge; saved under the key
#                                            livestream of config_gen.yaml (what others wrote there stays)
#   python3 engine_architect.py --watch URL  also the watch page placed, asking the subsystem at URL
#   python3 engine_architect.py --delete     all of it removed (typed confirmation)
#
# NOTHING here costs by the hour. 'ensure' means: create if missing, update if
# config differs, never recreate. an aws call denied to the deploying iam user
# does not stop the script: it is recorded and listed at the end with the iam
# statements to attach (exit code 2); then run again.
#
# a new distribution takes a few minutes to be deployed by cloudfront; its
# domain is known at once.

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
# the modules of the backend, for the scripts of this folder (from livestream_engine import Ec2Launcher)
if str(DIR_SELF / "backend") not in sys.path:
    sys.path.insert(0, str(DIR_SELF / "backend"))

from aws_utils import (  # noqa: E402
    bucket_delete,
    bucket_policy_ensure,
    delete_confirm,
    denied_report,
    distribution_ensure,
    distribution_find,
    distribution_list_delete,
    function_delete,
    function_ensure,
    function_test,
    invalidation_create,
    key_value_store_delete,
    key_value_store_ensure,
    oac_delete,
    oac_ensure,
    step_try,
)
from aws_utils.site_util import bucket_tagged_ensure, folder_place, site_bucket_policy_build  # noqa: E402
from config_gen import CONFIG_KEY, DIR_EDGE, DIR_PACKAGE, DIR_WATCH, aws_client_make, config_gen_load, config_gen_save, config_load, names_build  # noqa: E402

# the key value store of cloudfront takes requests signed with sigv4a, which botocore leaves to
# this package (backend/livestream_edge.py#signing)
LAMBDA_REQUIREMENT_LIST = ["awscrt==0.23.8"]

PATH_EDGE_FUNCTION = DIR_EDGE / "edge-function.js"
PATH_PLAYER = DIR_PACKAGE / "comp-mdx" / "player" / "livestream-player.js"
WATCH_PREFIX = "watch"
WATCH_CONFIG_NAME = "config.json"
WATCH_CACHE_CONTROL = "no-cache"

GROUP_DESCRIPTION = "the engines of the livestream service: what a sender and a viewer reach on the machine of a session"
CIDR_ANY = "0.0.0.0/0"

# aws managed policies (the same ids in every account)
CACHE_POLICY_CACHING_OPTIMIZED = "658327ea-f89d-4fab-a63d-7e88639e58f6"
CACHE_POLICY_CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
ORIGIN_REQUEST_POLICY_ALL_VIEWER_EXCEPT_HOST = "b689b0a8-53d0-40ab-baf2-68738e2966ac"
RESPONSE_HEADERS_POLICY_SECURITY_HEADERS = "67f7725c-6f97-4210-82d7-5512b31e9d03"

ORIGIN_ID_BUCKET = "bucket"
ORIGIN_ID_ENGINE = "engine"
# the origin a request for a channel has before the function of the edge names the engine on air:
# a name nothing answers at (the function answers 503 itself when nothing is on air)
ENGINE_ORIGIN_PLACEHOLDER = "engine-off-air.invalid"
ENGINE_PATH_PATTERN = "/e/*"
METHOD_ALL_LIST = ["GET", "HEAD", "OPTIONS", "PUT", "PATCH", "POST", "DELETE"]
# how long the edge waits for an answer of an engine (a playlist of ll-hls is held back until its next part)
ORIGIN_READ_TIMEOUT_SEC = 60
# an entry the check of the function is run with, removed after
CHECK_SERVICE_ID = "edgecheck0000"
# how long an entry just written may take to be seen by the function (seconds once the store is known to it; a store made a moment ago took more than a minute)
ENTRY_WAIT_SEC = 180


# ------------------------------------------------------------- security group


def security_group_rule_list(config):
    """what may reach the machine of an engine: [(protocol, port from, port
    to, cidr, what for)]. everything a sender or a viewer connects to is open
    to any address, since the agent on the machine decides who is let in; the
    REST api of the engine and the admission are not listed: they are for the
    machine itself."""
    engine = config[CONFIG_KEY]["engine"]
    port = engine["port"]
    rule_list = [
        ("tcp", int(port["signalling"]), int(port["signalling"]), CIDR_ANY, "signalling, WHIP and LL-HLS (the edge)"),
        ("tcp", int(port["rtmp"]), int(port["rtmp"]), CIDR_ANY, "RTMP (a sender)"),
        ("udp", int(port["ice_udp_from"]), int(port["ice_udp_to"]), CIDR_ANY, "the media of WebRTC"),
        ("tcp", int(port["ice_tcp_relay"]), int(port["ice_tcp_relay"]), CIDR_ANY, "the tcp relay of WebRTC"),
    ]
    ssh = engine.get("ssh") or {}
    if ssh.get("key_name") and ssh.get("cidr"):
        rule_list.append(("tcp", 22, 22, ssh["cidr"], "ssh (debugging)"))
    return rule_list


def security_group_find(ec2, group_name):
    """(the group of that name in the default vpc or None, the id of the default vpc)."""
    vpc_list = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"]
    if not vpc_list:
        raise RuntimeError("this region has no default vpc: an engine is started in a default subnet")
    vpc_id = vpc_list[0]["VpcId"]
    group_list = ec2.describe_security_groups(
        Filters=[{"Name": "group-name", "Values": [group_name]}, {"Name": "vpc-id", "Values": [vpc_id]}],
    )["SecurityGroups"]
    return (group_list[0] if group_list else None), vpc_id


def security_group_ensure(config, names, region):
    """the security group of the engines in one region, in its default vpc:
    made when missing, its ingress made exactly the rules of the config (one
    missing is added, one that is no rule of the config is removed). returns
    its id."""
    ec2 = aws_client_make(config, "ec2", region)
    group_name = names["security_group"]
    group, vpc_id = security_group_find(ec2, group_name)
    if group is None:
        group_id = ec2.create_security_group(
            GroupName=group_name, Description=GROUP_DESCRIPTION, VpcId=vpc_id,
            TagSpecifications=[{"ResourceType": "security-group", "Tags": [
                {"Key": "name-prefix", "Value": config["name_prefix"]}, {"Key": "Name", "Value": group_name},
            ]}],
        )["GroupId"]
        print(f"security group created: {group_name} in {region} ({group_id})")
        rule_existing_set = set()
    else:
        group_id = group["GroupId"]
        print(f"security group already exists: {group_name} in {region} ({group_id})")
        rule_existing_set = {
            (permission["IpProtocol"], permission.get("FromPort"), permission.get("ToPort"), ip_range["CidrIp"])
            for permission in group.get("IpPermissions") or [] for ip_range in permission.get("IpRanges") or []
        }
    rule_desired_list = security_group_rule_list(config)
    rule_desired_set = {rule[:4] for rule in rule_desired_list}

    def permission_build(rule, text=""):
        ip_range = {"CidrIp": rule[3]}
        if text:
            ip_range["Description"] = text
        return {"IpProtocol": rule[0], "FromPort": rule[1], "ToPort": rule[2], "IpRanges": [ip_range]}

    add_list = [rule for rule in rule_desired_list if rule[:4] not in rule_existing_set]
    gone_list = sorted(rule for rule in rule_existing_set if rule not in rule_desired_set)
    if add_list:
        ec2.authorize_security_group_ingress(GroupId=group_id, IpPermissions=[permission_build(rule, rule[4]) for rule in add_list])
    if gone_list:
        ec2.revoke_security_group_ingress(GroupId=group_id, IpPermissions=[permission_build(rule) for rule in gone_list])
    if add_list or gone_list:
        print(f"  ingress: {len(add_list)} rule(s) added, {len(gone_list)} removed")
    else:
        print("  ingress ok")
    for rule in rule_desired_list:
        print(f"    {rule[0]} {rule[1]}{'' if rule[1] == rule[2] else '-' + str(rule[2])} from {rule[3]}: {rule[4]}")
    return group_id


def security_group_delete(config, names, region):
    """the security group of the engines in one region. ec2 refuses while a
    machine still has it (DependencyViolation): end the engines first."""
    ec2 = aws_client_make(config, "ec2", region)
    group, _vpc_id = security_group_find(ec2, names["security_group"])
    if group is None:
        print(f"security group does not exist: {names['security_group']} in {region}")
        return
    ec2.delete_security_group(GroupId=group["GroupId"])
    print(f"security group deleted: {names['security_group']} in {region}")


# ----------------------------------------------------------------------- edge


def edge_distribution_config_build(names, region, oac_id, function_arn, price_class):
    """the distribution of the edge: two origins and two behaviours.
      default   the private bucket (the watch page), cached, GET and HEAD
      /e/*      the engine a channel has on air: nothing is cached, every
                method goes on (WHIP posts, a websocket upgrades), every header
                of the viewer but Host. its origin is a placeholder: the
                function names the machine at every request
    the function runs at the viewer request of both (it also gives a folder
    of the bucket its index.html)."""
    function_association = {"Quantity": 1, "Items": [{"FunctionARN": function_arn, "EventType": "viewer-request"}]}

    def build(caller_reference):
        return {
            "CallerReference": caller_reference,
            "Comment": names["edge_distribution"],
            "Enabled": True,
            "DefaultRootObject": "",
            "PriceClass": price_class,
            "HttpVersion": "http2and3",
            "IsIPV6Enabled": True,
            "Origins": {
                "Quantity": 2,
                "Items": [
                    {
                        "Id": ORIGIN_ID_BUCKET,
                        "DomainName": f"{names['bucket_edge']}.s3.{region}.amazonaws.com",
                        "OriginPath": "",
                        "OriginAccessControlId": oac_id,
                        "S3OriginConfig": {"OriginAccessIdentity": ""},
                        "CustomHeaders": {"Quantity": 0},
                    },
                    {
                        "Id": ORIGIN_ID_ENGINE,
                        "DomainName": ENGINE_ORIGIN_PLACEHOLDER,
                        "OriginPath": "",
                        "CustomHeaders": {"Quantity": 0},
                        "CustomOriginConfig": {
                            "HTTPPort": 80,
                            "HTTPSPort": 443,
                            "OriginProtocolPolicy": "http-only",
                            "OriginSslProtocols": {"Quantity": 1, "Items": ["TLSv1.2"]},
                            "OriginReadTimeout": ORIGIN_READ_TIMEOUT_SEC,
                            "OriginKeepaliveTimeout": 60,
                        },
                    },
                ],
            },
            "DefaultCacheBehavior": {
                "TargetOriginId": ORIGIN_ID_BUCKET,
                "ViewerProtocolPolicy": "redirect-to-https",
                "AllowedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"], "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
                "CachePolicyId": CACHE_POLICY_CACHING_OPTIMIZED,
                "ResponseHeadersPolicyId": RESPONSE_HEADERS_POLICY_SECURITY_HEADERS,
                "Compress": True,
                "FunctionAssociations": function_association,
            },
            "CacheBehaviors": {
                "Quantity": 1,
                "Items": [{
                    "PathPattern": ENGINE_PATH_PATTERN,
                    "TargetOriginId": ORIGIN_ID_ENGINE,
                    "ViewerProtocolPolicy": "https-only",
                    "AllowedMethods": {"Quantity": len(METHOD_ALL_LIST), "Items": METHOD_ALL_LIST, "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
                    "CachePolicyId": CACHE_POLICY_CACHING_DISABLED,
                    "OriginRequestPolicyId": ORIGIN_REQUEST_POLICY_ALL_VIEWER_EXCEPT_HOST,
                    "Compress": False,
                    "FunctionAssociations": function_association,
                }],
            },
        }

    return build


def edge_function_check(config, cloudfront, function_name, store_arn):
    """the published function run at cloudfront itself (its runtime is not
    the one of node) on what it must do: a channel that is off air (503, and
    204 for the question a browser asks first), a channel on air (the path
    without /e/{id}, with an entry written for the check and removed after),
    the watch page (its folder gets index.html)."""
    from livestream_edge import EdgeTable, edge_client_make

    def event_build(uri, method="GET"):
        return {
            "version": "1.0", "context": {"eventType": "viewer-request"}, "viewer": {"ip": "192.0.2.1"},
            "request": {"method": method, "uri": uri, "querystring": {"t": {"value": "x"}}, "headers": {"host": {"value": "edge.example"}}, "cookies": {}},
        }

    output = function_test(cloudfront, function_name, event_build("/e/offair0000000/app/stream"))
    if (output.get("response") or {}).get("statusCode") != 503:
        raise RuntimeError(f"the edge function answers a channel that is off air with {output}")
    output = function_test(cloudfront, function_name, event_build("/e/offair0000000/app/stream", "OPTIONS"))
    if (output.get("response") or {}).get("statusCode") != 204:
        raise RuntimeError(f"the edge function answers OPTIONS of a channel that is off air with {output}")
    output = function_test(cloudfront, function_name, event_build(f"/{WATCH_PREFIX}/"))
    if (output.get("request") or {}).get("uri") != f"/{WATCH_PREFIX}/index.html":
        raise RuntimeError(f"the edge function sends the watch page to {output}")
    edge = EdgeTable(edge_client_make(lambda service, region: aws_client_make(config, service, region)), store_arn)
    edge.put(CHECK_SERVICE_ID, {"d": "ec2-192-0-2-1.compute-1.amazonaws.com", "p": 3333})
    try:
        # an entry reaches cloudfront within seconds, not at once: asked again until it is there
        time_end = time.time() + ENTRY_WAIT_SEC
        while True:
            output = function_test(cloudfront, function_name, event_build(f"/e/{CHECK_SERVICE_ID}/app/stream/llhls.m3u8"))
            if (output.get("response") or {}).get("statusCode") != 503 or time.time() > time_end:
                break
            time.sleep(2)
    finally:
        edge.delete(CHECK_SERVICE_ID)
    if (output.get("request") or {}).get("uri") != "/app/stream/llhls.m3u8":
        raise RuntimeError(f"the edge function sends a channel on air to {output}")
    print("  run at cloudfront: 503 and 204 off air, the path of the engine on air, index.html of the watch page: ok")


def edge_ensure(config, names):
    """the bucket, the origin access control, the key value store, the
    function and the distribution of the edge. returns what config_gen.yaml
    keeps of it; {} when a call was denied on the way."""
    region = config["aws"]["region_name"]
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")
    is_bucket_ok, _value = step_try(
        f"the edge bucket {names['bucket_edge']} (the watch page)", bucket_tagged_ensure, s3, names["bucket_edge"], region, config["name_prefix"],
    )
    is_oac_ok, oac_id = step_try(f"the origin access control {names['edge_oac']}", oac_ensure, cloudfront, names["edge_oac"])
    is_store_ok, store = step_try(
        f"the key value store {names['edge_store']} (which engine a channel has on air)",
        key_value_store_ensure, cloudfront, names["edge_store"], "which engine a channel of the livestream service has on air",
    )
    if not (is_bucket_ok and is_oac_ok and is_store_ok):
        return {}
    store_id, store_arn = store
    is_function_ok, function_arn = step_try(
        f"the edge function {names['edge_function']}",
        function_ensure, cloudfront, names["edge_function"], PATH_EDGE_FUNCTION.read_bytes(),
        "sends a request for a channel to the engine it has on air", store_arn,
    )
    if not is_function_ok:
        return {}
    step_try(
        "the edge function run at cloudfront (an entry of the key value store is written for it and removed)",
        edge_function_check, config, cloudfront, names["edge_function"], store_arn,
    )
    is_ok, edge = step_try(
        f"the edge distribution {names['edge_distribution']}",
        distribution_ensure, cloudfront, names["edge_distribution"],
        edge_distribution_config_build(names, region, oac_id, function_arn, config[CONFIG_KEY]["edge"]["price_class"]),
        {"name-prefix": config["name_prefix"]},
    )
    if not is_ok:
        return {}
    edge_id, edge_domain, edge_arn, _status = edge
    step_try(
        "the policy of the edge bucket (the edge distribution reads it)",
        bucket_policy_ensure, s3, names["bucket_edge"], site_bucket_policy_build(names["bucket_edge"], edge_arn),
    )
    return {
        "bucket_edge": names["bucket_edge"],
        "edge_store_id": store_id,
        "edge_store_arn": store_arn,
        "edge_function": names["edge_function"],
        "edge_function_arn": function_arn,
        "edge_distribution_id": edge_id,
        "edge_distribution_arn": edge_arn,
        "edge_domain": edge_domain,
        "edge_url": f"https://{edge_domain}",
    }


def edge_delete(config, names):
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")

    def distribution_delete():
        summary = distribution_find(cloudfront, names["edge_distribution"])
        if summary is None:
            print(f"no distribution with the comment {names['edge_distribution']}")
            return
        print("the edge distribution is disabled, then deleted once cloudfront has it so (minutes)...")
        left_list = distribution_list_delete(cloudfront, [summary["Id"]])
        if left_list:
            raise SystemExit(f"the distribution {left_list[0]} is not deleted yet: run this again in a few minutes")

    step_try(f"delete the edge distribution {names['edge_distribution']}", distribution_delete)
    step_try(f"delete the edge function {names['edge_function']}", function_delete, cloudfront, names["edge_function"])
    step_try(f"delete the key value store {names['edge_store']}", key_value_store_delete, cloudfront, names["edge_store"])
    step_try(f"delete the origin access control {names['edge_oac']}", oac_delete, cloudfront, names["edge_oac"])
    step_try(f"delete the edge bucket {names['bucket_edge']} with its objects", bucket_delete, s3, names["bucket_edge"])


# ----------------------------------------------------------------- watch page


def watch_place(config, names, gen, subsystem_url):
    """the watch page at the edge: the files of watch/, the player of the
    package beside them, and config.json saying where the subsystem is asked
    (the one thing of the deployment a viewer's page must know). gen: what
    edge_ensure answered (the key livestream of config_gen.yaml)."""
    if not gen.get("edge_distribution_id"):
        raise SystemExit("config_gen.yaml has no edge: run ensure_architect.py first")
    if not subsystem_url:
        raise SystemExit("the watch page asks the backend service subsystem: its api endpoint is needed (run the ensure script of _doc_page_service first)")
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")
    with tempfile.TemporaryDirectory(prefix="livestream-watch-") as dir_text:
        dir_out = Path(dir_text)
        for path in sorted(DIR_WATCH.iterdir()):
            if path.is_file() and not path.name.startswith("."):
                shutil.copy(path, dir_out / path.name)
        shutil.copy(PATH_PLAYER, dir_out / PATH_PLAYER.name)
        (dir_out / WATCH_CONFIG_NAME).write_text(json.dumps({"serviceUrl": subsystem_url.rstrip("/")}, indent=1) + "\n")
        written, removed = folder_place(s3, names["bucket_edge"], WATCH_PREFIX, dir_out)
        name_list = sorted(path.name for path in dir_out.iterdir())
    revalidated = sum(watch_cache_ensure(s3, names["bucket_edge"], f"{WATCH_PREFIX}/{name}") for name in name_list)
    if written or removed or revalidated:
        invalidation_create(cloudfront, gen["edge_distribution_id"], [f"/{WATCH_PREFIX}/*"])
    print(f"the watch page: {gen['edge_url']}/{WATCH_PREFIX}/?c={{serviceId}}&l={{linkId}}")


def watch_cache_ensure(s3, bucket_name, key):
    """a file of the watch page is asked again by a browser each time (its
    scripts are small, and a page must never run an old script with a new
    config): its cache control says so. True when it was set."""
    head = s3.head_object(Bucket=bucket_name, Key=key)
    if head.get("CacheControl") == WATCH_CACHE_CONTROL:
        return False
    s3.copy_object(
        Bucket=bucket_name, Key=key, CopySource={"Bucket": bucket_name, "Key": key}, MetadataDirective="REPLACE",
        ContentType=head["ContentType"], CacheControl=WATCH_CACHE_CONTROL,
    )
    return True


# ----------------------------------------------------------------------- main


def gen_merge(patch):
    """what this script made, put under the key livestream of config_gen.yaml: what others wrote there stays."""
    config_gen = config_gen_load()
    config_gen[CONFIG_KEY] = dict(config_gen.get(CONFIG_KEY) or {}, **patch)
    config_gen_save(config_gen)
    return config_gen[CONFIG_KEY]


def main():
    parser = argparse.ArgumentParser(description="ensure or delete the security groups of the engines and the edge of the livestream")
    parser.add_argument("--delete", action="store_true", help="remove the security groups and the edge")
    parser.add_argument("--watch", metavar="SUBSYSTEM_URL", help="also place the watch page, asking the backend service subsystem at this api endpoint")
    args = parser.parse_args()
    config = config_load()
    names = names_build(config)
    region_list = list(config[CONFIG_KEY]["engine"]["region_list"])
    if args.delete:
        delete_confirm(
            f"The security group {names['security_group']} of {', '.join(region_list)} and the edge of the livestream "
            f"(the distribution {names['edge_distribution']}, its function, its key value store, the bucket {names['bucket_edge']}) will be deleted."
        )
        for region in region_list:
            step_try(f"delete the security group {names['security_group']} in {region}", security_group_delete, config, names, region)
        edge_delete(config, names)
    else:
        group_by_region = {}
        for region in region_list:
            is_ok, group_id = step_try(
                f"the security group {names['security_group']} of the engines in {region} (without it no engine starts there)",
                security_group_ensure, config, names, region,
            )
            if is_ok:
                group_by_region[region] = group_id
        edge = edge_ensure(config, names)
        gen = gen_merge(dict(edge, security_group_by_region=group_by_region))
        if edge:
            print(f"saved to config_gen.yaml: the edge {edge['edge_url']}")
            if args.watch:
                step_try("the watch page placed at the edge", watch_place, config, names, gen, args.watch)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
