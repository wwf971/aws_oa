# describe the auth backend as a group of an architecture, for react-doc's DiagramAwsArchitecture
# (@react-doc/package/cloud-dev-vis/comp-mdx/aws/comp-aws.md#a-system-of-groups-from-a-description).
# offline: nothing is read from AWS. what it says comes from what the ensure scripts make it from:
# the config (MFA, the groups the account service names, its lambda, its throttles), the names
# (ensure_account_service.names_build, with the prefix written {prefix}) and the routes of the
# account service (ensure_account_service.ROUTE_PUBLIC_LIST, ROUTE_TOKEN_LIST). the rows of the user
# table are those of auth_cognito_impl.md#user-table, listed below.
#
# print the description:                 python3 describe_architect.py
# write the group into a document block: python3 describe_architect.py --write-doc ../../react-doc/package/aws-utils/doc/storage-architecture.md --block storage-architecture

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import describe_main  # noqa: E402
from ensure_account_service import ROUTE_PUBLIC_LIST, ROUTE_TOKEN_LIST, names_build  # noqa: E402
from ensure_cognito import config_load  # noqa: E402

TITLE = "The backends of react-doc"
CLIENT_LIST = [
    {"id": "page", "title": "The doc page", "text": "a storage point and an auth provider, in a browser", "tone": "slate"},
    {"id": "deploy-user", "title": "The deploy user", "text": "runs the ensure scripts", "tone": "violet"},
]

# the rows of the user table (auth_cognito_impl.md#user-table)
USER_ROW_KIND_LIST = [
    {"id": "identity", "name": "identity", "pk": "{user_id}", "sk": "cognito#{sub}", "column": 0, "description": "one identity of the user in an auth service",
     "attributes": [{"name": "user_id", "key": "PK", "type": "S"}, {"name": "auth_id", "key": "SK", "type": "S", "holds": "cognito#{sub}"}, {"name": "username", "type": "S"}]},
    {"id": "profile", "name": "profile", "pk": "{user_id}", "sk": "profile", "column": 0, "description": "the user itself",
     "attributes": [{"name": "status", "type": "S", "holds": "active, disabled: what every service reads"}, {"name": "origin", "type": "S", "holds": "script, admin, auto, legacy"}, {"name": "email", "type": "S"}]},
    {"id": "lock", "name": "auth lock", "pk": "auth-lock#cognito#{sub}", "sk": "auth-lock", "column": 1, "description": "which user an identity belongs to: written with a condition, so one person is one user",
     "attributes": [{"name": "user_id_value", "type": "S", "holds": "the user of the identity"}]},
]
USER_LINK_LIST = [
    {"from": "lock.user_id_value", "to": "identity", "label": "user_id"},
]


def route_group_list_build():
    route_of = lambda key, auth: dict(zip(("method", "path"), key.split(" ", 1)), auth=auth)  # noqa: E731
    public = [route_of(key, "none") for key in ROUTE_PUBLIC_LIST]
    token = [route_of(key, "token") for key in ROUTE_TOKEN_LIST]
    return [
        {"id": "public", "name": "Without a token", "routes": public},
        {"id": "me", "name": "The account signed in", "routes": [route for route in token if route["path"].startswith("/me")]},
        {"id": "admin", "name": "The account admin", "nameLogical": "an admin with MFA, checked against the pool", "routes": [route for route in token if route["path"].startswith("/admin")]},
    ]


def group_build():
    config = config_load()
    pool = config["cognito"]["user_pool"]
    service = config["account_service"]
    names = names_build({**config, "name_prefix": "{prefix}"})
    mfa = pool.get("mfa") or {}
    # the groups the account service names (its admin group, the groups a new account gets), not every
    # group of a deployment
    group_property_list = [{"id": "group-admin", "name": "admin group", "value": service["cognito"]["group_admin"]}] + [
        {"id": f"group-default-{index}", "name": "a new account", "value": name} for index, name in enumerate(service["cognito"].get("group_default_list") or [])]
    lambda_config = service["lambda"]
    throttle = service["throttle"]
    step = lambda frm, to, label: {"from": frm, "to": to, "label": label}  # noqa: E731
    return {
        "id": "auth", "label": "Auth backend", "project": "_0_auth_cognito", "tone": "red", "icon": "shield",
        "description": "who a person is, for every service: sign-in, the user table, accounts",
        "resourceList": [
            {"id": "pool", "kind": "aws-cognito-user-pool", "name": "the user pool", "data": {
                "mfa": f"{mfa.get('mode', 'off')}{', TOTP' if mfa.get('is_totp_enabled') else ''}",
                "description": "the only place a password is checked; the access token carries the groups",
                "properties": group_property_list,
            }},
            {"id": "api", "kind": "aws-http-api", "name": names["http_api"], "data": {
                "authorizer": "jwt: access tokens of the accepted clients", "cors": "any origin: GET, POST, OPTIONS",
                "throttle": f"{throttle['default']['rate_limit']} a second, {throttle['default']['burst_limit']} at once; /register/request {throttle['register_request']['rate_limit']} a second",
            }, "detail": {"routeGroupList": route_group_list_build()}},
            {"id": "function", "kind": "aws-lambda", "name": names["lambda_function"], "data": {
                "runtime": lambda_config["runtime"], "memory": f"{lambda_config['memory_mb']} MB", "timeout": f"{lambda_config['timeout_sec']} s", "role": names["lambda_role"],
            }},
            {"id": "userTable", "kind": "aws-dynamodb-table", "name": "user table", "data": {
                "nameLogical": names["table_user"], "pk": "user_id", "sk": "auth_id", "description": "who a user is for us: a user id of our own, its identities",
                "attributes": [{"id": "user_id", "key": "PK", "name": "user_id", "type": "S"}, {"id": "auth_id", "key": "SK", "name": "auth_id", "type": "S"},
                               {"id": "gsi", "key": "GSI PK", "name": "auth_id", "type": "S", "holds": "gsi_auth_id: identity to user"}],
            }, "detail": {"rowKindList": USER_ROW_KIND_LIST, "linkList": USER_LINK_LIST}},
            {"id": "requestTable", "kind": "aws-dynamodb-table", "name": "request table", "data": {
                "nameLogical": names["table_request"], "pk": "row_type", "sk": "row_key", "description": "requests for an account, kept for a time to live",
                "attributes": [{"id": "row_type", "key": "PK", "name": "row_type", "type": "S"}, {"id": "row_key", "key": "SK", "name": "row_key", "type": "S"}],
            }},
            {"id": "role", "kind": "aws-iam-role", "name": names["lambda_role"], "isEdge": True, "data": {
                "assumedBy": "lambda.amazonaws.com",
                "properties": [{"id": "pool", "name": "the user pool", "value": "admin calls on one pool"}, {"id": "tables", "name": "the tables", "value": "rows of the user and request tables"},
                               {"id": "logs", "name": "logs", "value": "its own log"}],
            }},
        ],
        "relationList": [
            {"from": "page", "to": "pool", "label": "sign in: password, TOTP"},
            {"from": "page", "to": "api", "label": "my account, the admin console"},
            {"from": "api", "to": "pool", "label": "checks the token"},
            {"from": "api", "to": "function", "label": "every route"},
            {"from": "function", "to": "pool", "label": "admin calls"},
            {"from": "function", "to": "userTable", "label": "users"},
            {"from": "function", "to": "requestTable", "label": "requests"},
            {"from": "function", "to": "role", "label": "runs as"},
        ],
        "flowList": [
            {"id": "issue", "label": "Issuing an account", "title": "An admin issues an account", "stepList": [
                step("page", "api", "POST /admin/..., an access token"), step("api", "pool", "the token"), step("api", "function", "the request"),
                step("function", "pool", "an admin, with MFA?"), step("function", "pool", "AdminCreateUser, the groups"),
                step("function", "userTable", "identity, profile, lock row"),
            ], "note": {"title": "The invitation", "text": "Cognito emails the user name and a temporary password: a password never passes through the service", "tone": "red"}},
        ],
    }


if __name__ == "__main__":
    describe_main(sys.argv[1:], group_build, CLIENT_LIST, TITLE)
