# the code service in lambda: how the service is made of what aws gives it.
# the door itself (an event of api gateway -> a request, an action event ->
# the worker, the one response format, gzip) is the one every service of the
# remote backend has: /aws_utils/lambda_door_util.py, zipped in beside this
# file. both functions of the deployment run this code:
#
#   the api function       behind an api gateway http api. an event of it is
#                          one request of code_service.CodeService (every
#                          route of the code contract,
#                          @react-doc/backend_remote/code/doc/remote-code-contract.md)
#   the worker function    started by the api function for one action (a
#                          repository fetched, a commit taken out, a commit
#                          parsed): work that takes longer than a request may.
#                          its event is { "kind": "action", userId, actionId }
#
# environment:
#   TABLE_DATA        the table of the service
#   BUCKET_DATA       the bucket of the service
#   TABLE_USER        the user table of _0_auth_cognito (token subject -> user id;
#                     the profile row is read for every request: disabled, MFA)
#   SERVICE_CONFIG    json: the limits, the user pool, the role asked for, the
#                     hosts repositories are fetched from (config_gen.service_config_build)
#   FUNCTION_WORKER   the name of the worker function (the api function starts it)
#   TABLE_CONFIG      the table of the shared config of the deployment (/_doc_page_config),
#                     when it has one: who the service serves is read from there

import json
import os

from lambda_door_util import WorkerRunner, door_build


def service_make():
    """the service over the table and the bucket of the deployment."""
    import boto3
    from botocore.config import Config

    from code_service import CodeService
    from code_store import CodeBucket, Db
    from id_util import id_generate, id_ms48_generate
    from shared_config_util import shared_config_from_env
    from user_identity_util import claims_group_list, user_resolve

    table_user = os.environ["TABLE_USER"]
    # the user table is read with a low level client, as user_identity_util
    # expects; the rows of the service with the client of a resource, which
    # takes and answers plain python values
    dynamodb_client = boto3.client("dynamodb")
    dynamodb_resource_client = boto3.resource("dynamodb").meta.client
    s3_client = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    return CodeService(
        Db(dynamodb_resource_client, os.environ["TABLE_DATA"]),
        CodeBucket(s3_client, os.environ["BUCKET_DATA"]),
        json.loads(os.environ["SERVICE_CONFIG"]),
        role_list_get=claims_group_list,
        user_get=lambda claims: user_resolve(dynamodb_client, table_user, claims),
        id_make=id_ms48_generate,
        id_random_make=id_generate,
        runner=WorkerRunner(boto3.client("lambda"), os.environ["FUNCTION_WORKER"]),
        shared_config=shared_config_from_env(dynamodb_client),
    )


lambda_handler = door_build(service_make)
