# the livestream on this machine, without aws: the backend service subsystem of
# /_doc_page_service in memory with the template "livestream" registered, the
# provider behind it, and an engine that is none. for a look at the console
# (the package in package/, served as a doc page: launch-dev livestream) and
# for developing against the real answers.
#
#   python3 local_serve.py [--port 45211] [--seed] [--engine-delay 4]
#
#   --seed            the local account holds the role of the product, and two channels
#   --engine-delay N  how many seconds after a session began its engine "reports ready"
#
# everything is in memory and gone when this stops. nobody signs in: every
# request is the local account (the status of the subsystem says auth.kind
# "none", so a console asks for no session).
#
# THE ENGINE IS SIMULATED: a session goes starting -> ready by itself, and
# nothing is there to send to or to play (the preview of the console says so).
# what a sender would cause is asked by hand:
#
#   GET /__local/engine?serviceId={channel}&state=live     a sender is taken in
#   GET /__local/engine?serviceId={channel}&state=ready    the sender left
#   GET /__local/engine?serviceId={channel}&state=gone     the machine ended by itself
#
# the real picture and sound are proven on aws: engine_check.py (one engine,
# by hand) and check_deploy.py (the whole deployed service).

import argparse
import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from config_gen import CONFIG_KEY, config_initial_build, config_load, use_build
from livestream_store_local import path_local_add, provider_local_make

PORT_DEFAULT = 45211
ROLE_PRODUCT = "product-livestream"
ROUTE_ENGINE = "/__local/engine"
PROVIDER_NAME = "livestream"


class EngineSimulated:
    """what stands in for the agents of the engines: it reports for a session
    as an agent would, through the route of the subsystem answered to anybody."""

    def __init__(self, subsystem, resource, delay_sec):
        self.subsystem = subsystem
        self.resource = resource
        self.delay_sec = delay_sec
        self.launcher = resource["launcher"]
        self.count_seen = 0

    def report(self, launched, state, **stat):
        spec = launched["spec"]
        _status, answer = self.subsystem.request("POST", "/public/api/call", {}, {
            "serviceId": spec["serviceId"], "api": "engineReport",
            "params": {"sessionId": spec["sessionId"], "token": spec["reportToken"], "state": state, "stat": stat},
        }, None, {})
        return answer

    def boot(self, launched):
        """a machine launched: up after the delay, unless it was ended meanwhile."""
        time.sleep(self.delay_sec)
        instance = self.launcher.instance_by_id[launched["instanceId"]]
        if instance["state"] != "pending":
            return
        described = self.launcher.ready(launched["instanceId"])
        self.report(launched, "ready", publicName=described["publicName"], publicIp=described["publicIp"], isLive=False, viewerCount=0)

    def watch(self):
        """every machine the provider launches is booted in a thread of its own."""
        while True:
            launch_list = self.launcher.launch_list
            for launched in launch_list[self.count_seen:]:
                threading.Thread(target=self.boot, args=(launched,), daemon=True).start()
            self.count_seen = len(launch_list)
            time.sleep(0.2)

    def state_set(self, service_id, state):
        """what a person asks by hand (ROUTE_ENGINE) -> a message."""
        launched = next((one for one in reversed(self.launcher.launch_list) if one["spec"]["serviceId"] == service_id), None)
        if launched is None or self.launcher.instance_by_id[launched["instanceId"]]["state"] != "running":
            return -3, f"the channel {service_id} has no engine running"
        if state == "gone":
            self.launcher.gone(launched["instanceId"])
            return 0, "the machine ended by itself: the next read of the channel closes its session (after the stale interval)"
        if state not in ("live", "ready"):
            return -1, "state is live, ready or gone"
        is_live = state == "live"
        answer = self.report(
            launched, state, isLive=is_live, viewerCount=1 if is_live else 0, bitrateIn=2400000 if is_live else 0,
            video={"codec": "H264", "width": 1280, "height": 720, "framerate": 30} if is_live else None,
            audio={"codec": "OPUS", "samplerate": 48000, "channel": 2} if is_live else None,
        )
        return answer["code"], answer.get("message") or f"the engine of {service_id} reported {state}"


def main():
    parser = argparse.ArgumentParser(description="the livestream on this machine, in memory, with a simulated engine")
    parser.add_argument("--port", type=int, default=PORT_DEFAULT)
    parser.add_argument("--seed", action="store_true", help="the local account holds the role of the product, and two channels")
    parser.add_argument("--engine-delay", type=float, default=4.0, help="seconds until an engine reports ready")
    args = parser.parse_args()

    config = config_load()
    path_local_add(config)
    from aws_utils.remote_local_util import USER_ID_LOCAL, ThreadRunner, claims_local_build, local_serve, sub_module_load

    provider, resource = provider_local_make(config, subsystem_url=f"http://127.0.0.1:{args.port}")
    subsystem_local = sub_module_load(DIR_SELF.parent / "_doc_page_service", "service_store_local")
    runner = ThreadRunner()
    subsystem, _db = subsystem_local.subsystem_local_make(provider_by_name={PROVIDER_NAME: provider.handle}, runner=runner)
    runner.service = subsystem
    template_name = config[CONFIG_KEY]["template_name"]
    _status, registered = subsystem.request_as("", "POST", "/maintain/template/register", {
        "template": {"name": template_name, "kind": "app", "description": "a channel to stream to", "config": config_initial_build(config)},
        "provider": {"kind": "local", "name": PROVIDER_NAME}, "use": use_build(config),
    })
    if registered["code"] != 0:
        raise SystemExit(f"the template was not registered: {registered.get('message')}")
    claims = claims_local_build(USER_ID_LOCAL, [ROLE_PRODUCT] if args.seed else [])
    if args.seed:
        for name in ("Lessons", "Events"):
            _status, made = subsystem.request("POST", "/instance/create", {}, {"templateName": template_name, "name": name}, claims, {})
            print(f"seeded the channel {name}: {made['data']['instance']['serviceId'] if made['code'] == 0 else made.get('message')}")
    else:
        print(f"the local account does not hold the role {ROLE_PRODUCT}: it is shown no template (run with --seed)")

    engine = EngineSimulated(subsystem, resource, args.engine_delay)
    threading.Thread(target=engine.watch, daemon=True).start()

    def route_extra(url, _header_dict):
        if url.path != ROUTE_ENGINE:
            return None
        query = dict(parse_qsl(url.query))
        code, message = engine.state_set(str(query.get("serviceId") or ""), str(query.get("state") or ""))
        return 200 if code == 0 else 400, json.dumps({"code": code, "message": message}).encode("utf-8"), "application/json; charset=utf-8", {}

    print(f"a simulated engine reports ready {args.engine_delay:g} s after a session began; a sender by hand: GET {ROUTE_ENGINE}?serviceId=…&state=live")
    local_serve(subsystem, claims, args.port, [], "the livestream on this machine (the backend service subsystem, the template livestream)", route_extra=route_extra)


if __name__ == "__main__":
    main()
