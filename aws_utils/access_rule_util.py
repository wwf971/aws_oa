# the access rules of a service of react-doc's remote backend: who it serves,
# as rules a deployment writes (@react-doc/backend_remote/config/doc/README.md#access).
# pure: the frame of a service applies them (remote_service_util.RemoteService
# access_get, access_refusal_get), and the ensure script of the shared config
# checks a section with them before it writes it (/_doc_page_config).
#
# who a service serves is said per LEVEL:
#
#   access = { "use": [rule], "system": [rule] }     rule = { "role", "isMfaRequired" }
#
#   use      what an account does with its own things: every route of the service
#   system   what changes something every account shares (a domain, an address of the
#            backend itself): a handler asks for it on top
#
# an account is served at a level when it satisfies ONE rule of that level: it
# holds the role of the rule (role "": any account), and, where the rule asks
# MFA, its session passed MFA. so a rule without MFA serves the accounts of
# its role as they are, and a rule with MFA says that this role opens the
# level only to a session that passed it. an account holding the roles of
# several rules is asked MFA only when every one of them asks it. a level
# without rules of its own ("system" left out) has the rules of "use".
#
# standalone: the standard library only. zipped into the lambdas of the
# services at the top level, like id_util.py.

from pathlib import Path

PATH_ACCESS_RULE_UTIL = Path(__file__).resolve()

LEVEL_USE = "use"
LEVEL_SYSTEM = "system"
LEVEL_LIST = [LEVEL_USE, LEVEL_SYSTEM]

# the rules of a service on a desk, where nobody signs in: any account, at every
# level. in the shape of a sub-project's config (access_from_config), which
# the shape of the contract reads too
ACCESS_CONFIG_ANY = {"use": [{"role": ""}]}

ROLE_LENGTH_MAX = 128

def access_rule_read(value, label):
    if not isinstance(value, dict) or not isinstance(value.get("role", ""), str) or len(value.get("role", "")) > ROLE_LENGTH_MAX:
        raise ValueError(f"{label}: an access rule is a mapping {{ role, isMfaRequired? }}")
    key_unknown_list = sorted(set(value) - {"role", "isMfaRequired"})
    if key_unknown_list:
        raise ValueError(f"{label}: an access rule has no key {', '.join(key_unknown_list)}")
    if not isinstance(value.get("isMfaRequired", False), bool):
        raise ValueError(f"{label}: isMfaRequired is true or false")
    return {"role": value.get("role") or "", "isMfaRequired": bool(value.get("isMfaRequired"))}


def access_read(value, label="access"):
    """the rules of one service, checked: { level: [rule] } for every level.
    raises ValueError for what is no such mapping, or names no rule of use: a
    service never guesses who it serves."""
    if not isinstance(value, dict):
        raise ValueError(f"{label}: the rules of a service are a mapping {{ use: [rule], system?: [rule] }}")
    key_unknown_list = sorted(set(value) - set(LEVEL_LIST))
    if key_unknown_list:
        raise ValueError(f"{label}: a service has no level {', '.join(key_unknown_list)} (the levels are {', '.join(LEVEL_LIST)})")
    access = {}
    for level in LEVEL_LIST:
        rule_list = value.get(level)
        if rule_list is None:
            continue
        if not isinstance(rule_list, list):
            raise ValueError(f"{label}.{level}: a list of rules")
        access[level] = [access_rule_read(rule, f"{label}.{level}") for rule in rule_list]
    if not access.get(LEVEL_USE):
        raise ValueError(f"{label}.{LEVEL_USE}: at least one rule (who is served at all)")
    access.setdefault(LEVEL_SYSTEM, list(access[LEVEL_USE]))
    return access


def access_decide(rule_list, role_list):
    """what the rules of one level make of the roles of an account ->
    (is_role_held, is_mfa_asked). is_role_held: the account holds the role of
    a rule. is_mfa_asked: every rule it satisfies by its role asks MFA, so it
    is served only with a session that passed it."""
    held_list = [rule for rule in rule_list if not rule["role"] or rule["role"] in role_list]
    return bool(held_list), bool(held_list) and all(rule["isMfaRequired"] for rule in held_list)


def access_role_list(rule_list):
    """the roles that open a level, in the order of its rules."""
    role_list = []
    for rule in rule_list:
        if rule["role"] not in role_list:
            role_list.append(rule["role"])
    return role_list


def access_section_read(value, service_key_list=None):
    """the section "access" of a shared config, checked: { serviceByName:
    { key: { level: [rule] } } }. service_key_list: the services there are,
    when the caller knows them (a name outside it is a typing mistake)."""
    if not isinstance(value, dict) or not isinstance(value.get("serviceByName"), dict):
        raise ValueError("access: a mapping { serviceByName: { name: { use: [rule], system?: [rule] } } }")
    service_by_name = {}
    for name, service_value in value["serviceByName"].items():
        if service_key_list is not None and name not in service_key_list:
            raise ValueError(f"access.serviceByName.{name}: no such service (the services are {', '.join(service_key_list)})")
        service_by_name[name] = access_read(service_value, f"access.serviceByName.{name}")
    return {"serviceByName": service_by_name}


def access_role_all_list(section):
    """every role the section "access" names, sorted: the groups a user pool must have."""
    role_set = set()
    for access in (section.get("serviceByName") or {}).values():
        for rule_list in access.values():
            role_set.update(rule["role"] for rule in rule_list if rule["role"])
    return sorted(role_set)


def access_from_config(value, label="access"):
    """the rules of a service as the yaml of its sub-project says them (keys in
    snake case: { use: [{ role, is_mfa_required }], system: [...] }), in the
    shape of the contract, checked."""
    if not isinstance(value, dict):
        raise ValueError(f"{label}: a mapping {{ use: [{{ role, is_mfa_required }}], system?: [...] }}")
    access = {}
    for level, rule_list in value.items():
        if not isinstance(rule_list, list) or not all(isinstance(rule, dict) for rule in rule_list):
            raise ValueError(f"{label}.{level}: a list of rules {{ role, is_mfa_required }}")
        access[level] = [
            dict({key: one for key, one in rule.items() if key != "is_mfa_required"}, isMfaRequired=rule.get("is_mfa_required", False))
            for rule in rule_list
        ]
    return access_read(access, label)
