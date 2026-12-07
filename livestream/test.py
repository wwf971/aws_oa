# the test of the livestream on this machine, without aws.
#
#   python3 test.py            the default: every item
#   python3 test.py script     the script (backend/livestream_service.py) behind the frame of a
#                              provider, handed a table, engines, an edge and schedules that are in
#                              memory (livestream_store_local.py): what is declared, a channel, a
#                              session from going on air to going off, what ends a session without
#                              the person (the boot that never reports, the end time, the engine gone,
#                              the schedule, the agent saying it stops), the watch links and their
#                              passcodes, the settings, two channels of one account, the hooks
#   python3 test.py subsystem     the same script registered at the backend service subsystem of this machine
#                              (/_doc_page_service in memory): who may make a channel and how many,
#                              a call through the subsystem as a page and as anybody, an api that is
#                              not answered to the caller, removing a channel on air
#   python3 test.py --clean    nothing to clean: no item makes anything on aws
#
# the deployed service is checked by check_deploy.py (a real engine, a stream
# sent and watched). what an engine does on its machine is tested beside it
# (engine/engine_agent_test.py) and proven by engine_check.py.

import argparse
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import TestFail, check, check_count, step
from config_gen import CONFIG_KEY, config_initial_build, config_load, use_build
from livestream_store_local import path_local_add, provider_local_make

USER_ID = "local0000000user"
USER_ID_OTHER = "local0000other00"
TIME_START_MS = 1796600000000
ROLE_PRODUCT = "product-livestream"
MINUTE_MS = 60 * 1000


class Clock:
    """the time of a test: moved by the test, never by waiting."""

    def __init__(self):
        self.ms = TIME_START_MS

    def get(self):
        return self.ms

    def add(self, **part):
        self.ms += int(part.get("minute", 0)) * MINUTE_MS + int(part.get("second", 0)) * 1000


class Channel:
    """one instance as the subsystem hands it to the provider, and the calls on it."""

    def __init__(self, provider, service_id, name="Channel", config=None, user_id=USER_ID):
        self.provider = provider
        self.user_id = user_id
        self.instance = {
            "serviceId": service_id, "name": name, "kind": "app", "isEnabled": True, "config": dict(config or {}),
            "template": {"templateId": "t0", "name": "livestream", "versionId": "v0"},
            "owner": {"userId": user_id, "userName": "local"}, "timeCreated": TIME_START_MS,
        }

    def caller(self, kind="page"):
        user = {"userId": self.user_id, "userName": "local", "roleList": [ROLE_PRODUCT]} if kind == "page" else None
        return {"kind": kind, "user": user, "clientInstanceId": "", "serviceId": "", "chain": []}

    def event(self, op, **more):
        answer = self.provider.handle(dict({"kind": "service", "op": op, "instance": self.instance, "caller": self.caller(more.pop("callerKind", "page")), "timeZone": "+09"}, **more))
        if set(answer) - {"code", "message", "data"}:
            raise TestFail(f"an answer has another key than code, message, data: {sorted(answer)}")
        return answer

    def hook(self, hook):
        return self.event("hook", hook=hook)

    def call(self, api, params=None, caller_kind="page"):
        return self.event("api", api=api, params=params or {}, callerKind=caller_kind)

    def data(self, api, params=None, caller_kind="page"):
        answer = self.call(api, params, caller_kind)
        if answer["code"] != 0:
            raise TestFail(f"{api} answered {answer['code']}: {answer.get('message')}")
        return answer["data"]

    def get(self):
        return self.data("channelGet")["channel"]


def engine_last(resource):
    return resource["launcher"].launch_list[-1]


def link_of(channel, link_id):
    """a watch link as the channel lists it (the links are listed by their ids, which are random)."""
    return next(one for one in channel.get()["linkList"] if one["linkId"] == link_id)


def report(channel, resource, session_id, state, token=None, **stat):
    """a report of the agent of the engine launched last (its token is what the engine was started with)."""
    token = token if token is not None else engine_last(resource)["spec"]["reportToken"]
    return channel.call("engineReport", {"sessionId": session_id, "token": token, "state": state, "stat": stat}, caller_kind="public")


def on_air_make(channel, resource, state="ready", duration_minute=0):
    """a channel taken on air, its engine reported up -> the session."""
    session = channel.data("sessionStart", {"durationMinute": duration_minute})["session"]
    launched = engine_last(resource)
    described = resource["launcher"].ready(launched["instanceId"])
    answer = report(channel, resource, session["sessionId"], "ready", publicName=described["publicName"], publicIp=described["publicIp"])
    check(answer["code"] == 0 and answer["data"]["command"] == "run", "the engine reports ready and is told to go on")
    if state == "live":
        report(channel, resource, session["sessionId"], "live", isLive=True, viewerCount=0, bitrateIn=2400000)
    return session


# ------------------------------------------------------------------ the script


def test_script():
    from decimal import Decimal

    from livestream_store import value_store
    from livestream_token import key_hash, token_verify

    step("what the table on aws takes")
    stored = value_store({"price": 0.0216, "stat": {"framerate": 29.97, "list": [1, 2.5, float("nan")]}, "isOpen": True, "count": 3})
    check(stored == {"price": Decimal("0.0216"), "stat": {"framerate": Decimal("29.97"), "list": [1, Decimal("2.5"), None]}, "isOpen": True, "count": 3}, "a number with a fraction is written as a decimal; one that is no number as null")

    config = config_load()
    clock = Clock()
    provider, resource = provider_local_make(config, clock.get)
    launcher, edge, schedule, db = resource["launcher"], resource["edge"], resource["schedule"], resource["db"]
    limit = resource["config"]["limit"]

    step("what the script declares")
    declared = provider.handle({"kind": "service", "op": "expose"})["data"]
    api_by_name = {one["name"]: one for one in declared["expose"]["apiList"]}
    check({"channelGet", "sessionStart", "sessionStop", "previewGet", "linkCreate", "watchEnter", "engineReport"} <= set(api_by_name), "its apis are declared")
    check(api_by_name["watchEnter"]["callerKindList"] == ["public"] and api_by_name["engineReport"]["callerKindList"] == ["public"], "two apis are answered to anybody, and to nobody else")
    check("public" not in api_by_name["sessionStart"]["callerKindList"], "going on air is never answered to anybody")
    check(declared["expose"]["instance"]["mode"] == "multiple", "an account may hold several channels")
    check({one["key"] for one in declared["expose"]["configDefineList"]} == {"profile", "region", "durationMinute", "idleStopMinute", "isLlhlsOn"}, "the settings of a channel are its config")

    step("a channel: made with a key of its own")
    channel = Channel(provider, "chan0000001", "Studio A", config_initial_build(config))
    check(channel.hook("onCreate")["code"] == 0, "onCreate makes the channel")
    held = channel.get()
    check(held["name"] == "Studio A" and held["state"] == "offline" and not held["isOnAir"] and held["session"] is None, "it is off air")
    check(held["setting"]["profile"] == "passthrough" and held["setting"]["region"] == config[CONFIG_KEY]["engine"]["region_list"][0], "its settings are those of the deployment")
    check(len(held["option"]["profileList"]) == 2 and held["option"]["regionList"] == config[CONFIG_KEY]["engine"]["region_list"], "it says what it may be set to")
    key = channel.data("streamKeyGet")["key"]
    check(len(key) == 24 and held["keyHint"] == key[-4:], "the key is shown on request; a listing holds its hint only")
    check("{stream key}" in held["ingest"]["whip"]["url"] and key not in str(held), "a listing never holds the key")
    check(held["ingest"]["whip"]["url"].startswith("https://edge.invalid/e/chan0000001/app/stream?direction=whip") and held["ingest"]["rtmp"] is None, "the WHIP address is the edge's; RTMP is only there on air")
    rotated = channel.data("streamKeyRotate")
    check(rotated["key"] != key and channel.data("streamKeyGet")["key"] == rotated["key"], "a new key replaces the old one")
    key = rotated["key"]

    step("going on air: an engine is started")
    session = channel.data("sessionStart")["session"]
    launched = engine_last(resource)
    spec = launched["spec"]
    check(session["state"] == "starting" and session["isOpen"], "the session is starting")
    check(spec["keyHash"] == key_hash(key) and "key" not in spec, "the engine is handed the hash of the key, never the key")
    check(spec["instanceType"] == "t4g.small" and spec["region"] == held["setting"]["region"], "the machine of the profile, in the region of the channel")
    check(spec["reportUrl"] == "http://127.0.0.1:45211/public/api/call" and spec["serviceId"] == "chan0000001", "it is told where to report")
    check(spec["timeEndMs"] == TIME_START_MS + 120 * MINUTE_MS and spec["idleStopMinute"] == 15, "and when to end by itself")
    check(isinstance(launched["userData"], (bytes, bytearray)) and 0 < len(launched["userData"]) < 16384, f"its boot script fits what ec2 takes ({len(launched['userData'])} bytes)")
    check(schedule.entry_by_name[session["sessionId"]]["timeMs"] == spec["timeEndMs"], "a schedule is set at the end time")
    check(schedule.entry_by_name[session["sessionId"]]["input"] == {"kind": "livestream", "op": "sessionEnd", "userId": USER_ID, "serviceId": "chan0000001", "sessionId": session["sessionId"]}, "naming the session it ends")
    refused = channel.call("sessionStart")
    check(refused["code"] == -2 and refused["data"]["reason"] == "onAir", "a channel on air is not started twice: -2")
    check(channel.data("previewGet") == {"state": "starting", "sourceList": [], "timeExpire": "", "timeExpireMs": 0}, "nothing is played while the engine boots")

    step("the engine reports: the channel is reached at the edge")
    wrong = report(channel, resource, session["sessionId"], "ready", token="not-the-token")
    check(wrong["code"] == -8 and wrong["data"]["reason"] == "reportRefused", "a report without the token of the session: -8")
    check(edge.get("chan0000001") is None, "and nothing is written for it")
    described = launcher.ready(launched["instanceId"])
    check(spec["edgeProbeUrl"] == "https://edge.invalid/e/chan0000001/app/stream/llhls.m3u8", "the engine is told where to ask the edge whether it sends the channel there")
    booting = report(channel, resource, session["sessionId"], "booting", publicName=described["publicName"], publicIp=described["publicIp"])
    check(booting["data"]["command"] == "run" and edge.get("chan0000001") == {"d": described["publicName"], "p": 3333}, "the machine says how it is reached while it boots: the edge is told at once")
    check(channel.get()["state"] == "starting", "and the session is still starting")
    answer = report(channel, resource, session["sessionId"], "ready", publicName=described["publicName"], publicIp=described["publicIp"])
    check(answer["data"] == {"command": "run", "timeEndMs": spec["timeEndMs"]}, "the engine is told to go on, until the end time")
    check(edge.get("chan0000001") == {"d": described["publicName"], "p": 3333}, "the edge sends the channel to the engine")
    held = channel.get()
    check(held["state"] == "ready" and held["session"]["engine"]["publicName"] == described["publicName"], "the channel is ready")
    check(held["ingest"]["rtmp"]["server"] == f"rtmp://{described['publicName']}:1935/app" and held["ingest"]["rtmp"]["streamKey"] == "stream?key={stream key}", "RTMP goes straight to the machine")
    preview = channel.data("previewGet")
    check([one["kind"] for one in preview["sourceList"]] == ["webrtc", "llhls"], "the preview has WebRTC first, LL-HLS after")
    token = preview["sourceList"][0]["url"].split("?t=")[1]
    check(preview["sourceList"][0]["url"].startswith("wss://edge.invalid/e/chan0000001/app/stream?t="), "through the edge")
    session_row = db.query(f"u#{USER_ID}", "session#chan0000001#")[0]
    payload, reason = token_verify(session_row["secret"], token, clock.ms // 1000, "play")
    check(payload is not None and payload["e"] == (clock.ms + 10 * MINUTE_MS) // 1000, f"its token is one the engine lets in, for ten minutes ({reason})")
    check(token_verify(session_row["secret"], token, clock.ms // 1000 + 601, "play")[0] is None, "and no longer")

    step("a sender is taken in: the channel is live")
    report(channel, resource, session["sessionId"], "live", isLive=True, viewerCount=2, bitrateIn=2400000.5, load1=0.42, video={"codec": "H264", "width": 1280, "height": 720, "framerate": 29.97})
    held = channel.get()
    check(held["state"] == "live" and held["session"]["stat"]["viewerCount"] == 2 and held["session"]["stat"]["video"]["height"] == 720, "what flows is kept with the session")
    check(held["session"]["stat"]["video"]["framerate"] == 29.97 and held["session"]["stat"]["load1"] == 0.42, "numbers with a fraction too (a frame rate, a load)")
    check([one["state"] for one in held["session"]["stateList"]] == ["starting", "ready", "live"], "its state is its history")
    check(held["session"]["stateList"][0]["time"].endswith("+09"), "every time is answered with its zone")
    report(channel, resource, session["sessionId"], "ready", isLive=False, viewerCount=0)
    check(channel.get()["state"] == "ready", "the sender left: ready again")
    report(channel, resource, session["sessionId"], "live", isLive=True, viewerCount=1)

    step("watch links: viewers let in without an account")
    link = channel.data("linkCreate")["link"]
    link_second = channel.data("linkCreate", {"passcode": "open-sesame", "expireHour": 2})["link"]
    check(link["name"] == "Link" and link_second["name"] == "Link 2" and len(link["linkId"]) == 16, "a link is made at once, with a name of its own")
    check(link["url"] == f"https://edge.invalid/watch/?c=chan0000001&l={link['linkId']}", "its address is the watch page of the edge")
    entered = channel.data("watchEnter", {"linkId": link["linkId"]}, caller_kind="public")
    check(entered["title"] == "Studio A" and entered["state"] == "live" and len(entered["sourceList"]) == 2, "a viewer is told what plays, and where")
    payload, _reason = token_verify(session_row["secret"], entered["sourceList"][0]["url"].split("?t=")[1], clock.ms // 1000, "play")
    check(payload is not None and payload["l"] == link["linkId"], "the token of a viewer says the link it came by")
    check(link_of(channel, link["linkId"])["enterCount"] == 1, "and the link counts it")
    check(channel.call("watchEnter", {"linkId": "0000000000000000"}, caller_kind="public")["code"] == -3, "a link that is none: -3")
    need = channel.call("watchEnter", {"linkId": link_second["linkId"]}, caller_kind="public")
    check(need["code"] == -8 and need["data"]["reason"] == "passcodeRequired", "a link with a passcode asks it")
    for _index in range(int(limit["passcodeFailMax"]) - 1):
        wrong = channel.call("watchEnter", {"linkId": link_second["linkId"], "passcode": "guess"}, caller_kind="public")
    check(wrong["code"] == -8 and wrong["data"]["reason"] == "passcodeWrong", "a wrong passcode: -8")
    channel.call("watchEnter", {"linkId": link_second["linkId"], "passcode": "guess"}, caller_kind="public")
    locked = channel.call("watchEnter", {"linkId": link_second["linkId"], "passcode": "open-sesame"}, caller_kind="public")
    check(locked["code"] == -8 and locked["data"]["reason"] == "locked", "too many wrong ones close the link for a while, the right one too")
    clock.add(minute=int(limit["passcodeLockMinute"]) + 1)
    report(channel, resource, session["sessionId"], "live", isLive=True, viewerCount=1)
    check(channel.data("watchEnter", {"linkId": link_second["linkId"], "passcode": "open-sesame"}, caller_kind="public")["state"] == "live", "after that while the passcode lets in")
    channel.data("linkUpdate", {"linkId": link["linkId"], "name": "Students", "isEnabled": False})
    check(channel.call("watchEnter", {"linkId": link["linkId"]}, caller_kind="public")["code"] == -3, "a link turned off lets nobody in: -3, as one that is none")
    check(link_of(channel, link["linkId"])["name"] == "Students", "a link is renamed")
    clock.add(minute=125)
    check(channel.call("watchEnter", {"linkId": link_second["linkId"], "passcode": "open-sesame"}, caller_kind="public")["code"] == -3, "a link past its end: -3")
    check(channel.data("linkRemove", {"linkId": link_second["linkId"]}) == {"linkId": link_second["linkId"]} and len(channel.get()["linkList"]) == 1, "a link is removed")

    step("the end time passed while nobody asked: the next read closes the session")
    held = channel.get()
    check(held["state"] == "offline" and held["sessionLast"]["endReason"] == "timeUp", "the session ended as timeUp")
    check(launcher.describe(spec["region"], launched["instanceId"])["state"] == "terminated", "its engine is terminated")
    check(edge.get("chan0000001") is None and session["sessionId"] not in schedule.entry_by_name, "its edge entry and its schedule are gone")
    late = report(channel, resource, session["sessionId"], "live", isLive=True)
    check(late["code"] == 0 and late["data"]["command"] == "stop", "an engine reporting for an ended session is told to stop")

    step("a later end, and going off air")
    session = on_air_make(channel, resource, "live", duration_minute=30)
    launched = engine_last(resource)
    extended = channel.data("sessionExtend", {"minute": 30})["session"]
    check(extended["timeEndPlannedMs"] == session["timeEndPlannedMs"] + 30 * MINUTE_MS, "the end is thirty minutes later")
    check(schedule.entry_by_name[session["sessionId"]]["timeMs"] == extended["timeEndPlannedMs"], "and so is its schedule")
    check(report(channel, resource, session["sessionId"], "live", isLive=True)["data"]["timeEndMs"] == extended["timeEndPlannedMs"], "the engine learns it with its next report")
    over = channel.call("sessionExtend", {"minute": int(limit["sessionMinuteMax"])})
    check(over["code"] == -10 and over["data"]["limit"] == "sessionMinuteMax", "a session is not extended beyond the longest allowed: -10")
    clock.add(minute=20)
    stopped = channel.data("sessionStop")["session"]
    check(stopped["state"] == "ended" and stopped["endReason"] == "stopped" and not stopped["isOpen"], "the session is ended by the person")
    check(stopped["durationMs"] == 20 * MINUTE_MS and stopped["costAboutUsd"] == round(0.0216 * 20 / 60, 4), "it says how long it lasted and about what it cost")
    check(launcher.describe(launched["spec"]["region"], launched["instanceId"])["state"] == "terminated" and edge.get("chan0000001") is None, "the engine is released")
    check(channel.call("sessionStop")["code"] == -2, "a channel off air is not stopped: -2")
    check(channel.data("sessionList")["sessionCount"] == 2, "the channel keeps its sessions")

    step("what ends a session without the person")
    session = channel.data("sessionStart")["session"]
    launched = engine_last(resource)
    clock.add(minute=int(resource["config"]["session"]["bootTimeoutMinute"]) + 1)
    held = channel.get()
    check(held["state"] == "offline" and held["sessionLast"]["state"] == "failed" and held["sessionLast"]["endReason"] == "bootFailed", "an engine that never reports: the session fails")
    check(launcher.describe(launched["spec"]["region"], launched["instanceId"])["state"] == "terminated", "and its machine is terminated")

    session = on_air_make(channel, resource)
    launched = engine_last(resource)
    launcher.gone(launched["instanceId"])
    clock.add(second=int(resource["config"]["session"]["reportStaleSec"]) + 1)
    check(channel.get()["sessionLast"]["endReason"] == "engineGone", "an engine that is gone and reports no more: the session is closed")

    session = on_air_make(channel, resource)
    from livestream_service import event_other

    early = event_other(schedule.entry_by_name[session["sessionId"]]["input"], provider)
    check(early == {"code": 0, "data": {"isEnded": False}} and channel.get()["isOnAir"], "a schedule firing before the end time ends nothing")
    clock.add(minute=120)
    fired = event_other(schedule.entry_by_name[session["sessionId"]]["input"], provider)
    check(fired == {"code": 0, "data": {"isEnded": True}}, "the schedule at the end time ends the session")
    check(db.query(f"u#{USER_ID}", f"session#chan0000001#{session['sessionId']}")[0]["endReason"] == "timeUp", "as timeUp")
    check(event_other({"kind": "other"}, provider) is None, "an event that is none of the livestream is not answered")

    session = on_air_make(channel, resource)
    said = report(channel, resource, session["sessionId"], "stopping", stopReason="idle")
    check(said["data"]["command"] == "stop" and channel.get()["sessionLast"]["endReason"] == "idle", "the agent saying it stops for silence: the session ends as idle")

    step("the settings of a channel")
    odd = Channel(provider, "chan0000002", "Studio B", {"profile": "nope", "region": "mars-1"})
    odd.hook("onCreate")
    held = odd.get()
    check({one["key"] for one in held["settingProblemList"]} == {"profile", "region"}, "a setting the deployment has not is said")
    refused = odd.call("sessionStart")
    check(refused["code"] == -1 and refused["data"]["reason"] == "settingInvalid", "and nothing is started with it: -1")
    odd.instance["config"] = {"profile": "transcode-720p", "region": "us-east-1", "durationMinute": 45, "idleStopMinute": 5, "isLlhlsOn": False}
    session = on_air_make(odd, resource)
    spec = engine_last(resource)["spec"]
    check(spec["instanceType"] == "c7g.large" and spec["region"] == "us-east-1" and spec["profile"]["video"]["height"] == 720, "the profile and the region of the channel decide the machine")
    check(spec["timeEndMs"] == clock.ms + 45 * MINUTE_MS and spec["idleStopMinute"] == 5 and spec["isLlhlsOn"] is False, "its own session length and silence")
    check([one["kind"] for one in odd.data("previewGet")["sourceList"]] == ["webrtc"], "LL-HLS turned off is not offered")

    step("two channels of one account are served independently")
    on_air_make(channel, resource)
    check(len([one for region in ("ap-northeast-1", "us-east-1") for one in launcher.list(region)]) == 2, "two engines run, one each")
    check(channel.data("streamKeyGet")["key"] != odd.data("streamKeyGet")["key"], "each has its own key")
    odd.data("sessionStop")
    check(channel.get()["isOnAir"] and not odd.get()["isOnAir"], "stopping one leaves the other on air")
    health = channel.event("health")["data"]
    check(health["health"] == "healthy" and len(health["resourceList"]) == 1 and health["resourceList"][0]["kind"] == "engine", "a channel on air says the engine it holds")
    check(odd.event("health")["data"]["resourceList"] == [], "a channel off air holds nothing that costs")

    step("a channel disabled or removed: nothing of it is left")
    launched = engine_last(resource)
    check(channel.hook("onStop")["code"] == 0 and not channel.get()["isOnAir"], "onStop ends the session on air")
    check(launcher.describe(launched["spec"]["region"], launched["instanceId"])["state"] == "terminated", "and its engine")
    check(channel.hook("onStop")["code"] == 0, "onStop of a channel off air is done")
    check(channel.hook("onDestroy")["code"] == 0 and odd.hook("onDestroy")["code"] == 0, "onDestroy removes what was kept")
    check(db.query(f"u#{USER_ID}", "") == [], "no row of the account is left")
    check(channel.call("channelGet")["code"] == -3, "a channel that is gone: -3")
    check(channel.hook("onDestroy")["code"] == 0, "onDestroy of a channel already empty is done")
    check(all(not launcher.list(region) for region in ("ap-northeast-1", "us-east-1")), "no engine is left running")

    step("a channel keeps its latest sessions only")
    limit_before = limit["sessionKeepMax"]
    limit["sessionKeepMax"] = 2
    channel.hook("onCreate")
    for _index in range(4):
        on_air_make(channel, resource)
        channel.data("sessionStop")
    check(channel.data("sessionList")["sessionCount"] == 2, "the oldest are dropped")
    limit["sessionKeepMax"] = limit_before
    channel.hook("onDestroy")


# ------------------------------------------------------- through the subsystem


class Page:
    """requests of one account at the subsystem, as a page sends them."""

    def __init__(self, subsystem, claims):
        self.subsystem = subsystem
        self.claims = claims

    def call(self, method, path, args=None):
        args = args or {}
        _http_status, answer = self.subsystem.request(method, path, args if method == "GET" else {}, args if method == "POST" else {}, self.claims, {})
        if set(answer) - {"code", "message", "data"}:
            raise TestFail(f"an answer has another key than code, message, data: {sorted(answer)}")
        return answer

    def data(self, method, path, args=None):
        answer = self.call(method, path, args)
        if answer["code"] != 0:
            raise TestFail(f"{method} {path} answered {answer['code']}: {answer.get('message')}")
        return answer["data"]

    def api(self, service_id, api, params=None):
        return self.call("POST", "/api/call", {"target": {"serviceId": service_id}, "api": api, "params": params or {}})


def test_subsystem():
    from aws_utils.remote_local_util import claims_local_build, sub_module_load

    config = config_load()
    clock = Clock()
    provider, resource = provider_local_make(config, clock.get)
    subsystem_local = sub_module_load(DIR_SELF.parent / "_doc_page_service", "service_store_local")
    subsystem, _db = subsystem_local.subsystem_local_make(provider_by_name={"livestream": provider.handle})
    template_name = config[CONFIG_KEY]["template_name"]

    step("the template registered at the subsystem")
    _status, registered = subsystem.request_as("", "POST", "/maintain/template/register", {
        "template": {"name": template_name, "kind": "app", "description": "a channel to stream to", "config": config_initial_build(config)},
        "provider": {"kind": "local", "name": "livestream"}, "use": use_build(config),
    })
    check(registered["code"] == 0 and registered["data"]["isNew"], f"the subsystem asks the provider what it exposes and keeps it ({registered.get('message', '')})")
    template = registered["data"]["template"]
    check(template["expose"]["instance"]["mode"] == "multiple" and template["use"]["audience"] == "member", "with who may use it as the config says")

    step("who may make a channel")
    stranger = Page(subsystem, claims_local_build(USER_ID_OTHER, []))
    check(stranger.data("GET", "/registry")["templateList"] == [], "an account without the role of the product is not shown the template")
    refused = stranger.call("POST", "/instance/create", {"templateName": template_name})
    check(refused["code"] == -8 and refused["data"]["reason"] == "audience", "and makes no channel: -8 audience")
    page = Page(subsystem, claims_local_build(USER_ID, [ROLE_PRODUCT]))
    shown = page.data("GET", "/registry")["templateList"]
    check(len(shown) == 1 and shown[0]["usage"] == {"isAllowed": True, "instanceCount": 0, "instanceCountMax": 3}, "an account holding the role is, with how many it may hold")

    step("channels made at the subsystem, each a channel at the provider")
    first = page.data("POST", "/instance/create", {"templateName": template_name})["instance"]
    second = page.data("POST", "/instance/create", {"templateName": template_name, "name": "Lessons"})["instance"]
    check(first["name"] == "Channel" and second["name"] == "Lessons" and first["config"] == config_initial_build(config), "made at once, named as the service calls an instance, with the settings of the deployment")
    held = page.api(first["serviceId"], "channelGet")
    check(held["code"] == 0 and held["data"]["channel"]["name"] == "Channel" and held["data"]["channel"]["state"] == "offline", "a call through the subsystem reaches the channel")
    page.data("POST", "/instance/create", {"templateName": template_name})
    over = page.call("POST", "/instance/create", {"templateName": template_name})
    check(over["code"] == -10 and over["data"]["limit"] == "instanceCountMax", "no more channels than the template allows: -10")

    step("who an api is answered to")
    check(page.api(first["serviceId"], "watchEnter", {"linkId": "0000000000000000"})["code"] == -8, "an api answered to anybody only is not answered to a page: -8")
    _status, public = subsystem.request("POST", "/public/api/call", {}, {"serviceId": first["serviceId"], "api": "sessionStart", "params": {}}, None, {})
    check(public["code"] == -8 and public["data"]["reason"] == "callerNotAllowed", "going on air is not answered to anybody: -8")
    check(stranger.api(first["serviceId"], "channelGet")["code"] == -3, "another account does not reach the channel: -3")

    step("on air through the subsystem, a viewer and the engine through the route answered to anybody")
    started = page.api(first["serviceId"], "sessionStart", {"durationMinute": 60})
    check(started["code"] == 0 and started["data"]["session"]["state"] == "starting", "the channel goes on air")
    launched = engine_last(resource)
    described = resource["launcher"].ready(launched["instanceId"])
    _status, said = subsystem.request("POST", "/public/api/call", {}, {"serviceId": first["serviceId"], "api": "engineReport", "params": {
        "sessionId": started["data"]["session"]["sessionId"], "token": launched["spec"]["reportToken"], "state": "live",
        "stat": {"publicName": described["publicName"], "publicIp": described["publicIp"], "isLive": True},
    }}, None, {})
    check(said["code"] == 0 and said["data"]["command"] == "run", "the engine reports without an account, by its token")
    link = page.api(first["serviceId"], "linkCreate")["data"]["link"]
    _status, entered = subsystem.request("POST", "/public/api/call", {}, {"serviceId": first["serviceId"], "api": "watchEnter", "params": {"linkId": link["linkId"]}}, None, {})
    check(entered["code"] == 0 and entered["data"]["state"] == "live" and entered["data"]["title"] == "Channel", "a viewer is let in by a link, without an account")
    asked = page.data("GET", "/instance/get", {"serviceId": first["serviceId"], "isHealthAsked": "true"})["instance"]
    check(asked["health"] == "healthy" and "on air" in asked["healthMessage"], "the subsystem asks the channel its health")

    step("a rename and a setting at the subsystem reach the channel")
    page.data("POST", "/instance/update", {"serviceId": second["serviceId"], "name": "Evening lessons", "config": dict(second["config"], durationMinute=45)})
    held = page.api(second["serviceId"], "channelGet")["data"]["channel"]
    check(held["name"] == "Evening lessons" and held["setting"]["durationMinute"] == 45, "the next call is handed them")

    step("a channel on air removed: its engine is released first")
    check(page.data("POST", "/instance/delete", {"serviceId": first["serviceId"]}) == {"serviceId": first["serviceId"]}, "the instance is removed")
    check(resource["launcher"].describe(launched["spec"]["region"], launched["instanceId"])["state"] == "terminated", "its engine is terminated")
    check(resource["db"].query(f"u#{USER_ID}", f"session#{first['serviceId']}#") == [] and resource["edge"].get(first["serviceId"]) is None, "nothing of it is kept")
    check(page.api(first["serviceId"], "channelGet")["code"] == -3, "and it is reached no more")
    check(len(page.data("GET", "/registry")["instanceList"]) == 2, "the other channels stay")


ITEM_DICT = {"script": test_script, "subsystem": test_subsystem}


def main():
    parser = argparse.ArgumentParser(description="the test of the livestream on this machine")
    parser.add_argument("item", nargs="?", default="all", choices=["all"] + list(ITEM_DICT))
    parser.add_argument("--clean", action="store_true", help="nothing to clean: no item makes anything on aws")
    args = parser.parse_args()
    if args.clean:
        print("nothing to clean: the test runs in memory. engines of the deployment left running: python3 check_deploy.py --clean")
        return 0
    path_local_add(config_load())
    try:
        for name, run in ITEM_DICT.items():
            if args.item in ("all", name):
                run()
    except TestFail as error:
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    print(f"\nall {check_count()} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
