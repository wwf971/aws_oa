# the share service, in lambda behind an api gateway http api. this file is
# the door only: it turns the event of api gateway into a request of
# share_service.ShareService (every route of ../doc/share-contract.md) or of
# link_service.LinkService (../doc/link-contract.md) and its answer into an
# http response. design: ../doc_page_asset_impl.md.
#
#   lambda_handler(event)
#     -> method, path, query, json body, the claims of the token (the jwt
#        authorizer of api gateway has checked it; GET /status has none)
#     -> /link/...   links.request(...)          the owner's routes of the public links
#        /v/...      links.request_visit(...)    the visitor door: no authorizer at api
#                                                gateway, the token of a link in the
#                                                Authorization header, read by the service
#        else        service.request(...)
#                                 -> (http status, { code, message, data })
#     -> the response: json, gzip when the caller takes it and the answer is long
#   an event { kind: "linkExpire", linkId, timeExpireMs } (the schedule of a link, at the
#   time it ends: link_scheduler.py) -> links.expire_event(event) -> its answer itself
#
# ONE RESPONSE FORMAT. the body of every response made here is one json
# object { code, message, data } (message and data may be left out, no other
# key): a success, a refusal, an unknown route, a body that is not json, and
# a failure nobody foresaw. the whole handler runs inside a catch-all, and so
# does the making of the service itself (its imports, its clients, its
# environment): the error shape of the lambda runtime never leaves.
#
# cors is answered by api gateway (its cors configuration), not here.
#
# environment:
#   BUCKET_SHARE     the bucket of the shares (records, files, the share page)
#   TABLE_USER       the user table of _0_auth_cognito (token subject -> user id;
#                    the profile row is read for every request: disabled, MFA)
#   SERVICE_CONFIG   json: the limits, the user pool, the group asked for, the form
#                    of a distribution, and what the public links need: their table,
#                    the function of the storage service, the scheduler, the link page
#                    (config_gen.service_config_build)

import base64
import gzip
import json
import os
import traceback

# an answer shorter than this is sent as it is (share/create answers a signed
# url per file: up to about a megabyte)
GZIP_SIZE_MIN = 2048

# the code and the http status of a failure of the service itself
# (share_service.CODE_FAILURE; said here too, since this file must answer
# even when that module can not be loaded)
CODE_FAILURE = -1
HTTP_STATUS_FAILURE = 500

_service = None
_links = None

EVENT_KIND_LINK_EXPIRE = "linkExpire"
# the paths of the public links: the owner's routes, and the visitor door (no authorizer)
PATH_PREFIX_LINK = "/link/"
PATH_PREFIX_VISIT = "/v"


def service_get():
    """the service, made on the first request of an execution environment
    and kept. made here and not when the module is loaded, so a failure of it
    is answered in the response format like any other."""
    return services_get()[0]


def links_get():
    """the service of the public links, or None in a deployment without them
    (its config names no link table)."""
    return services_get()[1]


def services_get():
    global _service, _links
    if _service is not None:
        return _service, _links

    import boto3
    from botocore.config import Config

    from id_util import id_generate, id_ms48_generate
    from share_cloudfront import CloudFront
    from share_s3 import Bucket
    from share_service import ShareService
    from user_identity_util import claims_group_list, user_resolve

    table_user = os.environ["TABLE_USER"]
    service_config = json.loads(os.environ["SERVICE_CONFIG"])
    dynamodb_client = boto3.client("dynamodb")
    # signature version 4: a signed PUT url then fixes the size and the type of the body
    s3_client = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))

    def user_get(claims):
        return user_resolve(dynamodb_client, table_user, claims)

    links = None
    if service_config.get("link") and service_config.get("tableLink"):
        from link_db import LinkDb
        from link_peer import StoragePeer
        from link_scheduler import Scheduler
        from link_service import LinkService

        # the storage service answers within its own time; the invocation waits for it
        lambda_client = boto3.client("lambda", config=Config(read_timeout=40, retries={"max_attempts": 1}))
        links = LinkService(
            LinkDb(boto3.resource("dynamodb").meta.client, service_config["tableLink"]),
            StoragePeer(lambda_client, service_config["storage"]["functionName"]),
            # a deployment whose schedule group is not made yet schedules nothing (config_gen.link_config_build)
            Scheduler(boto3.client("scheduler"), service_config["scheduler"]) if service_config.get("scheduler") else None,
            service_config,
            group_list_get=claims_group_list,
            user_get=user_get,
            id_make=lambda is_used: id_ms48_generate(is_used),
            id_random_make=id_generate,
        )
    service = ShareService(
        Bucket(s3_client, os.environ["BUCKET_SHARE"]),
        CloudFront(boto3.client("cloudfront")),
        service_config,
        group_list_get=claims_group_list,
        user_get=user_get,
        id_make=lambda is_used: id_ms48_generate(is_used),
    )
    _service, _links = service, links
    return _service, _links


def lambda_handler(event, context):
    if isinstance(event, dict) and event.get("kind") == EVENT_KIND_LINK_EXPIRE:
        return expire_answer(event)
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


def expire_answer(event):
    """the schedule of a link at the time it ends: the answer of the service
    itself, { code, message, data }, as what the invocation returns (read by
    nobody but the log; a failure is answered in the same shape, so the
    scheduler does not deliver again what a second try would not mend)."""
    try:
        links = links_get()
        if links is None:
            return {"code": -3, "message": "this deployment has no public links"}
        return links.expire_event(event)
    except Exception as error:
        traceback.print_exc()
        return {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}


def request_answer(event, header_dict=None):
    """one event of api gateway -> (http status, { code, message, data })."""
    request_context = event.get("requestContext") or {}
    method = (request_context.get("http") or {}).get("method", "")
    path = event.get("rawPath") or "/"
    claims = ((request_context.get("authorizer") or {}).get("jwt") or {}).get("claims")
    try:
        body = body_parse(event) if method == "POST" else {}
    except ValueError:
        return 400, {"code": -1, "message": "the body must be json"}
    query = event.get("queryStringParameters") or {}
    is_visit = path == PATH_PREFIX_VISIT or path.startswith(PATH_PREFIX_VISIT + "/")
    if is_visit or path.startswith(PATH_PREFIX_LINK):
        links = links_get()
        if links is None:
            return 404, {"code": -3, "message": f"no such route: {method} {path} (this deployment has no public links)"}
        if is_visit:
            return links.request_visit(method, path[len(PATH_PREFIX_VISIT):] or "/", query, body, header_dict or {})
        return links.request(method, path, query, body, claims)
    return service_get().request(method, path, query, body, claims)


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
    return response
