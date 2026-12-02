# the door of a service of react-doc's remote backend in lambda: what turns an
# event into a call of the service (remote_service_util.RemoteService) and its
# answer into a response. written once for every such service; a backend's
# lambda_function.py only says how its service is made:
#
#   from lambda_door_util import door_build
#   def service_make(): ...            # the service over its table and buckets
#   lambda_handler = door_build(service_make)
#
# one handler, three kinds of events, and the functions of a deployment run
# the same code:
#
#   an event of api gateway        one request of a page: method, path, query,
#   (the api function)             json body, the claims of the token (the jwt
#                                  authorizer has checked it), the headers
#                                  -> service.request(...)
#   { kind: "action", userId,      long work, started by the api function
#     actionId }                   without waiting (the worker function)
#                                  -> service.action_run(userId, actionId)
#   { kind: "maintain", userId,    the maintenance door: a route asked by
#     method, path, args,          whoever may invoke the function (an iam
#     userName?, timeZone? }       principal: a script of the sub-project), as
#                                  the account it names
#                                  -> service.request_as(...)
#   an event of api gateway        the key door: a program with a key of an
#   below /k/ (no authorizer)      account (Authorization: Key rdk_…); the
#                                  service reads the key itself
#                                  -> service.request_key(...)
#   { kind: "peer", userId,        the door between subsystems: a route of an
#     method, path, args,          account, asked by another service of the
#     userName?, timeZone? }       backend working for it (its function role
#                                  may invoke this function)
#                                  -> service.request_peer(...)
#
# ONE RESPONSE FORMAT. the body of every response made here is one json
# object { code, message, data }: a success, a refusal, an unknown route, a
# body that is not json, and a failure nobody foresaw. the whole handler runs
# inside a catch-all, and so does the making of the service itself: the error
# shape of the lambda runtime never leaves.
#
# cors is answered by api gateway (its cors configuration), not here.
#
# the other side of the maintenance door is here too: maintain_invoke(), how a
# script of a sub-project asks a route of the deployed service as an account.
#
# standalone, zipped into the lambdas like id_util.py. boto3 is used by
# WorkerRunner and maintain_invoke only, with a client they are handed.

import base64
import gzip
import json
import traceback
from pathlib import Path

PATH_LAMBDA_DOOR_UTIL = Path(__file__).resolve()

GZIP_SIZE_MIN = 2048
# what a lambda may answer is 6 MB; the answer is refused before that
ANSWER_SIZE_MAX = 5800000
EVENT_KIND_ACTION = "action"
EVENT_KIND_MAINTAIN = "maintain"
EVENT_KIND_PEER = "peer"
# the paths of the key door (remote_service_util.KEY_DOOR_PREFIX): routed without the authorizer
KEY_DOOR_PREFIX = "/k"

# the code and the http status of a failure of the service itself (said here
# too, since the door must answer even when the service cannot be made)
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500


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


def maintain_invoke(lambda_client, function_name, user_id, method, path, args=None, user_name="", time_zone=None, kind=EVENT_KIND_MAINTAIN):
    """one request at the maintenance door of a deployed service, asked by
    whoever may invoke its function -> its answer { code, message, data }. a
    failure of the invocation itself (the function threw, or timed out) is
    answered in the same shape. kind EVENT_KIND_PEER: the door between
    subsystems instead (peer_invoke)."""
    event = {"kind": kind, "userId": user_id or "", "method": method, "path": path, "args": args or {}, "userName": user_name}
    if time_zone is not None:
        event["timeZone"] = time_zone
    answer = lambda_client.invoke(FunctionName=function_name, InvocationType="RequestResponse", Payload=json.dumps(event).encode("utf-8"))
    payload = json.loads(answer["Payload"].read() or b"null")
    if answer.get("FunctionError") or not isinstance(payload, dict) or "code" not in payload:
        return {"code": CODE_FAILURE, "message": f"the function did not answer a request of the maintenance door: {json.dumps(payload)[:300]}"}
    return payload


def peer_invoke(lambda_client, function_name, user_id, method, path, args=None, user_name="", time_zone=None):
    """one request at the door between subsystems of a deployed service: a
    route of the account user_id, asked by another service of the backend."""
    return maintain_invoke(lambda_client, function_name, user_id, method, path, args, user_name, time_zone, kind=EVENT_KIND_PEER)


def door_build(service_make):
    """service_make(): the service, made on the first event of an execution
    environment and kept. made then and not when the module is loaded, so a
    failure of it (a missing environment variable, a module that does not
    load) is answered in the response format like any other. returns the
    handler of the lambda."""
    state = {"service": None}

    def service_get():
        if state["service"] is None:
            state["service"] = service_make()
        return state["service"]

    def lambda_handler(event, context):
        kind = event.get("kind") if isinstance(event, dict) else None
        if kind == EVENT_KIND_ACTION:
            return action_answer(service_get, event)
        if kind in (EVENT_KIND_MAINTAIN, EVENT_KIND_PEER):
            return maintain_answer(service_get, event, is_peer=kind == EVENT_KIND_PEER)
        header_dict = {}
        try:
            header_dict = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
            return response_build(*request_answer(service_get, event, header_dict), header_dict)
        except Exception as error:  # a failure of the service itself, not of the request
            traceback.print_exc()
            return response_build(HTTP_STATUS_FAILURE, failure_answer("service", error), {})

    return lambda_handler


def failure_answer(what, error):
    return {"code": CODE_FAILURE, "message": f"the {what} failed: {type(error).__name__}"}


def action_answer(service_get, event):
    """the worker: one action carried out. what it answers is read by nobody
    (it was started without waiting); the action row says how it ended. it
    never raises: a failure is in the row and in the log, and lambda has
    nothing to deliver again."""
    try:
        row = service_get().action_run(str(event.get("userId") or ""), str(event.get("actionId") or ""))
        return {"code": 0, "data": {"status": row["status"] if row else "", "isRun": row is not None}}
    except Exception as error:
        traceback.print_exc()
        return failure_answer("worker", error)


def maintain_answer(service_get, event, is_peer=False):
    """the maintenance door, or the door between subsystems: the answer of
    the service itself, { code, message, data }, as what the invocation
    returns."""
    try:
        args = event.get("args")
        service = service_get()
        _http_status, answer = (service.request_peer if is_peer else service.request_as)(
            event.get("userId"), str(event.get("method") or "GET").upper(), str(event.get("path") or "/"),
            args if args is not None else {}, str(event.get("userName") or ""), event.get("timeZone"),
        )
        return answer
    except Exception as error:
        traceback.print_exc()
        return failure_answer("service", error)


def request_answer(service_get, event, header_dict):
    """one event of api gateway -> (http status, { code, message, data })."""
    request_context = event.get("requestContext") or {}
    method = (request_context.get("http") or {}).get("method", "")
    path = event.get("rawPath") or "/"
    claims = ((request_context.get("authorizer") or {}).get("jwt") or {}).get("claims")
    try:
        body = body_parse(event) if method == "POST" else {}
    except ValueError:
        return 400, {"code": -1, "message": "the body must be json"}
    if path.startswith(f"{KEY_DOOR_PREFIX}/"):
        return service_get().request_key(method, path[len(KEY_DOOR_PREFIX):], event.get("queryStringParameters") or {}, body, header_dict)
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
