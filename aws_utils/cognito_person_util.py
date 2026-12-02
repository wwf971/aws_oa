# cognito as a person uses it, for the test and check scripts of every
# sub-project: the public json api of a user pool called the way a browser
# page calls it (no aws credentials, only what the person holds: a password,
# tokens, the key of an authenticator app), and the throwaway users such a
# script makes in a pool and removes again.
#
#   pool_user_make(ctx, username, group_list)   a user with a temporary password, no message sent
#   session_start(ctx, user)                    signs in; the first sign-in replaces the password
#   mfa_turn_on(ctx, user)                      turns its authenticator app on, as the page does
#   session_start_mfa(ctx, user)                signs in and answers the code of the app
#   session_refresh(ctx, user)                  new tokens of the session (they say its groups anew)
#   totp_code_build / totp_code_fresh           the 6 digits of an app
#   user_rows_delete(dynamodb, table, sub)      the rows of the user table of a subject
#
# ctx: { region, client_id, cognito (a boto3 cognito-idp client), pool_id }.
# user: the dict pool_user_make answers; the helpers keep its password as it
# is now (password), its tokens (token) and the key of its app (totp_secret)
# in it.
#
# moved here from /_0_auth_cognito/test.py when a second sub-project
# (/_doc_page_code/check_deploy.py) needed them.

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from aws_utils.script_util import check
from aws_utils.user_identity_util import AUTH_SYSTEM_COGNITO, auth_id_build, user_id_find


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


def password_make():
    """a password that satisfies any password policy of the pool."""
    return f"Tt9!{secrets.token_urlsafe(18)}"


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
