# the backend service subsystem on this machine, without aws: the same subsystem
# (backend/service_subsystem.py) over a table in memory (service_store_local.py),
# answered over http on the loopback address only. for working on a console,
# and for trying the subsystem: nothing of it lasts longer than the process.
#
#   python3 local_serve.py                    serve on http://127.0.0.1:45207
#   python3 local_serve.py --port 45207
#   python3 local_serve.py --seed             start with something in it: the sample services
#                                             (service_sample.py) registered as templates (an infra
#                                             service "store" the subsystem provisions, the app
#                                             services "todo-list", "profile" and "relay"), and a
#                                             few instances of the local account with todos in them
#
# who is asking: nobody is signed in here. every request is the one local
# user, and GET /status says so (auth.kind "none", any account at every
# level): a page then sends no credential.
#
# the providers are of this machine too: the sample scripts behind the frame
# of a provider (/aws_utils/service_provider_util.py), registered with the
# binding { kind: "local", name }. a provider sub-project serves its own
# service the same way (its local_serve.py loads service_store_local.py of
# this folder).
#
# a page of another origin (the development server of react-doc) may call it:
# cors as the deployed api answers it. the http server itself is the one every
# service of the remote backend is served by on a desk
# (/aws_utils/remote_local_util.py: local_serve).

import argparse
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from service_store_local import ThreadRunner, claims_local_build, subsystem_call_local_make, subsystem_local_make, template_register_local

from service_sample import sample_provider_make, sample_resource_make  # noqa: E402  after the store: it imports service_define

from aws_utils.remote_local_util import local_serve  # noqa: E402

PORT_DEFAULT = 45207
# nobody signs in on this machine: any account at every level
ACCESS_LOCAL = {"use": [{"role": "", "isMfaRequired": False}], "system": [{"role": "", "isMfaRequired": False}]}
# the samples as they are registered: (name, what the registration says, who may use it)
SEED_TEMPLATE_LIST = [
    ("store", {"description": "Items kept for other services: the sample of an infra service", "provision": "auto", "note": "the sample"}, {"audience": "account", "instanceCountMax": 3}),
    ("todo-list", {"description": "Todos kept in the store: the sample of an app service", "note": "the sample"}, {"audience": "account", "instanceCountMax": 5}),
    ("profile", {"description": "The settings of the account: the sample of a service an account has one of", "note": "the sample"}, {"audience": "account"}),
    ("relay", {"description": "Calls other instances: the sample of the door between subsystems", "note": "the sample"}, {"audience": "member", "roleList": ["doc-page-manage"]}),
]


def seed(subsystem):
    """something to look at: the sample templates, and instances of the local account."""
    resource = sample_resource_make()
    for name, template, use in SEED_TEMPLATE_LIST:
        provider = sample_provider_make(name, resource, subsystem_call_local_make(subsystem))
        template_register_local(subsystem, name, provider.handle, template, use)
    claims = claims_local_build()

    def call(method, path, args):
        _status, answer = subsystem.request(method, path, args if method == "GET" else {}, args if method == "POST" else {}, claims, {})
        if answer["code"] != 0:
            raise SystemExit(f"seed: {method} {path} answered {answer}")
        return answer["data"]

    home = call("POST", "/instance/create", {"templateName": "todo-list", "name": "Home", "description": "what is to do at home"})["instance"]
    work = call("POST", "/instance/create", {"templateName": "todo-list", "name": "Work"})["instance"]
    call("POST", "/instance/create", {"templateName": "profile", "config": {"language": "ja"}})
    for service_id, title_list in ((home["serviceId"], ["milk", "the plants", "call the landlord"]), (work["serviceId"], ["the report"])):
        for title in title_list:
            call("POST", "/api/call", {"target": {"serviceId": service_id}, "api": "todoAdd", "params": {"title": title}})
    print(f"seeded: {len(SEED_TEMPLATE_LIST)} templates; the instances Home, Work, Profile and the store the subsystem provisioned")


def args_parse():
    parser = argparse.ArgumentParser(description="the backend service subsystem on this machine, in memory")
    parser.add_argument("--port", type=int, default=PORT_DEFAULT)
    parser.add_argument("--seed", action="store_true", help="start with the sample templates and a few instances")
    return parser.parse_args()


def main():
    args = args_parse()
    subsystem, _db = subsystem_local_make(config_patch={"access": ACCESS_LOCAL}, runner=ThreadRunner())
    if args.seed:
        seed(subsystem)
    local_serve(subsystem, claims_local_build(), args.port, [], "the backend service subsystem of this machine", log_skip_text="/overview")


if __name__ == "__main__":
    main()
