# the storage service, in lambda behind an api gateway http api. this file is
# the door only: it turns the event of api gateway into a request of
# storage_service.StorageService (every route of the storage contract,
# @react-doc/package/aws-utils/doc/storage-contract.md) and its answer into
# an http response. design: ../doc_page_storage_impl.md.
#
#   lambda_handler(event)
#     -> method, path, query, json body, the claims of the token (the jwt
#        authorizer of api gateway has checked it; GET /status has none), the
#        headers (the client instance the request names)
#     -> service.request(...)     -> (http status, { code, message, data })
#     -> the response: json, gzip when the caller takes it and the answer is long
#
# the peer door (../doc_page_storage_impl.md#the-peer-door): an event
# { kind: "peer", userId, method, path, args, timeZone?, clientInstanceId? },
# invoked by another service of the backend working for an account (its
# function role may invoke this function), is a route of that account:
# service.request_peer(...), answered as the answer itself { code, message,
# data } (no http response around it).
#
# the same function is behind the websocket api of the notification channel,
# when the deployment has one (../doc_page_storage_impl.md#notifications): an
# event of it ($connect, $disconnect, a frame) goes to the channel
# (aws_utils notify_channel_util.NotifyChannel.handle), not to a route.
#
# ONE RESPONSE FORMAT. the body of every response made here is one json
# object { code, message, data } (message and data may be left out, no other
# key): a success, a refusal, an unknown route, a body that is not json, and
# a failure nobody foresaw. for the last one the whole handler runs inside a
# catch-all, and so does the making of the service itself (its imports, its
# clients, its environment): the error shape of the lambda runtime never
# leaves. the bodies that are not of this shape are the ones aws makes before
# this code runs (../doc_page_storage_impl.md#what-aws-answers-itself).
#
# cors is answered by api gateway (its cors configuration), not here.
#
# environment:
#   TABLE_DATA       the table of the service
#   BUCKET_DATA      the bucket of the service
#   TABLE_USER       the user table of _0_auth_cognito (token subject -> user id;
#                    the profile row is read for every request: disabled, MFA)
#   SERVICE_CONFIG   json: the limits, the user pool, the group asked for, the
#                    notification channel (config_gen.service_config_build)
#   TABLE_NOTIFY     the table of the notification channel     only when the
#   NOTIFY_ENDPOINT  https endpoint of the stage of its         deployment has
#                    websocket api, to post to a channel        the channel

import base64
import gzip
import json
import os
import traceback

# an answer shorter than this is sent as it is
GZIP_SIZE_MIN = 2048
# what a lambda may answer is 6 MB (the response as json, the body a text in
# it); the answer is refused before that
ANSWER_SIZE_MAX = 5800000
# the time kept for answering when long work (a purge) has to stop
TIME_RESERVE_MS = 6000

# the events of the websocket api (requestContext.eventType); an http api
# event has none
WEBSOCKET_EVENT_TYPE_LIST = ("CONNECT", "MESSAGE", "DISCONNECT")

# the code and the http status of a failure of the service itself
# (storage_service.CODE_FAILURE; said here too, since this file must answer
# even when that module can not be loaded)
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500

_service = None
_notify = None


def service_get():
    """the service, made on the first request of an execution environment
    and kept. made here and not when the module is loaded, so a failure of it
    (a missing environment variable, a module that does not load) is answered
    in the response format like any other."""
    global _service
    if _service is not None:
        return _service

    import boto3
    from botocore.config import Config

    from id_util import id_generate, id_ms48_generate
    from storage_db import Db
    from storage_s3 import Bucket
    from storage_service import StorageService
    from user_identity_util import claims_group_list, profile_get, user_resolve

    table_user = os.environ["TABLE_USER"]
    service_config = json.loads(os.environ["SERVICE_CONFIG"])
    # the user table is read with a low level client, as user_identity_util
    # expects; the rows of the service with the client of a resource, which
    # takes and answers plain python values
    dynamodb_client = boto3.client("dynamodb")
    dynamodb_resource_client = boto3.resource("dynamodb").meta.client
    # signature version 4: a signed PUT url then fixes the size and the type of the body
    s3_client = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    _service = StorageService(
        Db(dynamodb_resource_client, os.environ["TABLE_DATA"]),
        Bucket(s3_client, os.environ["BUCKET_DATA"]),
        service_config,
        group_list_get=claims_group_list,
        user_get=lambda claims: user_resolve(dynamodb_client, table_user, claims),
        id_make=id_ms48_generate,
        id_random_make=id_generate,
        notify=notify_get(service_config, dynamodb_resource_client),
        user_by_id_get=lambda user_id: profile_get(dynamodb_client, table_user, user_id),
    )
    return _service


def notify_get(service_config, dynamodb_resource_client):
    """the notification channel of a deployment that has one (the config says
    so and its table and endpoint are given), else None."""
    global _notify
    if _notify is not None:
        return _notify
    notify_config = service_config.get("notify") or {}
    if not notify_config.get("isEnabled") or not os.environ.get("TABLE_NOTIFY") or not os.environ.get("NOTIFY_ENDPOINT"):
        return None

    import boto3
    from botocore.config import Config

    from notify_channel_util import ConnectionPoster, NotifyChannel, NotifyTableDynamo
    from storage_service import notify_topic_resolve

    # a write waits for its posts: short timeouts, no second attempt (a
    # notification lost is caught by the next read of the page)
    poster_client = boto3.client(
        "apigatewaymanagementapi",
        endpoint_url=os.environ["NOTIFY_ENDPOINT"],
        config=Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 1}),
    )
    _notify = NotifyChannel(
        NotifyTableDynamo(dynamodb_resource_client, os.environ["TABLE_NOTIFY"]),
        ConnectionPoster(poster_client),
        notify_config,
        notify_topic_resolve,
    )
    return _notify


EVENT_KIND_PEER = "peer"


def lambda_handler(event, context):
    if isinstance(event, dict) and event.get("kind") == EVENT_KIND_PEER:
        return peer_answer(event, context)
    header_dict = {}
    try:
        if (event.get("requestContext") or {}).get("eventType") in WEBSOCKET_EVENT_TYPE_LIST:
            return websocket_answer(event)
        header_dict = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
        return response_build(*request_answer(event, context, header_dict), header_dict)
    except Exception as error:  # a failure of the service itself, not of the request
        traceback.print_exc()
        return response_build(
            HTTP_STATUS_FAILURE,
            {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"},
            {},
        )


def peer_answer(event, context):
    """the peer door: the answer of the service itself, { code, message,
    data }, as what the invocation returns. a failure of the service is
    answered in the same shape."""
    try:
        def is_time_left():
            return context is None or context.get_remaining_time_in_millis() > TIME_RESERVE_MS

        args = event.get("args")
        _http_status, answer = service_get().request_peer(
            str(event.get("userId") or ""), str(event.get("method") or "GET").upper(), str(event.get("path") or "/"),
            args if args is not None else {}, event.get("timeZone"), str(event.get("clientInstanceId") or ""), is_time_left,
        )
        return answer
    except Exception as error:  # a failure of the service itself, not of the request
        traceback.print_exc()
        return {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}


def websocket_answer(event):
    """an event of the websocket api of the notification channel. a
    deployment without the channel has no such api; an event reaching it all
    the same is refused."""
    service = service_get()
    if service.notify is None:
        if (event.get("requestContext") or {}).get("eventType") == "CONNECT":
            return {"statusCode": 403}
        return {"statusCode": 200, "body": json.dumps({"code": -3, "message": "this deployment has no notification channel"})}
    return service.notify.handle(event)


def request_answer(event, context, header_dict=None):
    """one event of api gateway -> (http status, { code, message, data })."""
    request_context = event.get("requestContext") or {}
    method = (request_context.get("http") or {}).get("method", "")
    path = event.get("rawPath") or "/"
    claims = ((request_context.get("authorizer") or {}).get("jwt") or {}).get("claims")

    def is_time_left():
        return context is None or context.get_remaining_time_in_millis() > TIME_RESERVE_MS

    try:
        body = body_parse(event) if method == "POST" else {}
    except ValueError:
        return 400, {"code": -1, "message": "the body must be json"}
    return service_get().request(
        method, path, event.get("queryStringParameters") or {}, body, claims, is_time_left, header_dict or {}
    )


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
