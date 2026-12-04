# the expiry of a link written into its history at the moment it happens
# (../doc/link-contract.md#expiry): one schedule of EventBridge Scheduler per
# link with an end, which invokes the function of the service once, at that
# time, and is deleted by the scheduler after it ran. whether a visitor is
# served never depends on it: the time is judged at every request.
# ../test_memory.py MemoryScheduler has the same calls.
#
#   set(link_id, time_expire_ms)    made, or moved to another time
#   delete(link_id)                 none is left (none there: nothing happens)
#
# a schedule {name prefix}{linkId} in the group of the service; its target is
# the function itself, with the input { kind: "linkExpire", linkId, timeExpireMs }.

import json
from datetime import datetime, timezone

EVENT_KIND_LINK_EXPIRE = "linkExpire"


def schedule_expression_get(time_ms):
    """at(...) of a unix time in milliseconds, in UTC, the second after it:
    the function then finds the time passed."""
    time_sec = -(-int(time_ms) // 1000)
    return f"at({datetime.fromtimestamp(time_sec, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')})"


class SchedulerNone:
    """a deployment whose schedule group is not made (yet): no schedule is
    kept. a link then expires by the clock alone, as it always does, and its
    history says so when the link is next written (link_service.expiry_settle)."""

    def set(self, link_id, time_expire_ms):
        pass

    def delete(self, link_id):
        pass


class Scheduler:
    """client: boto3.client("scheduler"). config: { group, namePrefix,
    roleArn, targetArn } (config_gen.service_config_build, "scheduler")."""

    def __init__(self, client, config):
        self.client = client
        self.config = config

    def name_get(self, link_id):
        return f"{self.config['namePrefix']}{link_id}"

    def set(self, link_id, time_expire_ms):
        params = {
            "Name": self.name_get(link_id),
            "GroupName": self.config["group"],
            "ScheduleExpression": schedule_expression_get(time_expire_ms),
            "ScheduleExpressionTimezone": "UTC",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "ActionAfterCompletion": "DELETE",
            "Target": {
                "Arn": self.config["targetArn"],
                "RoleArn": self.config["roleArn"],
                "Input": json.dumps({"kind": EVENT_KIND_LINK_EXPIRE, "linkId": link_id, "timeExpireMs": int(time_expire_ms)}),
                "RetryPolicy": {"MaximumRetryAttempts": 2, "MaximumEventAgeInSeconds": 3600},
            },
        }
        try:
            self.client.create_schedule(**params)
        except self.client.exceptions.ConflictException:
            self.client.update_schedule(**params)

    def delete(self, link_id):
        try:
            self.client.delete_schedule(Name=self.name_get(link_id), GroupName=self.config["group"])
        except self.client.exceptions.ResourceNotFoundException:
            pass
