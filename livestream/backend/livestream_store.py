# the table of the livestream on aws: the table adapter of the doc storage
# service (storage_db.Db), with one thing more. dynamodb has no number with a
# fraction of the kind python calls float: a price by the hour, a frame rate,
# the load of a machine are written as decimals, and the adapter reads a
# decimal back as a plain number (storage_db.value_plain). the script
# (livestream_service.py) keeps plain python values and knows nothing of this.
#
#   LivestreamDb(client, table_name)    the calls of storage_db.Db
#   value_store(value)                  a value as the table takes it

import math
from decimal import Decimal

from storage_db import Db


def value_store(value):
    """floats -> decimals, all the way down. a number that is none (nan,
    infinity: what a broken report of an engine may hold) is kept as null."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: value_store(one) for key, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [value_store(one) for one in value]
    return value


def action_store(action):
    """one action of a transaction, with what it writes as the table takes it."""
    action = dict(action)
    for key in ("row", "set", "add"):
        if action.get(key) is not None:
            action[key] = value_store(action[key])
    return action


class LivestreamDb(Db):
    def transact(self, action_list):
        super().transact([action_store(action) for action in action_list])

    def batch_put(self, row_list):
        super().batch_put([value_store(row) for row in row_list])
