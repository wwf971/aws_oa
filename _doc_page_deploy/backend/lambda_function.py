# the deployment service in lambda: how the service is made of what aws gives
# it. the door itself (an event of api gateway -> a request, an action event
# -> the worker, a maintenance event -> the maintenance door, a peer event ->
# the door between subsystems, the one response format, gzip) is the one every
# service of the remote backend has: /aws_utils/lambda_door_util.py, zipped in
# beside this file. both functions of the deployment run this code:
#
#   the api function       behind an api gateway http api. an event of it is
#                          one request of deploy_service.DeployService (every
#                          route of the deployment contract,
#                          @react-doc/backend_remote/deploy/doc/remote-deploy-contract.md).
#                          invoked directly with { kind: "maintain", … } it is
#                          the maintenance door: a builder asks for work there
#                          (../builder_run.py), a script asks any route
#                          (../deploy_maintain.py)
#   the worker function    started by the api function for one action (the
#                          source of a build read from the vault, a bundle
#                          placed at a target, a target removed, a domain
#                          attached). its event is { "kind": "action", userId, actionId }
#
# environment:
#   TABLE_DATA          the table of the service
#   BUCKET_DATA         the bucket of sources and bundles
#   BUCKET_EDGE         the bucket of what the targets show (the origin of the edge)
#   TABLE_USER          the user table of _0_auth_cognito
#   SERVICE_CONFIG      json: the limits, the user pool, the roles asked for
#                       (config_gen.service_config_build)
#   FUNCTION_WORKER     the name of the worker function (the api function starts it)
#   FUNCTION_CODE       the api function of the code service  } the door between
#   FUNCTION_VAULT      the api function of the vault service } subsystems
#   EDGE_STORE_ARN      the key value store the edge function reads
#   EDGE_URL            where the edge is reached (https://{its distribution})
#   EDGE_DISTRIBUTION_ID   the distribution of the edge
#   GATE_SECRET         what the tokens of the way in are signed with
#   ENDPOINT_KEY        the object of the data bucket that lists what of the
#                       backend has a generated address (written by
#                       ../ensure_architect.py: it is longer than the
#                       environment of a function holds)
#   DOMAIN_IS_ON        "1": the service attaches domains (its roles may)
#   NAME_PREFIX         the name prefix of the sub-project (a tag of what it makes)
#   TABLE_CONFIG      the table of the shared config of the deployment (/_doc_page_config),
#                     when it has one: who the service serves is read from there

import json
import os

from lambda_door_util import WorkerRunner, door_build

# cloudfront takes certificates of this region only
REGION_CERTIFICATE = "us-east-1"
# what a peer answers within: the api function of another service has 29 sec
PEER_READ_TIMEOUT_SEC = 60


def service_make():
    """the service over the table, the stores, the peers and the edge of the deployment."""
    import boto3
    from botocore.config import Config

    from deploy_service import DeployService
    from deploy_store import AwsDomainHost, DeployBucket, DeployDb, HttpTransfer, KvsEdge, LambdaPeer
    from id_util import id_generate, id_ms48_generate
    from shared_config_util import shared_config_from_env
    from user_identity_util import claims_group_list, user_resolve

    table_user = os.environ["TABLE_USER"]
    dynamodb_client = boto3.client("dynamodb")
    dynamodb_resource_client = boto3.resource("dynamodb").meta.client
    s3_client = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}, max_pool_connections=32))
    lambda_client = boto3.client("lambda", config=Config(read_timeout=PEER_READ_TIMEOUT_SEC, retries={"max_attempts": 2}))
    edge = KvsEdge(
        boto3.client("cloudfront-keyvaluestore"), os.environ["EDGE_STORE_ARN"], os.environ["EDGE_URL"].rstrip("/"),
        os.environ["GATE_SECRET"].encode("ascii"),
    )
    domain_host = None
    if os.environ.get("DOMAIN_IS_ON") == "1":
        domain_host = AwsDomainHost(
            boto3.client("route53"), boto3.client("acm", region_name=REGION_CERTIFICATE), boto3.client("cloudfront"),
            boto3.client("apigatewayv2"), os.environ["EDGE_DISTRIBUTION_ID"], {"name-prefix": os.environ.get("NAME_PREFIX", "")},
        )
    bucket = DeployBucket(s3_client, os.environ["BUCKET_DATA"])
    endpoint_data = bucket.get(os.environ["ENDPOINT_KEY"]) if os.environ.get("ENDPOINT_KEY") else None
    return DeployService(
        DeployDb(dynamodb_resource_client, os.environ["TABLE_DATA"]),
        bucket,
        DeployBucket(s3_client, os.environ["BUCKET_EDGE"]),
        json.loads(os.environ["SERVICE_CONFIG"]),
        role_list_get=claims_group_list,
        user_get=lambda claims: user_resolve(dynamodb_client, table_user, claims),
        id_make=id_ms48_generate,
        id_random_make=id_generate,
        runner=WorkerRunner(boto3.client("lambda"), os.environ["FUNCTION_WORKER"]),
        shared_config=shared_config_from_env(dynamodb_client),
        peer_code=LambdaPeer(lambda_client, os.environ["FUNCTION_CODE"]),
        peer_vault=LambdaPeer(lambda_client, os.environ["FUNCTION_VAULT"]),
        transfer=HttpTransfer(),
        edge=edge,
        domain_host=domain_host,
        endpoint_list=json.loads(endpoint_data) if endpoint_data else [],
    )


lambda_handler = door_build(service_make)
