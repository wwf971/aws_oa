# the edge of the deployment service: what a target answers to a visitor
# (@react-doc/backend_remote/deploy/doc/remote-deploy-contract.md#what-a-target-answers).
# plain values only: no table, no bucket, no platform. three things are said
# here once, for everything that must agree on them:
#
#   where a release lies     site_prefix(): the key prefix of its files in the
#                            site store, the user id first
#   what the edge is told    entry_build(): the entry of a target (which
#                            release it shows, whether it asks the way in);
#                            ENTRY_KEY_* : the names the entries are kept by
#   the way in               token_sign() / token_check(): what a visitor who
#                            may see a target carries as a cookie of it
#
# and request_resolve(): the whole decision for one request, as the edge makes
# it. on aws the edge is a cloudfront function (../edge/edge-function.js),
# which reads the same entries from a key value store and decides the same
# way: ../test.py runs both on the same requests. on a desk local_serve.py
# answers a target with this function.
#
#   a visitor asks                               the edge reads
#   GET https://{edge}/{key}/guide/              t/{key} -> { p, g, e }
#   GET https://docs.example.dev/guide/          h/docs.example.dev -> {key}, then t/{key}
#
#   -> no entry                      404
#   -> g = 0 (public)                the object {p}/guide/index.html
#   -> g = 1, a cookie that holds    the same
#   -> g = 1, else                   302 {base}__gate/?key={key}&to=guide/
#   -> {base}__gate/…                the object _system/gate/…   (always)
#
# a target that shows a PRODUCT has two more things in its entry
# (@react-doc/backend_remote/product/doc/README.md):
#
#   w: the words of its ways in      GET {base}join -> 302 {base}__gate/?key={key}&gate=join
#   n: where its bare address leads  GET {base}, let in, no query -> 302 {base}?{n}

import hashlib
import hmac
import json
from urllib.parse import quote

AUDIENCE_PUBLIC = "public"
AUDIENCE_ACCOUNT = "account"
AUDIENCE_MEMBER = "member"
AUDIENCE_OWNER = "owner"
AUDIENCE_LIST = [AUDIENCE_PUBLIC, AUDIENCE_ACCOUNT, AUDIENCE_MEMBER, AUDIENCE_OWNER]
# who sees a target that shows a product: an account that holds the role of the product. no
# audience a deployment chooses (not in AUDIENCE_LIST): the product says it
AUDIENCE_PERMISSION = "permission"
AUDIENCE_LABEL_DICT = {
    AUDIENCE_PUBLIC: "Anybody with the address",
    AUDIENCE_ACCOUNT: "Anybody signed in",
    AUDIENCE_MEMBER: "The people listed",
    AUDIENCE_OWNER: "Only me",
    AUDIENCE_PERMISSION: "The accounts that hold its permission",
}

# the names the edge keeps things by (a key value store: one flat space)
ENTRY_KEY_TARGET = "t/"     # t/{key}  -> the entry of a target, json
ENTRY_KEY_HOST = "h/"       # h/{host} -> the key of the target the host is an address of
ENTRY_KEY_SECRET = "s/gate"  # the secret the tokens of the way in are signed with

COOKIE_PREFIX = "rdg_"
GATE_DIR = "__gate"
TOKEN_VERSION = "v1"
INDEX_NAME = "index.html"

# the site store: the user id first, then one prefix per kind of resource.
# what is nobody's (the page of the way in) lies under a first segment no user
# id can be
PREFIX_SYSTEM = "_system"
PREFIX_GATE = f"{PREFIX_SYSTEM}/gate"


def site_target_prefix(user_id, target_id):
    return f"{user_id}/target/{target_id}/"


def site_prefix(user_id, target_id, release_id):
    """the prefix of the files of one release (no slash at either end)."""
    return f"{user_id}/target/{target_id}/release/{release_id}"


# the edge keeps an entry as one value of a key value store, which takes a kilobyte
ENTRY_TEXT_LENGTH_MAX = 1000


def entry_build(prefix, audience, epoch, entry_query="", gate_key_list=()):
    """the entry of a target that shows a release. p: where its files lie;
    g: 1 when a visitor needs the way in; e: the epoch of the audience (a
    change of who sees it raises it, and a cookie given before no longer holds).
    a product target, when its product says so: n: the query its bare address
    is sent on with (entry_query_build); w: the words of its ways in."""
    entry = {"p": prefix, "g": 0 if audience == AUDIENCE_PUBLIC else 1, "e": int(epoch)}
    if entry_query:
        entry["n"] = entry_query
    if gate_key_list:
        entry["w"] = list(gate_key_list)
    return entry


def entry_query_build(portal_id):
    """the query that opens a portal of a built page
    (@react-doc/main/doc_page_impl_portal.md#the-address), '' for none."""
    return f"portal={quote(portal_id, safe='')}" if portal_id else ""


def entry_text(entry):
    return json.dumps(entry, separators=(",", ":"), sort_keys=True)


def cookie_name(key):
    return f"{COOKIE_PREFIX}{key}"


def _signature(secret, key, time_expire_sec, epoch, user_id):
    message = f"{TOKEN_VERSION}.{key}.{time_expire_sec}.{epoch}.{user_id}".encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def token_sign(secret, key, user_id, time_expire_sec, epoch):
    """the token of one visitor for one target: v1.{expire}.{epoch}.{userId}.{signature}.
    secret: bytes. a user id is 0-9a-z, so no part needs escaping."""
    return f"{TOKEN_VERSION}.{int(time_expire_sec)}.{int(epoch)}.{user_id}.{_signature(secret, key, int(time_expire_sec), int(epoch), user_id)}"


def token_check(secret, key, token, time_now_sec, epoch):
    """the user id a token was given to, or None: another target, expired,
    given before the audience changed, or not signed by this secret."""
    part_list = str(token or "").split(".")
    if len(part_list) != 5 or part_list[0] != TOKEN_VERSION:
        return None
    _version, expire_text, epoch_text, user_id, signature = part_list
    if not expire_text.isdigit() or not epoch_text.isdigit() or not user_id.isalnum():
        return None
    if int(expire_text) <= time_now_sec or int(epoch_text) != int(epoch):
        return None
    if not hmac.compare_digest(signature, _signature(secret, key, int(expire_text), int(epoch_text), user_id)):
        return None
    return user_id


def request_resolve(entry_get, secret, host, uri, query_text, cookie_dict, time_now_sec):
    """what the edge does with one GET. entry_get(name) -> the text kept
    under a name, or None. returns one of
      { kind: "object", key }                  the object of the site store to answer
      { kind: "redirect", status, location }
      { kind: "none", status: 404 }
    uri: the path of the request, starting with "/". it mirrors
    ../edge/edge-function.js line for line: change both."""
    key = entry_get(f"{ENTRY_KEY_HOST}{str(host or '').lower()}")
    if key:
        base = "/"
        rest = uri[1:]
    else:
        segment = uri.split("/")[1] if uri.count("/") >= 1 else ""
        if not segment:
            return {"kind": "none", "status": 404}
        key = segment
        if uri == f"/{segment}":
            return {"kind": "redirect", "status": 301, "location": f"/{segment}/" + (f"?{query_text}" if query_text else "")}
        base = f"/{segment}/"
        rest = uri[len(base):]
    if rest == GATE_DIR or rest.startswith(f"{GATE_DIR}/"):
        inner = rest[len(GATE_DIR) + 1:]
        return {"kind": "object", "key": f"{PREFIX_GATE}/{inner if inner and not inner.endswith('/') else inner + INDEX_NAME}"}
    text = entry_get(f"{ENTRY_KEY_TARGET}{key}")
    if not text:
        return {"kind": "none", "status": 404}
    entry = json.loads(text)
    # a way in of a product, by its word
    word = rest[:-1] if rest.endswith("/") else rest
    if word and word in (entry.get("w") or []):
        return {"kind": "redirect", "status": 302, "location": f"{base}{GATE_DIR}/?key={key}&gate={word}"}
    if entry.get("g"):
        user_id = token_check(secret, key, cookie_dict.get(cookie_name(key)), time_now_sec, entry.get("e") or 0)
        if user_id is None:
            # escaped as encodeURIComponent of the edge function escapes it
            to = quote(rest + (f"?{query_text}" if query_text else ""), safe="!*'()")
            return {"kind": "redirect", "status": 302, "location": f"{base}{GATE_DIR}/?key={key}&to={to}"}
    # the bare address of a product leads to its entry
    if entry.get("n") and not rest and not query_text:
        return {"kind": "redirect", "status": 302, "location": f"{base}?{entry['n']}"}
    path = rest if rest and not rest.endswith("/") else rest + INDEX_NAME
    return {"kind": "object", "key": f"{entry['p']}/{path}"}


def cookie_dict_read(header_text):
    """the cookies of a Cookie header, by name."""
    cookie_dict = {}
    for part in str(header_text or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name:
            cookie_dict[name] = value
    return cookie_dict
