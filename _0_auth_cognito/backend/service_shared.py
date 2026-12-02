# what every module of the account service shares: the settings from the
# lambda environment, the answer shape {code, data, message} with its codes,
# the error type, request parsing, value checks and time text. this module
# must not import the other backend modules (they all import it).

import base64
import json
import os
import re
import time
from datetime import datetime, timezone

SERVICE_NAME = "react-doc-account"
CONTRACT_VERSION = 1

# ------------------------------------------------------------------- settings
# written by the ensure script (ensure_account_service.py lambda_env_build)

REGION = os.environ.get("AWS_REGION", "")
USER_POOL_ID = os.environ["USER_POOL_ID"]
CLIENT_ID = os.environ["CLIENT_ID"]
TABLE_USER = os.environ["TABLE_USER"]
TABLE_REQUEST = os.environ["TABLE_REQUEST"]
GROUP_ADMIN = os.environ["GROUP_ADMIN"]
GROUP_DEFAULT_LIST = [name for name in os.environ.get("GROUP_DEFAULT_LIST", "").split(",") if name]
IS_REGISTER_REQUEST_OFFERED = os.environ.get("IS_REGISTER_REQUEST_OFFERED") == "true"
REQUEST_OPEN_COUNT_MAX = int(os.environ.get("REQUEST_OPEN_COUNT_MAX", "300"))
REQUEST_TTL_DAY = int(os.environ.get("REQUEST_TTL_DAY", "30"))
IS_EMAIL_SENT = os.environ.get("IS_EMAIL_SENT") == "true"
# registering (ensure_account_service.py signup_setting_build): {
#   policy            the sign-up policy of the service's own config: what holds when
#                     the deployment has no shared config, or its section signUp is not there
#   isPolicyShared    the policy is read from the shared config (TABLE_CONFIG) first
#   returnUrlList     where a confirmation link may lead
#   returnUrlPatternList   more such addresses, as patterns ("*": one run without "/")
#   serviceLabel      what a confirmation email calls the place a person registers at
#   federated         { domain, clientId, providerList: [{ id, way, label }] } when the pool
#                     federates an identity provider, else {}
# }
SIGNUP_SETTING = json.loads(os.environ.get("SIGNUP_SETTING") or "{}")
FEDERATED = SIGNUP_SETTING.get("federated") or {}
# the app clients whose sessions another identity provider signed in: such a session never
# passed the MFA of the pool (user_identity_util.claims_is_federated)
CLIENT_ID_FEDERATED_LIST = [FEDERATED["clientId"]] if FEDERATED.get("clientId") else []

# --------------------------------------------------------------------- answer
# the codes of the storage contract, which the auth contract shares. the http
# status follows the code.

CODE_OK = 0
CODE_BAD_REQUEST = -1
CODE_NOT_FOUND = -3
CODE_NOT_SIGNED_IN = -7
CODE_NOT_ALLOWED = -8
CODE_OVER_LIMIT = -10

HTTP_STATUS_BY_CODE = {
    CODE_OK: 200,
    CODE_BAD_REQUEST: 400,
    CODE_NOT_FOUND: 404,
    CODE_NOT_SIGNED_IN: 401,
    CODE_NOT_ALLOWED: 403,
    CODE_OVER_LIMIT: 413,
}

# data.reason of the code -8. an account that must use MFA is refused with
# the codes and reasons of the shared rule (user_identity_util.mfa_refusal_get:
# -8 mfaSetupRequired, -7 mfaSignInRequired), as at every service
REASON_ADMIN_REQUIRED = "adminRequired"
REASON_MFA_REQUIRED = "mfaRequired"
REASON_ACCOUNT_DISABLED = "accountDisabled"
REASON_SELF_LOCKOUT = "selfLockout"
REASON_REGISTER_REQUEST_NOT_OFFERED = "registerRequestNotOffered"
# a named sign-up policy does not let the account in (data.refusal says why: notOffered, notListed, full)
REASON_SIGN_UP_REFUSED = "signUpRefused"

# data.limit of the code -10
LIMIT_REQUEST_OPEN_COUNT = "requestOpenCount"
LIMIT_USER_POOL = "userPool"

NAME_LENGTH_MAX = 100
NOTE_LENGTH_MAX = 1000
EMAIL_LENGTH_MAX = 254
USER_NAME_LENGTH_MAX = 128

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ApiError(Exception):
    """a request that is refused: answered with the code, and data when
    there is something to say beside the message (reason, limit)."""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def not_allowed(reason, message):
    return ApiError(CODE_NOT_ALLOWED, message, {"reason": reason})


def resp(code, data=None, message="", http_status=None):
    body = {"code": code}
    if data is not None:
        body["data"] = data
    if message:
        body["message"] = message
    return {
        "statusCode": http_status or HTTP_STATUS_BY_CODE.get(code, 400),
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body),
    }


# -------------------------------------------------------------------- request


def body_parse(event):
    """the json body of a POST as a dict; {} when there is none."""
    raw = event.get("body")
    if not raw:
        return {}
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    try:
        body = json.loads(raw)
    except ValueError:
        raise ApiError(CODE_BAD_REQUEST, "the body is not json")
    if not isinstance(body, dict):
        raise ApiError(CODE_BAD_REQUEST, "the body must be a json object")
    return body


def text_parse(body, key, length_max, is_required=True):
    """a text argument, trimmed. a missing optional one is None."""
    value = body.get(key)
    if value is None:
        if is_required:
            raise ApiError(CODE_BAD_REQUEST, f"{key} is required")
        return None
    if not isinstance(value, str):
        raise ApiError(CODE_BAD_REQUEST, f"{key} must be text")
    value = value.strip()
    if is_required and not value:
        raise ApiError(CODE_BAD_REQUEST, f"{key} is required")
    if len(value) > length_max:
        raise ApiError(CODE_BAD_REQUEST, f"{key} is longer than {length_max} characters")
    return value


def bool_parse(body, key):
    """a required argument that is true or false (json, not text)."""
    value = body.get(key)
    if not isinstance(value, bool):
        raise ApiError(CODE_BAD_REQUEST, f"{key} must be true or false")
    return value


def email_parse(body, key="email"):
    """a well-formed email, lower case."""
    email = text_parse(body, key, EMAIL_LENGTH_MAX).lower()
    if not EMAIL_PATTERN.match(email):
        raise ApiError(CODE_BAD_REQUEST, f"{key} is not a well-formed email")
    return email


def user_name_parse(body, value_default):
    """the user name of a new account: any text without white space; the
    default (the email) when none is given."""
    user_name = text_parse(body, "userName", USER_NAME_LENGTH_MAX, is_required=False)
    if not user_name:
        return value_default
    if re.search(r"\s", user_name):
        raise ApiError(CODE_BAD_REQUEST, "userName must not contain white space")
    return user_name


def group_list_parse(body, key="groupList"):
    """a list of group names, or None when the argument is absent."""
    group_list = body.get(key)
    if group_list is None:
        return None
    is_text_list = isinstance(group_list, list) and all(
        isinstance(name, str) and name for name in group_list
    )
    if not is_text_list:
        raise ApiError(CODE_BAD_REQUEST, f"{key} must be a list of group names")
    return sorted(set(group_list))


# ----------------------------------------------------------------------- time
# stored: unix milliseconds + a timezone in minutes. answered: the text format
# of the project, in the zone +00 (time-format.md), e.g. 20261114_07443316+00


def time_now_ms():
    return int(time.time() * 1000)


def time_text_build(time_value):
    """a datetime (aware) as project time text in +00."""
    time_utc = time_value.astimezone(timezone.utc)
    centisecond = time_utc.microsecond // 10000
    return f"{time_utc.strftime('%Y%m%d_%H%M%S')}{centisecond:02d}+00"


def time_text_from_ms(time_ms):
    return time_text_build(datetime.fromtimestamp(int(time_ms) / 1000, timezone.utc))


def time_text_from_iso(text):
    """the iso text the user table keeps (created_at) as project time text;
    '' when there is none."""
    if not text:
        return ""
    try:
        time_value = datetime.fromisoformat(text)
    except ValueError:
        return ""
    if time_value.tzinfo is None:
        time_value = time_value.replace(tzinfo=timezone.utc)
    return time_text_build(time_value)


def log_write(action, **detail):
    """one json line in the cloudwatch log of the function. passwords, codes
    and tokens are never part of a request, so there is nothing to mask."""
    print(json.dumps(dict(detail, action=action), default=str))
