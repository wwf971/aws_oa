# a table of dynamodb in memory, with the calls of the LOW LEVEL boto3 client
# (boto3.client("dynamodb")) that the standalone modules of this folder make:
# the user table (user_identity_util.py) and the config table
# (shared_config_util.py). for tests on this machine, so the rows those modules
# write and the conditions they write them on are exercised without aws.
#
# it knows exactly what those modules use, and raises NotImplementedError for
# anything else rather than answering something plausible:
#
#   get_item, put_item, delete_item
#   update_item            SET name = :value, REMOVE name, ADD name :number;
#                          ConditionExpression; ReturnValues UPDATED_NEW
#   query                  a key condition "pk = :v" with an optional
#                          "AND begins_with(sk, :v)", on the table or on an
#                          index; ScanIndexForward, Limit
#   scan                   FilterExpression "name = :v"
#   transact_write_items   Put, Delete, Update, ConditionCheck: all or none
#   conditions             attribute_exists(name), attribute_not_exists(name),
#                          name = :value
#
# items are kept as the client takes and answers them ({"S": ...}, {"N": ...}).
#
# for scripts only, and not exported by the package:
#
#   from aws_utils.dynamo_memory_util import DynamoMemory

import copy
import re


class TransactionCanceledException(Exception):
    pass


class ConditionalCheckFailedException(Exception):
    pass


class ResourceNotFoundException(Exception):
    pass


class _Exceptions:
    TransactionCanceledException = TransactionCanceledException
    ConditionalCheckFailedException = ConditionalCheckFailedException
    ResourceNotFoundException = ResourceNotFoundException


CONDITION_EXISTS = re.compile(r"^attribute_exists\((#?\w+)\)$")
CONDITION_NOT_EXISTS = re.compile(r"^attribute_not_exists\((#?\w+)\)$")
CONDITION_EQUAL = re.compile(r"^(#?\w+) = (:\w+)$")
KEY_EQUAL = re.compile(r"^(#?\w+) = (:\w+)$")
KEY_BEGINS = re.compile(r"^begins_with\((#?\w+), (:\w+)\)$")


class DynamoMemory:
    """tables in memory. table_make(name, pk, sk, index_by_name) says the key
    of a table and the partition key of each of its indexes."""

    exceptions = _Exceptions

    def __init__(self):
        self.table_by_name = {}

    def table_make(self, name, pk, sk, index_by_name=None):
        self.table_by_name[name] = {"pk": pk, "sk": sk, "index": dict(index_by_name or {}), "row": {}}
        return self

    # ------------------------------------------------------------ pieces

    def _table(self, name):
        if name not in self.table_by_name:
            raise ResourceNotFoundException(f"no table {name}")
        return self.table_by_name[name]

    @staticmethod
    def _plain(value):
        (kind, inner), = value.items()
        return (kind, inner if kind != "N" else str(inner))

    def _key(self, table, item):
        return (self._plain(item[table["pk"]]), self._plain(item[table["sk"]]))

    @staticmethod
    def _name(token, name_dict):
        return (name_dict or {}).get(token, token) if token.startswith("#") else token

    def _condition_holds(self, item, expression, name_dict, value_dict):
        if not expression:
            return True
        for part in [one.strip() for one in expression.split(" AND ")]:
            match = CONDITION_EXISTS.match(part)
            if match:
                if item is None or self._name(match.group(1), name_dict) not in item:
                    return False
                continue
            match = CONDITION_NOT_EXISTS.match(part)
            if match:
                if item is not None and self._name(match.group(1), name_dict) in item:
                    return False
                continue
            match = CONDITION_EQUAL.match(part)
            if match:
                if item is None or item.get(self._name(match.group(1), name_dict)) != (value_dict or {})[match.group(2)]:
                    return False
                continue
            raise NotImplementedError(f"condition: {part}")
        return True

    def _update_apply(self, item, expression, name_dict, value_dict):
        """an update expression applied to a copy of the item -> (item, {changed name: value})."""
        item = copy.deepcopy(item)
        changed = {}
        clause_list = re.split(r"\s+(?=SET |REMOVE |ADD )", expression.strip())
        for clause in clause_list:
            verb, rest = clause.split(" ", 1)
            for part in [one.strip() for one in rest.split(",")]:
                if verb == "SET":
                    name_token, value_token = [one.strip() for one in part.split("=")]
                    name = self._name(name_token, name_dict)
                    item[name] = copy.deepcopy(value_dict[value_token])
                    changed[name] = item[name]
                elif verb == "REMOVE":
                    item.pop(self._name(part, name_dict), None)
                elif verb == "ADD":
                    name_token, value_token = part.split()
                    name = self._name(name_token, name_dict)
                    number = int(item.get(name, {"N": "0"})["N"]) + int(value_dict[value_token]["N"])
                    item[name] = {"N": str(number)}
                    changed[name] = item[name]
                else:
                    raise NotImplementedError(f"update: {clause}")
        return item, changed

    # ------------------------------------------------------------- calls

    def get_item(self, TableName, Key, ConsistentRead=False, **more):
        table = self._table(TableName)
        item = table["row"].get(self._key(table, Key))
        return {"Item": copy.deepcopy(item)} if item is not None else {}

    def put_item(self, TableName, Item, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None, **more):
        table = self._table(TableName)
        key = self._key(table, Item)
        if not self._condition_holds(table["row"].get(key), ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues):
            raise ConditionalCheckFailedException("the condition does not hold")
        table["row"][key] = copy.deepcopy(Item)
        return {}

    def delete_item(self, TableName, Key, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None, **more):
        table = self._table(TableName)
        key = self._key(table, Key)
        if not self._condition_holds(table["row"].get(key), ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues):
            raise ConditionalCheckFailedException("the condition does not hold")
        table["row"].pop(key, None)
        return {}

    def update_item(
        self, TableName, Key, UpdateExpression, ExpressionAttributeNames=None, ExpressionAttributeValues=None,
        ConditionExpression=None, ReturnValues=None, **more,
    ):
        table = self._table(TableName)
        key = self._key(table, Key)
        item_before = table["row"].get(key)
        if not self._condition_holds(item_before, ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues):
            raise ConditionalCheckFailedException("the condition does not hold")
        item, changed = self._update_apply(item_before or copy.deepcopy(Key), UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        table["row"][key] = item
        return {"Attributes": copy.deepcopy(changed)} if ReturnValues == "UPDATED_NEW" else {}

    def query(
        self, TableName, KeyConditionExpression, ExpressionAttributeValues, IndexName=None, ExpressionAttributeNames=None,
        ScanIndexForward=True, Limit=None, **more,
    ):
        table = self._table(TableName)
        pk_name = table["index"][IndexName] if IndexName else table["pk"]
        item_list = [copy.deepcopy(item) for _key, item in sorted(table["row"].items())]
        for part in [one.strip() for one in KeyConditionExpression.split(" AND ")]:
            match = KEY_BEGINS.match(part)
            if match:
                name, prefix = self._name(match.group(1), ExpressionAttributeNames), ExpressionAttributeValues[match.group(2)]["S"]
                item_list = [item for item in item_list if item.get(name, {}).get("S", "").startswith(prefix)]
                continue
            match = KEY_EQUAL.match(part)
            if not match:
                raise NotImplementedError(f"key condition: {part}")
            name, value = self._name(match.group(1), ExpressionAttributeNames), ExpressionAttributeValues[match.group(2)]
            if name not in (pk_name, table["sk"]):
                raise NotImplementedError(f"key condition on {name}")
            item_list = [item for item in item_list if item.get(name) == value]
        if not ScanIndexForward:
            item_list.reverse()
        return {"Items": item_list[:Limit] if Limit else item_list}

    def scan(self, TableName, FilterExpression=None, ExpressionAttributeValues=None, ExpressionAttributeNames=None, **more):
        table = self._table(TableName)
        item_list = [copy.deepcopy(item) for _key, item in sorted(table["row"].items())]
        if FilterExpression:
            item_list = [item for item in item_list if self._condition_holds(item, FilterExpression, ExpressionAttributeNames, ExpressionAttributeValues)]
        return {"Items": item_list}

    def transact_write_items(self, TransactItems, **more):
        """every write, or none: the conditions are looked at first."""
        plan_list = []
        for one in TransactItems:
            (verb, spec), = one.items()
            table = self._table(spec["TableName"])
            key = self._key(table, spec["Item"] if verb == "Put" else spec["Key"])
            item_before = table["row"].get(key)
            if not self._condition_holds(item_before, spec.get("ConditionExpression"), spec.get("ExpressionAttributeNames"), spec.get("ExpressionAttributeValues")):
                raise TransactionCanceledException("a condition of the transaction does not hold")
            plan_list.append((verb, spec, table, key, item_before))
        for verb, spec, table, key, item_before in plan_list:
            if verb == "Put":
                table["row"][key] = copy.deepcopy(spec["Item"])
            elif verb == "Delete":
                table["row"].pop(key, None)
            elif verb == "Update":
                table["row"][key] = self._update_apply(
                    item_before or copy.deepcopy(spec["Key"]), spec["UpdateExpression"],
                    spec.get("ExpressionAttributeNames"), spec.get("ExpressionAttributeValues"),
                )[0]
            elif verb != "ConditionCheck":
                raise NotImplementedError(f"transaction: {verb}")
        return {}


def user_table_make(dynamo, table_name):
    """the user table of /_0_auth_cognito as its ensure script makes it."""
    return dynamo.table_make(table_name, "user_id", "auth_id", {"gsi_auth_id": "auth_id"})


def config_table_make(dynamo, table_name):
    """the config table of /_doc_page_config as its ensure script makes it."""
    return dynamo.table_make(table_name, "pk", "sk")
