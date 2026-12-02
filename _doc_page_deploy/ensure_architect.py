# ensure all aws resource instances of the deployment service, in dependency
# order:
#   the role of the service in the user pool (a group)
#   -> data table -> data bucket
#   -> the edge: its bucket, origin access control, key value store, function
#      (edge/edge-function.js, published), distribution, bucket policy
#   -> worker role -> worker function (one action each, tried once)
#   -> api role (it may start the worker) -> api function
#   -> http api (cors, jwt authorizer, routes, throttle)
#   -> the endpoints of the backend, gathered and kept for the service
#   -> the edge told what it answers (the maintenance door: /maintain/edge/sync)
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# what was made is saved to config_gen.yaml. the design of every resource is
# in @react-doc/backend_remote/aws/remote-deploy-aws.md; what the scripts are
# and the iam policy they need: doc_page_deploy_impl.md.
#
# the steps every service of the remote backend is made of are
# /aws_utils/service_architect_util.py; this script composes them and holds
# what is specific to this service: the edge, the door to the two services it
# stands on (run their ensure scripts first: their api functions are what it
# asks), the policies of its two roles, the lambda env.
#
# an aws call denied to the deploying iam user does not stop the script: it
# is recorded, the steps that do not depend on it go on, and the list is
# printed at the end with the iam statements to attach (exit code 2); then
# run again.
#
# ensure everything:            python3 ensure_architect.py
# delete everything:            python3 ensure_architect.py --delete all
# delete under an old prefix:   python3 ensure_architect.py --delete all --assume-prefix xxx

import json
import secrets
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    bucket_delete,
    bucket_ensure,
    bucket_policy_ensure,
    dep_dir_ensure,
    denied_report,
    distribution_ensure,
    distribution_find,
    distribution_list_delete,
    function_delete,
    function_ensure as edge_function_ensure,
    function_test,
    key_value_store_delete,
    key_value_store_ensure,
    lambda_role_ensure,
    lambda_zip_build,
    maintain_invoke,
    oac_delete,
    oac_ensure,
    step_try,
)
from config_gen import (
    SERVICE_KEY,
    CONFIG_KEY,
    DIR_BACKEND,
    DIR_GENERATED,
    LAMBDA_REQUIREMENT_LIST,
    PATH_EDGE_FUNCTION,
    PATH_MODULE_SHARED_LIST,
    SUB_NAME_CODE,
    SUB_NAME_VAULT,
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_gen_load,
    config_gen_save,
    config_load,
    names_build,
    peer_gen_load,
    service_config_build,
    sub_gen_load,
)

from aws_utils.service_architect_util import (
    access_group_list_ensure,
    access_role_list_of,
    access_text,
    shared_access_get,
    shared_config_env_build,
    statement_shared_config,
    architecture_delete,
    data_bucket_ensure,
    data_table_ensure,
    ensure_args_parse,
    function_ensure,
    http_api_service_ensure,
    policy_build,
    statement_bucket_list,
    statement_data_table,
    statement_logs,
    statement_peer_invoke,
    statement_user_table,
    statement_worker_start,
    worker_ensure,
)
from aws_utils.site_util import site_bucket_policy_build

sys.path.append(str(DIR_SELF.parent / "_doc_page_asset" / "backend"))
from share_cloudfront import distribution_config_build  # noqa: E402  /_doc_page_asset/backend/share_cloudfront.py

GROUP_DESCRIPTION = "A role the deployment service of the remote backend of react-doc serves (its access rules say with or without MFA)"
# what the contract answers to anybody (remote-deploy-contract.md#what-a-target-answers)
ROUTE_KEY_PUBLIC_LIST = ["GET /gate/info"]
# where the service reads the endpoints of the backend from (lambda_function.py)
KEY_ENDPOINT_LIST = "_system/endpoint-list.json"
# the endpoints of the backend a person may want a name for: the sub-project,
# its key in its config_gen.yaml, how it is called
ENDPOINT_SOURCE_LIST = [
    ("_doc_page_center", "", "Management center"),
    ("_doc_page_deploy", "doc_page_deploy", "Deployment"),
    ("_doc_page_vault", "doc_page_vault", "Vault"),
    ("_doc_page_code", "doc_page_code", "Code"),
    ("_doc_page_storage", "doc_page_storage", "Storage"),
    ("_doc_page_asset", "share", "Asset"),
    ("_0_auth_cognito", "account_service", "Account"),
]


# ----------------------------------------------------------------------- edge


def edge_distribution_config_build(names, region, oac_id, function_arn, price_class):
    """the distribution of the edge: one origin, the private edge bucket; the
    edge function at every viewer request, which says which object a request
    is answered with (so the distribution itself names no index file)."""

    def build(caller_reference):
        config = distribution_config_build(
            names["edge_distribution"], caller_reference, f"{names['bucket_edge']}.s3.{region}.amazonaws.com", "", oac_id, price_class,
        )
        config["DefaultRootObject"] = ""
        config["DefaultCacheBehavior"]["FunctionAssociations"] = {
            "Quantity": 1, "Items": [{"FunctionARN": function_arn, "EventType": "viewer-request"}],
        }
        return config

    return build


def edge_function_check(cloudfront, function_name):
    """the published function run at cloudfront on requests it must answer
    by itself: where nothing is (404), an address without its slash (301),
    the way in (the request goes on to the page of the way in)."""
    def event_build(uri):
        return {
            "version": "1.0", "context": {"eventType": "viewer-request"}, "viewer": {"ip": "192.0.2.1"},
            "request": {"method": "GET", "uri": uri, "querystring": {"doc": {"value": "x"}}, "headers": {"host": {"value": "edge.example"}}, "cookies": {}},
        }

    output = function_test(cloudfront, function_name, event_build("/nothing00000/"))
    if (output.get("response") or {}).get("statusCode") != 404:
        raise RuntimeError(f"the edge function answers an address nothing is at with {output}")
    output = function_test(cloudfront, function_name, event_build("/nothing00000"))
    if (output.get("response") or {}).get("statusCode") != 301:
        raise RuntimeError(f"the edge function answers an address without its slash with {output}")
    output = function_test(cloudfront, function_name, event_build("/nothing00000/__gate/"))
    if (output.get("request") or {}).get("uri") != "/_system/gate/index.html":
        raise RuntimeError(f"the edge function sends the way in to {output}")
    print("  run at cloudfront: 404 where nothing is, 301 to the slash, the way in: ok")


def edge_ensure(config, names, region):
    """the bucket, the origin access control, the key value store, the
    function and the distribution of the edge. returns what config_gen.yaml
    keeps of it, or None when a call was denied on the way."""
    s3 = aws_client_make(config, "s3")
    cloudfront = aws_client_make(config, "cloudfront")
    is_bucket_ok, _value = step_try(
        f"the edge bucket {names['bucket_edge']} (what the targets show)", data_bucket_ensure, s3, names["bucket_edge"], region, config["name_prefix"],
    )
    is_oac_ok, oac_id = step_try(f"the origin access control {names['edge_oac']}", oac_ensure, cloudfront, names["edge_oac"])
    is_store_ok, store = step_try(
        f"the key value store {names['edge_store']} (what the edge decides by)",
        key_value_store_ensure, cloudfront, names["edge_store"], "what the targets of the deployment service answer",
    )
    if not (is_bucket_ok and is_oac_ok and is_store_ok):
        return None
    store_id, store_arn = store
    is_function_ok, function_arn = step_try(
        f"the edge function {names['edge_function']}",
        edge_function_ensure, cloudfront, names["edge_function"], PATH_EDGE_FUNCTION.read_bytes(),
        "decides what a request of a target is answered with", store_arn,
    )
    if not is_function_ok:
        return None
    step_try("the edge function run at cloudfront on three requests", edge_function_check, cloudfront, names["edge_function"])
    is_ok, edge = step_try(
        f"the edge distribution {names['edge_distribution']}",
        distribution_ensure, cloudfront, names["edge_distribution"],
        edge_distribution_config_build(names, region, oac_id, function_arn, config[CONFIG_KEY]["edge"]["price_class"]),
        {"name-prefix": config["name_prefix"]},
    )
    if not is_ok:
        return None
    edge_id, edge_domain, edge_arn, _status = edge
    step_try(
        "the policy of the edge bucket (the edge distribution reads it)",
        bucket_policy_ensure, s3, names["bucket_edge"], site_bucket_policy_build(names["bucket_edge"], edge_arn),
    )
    return {
        "bucket_edge": names["bucket_edge"],
        "edge_distribution_id": edge_id,
        "edge_distribution_arn": edge_arn,
        "edge_domain": edge_domain,
        "edge_url": f"https://{edge_domain}",
        "edge_store_id": store_id,
        "edge_store_arn": store_arn,
        "edge_function": names["edge_function"],
        "edge_function_arn": function_arn,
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


# ------------------------------------------------------------------ endpoints


def endpoint_list_build(region, self_gen):
    """what of the backend has a generated address: the site of every portal,
    the api of every service, read from the config_gen.yaml their ensure
    scripts wrote. the deployment service lists them, and gives one a name of
    a domain (remote-deploy-contract.md#addresses-and-domains)."""
    endpoint_list = []
    for sub_name, config_key, label in ENDPOINT_SOURCE_LIST:
        gen = self_gen if sub_name == DIR_SELF.name else sub_gen_load(sub_name)
        word = sub_name.split("_")[-1]
        site = gen.get("site") or {}
        if site.get("site_distribution_id"):
            endpoint_list.append({
                "endpointId": f"site-{word}", "kind": "site", "label": f"{label} portal", "group": "portal", "url": site.get("site_url") or "",
                "ref": {"distributionId": site["site_distribution_id"]},
            })
        api = gen.get(config_key) or {} if config_key else {}
        if api.get("api_id") and api.get("api_endpoint"):
            endpoint_list.append({
                "endpointId": f"api-{word}", "kind": "api", "label": f"{label} service", "group": "api", "url": f"{api['api_endpoint']}/",
                "ref": {"apiId": api["api_id"], "region": region},
            })
    return endpoint_list


# -------------------------------------------------------------- roles/lambdas


def statement_edge_store(store_arn):
    """the entries of the key value store of the edge."""
    return {
        "Sid": "EdgeStore",
        "Effect": "Allow",
        "Action": [
            "cloudfront-keyvaluestore:DescribeKeyValueStore", "cloudfront-keyvaluestore:GetKey", "cloudfront-keyvaluestore:ListKeys",
            "cloudfront-keyvaluestore:PutKey", "cloudfront-keyvaluestore:DeleteKey", "cloudfront-keyvaluestore:UpdateKeys",
        ],
        "Resource": store_arn,
    }


def statement_domain_list(region, account_id, distribution_arn_list):
    """what attaching a domain takes: the records of a hosted zone, a
    certificate, the names the distributions of the backend answer to, the
    custom domains of its apis. given only when the config turns domains on."""
    return [
        {"Sid": "DomainZoneList", "Effect": "Allow", "Action": ["route53:ListHostedZonesByName", "route53:GetChange"], "Resource": "*"},
        {
            "Sid": "DomainRecords", "Effect": "Allow",
            "Action": ["route53:ChangeResourceRecordSets", "route53:ListResourceRecordSets"], "Resource": "arn:aws:route53:::hostedzone/*",
        },
        {
            "Sid": "DomainCertificate", "Effect": "Allow",
            "Action": ["acm:RequestCertificate", "acm:DescribeCertificate", "acm:ListCertificates", "acm:AddTagsToCertificate"], "Resource": "*",
        },
        {
            "Sid": "DomainDistribution", "Effect": "Allow",
            "Action": ["cloudfront:GetDistribution", "cloudfront:GetDistributionConfig", "cloudfront:UpdateDistribution"],
            "Resource": distribution_arn_list,
        },
        {
            "Sid": "DomainApi", "Effect": "Allow", "Action": ["apigateway:GET", "apigateway:POST", "apigateway:DELETE", "apigateway:PATCH"],
            "Resource": [f"arn:aws:apigateway:{region}::/domainnames", f"arn:aws:apigateway:{region}::/domainnames/*"],
        },
    ]


def data_statement_list(names, region, account_id, edge, peer_arn_list, is_scan=False):
    """what both functions do: the rows of the data table, the objects of the
    data bucket and of the edge bucket, the entries of the edge, the door of
    the two services this one stands on."""
    return (
        [statement_logs(), statement_data_table(names["table_data"], region, account_id, is_scan)]
        + statement_shared_config(region, account_id)
        + statement_bucket_list(names["bucket_data"], "DataBucket")
        + statement_bucket_list(names["bucket_edge"], "EdgeBucket")
        + [statement_edge_store(edge["edge_store_arn"]), statement_peer_invoke(peer_arn_list)]
    )


def lambda_env_build(names, service_config, edge, peer_by_sub, gate_secret, is_domain_on, name_prefix):
    return dict({
        "TABLE_DATA": names["table_data"],
        "BUCKET_DATA": names["bucket_data"],
        "BUCKET_EDGE": names["bucket_edge"],
        "TABLE_USER": names["table_user"],
        "FUNCTION_WORKER": names["worker_function"],
        "FUNCTION_CODE": peer_by_sub[SUB_NAME_CODE]["api_function"],
        "FUNCTION_VAULT": peer_by_sub[SUB_NAME_VAULT]["api_function"],
        "EDGE_STORE_ARN": edge["edge_store_arn"],
        "EDGE_URL": edge["edge_url"],
        "EDGE_DISTRIBUTION_ID": edge["edge_distribution_id"],
        "GATE_SECRET": gate_secret,
        "ENDPOINT_KEY": KEY_ENDPOINT_LIST,
        "DOMAIN_IS_ON": "1" if is_domain_on else "0",
        "NAME_PREFIX": name_prefix,
        "SERVICE_CONFIG": json.dumps(service_config, separators=(",", ":"), sort_keys=True),
    }, **shared_config_env_build())


def gate_secret_get(lambda_client, function_name):
    """the secret the tokens of the way in are signed with: the one the api
    function has already, so a cookie given before this run still holds; a
    new one when the function is not there yet."""
    try:
        env = lambda_client.get_function_configuration(FunctionName=function_name).get("Environment", {}).get("Variables", {})
    except lambda_client.exceptions.ResourceNotFoundException:
        env = {}
    return env.get("GATE_SECRET") or secrets.token_hex(32)


def service_zip_build(config):
    """the one zip both functions run: the backend, the standalone modules
    it shares with other services, and its packages."""
    dir_dep = dep_dir_ensure(DIR_GENERATED, LAMBDA_REQUIREMENT_LIST, config[CONFIG_KEY]["lambda"]["worker"]["runtime"])
    return lambda_zip_build(DIR_BACKEND, PATH_MODULE_SHARED_LIST, [dir_dep])


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]
    service = config[CONFIG_KEY]
    is_domain_on = bool(service["domain"]["is_on"])

    cognito_gen = cognito_gen_load()
    pool_id = cognito_gen["cognito"]["user_pool_id"]
    client_id_list = client_id_list_get(cognito_gen)
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    names["table_user"] = cognito_gen["user_table"]["table_name"]
    service_config = service_config_build(config, cognito_gen)
    # the two services this one stands on: their api functions are the door it asks them at
    peer_by_sub = {sub_name: peer_gen_load(sub_name) for sub_name in (SUB_NAME_CODE, SUB_NAME_VAULT)}
    peer_arn_list = [peer_by_sub[sub_name]["api_function_arn"] for sub_name in (SUB_NAME_CODE, SUB_NAME_VAULT)]

    cognito = aws_client_make(config, "cognito-idp")
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")
    sts = aws_client_make(config, "sts")
    account_id = sts.get_caller_identity()["Account"]

    # the rules that hold: those of the shared config when the deployment has one, else those of this config
    access = shared_access_get(config, SERVICE_KEY) or service_config["access"]
    access_group_list_ensure(cognito, pool_id, access_role_list_of(access), GROUP_DESCRIPTION)
    step_try(f"the data table {names['table_data']}", data_table_ensure, dynamodb, names["table_data"])
    step_try(
        f"the data bucket {names['bucket_data']} with its lifecycle",
        data_bucket_ensure, s3, names["bucket_data"], region, config["name_prefix"],
    )
    edge = edge_ensure(config, names, region)
    if edge is None:
        print("the edge could not be ensured: the functions and the api wait for it")
        return

    zip_bytes = service_zip_build(config)
    print(f"deployment zip of both functions: {len(zip_bytes)} bytes")
    gate_secret = gate_secret_get(lambda_client, names["api_function"])
    env = lambda_env_build(names, service_config, edge, peer_by_sub, gate_secret, is_domain_on, config["name_prefix"])

    config_gen = config_gen_load()
    endpoint_list = endpoint_list_build(region, dict(config_gen, **{CONFIG_KEY: dict(config_gen.get(CONFIG_KEY) or {})}))
    distribution_arn_list = [edge["edge_distribution_arn"]] + [
        f"arn:aws:cloudfront::{account_id}:distribution/{one['ref']['distributionId']}" for one in endpoint_list if one["kind"] == "site"
    ]
    domain_statement_list = statement_domain_list(region, account_id, distribution_arn_list) if is_domain_on else []

    is_worker_role_ok, worker_role_arn = step_try(
        f"the worker role {names['worker_role']}", lambda_role_ensure, iam, names["worker_role"],
        policy_build(data_statement_list(names, region, account_id, edge, peer_arn_list) + domain_statement_list),
    )
    worker_arn = None
    if is_worker_role_ok:
        _is_ok, worker_arn = step_try(
            f"the worker lambda {names['worker_function']}",
            worker_ensure, lambda_client, names["worker_function"], service["lambda"]["worker"], worker_role_arn, env, zip_bytes,
        )
    is_api_role_ok, api_role_arn = step_try(
        f"the api role {names['api_role']}", lambda_role_ensure, iam, names["api_role"],
        # of the domain statements only the first: the api function looks a hosted zone up before it starts the action
        policy_build(data_statement_list(names, region, account_id, edge, peer_arn_list, is_scan=True) + [
            statement_user_table(names["table_user"], region, account_id),
            statement_worker_start(names["worker_function"], region, account_id),
        ] + domain_statement_list[:1]),
    )
    lambda_arn = None
    if is_api_role_ok:
        _is_ok, lambda_arn = step_try(
            f"the api lambda {names['api_function']}",
            function_ensure, lambda_client, names["api_function"], service["lambda"]["api"], api_role_arn, env, zip_bytes,
        )

    api_id, api_endpoint = http_api_service_ensure(
        apigw, lambda_client, names["http_api"], names["api_function"], lambda_arn, region, account_id, issuer, client_id_list,
        service["throttle"], ROUTE_KEY_PUBLIC_LIST,
    )

    config_gen[CONFIG_KEY] = dict(
        edge,
        api_endpoint=api_endpoint,
        api_id=api_id,
        api_function=names["api_function"],
        api_function_arn=lambda_arn,
        api_role=names["api_role"],
        worker_function=names["worker_function"],
        worker_function_arn=worker_arn,
        worker_role=names["worker_role"],
        table_data=names["table_data"],
        bucket_data=names["bucket_data"],
        table_user=names["table_user"],
        access=access,
        is_domain_on=is_domain_on,
        cognito_issuer=issuer,
        cognito_client_id_list=client_id_list,
        peer_function_code=peer_by_sub[SUB_NAME_CODE]["api_function"],
        peer_function_vault=peer_by_sub[SUB_NAME_VAULT]["api_function"],
    )
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: api endpoint {api_endpoint}, edge {edge['edge_url']}")

    # the endpoints of the backend as they are now (this service among them), kept where the service reads them
    endpoint_list = endpoint_list_build(region, config_gen)
    step_try(
        f"the endpoints of the backend kept for the service ({len(endpoint_list)}: {', '.join(one['endpointId'] for one in endpoint_list)})",
        s3.put_object, Bucket=names["bucket_data"], Key=KEY_ENDPOINT_LIST, Body=json.dumps(endpoint_list, indent=1).encode("utf-8"),
        ContentType="application/json",
    )
    if lambda_arn:
        def edge_sync():
            answer = maintain_invoke(lambda_client, names["api_function"], "", "POST", "/maintain/edge/sync", {})
            if answer.get("code") != 0:
                raise SystemExit(f"the edge was not told what it answers: {answer}")
            print(f"the edge holds {answer['data']['entryCount']} entries (the secret of the way in among them)")

        step_try("the edge told what it answers (the maintenance door of the api function)", edge_sync)
    print(f"accepted app clients ({len(client_id_list)}): {', '.join(client_id_list)}")
    print(f"who is served ({'the shared config' if shared_access_get(config, SERVICE_KEY) else 'the config of this sub-project'}): {access_text(access)}"
          + ("" if is_domain_on else "; it attaches no domains (domain.is_on)"))


def main():
    args = ensure_args_parse("ensure or delete the deployment service architecture")
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)

    if args.delete == "all":
        architecture_delete(
            config, names,
            f"All deployment service AWS resources with prefix {config['name_prefix']!r} will be deleted, with every "
            "environment, deployment, build and target the service holds, and the edge: every address of a target "
            "stops answering. The site of its portal is removed by ensure_frontend.py --delete; the group of the "
            "user pool stays (the code and vault services ask for it too).",
            bucket_key_list=("bucket_data",),
        )
        edge_delete(config, names)
    else:
        architecture_ensure(config, names)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
