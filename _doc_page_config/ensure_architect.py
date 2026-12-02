# ensure the shared config of the remote backend on aws: its table, and every
# section of the layered config written into it.
#
#   the table {prefix}--config
#   -> each section of doc_page_config.section, checked, then written when it
#      differs from what the table holds (a new revision; the one before is kept)
#   -> a section the table holds and the config no longer names is removed
#
# every service that reads the shared config reads it from this table while
# it runs (/aws_utils/shared_config_util.py), so running this script is how a
# change is made: it holds at every service within a minute, and no service
# is deployed again. what a section means:
# @react-doc/backend_remote/config/doc/README.md; what this script does and
# the iam policy it needs: doc_page_config_impl.md.
#
# a section that does not read (a rule without a role, an unknown mode) ends
# the script before anything is written: the services go on with what the
# table holds.
#
# ensure and write:             python3 ensure_architect.py
# what the table holds:         python3 ensure_architect.py --show
# the revisions of a section:   python3 ensure_architect.py --history signUp
# delete everything:            python3 ensure_architect.py --delete all
# delete under an old prefix:   python3 ensure_architect.py --delete all --assume-prefix xxx

import argparse
import json
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    delete_confirm,
    denied_report,
    section_delete,
    section_history_list,
    section_name_list,
    section_row_get,
    section_write,
    step,
    step_try,
    table_delete,
    table_ensure,
    time_text_get,
)
from config_gen import CONFIG_KEY, aws_client_make, config_gen_load, config_gen_save, config_load, names_build, section_by_name_read

WRITER_SCRIPT = "script"


def args_parse():
    parser = argparse.ArgumentParser(description="ensure the shared config of the remote backend: its table and its sections")
    parser.add_argument("--show", action="store_true", help="print the sections as the table holds them, and change nothing")
    parser.add_argument("--history", metavar="SECTION", help="print the revisions of one section, and change nothing")
    parser.add_argument("--delete", choices=["all"], help="delete all maintained AWS resources")
    parser.add_argument("--assume-prefix", help="use this resource name prefix instead of the prefix in local config")
    args = parser.parse_args()
    if args.assume_prefix is not None and args.delete != "all":
        parser.error("--assume-prefix can only be used with --delete all")
    return args


def config_table_ensure(dynamodb, table_name):
    """PK pk + SK sk, both texts (the rows: /aws_utils/shared_config_util.py)."""
    table_ensure(
        dynamodb,
        table_name,
        attribute_definitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        key_schema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
    )


def section_list_write(dynamodb, table_name, section_by_name):
    """every section written when it differs, and the ones the config no
    longer names removed. returns the names the table holds afterwards."""
    for name, value in section_by_name.items():
        row, is_changed = section_write(dynamodb, table_name, name, value, WRITER_SCRIPT)
        print(f"section {name}: {'written, revision' if is_changed else 'unchanged, revision'} {row['revision']}")
    for name in section_name_list(dynamodb, table_name):
        if name not in section_by_name:
            section_delete(dynamodb, table_name, name)
            print(f"section {name}: removed (the config names it no longer); its revisions are kept")
    return sorted(section_by_name)


def row_print(row):
    print(f"section {row['name']}: revision {row['revision']}, written {time_text_get(row['timeUpdated'], 0)} by {row['writer']}")
    print(json.dumps(row["value"], indent=2, ensure_ascii=False, sort_keys=True))


def show(dynamodb, table_name):
    name_list = section_name_list(dynamodb, table_name)
    if not name_list:
        print(f"the table {table_name} holds no section")
    for name in name_list:
        row_print(section_row_get(dynamodb, table_name, name))


def history_show(dynamodb, table_name, name):
    row_list = section_history_list(dynamodb, table_name, name)
    if not row_list:
        print(f"the table {table_name} has no revision of the section {name}")
    for row in row_list:
        row_print(row)


def architecture_ensure(config, names):
    try:
        section_by_name = section_by_name_read(config)
    except ValueError as error:
        raise SystemExit(f"the config does not read, nothing is written: {error}")
    dynamodb = aws_client_make(config, "dynamodb")
    step("config table")
    is_table_ok, _ = step_try(
        f"the config table {names['table_config']} (no service can be told the shared config)",
        config_table_ensure, dynamodb, names["table_config"],
    )
    if not is_table_ok:
        return
    step("sections")
    is_written, name_list = step_try(
        "the sections written into the config table (the services go on with what it holds)",
        section_list_write, dynamodb, names["table_config"], section_by_name,
    )
    if not is_written:
        return
    config_gen = config_gen_load()
    config_gen[CONFIG_KEY] = {"table_config": names["table_config"], "section_list": name_list}
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: the config table {names['table_config']}")
    print("a service reads a section again within a minute; a service made before this table is told of it by its own ensure script")


def architecture_delete(config, names):
    delete_confirm(
        f"The shared config of the prefix {config['name_prefix']!r} will be deleted: the table {names['table_config']} "
        "with every section and its revisions. Every service then goes on with the rules of its own config."
    )
    step_try(f"config table deleted: {names['table_config']}", table_delete, aws_client_make(config, "dynamodb"), names["table_config"])


def main():
    args = args_parse()
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)
    if args.delete == "all":
        architecture_delete(config, names)
    elif args.show or args.history:
        dynamodb = aws_client_make(config, "dynamodb")
        step_try(
            f"the config table {names['table_config']} read",
            history_show if args.history else show, dynamodb, names["table_config"], *([args.history] if args.history else []),
        )
    else:
        architecture_ensure(config, names)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
