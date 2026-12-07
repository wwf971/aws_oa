# the tokens and hashes of the livestream service (../livestream_impl.md#who-is-let-onto-the-engine).
#
# standard library only, and no import of anything else of this folder: the
# provider imports it (it signs), and THE SAME FILE is written onto the machine
# of every engine beside the agent (it checks). so the two never disagree on
# what a token is.
#
#   a token       v1.{payload}.{signature}, both base64url without padding
#     payload     json { k: what it lets do ("play"), e: the unix second it ends,
#                 l?: the watch link it was made for }
#     signature   HMAC-SHA256(secret of the session, the payload text as sent)
#   a hash        sha256 of a stream key or of a report token, hex: what the
#                 engine is handed instead of the key itself
#
#   token_sign(secret, payload) -> token
#   token_verify(secret, token, time_sec, kind) -> (payload, "") | (None, why)
#   key_hash(text) -> hex        key_hash_is(text, hash_hex) -> bool
#   secret_make(length) -> a random text of 0-9a-z

import base64
import hashlib
import hmac
import json
import secrets

TOKEN_VERSION = "v1"
TOKEN_KIND_PLAY = "play"
SECRET_CHARS = "0123456789abcdefghijklmnopqrstuvwxyz"
SECRET_LENGTH_DEFAULT = 32
# a token longer than this is no token of ours (nothing is parsed of it)
TOKEN_LENGTH_MAX = 1024

REASON_SHAPE = "shape"            # not v1.{payload}.{signature}
REASON_SIGNATURE = "signature"    # signed with another secret, or changed
REASON_ENDED = "ended"            # past its end
REASON_KIND = "kind"              # lets do something else


def b64url_encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _signature_build(secret, payload_text):
    return b64url_encode(hmac.new(str(secret).encode("utf-8"), payload_text.encode("ascii"), hashlib.sha256).digest())


def token_sign(secret, payload):
    """a token saying payload ({ k, e, ... }: e the unix second it ends),
    signed with the secret of a session."""
    if not isinstance(payload, dict) or not payload.get("k") or not isinstance(payload.get("e"), int):
        raise ValueError("a token says what it lets do (k) and the unix second it ends (e)")
    payload_text = b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return f"{TOKEN_VERSION}.{payload_text}.{_signature_build(secret, payload_text)}"


def token_verify(secret, token, time_sec, kind):
    """(payload, "") of a token signed with this secret, of this kind, that
    has not ended at time_sec; else (None, why: REASON_*). the signature is
    compared in constant time, and nothing of the payload is read before it
    holds."""
    if not isinstance(token, str) or not token or len(token) > TOKEN_LENGTH_MAX:
        return None, REASON_SHAPE
    part_list = token.split(".")
    if len(part_list) != 3 or part_list[0] != TOKEN_VERSION or not part_list[1] or not part_list[2]:
        return None, REASON_SHAPE
    payload_text, signature = part_list[1], part_list[2]
    try:
        signature_expected = _signature_build(secret, payload_text)
    except UnicodeEncodeError:
        return None, REASON_SHAPE
    if not hmac.compare_digest(signature_expected.encode("ascii"), signature.encode("utf-8")):
        return None, REASON_SIGNATURE
    try:
        payload = json.loads(b64url_decode(payload_text))
    except (ValueError, TypeError):
        return None, REASON_SHAPE
    if not isinstance(payload, dict) or not isinstance(payload.get("e"), int):
        return None, REASON_SHAPE
    if payload.get("k") != kind:
        return None, REASON_KIND
    if payload["e"] <= int(time_sec):
        return None, REASON_ENDED
    return payload, ""


def key_hash(text):
    """what stands for a stream key, or for a report token, where the key
    itself must not be: its sha256, hex."""
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def key_hash_is(text, hash_hex):
    """whether text is the key of this hash, compared in constant time."""
    if not isinstance(text, str) or not text or not isinstance(hash_hex, str) or not hash_hex:
        return False
    return hmac.compare_digest(key_hash(text).encode("ascii"), hash_hex.encode("utf-8"))


def secret_make(length=SECRET_LENGTH_DEFAULT):
    """a random text of 0-9a-z: a stream key, the secret of a session, a
    report token."""
    return "".join(secrets.choice(SECRET_CHARS) for _index in range(int(length)))
