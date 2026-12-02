# the keys of a service of react-doc's remote backend: what lets a program (the
# command line of react-doc, a job of a ci) ask SOME routes of a service as an
# account, without a person's session
# (@react-doc/backend_remote/key/doc/README.md). pure: the frame of a service
# applies them (remote_service_util.RemoteService: key_create, request_key),
# and a service only declares what a key of it may be given (KEY_PERMISSION_DICT).
#
#   a key        one row of the service's own table, below its account: a name,
#                its grants, the hash of its secret, when it ends, whether the
#                session that made it had passed MFA. the secret itself is shown
#                once, when the key is made, and kept nowhere
#   its token    what a program sends: rdk_{userId}_{keyId}_{secret}
#                (Authorization: Key {token}), at the key door of the service
#   a grant      one permission over named resources: { permission, vaultId,
#                docPageId }. a route a permission opens is answered when the
#                arguments of the request name the same resources
#
# a permission, as a service declares it:
#
#   "version.push": {
#       "label": "Push versions of a doc page",
#       "says": "…",
#       "scopeList": [{ "key": "vaultId", "isRequired": True }, { "key": "docPageId" }],
#       "routeList": [("POST", "/version/push"), ("GET", "/version/list")],
#                    the routes it opens: their arguments must name what the grant names
#       "routeFreeList": [("POST", "/upload/begin")],
#                    the routes it opens whatever they name (they name no resource)
#   }
#
# standalone: the standard library only. zipped into the lambdas of the
# services at the top level, like id_util.py.

import hashlib
import hmac
import re
import secrets
from pathlib import Path

PATH_REMOTE_KEY_UTIL = Path(__file__).resolve()

TOKEN_PREFIX = "rdk"
TOKEN_REGEX = re.compile(r"^rdk_([0-9a-z]{1,32})_([0-9a-z]{1,32})_([0-9a-f]{32,128})$")
SECRET_BYTE_COUNT = 24
NAME_LENGTH_MAX = 120
ID_REGEX = re.compile(r"^[0-9a-z]{1,32}$")
GRANT_COUNT_MAX = 20

EXPIRE_DAY_DEFAULT = 90
EXPIRE_DAY_MAX = 365
KEY_COUNT_MAX_DEFAULT = 20
# how often the time a key was last used is written (it is said, never decided by)
USED_WRITE_INTERVAL_MS = 60 * 1000

# the schemes a token may be sent with: "Key" (what the contract says), and "Bearer" for a client
# that knows one scheme only
SCHEME_LIST = ["key", "bearer"]


def key_secret_make():
    return secrets.token_hex(SECRET_BYTE_COUNT)


def key_hash(secret):
    return hashlib.sha256(str(secret).encode("ascii")).hexdigest()


def key_hash_is(secret, hash_text):
    return hmac.compare_digest(key_hash(secret), str(hash_text or ""))


def key_token_build(user_id, key_id, secret):
    return f"{TOKEN_PREFIX}_{user_id}_{key_id}_{secret}"


def key_token_read(text):
    """a token -> (user id, key id, secret), or None for a text that is none."""
    match = TOKEN_REGEX.match(str(text or "").strip())
    return match.groups() if match else None


def key_token_from_header(header_dict):
    """the token of a request: Authorization: Key {token} (or Bearer {token}),
    or None."""
    value = str((header_dict or {}).get("authorization") or "").strip()
    scheme, _space, token = value.partition(" ")
    if scheme.lower() not in SCHEME_LIST:
        return None
    return token.strip() or None


def key_token_hint(secret):
    """what a list says of a key, so a person tells two apart: the end of its token."""
    return f"{TOKEN_PREFIX}_…{str(secret)[-4:]}"


def key_grant_read(value, permission_dict, label="grant"):
    """one grant as a request gives it, checked against the permissions a
    service declares -> { permission, ...scope }, or ValueError."""
    if not isinstance(value, dict):
        raise ValueError(f"{label}: a mapping {{ permission, ... }}")
    permission_id = value.get("permission")
    permission = permission_dict.get(permission_id) if isinstance(permission_id, str) else None
    if permission is None:
        raise ValueError(f"{label}.permission: one of {', '.join(sorted(permission_dict)) or '(none: this service gives no key)'}")
    scope_key_list = [one["key"] for one in permission.get("scopeList") or []]
    key_unknown_list = sorted(set(value) - set(scope_key_list) - {"permission"})
    if key_unknown_list:
        raise ValueError(f"{label}: a grant of {permission_id} names {', '.join(scope_key_list) or 'nothing'}, not {', '.join(key_unknown_list)}")
    grant = {"permission": permission_id}
    for scope in permission.get("scopeList") or []:
        one = value.get(scope["key"])
        if one in (None, ""):
            if scope.get("isRequired"):
                raise ValueError(f"{label}.{scope['key']}: a grant of {permission_id} names it")
            continue
        if not isinstance(one, str) or not ID_REGEX.match(one):
            raise ValueError(f"{label}.{scope['key']}: an id")
        grant[scope["key"]] = one
    return grant


def key_grant_list_read(value, permission_dict):
    if not isinstance(value, list) or not value:
        raise ValueError("grantList: a list of at least one grant")
    if len(value) > GRANT_COUNT_MAX:
        raise ValueError(f"grantList: at most {GRANT_COUNT_MAX} grants")
    grant_list = []
    for index, one in enumerate(value):
        grant = key_grant_read(one, permission_dict, f"grantList[{index}]")
        if grant not in grant_list:
            grant_list.append(grant)
    return grant_list


def key_route_open_is(grant_list, permission_dict, method, path, args):
    """whether one grant of a key opens a route with these arguments: a route
    of its permission whose arguments name what the grant names, or a route
    its permission opens whatever they name."""
    for grant in grant_list:
        permission = permission_dict.get(grant.get("permission")) or {}
        if (method, path) in [tuple(one) for one in permission.get("routeFreeList") or []]:
            return True
        if (method, path) not in [tuple(one) for one in permission.get("routeList") or []]:
            continue
        if all(str(args.get(key) or "") == value for key, value in grant.items() if key != "permission"):
            return True
    return False


def key_permission_list_answer(permission_dict):
    """what a key of the service may be given, as GET /key/list says it."""
    return [
        {
            "permission": permission_id, "label": permission.get("label") or permission_id, "says": permission.get("says") or "",
            "scopeList": [{"key": one["key"], "isRequired": bool(one.get("isRequired"))} for one in permission.get("scopeList") or []],
        }
        for permission_id, permission in permission_dict.items()
    ]
