# the decisions of the agent of an engine, without an engine: who is let in
# (admission_decide), when the machine is shut down (deadman_decide), what an
# answer of the provider changes (report_answer_apply), what a report says
# (stat_build), and one round of the agent with stand-ins (Agent.step).
#
#   python3 engine_agent_test.py

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
# on the machine of an engine the token module lies beside the agent; here it is in backend/
sys.path.insert(0, str(DIR_SELF.parent / "backend"))
sys.path.insert(0, str(DIR_SELF))

import engine_agent as agent  # noqa: E402
from livestream_token import key_hash, key_hash_is, secret_make, token_sign, token_verify  # noqa: E402

count = {"ok": 0, "fail": 0}


def check(is_ok, text):
    count["ok" if is_ok else "fail"] += 1
    print(f"  {'ok  ' if is_ok else 'FAIL'} {text}")


KEY = "thekeyofthechannel"
SECRET = "thesecretofthesession"
CONFIG = {
    "serviceId": "w7k2m4q1x8a", "sessionId": "w7k2m4q1x9b", "keyHash": key_hash(KEY), "secret": SECRET,
    "reportToken": "r", "reportUrl": "https://subsystem.example/public/api/call", "reportIntervalSec": 10,
    "timeEndMs": 1000000, "idleStopMinute": 15, "apiPort": 8081, "apiToken": "t", "admissionPort": 8090,
    "app": "app", "stream": "stream", "publicName": "ec2-1-2-3-4.compute.amazonaws.com", "publicIp": "1.2.3.4",
}
TIME_SEC = 1000


def question(direction, url, status="opening", protocol="webrtc"):
    return {"client": {"address": "9.9.9.9", "port": 1}, "request": {"direction": direction, "protocol": protocol, "status": status, "url": url}}


def test_token():
    print("tokens")
    token = token_sign(SECRET, {"k": "play", "e": TIME_SEC + 60, "l": "abc"})
    payload, reason = token_verify(SECRET, token, TIME_SEC, "play")
    check(payload == {"k": "play", "e": TIME_SEC + 60, "l": "abc"} and reason == "", "a token reads back what it says")
    check(token_verify(SECRET, token, TIME_SEC + 60, "play") == (None, "ended"), "a token past its end: ended")
    check(token_verify("another", token, TIME_SEC, "play") == (None, "signature"), "another secret: signature")
    check(token_verify(SECRET, token, TIME_SEC, "pub") == (None, "kind"), "another kind: kind")
    part = token.split(".")
    forged = ".".join([part[0], part[1][:-2] + ("AA" if part[1][-2:] != "AA" else "BB"), part[2]])
    check(token_verify(SECRET, forged, TIME_SEC, "play")[1] == "signature", "a payload changed: signature")
    for bad in ("", "v1", "v1.a", "v2." + part[1] + "." + part[2], "v1..x", None, 5, "x" * 2000):
        check(token_verify(SECRET, bad, TIME_SEC, "play")[0] is None, f"no token: {str(bad)[:12]!r}")
    check(key_hash_is(KEY, key_hash(KEY)) and not key_hash_is(KEY + "x", key_hash(KEY)) and not key_hash_is("", key_hash(KEY)), "the hash of a key holds for that key only")
    check(len(secret_make()) == 32 and secret_make() != secret_make() and secret_make(8).isalnum(), "a secret is random, of the length asked")


def test_admission():
    print("admission")
    decide = lambda body: agent.admission_decide(CONFIG, body, TIME_SEC)  # noqa: E731
    token = token_sign(SECRET, {"k": "play", "e": TIME_SEC + 60})
    check(decide(question("incoming", f"rtmp://h:1935/app/stream?key={KEY}", protocol="rtmp")) == {"allowed": True}, "a sender with the key over rtmp: allowed")
    check(decide(question("incoming", f"http://h:3333/app/stream?direction=whip&key={KEY}")) == {"allowed": True}, "a sender with the key over whip: allowed")
    check(decide(question("incoming", "rtmp://h:1935/app/stream?key=wrong"))["allowed"] is False, "a sender with another key: refused")
    check(decide(question("incoming", "rtmp://h:1935/app/stream"))["allowed"] is False, "a sender without a key: refused")
    check(decide(question("incoming", f"rtmp://h:1935/app/other?key={KEY}"))["allowed"] is False, "a sender to another stream name: refused")
    check(decide(question("incoming", f"rtmp://h:1935/app/stream?t={token}"))["allowed"] is False, "a sender with a viewer's token: refused")
    check(decide(question("outgoing", f"ws://h:3333/app/stream?t={token}")) == {"allowed": True}, "a viewer with a token: allowed")
    check(decide(question("outgoing", f"http://h:3333/app/stream/llhls.m3u8?t={token}", protocol="llhls")) == {"allowed": True}, "a viewer of ll-hls with a token: allowed")
    check(decide(question("outgoing", f"ws://h:3333/app/stream?transport=tcp&t={token}")) == {"allowed": True}, "a viewer with a token and a transport: allowed")
    check(decide(question("outgoing", "ws://h:3333/app/stream"))["allowed"] is False, "a viewer without a token: refused")
    check(decide(question("outgoing", f"ws://h:3333/app/stream?key={KEY}"))["allowed"] is False, "a viewer with the stream key: refused")
    check(decide(question("outgoing", f"ws://h:3333/app/streamx?t={token}"))["allowed"] is False, "a viewer of another stream name: refused")
    ended = token_sign(SECRET, {"k": "play", "e": TIME_SEC - 1})
    check(decide(question("outgoing", f"ws://h:3333/app/stream?t={ended}"))["allowed"] is False, "a viewer with an ended token: refused")
    other = token_sign("another", {"k": "play", "e": TIME_SEC + 60})
    check(decide(question("outgoing", f"ws://h:3333/app/stream?t={other}"))["allowed"] is False, "a viewer with a token of another session: refused")
    check(decide(question("outgoing", "ws://h:3333/app/stream", status="closing")) == {}, "a closing: nothing to decide")
    check(decide(None)["allowed"] is False and decide({})["allowed"] is False and decide(question("sideways", "x"))["allowed"] is False, "what is no question: refused")


def test_signature():
    print("the signature of a question")
    import base64
    import hashlib
    import hmac

    body = b'{"request":{}}'
    signature = base64.urlsafe_b64encode(hmac.new(b"s3", body, hashlib.sha1).digest()).decode("ascii")
    check(agent.signature_is("s3", body, signature), "signed with the secret: holds, with its padding")
    check(agent.signature_is("s3", body, signature.rstrip("=")), "and without")
    check(not agent.signature_is("s3", body + b" ", signature) and not agent.signature_is("other", body, signature) and not agent.signature_is("s3", body, None), "another body, another secret, none: does not")


def test_deadman():
    print("the dead man")
    minute = 60000
    base = {"timeEndMs": 100 * minute, "idleStopMinute": 15, "timeIdleFromMs": 10 * minute, "isLive": False, "command": "run"}
    check(agent.deadman_decide(base, 11 * minute) == (False, ""), "ready for a minute, nobody sends yet: runs")
    check(agent.deadman_decide(base, 25 * minute) == (True, "idle"), "nobody sent for 15 minutes: idle")
    check(agent.deadman_decide(dict(base, isLive=True), 99 * minute) == (False, ""), "somebody sends: runs")
    check(agent.deadman_decide(dict(base, isLive=True), 100 * minute) == (True, "timeUp"), "the end time passed, even while somebody sends: timeUp")
    check(agent.deadman_decide(dict(base, idleStopMinute=0), 99 * minute) == (False, ""), "idleStopMinute 0: never idle")
    check(agent.deadman_decide(dict(base, command="stop"), 11 * minute) == (True, "told"), "told to stop: told")
    check(agent.deadman_decide(dict(base, timeEndMs=0, isLive=True), 10 ** 12) == (False, ""), "no end time said: only the others end it")


def test_report_answer():
    print("the answer of a report")
    watch = {"timeEndMs": 1000, "command": "run"}
    agent.report_answer_apply(watch, {"code": 0, "data": {"command": "run", "timeEndMs": 5000}})
    check(watch == {"timeEndMs": 5000, "command": "run"}, "a later end time is taken")
    for answer in (None, "x", {"code": -3, "message": "no such session"}, {"code": -8, "data": {"command": "stop"}}, {"code": 0}, {"code": 0, "data": {"timeEndMs": 0}}):
        agent.report_answer_apply(watch, answer)
    check(watch == {"timeEndMs": 5000, "command": "run"}, "a refusal, a failure, no answer: nothing changes (never stopped by an error)")
    agent.report_answer_apply(watch, {"code": 0, "data": {"command": "stop"}})
    check(watch["command"] == "stop", "done and stop: stop")


INFO = {"name": "stream", "input": {"sourceType": "Rtmp", "tracks": [
    {"id": 0, "type": "Video", "video": {"codec": "H264", "width": 1280, "height": 720, "framerate": 30.0, "framerateLatest": 29.97, "bitrate": 2441000, "bitrateLatest": 2270000}},
    {"id": 1, "type": "Audio", "audio": {"codec": "AAC", "samplerate": 48000, "channel": 2, "bitrate": 125000, "bitrateLatest": 130000}},
    {"id": 2, "type": "Data"},
]}}
STAT = {"totalConnections": 3, "avgThroughputIn": 2591202, "lastThroughputIn": 334589, "connections": {"webrtc": 2, "llhls": 1}}


def test_stat():
    print("what a report says")
    live = {"isLive": True, "timeLiveStartedMs": 5, "timeLastSenderMs": 9}
    stat = agent.stat_build(CONFIG, INFO, STAT, live, 0.417)
    check(stat["video"] == {"codec": "H264", "width": 1280, "height": 720, "framerate": 29.97} and stat["audio"] == {"codec": "AAC", "samplerate": 48000, "channel": 2}, "the picture and the sound of the sender")
    check(stat["viewerCount"] == 3 and stat["bitrateIn"] == 2400000 and stat["isLive"] and stat["load1"] == 0.42, "viewers, what comes in, the load")
    check(stat["publicName"] == CONFIG["publicName"] and stat["publicIp"] == "1.2.3.4" and stat["timeLiveStartedMs"] == 5 and stat["timeLastSenderMs"] == 9, "how the machine is reached, since when it is live")
    bare = agent.stat_build(CONFIG, {"input": {"tracks": [{"type": "Video", "video": {"codec": "VP8"}}]}}, STAT, live, 0)
    check(bare["bitrateIn"] == 2591202, "tracks that say no bitrate yet: what the engine took in on average")
    idle = agent.stat_build(CONFIG, None, None, {"isLive": False}, 0)
    check(idle["isLive"] is False and idle["video"] is None and idle["audio"] is None and idle["viewerCount"] == 0, "nobody sends: no picture, no sound")


class ApiStand:
    """the REST api of the engine, as a test moves it."""

    def __init__(self):
        self.is_engine_up = False
        self.is_stream = False

    def is_up(self):
        return self.is_engine_up

    def get(self, path):
        if not self.is_engine_up:
            return None
        if path.endswith("/streams"):
            return ["stream"] if self.is_stream else []
        if not self.is_stream:
            return None
        return STAT if "/stats/" in path else INFO


def test_edge():
    print("ready only once the edge sends the channel here")
    minute = 60000
    clock = {"ms": 0}
    sent, through = [], {"is": False}
    api = ApiStand()
    api.is_engine_up = True
    one = agent.Agent(
        dict(CONFIG, timeEndMs=200 * minute, edgeProbeUrl="https://edge.example/e/c/app/stream/llhls.m3u8"), api, time_ms_get=lambda: clock["ms"],
        report=lambda url, body, timeout_sec: sent.append(body) or {"code": 0, "data": {"command": "run"}}, shutdown=lambda is_dry: None, probe=lambda url: through["is"],
    )
    check(one.step() == "" and sent[-1]["params"]["state"] == "booting" and not one.is_ready, "the engine answers, the edge does not send the channel here yet: still booting")
    through["is"] = True
    clock["ms"] = 20000
    check(one.step() == "" and sent[-1]["params"]["state"] == "ready", "the edge sends it here: ready")
    late = agent.Agent(
        dict(CONFIG, timeEndMs=200 * minute, edgeProbeUrl="https://edge.example/x"), api, time_ms_get=lambda: clock["ms"],
        report=lambda url, body, timeout_sec: sent.append(body) or {"code": 0, "data": {"command": "run"}}, shutdown=lambda is_dry: None, probe=lambda url: False,
    )
    late.step()
    clock["ms"] += (agent.EDGE_WAIT_SEC_MAX + 1) * 1000
    check(late.step() == "" and late.is_ready and sent[-1]["params"]["state"] == "ready", "an edge that never sends it: said ready anyway after the longest wait")
    told = agent.Agent(dict(CONFIG, timeEndMs=200 * minute), ApiStand(), time_ms_get=lambda: clock["ms"], report=lambda url, body, timeout_sec: {"code": 0, "data": {"command": "stop"}}, shutdown=lambda is_dry: sent.append("shut"))
    check(told.step() == "told" and sent[-1] == "shut", "a machine told to stop while it boots stops")


def test_agent():
    print("one round after another")
    minute = 60000
    clock = {"ms": 0}
    sent, answer_list, shut = [], [], []
    api = ApiStand()

    def report(url, body, timeout_sec):
        sent.append(body)
        return answer_list.pop(0) if answer_list else {"code": 0, "data": {"command": "run"}}

    one = agent.Agent(dict(CONFIG, timeEndMs=200 * minute), api, time_ms_get=lambda: clock["ms"], report=report, shutdown=lambda is_dry: shut.append(1))
    check(one.step() == "" and len(sent) == 1 and sent[-1]["params"]["state"] == "booting", "the engine does not answer yet: the machine says it is there (booting)")
    clock["ms"] = 2000
    check(one.step() == "" and len(sent) == 1, "and says so again only after its report interval")
    clock["ms"] = 12000
    check(one.step() == "" and len(sent) == 2 and sent[-1]["params"]["state"] == "booting", "which it does")
    api.is_engine_up = True
    clock["ms"] = 1 * minute
    check(one.step() == "" and sent[-1]["params"]["state"] == "ready" and sent[-1]["api"] == "engineReport" and sent[-1]["serviceId"] == CONFIG["serviceId"], "the engine answers: ready is reported, as a call of engineReport of the channel")
    check(sent[-1]["params"]["sessionId"] == CONFIG["sessionId"] and sent[-1]["params"]["token"] == "r" and sent[-1]["params"]["stat"]["isLive"] is False, "with the session, its report token and the stat")
    api.is_stream = True
    clock["ms"] = 2 * minute
    check(one.step() == "" and sent[-1]["params"]["state"] == "live" and sent[-1]["params"]["stat"]["timeLiveStartedMs"] == 2 * minute, "a sender: live, since now")
    clock["ms"] = 60 * minute
    check(one.step() == "" and sent[-1]["params"]["stat"]["timeLiveStartedMs"] == 2 * minute, "an hour of sending: still runs")
    api.is_stream = False
    clock["ms"] = 61 * minute
    check(one.step() == "" and sent[-1]["params"]["state"] == "ready", "the sender left: ready again")
    clock["ms"] = 75 * minute
    check(one.step() == "", "14 minutes without a sender: runs")
    answer_list.append({"code": -3, "message": "no such session"})
    clock["ms"] = 75 * minute + 30000
    check(one.step() == "" and not shut, "a report refused: runs on")
    count_before = len(sent)
    clock["ms"] = 76 * minute
    check(one.step() == "idle" and shut == [1], "15 minutes without a sender: idle, the machine shut down")
    check(len(sent) == count_before + 2 and sent[-1]["params"]["state"] == "stopping" and sent[-1]["params"]["stat"]["stopReason"] == "idle", "after one last report that says stopping and why")

    sent.clear()
    shut.clear()
    told = agent.Agent(dict(CONFIG, timeEndMs=200 * minute), api, time_ms_get=lambda: clock["ms"], report=report, shutdown=lambda is_dry: shut.append(1))
    answer_list.append({"code": 0, "data": {"command": "stop"}})
    check(told.step() == "told" and shut == [1] and sent[-1]["params"]["stat"]["stopReason"] == "told", "the provider answers stop: told")

    shut.clear()
    late = agent.Agent(dict(CONFIG, timeEndMs=80 * minute), api, time_ms_get=lambda: clock["ms"], report=lambda *a: None, shutdown=lambda is_dry: shut.append(1))
    clock["ms"] = 79 * minute
    check(late.step() == "" and not shut, "reports that reach nobody: runs until its own end time")
    clock["ms"] = 80 * minute
    check(late.step() == "timeUp" and shut == [1], "its end time: timeUp")

    shut.clear()
    extended = agent.Agent(dict(CONFIG, timeEndMs=80 * minute, idleStopMinute=0), api, time_ms_get=lambda: clock["ms"], report=lambda *a: {"code": 0, "data": {"command": "run", "timeEndMs": 120 * minute}}, shutdown=lambda is_dry: shut.append(1))
    check(extended.step() == "" and extended.watch["timeEndMs"] == 120 * minute and not shut, "a later end time in the answer of a report: taken before the dead man is asked")


def main():
    for test in (test_token, test_admission, test_signature, test_deadman, test_report_answer, test_stat, test_edge, test_agent):
        test()
    print(f"{count['ok']} ok, {count['fail']} failed")
    return 1 if count["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
