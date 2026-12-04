# the rows of the public links in dynamodb: a thin layer that knows nothing of
# a link. link_service.py talks to the table through these few calls only, so
# the same service runs against an in-memory table in the local test
# (../test_memory.py MemoryLinkDb has the same calls).
#
# one table, PK pk + SK sk, both texts, and one index (user: userId +
# timeCreatedMs, keys only): ../doc/link-contract.md#on-aws. a row is a plain
# dict: texts, whole numbers, booleans, lists and mappings of them.
#
#   get(pk, sk)                 one row, read consistently, or None
#   put(row, cond=None)         cond: ("absent",) | ("eq", name, value); LinkDbConflict when it does not hold
#   delete(pk, sk)
#   query(pk, sk_prefix="")     the rows of one pk, by sk
#   user_key_list(user_id)      [(pk, sk)] of the rows of an account in the index, newest first

from decimal import Decimal

INDEX_USER = "user"


class LinkDbConflict(Exception):
    """a write whose condition did not hold: nothing was written."""


def value_plain(value):
    """a value as dynamodb answers it -> plain python numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: value_plain(one) for key, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [value_plain(one) for one in value]
    return value


class LinkDb:
    """client: the client of a boto3 dynamodb resource
    (boto3.resource("dynamodb").meta.client), which takes and answers plain
    python values."""

    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name

    def get(self, pk, sk):
        row = self.client.get_item(TableName=self.table_name, Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")
        return value_plain(row) if row else None

    def put(self, row, cond=None):
        params = {"TableName": self.table_name, "Item": row}
        if cond is not None:
            if cond[0] == "absent":
                params["ConditionExpression"] = "attribute_not_exists(pk)"
            elif cond[0] == "eq":
                params["ConditionExpression"] = "#name = :value"
                params["ExpressionAttributeNames"] = {"#name": cond[1]}
                params["ExpressionAttributeValues"] = {":value": cond[2]}
            else:
                raise ValueError(f"unknown condition: {cond[0]}")
        try:
            self.client.put_item(**params)
        except self.client.exceptions.ConditionalCheckFailedException:
            raise LinkDbConflict()

    def delete(self, pk, sk):
        self.client.delete_item(TableName=self.table_name, Key={"pk": pk, "sk": sk})

    def query(self, pk, sk_prefix=""):
        params = {
            "TableName": self.table_name,
            "KeyConditionExpression": "pk = :pk" + (" AND begins_with(sk, :sk)" if sk_prefix else ""),
            "ExpressionAttributeValues": dict({":pk": pk}, **({":sk": sk_prefix} if sk_prefix else {})),
            "ConsistentRead": True,
        }
        return self._page_all(params)

    def user_key_list(self, user_id):
        params = {
            "TableName": self.table_name,
            "IndexName": INDEX_USER,
            "KeyConditionExpression": "userId = :user",
            "ExpressionAttributeValues": {":user": user_id},
            "ScanIndexForward": False,
        }
        return [(row["pk"], row["sk"]) for row in self._page_all(params)]

    def _page_all(self, params):
        row_list = []
        while True:
            answer = self.client.query(**params)
            row_list.extend(value_plain(row) for row in answer.get("Items", []))
            if "LastEvaluatedKey" not in answer:
                return row_list
            params = dict(params, ExclusiveStartKey=answer["LastEvaluatedKey"])
