# the description of an architecture as react-doc draws it (DiagramAwsArchitecture of the package
# cloud-dev-vis: @react-doc/package/cloud-dev-vis/comp-mdx/aws/comp-aws.md#a-system-of-groups-from-a-description).
# a sub-project describes the group it makes, from its config and the plan of its ensure script,
# offline: nothing is read from AWS, and names keep the {prefix} form of the documents, so no
# deployment's own names appear.
#
# one description holds the groups of several sub-projects: each script writes only its own group
# (and the clients it names) into it, and leaves the others as they are.
#
#   describe_main(args, group_build, client_list, title)    the command line of a describe script:
#     (none)                     print the whole description, with this group alone, as yaml
#     --out FILE                 merge into the description in FILE (made when missing)
#     --write-doc DOC --block ID merge into the yaml of the block <!--renderComp=DiagramAwsArchitecture,id=ID-->
#                                of the markdown document DOC, in place

import argparse
import re
import sys
from pathlib import Path

import yaml

BLOCK_PATTERN = r"(<!--renderComp=DiagramAwsArchitecture(?=[^>]*\bid={block_id}\b)[^>]*-->\s*\n```yaml\n)(.*?)(\n?```)"


def description_merge(description, group, client_list, title=None):
    """the description with this group in place of the one of its id (else added at the end),
    and the clients it names added or replaced by id."""
    description = dict(description or {})
    description["version"] = 1
    if title and not description.get("title"):
        description["title"] = title
    client_by_id = {client["id"]: client for client in description.get("clientList") or []}
    for client in client_list:
        client_by_id[client["id"]] = client
    description["clientList"] = list(client_by_id.values())
    group_list = list(description.get("groupList") or [])
    index = next((at for at, item in enumerate(group_list) if item.get("id") == group["id"]), None)
    if index is None:
        group_list.append(group)
    else:
        group_list[index] = group
    description["groupList"] = group_list
    # version and title first, then what it is made of
    order = ["version", "title", "height", "depthMax", "clientList", "groupList"]
    return {**{key: description[key] for key in order if key in description}, **{key: value for key, value in description.items() if key not in order}}


def description_dump(description):
    # small mappings and lists on one line, as a hand writes them
    return yaml.safe_dump(description, sort_keys=False, allow_unicode=True, default_flow_style=None, width=110)


def doc_block_write(path_doc, block_id, group, client_list, title):
    path = Path(path_doc)
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(BLOCK_PATTERN.format(block_id=re.escape(block_id)), re.S)
    match = pattern.search(text)
    if not match:
        raise SystemExit(f"{path}: no block <!--renderComp=DiagramAwsArchitecture,id={block_id}--> followed by a yaml fence")
    description = yaml.safe_load(match.group(2)) or {}
    body = description_dump(description_merge(description, group, client_list, title))
    path.write_text(text[: match.start(2)] + body.rstrip("\n") + "\n" + text[match.end(2) :].lstrip("\n"), encoding="utf-8")
    print(f"{path}: the group {group['id']} of the block {block_id} written")


def describe_main(argv, group_build, client_list, title):
    parser = argparse.ArgumentParser(description=f"describe the group of this sub-project for DiagramAwsArchitecture, offline")
    parser.add_argument("--out", help="a yaml file of a description to merge this group into (made when missing)")
    parser.add_argument("--write-doc", help="a markdown document holding a DiagramAwsArchitecture block")
    parser.add_argument("--block", help="the id of that block (its renderComp comment has id=...)")
    args = parser.parse_args(argv)
    group = group_build()
    if args.write_doc:
        if not args.block:
            parser.error("--write-doc needs --block")
        doc_block_write(args.write_doc, args.block, group, client_list, title)
    elif args.out:
        path = Path(args.out)
        description = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        path.write_text(description_dump(description_merge(description, group, client_list, title)), encoding="utf-8")
        print(f"{path}: the group {group['id']} written")
    else:
        sys.stdout.write(description_dump(description_merge({}, group, client_list, title)))
