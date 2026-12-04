# ensure all aws resource instances of the doc page asset service (the share service
# with the public links, and the site), in dependency order:
#   share bucket (cors, lifecycle, tag) -> site bucket (tag)
#   -> origin access control
#   -> the public links: link table (index, time to live), the distribution of
#      the link page, schedule group, scheduler role
#   -> share bucket policy (cloudfront reads share/, the link distribution link-page/)
#   -> lambda role -> lambda function (with PyYAML packed)
#   -> http api (cors, jwt authorizer, routes, the visitor door without it, throttle)
#   -> site distribution -> site bucket policy (that distribution only)
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# what was made is saved to config_gen.yaml under share: (the api endpoint,
# the names, the site domain). the design of every resource is in
# doc_page_asset_impl.md. the distribution of each share is made at run time
# by the lambda, not here; --delete all removes those that are left too.
#
# generic ensure/delete logic lives in /aws_utils/ (see
# /doc/aws_oa_impl.md#shared-utilities-aws_utils); this script only holds
# what is specific to this service: the bucket rules and policies, the role
# policy, the lambda env, the routes. the form of a distribution is
# distribution_config_build of /aws_utils/ (distribution_config_util.py), the
# same one the lambda makes a share with.
#
# the user pool, its app clients and the user table come from
# ../_0_auth_cognito/config_gen.yaml (run its ensure scripts first). EVERY
# app client listed there is accepted by the api, so after an app client is
# added there, run this script again.
#
# the public links read and write a canvas at the storage service
# (_doc_page_storage) through its peer door: the function of that service is
# read from ../_doc_page_storage/config_gen.yaml (run its ensure script
# first), and the role of this function is allowed to invoke it. nothing of
# the storage service is changed here. nothing here touches the old web drive
# of this sub-project (legacy/, another prefix).
#
# an aws call denied to the deploying iam user does not stop the script: it
# is recorded, the steps that do not depend on it go on, and the list is
# printed at the end with the iam statements to attach (exit code 2); then
# run again.
#
# ensure everything:            python3 ensure_architect.py
# place the pages:              python3 ensure_frontend.py [--site <doc page dir>]
# check what was deployed:      python3 check_deploy.py
# delete everything:            python3 ensure_architect.py --delete all
# delete under an old prefix:   python3 ensure_architect.py --delete all --assume-prefix xxx

import argparse
import json
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "backend"))

from aws_utils import (
    PATH_DISTRIBUTION_CONFIG_UTIL,
    PATH_ID_UTIL,
    PATH_TIME_TEXT_UTIL,
    PATH_USER_IDENTITY_UTIL,
    api_route_ensure,
    api_stage_ensure,
    api_stage_throttle_ensure,
    bucket_delete,
    bucket_ensure,
    bucket_policy_ensure,
    delete_confirm,
    denied_report,
    distribution_ensure,
    distribution_list_by_comment,
    distribution_list_delete,
    http_api_delete,
    http_api_ensure,
    jwt_authorizer_ensure,
    lambda_delete,
    lambda_function_ensure,
    lambda_integration_ensure,
    lambda_invoke_permission_ensure,
    lambda_log_group_delete,
    lambda_role_delete,
    lambda_role_ensure,
    lambda_zip_build,
    oac_delete,
    oac_ensure,
    schedule_group_delete,
    schedule_group_ensure,
    scheduler_role_ensure,
    step_try,
    table_delete,
    table_ensure,
    table_ttl_ensure,
)
from aws_utils import dep_dir_ensure
from config_gen import (
    CONFIG_GEN_KEY,
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_gen_load,
    config_gen_save,
    config_load,
    link_page_ids_ensure,
    names_build,
    origin_domain_get,
    service_config_build,
    storage_gen_load,
)
from aws_utils import distribution_config_build

DIR_BACKEND = DIR_SELF / "backend"
# what a script generates (git-ignored): the packages of the lambda are installed there
DIR_GENERATED = DIR_SELF / "generated"
# what the lambda imports beyond its runtime: the yaml of the items a link shows is read
# (backend/link_scope.py). the same version as /requirements.txt allows on this machine
LAMBDA_REQUIREMENT_LIST = ["PyYAML==6.0.2"]
# the modules of /aws_utils/ the lambda imports, zipped in at the top level
LAMBDA_MODULE_PATH_LIST = [PATH_ID_UTIL, PATH_USER_IDENTITY_UTIL, PATH_TIME_TEXT_UTIL, PATH_DISTRIBUTION_CONFIG_UTIL]

# the one route answered without a token, and the routes of everything else.
# the methods are named one by one (no ANY), so an OPTIONS request matches no
# route and is answered by the cors configuration of the api
ROUTE_KEY_STATUS = "GET /status"
ROUTE_KEY_LIST = ["GET /{proxy+}", "POST /{proxy+}"]
# the visitor door of the public links (doc/link-contract.md#the-visitor-door): no
# authorizer, the token of a link is read by the service itself
ROUTE_KEY_VISIT_LIST = ["GET /v/{proxy+}", "POST /v/{proxy+}"]

# the cors of the share contract: any origin, GET / POST / OPTIONS, the
# headers authorization and content-type, and the one naming the client
# instance of a page (the visitor door hands it on to the storage service),
# no credentials (no cookie)
CORS_CONFIG_API = {
    "AllowOrigins": ["*"],
    "AllowMethods": ["GET", "POST", "OPTIONS"],
    "AllowHeaders": ["authorization", "content-type", "x-client-instance-id"],
    "MaxAge": 3600,
}

# the table of the public links (doc/link-contract.md#on-aws): pk + sk, and the
# links of an account by the time they were made (keys only: the rows are read
# from the table)
LINK_TABLE_ATTRIBUTE_LIST = [
    {"AttributeName": "pk", "AttributeType": "S"},
    {"AttributeName": "sk", "AttributeType": "S"},
    {"AttributeName": "userId", "AttributeType": "S"},
    {"AttributeName": "timeCreatedMs", "AttributeType": "N"},
]
LINK_TABLE_KEY_SCHEMA = [{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}]
LINK_TABLE_GSI_LIST = [
    {
        "IndexName": "user",
        "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "timeCreatedMs", "KeyType": "RANGE"}],
        "Projection": {"ProjectionType": "KEYS_ONLY"},
    }
]
LINK_TABLE_TTL_ATTRIBUTE = "ttl"
# where the link page lies in the share bucket: the origin path of its distribution
LINK_PAGE_PREFIX = "link-page"

# the bucket of the shares: the page PUTs the files by signed urls from any
# origin (and may read one back)
CORS_RULE_SHARE = {
    "AllowedOrigins": ["*"],
    "AllowedMethods": ["GET", "PUT", "HEAD"],
    "AllowedHeaders": ["*"],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3600,
}
LIFECYCLE_RULE_LIST_SHARE = [
    {
        "ID": "abort-multipart",
        "Filter": {"Prefix": ""},
        "Status": "Enabled",
        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
    },
]

# how long the creation of the lambda waits for a role iam has just made
# (/doc/aws_oa_impl.md#iam-propagation: measured up to more than 6 minutes)
ROLE_ASSUME_WAIT_SEC = 600


def args_parse():
    parser = argparse.ArgumentParser(description="ensure or delete the doc page asset service architecture (share service, site)")
    parser.add_argument("--delete", choices=["all"], help="delete all maintained AWS resources")
    parser.add_argument(
        "--assume-prefix",
        help="use this resource name prefix instead of the prefix in local config",
    )
    args = parser.parse_args()
    if args.assume_prefix is not None and args.delete != "all":
        parser.error("--assume-prefix can only be used with --delete all")
    return args


# -------------------------------------------------------------------- buckets


def share_bucket_ensure(s3, bucket_name, region, name_prefix):
    """the private bucket of the shares (doc_page_asset_impl.md#the-bucket):
    what a browser needs to PUT through signed urls (cors), the rule that
    removes unfinished multipart uploads (lifecycle), the tag of the prefix."""
    bucket_ensure(s3, bucket_name, region)
    s3.put_bucket_cors(Bucket=bucket_name, CORSConfiguration={"CORSRules": [CORS_RULE_SHARE]})
    print("  cors (GET, PUT, HEAD from any origin): ok")
    s3.put_bucket_lifecycle_configuration(Bucket=bucket_name, LifecycleConfiguration={"Rules": LIFECYCLE_RULE_LIST_SHARE})
    print("  lifecycle (unfinished multipart uploads removed after 1 day): ok")
    bucket_tag_ensure(s3, bucket_name, name_prefix)


def site_bucket_ensure(s3, bucket_name, region, name_prefix):
    """the private bucket of the site: index.html, read by the site distribution only."""
    bucket_ensure(s3, bucket_name, region)
    bucket_tag_ensure(s3, bucket_name, name_prefix)


def bucket_tag_ensure(s3, bucket_name, name_prefix):
    # the name of a bucket holds no '_', so the bucket of a test stack does
    # not carry its prefix letter for letter: the tag does
    step_try(
        f"tag the bucket {bucket_name} with its name prefix (identification only, nothing depends on it)",
        s3.put_bucket_tagging,
        Bucket=bucket_name,
        Tagging={"TagSet": [{"Key": "name-prefix", "Value": name_prefix}]},
    )


def share_bucket_policy_build(bucket_name, account_id, link_distribution_arn=None):
    """cloudfront reads share/ for a distribution of this account: the
    distribution of a share is made at run time, so its arn is not known
    here. the link page (link-page/) is read by its own distribution only,
    once that one is made. record/ and template/ are never read by cloudfront."""
    statement_list = [
        {
            "Sid": "CloudFrontReadShare",
            "Effect": "Allow",
            "Principal": {"Service": "cloudfront.amazonaws.com"},
            "Action": "s3:GetObject",
            "Resource": f"arn:aws:s3:::{bucket_name}/share/*",
            "Condition": {
                "StringEquals": {"AWS:SourceAccount": account_id},
                "ArnLike": {"AWS:SourceArn": f"arn:aws:cloudfront::{account_id}:distribution/*"},
            },
        }
    ]
    if link_distribution_arn:
        statement_list.append({
            "Sid": "CloudFrontReadLinkPage",
            "Effect": "Allow",
            "Principal": {"Service": "cloudfront.amazonaws.com"},
            "Action": "s3:GetObject",
            "Resource": f"arn:aws:s3:::{bucket_name}/{LINK_PAGE_PREFIX}/*",
            "Condition": {"StringEquals": {"AWS:SourceArn": link_distribution_arn}},
        })
    return {"Version": "2012-10-17", "Statement": statement_list}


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


# ---------------------------------------------------------------- role/lambda


def function_arn_get(names, region, account_id):
    """the arn the api function has, known before the function is made (the
    scheduler role and the config of the function itself name it)."""
    return f"arn:aws:lambda:{region}:{account_id}:function:{names['lambda_function']}"


def scheduler_role_arn_get(names, account_id):
    return f"arn:aws:iam::{account_id}:role/{names['scheduler_role']}"


def role_policy_link_statement_list(names, region, account_id, storage_function_arn):
    """what the public links add to the role of the function
    (doc_page_asset_impl.md#the-lambda-role): the rows of the link table; a
    route of the storage service asked at its peer door (its function
    invoked); the schedules of the group, and the role they run with handed
    to the scheduler, to nobody else."""
    arn_table_link = f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_link']}"
    return [
        {
            "Sid": "LinkTable",
            "Effect": "Allow",
            "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Query"],
            "Resource": [arn_table_link, f"{arn_table_link}/index/*"],
        },
        {
            "Sid": "StoragePeerDoor",
            "Effect": "Allow",
            "Action": ["lambda:InvokeFunction"],
            "Resource": storage_function_arn,
        },
        {
            "Sid": "LinkSchedules",
            "Effect": "Allow",
            "Action": ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule", "scheduler:GetSchedule"],
            "Resource": f"arn:aws:scheduler:{region}:{account_id}:schedule/{names['scheduler_group']}/*",
        },
        {
            "Sid": "SchedulerRolePass",
            "Effect": "Allow",
            "Action": ["iam:PassRole"],
            "Resource": scheduler_role_arn_get(names, account_id),
            "Condition": {"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}},
        },
    ]


def role_policy_build(names, region, account_id, storage_function_arn=None):
    """policy of the lambda execution role: cloudwatch logs; the user table
    of _0_auth_cognito, to find the user of a token and to add a person it
    does not know yet; the objects of the share bucket; the distributions
    of the account (one per share, made at run time: their ids are not known
    here); with storage_function_arn, what the public links need
    (role_policy_link_statement_list)."""
    arn_table_user = f"arn:aws:dynamodb:{region}:{account_id}:table/{names['table_user']}"
    arn_bucket = f"arn:aws:s3:::{names['bucket_share']}"
    return {
        "Version": "2012-10-17",
        "Statement": (role_policy_link_statement_list(names, region, account_id, storage_function_arn) if storage_function_arn else []) + [
            {
                "Sid": "Logs",
                "Effect": "Allow",
                "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                "Resource": "*",
            },
            {
                "Sid": "UserTable",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem"],
                "Resource": [arn_table_user, f"{arn_table_user}/index/*"],
            },
            {
                "Sid": "ShareBucketObjects",
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                "Resource": f"{arn_bucket}/*",
            },
            {
                "Sid": "ShareBucketList",
                "Effect": "Allow",
                "Action": ["s3:ListBucket"],
                "Resource": arn_bucket,
            },
            {
                "Sid": "ShareDistributions",
                "Effect": "Allow",
                "Action": [
                    "cloudfront:CreateDistribution*",
                    "cloudfront:TagResource",
                    "cloudfront:GetDistribution",
                    "cloudfront:GetDistributionConfig",
                    "cloudfront:UpdateDistribution",
                    "cloudfront:DeleteDistribution",
                    "cloudfront:CreateInvalidation",
                ],
                "Resource": f"arn:aws:cloudfront::{account_id}:distribution/*",
            },
        ],
    }


def api_role_ensure(iam, names, region, account_id, storage_function_arn=None):
    return lambda_role_ensure(iam, names["lambda_role"], role_policy_build(names, region, account_id, storage_function_arn))


def lambda_env_build(names, service_config):
    return {
        "BUCKET_SHARE": names["bucket_share"],
        "TABLE_USER": names["table_user"],
        "SERVICE_CONFIG": json.dumps(service_config, separators=(",", ":"), sort_keys=True),
    }


def lambda_zip_get(runtime):
    """the code of the function with the modules of /aws_utils/ it imports
    and the packages it needs beyond its runtime (PyYAML), installed for the
    platform of lambda into generated/lambda-dep (aws_utils dep_dir_ensure)."""
    dir_dep = dep_dir_ensure(DIR_GENERATED, LAMBDA_REQUIREMENT_LIST, runtime)
    return lambda_zip_build(DIR_BACKEND, LAMBDA_MODULE_PATH_LIST, dir_list_extra=[dir_dep])


def api_lambda_ensure(lambda_client, names, config, role_arn, service_config, assume_wait_sec=ROLE_ASSUME_WAIT_SEC):
    """service_config: config_gen.service_config_build(); the test hands a
    variant of it (small limits). the creation is tried again while lambda
    can not assume the role yet."""
    return lambda_function_ensure(
        lambda_client,
        names["lambda_function"],
        config["share"]["lambda"],
        role_arn,
        lambda_env_build(names, service_config),
        lambda_zip_get(config["share"]["lambda"]["runtime"]),
        assume_wait_sec=assume_wait_sec,
    )


# ------------------------------------------------------------------- http api


def http_api_routes_ensure(apigw, api_id, lambda_arn, issuer, client_id_list):
    """the jwt authorizer (access tokens of every app client of the user
    pool), the lambda behind every route, GET /status without a token."""
    authorizer_id = jwt_authorizer_ensure(apigw, api_id, issuer, client_id_list)
    integration_id = lambda_integration_ensure(apigw, api_id, lambda_arn)
    api_route_ensure(apigw, api_id, ROUTE_KEY_STATUS, integration_id, None)
    for route_key in ROUTE_KEY_LIST:
        api_route_ensure(apigw, api_id, route_key, integration_id, authorizer_id)
    for route_key in ROUTE_KEY_VISIT_LIST:
        api_route_ensure(apigw, api_id, route_key, integration_id, None)
    api_stage_ensure(apigw, api_id)


# ----------------------------------------------------------------------- site


def site_distribution_config_build(names, config, oac_id):
    """the site distribution in the one form of a distribution
    (distribution_config_build of aws_utils): the root of the site bucket."""
    region = config["aws"]["region_name"]
    price_class = config["share"]["cloudfront"]["price_class"]

    def config_build(caller_reference):
        return distribution_config_build(
            names["site_comment"], caller_reference, origin_domain_get(names["bucket_site"], region), "", oac_id, price_class,
        )

    return config_build


def site_distribution_ensure(cloudfront, names, config, oac_id):
    return distribution_ensure(
        cloudfront, names["site_comment"], site_distribution_config_build(names, config, oac_id),
        {"name-prefix": config["name_prefix"]},
    )


# ---------------------------------------------------------------------- links


def link_deploy_build(names, region, account_id, storage_gen, link_page, link_domain, is_scheduled):
    """what the deployment of the public links is made of, for the config of
    the function (config_gen.link_config_build): the function of the storage
    service, the role and the target of the schedules, the link page, and
    whether the schedule group is there (without it nothing is scheduled)."""
    return {
        "is_scheduled": bool(is_scheduled),
        "storage_function": storage_gen["lambda_function"],
        "scheduler_role_arn": scheduler_role_arn_get(names, account_id),
        "function_arn": function_arn_get(names, region, account_id),
        "page_url": f"https://{link_domain}/" if link_domain else "",
        "page_owner_ref": f"frontend:{link_page['drive_object_id']}",
    }


def link_table_ensure(dynamodb, table_name):
    table_ensure(dynamodb, table_name, LINK_TABLE_ATTRIBUTE_LIST, LINK_TABLE_KEY_SCHEMA, LINK_TABLE_GSI_LIST)
    table_ttl_ensure(dynamodb, table_name, LINK_TABLE_TTL_ATTRIBUTE)


def link_distribution_ensure(cloudfront, names, config, oac_id):
    """the one distribution every public link is opened through: the link
    page, link-page/ of the share bucket, in the one form of a distribution
    (distribution_config_build of aws_utils)."""
    region = config["aws"]["region_name"]
    price_class = config["share"]["cloudfront"]["price_class"]

    def config_build(caller_reference):
        return distribution_config_build(
            names["link_comment"], caller_reference, origin_domain_get(names["bucket_share"], region), f"/{LINK_PAGE_PREFIX}", oac_id, price_class,
        )

    return distribution_ensure(cloudfront, names["link_comment"], config_build, {"name-prefix": config["name_prefix"]})


# --------------------------------------------------------------------- delete


def distribution_id_list_find(cloudfront, names):
    """the site distribution, the one of the link page and every share
    distribution left, by their comments ({prefix}--site, {prefix}--link,
    {prefix}--share-{shareId})."""
    found_list = distribution_list_by_comment(
        cloudfront,
        lambda comment: comment in (names["site_comment"], names["link_comment"]) or comment.startswith(names["share_comment_prefix"]),
    )
    return [(item["Id"], item["Comment"]) for item in found_list]


def distributions_delete(cloudfront, names):
    found_list = distribution_id_list_find(cloudfront, names)
    if not found_list:
        print(f"no distribution with the comment {names['site_comment']}, {names['link_comment']} or {names['share_comment_prefix']}*")
        return []
    for distribution_id, comment in found_list:
        print(f"  found {distribution_id}: {comment}")
    print("  each is disabled, then deleted when cloudfront has deployed that (minutes)")
    return distribution_list_delete(cloudfront, [distribution_id for distribution_id, _comment in found_list])


def architecture_delete(config, names):
    delete_confirm(
        f"All doc page asset service AWS resources with prefix {config['name_prefix']!r} will be "
        "deleted: the site, every share with its distribution, every public link "
        "with its schedule, the link page, the buckets."
    )
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    logs = aws_client_make(config, "logs")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")
    dynamodb = aws_client_make(config, "dynamodb")
    scheduler = aws_client_make(config, "scheduler")

    step_try(f"delete the http api {names['http_api']}", http_api_delete, apigw, names["http_api"])
    step_try(
        f"delete the schedule group {names['scheduler_group']} with the schedules of the links", schedule_group_delete, scheduler, names["scheduler_group"],
        action_also_list=["scheduler:GetScheduleGroup", "scheduler:DeleteScheduleGroup"],
    )
    step_try(f"delete the role {names['scheduler_role']}", lambda_role_delete, iam, names["scheduler_role"])
    step_try(f"delete the table {names['table_link']}", table_delete, dynamodb, names["table_link"])
    step_try(f"delete the lambda {names['lambda_function']}", lambda_delete, lambda_client, names["lambda_function"])
    step_try(
        f"delete the log group of the lambda {names['lambda_function']} (it stays, with the logs it holds)",
        lambda_log_group_delete, logs, names["lambda_function"],
    )
    step_try(f"delete the role {names['lambda_role']}", lambda_role_delete, iam, names["lambda_role"])
    is_ok, left_list = step_try(
        "delete the distributions (the site, the link page, the shares)", distributions_delete, cloudfront, names,
        action_also_list=["cloudfront:GetDistributionConfig", "cloudfront:UpdateDistribution", "cloudfront:GetDistribution", "cloudfront:DeleteDistribution"],
    )
    if is_ok and not left_list:
        step_try(f"delete the origin access control {names['oac']}", oac_delete, cloudfront, names["oac"])
    else:
        print(f"origin access control {names['oac']} kept: a distribution may still name it; run again later")
    step_try(f"delete the bucket {names['bucket_share']} with its objects", bucket_delete, s3, names["bucket_share"])
    step_try(f"delete the bucket {names['bucket_site']} with its objects", bucket_delete, s3, names["bucket_site"])


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]
    share = config["share"]

    cognito_gen = cognito_gen_load()
    pool_id = cognito_gen["cognito"]["user_pool_id"]
    client_id_list = client_id_list_get(cognito_gen)
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    # the user table belongs to _0_auth_cognito (own name prefix), so its
    # actual name is read from that sub-project's generated config
    names["table_user"] = cognito_gen["user_table"]["table_name"]
    # the function behind the peer door of the storage service, and the ids of the link page
    storage_gen = storage_gen_load()
    link_page = link_page_ids_ensure()

    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")
    sts = aws_client_make(config, "sts")
    dynamodb = aws_client_make(config, "dynamodb")
    scheduler = aws_client_make(config, "scheduler")
    account_id = sts.get_caller_identity()["Account"]

    is_share_bucket_ok, _value = step_try(
        f"the share bucket {names['bucket_share']} with its cors, lifecycle and tag",
        share_bucket_ensure, s3, names["bucket_share"], region, config["name_prefix"],
    )
    is_site_bucket_ok, _value = step_try(
        f"the site bucket {names['bucket_site']}", site_bucket_ensure, s3, names["bucket_site"], region, config["name_prefix"],
    )
    is_oac_ok, oac_id = step_try(
        f"the origin access control {names['oac']}", oac_ensure, cloudfront, names["oac"],
        action_also_list=["cloudfront:CreateOriginAccessControl", "cloudfront:GetOriginAccessControlConfig", "cloudfront:UpdateOriginAccessControl"],
    )

    # the public links: their table, the distribution of the link page, the group of their
    # schedules and the role the scheduler invokes the function with
    is_link_table_ok, _value = step_try(
        f"the link table {names['table_link']} with its index and its time to live", link_table_ensure, dynamodb, names["table_link"],
        action_also_list=["dynamodb:DescribeTable", "dynamodb:CreateTable", "dynamodb:UpdateTable", "dynamodb:DescribeTimeToLive", "dynamodb:UpdateTimeToLive"],
    )
    link_id = link_domain = link_arn = None
    if is_oac_ok and is_share_bucket_ok:
        is_link_distribution_ok, link_distribution = step_try(
            f"the distribution of the link page {names['link_comment']}", link_distribution_ensure, cloudfront, names, config, oac_id,
            action_also_list=["cloudfront:CreateDistribution", "cloudfront:TagResource", "cloudfront:GetDistributionConfig",
                              "cloudfront:UpdateDistribution", "cloudfront:ListTagsForResource"],
        )
        if is_link_distribution_ok:
            link_id, link_domain, link_arn, _status = link_distribution
    if is_share_bucket_ok:
        step_try(
            "the policy of the share bucket (cloudfront of this account reads share/, the link distribution link-page/)",
            bucket_policy_ensure, s3, names["bucket_share"], share_bucket_policy_build(names["bucket_share"], account_id, link_arn),
        )
    is_group_ok, _value = step_try(
        f"the schedule group {names['scheduler_group']}", schedule_group_ensure, scheduler, names["scheduler_group"], {"name-prefix": config["name_prefix"]},
        # not scheduler:ListSchedules (check_deploy.py): aws judges it on schedule/*/*, never on a
        # group, so the policy printed for this resource would not allow it (doc_page_asset_impl.md
        # AssetShareAccountLevel)
        action_also_list=["scheduler:GetScheduleGroup", "scheduler:CreateScheduleGroup", "scheduler:TagResource", "scheduler:DeleteScheduleGroup"],
    )
    function_arn = function_arn_get(names, region, account_id)
    is_scheduler_role_ok, scheduler_role_arn = step_try(
        f"the scheduler role {names['scheduler_role']}", scheduler_role_ensure, iam, names["scheduler_role"], account_id, [function_arn],
        action_also_list=["iam:GetRole", "iam:CreateRole", "iam:PutRolePolicy"],
    )
    # without its table the function is deployed without the links: their routes answer -3.
    # without the schedule group (or the role of its schedules) the links are served and
    # nothing is scheduled: a link expires by the clock all the same, and its history says so
    # when the link is next written (doc/link-contract.md#expiry)
    is_link_ok = is_link_table_ok
    is_scheduled = is_group_ok and is_scheduler_role_ok
    link_deploy = link_deploy_build(names, region, account_id, storage_gen, link_page, link_domain, is_scheduled) if is_link_ok else None
    if not is_link_ok:
        print("the public links are left out of the function until the steps denied above are done")
    elif not is_scheduled:
        print("the public links are deployed without their schedules until the steps denied above are done: a link expires by the clock alone")

    is_role_ok, role_arn = step_try(
        f"the lambda role {names['lambda_role']}", api_role_ensure, iam, names, region, account_id,
        storage_gen["lambda_arn"] if is_link_ok else None,
    )
    lambda_arn = None
    if is_role_ok and is_oac_ok:
        service_config = service_config_build(config, cognito_gen, names, oac_id, link_deploy)
        _is_ok, lambda_arn = step_try(
            f"the lambda {names['lambda_function']}",
            api_lambda_ensure, lambda_client, names, config, role_arn, service_config, ROLE_ASSUME_WAIT_SEC,
        )

    is_api_ok, api = step_try(f"the http api {names['http_api']}", http_api_ensure, apigw, names["http_api"], CORS_CONFIG_API)
    api_id, api_endpoint = api if is_api_ok else (None, None)
    if is_api_ok and lambda_arn:
        is_route_ok, _value = step_try(
            "the authorizer, the lambda integration, the routes and the stage of the http api",
            http_api_routes_ensure, apigw, api_id, lambda_arn, issuer, client_id_list,
        )
        if is_route_ok:
            step_try(
                "the request rate limit of the http api",
                api_stage_throttle_ensure, apigw, api_id, share["throttle"],
            )
        step_try(
            "the permission of api gateway to invoke the lambda",
            lambda_invoke_permission_ensure, lambda_client, names["lambda_function"], region, account_id, api_id,
        )

    site_id = site_domain = site_arn = None
    if is_oac_ok and is_site_bucket_ok:
        is_site_ok, site = step_try(
            f"the site distribution {names['site_comment']}", site_distribution_ensure, cloudfront, names, config, oac_id,
            action_also_list=["cloudfront:CreateDistribution", "cloudfront:TagResource", "cloudfront:GetDistributionConfig",
                              "cloudfront:UpdateDistribution", "cloudfront:ListTagsForResource"],
        )
        if is_site_ok:
            site_id, site_domain, site_arn, _status = site
            step_try(
                "the policy of the site bucket (the site distribution reads it)",
                bucket_policy_ensure, s3, names["bucket_site"], site_bucket_policy_build(names["bucket_site"], site_arn),
            )

    config_gen = config_gen_load()
    config_gen[CONFIG_GEN_KEY] = {
        "api_endpoint": api_endpoint,
        "api_id": api_id,
        "lambda_function": names["lambda_function"],
        "lambda_arn": lambda_arn,
        "lambda_role": names["lambda_role"],
        "bucket_share": names["bucket_share"],
        "bucket_site": names["bucket_site"],
        "oac_name": names["oac"],
        "oac_id": oac_id,
        "site_distribution_id": site_id,
        "site_distribution_arn": site_arn,
        "site_domain": site_domain,
        "site_url": f"https://{site_domain}/" if site_domain else None,
        "table_user": names["table_user"],
        "cognito_issuer": issuer,
        "cognito_client_id_list": client_id_list,
        # the public links (doc/link-contract.md#on-aws)
        "table_link": names["table_link"],
        "scheduler_group": names["scheduler_group"],
        "scheduler_role": names["scheduler_role"],
        "scheduler_role_arn": scheduler_role_arn,
        "is_link_scheduled": bool(is_link_ok and is_scheduled),
        "storage_function": storage_gen["lambda_function"],
        "link_distribution_id": link_id,
        "link_distribution_arn": link_arn,
        "link_domain": link_domain,
        "link_url": f"https://{link_domain}/" if link_domain else None,
        "link_group_access_list": list(share["link"]["cognito"]["group_access_list"] or []),
    }
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml under {CONFIG_GEN_KEY}: api endpoint {api_endpoint}, site {site_domain}, link page {link_domain}")
    print(f"accepted app clients ({len(client_id_list)}): {', '.join(client_id_list)}")


def main():
    args = args_parse()
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)

    if args.delete == "all":
        architecture_delete(config, names)
    else:
        architecture_ensure(config, names)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
