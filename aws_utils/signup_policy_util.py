# the sign-up policy of a deployment: who may register by themselves, in which
# way, and what a new account is given
# (@react-doc/backend_remote/config/doc/README.md#signup). pure: the account
# service of /_0_auth_cognito applies it where the user pool asks before an
# account is made (its pool trigger), and the ensure script of the shared
# config checks a section with it before it writes it (/_doc_page_config).
#
#   signUp = {
#     mode: "closed" | "allowList" | "open",
#     wayList: ["password", "google"],     the ways a person may register in
#     allowList: ["someone@example.com", "@example.org"],   mode allowList: an address, or
#                                          every address of a domain ("@" + the domain)
#     accountCountMax: 200,                mode open: how many accounts may have registered
#                                          by themselves; 0: no cap
#     roleList: ["doc-page-user"],         the roles an account that registered is given
#     policyByName: { cv: { … } },         named policies: each a policy of its own (the keys
#                                          above), for the people of one application
#   }
#
#   closed      nobody registers: accounts are issued by an account admin only
#   allowList   an address on the list registers; every other one is refused before
#               anything is made or sent
#   open        anybody registers, up to accountCountMax
#
# a person who has an account already is not registering: signing in with a
# second way (Google, for an account made with a password) is decided by the
# account service without the policy.
#
# NAMED POLICIES. the policy above is the general one: what a page registers a
# person under when it names none (the management center). a page of an
# application (a way in of a product) names another: signUp.policyByName.{name},
# a whole policy of its own (nothing of the general one is taken over), with
# the roles ITS accounts are given.
#
#   registering under a name   decided by that policy, before an account is made
#   what the policy gives      given when the account TAKES the policy, signed in
#                              (signup_decide with way None: the address, the mode
#                              and the cap decide, never the way it signed in by).
#                              so an account that existed before takes it the same
#                              way, and nobody registers twice
#
# standalone: the standard library only. zipped into the lambda of the account
# service at the top level, like id_util.py.

import re
from pathlib import Path

PATH_SIGNUP_POLICY_UTIL = Path(__file__).resolve()

MODE_CLOSED = "closed"
MODE_ALLOW_LIST = "allowList"
MODE_OPEN = "open"
MODE_LIST = [MODE_CLOSED, MODE_ALLOW_LIST, MODE_OPEN]

WAY_PASSWORD = "password"
WAY_GOOGLE = "google"
WAY_LIST = [WAY_PASSWORD, WAY_GOOGLE]

# why a registration is refused
REFUSAL_NOT_OFFERED = "notOffered"          # mode closed
REFUSAL_WAY_NOT_OFFERED = "wayNotOffered"   # the mode allows registering, not in this way
REFUSAL_NOT_LISTED = "notListed"            # mode allowList, the address is not on the list
REFUSAL_FULL = "full"                       # mode open, as many accounts registered as may
REFUSAL_POLICY_UNKNOWN = "policyUnknown"    # a page named a policy the deployment has not

REFUSAL_TEXT_BY_REASON = {
    REFUSAL_NOT_OFFERED: "nobody registers here by themselves: an account is issued by an account admin",
    REFUSAL_WAY_NOT_OFFERED: "registering this way is not offered here",
    REFUSAL_NOT_LISTED: "this address may not register here",
    REFUSAL_FULL: "as many accounts have registered here as may",
    REFUSAL_POLICY_UNKNOWN: "this page registers under a sign-up policy the deployment does not have",
}

ALLOW_LIST_COUNT_MAX = 5000
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DOMAIN_PATTERN = re.compile(r"^@[^@\s]+\.[^@\s]+$")

POLICY_CLOSED = {"mode": MODE_CLOSED, "wayList": [], "allowList": [], "accountCountMax": 0, "roleList": []}

# the named policies of a sign-up policy: { name: policy }
KEY_POLICY_BY_NAME = "policyByName"
POLICY_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
POLICY_NAMED_COUNT_MAX = 50


def _text_list_read(value, label):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(one, str) and one.strip() for one in value):
        raise ValueError(f"{label}: a list of texts")
    return [one.strip() for one in value]


def policy_name_read(value, label="policy"):
    """the name of a named policy as a page gives it ('' or None: the general
    one), or ValueError."""
    name = "" if value is None else value
    if not isinstance(name, str) or (name and not POLICY_NAME_PATTERN.match(name)):
        raise ValueError(f"{label}: the name of a sign-up policy is lower case letters, digits and '-', starting with a letter")
    return name


def signup_policy_read(value, label="signUp", is_general=True):
    """a sign-up policy, checked and with every key: raises ValueError for
    what is none. None (a deployment that says nothing) is "closed".
    is_general: the general policy, which holds the named ones
    (policyByName: each read as a policy that holds none)."""
    if value is None:
        return dict(POLICY_CLOSED, **({KEY_POLICY_BY_NAME: {}} if is_general else {}))
    if not isinstance(value, dict):
        raise ValueError(f"{label}: a mapping {{ mode, wayList, allowList, accountCountMax, roleList }}")
    key_unknown_list = sorted(set(value) - set(POLICY_CLOSED) - ({KEY_POLICY_BY_NAME} if is_general else set()))
    if key_unknown_list:
        raise ValueError(f"{label}: no such key: {', '.join(key_unknown_list)}")
    policy_by_name = {}
    if is_general:
        named = value.get(KEY_POLICY_BY_NAME)
        if named is not None and not isinstance(named, dict):
            raise ValueError(f"{label}.{KEY_POLICY_BY_NAME}: a mapping {{ name: policy }}")
        if len(named or {}) > POLICY_NAMED_COUNT_MAX:
            raise ValueError(f"{label}.{KEY_POLICY_BY_NAME}: at most {POLICY_NAMED_COUNT_MAX} named policies")
        for name in sorted(named or {}):
            policy_name_read(name, f"{label}.{KEY_POLICY_BY_NAME}.{name}")
            policy_by_name[name] = signup_policy_read(named[name], f"{label}.{KEY_POLICY_BY_NAME}.{name}", is_general=False)
    mode = value.get("mode", MODE_CLOSED)
    if mode not in MODE_LIST:
        raise ValueError(f"{label}.mode: one of {', '.join(MODE_LIST)}")
    way_list = _text_list_read(value.get("wayList"), f"{label}.wayList")
    way_unknown_list = [way for way in way_list if way not in WAY_LIST]
    if way_unknown_list:
        raise ValueError(f"{label}.wayList: no such way: {', '.join(way_unknown_list)} (the ways are {', '.join(WAY_LIST)})")
    allow_list = [entry.lower() for entry in _text_list_read(value.get("allowList"), f"{label}.allowList")]
    entry_bad_list = [entry for entry in allow_list if not (EMAIL_PATTERN.match(entry) or DOMAIN_PATTERN.match(entry))]
    if entry_bad_list:
        raise ValueError(f"{label}.allowList: an entry is an address (a@b.com) or a domain (@b.com): {', '.join(entry_bad_list[:5])}")
    if len(allow_list) > ALLOW_LIST_COUNT_MAX:
        raise ValueError(f"{label}.allowList: at most {ALLOW_LIST_COUNT_MAX} entries")
    count_max = value.get("accountCountMax", 0)
    if isinstance(count_max, bool) or not isinstance(count_max, int) or count_max < 0:
        raise ValueError(f"{label}.accountCountMax: a whole number, 0 for no cap")
    policy = {
        "mode": mode,
        "wayList": [way for way in WAY_LIST if way in way_list],
        "allowList": sorted(set(allow_list)),
        "accountCountMax": count_max,
        "roleList": sorted(set(_text_list_read(value.get("roleList"), f"{label}.roleList"))),
    }
    if is_general:
        policy[KEY_POLICY_BY_NAME] = policy_by_name
    return policy


def signup_policy_named_get(policy, name):
    """the policy a page registers a person under: the general one for no
    name, else the named one, or None when the deployment has none such."""
    if not name:
        return policy
    return (policy.get(KEY_POLICY_BY_NAME) or {}).get(name)


def signup_policy_name_list(policy):
    """the names of the named policies of a (general) policy, sorted."""
    return sorted(policy.get(KEY_POLICY_BY_NAME) or {})


def signup_role_all_list(policy):
    """every role a policy and its named ones give, sorted: the groups a user
    pool must have for them."""
    role_set = set(policy.get("roleList") or [])
    for named in (policy.get(KEY_POLICY_BY_NAME) or {}).values():
        role_set.update(named.get("roleList") or [])
    return sorted(role_set)


def allow_entry_match(entry, email):
    """one entry of an allow list against an address (both lower case)."""
    return email.endswith(entry) if entry.startswith("@") else email == entry


def signup_way_list(policy, way_available_list=WAY_LIST):
    """the ways a person may register in now: none when the mode is closed,
    else the ways of the policy the deployment has (way_available_list)."""
    if policy["mode"] == MODE_CLOSED:
        return []
    return [way for way in policy["wayList"] if way in way_available_list]


def signup_decide(policy, email, way, count_get=None, way_available_list=WAY_LIST):
    """whether an address may register in a way -> None when it may, else why
    not (REFUSAL_*). count_get(): how many accounts registered by themselves
    so far, asked only where the cap matters. way None: an account that
    exists takes what the policy gives: no way is asked, the rest decides."""
    if policy["mode"] == MODE_CLOSED:
        return REFUSAL_NOT_OFFERED
    if way is not None and way not in signup_way_list(policy, way_available_list):
        return REFUSAL_WAY_NOT_OFFERED
    email = str(email or "").strip().lower()
    if policy["mode"] == MODE_ALLOW_LIST:
        return None if any(allow_entry_match(entry, email) for entry in policy["allowList"]) else REFUSAL_NOT_LISTED
    if policy["accountCountMax"] and count_get is not None and count_get() >= policy["accountCountMax"]:
        return REFUSAL_FULL
    return None


def signup_refusal_text(reason):
    """what a refusal is answered with: a word a page reads
    ("signUpRefused:{reason}") and a sentence a person reads."""
    return f"signUpRefused:{reason} {REFUSAL_TEXT_BY_REASON.get(reason, 'registering was refused')}"
