# tests of the auth backend. the default items work on TEMPORARY resources
# only, named {prefix}-temp-{timestamp}..., made from zero and removed at the
# end; the deployed user pool, user table and account service are not touched.
#
#   rule        no aws: the MFA rule every service applies
#               (user_identity_util.mfa_access_get / mfa_refusal_get): the
#               profile row and the auth_time of a token -> served or refused
#   cognito     a temporary user pool: create -> check its settings -> re-ensure
#   user-table  a temporary user table: the rows of the shared module
#               /aws_utils/user_identity_util.py, including a user from before
#               profile rows; a change of a profile shows at the next resolve
#   account     the account service end to end: a temporary user pool, user
#               table, request table and lambda; every route of the auth
#               contract (react-doc: package/aws-utils/doc/auth-contract.md)
#               is called by invoking the temp lambda with the claims api
#               gateway would pass (fabricated authorizer event). the test
#               users sign in the way a page does, over the public json api
#               of cognito, and one turns on an authenticator app (the test
#               computes the TOTP codes itself). 'account' is shorthand for
#               its flow items, each selectable alone:
#     public    /status, /register/request and its limits, unknown routes
#     me        /me, /me/name/set, the first /me of an unknown person
#     refusal   every admin route refused without the admin group
#               (adminRequired) and without MFA (mfaRequired)
#     format    the one answer format: every route of the contract, an
#               unknown route, a malformed body and a deliberately failing
#               request are walked, each answer must be a json object
#               {code, message, data} and nothing else, code an integer
#               (besides this walk, EVERY answer the test receives is held
#               to the same rule, see api_call)
#     admin     the admin routes: groups, users (create, update, disable,
#               enable, session revoke, MFA reset, password reset, delete),
#               the self-lockout rules, requests (approve, reject), and an
#               account that must use MFA (mfa/require: no app, a session of
#               before, a session that passed MFA, mfa/reset, lifted, an admin
#               requiring it of itself; the codes of the app are answered).
#               needs an admin with MFA, so the pool must allow authenticator
#               apps
#
# the DEPLOYED account service is checked by check_deploy.py, not here.
# test_user.py makes a throwaway account of the deployed pool for trying a
# doc page by hand; it builds on the helpers at the end of this file.
#
# no email ever leaves a test: every test user is created with
# MessageAction SUPPRESS and an @example.com address, and the temp account
# service runs with is_email_sent off.
#
# one temporary user pool serves both 'cognito' and 'account'. exception to
# the from-zero rule: the lambda execution role has a STABLE name (still with
# the -temp- marker so --clean finds it) and is kept across runs, because a
# freshly created role can stay un-assumable by lambda for minutes
# (/doc/aws_oa.md#test-design); only its policy is rewritten each run.
#
# an aws call the deploying iam user is denied does not end the test: it is
# recorded, the parts that do not depend on it still run, and the end of the
# run lists the denied calls, the parts not run and what was left on aws.
# such a run counts as INCOMPLETE (exit code 2).
#
# run the default items:  python test.py
# run selected items:     python test.py account
#                         python test.py cognito user-table
#                         python test.py public me
#                         python test.py rule              (no aws)
# clean test residue:     python test.py --clean
#                         (also removes every throwaway account check_deploy.py
#                         and test_user.py left in the deployed pool: not while
#                         one of them is in use)
# clean old-prefix residue:
#                         python test.py --clean --assume-prefix old-prefix

import argparse
import base64
import copy
import hashlib
import hmac
import json
import re
import secrets
import struct
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_utils import (
    AUTH_SYSTEM_COGNITO,
    MFA_ACCESS_OK,
    MFA_ACCESS_SETUP_REQUIRED,
    MFA_ACCESS_SIGN_IN_REQUIRED,
    STATUS_ACTIVE,
    STATUS_DISABLED,
    TestFail,
    auth_id_build,
    aws_client_make,
    check,
    check_count,
    claims_auth_time_ms,
    denied_report,
    lambda_delete,
    lambda_log_group_delete,
    lambda_role_delete,
    mfa_access_get,
    mfa_refusal_get,
    profile_get,
    profile_parse,
    step,
    step_try,
    table_delete,
    timestamp_resource_make,
    user_ensure,
    user_id_find,
    user_resolve,
)
from ensure_account_service import (
    account_lambda_ensure,
    account_role_ensure,
    names_build,
    table_request_ensure,
)
from ensure_architect import user_pool_delete
from ensure_cognito import (
    app_clients_ensure,
    MFA_ACTION_LIST,
    MFA_NEED_TEXT,
    cognito_client_make,
    config_gen_load,
    config_load,
    domain_ensure,
    group_name_list,
    groups_ensure,
    mfa_ensure,
    public_signup_ensure,
    resource_servers_ensure,
    user_pool_ensure,
    user_pool_find,
)
from ensure_user_table import GSI_AUTH_ID, user_table_ensure

# the flow items of the account test; 'account' selects all of them
FLOW_ITEM_LIST = ["public", "me", "refusal", "format", "admin"]
ITEM_LIST = ["rule", "cognito", "user-table", "account"] + FLOW_ITEM_LIST
ITEM_LIST_DEFAULT = ["rule", "cognito", "user-table", "account"]

# the temp lambda after its role policy was rewritten for the names of the
# run (/doc/aws_oa_impl.md#iam-propagation): the rewritten policy arrives
# within seconds, but a call made BEFORE it arrived is denied, and that
# denial then sticks to the lambda for about five minutes. so the first
# request waits a moment, and after that the service is waited for patiently
IAM_PROPAGATE_PAUSE_SEC = 15
IAM_PROPAGATE_WAIT_SEC = 600
# how long a change in cognito / dynamodb is waited for before a check fails
SETTLE_SEC = 20
# a sign-in that must be after a time the lambda recorded waits until a whole
# second (auth_time) has passed it, plus this for the clocks of this machine
# and of aws
CLOCK_MARGIN_SEC = 2

# the temp account service keeps this many open requests, so the limit is
# reached by a handful of calls
REQUEST_OPEN_COUNT_MAX_TEST = 3

TIME_TEXT_PATTERN = re.compile(r"^\d{8}_\d{8}\+00$")
ID_PATTERN = re.compile(r"^[0-9a-z]{16}$")

# the one answer format of the account service: these top-level keys and no
# other; the http status follows the code (a failure inside the service: 500)
ENVELOPE_KEY_LIST = ["code", "message", "data"]
HTTP_STATUS_BY_CODE = {0: 200, -1: 400, -3: 404, -7: 401, -8: 403, -10: 413}

# every route of the contract, by who it is for
PUBLIC_ROUTE_LIST = [("GET", "/status"), ("POST", "/register/request")]
ME_ROUTE_LIST = [("GET", "/me"), ("POST", "/me/name/set")]
ADMIN_ROUTE_LIST = [
    ("GET", "/admin/user/list"),
    ("POST", "/admin/user/create"),
    ("POST", "/admin/user/update"),
    ("POST", "/admin/user/disable"),
    ("POST", "/admin/user/enable"),
    ("POST", "/admin/user/delete"),
    ("POST", "/admin/user/password/reset"),
    ("POST", "/admin/user/session/revoke"),
    ("POST", "/admin/user/mfa/reset"),
    ("POST", "/admin/user/mfa/require"),
    ("GET", "/admin/group/list"),
    ("GET", "/admin/request/list"),
    ("POST", "/admin/request/approve"),
    ("POST", "/admin/request/reject"),
]

# the fields of a user of the contract; GET /me adds mfaAccess
USER_FIELD_LIST = [
    "userId", "userName", "name", "email", "status", "groupList", "isAdmin", "isMfaEnabled",
    "isMfaRequired", "timeMfaRequired", "cognitoStatus", "timeCreated", "identityList",
]

# parts of the test that could not run, with the reason; a run with any of
# them, or with a denied aws call, is INCOMPLETE
PART_SKIPPED_LIST = []


def test_run(args):
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    if args.clean:
        test_resources_clean(config)
        result_report()
        return

    item_list = args.items or ITEM_LIST_DEFAULT
    if "account" in item_list:
        flow_item_list = FLOW_ITEM_LIST
    else:
        flow_item_list = [item for item in FLOW_ITEM_LIST if item in item_list]
    names = names_temp_build(config)

    if "rule" in item_list:
        test_rule()
    if "cognito" in item_list or flow_item_list:
        test_pool_items(config, names, "cognito" in item_list, flow_item_list)
    if "user-table" in item_list:
        test_user_table(config, names)
    result_report()


def result_report():
    """end of a run: a run that was denied an aws call, or that left a part
    out, is not a passed run."""
    count_denied = denied_report()
    if PART_SKIPPED_LIST:
        print(f"\n== {len(PART_SKIPPED_LIST)} part(s) of the test did not run")
        for text in PART_SKIPPED_LIST:
            print(f"  {text}")
    if count_denied or PART_SKIPPED_LIST:
        print(f"\ntest INCOMPLETE: {check_count()} checks passed, see above for what did not run")
        raise SystemExit(2)
    print(f"\nall {check_count()} checks passed")


# ----------------------------------------------------------------------- names


def names_temp_build(config):
    """names of the temporary resources of one run. every name starts with
    {prefix}-temp-, which is what --clean matches."""
    prefix = config["name_prefix"]
    timestamp = timestamp_resource_make()
    prefix_temp = f"{prefix}-temp-{timestamp}"
    names = names_build({"name_prefix": prefix_temp})
    # stable across runs, see the header
    names["lambda_role"] = f"{prefix}-temp--account-api-role"
    names["user_pool"] = f"{prefix_temp}--{config['cognito']['user_pool']['name']}"[:128]
    # the user-table item has a table of its own: the one of the account
    # item may still be on its way out when the item starts
    names["table_user_item"] = f"{prefix_temp}--user-table-item"
    names["prefix_temp"] = prefix_temp
    names["timestamp"] = timestamp
    return names


def pool_config_temp_build(config, names):
    """the configured user pool under the temporary name, without the config
    users (a user of the config would be sent an invitation)."""
    pool_config = copy.deepcopy(config["cognito"]["user_pool"])
    pool_config["name"] = names["user_pool"]
    pool_config["users"] = []
    if "domain" in pool_config:
        # a domain prefix allows lowercase letters, digits and hyphens only
        domain_suffix = f"-temp-{names['timestamp'].replace('_', '-')}"
        domain_base = pool_config["domain"]["prefix"][: 63 - len(domain_suffix)].rstrip("-")
        pool_config["domain"]["prefix"] = f"{domain_base}{domain_suffix}"
    return pool_config


# ------------------------------------------------------ items: cognito, account


def test_pool_items(config, names, is_cognito_item, flow_item_list):
    """one temporary user pool for the pool checks and for the account
    service test."""
    cognito = cognito_client_make(config)
    pool_config = pool_config_temp_build(config, names)
    pool_name = pool_config["name"]
    domain = pool_config.get("domain", {}).get("prefix")
    if user_pool_find(cognito, pool_name) is not None:
        raise SystemExit(f"test suspended: user pool already exists: {pool_name}")
    if domain is not None:
        is_checked, domain_answer = step_try(
            f"whether the user pool domain {domain} is free checked",
            cognito.describe_user_pool_domain, Domain=domain,
        )
        if not is_checked:
            # a domain that cannot be checked to be free is not created
            PART_SKIPPED_LIST.append(
                "cognito: the domain of the temporary user pool (the pool is made without one)"
            )
            del pool_config["domain"]
        elif domain_answer.get("DomainDescription", {}).get("UserPoolId"):
            raise SystemExit(f"test suspended: user pool domain already exists: {domain}")

    pool = None
    try:
        step(f"temporary user pool: create {pool_name}")
        pool = temp_pool_ensure(cognito, pool_config)
        if is_cognito_item:
            test_cognito(cognito, pool_config, pool)
        if flow_item_list:
            test_account(config, names, cognito, pool, flow_item_list)
    finally:
        if pool is not None or user_pool_find(cognito, pool_name) is not None:
            step("temporary user pool: remove")
            step_try(
                f"temporary user pool {pool_name} deleted (it is left on aws: remove it "
                "with test.py --clean once the permission is there)",
                user_pool_delete, cognito, pool_name,
            )


def temp_pool_ensure(cognito, pool_config):
    """the same ensure steps the deployed pool goes through. returns
    { pool_id, client_ids, is_mfa_set }."""
    pool_id = user_pool_ensure(cognito, pool_config)
    is_mfa_set, _ = step_try(
        MFA_NEED_TEXT, mfa_ensure, cognito, pool_id, pool_config,
        action_also_list=MFA_ACTION_LIST,
    )
    resource_servers_ensure(cognito, pool_id, pool_config.get("resource_servers", []))
    client_ids = app_clients_ensure(cognito, pool_id, pool_config.get("app_clients", {}))
    public_signup_ensure(cognito, pool_id, pool_config)
    groups_ensure(cognito, pool_id, pool_config.get("groups", []))
    if "domain" in pool_config:
        domain_ensure(cognito, pool_id, pool_config["domain"])
    return {"pool_id": pool_id, "client_ids": client_ids, "is_mfa_set": is_mfa_set}


def test_cognito(cognito, pool_config, pool):
    step("cognito: the temporary user pool is set as the config says")
    pool_id = pool["pool_id"]
    check(
        user_pool_find(cognito, pool_config["name"]) == pool_id,
        "temporary user pool exists under the expected name",
    )
    pool_desc = cognito.describe_user_pool(UserPoolId=pool_id)["UserPool"]
    check(
        pool_desc["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"] is True,
        "accounts are created by an administrator only (no self sign-up)",
    )
    if pool["is_mfa_set"]:
        check(pool_desc.get("MfaConfiguration") == "OPTIONAL", "MFA of the pool is optional")
        mfa = cognito.get_user_pool_mfa_config(UserPoolId=pool_id)
        check(
            mfa.get("SoftwareTokenMfaConfiguration", {}).get("Enabled") is True,
            "authenticator apps (TOTP) are enabled",
        )
    else:
        PART_SKIPPED_LIST.append("cognito: MFA settings of the pool not checked (setting them was denied)")

    client_doc = cognito.describe_user_pool_client(
        UserPoolId=pool_id, ClientId=pool["client_ids"]["doc"]
    )["UserPoolClient"]
    check("ClientSecret" not in client_doc, "doc client has no secret")
    check(
        sorted(client_doc["ExplicitAuthFlows"])
        == ["ALLOW_REFRESH_TOKEN_AUTH", "ALLOW_USER_PASSWORD_AUTH", "ALLOW_USER_SRP_AUTH"],
        "doc client allows password, srp and refresh token sign-in",
    )
    check(client_doc.get("EnableTokenRevocation") is True, "doc client: token revocation on")
    check(
        client_doc.get("PreventUserExistenceErrors") == "ENABLED",
        "doc client: user existence errors hidden",
    )
    check(
        (client_doc.get("AccessTokenValidity"), client_doc.get("IdTokenValidity"),
         client_doc.get("RefreshTokenValidity"))
        == (60, 60, 30)
        and client_doc.get("TokenValidityUnits")
        == {"AccessToken": "minutes", "IdToken": "minutes", "RefreshToken": "days"},
        "doc client: access and id token 60 minutes, refresh token 30 days",
    )
    check(
        client_doc.get("AllowedOAuthFlowsUserPoolClient") is False,
        "doc client is not offered to the hosted ui",
    )
    client_web = cognito.describe_user_pool_client(
        UserPoolId=pool_id, ClientId=pool["client_ids"]["web"]
    )["UserPoolClient"]
    check(
        client_web.get("AllowedOAuthFlowsUserPoolClient") is True
        and client_web.get("AllowedOAuthFlows") == ["code"],
        "web client keeps its hosted ui (oauth code flow)",
    )

    group_dict = {
        group["GroupName"]: group.get("Description")
        for group in cognito.list_groups(UserPoolId=pool_id)["Groups"]
    }
    check(
        all(name in group_dict for name in group_name_list(pool_config["groups"])),
        f"every configured group exists: {', '.join(sorted(group_dict))}",
    )
    check(bool(group_dict.get("account-admin")), "group account-admin has its description")

    step("cognito: re-ensure changes nothing")
    pool_id_again = user_pool_ensure(cognito, pool_config)
    client_ids_again = app_clients_ensure(cognito, pool_id, pool_config.get("app_clients", {}))
    groups_ensure(cognito, pool_id, pool_config.get("groups", []))
    check(pool_id_again == pool_id, "re-ensure keeps the same user pool")
    check(client_ids_again == pool["client_ids"], "re-ensure keeps the same app clients")
    client_doc_again = cognito.describe_user_pool_client(
        UserPoolId=pool_id, ClientId=pool["client_ids"]["doc"]
    )["UserPoolClient"]
    check(
        client_doc_again["LastModifiedDate"] == client_doc["LastModifiedDate"],
        "re-ensure does not rewrite the doc client",
    )


# ------------------------------------------------------------ item: user-table


# ------------------------------------------------------------------ item: rule


def test_rule():
    """the MFA rule of the shared module, which the account service, the
    storage service and the share service apply alike. pure: no aws."""
    step("rule: the MFA rule every service applies (user_identity_util, no aws)")
    time_required = 1790000000000
    item = {"user_id": {"S": "rule0user0id0000"}, "auth_id": {"S": "profile"}, "status": {"S": "active"}}
    profile_free = profile_parse(item)
    check(
        profile_free["mfa_required"] is False and profile_free["mfa_required_time"] == 0
        and profile_free["mfa_enabled_time"] == 0,
        "a profile row without the MFA fields (every row from before): not required, no times",
    )

    def profile_build(time_enabled, time_required_row=time_required):
        item_mfa = dict(item, mfa_required={"BOOL": True}, mfa_required_time={"N": str(time_required_row)})
        if time_enabled:
            item_mfa["mfa_enabled_time"] = {"N": str(time_enabled)}
        return profile_parse(item_mfa)

    profile_app = profile_build(time_required - 60000)
    check(
        (profile_app["mfa_required"], profile_app["mfa_required_time"], profile_app["mfa_enabled_time"])
        == (True, time_required, time_required - 60000),
        "a profile row with the MFA fields: required, since when, the app on since when",
    )
    check(claims_auth_time_ms({"auth_time": "1790000000"}) == time_required, "auth_time as api gateway passes it (text), in ms")
    check(claims_auth_time_ms({"auth_time": 1790000000}) == time_required, "auth_time as a number")
    check(
        claims_auth_time_ms({}) == 0 and claims_auth_time_ms({"auth_time": "soon"}) == 0,
        "no auth_time, or one that is no number: 0 (a session before anything)",
    )

    second_required = time_required // 1000
    claims_before = {"sub": "s", "auth_time": str(second_required - 1)}
    claims_after = {"sub": "s", "auth_time": str(second_required + 1)}
    for profile, claims, access, refusal_expected, text in [
        (profile_free, claims_before, MFA_ACCESS_OK, None, "not required: any session is served"),
        (profile_build(0), claims_after, MFA_ACCESS_SETUP_REQUIRED, (-8, "mfaSetupRequired"),
         "required, no authenticator app on: -8 mfaSetupRequired, whenever the session signed in"),
        (profile_app, claims_before, MFA_ACCESS_SIGN_IN_REQUIRED, (-7, "mfaSignInRequired"),
         "required, the app on, the session signed in before the requirement: -7 mfaSignInRequired"),
        (profile_build(time_required + 60000), claims_after, MFA_ACCESS_SIGN_IN_REQUIRED, (-7, "mfaSignInRequired"),
         "required, the session signed in before the app was turned on: -7 mfaSignInRequired"),
        (profile_app, claims_after, MFA_ACCESS_OK, None, "required, the session signed in after both: served"),
        (profile_app, {"sub": "s"}, MFA_ACCESS_SIGN_IN_REQUIRED, (-7, "mfaSignInRequired"),
         "required, a token without auth_time: -7 mfaSignInRequired"),
        (profile_build(time_required - 60000, time_required + 500), {"sub": "s", "auth_time": str(second_required)},
         MFA_ACCESS_SIGN_IN_REQUIRED, (-7, "mfaSignInRequired"),
         "a sign-in within the second of the requirement counts as before it (auth_time is whole seconds)"),
    ]:
        refusal = mfa_refusal_get(profile, claims)
        check(
            mfa_access_get(profile, claims) == access
            and (refusal[:2] if refusal else None) == refusal_expected
            and (refusal is None or isinstance(refusal[2], str) and refusal[2]),
            f"{text} (mfaAccess {access})",
        )


# ------------------------------------------------------------ item: user-table


def test_user_table(config, names):
    step("user-table: temporary table create -> rows of the shared module -> delete")
    table_name = names["table_user_item"]
    dynamodb = aws_client_make(config, "dynamodb")
    table_absent_check(dynamodb, table_name)

    is_created = False
    try:
        user_table_ensure(dynamodb, table_name)
        is_created = True
        user_table_ensure(dynamodb, table_name)

        # a user as the earlier ensure script wrote it: the script marker row
        # and the identity row, no profile row, no lock row
        user_id_legacy = "legacy0user0id00"
        sub_legacy = f"sub-legacy-{names['timestamp']}"
        auth_id_legacy = auth_id_build(AUTH_SYSTEM_COGNITO, sub_legacy)
        for auth_id, attribute_dict in [
            ("script", {"auth_system_type": {"S": "script"}}),
            (auth_id_legacy, {"auth_system_type": {"S": AUTH_SYSTEM_COGNITO},
                              "user_id_from_auth": {"S": sub_legacy}}),
        ]:
            item = {"user_id": {"S": user_id_legacy}, "auth_id": {"S": auth_id}}
            item.update(attribute_dict)
            dynamodb.put_item(TableName=table_name, Item=item)
        check(
            gsi_user_id_get(dynamodb, table_name, auth_id_legacy) == user_id_legacy,
            "identity -> user_id through gsi_auth_id (how the deployed lambdas read it)",
        )
        profile, is_user_created = user_ensure(
            dynamodb, table_name, AUTH_SYSTEM_COGNITO, sub_legacy,
            username="legacy", email="legacy@example.com", origin="script",
        )
        check(
            not is_user_created and profile["user_id"] == user_id_legacy,
            "a user from before profile rows keeps its user_id",
        )
        check(
            profile["status"] == STATUS_ACTIVE and profile["origin"] == "legacy",
            "it gets a profile row, active",
        )
        check(
            user_id_find(dynamodb, table_name, auth_id_legacy) == user_id_legacy,
            "it gets a lock row pointing at the same user_id",
        )
        check(
            gsi_user_id_get(dynamodb, table_name, auth_id_legacy) == user_id_legacy,
            "gsi_auth_id still answers the same user_id (profile and lock rows do not disturb it)",
        )

        # an identity the table does not know yet
        sub_new = f"sub-new-{names['timestamp']}"
        profile_new, is_user_created = user_ensure(
            dynamodb, table_name, AUTH_SYSTEM_COGNITO, sub_new,
            username="new", email="new@example.com", name="New", origin="script",
        )
        check(
            is_user_created and bool(ID_PATTERN.match(profile_new["user_id"])),
            "an unknown identity becomes a user with a random id",
        )
        profile_again, is_user_created = user_ensure(
            dynamodb, table_name, AUTH_SYSTEM_COGNITO, sub_new, origin="script"
        )
        check(
            not is_user_created and profile_again["user_id"] == profile_new["user_id"],
            "ensuring it again changes nothing",
        )
        profile_resolved = user_resolve(dynamodb, table_name, {"sub": sub_new}, is_cached=False)
        check(
            profile_resolved["user_id"] == profile_new["user_id"]
            and profile_resolved["status"] == STATUS_ACTIVE,
            "a service resolves the token subject to the same user (user_resolve)",
        )
        check(
            gsi_user_id_get(dynamodb, table_name, auth_id_build(AUTH_SYSTEM_COGNITO, sub_new))
            == profile_new["user_id"],
            "the new identity is found through gsi_auth_id too",
        )

        # a service keeps the user id of an identity, never the profile: what
        # the account service writes into it shows at the very next request
        claims_new = {"sub": sub_new, "auth_time": "1790000000"}
        user_resolve(dynamodb, table_name, claims_new)
        dynamodb.update_item(
            TableName=table_name,
            Key={"user_id": {"S": profile_new["user_id"]}, "auth_id": {"S": "profile"}},
            UpdateExpression="SET #status = :status, mfa_required = :required, mfa_required_time = :time",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":status": {"S": STATUS_DISABLED}, ":required": {"BOOL": True}, ":time": {"N": "1790000060000"},
            },
        )
        profile_resolved = user_resolve(dynamodb, table_name, claims_new)
        check(
            profile_resolved["user_id"] == profile_new["user_id"] and profile_resolved["status"] == STATUS_DISABLED
            and profile_resolved["mfa_required"] is True and profile_resolved["mfa_required_time"] == 1790000060000,
            "a change of the profile row shows at the next resolve (only the user id is cached)",
        )
        check(
            mfa_refusal_get(profile_resolved, claims_new)[:2] == (-8, "mfaSetupRequired"),
            "and the rule reads it: required, no app (-8 mfaSetupRequired)",
        )
    finally:
        if is_created:
            table_delete(dynamodb, table_name)


def gsi_user_id_get(dynamodb, table_name, auth_id):
    """identity -> user_id the way the lambdas deployed before the shared
    module read it: a query of gsi_auth_id. a gsi is eventually consistent,
    so a fresh row is waited for."""
    time_end = time.time() + SETTLE_SEC
    while True:
        item_list = dynamodb.query(
            TableName=table_name,
            IndexName=GSI_AUTH_ID,
            KeyConditionExpression="auth_id = :auth_id",
            ExpressionAttributeValues={":auth_id": {"S": auth_id}},
        )["Items"]
        if item_list:
            return item_list[0]["user_id"]["S"]
        if time.time() > time_end:
            return None
        time.sleep(1)


def table_absent_check(dynamodb, table_name):
    try:
        dynamodb.describe_table(TableName=table_name)
    except dynamodb.exceptions.ResourceNotFoundException:
        return
    raise SystemExit(f"test suspended: table already exists: {table_name}")


# --------------------------------------------------------------- item: account


def test_account(config, names, cognito, pool, flow_item_list):
    """temp tables + temp lambda on the temp pool -> the selected flows ->
    removal. START READING HERE for what the account test covers."""
    ctx = None
    try:
        step(f"account: create temp account service, prefix {names['prefix_temp']}")
        ctx = account_stack_create(config, names, cognito, pool)
        account_user_set_create(ctx)

        if "public" in flow_item_list:
            flow_public(ctx)
        if "me" in flow_item_list:
            flow_me(ctx)
        if "refusal" in flow_item_list:
            flow_refusal(ctx)
        if "format" in flow_item_list:
            flow_format(ctx)
        if "admin" in flow_item_list:
            if not ctx["is_mfa_set"]:
                PART_SKIPPED_LIST.append(
                    "account: the admin flow (every /admin route as an account admin, the "
                    "self-lockout rules) needs a test user with MFA; the temporary pool "
                    "could not be set to allow authenticator apps"
                )
            else:
                flow_admin(ctx)
    finally:
        step("account: remove temp account service")
        error_list = account_stack_delete(config, names)
        if error_list and sys.exc_info()[0] is None:
            raise error_list[0]


def flow_admin(ctx):
    """the admin routes, called by an account admin with MFA turned on."""
    step("admin: an account admin turns on its authenticator app")
    mfa_turn_on(ctx, ctx["user"]["admin"])
    step("admin: every route answers the one format to an account admin too")
    format_walk(ctx, [("an account admin", claims_build(ctx["user"]["admin"]))])
    flow_admin_group(ctx)
    flow_admin_user_list(ctx)
    flow_admin_user_create(ctx)
    flow_admin_user_update(ctx)
    flow_admin_self(ctx)
    flow_admin_user_disable(ctx)
    flow_admin_session_revoke(ctx)
    flow_admin_password_reset(ctx)
    flow_admin_request(ctx)
    flow_admin_user_delete(ctx)
    flow_admin_mfa_require(ctx)
    flow_admin_mfa_require_self(ctx)
    flow_admin_mfa_reset(ctx)


def account_stack_create(config, names, cognito, pool):
    """the temp account service: user table, request table, lambda (stable
    role). the temp lambda sends no email and keeps few open requests."""
    region = config["aws"]["region_name"]
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    account_id = aws_client_make(config, "sts").get_caller_identity()["Account"]

    table_absent_check(dynamodb, names["table_user"])
    table_absent_check(dynamodb, names["table_request"])
    try:
        lambda_client.get_function(FunctionName=names["lambda_function"])
        raise SystemExit(f"test suspended: lambda already exists: {names['lambda_function']}")
    except lambda_client.exceptions.ResourceNotFoundException:
        pass

    config_temp = copy.deepcopy(config)
    config_temp["account_service"]["is_email_sent"] = False
    config_temp["account_service"]["register_request"]["open_count_max"] = REQUEST_OPEN_COUNT_MAX_TEST

    client_id = pool["client_ids"][config["account_service"]["cognito"]["app_client"]]
    user_table_ensure(dynamodb, names["table_user"])
    table_request_ensure(dynamodb, names["table_request"])
    role_arn = account_role_ensure(iam, names, region, account_id, pool["pool_id"])
    account_lambda_ensure(lambda_client, names, config_temp, role_arn, pool["pool_id"], client_id)
    lambda_client.get_waiter("function_active_v2").wait(FunctionName=names["lambda_function"])

    ctx = {
        "config": config_temp,
        "names": names,
        "region": region,
        "cognito": cognito,
        "dynamodb": dynamodb,
        "lambda_client": lambda_client,
        "pool_id": pool["pool_id"],
        "client_id": client_id,
        "is_mfa_set": pool["is_mfa_set"],
        "group_admin": config["account_service"]["cognito"]["group_admin"],
        "group_default_list": config["account_service"]["cognito"]["group_default_list"],
        "user": {},
    }
    account_stack_ready_wait(ctx)
    return ctx


def account_stack_ready_wait(ctx):
    """the reused role had its policy rewritten for the names of this run,
    and iam needs a moment to apply it: until then the lambda is denied its
    own tables and pool and fails. after a pause, a request that reads the
    user table and the pool (a /me of nobody) is repeated until the service
    answers it."""
    claims = {"sub": "00000000-0000-0000-0000-000000000000", "username": "nobody", "token_use": "access"}
    time.sleep(IAM_PROPAGATE_PAUSE_SEC)
    time_start = time.time()
    while True:
        answer = api_call(ctx, claims, "GET", "/me", is_failure_expected=True)
        if answer["httpStatus"] != 500:
            return
        time_waited = int(time.time() - time_start)
        if time_waited > IAM_PROPAGATE_WAIT_SEC:
            raise TestFail(f"the temp account service still fails after {time_waited} sec: {answer}")
        print(f"  waiting for the role policy to take effect... ({time_waited} sec)")
        time.sleep(10)


def account_stack_delete(config, names):
    """try every delete even if one fails. the execution role is NOT deleted:
    it is reused across runs; --clean removes it."""
    dynamodb = aws_client_make(config, "dynamodb")
    lambda_client = aws_client_make(config, "lambda")
    logs = aws_client_make(config, "logs")
    error_list = []
    for text, operation, client, resource_name in [
        ("lambda function", lambda_delete, lambda_client, names["lambda_function"]),
        # lambda made a log group for the function at its first invocation
        ("log group of the lambda function", lambda_log_group_delete, logs, names["lambda_function"]),
        ("table", table_delete, dynamodb, names["table_user"]),
        ("table", table_delete, dynamodb, names["table_request"]),
    ]:
        try:
            step_try(
                f"{text} {resource_name} deleted (it is left on aws: remove it with test.py --clean)",
                operation, client, resource_name,
            )
        except Exception as error:
            error_list.append(error)
            print(f"cleanup failed for {resource_name}: {error}")
    return error_list


def account_user_set_create(ctx):
    """the people of the test, made in the temp pool directly (as accounts
    made in the aws console) and signed in the way a page signs in:
      admin  in the admin group; turns MFA on in the admin flow
      admin_plain  in the admin group, never turns MFA on
      plain  no admin group
      mfa    no admin group; turns MFA on, for the MFA reset
      required  no admin group; MFA is required of it (mfa/require)"""
    step("account: test users sign in through the doc client (public api of cognito)")
    group_admin = ctx["group_admin"]
    for key, group_list in [
        ("admin", [group_admin] + ctx["group_default_list"]),
        ("admin_plain", [group_admin]),
        ("plain", ctx["group_default_list"]),
        ("mfa", []),
        ("required", ctx["group_default_list"]),
    ]:
        user = pool_user_make(ctx, key.replace("_", "-"), group_list)
        session_start(ctx, user)
        ctx["user"][key] = user
    claims_token = token_claims_get(ctx["user"]["admin"]["token"]["AccessToken"])
    check(
        claims_token.get("token_use") == "access"
        and claims_token.get("username") == ctx["user"]["admin"]["username"]
        and claims_token.get("sub") == ctx["user"]["admin"]["sub"]
        and claims_token.get("client_id") == ctx["client_id"]
        and group_admin in claims_token.get("cognito:groups", []),
        "an access token carries what the service reads: sub, username, groups, client",
    )


# ---------------------------------------------------------------- flow: public


def flow_public(ctx):
    step("public: GET /status")
    answer = api_call(ctx, None, "GET", "/status")
    check(answer["code"] == 0 and answer["httpStatus"] == 200, f"status answers: {answer}")
    data = answer["data"]
    check(
        data["service"] == "react-doc-account" and data["contractVersion"] == 1,
        "it names the service and the contract version",
    )
    check(
        data["auth"]
        == {"kind": "cognito", "region": ctx["region"], "userPoolId": ctx["pool_id"],
            "clientId": ctx["client_id"]},
        "it tells what to sign in with: region, user pool, the doc client",
    )
    check(data["isRegisterRequestOffered"] is True, "it offers requests for an account")

    step("public: POST /register/request")
    answer = api_call(
        ctx, None, "POST", "/register/request",
        {"email": "Asker-1@Example.com", "name": " Asker One ", "note": "please"},
    )
    check(answer["code"] == 0 and answer["httpStatus"] == 200, f"a request is recorded: {answer}")
    request_id = answer["data"]["requestId"]
    check(bool(ID_PATTERN.match(request_id)), "the request id is a random 0-9a-z id")
    answer = api_call(
        ctx, None, "POST", "/register/request", {"email": "asker-1@example.com", "name": "Again"}
    )
    check(
        answer["code"] == 0 and answer["data"]["requestId"] == request_id,
        "the same email again is answered the same, and keeps its one request",
    )
    for body, text in [
        ({"email": "not-an-email", "name": "x"}, "an email that is not well-formed"),
        ({"email": "asker-9@example.com"}, "a missing name"),
        ({"email": "asker-9@example.com", "name": "  "}, "an empty name"),
        ({"email": "asker-9@example.com", "name": "x", "note": "n" * 1001}, "a note that is too long"),
        ({"name": "x"}, "a missing email"),
    ]:
        answer = api_call(ctx, None, "POST", "/register/request", body)
        check(answer["code"] == -1 and answer["httpStatus"] == 400, f"{text} is a bad request (-1)")
    answer = api_call(ctx, None, "POST", "/register/request", body_raw="{not json")
    check(answer["code"] == -1, "a body that is not json is a bad request (-1)")

    for number in (2, 3):
        answer = api_call(
            ctx, None, "POST", "/register/request",
            {"email": f"asker-{number}@example.com", "name": f"Asker {number}"},
        )
        check(answer["code"] == 0, f"request {number} of {REQUEST_OPEN_COUNT_MAX_TEST} is recorded")
    answer = api_call(
        ctx, None, "POST", "/register/request", {"email": "asker-4@example.com", "name": "Asker 4"}
    )
    check(
        answer["code"] == -10 and answer["httpStatus"] == 413
        and answer["data"] == {"limit": "requestOpenCount"},
        f"one request more than the service keeps is over the limit (-10): {answer}",
    )
    answer = api_call(
        ctx, None, "POST", "/register/request", {"email": "asker-1@example.com", "name": "Again"}
    )
    check(
        answer["code"] == -10,
        "the full service answers a known email the same as an unknown one",
    )
    row_list = table_row_list(ctx, ctx["names"]["table_request"])
    row_type_list = sorted(row["row_type"]["S"] for row in row_list)
    check(
        row_type_list == ["email"] * 3 + ["request"] * 3,
        "the table holds one request row and one email row per request",
    )
    day_list = [(int(row["expire_at"]["N"]) - time.time()) / 86400 for row in row_list]
    check(all(29.9 < day <= 30 for day in day_list), "every row expires 30 days from now")
    row_request = [row for row in row_list if row["row_key"]["S"] == request_id][0]
    check(
        row_request["email"]["S"] == "asker-1@example.com" and row_request["name"]["S"] == "Asker One",
        "the email is kept in lower case, the name trimmed",
    )

    step("public: what is not a route, what needs a token")
    answer = api_call(ctx, None, "GET", "/nothing")
    check(answer["code"] == -3 and answer["httpStatus"] == 404, "an unknown route is not found (-3)")
    answer = api_call(ctx, None, "GET", "/me")
    check(answer["code"] == -7 and answer["httpStatus"] == 401, "/me without a token is not signed in (-7)")
    claims_id_token = dict(claims_build(ctx["user"]["plain"]), token_use="id")
    answer = api_call(ctx, claims_id_token, "GET", "/me")
    check(answer["code"] == -7, "an id token instead of the access token is refused (-7)")


# -------------------------------------------------------------------- flow: me


def flow_me(ctx):
    step("me: the first /me of a person the user table does not know")
    user = ctx["user"]["plain"]
    auth_id = auth_id_build(AUTH_SYSTEM_COGNITO, user["sub"])
    check(
        user_id_find(ctx["dynamodb"], ctx["names"]["table_user"], auth_id) is None,
        "the user table does not know the person yet",
    )
    answer = api_call(ctx, claims_build(user), "GET", "/me")
    check(answer["code"] == 0, f"/me answers: {answer}")
    me = answer["data"]["user"]
    check(bool(ID_PATTERN.match(me["userId"])), "the person got a user id of our own")
    check(
        me["userName"] == user["username"] and me["email"] == user["email"],
        "user name and email are the ones of the pool",
    )
    check(
        me["status"] == "active" and me["cognitoStatus"] == "CONFIRMED",
        "the account is active, its password is set",
    )
    check(
        me["groupList"] == sorted(ctx["group_default_list"]) and me["isAdmin"] is False,
        "its groups are listed, it is no admin",
    )
    check(me["isMfaEnabled"] is False, "MFA is not turned on")
    check(
        me["identityList"] == [{"authSystemType": "cognito", "userIdFromAuth": user["sub"]}],
        "its one identity is the cognito subject",
    )
    check(bool(TIME_TEXT_PATTERN.match(me["timeCreated"])), f"timeCreated is project time text: {me['timeCreated']}")
    check(
        sorted(me) == sorted(USER_FIELD_LIST + ["mfaAccess"]),
        "the user of /me has exactly the fields of the contract (the user, and mfaAccess)",
    )
    check(
        me["isMfaRequired"] is False and me["timeMfaRequired"] == "" and me["mfaAccess"] == "ok",
        "MFA is not required of it, and its session is served (mfaAccess ok)",
    )
    user["user_id"] = me["userId"]
    check(
        user_id_find(ctx["dynamodb"], ctx["names"]["table_user"], auth_id) == me["userId"],
        "the user table knows the person now (lock row)",
    )
    profile = profile_get(ctx["dynamodb"], ctx["names"]["table_user"], me["userId"])
    check(
        profile is not None and profile["status"] == STATUS_ACTIVE and profile["email"] == user["email"],
        "with a profile row, active",
    )
    answer = api_call(ctx, claims_build(user, is_group_text=False), "GET", "/me")
    check(
        answer["code"] == 0 and answer["data"]["user"]["userId"] == me["userId"],
        "the next /me answers the same user id",
    )

    step("me: POST /me/name/set")
    answer = api_call(ctx, claims_build(user), "POST", "/me/name/set", {"name": " Plain Person "})
    check(
        answer["code"] == 0 and answer["data"]["user"]["name"] == "Plain Person",
        f"the name is set: {answer}",
    )
    check(pool_user_get(ctx, user["username"])["name"] == "Plain Person", "the pool carries the name too")
    answer = api_call(ctx, claims_build(user), "GET", "/me")
    check(answer["data"]["user"]["name"] == "Plain Person", "/me answers the new name")
    for body, text in [({}, "a missing name"), ({"name": ""}, "an empty name"),
                       ({"name": "n" * 101}, "a name that is too long"), ({"name": 5}, "a name that is no text")]:
        answer = api_call(ctx, claims_build(user), "POST", "/me/name/set", body)
        check(answer["code"] == -1, f"{text} is a bad request (-1)")
    answer = api_call(ctx, claims_build(user), "POST", "/me/unknown", {})
    check(answer["code"] == -3, "an unknown /me route is not found (-3)")


# --------------------------------------------------------------- flow: refusal


def flow_refusal(ctx):
    step("refusal: every admin route without the admin group")
    user_count = len(pool_user_list(ctx))
    claims_plain = claims_build(ctx["user"]["plain"])
    for method, path in ADMIN_ROUTE_LIST:
        answer = api_call(ctx, claims_plain, method, path, {} if method == "POST" else None)
        check(
            answer["code"] == -8 and answer["httpStatus"] == 403
            and answer["data"] == {"reason": "adminRequired"},
            f"{method} {path}: -8 adminRequired",
        )

    step("refusal: every admin route in the admin group, without MFA")
    claims_admin_plain = claims_build(ctx["user"]["admin_plain"])
    for method, path in ADMIN_ROUTE_LIST:
        answer = api_call(ctx, claims_admin_plain, method, path, {} if method == "POST" else None)
        check(
            answer["code"] == -8 and answer["httpStatus"] == 403
            and answer["data"] == {"reason": "mfaRequired"},
            f"{method} {path}: -8 mfaRequired",
        )

    step("refusal: a token older than a change of groups")
    claims_stale = claims_build(ctx["user"]["plain"], group_list=[ctx["group_admin"]])
    answer = api_call(ctx, claims_stale, "GET", "/admin/user/list")
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "adminRequired"},
        "a token that says admin while the pool does not is refused (adminRequired)",
    )
    answer = api_call(
        ctx, claims_admin_plain, "POST", "/admin/user/create", {"email": "sneak@example.com"}
    )
    check(answer["code"] == -8, "a refused create is refused")
    check(len(pool_user_list(ctx)) == user_count, "and no refused request made an account")


# ---------------------------------------------------------------- flow: format


def flow_format(ctx):
    """every answer of the service is {code, message, data}. api_call holds
    each answer of the whole test to that; this flow makes sure every route
    was walked, with callers that are answered differently."""
    step("format: every route of the contract answers {code, message, data}")
    caller_list = [
        ("nobody", None),
        ("a user", claims_build(ctx["user"]["plain"])),
        ("an admin without MFA", claims_build(ctx["user"]["admin_plain"])),
    ]
    format_walk(ctx, caller_list)

    step("format: what is not a proper request")
    claims = claims_build(ctx["user"]["plain"])
    for method, path, claims_route in [
        ("GET", "/nothing", None),
        ("POST", "/nothing", None),
        ("GET", "/admin/nothing", claims),
        ("POST", "/me/nothing", claims),
        ("DELETE", "/me", claims),
    ]:
        answer = api_call(ctx, claims_route, method, path)
        check(answer["code"] == -3 and answer["httpStatus"] == 404, f"{method} {path}: an unknown route answers the format (-3)")
    for method, path in PUBLIC_ROUTE_LIST + ME_ROUTE_LIST + ADMIN_ROUTE_LIST:
        if method != "POST":
            continue
        for body_raw, text in [("{not json", "a body that is not json"), ("[1, 2]", "a body that is a list")]:
            answer = api_call(ctx, claims_build(ctx["user"]["admin_plain"]), method, path, body_raw=body_raw)
            check(answer["code"] == -1 and answer["httpStatus"] == 400, f"{method} {path}: {text} answers the format (-1)")

    step("format: a request that fails inside the service")
    # two events api gateway never sends, so the code of the service raises
    # where it expects none: the catch-all around the handler must still
    # answer the format, with a negative code and http 500
    for event, text in [
        ({"rawPath": "/status"}, "an event without a request context"),
        (
            {"requestContext": {"http": {"method": "POST"}}, "rawPath": "/register/request", "body": 5},
            "POST /register/request with a body that is not text",
        ),
    ]:
        answer = event_call(ctx, event)
        check(
            answer["httpStatus"] == 500 and answer["code"] < 0
            and isinstance(answer.get("message"), str) and "data" not in answer,
            f"{text}: http 500, the format, a negative code: {answer}",
        )
    answer = api_call(ctx, None, "GET", "/status")
    check(answer["code"] == 0, "and the service answers the next request as usual")


def format_walk(ctx, caller_list):
    """call every route of the contract as each caller, with an empty body
    (nothing is changed by it: a route that gets through answers a missing
    argument). api_call fails the test on an answer outside the format."""
    for method, path in PUBLIC_ROUTE_LIST + ME_ROUTE_LIST + ADMIN_ROUTE_LIST:
        code_list = []
        for _, claims in caller_list:
            answer = api_call(ctx, claims, method, path, {} if method == "POST" else None)
            code_list.append(answer["code"])
        text_code = ", ".join(f"{text} {code}" for (text, _), code in zip(caller_list, code_list))
        check(True, f"{method} {path}: the format for every caller ({text_code})")


# ----------------------------------------------------------------- flow: admin


def admin_call(ctx, method, path, body=None):
    return api_call(ctx, claims_build(ctx["user"]["admin"]), method, path, body)


def flow_admin_group(ctx):
    step("admin: GET /admin/group/list")
    answer = admin_call(ctx, "GET", "/admin/group/list")
    check(answer["code"] == 0, f"the groups are listed: {answer}")
    group_dict = {group["name"]: group for group in answer["data"]["groupList"]}
    name_configured_list = group_name_list(ctx["config"]["cognito"]["user_pool"]["groups"])
    check(sorted(group_dict) == sorted(name_configured_list), "they are the groups of the pool")
    check(
        group_dict[ctx["group_admin"]]["isAdminGroup"] is True
        and [name for name, group in group_dict.items() if group["isAdminGroup"]] == [ctx["group_admin"]],
        "exactly the admin group is marked isAdminGroup",
    )
    check(bool(group_dict[ctx["group_admin"]]["description"]), "a group carries its description")
    check(
        sorted(name for name, group in group_dict.items() if group["isDefault"])
        == sorted(ctx["group_default_list"]),
        f"exactly the default groups of the service are marked isDefault: {ctx['group_default_list']}",
    )
    check(
        all(sorted(group) == ["description", "isAdminGroup", "isDefault", "name"] for group in group_dict.values()),
        "a group has exactly the fields of the contract",
    )


def flow_admin_user_list(ctx):
    step("admin: GET /admin/user/list")
    answer = admin_call(ctx, "GET", "/admin/user/list")
    check(answer["code"] == 0, f"the users are listed: code {answer['code']} {answer.get('message', '')}")
    user_dict = {user["userName"]: user for user in answer["data"]["userList"]}
    for key, user in ctx["user"].items():
        check(user["username"] in user_dict, f"test user {key} is listed")
        user["user_id"] = user_dict[user["username"]]["userId"]
    check(
        all(ID_PATTERN.match(user["userId"]) for user in user_dict.values()),
        "every account has a user id (an account the user table did not know was added)",
    )
    admin = user_dict[ctx["user"]["admin"]["username"]]
    check(
        admin["isAdmin"] is True and admin["isMfaEnabled"] is True,
        "the admin is listed as admin, with MFA turned on",
    )
    admin_plain = user_dict[ctx["user"]["admin_plain"]["username"]]
    check(
        admin_plain["isAdmin"] is True and admin_plain["isMfaEnabled"] is False,
        "the admin without MFA is listed as such",
    )
    check(
        user_dict[ctx["user"]["plain"]["username"]]["groupList"] == sorted(ctx["group_default_list"]),
        "the groups of a user are listed",
    )
    check(
        all(sorted(user) == sorted(USER_FIELD_LIST) for user in user_dict.values()),
        "a listed user has exactly the fields of the contract (mfaAccess is of /me only)",
    )
    table_name = ctx["names"]["table_user"]
    check(
        profile_get(ctx["dynamodb"], table_name, admin["userId"])["mfa_enabled_time"] > 0
        and profile_get(ctx["dynamodb"], table_name, admin_plain["userId"])["mfa_enabled_time"] == 0,
        "the list brought the profile rows in step with the pool: the time the app of the admin was turned on",
    )


def flow_admin_user_create(ctx):
    step("admin: POST /admin/user/create")
    answer = admin_call(ctx, "POST", "/admin/user/create", {"email": "New-1@Example.com"})
    check(answer["code"] == 0, f"an account is created from an email alone: {answer}")
    created = answer["data"]["user"]
    check(created["userName"] == "new-1@example.com", "the user name defaults to the email")
    check(
        created["groupList"] == sorted(ctx["group_default_list"]),
        "it gets the default groups of the service",
    )
    check(
        created["cognitoStatus"] == "FORCE_CHANGE_PASSWORD" and created["status"] == "active",
        "its first sign-in is pending (temporary password)",
    )
    pool_user = pool_user_get(ctx, "new-1@example.com")
    check(
        pool_user["email"] == "new-1@example.com" and pool_user["email_verified"] == "true",
        "the pool holds its email, marked verified",
    )
    check(
        created["identityList"] == [{"authSystemType": "cognito", "userIdFromAuth": pool_user["sub"]}],
        "the user table maps its cognito subject to the new user id",
    )
    ctx["created_1"] = created

    answer = admin_call(
        ctx, "POST", "/admin/user/create",
        {"userName": "new-2", "email": "new-2@example.com", "name": "New Two",
         "groupList": [ctx["group_admin"]]},
    )
    check(answer["code"] == 0, f"an account with user name, name and groups is created: {answer}")
    created = answer["data"]["user"]
    check(
        created["userName"] == "new-2" and created["name"] == "New Two"
        and created["groupList"] == [ctx["group_admin"]] and created["isAdmin"] is True,
        "it has the user name, the name and exactly the named groups",
    )
    ctx["created_2"] = created

    user_count = len(pool_user_list(ctx))
    for body, text in [
        ({"userName": "new-2", "email": "other@example.com"}, "a user name that exists"),
        ({"email": "new-3@example.com", "groupList": ["no-such-group"]}, "a group the pool does not have"),
        ({"email": "nonsense"}, "an email that is not well-formed"),
        ({"userName": "has space", "email": "new-3@example.com"}, "a user name with white space"),
        ({"email": "new-3@example.com", "groupList": "admin"}, "groups that are no list"),
        ({}, "a missing email"),
    ]:
        answer = admin_call(ctx, "POST", "/admin/user/create", body)
        check(answer["code"] == -1 and answer["httpStatus"] == 400, f"{text} is a bad request (-1)")
    check(len(pool_user_list(ctx)) == user_count, "no refused create made an account")


def flow_admin_user_update(ctx):
    step("admin: POST /admin/user/update")
    user_id = ctx["created_1"]["userId"]
    answer = admin_call(ctx, "POST", "/admin/user/update", {"userId": user_id, "name": "New One"})
    check(
        answer["code"] == 0 and answer["data"]["user"]["name"] == "New One"
        and answer["data"]["user"]["groupList"] == sorted(ctx["group_default_list"]),
        f"a name is changed, the groups stay: {answer}",
    )
    group_other = [name for name in group_name_list(ctx["config"]["cognito"]["user_pool"]["groups"])
                   if name not in ctx["group_default_list"] and name != ctx["group_admin"]][0]
    answer = admin_call(ctx, "POST", "/admin/user/update", {"userId": user_id, "groupList": [group_other]})
    check(
        answer["code"] == 0 and answer["data"]["user"]["groupList"] == [group_other],
        "groupList replaces the groups of the user",
    )
    check(
        pool_group_list(ctx, ctx["created_1"]["userName"]) == [group_other],
        "the pool holds exactly the new groups",
    )
    answer = admin_call(ctx, "POST", "/admin/user/update", {"userId": user_id, "groupList": []})
    check(answer["code"] == 0 and answer["data"]["user"]["groupList"] == [], "an empty groupList takes every group")
    for body, code, text in [
        ({"userId": "nosuchuser000000", "name": "x"}, -3, "an unknown user id is not found (-3)"),
        ({"name": "x"}, -1, "a missing user id is a bad request (-1)"),
        ({"userId": user_id, "groupList": ["no-such-group"]}, -1, "an unknown group is a bad request (-1)"),
    ]:
        answer = admin_call(ctx, "POST", "/admin/user/update", body)
        check(answer["code"] == code, text)


def flow_admin_self(ctx):
    step("admin: an admin cannot lock itself out")
    admin = ctx["user"]["admin"]
    group_list_admin = pool_group_list(ctx, admin["username"])
    answer = admin_call(
        ctx, "POST", "/admin/user/update",
        {"userId": admin["user_id"], "groupList": ctx["group_default_list"]},
    )
    check(
        answer["code"] == -8 and answer["httpStatus"] == 403
        and answer["data"] == {"reason": "selfLockout"},
        f"taking the admin group from itself is refused (-8 selfLockout): {answer}",
    )
    answer = admin_call(ctx, "POST", "/admin/user/disable", {"userId": admin["user_id"]})
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "selfLockout"},
        "disabling itself is refused (-8 selfLockout)",
    )
    answer = admin_call(ctx, "POST", "/admin/user/delete", {"userId": admin["user_id"]})
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "selfLockout"},
        "deleting itself is refused (-8 selfLockout)",
    )
    check(
        pool_group_list(ctx, admin["username"]) == group_list_admin
        and pool_user_get(ctx, admin["username"])["is_enabled"],
        "the admin is still enabled, with its groups",
    )
    answer = admin_call(
        ctx, "POST", "/admin/user/update",
        {"userId": admin["user_id"], "groupList": [ctx["group_admin"]], "name": "Admin A"},
    )
    check(
        answer["code"] == 0 and answer["data"]["user"]["groupList"] == [ctx["group_admin"]],
        "it may change its other groups and its name",
    )
    answer = admin_call(ctx, "GET", "/admin/group/list")
    check(answer["code"] == 0, "and it is still an admin")


def flow_admin_user_disable(ctx):
    step("admin: POST /admin/user/disable, /admin/user/enable")
    user = ctx["user"]["plain"]
    table_name = ctx["names"]["table_user"]
    check("AuthenticationResult" in session_refresh(ctx, user), "before: the session of the user can be continued")
    answer = admin_call(ctx, "POST", "/admin/user/disable", {"userId": user["user_id"]})
    check(
        answer["code"] == 0 and answer["data"]["user"]["status"] == "disabled",
        f"the user is disabled: {answer}",
    )
    check(pool_user_get(ctx, user["username"])["is_enabled"] is False, "the pool has it disabled")
    check(
        profile_get(ctx["dynamodb"], table_name, user["user_id"])["status"] == STATUS_DISABLED,
        "the user table has it disabled",
    )
    profile = user_resolve(ctx["dynamodb"], table_name, {"sub": user["sub"]}, is_cached=False)
    check(profile["status"] == STATUS_DISABLED, "another service resolving its token sees it disabled")
    check(refusal_wait(lambda: session_refresh(ctx, user)), "its session cannot be continued (refresh token ended)")
    check(refusal_wait(lambda: session_start(ctx, user)), "it cannot sign in")
    answer = api_call(ctx, claims_build(user), "GET", "/me")
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "accountDisabled"},
        "its still valid access token is refused by the service (-8 accountDisabled)",
    )
    answer = admin_call(ctx, "POST", "/admin/user/disable", {"userId": user["user_id"]})
    check(answer["code"] == 0 and answer["data"]["user"]["status"] == "disabled", "disabling twice is fine")

    token_old = dict(user["token"])
    answer = admin_call(ctx, "POST", "/admin/user/enable", {"userId": user["user_id"]})
    check(
        answer["code"] == 0 and answer["data"]["user"]["status"] == "active",
        f"the user is enabled again: {answer}",
    )
    check(pool_user_get(ctx, user["username"])["is_enabled"] is True, "the pool has it enabled")
    check(
        profile_get(ctx["dynamodb"], table_name, user["user_id"])["status"] == STATUS_ACTIVE,
        "the user table has it active",
    )
    check(
        refusal_wait(lambda: session_refresh(ctx, user, token_old)),
        "the sessions from before stay ended",
    )
    check("AuthenticationResult" in session_start(ctx, user), "it can sign in again")
    answer = api_call(ctx, claims_build(user), "GET", "/me")
    check(answer["code"] == 0, "and the service answers it again")
    for path in ("/admin/user/disable", "/admin/user/enable"):
        answer = admin_call(ctx, "POST", path, {"userId": "nosuchuser000000"})
        check(answer["code"] == -3, f"{path} of an unknown user is not found (-3)")


def flow_admin_session_revoke(ctx):
    step("admin: POST /admin/user/session/revoke")
    user = ctx["user"]["plain"]
    check("AuthenticationResult" in session_refresh(ctx, user), "before: the session can be continued")
    answer = admin_call(ctx, "POST", "/admin/user/session/revoke", {"userId": user["user_id"]})
    check(answer["code"] == 0 and answer["data"]["user"]["status"] == "active", f"sessions are revoked: {answer}")
    check(refusal_wait(lambda: session_refresh(ctx, user)), "the refresh token of the user has ended")
    check("AuthenticationResult" in session_start(ctx, user), "the user can sign in anew")
    answer = admin_call(ctx, "POST", "/admin/user/session/revoke", {"userId": "nosuchuser000000"})
    check(answer["code"] == -3, "an unknown user is not found (-3)")


def flow_admin_password_reset(ctx):
    step("admin: POST /admin/user/password/reset")
    # an invitation and a reset code are emails of cognito. a test never
    # sends email, so the temp service runs with is_email_sent off, where the
    # route refuses; what it does with email on is not covered by a test
    answer = admin_call(ctx, "POST", "/admin/user/password/reset", {"userId": ctx["created_2"]["userId"]})
    check(
        answer["code"] == -1 and "email" in answer["message"],
        f"a service that sends no email refuses a password reset (-1): {answer}",
    )
    check(
        pool_user_get(ctx, "new-2")["status"] == "FORCE_CHANGE_PASSWORD",
        "the account is left as it was",
    )
    answer = admin_call(ctx, "POST", "/admin/user/password/reset", {"userId": "nosuchuser000000"})
    check(answer["code"] == -3, "an unknown user is not found (-3)")


def flow_admin_request(ctx):
    step("admin: requests for an account")
    # the temp service keeps few open requests: the ones the public flow left
    # are answered first
    answer = admin_call(ctx, "GET", "/admin/request/list")
    for request in answer["data"]["requestList"]:
        answer_reject = admin_call(ctx, "POST", "/admin/request/reject", {"requestId": request["requestId"]})
        check(answer_reject["code"] == 0, f"the earlier request of {request['email']} is rejected")
    for number in (1, 2):
        api_call(
            ctx, None, "POST", "/register/request",
            {"email": f"wish-{number}@example.com", "name": f"Wish {number}", "note": f"note {number}"},
        )
    answer = admin_call(ctx, "GET", "/admin/request/list")
    check(answer["code"] == 0, f"the requests are listed: {answer}")
    request_dict = {request["email"]: request for request in answer["data"]["requestList"]}
    check(
        "wish-1@example.com" in request_dict and "wish-2@example.com" in request_dict,
        "the requests sent without a token are in the list",
    )
    request_1 = request_dict["wish-1@example.com"]
    check(
        sorted(request_1) == sorted(["requestId", "email", "name", "note", "timeCreated"])
        and request_1["name"] == "Wish 1" and request_1["note"] == "note 1"
        and bool(TIME_TEXT_PATTERN.match(request_1["timeCreated"])),
        "a request has exactly the fields of the contract",
    )

    answer = admin_call(
        ctx, "POST", "/admin/request/approve",
        {"requestId": request_1["requestId"], "userName": "wish-1", "groupList": []},
    )
    check(answer["code"] == 0, f"a request is approved: {answer}")
    approved = answer["data"]["user"]
    check(
        approved["userName"] == "wish-1" and approved["email"] == "wish-1@example.com"
        and approved["name"] == "Wish 1" and approved["groupList"] == []
        and approved["cognitoStatus"] == "FORCE_CHANGE_PASSWORD",
        "the account is created from the request, with the named user name and groups",
    )
    check(pool_user_get(ctx, "wish-1") is not None, "the pool has the account")
    answer = admin_call(ctx, "POST", "/admin/request/approve", {"requestId": request_1["requestId"]})
    check(answer["code"] == -3, "an approved request is gone (-3)")

    request_2 = request_dict["wish-2@example.com"]
    answer = admin_call(ctx, "POST", "/admin/request/reject", {"requestId": request_2["requestId"]})
    check(answer["code"] == 0 and answer["data"] == {}, f"a request is rejected: {answer}")
    check(pool_user_get(ctx, "wish-2@example.com") is None, "no account is made of it")
    answer = admin_call(ctx, "POST", "/admin/request/reject", {"requestId": request_2["requestId"]})
    check(answer["code"] == -3, "a rejected request is gone (-3)")
    answer = admin_call(ctx, "GET", "/admin/request/list")
    email_list = [request["email"] for request in answer["data"]["requestList"]]
    check(
        "wish-1@example.com" not in email_list and "wish-2@example.com" not in email_list,
        "both are gone from the list",
    )
    answer = api_call(
        ctx, None, "POST", "/register/request", {"email": "wish-2@example.com", "name": "Wish again"}
    )
    check(
        answer["code"] == 0 and answer["data"]["requestId"] != request_2["requestId"],
        "the email of an answered request can ask again",
    )
    ctx["approved"] = approved

    # an approval that fails keeps the request
    api_call(ctx, None, "POST", "/register/request", {"email": "wish-3@example.com", "name": "Wish 3"})
    answer = admin_call(ctx, "GET", "/admin/request/list")
    request_3 = [r for r in answer["data"]["requestList"] if r["email"] == "wish-3@example.com"][0]
    answer = admin_call(
        ctx, "POST", "/admin/request/approve", {"requestId": request_3["requestId"], "userName": "wish-1"}
    )
    check(answer["code"] == -1, "approving with a user name that exists is a bad request (-1)")
    answer = admin_call(ctx, "GET", "/admin/request/list")
    check(
        request_3["requestId"] in [r["requestId"] for r in answer["data"]["requestList"]],
        "and the request is still there",
    )


def flow_admin_user_delete(ctx):
    step("admin: POST /admin/user/delete")
    table_name = ctx["names"]["table_user"]
    target = ctx["created_1"]
    sub = target["identityList"][0]["userIdFromAuth"]
    auth_id = auth_id_build(AUTH_SYSTEM_COGNITO, sub)
    answer = admin_call(ctx, "POST", "/admin/user/delete", {"userId": target["userId"]})
    check(answer["code"] == 0 and answer["data"] == {}, f"an account is deleted: {answer}")
    check(pool_user_get(ctx, target["userName"]) is None, "the pool has no such user any more")
    row_count = ctx["dynamodb"].query(
        TableName=table_name,
        KeyConditionExpression="user_id = :user_id",
        ExpressionAttributeValues={":user_id": {"S": target["userId"]}},
        ConsistentRead=True,
    )["Count"]
    check(row_count == 0, "the user table has no row of the user any more")
    check(user_id_find(ctx["dynamodb"], table_name, auth_id) is None, "nor its identity (lock row, gsi)")
    answer = admin_call(ctx, "POST", "/admin/user/delete", {"userId": target["userId"]})
    check(answer["code"] == -3, "deleting it again is not found (-3)")
    answer = admin_call(ctx, "GET", "/admin/user/list")
    check(
        target["userId"] not in [user["userId"] for user in answer["data"]["userList"]],
        "it is gone from the list of users",
    )

    # a person deleted while signed in: its access token is still valid for
    # up to an hour. this service does not bring the user back
    user = ctx["user"]["plain"]
    answer = admin_call(ctx, "POST", "/admin/user/delete", {"userId": user["user_id"]})
    check(answer["code"] == 0, "a user that is signed in is deleted")
    answer = api_call(ctx, claims_build(user), "GET", "/me")
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "accountDisabled"},
        "its still valid access token is refused (-8 accountDisabled)",
    )
    auth_id_plain = auth_id_build(AUTH_SYSTEM_COGNITO, user["sub"])
    check(
        user_id_find(ctx["dynamodb"], table_name, auth_id_plain) is None,
        "and the refused request did not add it to the user table again",
    )
    check(refusal_wait(lambda: session_refresh(ctx, user)), "its session cannot be continued")


def name_set_call(ctx, claims, name="Required Person"):
    """a route of a signed-in person other than GET /me: the MFA rule applies."""
    return api_call(ctx, claims, "POST", "/me/name/set", {"name": name})


def is_refused(answer, code, reason):
    return (
        answer["code"] == code and answer["httpStatus"] == HTTP_STATUS_BY_CODE[code]
        and answer.get("data") == {"reason": reason}
    )


def mfa_access_answer_get(ctx, claims):
    """GET /me of a session: the user, which carries mfaAccess."""
    answer = api_call(ctx, claims, "GET", "/me")
    if answer["code"] != 0:
        raise TestFail(f"GET /me must answer every session of an active account: {answer}")
    return answer["data"]["user"]


def service_refusal_get(ctx, claims):
    """what another service of ours (storage, share) makes of a session: the
    user of the token through user_resolve on the same user table, then the
    shared rule. (code, reason), or None when it is served."""
    profile = user_resolve(ctx["dynamodb"], ctx["names"]["table_user"], claims, is_cached=False)
    refusal = mfa_refusal_get(profile, claims)
    return refusal[:2] if refusal else None


def flow_admin_mfa_require(ctx):
    step("admin: POST /admin/user/mfa/require, the arguments")
    user = ctx["user"]["required"]
    user_id = user["user_id"]
    table_name = ctx["names"]["table_user"]
    path = "/admin/user/mfa/require"
    claims_old = claims_build(user)
    me = mfa_access_answer_get(ctx, claims_old)
    check(
        me["isMfaRequired"] is False and me["timeMfaRequired"] == "" and me["mfaAccess"] == "ok",
        "before: MFA is not required of the account, mfaAccess ok",
    )
    check(name_set_call(ctx, claims_old)["code"] == 0, "and it is served as before")
    for body, code, text in [
        ({"userId": user_id}, -1, "a missing isRequired is a bad request (-1)"),
        ({"userId": user_id, "isRequired": "true"}, -1, "isRequired as text is a bad request (-1)"),
        ({"isRequired": True}, -1, "a missing userId is a bad request (-1)"),
        ({"userId": "nosuchuser000000", "isRequired": True}, -3, "an unknown user is not found (-3)"),
    ]:
        check(admin_call(ctx, "POST", path, body)["code"] == code, text)
    check(profile_get(ctx["dynamodb"], table_name, user_id)["mfa_required"] is False, "a refused request required nothing")

    step("admin: MFA required of an account without an authenticator app")
    token_old = dict(user["token"])
    time_before_ms = int(time.time() * 1000)
    answer = admin_call(ctx, "POST", path, {"userId": user_id, "isRequired": True})
    check(answer["code"] == 0, f"MFA is required of the account: code {answer['code']} {answer.get('message', '')}")
    required = answer["data"]["user"]
    check(
        required["isMfaRequired"] is True and bool(TIME_TEXT_PATTERN.match(required["timeMfaRequired"])),
        f"the user says so, since a time: {required['timeMfaRequired']}",
    )
    check(sorted(required) == sorted(USER_FIELD_LIST), "an admin route answers the user without mfaAccess")
    profile = profile_get(ctx["dynamodb"], table_name, user_id)
    check(
        profile["mfa_required"] is True and abs(profile["mfa_required_time"] - time_before_ms) < 30000
        and profile["mfa_enabled_time"] == 0,
        "the profile row: required, since now, no app",
    )
    check(refusal_wait(lambda: session_refresh(ctx, user, token_old)), "every refresh token of the account is ended")
    check(
        mfa_access_answer_get(ctx, claims_old)["mfaAccess"] == "setupRequired",
        "GET /me still answers its session: mfaAccess setupRequired",
    )
    check(
        is_refused(name_set_call(ctx, claims_old), -8, "mfaSetupRequired"),
        "every other route refuses it: -8 mfaSetupRequired",
    )
    check(
        service_refusal_get(ctx, claims_old) == (-8, "mfaSetupRequired"),
        "another service, reading the same user table, refuses it alike",
    )
    second_after_wait(profile["mfa_required_time"])
    check("AuthenticationResult" in session_start(ctx, user), "it signs in again, with the password alone (it has no app)")
    claims_new = claims_build(user)
    check(
        is_refused(name_set_call(ctx, claims_new), -8, "mfaSetupRequired"),
        "a session begun after the requirement is refused too while there is no app (-8 mfaSetupRequired)",
    )

    step("admin: the account turns its authenticator app on")
    mfa_turn_on(ctx, user)
    me = mfa_access_answer_get(ctx, claims_new)
    check(
        me["isMfaEnabled"] is True and me["mfaAccess"] == "signInRequired",
        "GET /me reads the pool again: the app is on, and the session that turned it on began before (signInRequired)",
    )
    profile = profile_get(ctx["dynamodb"], table_name, user_id)
    check(profile["mfa_enabled_time"] > profile["mfa_required_time"], "the profile row records the time the app was turned on")
    check(
        is_refused(name_set_call(ctx, claims_new), -7, "mfaSignInRequired"),
        "every other route refuses that session: -7 mfaSignInRequired (http 401)",
    )
    check(
        is_refused(name_set_call(ctx, claims_old), -7, "mfaSignInRequired"),
        "and the session of before the requirement (-7 mfaSignInRequired)",
    )
    check(service_refusal_get(ctx, claims_new) == (-7, "mfaSignInRequired"), "another service refuses it alike")
    second_after_wait(profile["mfa_enabled_time"])
    answer = session_start_mfa(ctx, user)
    check("AuthenticationResult" in answer, "it signs in again: the pool asks the code of its app, and takes it")
    claims_fresh = claims_build(user)
    check(mfa_access_answer_get(ctx, claims_fresh)["mfaAccess"] == "ok", "GET /me of a session that passed MFA: mfaAccess ok")
    check(name_set_call(ctx, claims_fresh)["code"] == 0, "and every route serves it")
    check(service_refusal_get(ctx, claims_fresh) is None, "another service serves it too")
    check(
        is_refused(name_set_call(ctx, claims_new), -7, "mfaSignInRequired"),
        "the session of before its app stays refused",
    )

    step("admin: mfa/reset of an account that must use MFA")
    answer = admin_call(ctx, "POST", "/admin/user/mfa/reset", {"userId": user_id})
    check(
        answer["code"] == 0 and answer["data"]["user"]["isMfaEnabled"] is False
        and answer["data"]["user"]["isMfaRequired"] is True,
        f"its app is turned off, and it stays required: {answer.get('message', '')}",
    )
    profile = profile_get(ctx["dynamodb"], table_name, user_id)
    check(
        profile["mfa_required"] is True and profile["mfa_enabled_time"] == 0,
        "the profile row: still required, the time of the app cleared",
    )
    check(
        is_refused(name_set_call(ctx, claims_fresh), -8, "mfaSetupRequired"),
        "even its session that passed MFA is refused until an app is on again (-8 mfaSetupRequired)",
    )
    check(mfa_access_answer_get(ctx, claims_fresh)["mfaAccess"] == "setupRequired", "GET /me: setupRequired")

    step("admin: the requirement lifted")
    token_now = dict(user["token"])
    answer = admin_call(ctx, "POST", path, {"userId": user_id, "isRequired": False})
    check(
        answer["code"] == 0 and answer["data"]["user"]["isMfaRequired"] is False
        and answer["data"]["user"]["timeMfaRequired"] == "",
        f"the requirement is lifted: {answer.get('message', '')}",
    )
    profile = profile_get(ctx["dynamodb"], table_name, user_id)
    check(profile["mfa_required"] is False and profile["mfa_required_time"] == 0, "the profile row: not required, no time")
    check("AuthenticationResult" in session_refresh(ctx, user, token_now), "lifting it ends no session (the refresh token still works)")
    for claims, text in [(claims_old, "of before the requirement"), (claims_fresh, "that passed MFA")]:
        check(name_set_call(ctx, claims)["code"] == 0, f"its session {text} is served again")
    check(mfa_access_answer_get(ctx, claims_old)["mfaAccess"] == "ok", "GET /me: mfaAccess ok")
    check(service_refusal_get(ctx, claims_old) is None, "and another service serves it")


def flow_admin_mfa_require_self(ctx):
    step("admin: an admin requires MFA of itself")
    admin = ctx["user"]["admin"]
    table_name = ctx["names"]["table_user"]
    token_old = dict(admin["token"])
    claims_old = claims_build(admin)
    answer = admin_call(ctx, "POST", "/admin/user/mfa/require", {"userId": admin["user_id"], "isRequired": True})
    check(
        answer["code"] == 0 and answer["data"]["user"]["isMfaRequired"] is True,
        f"an admin may require MFA of itself: {answer.get('message', '')}",
    )
    check(
        is_refused(api_call(ctx, claims_old, "GET", "/admin/group/list"), -7, "mfaSignInRequired"),
        "its own session is refused at its next request (-7 mfaSignInRequired)",
    )
    check(refusal_wait(lambda: session_refresh(ctx, admin, token_old)), "and cannot be continued (its refresh token ended)")
    check(mfa_access_answer_get(ctx, claims_old)["mfaAccess"] == "signInRequired", "GET /me tells it to sign in again")
    second_after_wait(profile_get(ctx["dynamodb"], table_name, admin["user_id"])["mfa_required_time"])
    check("AuthenticationResult" in session_start_mfa(ctx, admin), "it signs in again, with its code")
    answer = admin_call(ctx, "GET", "/admin/group/list")
    check(answer["code"] == 0, "and is served as an admin again")
    answer = admin_call(ctx, "POST", "/admin/user/mfa/require", {"userId": admin["user_id"], "isRequired": False})
    check(
        answer["code"] == 0 and answer["data"]["user"]["isMfaRequired"] is False,
        "it lifts the requirement of itself",
    )


def flow_admin_mfa_reset(ctx):
    step("admin: POST /admin/user/mfa/reset")
    user = ctx["user"]["mfa"]
    mfa_turn_on(ctx, user)
    check(
        session_start(ctx, user).get("ChallengeName") == "SOFTWARE_TOKEN_MFA",
        "before: the sign-in of the user asks for the code of its authenticator app",
    )
    answer = admin_call(ctx, "GET", "/admin/user/list")
    listed = [u for u in answer["data"]["userList"] if u["userName"] == user["username"]][0]
    check(listed["isMfaEnabled"] is True, "it is listed with MFA turned on")
    answer = admin_call(ctx, "POST", "/admin/user/mfa/reset", {"userId": listed["userId"]})
    check(
        answer["code"] == 0 and answer["data"]["user"]["isMfaEnabled"] is False,
        f"MFA of the user is reset: {answer}",
    )
    check(
        "AuthenticationResult" in session_start(ctx, user),
        "it signs in with the password alone",
    )
    answer = admin_call(ctx, "POST", "/admin/user/mfa/reset", {"userId": "nosuchuser000000"})
    check(answer["code"] == -3, "an unknown user is not found (-3)")

    # the admin gate reads MFA of the caller: an admin whose MFA is reset is
    # no account admin until it turns MFA on again
    admin = ctx["user"]["admin"]
    answer = admin_call(ctx, "POST", "/admin/user/mfa/reset", {"userId": admin["user_id"]})
    check(answer["code"] == 0, "an admin may reset its own MFA (a lost device)")
    answer = admin_call(ctx, "GET", "/admin/group/list")
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "mfaRequired"},
        "and is refused at once until it turns MFA on again (-8 mfaRequired)",
    )


# ------------------------------------------------------------ cleanup (--clean)


def user_rows_delete(dynamodb, table_name, sub):
    """every row the user table holds for a cognito subject."""
    auth_id = auth_id_build(AUTH_SYSTEM_COGNITO, sub)
    user_id = user_id_find(dynamodb, table_name, auth_id)
    if user_id is None:
        return
    item_list = dynamodb.query(
        TableName=table_name,
        KeyConditionExpression="user_id = :user_id",
        ExpressionAttributeValues={":user_id": {"S": user_id}},
        ConsistentRead=True,
    )["Items"]
    key_list = [{"user_id": item["user_id"], "auth_id": item["auth_id"]} for item in item_list]
    key_list.append({"user_id": {"S": f"auth-lock#{auth_id}"}, "auth_id": {"S": "auth-lock"}})
    for key in key_list:
        dynamodb.delete_item(TableName=table_name, Key=key)
    print(f"rows of the temporary user deleted from {table_name}: {len(key_list)}")


def test_resource_list(config):
    """locate what earlier runs left behind, by the configured prefix + the
    '-temp-' marker. only reads. returns the names by kind:
    { function, log_function (functions whose log group exists), role, table,
      pool, user (throwaway accounts of the DEPLOYED pool) }."""
    prefix = config["name_prefix"]
    name_marker = f"{prefix}-temp-"
    # the temporary pools and tables of earlier versions of this test
    name_marker_old = f"{prefix}_temp_"
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    cognito = cognito_client_make(config)
    logs = aws_client_make(config, "logs")
    # a log group is named by its function. lambda made one for every temp
    # function, and it stays when the function is deleted
    log_group_prefix = "/aws/lambda/"
    return {
        "function": [
            function["FunctionName"]
            for page in lambda_client.get_paginator("list_functions").paginate()
            for function in page["Functions"]
            if function["FunctionName"].startswith(name_marker)
        ],
        "log_function": [
            log_group["logGroupName"][len(log_group_prefix):]
            for page in logs.get_paginator("describe_log_groups").paginate(
                logGroupNamePrefix=f"{log_group_prefix}{name_marker}"
            )
            for log_group in page["logGroups"]
        ],
        "role": [
            role["RoleName"]
            for page in iam.get_paginator("list_roles").paginate()
            for role in page["Roles"]
            if role["RoleName"].startswith(name_marker)
        ],
        "table": [
            table_name
            for page in dynamodb.get_paginator("list_tables").paginate()
            for table_name in page["TableNames"]
            if table_name.startswith((name_marker, name_marker_old))
        ],
        "pool": [
            pool["Name"]
            for page in cognito.get_paginator("list_user_pools").paginate(MaxResults=60)
            for pool in page["UserPools"]
            if pool["Name"].startswith(name_marker) or name_marker_old in pool["Name"]
        ],
        "user": deployed_user_temp_list(cognito, name_marker),
    }


def test_resources_clean(config):
    """remove what earlier runs left behind (test_resource_list): lambdas and
    their log groups, roles, tables, user pools, and the throwaway accounts
    check_deploy.py and test_user.py left in the deployed pool, with their
    rows of the user table."""
    resource = test_resource_list(config)
    dynamodb = aws_client_make(config, "dynamodb")
    cognito = cognito_client_make(config)
    resource_count = sum(len(name_list) for name_list in resource.values())
    step(f"clean test resources matching {config['name_prefix']}-temp-*")
    if resource_count == 0:
        print("  no matching test resources found")
        return
    print(f"  found {resource_count} resource(s)")

    for text, operation, client, resource_name_list in [
        ("lambda function", lambda_delete, aws_client_make(config, "lambda"), resource["function"]),
        ("log group of the lambda function", lambda_log_group_delete,
         aws_client_make(config, "logs"), resource["log_function"]),
        ("lambda role", lambda_role_delete, aws_client_make(config, "iam"), resource["role"]),
        ("table", table_delete, dynamodb, resource["table"]),
        ("user pool", user_pool_delete, cognito, resource["pool"]),
    ]:
        for resource_name in resource_name_list:
            step_try(f"{text} {resource_name} deleted (it is still on aws)", operation, client, resource_name)
    for pool_id, table_name, user in resource["user"]:
        is_deleted, _ = step_try(
            f"temporary user {user['username']} deleted from the user pool {pool_id} (it is still there)",
            cognito.admin_delete_user, UserPoolId=pool_id, Username=user["username"],
        )
        if is_deleted:
            print(f"temporary user deleted: {user['username']}")
        user_rows_delete(dynamodb, table_name, user["sub"])


def deployed_user_temp_list(cognito, name_marker):
    """throwaway accounts check_deploy.py and test_user.py left in the DEPLOYED pool: their
    user name starts with the marker. [(pool id, user table name, user)]."""
    config_gen = config_gen_load()
    pool_id = config_gen.get("cognito", {}).get("user_pool_id")
    table_name = config_gen.get("user_table", {}).get("table_name")
    if pool_id is None or table_name is None:
        return []
    user_raw_list = cognito.list_users(
        UserPoolId=pool_id, Filter=f'username ^= "{name_marker}"'
    )["Users"]
    return [(pool_id, table_name, pool_user_parse(user_raw)) for user_raw in user_raw_list]


# --------------------------------------------------- helpers: the temp lambda


def api_call(ctx, claims, method, path, body=None, body_raw=None, is_failure_expected=False):
    """one request to the account service: the temp lambda is invoked with
    the event api gateway would send; claims are the ones its jwt authorizer
    would have verified (None = a route without a token). returns the answer
    {code, data, message} plus httpStatus. EVERY answer is held to the one
    answer format (envelope_check). an http 500 (a failure inside the
    service) fails the test unless the caller expects it."""
    event = {"requestContext": {"http": {"method": method}}, "rawPath": path}
    if claims is not None:
        event["requestContext"]["authorizer"] = {"jwt": {"claims": claims}}
    if body is not None:
        event["body"] = json.dumps(body)
    if body_raw is not None:
        event["body"] = body_raw
    answer = event_call(ctx, event)
    if answer["httpStatus"] == 500 and not is_failure_expected:
        raise TestFail(f"the account service failed on {method} {path}: {answer}")
    return answer


def event_call(ctx, event):
    """invoke the temp lambda with an event as it is. returns the answer of
    the service plus httpStatus, after checking its format."""
    response = ctx["lambda_client"].invoke(
        FunctionName=ctx["names"]["lambda_function"],
        InvocationType="RequestResponse",
        Payload=json.dumps(event).encode(),
    )
    payload = json.loads(response["Payload"].read())
    if response.get("FunctionError"):
        raise TestFail(f"the lambda itself failed, outside the handler: {payload}")
    text_problem = envelope_problem_find(payload)
    if text_problem is not None:
        raise TestFail(f"an answer outside the one answer format ({text_problem}): {payload}")
    answer = json.loads(payload["body"])
    answer["httpStatus"] = payload["statusCode"]
    return answer


def envelope_problem_find(payload):
    """what is wrong with an answer of the lambda (the proxy answer api
    gateway turns into the http answer), or None when it is exactly the one
    answer format: a json object with the keys code, message, data and no
    other; code an integer, message text; the http status following the code."""
    try:
        body = json.loads(payload.get("body") or "")
    except ValueError:
        return "the body is not json"
    if not isinstance(body, dict):
        return "the body is not a json object"
    key_other_list = [key for key in body if key not in ENVELOPE_KEY_LIST]
    if key_other_list:
        return f"other top-level keys: {key_other_list}"
    if type(body.get("code")) is not int:
        return "code is not an integer"
    if "message" in body and not isinstance(body["message"], str):
        return "message is not text"
    status = payload.get("statusCode")
    if status == 500:
        return None if body["code"] < 0 else "http 500 with a code that is not negative"
    if HTTP_STATUS_BY_CODE.get(body["code"]) != status:
        return f"http status {status} does not follow the code {body['code']}"
    return None


def claims_build(user, group_list=None, is_group_text=True):
    """the claims of an access token of a test user, as api gateway passes
    them to the lambda: every claim as text, a list claim as "[a b c]".
    auth_time is the one of its current access token (when its session
    signed in)."""
    if group_list is None:
        group_list = user["group_list"]
    claims = {
        "sub": user["sub"],
        "username": user["username"],
        "token_use": "access",
        "client_id": user["client_id"],
    }
    if user.get("token"):
        claims["auth_time"] = str(token_claims_get(user["token"]["AccessToken"])["auth_time"])
    if group_list:
        claims["cognito:groups"] = f"[{' '.join(group_list)}]" if is_group_text else list(group_list)
    return claims


def table_row_list(ctx, table_name):
    row_list = []
    for page in ctx["dynamodb"].get_paginator("scan").paginate(TableName=table_name, ConsistentRead=True):
        row_list.extend(page["Items"])
    return row_list


def refusal_wait(func):
    """True once func is refused by cognito; a change (a session ended) can
    take a moment to show."""
    time_end = time.time() + SETTLE_SEC
    while True:
        try:
            func()
        except CognitoRefusal:
            return True
        if time.time() > time_end:
            return False
        time.sleep(2)


# ------------------------------------------------- helpers: the pool, as admin
# calls of the deploying iam user on a pool (the temp pool, or the deployed
# pool for the temporary user of check_deploy.py)


def pool_user_parse(user_raw):
    attribute_list = user_raw.get("UserAttributes") or user_raw.get("Attributes") or []
    attribute_dict = {attribute["Name"]: attribute["Value"] for attribute in attribute_list}
    return {
        "username": user_raw["Username"],
        "sub": attribute_dict.get("sub", ""),
        "email": attribute_dict.get("email", ""),
        "email_verified": attribute_dict.get("email_verified", ""),
        "name": attribute_dict.get("name", ""),
        "status": user_raw.get("UserStatus", ""),
        "is_enabled": user_raw.get("Enabled", True),
    }


def pool_user_get(ctx, username):
    try:
        return pool_user_parse(
            ctx["cognito"].admin_get_user(UserPoolId=ctx["pool_id"], Username=username)
        )
    except ctx["cognito"].exceptions.UserNotFoundException:
        return None


def pool_user_list(ctx):
    return [
        user_raw["Username"]
        for page in ctx["cognito"].get_paginator("list_users").paginate(UserPoolId=ctx["pool_id"])
        for user_raw in page["Users"]
    ]


def pool_group_list(ctx, username):
    return sorted(
        group["GroupName"]
        for page in ctx["cognito"].get_paginator("admin_list_groups_for_user").paginate(
            UserPoolId=ctx["pool_id"], Username=username
        )
        for group in page["Groups"]
    )


def password_make():
    """a password that satisfies any password policy of the pool."""
    return f"Tt9!{secrets.token_urlsafe(18)}"


def pool_user_make(ctx, username, group_list):
    """a test user: no message is sent (SUPPRESS), its address is one of
    example.com, and it starts with a temporary password as an issued account."""
    email = f"{username}@example.com"
    password = password_make()
    user_raw = ctx["cognito"].admin_create_user(
        UserPoolId=ctx["pool_id"],
        Username=username,
        TemporaryPassword=password,
        MessageAction="SUPPRESS",
        UserAttributes=[
            {"Name": "email", "Value": email},
            {"Name": "email_verified", "Value": "true"},
        ],
    )["User"]
    for group_name in group_list:
        ctx["cognito"].admin_add_user_to_group(
            UserPoolId=ctx["pool_id"], Username=username, GroupName=group_name
        )
    user = pool_user_parse(user_raw)
    user.update({"password": password, "group_list": sorted(group_list), "client_id": ctx["client_id"]})
    return user


# ------------------------------------------- helpers: cognito, as a person
# the public json api of cognito, called the way a browser page calls it: no
# aws credentials, only what the person holds (password, tokens)


class CognitoRefusal(Exception):
    def __init__(self, error_type, message):
        super().__init__(f"{error_type}: {message}")
        self.error_type = error_type


def cognito_public_call(region, operation, payload):
    request = Request(
        f"https://cognito-idp.{region}.amazonaws.com/",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityProviderService.{operation}",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
    except HTTPError as error:
        detail = json.loads(error.read() or b"{}")
        raise CognitoRefusal(detail.get("__type", str(error.code)), detail.get("message", ""))
    return json.loads(raw) if raw else {}


def session_start(ctx, user):
    """sign in with user name and password. the first sign-in replaces the
    temporary password (challenge NEW_PASSWORD_REQUIRED). tokens are kept in
    user["token"]; the answer of cognito is returned (it can be the challenge
    SOFTWARE_TOKEN_MFA instead of tokens)."""
    answer = cognito_public_call(
        ctx["region"], "InitiateAuth",
        {"AuthFlow": "USER_PASSWORD_AUTH", "ClientId": ctx["client_id"],
         "AuthParameters": {"USERNAME": user["username"], "PASSWORD": user["password"]}},
    )
    if answer.get("ChallengeName") == "NEW_PASSWORD_REQUIRED":
        password_new = password_make()
        answer = cognito_public_call(
            ctx["region"], "RespondToAuthChallenge",
            {"ChallengeName": "NEW_PASSWORD_REQUIRED", "ClientId": ctx["client_id"],
             "Session": answer["Session"],
             "ChallengeResponses": {"USERNAME": user["username"], "NEW_PASSWORD": password_new}},
        )
        user["password"] = password_new
    if "AuthenticationResult" in answer:
        user["token"] = answer["AuthenticationResult"]
    return answer


def session_start_mfa(ctx, user):
    """sign in as session_start, and answer the code of the authenticator app
    when the pool asks for it (challenge SOFTWARE_TOKEN_MFA). tokens are kept
    in user["token"]; the answer of cognito is returned."""
    answer = session_start(ctx, user)
    if answer.get("ChallengeName") == "SOFTWARE_TOKEN_MFA":
        answer = cognito_public_call(
            ctx["region"], "RespondToAuthChallenge",
            {"ChallengeName": "SOFTWARE_TOKEN_MFA", "ClientId": ctx["client_id"], "Session": answer["Session"],
             "ChallengeResponses": {"USERNAME": user["username"], "SOFTWARE_TOKEN_MFA_CODE": totp_code_fresh(user)}},
        )
        if "AuthenticationResult" in answer:
            user["token"] = answer["AuthenticationResult"]
    return answer


def second_after_wait(time_ms):
    """wait until a sign-in now comes after time_ms (a time the lambda
    recorded), in the whole seconds of auth_time."""
    time_wait = time_ms / 1000 + 1 + CLOCK_MARGIN_SEC - time.time()
    if time_wait > 0:
        time.sleep(time_wait)


def session_refresh(ctx, user, token=None):
    """continue a session with its refresh token (refused once it ended)."""
    token = token or user["token"]
    return cognito_public_call(
        ctx["region"], "InitiateAuth",
        {"AuthFlow": "REFRESH_TOKEN_AUTH", "ClientId": ctx["client_id"],
         "AuthParameters": {"REFRESH_TOKEN": token["RefreshToken"]}},
    )


def token_claims_get(token):
    """the claims inside a jwt (not verified: the test only reads them)."""
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def totp_code_build(secret, time_now=None):
    """the 6 digits an authenticator app shows for a secret (RFC 6238: sha1,
    30 seconds)."""
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    counter = int((time_now or time.time()) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1000000:06d}"


def totp_code_fresh(user):
    """a code of the authenticator app of the user that was not used yet:
    cognito takes a code once, so the next window of 30 seconds is waited for
    when the code of this one was used."""
    while True:
        time_now = time.time()
        counter = int(time_now // 30)
        if counter > user.get("totp_counter_used", -1):
            user["totp_counter_used"] = counter
            return totp_code_build(user["totp_secret"], time_now)
        time.sleep(1)


def mfa_turn_on(ctx, user):
    """a signed-in person turns on its authenticator app, as the page does:
    the secret, a code of it, then the preference."""
    token = user["token"]["AccessToken"]
    secret = cognito_public_call(ctx["region"], "AssociateSoftwareToken", {"AccessToken": token})["SecretCode"]
    user["totp_secret"] = secret
    answer = cognito_public_call(
        ctx["region"], "VerifySoftwareToken",
        {"AccessToken": token, "UserCode": totp_code_fresh(user), "FriendlyDeviceName": "test"},
    )
    check(answer.get("Status") == "SUCCESS", f"{user['username']}: the code of the authenticator app is accepted")
    cognito_public_call(
        ctx["region"], "SetUserMFAPreference",
        {"AccessToken": token, "SoftwareTokenMfaSettings": {"Enabled": True, "PreferredMfa": True}},
    )
    user_raw = ctx["cognito"].admin_get_user(UserPoolId=ctx["pool_id"], Username=user["username"])
    check(
        "SOFTWARE_TOKEN_MFA" in user_raw.get("UserMFASettingList", []),
        f"{user['username']}: the pool has MFA turned on for it",
    )


# ------------------------------------------------------------------------ main


def args_parse():
    parser = argparse.ArgumentParser(description="test the auth backend")
    parser.add_argument(
        "items",
        nargs="*",
        help=f"test items, defaults to: {', '.join(ITEM_LIST_DEFAULT)}. 'account' is "
        f"shorthand for its flow items ({', '.join(FLOW_ITEM_LIST)}), each selectable "
        "alone",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="remove resources left by previous test runs",
    )
    parser.add_argument(
        "--assume-prefix",
        help="with --clean, find residue under this prefix instead of local config",
    )
    args = parser.parse_args()
    if args.clean and args.items:
        parser.error("--clean cannot be combined with test items")
    if args.assume_prefix is not None and not args.clean:
        parser.error("--assume-prefix can only be used with --clean")
    item_invalid_list = [item for item in args.items if item not in ITEM_LIST]
    if item_invalid_list:
        parser.error(
            f"invalid test item: {item_invalid_list[0]!r}; choose from {', '.join(ITEM_LIST)}"
        )
    return args


if __name__ == "__main__":
    try:
        test_run(args_parse())
    except TestFail as error:
        denied_report()
        raise SystemExit(f"\ntest FAILED: {error}")
