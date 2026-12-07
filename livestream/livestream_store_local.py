# the livestream provider on this machine, without aws: the script behind the
# frame of a provider, handed stand-ins for everything of a platform. what
# test.py and local_serve.py run, and the proof that the script needs nothing
# of aws.
#
#   provider_local_make(config=None, time_ms_get=None, subsystem_url=URL, launcher=None)
#     -> (provider, resource)
#        provider   aws_utils.service_provider_util.ServiceProvider over the script
#        resource   what the script is handed: db (a table in memory that refuses a
#                   write the table on aws would refuse), launcher
#                   (EngineLocal: no machine behind), edge (a dict), schedule
#                   (what was set, kept), config, engine_file (the real files an
#                   engine is booted with)
#   path_local_add(config)      the modules of the provider importable by their top
#                               level names, as its lambda has them
#
# another sub-project that runs the livestream beside itself imports this
# module with sub_module_load (aws_utils.remote_local_util).

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from config_gen import DIR_BACKEND, PATH_ENGINE_AGENT, PATH_ENGINE_SERVER, config_load, names_build, service_config_build, service_define_path_get

URL_SUBSYSTEM_LOCAL = "http://127.0.0.1:45211"
# where a local run says the edge is: nothing answers there
EDGE_LOCAL = {"domain": "edge.invalid", "url": "https://edge.invalid/", "storeArn": ""}


def path_local_add(config):
    """the backend of this sub-project, the standalone modules of aws_utils
    and of the doc storage service (remote_local_util puts those on the
    path), and service_define.py of react-doc, by their top level names."""
    import aws_utils.remote_local_util  # noqa: F401  for what it puts on the path

    for dir_one in (DIR_BACKEND, service_define_path_get(config).parent):
        if str(dir_one) not in sys.path:
            sys.path.insert(0, str(dir_one))


def db_local_make():
    """the table in memory, which also proves every write: what the script
    writes must be what the table on aws takes once the adapter of aws
    (backend/livestream_store.py) has had it. a value dynamodb has no type
    for raises here, not only on aws."""
    from aws_utils.remote_local_util import LocalDb
    from boto3.dynamodb.types import TypeSerializer
    from livestream_store import action_store

    serializer = TypeSerializer()

    class LocalDbChecked(LocalDb):
        def transact(self, action_list):
            for action in action_list:
                stored = action_store(action)
                for key in ("row", "set", "add"):
                    if stored.get(key) is not None:
                        serializer.serialize(stored[key])
            super().transact(action_list)

    return LocalDbChecked()


def provider_local_make(config=None, time_ms_get=None, subsystem_url=URL_SUBSYSTEM_LOCAL, launcher=None, edge_config=None):
    config = config or config_load()
    path_local_add(config)
    from livestream_edge import EdgeTableLocal
    from livestream_engine import EngineLocal
    from livestream_service import Livestream
    from schedule_once_util import ScheduleOnceMemory
    from service_provider_util import ServiceProvider

    names = names_build(config)
    # a schedule group of this machine: the script then keeps what it would have scheduled
    schedule_config = {"group": names["schedule_group"], "roleArn": "", "targetArn": ""}
    resource = {
        "db": db_local_make(),
        "launcher": launcher if launcher is not None else EngineLocal(time_ms_get),
        "edge": EdgeTableLocal(),
        "schedule": ScheduleOnceMemory(),
        "config": service_config_build(config, names, edge=edge_config or EDGE_LOCAL, subsystem_url=subsystem_url, schedule=schedule_config),
        "engine_file": {
            "agent": PATH_ENGINE_AGENT.read_text(encoding="utf-8"),
            "token": (DIR_BACKEND / "livestream_token.py").read_text(encoding="utf-8"),
            "server": PATH_ENGINE_SERVER.read_text(encoding="utf-8"),
        },
    }
    provider = ServiceProvider(Livestream, lambda: resource, time_ms_get=time_ms_get)
    return provider, resource
