# the livestream provider in lambda: the script (livestream_service.Livestream)
# behind the frame of a provider (/aws_utils/service_provider_util.py, zipped
# in beside this file), handed the adapters of aws as its resources.
#
# its events:
#   { kind: "service", op, … }       the backend service subsystem: what the template exposes, a
#                                    hook of an instance, an api call, its health
#                                    (the provider contract; the frame answers)
#   { kind: "livestream", op:        a schedule made when a session began, at its end
#     "sessionEnd", userId,          time: the session is ended and its engine released
#     serviceId, sessionId }         (livestream_service.event_other)
#
# the function has no address of its own: it is invoked by the subsystem (its
# roles are let in by a permission on this function: ../service_register.py)
# and by the scheduler (the role of ../ensure_architect.py).
#
# environment:
#   TABLE_DATA        the table of the service
#   SERVICE_CONFIG    json: the limits, the profiles and regions of the engines, the
#                     edge, where an engine reports, the schedule group
#                     (config_gen.service_config_build)

import json
import os
from pathlib import Path

from livestream_service import Livestream, event_other
from service_provider_util import provider_build

DIR_SELF = Path(__file__).resolve().parent
# what an engine is booted with: files of this zip, written into the boot script as they are
ENGINE_FILE_BY_NAME = {"agent": "engine_agent.py", "token": "livestream_token.py", "server": "engine_server.xml"}


def resource_make():
    """what the script is handed as context.resource: the adapters of aws."""
    import boto3

    from livestream_edge import EdgeTable, edge_client_make
    from livestream_engine import Ec2Launcher
    from livestream_store import LivestreamDb
    from schedule_once_util import ScheduleOnce, ScheduleOnceNone

    config = json.loads(os.environ["SERVICE_CONFIG"])
    return {
        "db": LivestreamDb(boto3.resource("dynamodb").meta.client, os.environ["TABLE_DATA"]),
        "launcher": Ec2Launcher(lambda service, region: boto3.client(service, region_name=region), config["engine"]["namePrefix"]),
        "edge": EdgeTable(edge_client_make(), config["edge"]["storeArn"]),
        "schedule": ScheduleOnce(boto3.client("scheduler"), config["schedule"]) if config.get("schedule") else ScheduleOnceNone(),
        "config": config,
        "engine_file": {name: (DIR_SELF / file_name).read_text(encoding="utf-8") for name, file_name in ENGINE_FILE_BY_NAME.items()},
    }


lambda_handler = provider_build(Livestream, resource_make, event_other=event_other)
