# the test of the shared config of the remote backend.
#
#   python3 test.py            the default item: local
#   python3 test.py local      no aws: the rules a section holds (who a service serves,
#                              who may register), what reads the layered config, and the
#                              config table in memory (a section written, read, changed,
#                              its revisions, a writer overtaken, the cache of a service)
#   python3 test.py aws        a TEMPORARY table on aws, named {prefix}-temp-{time}--config,
#                              made from zero and removed at the end: the same writes and
#                              reads against dynamodb itself. the deployed table is not
#                              touched
#   python3 test.py --clean    removes the temporary tables earlier runs left
#                              (--assume-prefix: under another prefix)
#
# what the DEPLOYED services make of the shared config is checked by their own
# check_deploy.py scripts, which read their status.

import argparse
import copy
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import (
    LEVEL_SYSTEM,
    LEVEL_USE,
    SECTION_ACCESS,
    SECTION_SIGN_UP,
    SharedConfig,
    TestFail,
    access_decide,
    access_read,
    access_role_all_list,
    access_section_read,
    check,
    check_count,
    denied_report,
    section_delete,
    section_history_list,
    section_name_list,
    section_reader_dynamo,
    section_reader_static,
    section_row_get,
    section_write,
    signup_decide,
    signup_policy_read,
    signup_refusal_text,
    signup_way_list,
    step,
    step_try,
    table_delete,
    timestamp_resource_make,
)
from aws_utils.dynamo_memory_util import DynamoMemory, config_table_make
from config_gen import CONFIG_KEY, aws_client_make, config_load, names_build, section_by_name_read
from ensure_architect import config_table_ensure, section_list_write

TEMP_MARKER = "-temp-"


def raises(run, text_part=""):
    """whether run() raises ValueError (saying text_part)."""
    try:
        run()
    except ValueError as error:
        return text_part in str(error)
    return False


def local_access():
    step("access rules: who a service serves")
    access = access_read({"use": [{"role": "user"}, {"role": "manage", "isMfaRequired": True}]})
    check(access[LEVEL_SYSTEM] == access[LEVEL_USE], "a level without rules of its own has the rules of use")
    check(access_decide(access[LEVEL_USE], []) == (False, False), "an account holding no role of a rule is not served")
    check(access_decide(access[LEVEL_USE], ["user"]) == (True, False), "a role whose rule asks no MFA is served as it is")
    check(access_decide(access[LEVEL_USE], ["manage"]) == (True, True), "a role whose rule asks MFA is served with MFA only")
    check(access_decide(access[LEVEL_USE], ["manage", "user"]) == (True, False), "an account holding both is asked MFA by neither: one rule is enough")
    check(access_decide(access_read({"use": [{"role": ""}]})[LEVEL_USE], []) == (True, False), 'the role "" is any account')
    access = access_read({"use": [{"role": "user"}], "system": [{"role": "manage", "isMfaRequired": True}]})
    check(access_decide(access[LEVEL_SYSTEM], ["user"]) == (False, False), "a level with rules of its own does not take those of use")
    check(raises(lambda: access_read({"use": []}), "at least one rule"), "a service with no rule of use is refused: it never guesses")
    check(raises(lambda: access_read({"use": [{"role": "a"}], "admin": []}), "no level admin"), "a level that is none is refused")
    check(raises(lambda: access_read({"use": [{"role": "a", "isMfaRequired": "yes"}]}), "true or false"), "isMfaRequired is true or false")
    check(raises(lambda: access_read({"use": [{"role": "a", "mfa": True}]}), "no key mfa"), "a rule with a key that is none is refused")
    section = access_section_read({"serviceByName": {"vault": {"use": [{"role": "user"}]}, "code": {"use": [{"role": "manage", "isMfaRequired": True}]}}}, ["code", "vault"])
    check(access_role_all_list(section) == ["manage", "user"], "the roles a section names are listed (the groups a pool must have)")
    check(raises(lambda: access_section_read({"serviceByName": {"valut": {"use": [{"role": "a"}]}}}, ["vault"]), "no such service"), "a service that is none is refused")


def local_sign_up():
    step("sign-up policy: who may register")
    closed = signup_policy_read(None)
    check(closed["mode"] == "closed" and signup_decide(closed, "a@b.com", "password") == "notOffered", "a deployment that says nothing is closed")
    listed = signup_policy_read({"mode": "allowList", "wayList": ["google", "password"], "allowList": ["One@Example.com", "@Team.org"], "roleList": ["user"]})
    check(listed["allowList"] == ["@team.org", "one@example.com"] and listed["wayList"] == ["password", "google"], "the list is kept lower case, the ways in their order")
    check(signup_decide(listed, "ONE@example.com", "password") is None, "an address on the list registers, whatever its case")
    check(signup_decide(listed, "anybody@team.org", "google") is None, "every address of a listed domain registers")
    check(signup_decide(listed, "anybody@notteam.org", "password") == "notListed", "a domain that only ends alike does not")
    check(signup_decide(listed, "two@example.com", "password") == "notListed", "an address that is not on the list is refused")
    check(signup_decide(listed, "one@example.com", "google", way_available_list=["password"]) == "wayNotOffered", "a way the deployment has not is refused")
    check(signup_way_list(listed, ["password"]) == ["password"] and signup_way_list(closed) == [], "the ways offered are those of the policy the deployment has; none when closed")
    opened = signup_policy_read({"mode": "open", "wayList": ["password"], "accountCountMax": 2})
    check(signup_decide(opened, "a@b.com", "password", lambda: 1) is None, "open: anybody registers below the cap")
    check(signup_decide(opened, "a@b.com", "password", lambda: 2) == "full", "open: nobody at the cap")
    check(signup_decide(signup_policy_read({"mode": "open", "wayList": ["password"]}), "a@b.com", "password", lambda: 10 ** 6) is None, "a cap of 0 is no cap")
    check(signup_refusal_text("notListed").startswith("signUpRefused:notListed "), "a refusal is a word a page reads and a sentence")
    check(raises(lambda: signup_policy_read({"mode": "invite"}), "mode"), "a mode that is none is refused")
    check(raises(lambda: signup_policy_read({"mode": "open", "wayList": ["sms"]}), "no such way"), "a way that is none is refused")
    check(raises(lambda: signup_policy_read({"mode": "allowList", "allowList": ["example.com"]}), "an address"), "an entry that is neither an address nor a domain is refused")
    check(raises(lambda: signup_policy_read({"mode": "open", "accountCountMax": -1}), "whole number"), "a cap below 0 is refused")
    check(raises(lambda: signup_policy_read({"mode": "open", "allowlist": []}), "no such key"), "a key that is none is refused")
    named = signup_policy_read({"mode": "closed", "roleList": ["user"], "policyByName": {"cv": {"mode": "open", "wayList": ["password"], "roleList": ["product-cv", "doc-storage"]}}})
    check(named["mode"] == "closed" and named["policyByName"]["cv"]["mode"] == "open" and named["policyByName"]["cv"]["roleList"] == ["doc-storage", "product-cv"], "a named policy is a whole policy of its own, below the general one")
    check(signup_decide(named, "a@b.com", "password") == "notOffered" and signup_decide(named["policyByName"]["cv"], "a@b.com", "password") is None, "it decides for itself: nothing of the general one is taken over")
    check(signup_decide(named["policyByName"]["cv"], "a@b.com", None) is None and signup_decide(listed, "two@example.com", None) == "notListed", "taking what a policy gives asks no way, and the address still decides")
    check(raises(lambda: signup_policy_read({"policyByName": {"Bad Name": {}}}), "name of a sign-up policy") and raises(lambda: signup_policy_read({"policyByName": {"cv": {"policyByName": {}}}}), "no such key"), "a name that is none is refused, and a named policy holds no named ones")


def local_config():
    step("the layered config of the sub-project")
    config = config_load()
    section_by_name = section_by_name_read(config)
    check(set(section_by_name) == {SECTION_SIGN_UP, SECTION_ACCESS}, "it names the two sections, and both read")
    check(set(section_by_name[SECTION_ACCESS]["serviceByName"]) == {"code", "vault", "deploy", "service"}, "the access section says the four services")
    broken = copy.deepcopy(config)
    broken[CONFIG_KEY]["section"]["acess"] = {}
    check(raises(lambda: section_by_name_read(broken), "no such section"), "a section that is none is refused, so nothing is written")
    broken = copy.deepcopy(config)
    broken[CONFIG_KEY]["section"][SECTION_ACCESS]["serviceByName"]["vault"]["use"] = []
    check(raises(lambda: section_by_name_read(broken), "at least one rule"), "a section that does not read is refused")


def store_flow(dynamodb, table_name, label):
    """the config table: written, read, changed, its revisions."""
    step(f"the config table {label}")
    check(section_row_get(dynamodb, table_name, SECTION_SIGN_UP) is None, "a section nobody wrote is not there")
    policy = signup_policy_read({"mode": "allowList", "wayList": ["password"], "allowList": ["one@example.com"], "accountCountMax": 5})
    row, is_changed = section_write(dynamodb, table_name, SECTION_SIGN_UP, policy)
    check(is_changed and row["revision"] == 1, "the first write is revision 1")
    row = section_row_get(dynamodb, table_name, SECTION_SIGN_UP)
    check(row["value"] == policy and row["value"]["accountCountMax"] == 5 and row["writer"] == "script", "it reads back as it was written, a number a number")
    row, is_changed = section_write(dynamodb, table_name, SECTION_SIGN_UP, copy.deepcopy(policy))
    check(not is_changed and row["revision"] == 1, "the same value again writes nothing")
    policy_next = dict(policy, allowList=["one@example.com", "two@example.com"])
    row, is_changed = section_write(dynamodb, table_name, SECTION_SIGN_UP, policy_next)
    check(is_changed and row["revision"] == 2, "a changed value is revision 2")
    history = section_history_list(dynamodb, table_name, SECTION_SIGN_UP)
    check([one["revision"] for one in history] == [2, 1] and history[1]["value"] == policy, "both revisions are kept, the newest first")

    step("a service reading it")
    time_now = {"value": 1000.0}
    shared = SharedConfig(section_reader_dynamo(dynamodb, table_name), cache_sec=60, time_get=lambda: time_now["value"])
    check(shared.section_get(SECTION_SIGN_UP) == policy_next, "a service reads the section")
    check(shared.section_get(SECTION_ACCESS) is None, "a section the table has not is None: the service uses its own default")
    section_write(dynamodb, table_name, SECTION_SIGN_UP, policy)
    check(shared.section_get(SECTION_SIGN_UP) == policy_next, "within the time it keeps a read, it says what it read")
    time_now["value"] += 61
    check(shared.section_get(SECTION_SIGN_UP) == policy, "after that it reads again: a change holds within a minute")
    check(SharedConfig().section_get(SECTION_SIGN_UP) is None, "a deployment without a shared config answers None")
    check(SharedConfig(section_reader_static({SECTION_SIGN_UP: policy})).section_get(SECTION_SIGN_UP) == policy, "a service on a desk is handed its sections")

    step("the script writing every section")
    access = access_section_read({"serviceByName": {"vault": {"use": [{"role": "user"}]}}})
    name_list = section_list_write(dynamodb, table_name, {SECTION_ACCESS: access})
    check(name_list == [SECTION_ACCESS] and section_name_list(dynamodb, table_name) == [SECTION_ACCESS], "a section the config no longer names is removed, the others written")
    check(section_row_get(dynamodb, table_name, SECTION_SIGN_UP) is None, "the removed one reads as not there")
    check(len(section_history_list(dynamodb, table_name, SECTION_SIGN_UP)) == 3, "and its revisions are kept")
    row, is_changed = section_write(dynamodb, table_name, SECTION_SIGN_UP, policy)
    check(is_changed and row["revision"] == 4, "written again it goes on counting: no revision is written twice")
    section_delete(dynamodb, table_name, SECTION_SIGN_UP)


def test_local():
    local_access()
    local_sign_up()
    local_config()
    dynamo = DynamoMemory()
    config_table_make(dynamo, "config")
    store_flow(dynamo, "config", "in memory")


def test_aws():
    config = config_load()
    config["name_prefix"] = f"{config['name_prefix']}{TEMP_MARKER}{timestamp_resource_make()}"
    table_name = names_build(config)["table_config"]
    dynamodb = aws_client_make(config, "dynamodb")
    step(f"a temporary table: {table_name}")
    is_made, _ = step_try(f"the temporary table {table_name} (the item aws does not run)", config_table_ensure, dynamodb, table_name)
    if not is_made:
        return
    try:
        store_flow(dynamodb, table_name, "on aws")
    finally:
        step("removing the temporary table")
        step_try(f"the temporary table {table_name} removed", table_delete, dynamodb, table_name)


def clean(prefix):
    config = config_load()
    dynamodb = aws_client_make(config, "dynamodb")
    marker = f"{prefix}{TEMP_MARKER}"
    is_listed, name_list = step_try("the tables of the account listed (residue of earlier runs is not found)", lambda: [
        name for page in dynamodb.get_paginator("list_tables").paginate() for name in page["TableNames"] if name.startswith(marker)
    ])
    for name in name_list or []:
        step_try(f"the temporary table {name} removed", table_delete, dynamodb, name)
    if is_listed and not name_list:
        print(f"no temporary table of {marker}…")


def main():
    parser = argparse.ArgumentParser(description="the test of the shared config of the remote backend")
    parser.add_argument("item", nargs="*", help="local (the default), aws")
    parser.add_argument("--clean", action="store_true", help="remove the temporary tables earlier runs left")
    parser.add_argument("--assume-prefix", help="with --clean: another prefix than the one in the config")
    args = parser.parse_args()
    if args.assume_prefix is not None and not args.clean:
        parser.error("--assume-prefix can only be used with --clean")
    item_by_name = {"local": test_local, "aws": test_aws}
    item_unknown_list = [item for item in args.item if item not in item_by_name]
    if item_unknown_list:
        parser.error(f"no such item: {', '.join(item_unknown_list)} (the items are {', '.join(item_by_name)})")
    try:
        if args.clean:
            clean(args.assume_prefix or config_load()["name_prefix"])
        else:
            for item in args.item or ["local"]:
                item_by_name[item]()
    except TestFail as error:
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    if denied_report():
        print(f"\nINCOMPLETE after {check_count()} checks: an aws call was denied")
        return 2
    print(f"\nall {check_count()} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
