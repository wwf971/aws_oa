# the rows of the storage service in dynamodb: a thin layer that knows
# nothing of spaces, partitions or items. storage_service.py talks to the
# table through these few calls only, so the same service runs against an
# in-memory table in the local test (../test_memory.py has the same calls).
#
# one table, PK pk + SK sk, both texts; what the rows are is in
# ../doc_page_storage_impl.md#the-table.
#
# a row is a plain dict: texts, whole numbers, booleans, bytes, lists of texts.
#
# a write that must happen together is one transaction (transact): a list of
# actions, each with the conditions it needs. when a condition does not hold,
# or another transaction touches the same rows, nothing is written and
# DbConflict says which actions were refused; the caller reads again and
# tries again.
#
#   action   { op: "put", row, cond? }
#            { op: "update", pk, sk, set?: {name: value}, add?: {name: number},
#              remove?: [name], cond? }          the row is made when missing
#            { op: "delete", pk, sk, cond? }
#   cond     a list, all must hold:
#            ("absent",)                    there is no such row
#            ("exists",)                    there is one
#            ("eq", name, value)            its attribute is that value
#            ("le", name, value)            its attribute is at most that number
#            ("absent_or_lt", name, value)  it has no such attribute, or one below the number

from decimal import Decimal

TRANSACT_ACTION_MAX = 100
BATCH_WRITE_MAX = 25
BATCH_GET_MAX = 100


class DbConflict(Exception):
    """a transaction was not applied. index_list: the actions whose condition
    did not hold (empty when the rows were only busy with another transaction)."""

    def __init__(self, index_list):
        super().__init__(f"transaction not applied, conditions refused: {index_list}")
        self.index_list = index_list


def value_plain(value):
    """a value as dynamodb answers it -> plain python (numbers, bytes)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: value_plain(one) for key, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [value_plain(one) for one in value]
    if hasattr(value, "value") and isinstance(getattr(value, "value"), (bytes, bytearray)):
        return bytes(value.value)  # boto3 Binary
    return value


class Db:
    """client: the client of a boto3 dynamodb resource
    (boto3.resource("dynamodb").meta.client), which takes and answers plain
    python values."""

    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name

    # ------------------------------------------------------------------ read

    def get(self, pk, sk):
        """one row, read consistently; None when there is none."""
        row = self.client.get_item(
            TableName=self.table_name, Key={"pk": pk, "sk": sk}, ConsistentRead=True
        ).get("Item")
        return value_plain(row) if row else None

    def batch_get(self, key_list):
        """the rows of [(pk, sk)], read consistently, as { (pk, sk): row };
        a key without a row is left out."""
        row_by_key = {}
        key_unique_list = list(dict.fromkeys(key_list))
        for index in range(0, len(key_unique_list), BATCH_GET_MAX):
            request = {
                self.table_name: {
                    "Keys": [{"pk": pk, "sk": sk} for pk, sk in key_unique_list[index:index + BATCH_GET_MAX]],
                    "ConsistentRead": True,
                }
            }
            while request:
                answer = self.client.batch_get_item(RequestItems=request)
                for row in answer.get("Responses", {}).get(self.table_name, []):
                    row = value_plain(row)
                    row_by_key[(row["pk"], row["sk"])] = row
                request = answer.get("UnprocessedKeys") or None
        return row_by_key

    def query_page(self, pk, sk_prefix, limit=None, cursor=None):
        """one page of the rows of a pk whose sk starts with sk_prefix, in
        sk order: (row list, cursor of the next page or None)."""
        page = self.client.query(**self._query_params(pk, sk_prefix, limit, cursor))
        return [value_plain(row) for row in page.get("Items", [])], page.get("LastEvaluatedKey")

    def query_key_page(self, pk, limit=None, cursor=None):
        """one page of the keys of every row of a pk: ([(pk, sk)], cursor of
        the next page or None). for removing them."""
        params = self._query_params(pk, "", limit, cursor)
        params["ProjectionExpression"] = "pk, sk"
        page = self.client.query(**params)
        return [(row["pk"], row["sk"]) for row in page.get("Items", [])], page.get("LastEvaluatedKey")

    def _query_params(self, pk, sk_prefix, limit, cursor):
        params = {
            "TableName": self.table_name,
            "KeyConditionExpression": "pk = :pk",
            "ExpressionAttributeValues": {":pk": pk},
            "ConsistentRead": True,
        }
        if sk_prefix:
            params["KeyConditionExpression"] += " AND begins_with(sk, :prefix)"
            params["ExpressionAttributeValues"][":prefix"] = sk_prefix
        if limit:
            params["Limit"] = limit
        if cursor:
            params["ExclusiveStartKey"] = cursor
        return params

    def query(self, pk, sk_prefix):
        """every row of a pk whose sk starts with sk_prefix, in sk order."""
        row_list = []
        cursor = None
        while True:
            row_page_list, cursor = self.query_page(pk, sk_prefix, cursor=cursor)
            row_list.extend(row_page_list)
            if not cursor:
                return row_list

    # ----------------------------------------------------------------- write

    def batch_put(self, row_list):
        """rows written without a condition, not together: for rows nothing
        names yet (the bytes of versions, before the write that names them)."""
        self._batch_write([{"PutRequest": {"Item": row}} for row in row_list])

    def batch_delete(self, key_list):
        """rows removed without a condition, not together: for rows nothing
        names any more."""
        self._batch_write([{"DeleteRequest": {"Key": {"pk": pk, "sk": sk}}} for pk, sk in dict.fromkeys(key_list)])

    def _batch_write(self, request_list):
        for index in range(0, len(request_list), BATCH_WRITE_MAX):
            request = {self.table_name: request_list[index:index + BATCH_WRITE_MAX]}
            while request:
                answer = self.client.batch_write_item(RequestItems=request)
                request = answer.get("UnprocessedItems") or None

    def transact(self, action_list):
        """all the actions, or none of them (DbConflict)."""
        if len(action_list) > TRANSACT_ACTION_MAX:
            raise ValueError(f"a transaction holds at most {TRANSACT_ACTION_MAX} actions, got {len(action_list)}")
        try:
            self.client.transact_write_items(
                TransactItems=[self._action_build(action) for action in action_list]
            )
        except self.client.exceptions.TransactionCanceledException as error:
            reason_list = error.response.get("CancellationReasons", [])
            code_list = [reason.get("Code") for reason in reason_list]
            if all(code in ("None", None, "ConditionalCheckFailed", "TransactionConflict") for code in code_list):
                raise DbConflict([index for index, code in enumerate(code_list) if code == "ConditionalCheckFailed"])
            raise
        except self.client.exceptions.TransactionInProgressException:
            raise DbConflict([])

    def _action_build(self, action):
        name_dict = {}
        value_dict = {}

        def name_ref(name):
            name_dict[f"#{name}"] = name
            return f"#{name}"

        def value_ref(value):
            key = f":v{len(value_dict)}"
            value_dict[key] = value
            return key

        cond_text_list = []
        for cond in action.get("cond") or []:
            kind = cond[0]
            if kind == "absent":
                cond_text_list.append("attribute_not_exists(pk)")
            elif kind == "exists":
                cond_text_list.append("attribute_exists(pk)")
            elif kind == "eq":
                cond_text_list.append(f"{name_ref(cond[1])} = {value_ref(cond[2])}")
            elif kind == "le":
                cond_text_list.append(f"{name_ref(cond[1])} <= {value_ref(cond[2])}")
            elif kind == "absent_or_lt":
                cond_text_list.append(
                    f"(attribute_not_exists({name_ref(cond[1])}) OR {name_ref(cond[1])} < {value_ref(cond[2])})"
                )
            else:
                raise ValueError(f"unknown condition: {kind}")

        op = action["op"]
        if op == "put":
            params = {"TableName": self.table_name, "Item": action["row"]}
        else:
            params = {"TableName": self.table_name, "Key": {"pk": action["pk"], "sk": action["sk"]}}
        if op == "update":
            part_list = []
            if action.get("set"):
                part_list.append("SET " + ", ".join(
                    f"{name_ref(name)} = {value_ref(value)}" for name, value in action["set"].items()
                ))
            if action.get("add"):
                part_list.append("ADD " + ", ".join(
                    f"{name_ref(name)} {value_ref(value)}" for name, value in action["add"].items()
                ))
            if action.get("remove"):
                part_list.append("REMOVE " + ", ".join(name_ref(name) for name in action["remove"]))
            params["UpdateExpression"] = " ".join(part_list)
        if cond_text_list:
            params["ConditionExpression"] = " AND ".join(cond_text_list)
        if name_dict:
            params["ExpressionAttributeNames"] = name_dict
        if value_dict:
            params["ExpressionAttributeValues"] = value_dict
        return {{"put": "Put", "update": "Update", "delete": "Delete"}[op]: params}
