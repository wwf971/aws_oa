# the backend service subsystem in lambda: how the subsystem is made of what aws gives it.
# the door itself (an event of api gateway -> a request, an action event ->
# the worker, the maintenance door, the door between subsystems, the one
# response format, gzip) is the one every service of the remote backend has:
# /aws_utils/lambda_door_util.py, zipped in beside this file. both functions
# of the deployment run this code:
#
#   the api function       behind an api gateway http api. an event of it is one
#                          request of service_subsystem.ServiceSubsystem (every route of
#                          @react-doc/backend_remote/service/doc/remote-service-contract.md).
#                          invoked directly: the maintenance door (a script of a
#                          sub-project registering its template), and the door between
#                          subsystems (a provider asking an infra service by its name)
#   the worker function    started by the api function for one job (an async api of a
#                          service): it asks the provider and waits as long as a job may
#                          take. its event is { "kind": "action", userId, actionId }
#
# a provider is asked by invoking its function (service_gate.ProviderGate, the
# kind "lambda"). which functions the subsystem may invoke is said by each
# provider itself: a permission on its own function for the two roles of the
# subsystem (/aws_utils/service_register_util.py). the subsystem names no provider.
#
# environment:
#   TABLE_DATA        the table of the subsystem
#   TABLE_USER        the user table of _0_auth_cognito (token subject -> user id; the
#                     profile row is read for every request: disabled, MFA, allowances)
#   SERVICE_CONFIG    json: the limits, the user pool, the access rules, how long a
#                     provider is waited for (config_gen.service_config_build)
#   FUNCTION_WORKER   the name of the worker function (the api function starts it)
#   TABLE_CONFIG      the table of the shared config of the deployment (/_doc_page_config),
#                     when it has one: who the subsystem serves is read from there

import json
import os

from lambda_door_util import WorkerRunner, door_build

# what a client of lambda waits beyond what the subsystem lets a provider take
READ_MARGIN_SEC = 1


def service_make():
    """the subsystem over the table of the deployment, with a gate to the functions of providers."""
    import boto3
    from botocore.config import Config

    from id_util import id_ms48_generate
    from service_gate import ProviderGate
    from service_subsystem import ServiceSubsystem
    from shared_config_util import shared_config_from_env
    from storage_db import Db
    from user_identity_util import claims_group_list, user_resolve

    table_user = os.environ["TABLE_USER"]
    service_config = json.loads(os.environ["SERVICE_CONFIG"])
    # the user table is read with a low level client, as user_identity_util
    # expects; the rows of the subsystem with the client of a resource, which
    # takes and answers plain python values
    dynamodb_client = boto3.client("dynamodb")
    dynamodb_resource_client = boto3.resource("dynamodb").meta.client

    def provider_client_make(timeout_sec):
        # a provider is asked once: a call that was sent is never sent again by the client
        return boto3.client("lambda", config=Config(read_timeout=timeout_sec + READ_MARGIN_SEC, connect_timeout=5, retries={"max_attempts": 0}))

    return ServiceSubsystem(
        Db(dynamodb_resource_client, os.environ["TABLE_DATA"]),
        service_config,
        role_list_get=claims_group_list,
        user_get=lambda claims: user_resolve(dynamodb_client, table_user, claims),
        id_make=id_ms48_generate,
        runner=WorkerRunner(boto3.client("lambda"), os.environ["FUNCTION_WORKER"]),
        provider_gate=ProviderGate(
            provider_client_make(int(service_config["provider"]["timeoutSec"])),
            provider_client_make(int(service_config["provider"]["timeoutJobSec"])),
        ),
        shared_config=shared_config_from_env(dynamodb_client),
    )


lambda_handler = door_build(service_make)
