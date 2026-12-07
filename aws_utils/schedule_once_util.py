# something done once at a moment: a schedule of EventBridge Scheduler that
# invokes a function with an input at a time, and is deleted by the scheduler
# after it ran. made at run time by the service that needs it (a session of
# the livestream ended at its end time); the group it lives in and the role it
# invokes with are ensured by scripts (scheduler_util.py).
#
#   ScheduleOnce(client, config)        config: { group, namePrefix, roleArn, targetArn }
#     set(name, time_ms, input_value)   made, or moved to another time
#     delete(name)                      none is left (none there: nothing happens)
#   ScheduleOnceMemory()                the same calls with nothing behind: a test, a
#                                       service run on this machine; it keeps what was
#                                       set, so a test fires one by hand
#   ScheduleOnceNone()                  a deployment without a schedule group: nothing is kept
#
# what a schedule does must never be the only thing that makes it happen: the
# service judges the time itself whenever it is asked (a schedule that was
# never made, or fired late, then changes nothing).
#
# standalone, zipped into lambdas like id_util.py. boto3 is used through the
# client it is handed. /_doc_page_asset/backend/link_scheduler.py is the same
# logic from before it, bound to its one input.

import json
from datetime import datetime, timezone
from pathlib import Path

PATH_SCHEDULE_ONCE_UTIL = Path(__file__).resolve()

RETRY_ATTEMPT_MAX = 2
EVENT_AGE_MAX_SEC = 3600


def schedule_expression_get(time_ms):
    """at(...) of a unix time in milliseconds, in UTC, the second after it:
    what runs then finds the time passed."""
    time_sec = -(-int(time_ms) // 1000)
    return f"at({datetime.fromtimestamp(time_sec, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')})"


class ScheduleOnce:
    """client: boto3.client("scheduler")."""

    def __init__(self, client, config):
        self.client = client
        self.config = config

    def name_get(self, name):
        return f"{self.config['namePrefix']}{name}"

    def set(self, name, time_ms, input_value):
        params = {
            "Name": self.name_get(name),
            "GroupName": self.config["group"],
            "ScheduleExpression": schedule_expression_get(time_ms),
            "ScheduleExpressionTimezone": "UTC",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "ActionAfterCompletion": "DELETE",
            "Target": {
                "Arn": self.config["targetArn"],
                "RoleArn": self.config["roleArn"],
                "Input": json.dumps(input_value),
                "RetryPolicy": {"MaximumRetryAttempts": RETRY_ATTEMPT_MAX, "MaximumEventAgeInSeconds": EVENT_AGE_MAX_SEC},
            },
        }
        try:
            self.client.create_schedule(**params)
        except self.client.exceptions.ConflictException:
            self.client.update_schedule(**params)

    def delete(self, name):
        try:
            self.client.delete_schedule(Name=self.name_get(name), GroupName=self.config["group"])
        except self.client.exceptions.ResourceNotFoundException:
            pass


class ScheduleOnceMemory:
    """what was set, by name: { name: { timeMs, input } }."""

    def __init__(self):
        self.entry_by_name = {}

    def set(self, name, time_ms, input_value):
        self.entry_by_name[name] = {"timeMs": int(time_ms), "input": json.loads(json.dumps(input_value))}

    def delete(self, name):
        self.entry_by_name.pop(name, None)


class ScheduleOnceNone:
    def set(self, name, time_ms, input_value):
        pass

    def delete(self, name):
        pass
