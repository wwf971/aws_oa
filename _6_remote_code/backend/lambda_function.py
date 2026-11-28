# the code service in lambda. this file is the door only, and it is the door
# of both functions of the deployment, which run the same code:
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
#   lambda_handler(event)
#     -> an action event                      service.action_run(userId, actionId)
#     -> else a request of api gateway:
#          method, path, query, json body, the claims of the token (the jwt
#          authorizer has checked it; GET /status has none), the headers
#          -> service.request(...)            -> (http status, { code, message, data })
#          -> the response: json, gzip when the caller takes it and the answer is long
#
# ONE RESPONSE FORMAT. the body of every response made here is one json
# object { code, message, data }: a success, a refusal, an unknown route, a
# body that is not json, and a failure nobody foresaw. the whole handler runs
# inside a catch-all, and so does the making of the service itself: the error
# shape of the lambda runtime never leaves.
#
# cors is answered by api gateway (its cors configuration), not here.
#
# environment:
#   TABLE_DATA        the table of the service
#   BUCKET_DATA       the bucket of the service
#   TABLE_USER        the user table of _0_auth_cognito (token subject -> user id;
#                     the profile row is read for every request: disabled, MFA)
#   SERVICE_CONFIG    json: the limits, the user pool, the role asked for, the
#                     hosts repositories are fetched from (config_gen.service_config_build)
#   FUNCTION_WORKER   the name of the worker function (the api function starts it)

import base64
import gzip
import json
import os
import traceback

GZIP_SIZE_MIN = 2048
# what a lambda may answer is 6 MB; the answer is refused before that
ANSWER_SIZE_MAX = 5800000
EVENT_KIND_ACTION = "action"

# the code and the http status of a failure of the service itself (said here
# too, since this file must answer even when code_service cannot be loaded)
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500

_service = None


class WorkerRunner:
    """how an action is started on aws: the worker function invoked without
    waiting for it (InvocationType Event). its ensure script sets it to be
    tried once: an action is taken once, and a second delivery finds it taken."""

    def __init__(self, lambda_client, function_name):
        self.lambda_client = lambda_client
        self.function_name = function_name

    def start(self, user_id, action_id):
        self.lambda_client.invoke(
            FunctionName=self.function_name,
            InvocationType="Event",
            Payload=json.dumps({"kind": EVENT_KIND_ACTION, "userId": user_id, "actionId": action_id}).encode("utf-8"),
        )


def service_get():
    """the service, made on the first event of an execution environment and
    kept. made here and not when the module is loaded, so a failure of it (a
    missing environment variable, a module that does not load) is answered in
    the response format like any other."""
    global _service
    if _service is not None:
        return _service

    import boto3
    from botocore.config import Config

    from code_service import CodeService
    from code_store import CodeBucket, Db
    from id_util import id_generate, id_ms48_generate
    from user_identity_util import claims_group_list, user_resolve

    table_user = os.environ["TABLE_USER"]
    # the user table is read with a low level client, as user_identity_util
    # expects; the rows of the service with the client of a resource, which
    # takes and answers plain python values
    dynamodb_client = boto3.client("dynamodb")
    dynamodb_resource_client = boto3.resource("dynamodb").meta.client
    s3_client = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    _service = CodeService(
        Db(dynamodb_resource_client, os.environ["TABLE_DATA"]),
        CodeBucket(s3_client, os.environ["BUCKET_DATA"]),
        json.loads(os.environ["SERVICE_CONFIG"]),
        role_list_get=claims_group_list,
        user_get=lambda claims: user_resolve(dynamodb_client, table_user, claims),
        id_make=id_ms48_generate,
        id_random_make=id_generate,
        runner=WorkerRunner(boto3.client("lambda"), os.environ["FUNCTION_WORKER"]),
    )
    return _service


def lambda_handler(event, context):
    if isinstance(event, dict) and event.get("kind") == EVENT_KIND_ACTION:
        return action_answer(event)
    header_dict = {}
    try:
        header_dict = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
        return response_build(*request_answer(event, header_dict), header_dict)
    except Exception as error:  # a failure of the service itself, not of the request
        traceback.print_exc()
        return response_build(
            HTTP_STATUS_FAILURE,
            {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"},
            {},
        )


def action_answer(event):
    """the worker: one action carried out. what it answers is read by nobody
    (it was started without waiting); the action row says how it ended. it
    never raises: a failure is in the row and in the log, and lambda has
    nothing to deliver again."""
    try:
        row = service_get().action_run(str(event.get("userId") or ""), str(event.get("actionId") or ""))
        return {"code": 0, "data": {"status": row["status"] if row else "", "isRun": row is not None}}
    except Exception as error:
        traceback.print_exc()
        return {"code": CODE_FAILURE, "message": f"the worker failed: {type(error).__name__}"}


def request_answer(event, header_dict):
    """one event of api gateway -> (http status, { code, message, data })."""
    request_context = event.get("requestContext") or {}
    method = (request_context.get("http") or {}).get("method", "")
    path = event.get("rawPath") or "/"
    claims = ((request_context.get("authorizer") or {}).get("jwt") or {}).get("claims")
    try:
        body = body_parse(event) if method == "POST" else {}
    except ValueError:
        return 400, {"code": -1, "message": "the body must be json"}
    return service_get().request(method, path, event.get("queryStringParameters") or {}, body, claims, header_dict)


def body_parse(event):
    body = event.get("body")
    if body is None or body == "":
        return {}
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    return json.loads(body)


def response_build(http_status, answer, header_dict):
    body = json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    response = {
        "statusCode": http_status,
        "headers": {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"},
    }
    if len(body) >= GZIP_SIZE_MIN and "gzip" in header_dict.get("accept-encoding", ""):
        response["headers"]["content-encoding"] = "gzip"
        response["isBase64Encoded"] = True
        response["body"] = base64.b64encode(gzip.compress(body, 6)).decode("ascii")
    else:
        response["body"] = body.decode("utf-8")
    if len(json.dumps(response["body"], ensure_ascii=False).encode("utf-8")) > ANSWER_SIZE_MAX:
        return response_build(
            413,
            {
                "code": -10,
                "message": "the answer is longer than the service can send; ask for less at once",
                "data": {"limit": "answerSizeMax"},
            },
            header_dict,
        )
    return response
