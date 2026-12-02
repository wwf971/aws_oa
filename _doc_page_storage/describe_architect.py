# describe the storage service as a group of an architecture, for react-doc's DiagramAwsArchitecture
# (@react-doc/package/cloud-dev-vis/comp-mdx/aws/comp-aws.md#a-system-of-groups-from-a-description).
# offline: nothing is read from AWS. what it says comes from what the ensure script makes it from:
# the config (the limits, the lambda, the throttle, how long an upload is kept), the names
# (config_gen.names_build, with the prefix written {prefix}), the routes of the backend
# (storage_service.ROUTE_DICT), the environment of the lambda and the policy of its role
# (ensure_architect.py), the modules of backend/ and what imports what. the kinds of rows of the
# table are those of doc_page_storage_impl.md#the-table, listed below.
#
# print the description:                 python3 describe_architect.py
# write the group into a document block: python3 describe_architect.py --write-doc ../../react-doc/package/aws-utils/doc/storage-architecture.md --block storage-architecture

import re
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
DIR_BACKEND = DIR_SELF / "backend"
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_BACKEND))
# the shared modules the lambda is zipped with, imported by their own names as in the lambda
sys.path.insert(0, str(DIR_SELF.parent / "aws_utils"))

from aws_utils import describe_main  # noqa: E402
from config_gen import config_load, names_build  # noqa: E402
from ensure_architect import CORS_CONFIG_API, lambda_env_build, role_policy_build  # noqa: E402
import storage_service  # noqa: E402

TITLE = "The backends of react-doc"
CLIENT_LIST = [
    {"id": "page", "title": "The doc page", "text": "a storage point and an auth provider, in a browser", "tone": "slate"},
    {"id": "deploy-user", "title": "The deploy user", "text": "runs the ensure scripts", "tone": "violet"},
]

# the kinds of rows of the one table (doc_page_storage_impl.md#the-table), and what a row names of another
TABLE_ROW_KIND_LIST = [
    {"id": "account", "name": "account", "pk": "u#{userId}", "sk": "account", "column": 0, "description": "the usage of an account",
     "attributes": [{"name": "spaceCount", "type": "N", "holds": "its spaces"}, {"name": "size", "type": "N", "holds": "its bytes"}]},
    {"id": "space", "name": "space", "pk": "u#{userId}", "sk": "s#{key}", "column": 0,
     "attributes": [{"name": "spaceId", "type": "S", "holds": "the start of every key it holds"}, {"name": "key", "type": "S", "holds": "the key a point names"},
                    {"name": "partitionCount", "type": "N"}, {"name": "itemCount", "type": "N"}, {"name": "size", "type": "N", "holds": "within spaceSizeMax"}]},
    {"id": "owner", "name": "owner", "pk": "s#{spaceId}", "sk": "owner", "column": 1, "description": "the claim of a space id, written with the space",
     "attributes": [{"name": "userId", "type": "S", "holds": "who claimed the id"}, {"name": "key", "type": "S"}]},
    {"id": "identity", "name": "identity", "pk": "s#{spaceId}", "sk": "y#{partition}#{ownerRef}", "column": 1, "description": "the identity of a partition",
     "attributes": [{"name": "partitionId", "type": "S", "holds": "one partition per identity"}]},
    {"id": "partition", "name": "partition", "pk": "s#{spaceId}", "sk": "p#{partitionId}", "column": 1,
     "attributes": [{"name": "revision", "type": "N", "holds": "one more with every write"}, {"name": "ownerRef", "type": "S", "holds": "frontend:{id}"},
                    {"name": "partition", "type": "S", "holds": "its name"}, {"name": "isDeleted", "type": "BOOL"}, {"name": "recordOrderNext", "type": "N"}]},
    {"id": "item", "name": "item", "pk": "p#{spaceId}#{partitionId}", "sk": "i#{itemId}", "column": 2, "description": "one row an item: a write of an item is one row",
     "attributes": [{"name": "itemJson", "type": "S", "holds": "the item: versions, events, revision"}, {"name": "recordKey", "type": "S", "holds": "its record"}, {"name": "size", "type": "N"}]},
    {"id": "record", "name": "record", "pk": "p#{spaceId}#{partitionId}", "sk": "r#{key}", "column": 2,
     "attributes": [{"name": "key", "type": "S"}, {"name": "kind", "type": "S"}, {"name": "itemId", "type": "S", "holds": "its item"}, {"name": "order", "type": "N", "holds": "its place in the list"}]},
    {"id": "uploadParted", "name": "upload in parts", "pk": "s#{spaceId}", "sk": "m#{uploadId}", "column": 1,
     "description": "the session of an upload in parts: removed by the one write naming it, or at its expiry",
     "attributes": [{"name": "uploadIdS3", "type": "S", "holds": "the multipart upload of s3"}, {"name": "dataId", "type": "S", "holds": "the object it makes under data/"},
                    {"name": "status", "type": "S", "holds": "open, complete"}, {"name": "hash", "type": "S", "holds": "the SHA-1 of the bytes, said by the page"},
                    {"name": "timeExpireMs", "type": "N"}]},
    {"id": "bytes", "name": "bytes in a row", "pk": "p#{spaceId}#{partitionId}", "sk": "d#{dataId}", "column": 2,
     "description": "a blob kept in the database: as the storagePreference of the item wishes, up to dataRowAutoMax without one; the others are objects of the bucket",
     "attributes": [{"name": "data", "type": "B", "holds": "a version up to dataInlineMax"}]},
]
TABLE_LINK_LIST = [
    {"from": "space.spaceId", "to": "owner", "label": "s#{spaceId}"},
    {"from": "space.spaceId", "to": "partition"},
    {"from": "identity.partitionId", "to": "partition", "label": "p#{partitionId}"},
    {"from": "item.recordKey", "to": "record", "label": "r#{key}"},
    {"from": "record.itemId", "to": "item", "label": "i#{itemId}"},
    {"from": "item.itemJson", "to": "bytes", "label": "versions kept in a row"},
]

# what each module of backend/ is, in a few words; a module not listed is said by its first line
MODULE_SUMMARY = {
    "lambda_function": ("the door", "amber", "event of api gateway to request to http response; a second catch-all: a body not json 400, the service not made 500"),
    "storage_service": ("every route", "amber", "request(): the only place an answer is made; anything unforeseen 500. The transactions"),
    "item_logic": ("pure", "green", "the rules of one item: no boto3, no clock"),
    "time_text": ("pure", "green", "the time text 20261020_18495741+09"),
    "storage_db": ("thin", "blue", "the table: get, query, transact"),
    "storage_s3": ("thin", "blue", "the bucket: get, put, copy, delete, signed urls"),
}
# the shared modules zipped into the lambda (ensure_architect.api_lambda_ensure)
MODULE_SHARED = {
    "id_util": ("aws_utils", "slate", "ms_48 ids and random ids"),
    "user_identity_util": ("aws_utils", "violet", "a token to a user: the user table; a new person is added"),
}
ROUTE_GROUP_LIST = [
    ("service", "The service and the account", ("/status", "/account")),
    ("space", "Spaces", ("/space/",)),
    ("partition", "Partitions", ("/partition/",)),
    ("item", "Items", ("/item/", "/group/")),
    ("version", "Versions and dependencies", ("/version/", "/dependency/")),
    ("record", "Records", ("/record/",)),
    ("data", "Large data", ("/data/",)),
]


def route_group_list_build():
    """the routes of storage_service.ROUTE_DICT in the groups of the contract; a route of the public
    scope is answered without a token"""
    group_list = []
    for group_id, label, prefix_list in ROUTE_GROUP_LIST:
        route_list = [
            {"method": method, "path": path, "auth": "none" if scope == storage_service.SCOPE_PUBLIC else "token"}
            for (method, path), (_name, scope) in storage_service.ROUTE_DICT.items()
            if any(path == prefix or path.startswith(prefix) for prefix in prefix_list)
        ]
        if route_list:
            group_list.append({"id": group_id, "name": label, "routes": route_list})
    return group_list


def module_part_list_build():
    """the modules of backend/ and the shared ones they import, with what imports what"""
    name_list = sorted(path.stem for path in DIR_BACKEND.glob("*.py"))
    known_set = set(name_list) | set(MODULE_SHARED)
    part_list, link_list = [], []
    for name in name_list:
        text = (DIR_BACKEND / f"{name}.py").read_text(encoding="utf-8")
        tag, tone, summary = MODULE_SUMMARY.get(name) or ("", "slate", text.splitlines()[0].lstrip("# ").strip())
        part_list.append({"id": name, "title": f"{name}.py", "tag": tag, "text": summary, "tone": tone})
        imported = set(re.findall(r"^\s*(?:from\s+(\w+)\s+import|import\s+(\w+))", text, re.M))
        for module in sorted({item for pair in imported for item in pair if item} & known_set - {name}):
            link_list.append({"from": name, "to": module})
    for name in sorted({link["to"] for link in link_list} & set(MODULE_SHARED)):
        tag, tone, summary = MODULE_SHARED[name]
        part_list.append({"id": name, "title": f"{name}.py", "tag": tag, "text": summary, "tone": tone})
    return part_list, link_list


def group_build():
    config = config_load()
    service = config["doc_page_storage"]
    names = names_build({**config, "name_prefix": "{prefix}"})
    limit, data, throttle, lambda_config = service["limit"], service["data"], service["throttle"], service["lambda"]
    env_key_list = list(lambda_env_build({**names, "table_user": "{auth}-user"}, {}).keys())
    env_said = {"TABLE_DATA": "the data table", "BUCKET_DATA": "the data bucket", "TABLE_USER": "the user table", "SERVICE_CONFIG": "limits, user pool, group"}
    policy = role_policy_build({**names, "table_user": "{auth}-user"}, "{region}", "{account-id}")
    module_part_list, module_link_list = module_part_list_build()
    keep_day = data["upload_keep_day"]
    parted = service.get("upload_parted") or {}
    parted_day = int(parted.get("expire_day", 1)) + 1
    resource_list = [
        {"id": "api", "kind": "aws-http-api", "name": names["http_api"], "data": {
            "authorizer": "jwt: the user pool", "cors": f"any origin: {', '.join(CORS_CONFIG_API['AllowMethods'])}",
            "throttle": f"{throttle['rate_limit']} a second, {throttle['burst_limit']} at once",
            "properties": [{"id": "status", "name": "GET /status", "value": "no token"}, {"id": "proxy", "name": "GET, POST /{proxy+}", "value": "a token: every other route"}],
        }, "detail": {"routeGroupList": route_group_list_build()}},
        {"id": "function", "kind": "aws-lambda", "name": names["lambda_function"], "data": {
            "runtime": lambda_config["runtime"], "memory": f"{lambda_config['memory_mb']} MB", "timeout": f"{lambda_config['timeout_sec']} s", "role": names["lambda_role"],
            "properties": [{"id": key.lower(), "name": key, "value": env_said.get(key, "")} for key in env_key_list],
        }, "detail": {"partList": module_part_list + [
            {"id": "table", "title": names["table_data"], "tag": "DynamoDB", "text": "the table", "tone": "blue"},
            {"id": "bucket", "title": names["bucket_data"], "tag": "S3", "text": "the bucket", "tone": "green"},
        ], "linkList": module_link_list + [{"from": "storage_db", "to": "table"}, {"from": "storage_s3", "to": "bucket"}]}},
        {"id": "table", "kind": "aws-dynamodb-table", "name": "data", "data": {
            "nameLogical": names["table_data"], "pk": "pk (S)", "sk": "sk (S)", "description": "billed per request; no index: every read is a get, or a query of one pk",
            "attributes": [{"id": "pk", "key": "PK", "name": "pk", "type": "S", "holds": "u#, s#, p#: whose"}, {"id": "sk", "key": "SK", "name": "sk", "type": "S", "holds": "what the row is"}],
        }, "detail": {"rowKindList": TABLE_ROW_KIND_LIST, "linkList": TABLE_LINK_LIST}},
        {"id": "bucket", "kind": "aws-s3-bucket", "name": names["bucket_data"], "data": {
            "access": "private: signed urls", "versioning": "off",
            "properties": [{"id": "data", "name": "data/", "value": "the bytes kept in object storage"}, {"id": "upload", "name": "upload/", "value": f"bytes on their way: {keep_day} day"},
                           {"id": "temp", "name": "temp/", "value": f"copies for dataUrl: {keep_day} day"}],
        }, "detail": {"partList": [
            {"id": "data", "title": "data/{spaceId}/{partitionId}/{dataId}", "text": "the bytes of one version kept in object storage, named by a write. Kept. An upload in parts is made here, tagged react-doc-storage=upload until a write names it", "tone": "green"},
            {"id": "upload", "title": "upload/{spaceId}/{partitionId}/{uploadId}", "text": "bytes on their way: PUT by the page, not yet named by a write", "tone": "amber"},
            {"id": "temp", "title": "temp/{spaceId}/{partitionId}/{dataId}", "text": "a copy of a version kept in a row, made to answer it as dataUrl", "tone": "amber"},
            {"id": "lifecycle", "title": "Lifecycle", "tag": "upload_keep_day", "text": f"removes what is under upload/ and temp/ after {keep_day} day; an unfinished multipart upload, and an object still tagged as an upload, after {parted_day} days", "tone": "red"},
        ], "linkList": [{"from": "lifecycle", "to": "upload", "label": "removed"}, {"from": "lifecycle", "to": "temp", "label": "removed"}, {"from": "lifecycle", "to": "data", "label": "tagged: removed"}]}},
        {"id": "role", "kind": "aws-iam-role", "name": names["lambda_role"], "isEdge": True, "data": {
            "assumedBy": "lambda.amazonaws.com",
            "properties": [{"id": statement["Sid"].lower(), "name": statement["Sid"], "value": ", ".join(action.split(":")[1] for action in statement["Action"])} for statement in policy["Statement"]],
        }},
        {"id": "logs", "kind": "aws-log-group", "name": f"/aws/lambda/{names['lambda_function']}", "isEdge": True, "data": {"retention": "never expires"}},
    ]
    step = lambda frm, to, label: {"from": frm, "to": to, "label": label}  # noqa: E731
    return {
        "id": "storage", "label": "Storage service", "project": "_doc_page_storage", "tone": "teal", "icon": "cloud",
        "description": "partitions of frontend objects, kept for the person signed in",
        "resourceList": resource_list,
        "relationList": [
            {"from": "page", "to": "api", "label": "requests, Bearer token"},
            {"from": "api", "to": "auth.pool", "label": "checks the token"},
            {"from": "api", "to": "function", "label": "every route"},
            {"from": "function", "to": "table", "label": "rows"},
            {"from": "function", "to": "bucket", "label": "objects, signed urls"},
            {"from": "function", "to": "auth.userTable", "label": "subject to user id"},
            {"from": "function", "to": "role", "label": "runs as"},
            {"from": "function", "to": "logs", "label": "logs"},
        ],
        "flowList": [
            {"id": "read", "label": "A read", "title": "A read: partition/get with a known revision", "stepList": [
                step("page", "api", "GET /partition/get, revisionKnown"), step("api", "auth.pool", "the token"), step("api", "function", "the request"),
                step("function", "auth.userTable", "subject to user id"), step("function", "table", "the space, the partition"),
            ], "note": {"title": "The answer", "text": "revision = revisionKnown: { partition, isSame: true }, nothing else is read", "tone": "green"}},
            {"id": "write", "label": "A write", "title": "A write: one transaction, one revision", "stepList": [
                step("page", "api", "POST /item/update, hashBase"), step("api", "auth.pool", "the token"), step("api", "function", "the request"),
                step("function", "auth.userTable", "subject to user id"), step("function", "table", "read r, then one transaction"),
            ], "note": {"title": "One transaction", "text": "the partition row: revision r + 1, on the condition revision = r; the item, the record, bytes kept in a row; the counters. The condition failed: read again, up to 8 times", "tone": "blue"}},
            {"id": "upload", "label": "Large data", "title": "Large data: a signed url, past the function", "stepList": [
                step("page", "api", "data/upload/begin"), step("api", "function", "the request"), step("function", "bucket", "a PUT url, signed for its size"),
                step("page", "bucket", "PUT the bytes"), step("page", "api", "item/update, uploadId"), step("function", "bucket", "read once; kept in a row, or copied to data/"),
                step("function", "table", "the transaction names it"),
            ]},
            {"id": "uploadParted", "label": "Uploads in parts", "title": "Uploads in parts: straight to data/, the function never reads the bytes", "stepList": [
                step("page", "api", "data/upload/parted/begin"), step("function", "bucket", "CreateMultipartUpload, SHA-1 checksums"), step("function", "table", "the session m#{uploadId}"),
                step("page", "api", "parted/target, the SHA-1 of each part"), step("function", "bucket", "a PUT url per part, signed for its size and SHA-1"),
                step("page", "bucket", "PUT the parts, a few at once"), step("page", "api", "parted/complete, the hash of the whole"), step("function", "bucket", "ListParts, CompleteMultipartUpload"),
                step("page", "api", "item/create, uploadId"), step("function", "table", "the transaction names it and removes its session"),
            ], "note": {"title": "Paused, resumed", "text": "parted/get says the parts held with their SHA-1s: a page resuming sends only what is missing. A session nobody names is removed at its expiry", "tone": "blue"}},
            {"id": "deploy", "label": "Deploy", "title": "ensure_architect.py: what it makes, in order", "stepList": [
                step("deploy-user", "table", "the table"), step("deploy-user", "bucket", "cors, lifecycle, tag"), step("deploy-user", "role", "the role"),
                step("deploy-user", "function", "waits for the role"), step("deploy-user", "api", "authorizer, routes, throttle"),
            ], "note": {"title": "Ensure", "text": "creates what is missing, updates what differs from the config, never recreates. A call denied is reported and the rest goes on", "tone": "amber"}},
        ],
    }


if __name__ == "__main__":
    describe_main(sys.argv[1:], group_build, CLIENT_LIST, TITLE)
