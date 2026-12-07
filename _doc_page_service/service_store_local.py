# the backend service subsystem on this machine, without aws: subsystem_local_make() puts
# the subsystem (backend/service_subsystem.py) on a table in memory, with a gate
# that asks providers of this machine. used by the local test (test.py), the
# local server (local_serve.py), and by the sub-projects of providers, which
# run their service behind a subsystem in their own tests (/livestream). it is
# also the proof that service_subsystem.py needs nothing of aws.
#
#   subsystem, db = subsystem_local_make(provider_by_name=None, role_list=None, config_patch=None,
#                                  runner=None, user_get=None, role_list_get=None, shared_config=None,
#                                  time_ms_get=None)
#     provider_by_name   { name: handle }: providers of this machine, each handle(event) -> answer
#                        (ServiceProvider.handle of /aws_utils/service_provider_util.py). a template
#                        is then registered with the binding { kind: "local", name }. more are added
#                        later with subsystem.provider_gate.local_register(name, handle)
#     role_list          not used by the subsystem itself: the roles claims_local_build() gives the
#                        local user when a script does not say (None: none)
#     config_patch       laid over the config of the subsystem (service_config_build of this
#                        sub-project), deep: { "limit": { "accountInstanceCountMax": 3 }, "access": ... }
#     runner             how a job is started: QueueRunner (a test decides when the worker works;
#                        the default) or ThreadRunner (as the worker function does it)
#     user_get(claims)   the profile of a token (the default: an active local account)
#   -> (subsystem, db): the subsystem and its table (LocalDb)
#
#   subsystem_call_local_make(subsystem) -> subsystem_call
#     how a provider of this machine reaches the subsystem at the door between subsystems
#     (ServiceProvider(..., subsystem_call=subsystem_call_local_make(subsystem)))
#   template_register_local(subsystem, name, handle, template=None, use=None) -> the template
#     a provider registered under { kind: "local", name } in one step (the maintenance door)
#   maintain_local(subsystem, method, path, args=None, user_id="") -> the data of the answer, or SystemExit
#
# a script of another sub-project loads this module with that sub-project's
# own config_gen put aside (aws_utils.remote_local_util.sub_module_load):
#
#   store = sub_module_load(DIR_SUBSYSTEM, "service_store_local")
#   subsystem, db = store.subsystem_local_make()
#
# importing it makes importable what a provider needs too: the standalone
# modules of /aws_utils by their top level names (id_util, time_text_util,
# service_provider_util), and service_define.py of react-doc as the module
# "service_define".

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from config_gen import DIR_BACKEND, config_load, react_doc_dir_get, service_config_build  # noqa: E402

from aws_utils import dict_update_deep  # noqa: E402
from aws_utils.remote_local_util import (  # noqa: E402,F401
    USER_ID_LOCAL,
    LocalDb,
    QueueRunner,
    ThreadRunner,
    backend_path_add,
    id_local_make,
    role_list_local_get,
    user_local_build,
)
from aws_utils.remote_local_util import claims_local_build as _claims_local_build  # noqa: E402

from aws_utils.service_register_util import service_define_load  # noqa: E402

backend_path_add(DIR_BACKEND)
# service_define.py of react-doc as the module "service_define", as a lambda has it
service_define_load(react_doc_dir_get(config_load()))

_ROLE_LIST_DEFAULT = []


def claims_local_build(user_id=USER_ID_LOCAL, role_list=None, auth_time_sec=10 ** 9):
    """the claims of a token of a local user: with the roles subsystem_local_make was told, unless said."""
    return _claims_local_build(user_id, list(_ROLE_LIST_DEFAULT) if role_list is None else role_list, auth_time_sec)


def subsystem_local_make(provider_by_name=None, role_list=None, config_patch=None, runner=None, user_get=None, role_list_get=None, shared_config=None, time_ms_get=None):
    """the subsystem over a table in memory -> (subsystem, db). see the top of this file."""
    from service_gate import ProviderGate
    from service_subsystem import ServiceSubsystem

    del _ROLE_LIST_DEFAULT[:]
    _ROLE_LIST_DEFAULT.extend(role_list or [])
    service_config = service_config_build(config_load())
    dict_update_deep(service_config, config_patch or {})
    gate = ProviderGate()
    for name, handle in (provider_by_name or {}).items():
        gate.local_register(name, handle)
    db = LocalDb()
    runner = runner or QueueRunner()
    subsystem = ServiceSubsystem(
        db,
        service_config,
        role_list_get=role_list_get or role_list_local_get,
        user_get=user_get or (lambda claims: user_local_build(claims.get("userId") or USER_ID_LOCAL)),
        id_make=id_local_make,
        runner=runner,
        provider_gate=gate,
        shared_config=shared_config,
        time_ms_get=time_ms_get,
    )
    runner.service = subsystem
    return subsystem, db


def subsystem_call_local_make(subsystem):
    """subsystem_call of a provider of this machine: the door between subsystems of the subsystem, asked directly."""
    return lambda user_id, args, path="/api/call", method="POST": subsystem.request_peer(user_id, method, path, args)[1]


def maintain_local(subsystem, method, path, args=None, user_id=""):
    """one request at the maintenance door of a subsystem of this machine -> its data; SystemExit when refused."""
    _status, answer = subsystem.request_as(user_id, method, path, args or {})
    if answer["code"] != 0:
        raise SystemExit(f"{method} {path} answered {answer['code']}: {answer.get('message')}")
    return answer["data"]


def template_register_local(subsystem, name, handle, template=None, use=None):
    """a provider of this machine registered: its handle under the name, its
    template at the maintenance door -> the template."""
    subsystem.provider_gate.local_register(name, handle)
    args = {"template": dict({"name": name}, **(template or {})), "provider": {"kind": "local", "name": name}}
    if use is not None:
        args["use"] = use
    return maintain_local(subsystem, "POST", "/maintain/template/register", args)["template"]
