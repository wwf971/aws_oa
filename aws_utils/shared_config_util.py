# the shared config of a deployment, as a service reads it and as a script
# writes it (/_doc_page_config/doc_page_config_impl.md; what it means:
# @react-doc/backend_remote/config/doc/README.md).
#
# the shared config is a few SECTIONS, each one mapping with a name ("access":
# who each service serves, "signUp": who may register). its truth is the
# layered yaml of the sub-project _doc_page_config; the ensure script of that
# sub-project writes each section into one table, and every service reads the
# section it needs from there WHILE IT RUNS, so a change is one script run and
# holds at every service within a minute, without deploying any of them again.
#
#   _doc_page_config/config.yaml + config.0.yaml      the truth (files)
#        │  ensure_architect.py: section_write (a new revision when it differs)
#        ▼
#   the config table  {prefix}--config
#        │  SharedConfig.section_get(name): one consistent read, kept cache_sec
#        ▼
#   a service (the account service, the code, vault and deployment services)
#
# rows of the table (PK pk, SK sk):
#
#   pk                sk               what
#   section#{name}    current          the section as it holds now: value (json text),
#                                      revision (int), timeUpdated (unix ms), writer
#   section#{name}    rev#{revision}   every revision it had, the same fields: the
#                                      history of the section (revision padded to 8)
#
# a section is kept as json text, so what a service reads is exactly what the
# script wrote (a table would turn its numbers into decimals).
#
# a service never fails for want of the table: a deployment without a shared
# config, or a section the table does not have, answers None, and the service
# goes on with the default of its own config. a table that cannot be READ is
# another matter: the error is raised, and the service answers a failure
# rather than guessing who it serves.
#
# standalone: the standard library only. the dynamodb argument is a low level
# boto3 client (boto3.client("dynamodb")); a lambda has boto3. the ensure
# script of a sub-project zips this file into its lambda at the top level
# (lambda_zip_build(dir_backend, [PATH_SHARED_CONFIG_UTIL, ...])), and the
# backend imports it as a top level module:
#
#   from shared_config_util import SharedConfig, section_reader_dynamo

import json
import os
import time
from pathlib import Path

PATH_SHARED_CONFIG_UTIL = Path(__file__).resolve()

SK_CURRENT = "current"
REVISION_LENGTH = 8
# how long a section read is kept in one execution environment: the longest a
# change of the shared config takes to hold at a service
CACHE_SEC_DEFAULT = 60

# the sections there are, by name. a name is a key of the yaml file and of the
# table alike
SECTION_ACCESS = "access"
SECTION_SIGN_UP = "signUp"


def pk_section(name):
    return f"section#{name}"


def sk_revision(revision):
    return f"rev#{str(int(revision)).rjust(REVISION_LENGTH, '0')}"


def value_text_build(value):
    """a section as the text the table keeps: the same value gives the same
    text, so "did it change" is a comparison of two texts."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _row_parse(item):
    return {
        "name": item["pk"]["S"].split("#", 1)[1],
        "value": json.loads(item["value"]["S"]),
        "revision": int(item["revision"]["N"]),
        "timeUpdated": int(item["timeUpdated"]["N"]),
        "writer": item.get("writer", {}).get("S", ""),
    }


def _row_item_build(name, sk, value_text, revision, time_ms, writer):
    return {
        "pk": {"S": pk_section(name)},
        "sk": {"S": sk},
        "value": {"S": value_text},
        "revision": {"N": str(int(revision))},
        "timeUpdated": {"N": str(int(time_ms))},
        "writer": {"S": writer},
    }


# ------------------------------------------------------------------- reading


def section_row_get(dynamodb, table_name, name):
    """the row of a section as it holds now: { name, value, revision,
    timeUpdated, writer }, or None when the table has no such section."""
    item = dynamodb.get_item(
        TableName=table_name, Key={"pk": {"S": pk_section(name)}, "sk": {"S": SK_CURRENT}}, ConsistentRead=True,
    ).get("Item")
    return _row_parse(item) if item else None


def section_history_list(dynamodb, table_name, name, limit=20):
    """the revisions a section had, the newest first."""
    page = dynamodb.query(
        TableName=table_name,
        KeyConditionExpression="pk = :pk AND begins_with(sk, :rev)",
        ExpressionAttributeValues={":pk": {"S": pk_section(name)}, ":rev": {"S": "rev#"}},
        ScanIndexForward=False,
        Limit=limit,
        ConsistentRead=True,
    )
    return [_row_parse(item) for item in page.get("Items", [])]


def section_reader_dynamo(dynamodb, table_name):
    """name -> the value of the section in the table, or None."""

    def read(name):
        row = section_row_get(dynamodb, table_name, name)
        return row["value"] if row else None

    return read


def section_reader_static(section_by_name):
    """name -> the value a mapping says: a service run on a desk, a test."""
    return lambda name: (section_by_name or {}).get(name)


class SharedConfig:
    """the shared config as one service reads it. section_read(name) -> the
    value or None (section_reader_dynamo, section_reader_static); None for a
    deployment without a shared config. a section read is kept for cache_sec,
    so a request costs no read of the table most of the time."""

    def __init__(self, section_read=None, cache_sec=CACHE_SEC_DEFAULT, time_get=None):
        self.section_read = section_read
        self.cache_sec = cache_sec
        self.time_get = time_get or time.time
        self._cache = {}

    def section_get(self, name):
        """the value of a section (a mapping), or None when the deployment
        has no shared config or no such section: the caller then uses the
        default of its own config."""
        if self.section_read is None:
            return None
        time_now = self.time_get()
        cached = self._cache.get(name)
        if cached is not None and time_now - cached["time"] < self.cache_sec:
            return cached["value"]
        value = self.section_read(name)
        self._cache[name] = {"time": time_now, "value": value}
        return value

    def cache_clear(self):
        self._cache.clear()


ENV_TABLE_CONFIG = "TABLE_CONFIG"


def shared_config_from_env(dynamodb, env=None):
    """the shared config as a lambda reads it: over the config table its
    environment names (TABLE_CONFIG, written by the ensure script of the
    service when the deployment has a shared config), else one that answers
    None for every section."""
    table_name = (env if env is not None else os.environ).get(ENV_TABLE_CONFIG) or ""
    return SharedConfig(section_reader_dynamo(dynamodb, table_name) if table_name else None)


# ------------------------------------------------------------------- writing


def section_write(dynamodb, table_name, name, value, writer="script", time_ms=None):
    """a section written when it differs from what the table holds: its
    current row replaced and a revision row added, in one transaction, on the
    condition that nobody wrote it meanwhile. returns (row, is_changed)."""
    value_text = value_text_build(value)
    row_before = section_row_get(dynamodb, table_name, name)
    if row_before is not None and value_text_build(row_before["value"]) == value_text:
        return row_before, False
    if row_before is not None:
        revision = row_before["revision"] + 1
    else:
        # a section removed and written again goes on counting: a revision is never written twice
        history = section_history_list(dynamodb, table_name, name, limit=1)
        revision = (history[0]["revision"] if history else 0) + 1
    time_ms = int(time_ms if time_ms is not None else time.time() * 1000)
    current = {
        "Put": {
            "TableName": table_name,
            "Item": _row_item_build(name, SK_CURRENT, value_text, revision, time_ms, writer),
        }
    }
    if row_before is None:
        current["Put"]["ConditionExpression"] = "attribute_not_exists(pk)"
    else:
        current["Put"]["ConditionExpression"] = "revision = :revision"
        current["Put"]["ExpressionAttributeValues"] = {":revision": {"N": str(row_before["revision"])}}
    dynamodb.transact_write_items(TransactItems=[
        current,
        {"Put": {"TableName": table_name, "Item": _row_item_build(name, sk_revision(revision), value_text, revision, time_ms, writer)}},
    ])
    return {"name": name, "value": value, "revision": revision, "timeUpdated": time_ms, "writer": writer}, True


def section_delete(dynamodb, table_name, name):
    """a section the files no longer have: its current row removed, so a
    service reads None and uses its own default. its revisions stay."""
    dynamodb.delete_item(TableName=table_name, Key={"pk": {"S": pk_section(name)}, "sk": {"S": SK_CURRENT}})


def section_name_list(dynamodb, table_name):
    """the names of the sections the table holds now."""
    name_list = []
    params = {
        "TableName": table_name,
        "FilterExpression": "sk = :sk",
        "ExpressionAttributeValues": {":sk": {"S": SK_CURRENT}},
        "ProjectionExpression": "pk",
        "ConsistentRead": True,
    }
    while True:
        page = dynamodb.scan(**params)
        name_list.extend(item["pk"]["S"].split("#", 1)[1] for item in page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return sorted(name_list)
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]
