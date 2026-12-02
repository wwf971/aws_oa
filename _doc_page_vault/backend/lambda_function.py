# the vault service in lambda: how the service is made of what aws gives it.
# the door itself (an event of api gateway -> a request, an action event ->
# the worker, a maintenance event -> the maintenance door, the one response
# format, gzip) is the one every service of the remote backend has:
# /aws_utils/lambda_door_util.py, zipped in beside this file. both functions
# of the deployment run this code:
#
#   the api function       behind an api gateway http api. an event of it is
#                          one request of vault_service.VaultService (every
#                          route of the vault contract,
#                          @react-doc/backend_remote/vault/doc/remote-vault-contract.md).
#                          invoked directly with { kind: "maintain", … } it is
#                          the maintenance door (../vault_maintain.py)
#   the worker function    started by the api function for one action (an
#                          import, a snapshot, a restore, a removal): work that
#                          takes longer than a request may. its event is
#                          { "kind": "action", userId, actionId }
#
# environment:
#   TABLE_DATA        the table of the service
#   BUCKET_DATA       the bucket of what the vault keeps
#   BUCKET_TRANSFER   the bucket of what a page sends before it is taken in
#   TABLE_USER        the user table of _0_auth_cognito (token subject -> user id;
#                     the profile row is read for every request: disabled, MFA)
#   SERVICE_CONFIG    json: the limits, the user pool, the role asked for
#                     (config_gen.service_config_build)
#   FUNCTION_WORKER   the name of the worker function (the api function starts it)
#   TABLE_CONFIG      the table of the shared config of the deployment (/_doc_page_config),
#                     when it has one: who the service serves is read from there

import json
import os

from lambda_door_util import WorkerRunner, door_build


def service_make():
    """the service over the table and the buckets of the deployment."""
    import boto3
    from botocore.config import Config

    from id_util import id_generate, id_ms48_generate
    from shared_config_util import shared_config_from_env
    from user_identity_util import claims_group_list, profile_get, user_resolve, user_role_list_from_pool
    from vault_service import VaultService
    from vault_store import VaultBucket, VaultDb

    table_user = os.environ["TABLE_USER"]
    # the user table is read with a low level client, as user_identity_util
    # expects; the rows of the service with the client of a resource, which
    # takes and answers plain python values
    dynamodb_client = boto3.client("dynamodb")
    dynamodb_resource_client = boto3.resource("dynamodb").meta.client
    s3_client = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}, max_pool_connections=32))
    service_config = json.loads(os.environ["SERVICE_CONFIG"])
    service = VaultService(
        VaultDb(dynamodb_resource_client, os.environ["TABLE_DATA"]),
        VaultBucket(s3_client, os.environ["BUCKET_DATA"]),
        VaultBucket(s3_client, os.environ["BUCKET_TRANSFER"]),
        service_config,
        role_list_get=claims_group_list,
        user_get=lambda claims: user_resolve(dynamodb_client, table_user, claims),
        id_make=id_ms48_generate,
        id_random_make=id_generate,
        runner=WorkerRunner(boto3.client("lambda"), os.environ["FUNCTION_WORKER"]),
        shared_config=shared_config_from_env(dynamodb_client),
    )
    # the key door: the account of a key read from the user table, its roles from the user pool now
    pool_id = (service_config.get("auth") or {}).get("userPoolId")
    if pool_id:
        cognito_client = boto3.client("cognito-idp")
        service.key_door_set(
            lambda user_id: profile_get(dynamodb_client, table_user, user_id),
            lambda user: user_role_list_from_pool(cognito_client, pool_id, user.get("username") or ""),
        )
    return service


lambda_handler = door_build(service_make)
