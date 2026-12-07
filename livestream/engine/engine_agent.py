#!/usr/bin/env python3
# the agent of an engine: the one program of ours on the machine of a session
# (../livestream_impl.md#the-engine). three jobs in one process, standard
# library only (the python of amazon linux 2023, nothing installed):
#
#   admission   OvenMediaEngine asks it before a sender is taken in or a viewer
#               plays (its AdmissionWebhooks, on the machine itself). the agent
#               decides from what the machine was started with, and asks nobody
#   reporter    says how the engine is to the provider every few seconds (an
#               api answered to anybody, proved by the report token of the
#               session), and reads what it should do in the answer
#   dead man    shuts the machine down when its end time passed, when no sender
#               was there for too long, or when it was told to: a machine that
#               shuts down terminates, so an engine is never left running
#
# START READING HERE: admission_decide() and deadman_decide(), the two
# decisions, both without a clock or a socket of their own (engine_agent_test.py
# runs them); then Agent.step(), one round of the reporter.
#
#   python3 engine_agent.py [--config /opt/livestream/engine.json] [--dry]
#
# the config is ONE json file the boot script wrote:
#   serviceId, sessionId         the channel and its session
#   keyHash                      sha256 of the stream key: what a sender proves itself with
#   secret                       what the tokens of viewers are signed with
#   reportToken, reportUrl, reportIntervalSec
#   timeEndMs, idleStopMinute    the dead man
#   apiPort, apiToken            the REST api of the engine on this machine
#   admissionPort                where the engine asks
#   admissionHost?               127.0.0.1 when absent (a run in docker on a desk: 0.0.0.0)
#   admissionSecret?             what the engine signs its questions with (X-OME-Signature)
#   app, stream                  the one application and the one stream name of the engine
#   publicName, publicIp         how the machine is reached, as it read them itself
#   edgeProbeUrl?                an address of this channel at the edge: "ready" is said only
#                                once the edge sends it here (see Agent.edge_is_through)
#
# --dry: nothing is shut down (a run on a desk); what would be is said.

import argparse
import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from livestream_token import TOKEN_KIND_PLAY, key_hash_is, token_verify  # noqa: E402  the file beside this one

CONFIG_PATH_DEFAULT = "/opt/livestream/engine.json"
ADMISSION_PATH = "/admission"
ADMISSION_HOST_DEFAULT = "127.0.0.1"
VHOST_NAME = "default"

DIRECTION_INCOMING = "incoming"   # a sender
DIRECTION_OUTGOING = "outgoing"   # a viewer
STATUS_CLOSING = "closing"

STATE_BOOTING = "booting"
STATE_READY = "ready"
STATE_LIVE = "live"
STATE_STOPPING = "stopping"

STOP_REASON_TIME_UP = "timeUp"
STOP_REASON_IDLE = "idle"
STOP_REASON_TOLD = "told"

COMMAND_RUN = "run"
COMMAND_STOP = "stop"

REPORT_TIMEOUT_SEC = 5
# the edge learns where a channel is on air some tens of seconds after it was told (the first
# report tells it, while the machine still boots). an engine that answers is said ready once the
# edge sends the channel here; one the edge still does not send after this long is said ready anyway
EDGE_WAIT_SEC_MAX = 120
EDGE_PROBE_TIMEOUT_SEC = 4
HTTP_STATUS_OFF_AIR = 503
REPORT_LAST_TIMEOUT_SEC = 4
API_TIMEOUT_SEC = 3
BODY_SIZE_MAX = 65536


def log(text):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S%z')} {text}", flush=True)


# ------------------------------------------------------------- the decisions


def url_read(url):
    """(path, { query name: its first value }) of an address the engine names."""
    part = urllib.parse.urlsplit(str(url or ""))
    query = {name: value_list[0] for name, value_list in urllib.parse.parse_qs(part.query, keep_blank_values=True).items()}
    return part.path, query


def admission_decide(config, body, time_sec):
    """what the engine is answered when it asks whether to take a sender in or
    to let a viewer play. body: its question { client, request: { direction,
    protocol, status, url } }.
      a closing             {} (nothing to decide)
      a sender (incoming)   the address is /{app}/{stream} and carries ?key=
                            the stream key of the channel (its hash is here)
      a viewer (outgoing)   the address is below /{app}/{stream} and carries
                            ?t= a token signed with the secret of the session,
                            for playing, not ended
    everything else is refused, with why (the engine logs it)."""
    request = (body or {}).get("request") if isinstance(body, dict) else None
    if not isinstance(request, dict):
        return {"allowed": False, "reason": "no request"}
    if request.get("status") == STATUS_CLOSING:
        return {}
    path, query = url_read(request.get("url"))
    place = f"/{config['app']}/{config['stream']}"
    direction = request.get("direction")
    if direction == DIRECTION_INCOMING:
        if path.rstrip("/") != place:
            return {"allowed": False, "reason": f"a sender sends to {place}"}
        if not key_hash_is(query.get("key", ""), config.get("keyHash", "")):
            return {"allowed": False, "reason": "the stream key is not the one of the channel"}
        return {"allowed": True}
    if direction == DIRECTION_OUTGOING:
        if path != place and not path.startswith(place + "/"):
            return {"allowed": False, "reason": f"a viewer plays {place}"}
        _payload, reason = token_verify(config.get("secret", ""), query.get("t", ""), time_sec, TOKEN_KIND_PLAY)
        if reason:
            return {"allowed": False, "reason": f"the token does not hold ({reason})"}
        return {"allowed": True}
    return {"allowed": False, "reason": f"no such direction: {direction}"}


def deadman_decide(watch, time_ms):
    """whether the machine is shut down now -> (is_stop, why: STOP_REASON_* or "").
    watch: { timeEndMs, idleStopMinute, timeIdleFromMs, isLive, command }.
      told to stop                                  told
      the end time of the session passed            timeUp
      no sender since timeIdleFromMs (the moment
      the engine was ready, or the last sender
      left) for idleStopMinute                      idle    (0: never)"""
    if watch.get("command") == COMMAND_STOP:
        return True, STOP_REASON_TOLD
    time_end_ms = int(watch.get("timeEndMs") or 0)
    if time_end_ms and time_ms >= time_end_ms:
        return True, STOP_REASON_TIME_UP
    idle_ms = int(float(watch.get("idleStopMinute") or 0) * 60000)
    if idle_ms > 0 and not watch.get("isLive") and time_ms - int(watch.get("timeIdleFromMs") or time_ms) >= idle_ms:
        return True, STOP_REASON_IDLE
    return False, ""


def report_answer_apply(watch, answer):
    """what the provider answered a report, put into the watch of the dead
    man. only an answer that is done (code 0) says anything: a refusal, a
    failure or no answer at all leaves the machine running until its own end
    time (a provider that is down must not end a stream)."""
    if not isinstance(answer, dict) or answer.get("code") != 0 or not isinstance(answer.get("data"), dict):
        return watch
    data = answer["data"]
    if data.get("command") == COMMAND_STOP:
        watch["command"] = COMMAND_STOP
    time_end_ms = data.get("timeEndMs")
    if isinstance(time_end_ms, (int, float)) and time_end_ms > 0:
        watch["timeEndMs"] = int(time_end_ms)
    return watch


def signature_is(secret, body_bytes, signature):
    """whether a question of the engine is signed with the secret it was
    given: X-OME-Signature is the base64url of HMAC-SHA1(secret, the body)."""
    digest = hmac.new(str(secret).encode("utf-8"), body_bytes, hashlib.sha1).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=")
    return hmac.compare_digest(expected, str(signature or "").strip().rstrip("=").encode("utf-8"))


def stat_build(config, stream_info, stream_stat, live, load1):
    """what a report says of the engine, from what its REST api answered
    (stream_info, stream_stat: None when the stream is not there) and what the
    agent saw itself (live: { isLive, timeLiveStartedMs, timeLastSenderMs })."""
    stat = {
        "publicName": config.get("publicName", ""),
        "publicIp": config.get("publicIp", ""),
        "isLive": bool(live.get("isLive")),
        "viewerCount": 0,
        "bitrateIn": 0,
        "video": None,
        "audio": None,
        "timeLiveStartedMs": int(live.get("timeLiveStartedMs") or 0),
        "timeLastSenderMs": int(live.get("timeLastSenderMs") or 0),
        "load1": round(float(load1), 2),
    }
    bitrate_in = 0
    for track in ((stream_info or {}).get("input") or {}).get("tracks") or []:
        kind = str(track.get("type") or "").lower()
        media = track.get(kind) if kind in ("video", "audio") else None
        # what the sender sends now, as the engine measures it track by track (bits a second)
        bitrate_in += int((media or {}).get("bitrateLatest") or (media or {}).get("bitrate") or 0)
        if kind == "video" and stat["video"] is None:
            video = track.get("video") or {}
            stat["video"] = {
                "codec": video.get("codec", ""), "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
                "framerate": round(float(video.get("framerateLatest") or video.get("framerate") or 0), 2),
            }
        if kind == "audio" and stat["audio"] is None:
            audio = track.get("audio") or {}
            stat["audio"] = {"codec": audio.get("codec", ""), "samplerate": int(audio.get("samplerate") or 0), "channel": int(audio.get("channel") or 0)}
    stat["bitrateIn"] = bitrate_in
    if stream_stat:
        stat["viewerCount"] = int(stream_stat.get("totalConnections") or 0)
        if not bitrate_in:
            stat["bitrateIn"] = int(stream_stat.get("avgThroughputIn") or 0)
    return stat


# ------------------------------------------------------------------ the edges


class EngineApi:
    """the REST api of the engine on this machine."""

    def __init__(self, port, token, host="127.0.0.1"):
        self.base = f"http://{host}:{int(port)}"
        self.authorization = "Basic " + base64.b64encode(str(token).encode("utf-8")).decode("ascii")

    def get(self, path):
        """what GET {path} answers under "response", or None when the engine
        does not answer or has no such thing."""
        request = urllib.request.Request(self.base + path, headers={"Authorization": self.authorization})
        try:
            with urllib.request.urlopen(request, timeout=API_TIMEOUT_SEC) as response:
                return (json.loads(response.read() or b"{}") or {}).get("response")
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def is_up(self):
        return self.get("/v1/vhosts") is not None


def report_send(url, body, timeout_sec):
    """one report -> the answer { code, data } of the provider, or None when
    nothing that reads came back."""
    request = urllib.request.Request(
        url, data=json.dumps(body, separators=(",", ":")).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "livestream-engine-agent"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_sec) as response:
            return json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        try:
            return json.loads(error.read() or b"null")
        except ValueError:
            return None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def edge_probe(url):
    """whether the edge sends an address of the channel to an engine: anything
    but its own "not on air" (the engine answering 404 for a stream nobody
    sends yet is through; no answer at all is not)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "livestream-engine-agent"}), timeout=EDGE_PROBE_TIMEOUT_SEC):
            return True
    except urllib.error.HTTPError as error:
        return error.code != HTTP_STATUS_OFF_AIR
    except (urllib.error.URLError, OSError, ValueError):
        return False


def machine_shutdown(is_dry):
    if is_dry:
        log("dry: the machine would be shut down now")
        return
    subprocess.run(["shutdown", "-h", "now"], check=False)


def admission_server_make(config, time_sec_get):
    """the server the engine asks: POST {ADMISSION_PATH} with its question,
    answered 200 with the decision."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format_text, *args):
            pass

        def answer(self, status, value):
            data = json.dumps(value).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.answer(200, {"code": 0, "data": {"what": "the admission of a livestream engine"}})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if 0 < length <= BODY_SIZE_MAX else b""
            if urllib.parse.urlsplit(self.path).path != ADMISSION_PATH:
                self.answer(404, {"allowed": False, "reason": "no such address"})
                return
            secret = config.get("admissionSecret")
            if secret and not signature_is(secret, raw, self.headers.get("X-OME-Signature")):
                log("admission: a question that is not signed by the engine was refused")
                self.answer(200, {"allowed": False, "reason": "the question is not signed by the engine"})
                return
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = None
            decision = admission_decide(config, body, time_sec_get())
            request = (body or {}).get("request") or {} if isinstance(body, dict) else {}
            client = (body or {}).get("client") or {} if isinstance(body, dict) else {}
            if decision:
                # never the query of an address: it holds the key or the token
                log(
                    f"admission: {request.get('direction')} {request.get('protocol')} {url_read(request.get('url'))[0]} "
                    f"from {client.get('real_ip') or client.get('address')}: "
                    + ("allowed" if decision.get("allowed") else f"refused ({decision.get('reason')})")
                )
            self.answer(200, decision)

    return ThreadingHTTPServer((config.get("admissionHost") or ADMISSION_HOST_DEFAULT, int(config["admissionPort"])), Handler)


# ------------------------------------------------------------------ the agent


class Agent:
    """the reporter and the dead man: step() is one round."""

    def __init__(self, config, api, is_dry=False, time_ms_get=None, report=report_send, shutdown=machine_shutdown, probe=edge_probe):
        self.config = config
        self.api = api
        self.is_dry = is_dry
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))
        self.report = report
        self.shutdown = shutdown
        self.probe = probe
        time_now = self.time_ms_get()
        # the engine answers on this machine; and (is_ready) the edge sends the channel here too
        self.is_engine_up = False
        self.time_engine_up_ms = 0
        self.time_boot_report_ms = None
        self.is_ready = False
        self.is_stopped = False
        self.live = {"isLive": False, "timeLiveStartedMs": 0, "timeLastSenderMs": 0}
        self.watch = {
            "timeEndMs": int(config.get("timeEndMs") or 0), "idleStopMinute": config.get("idleStopMinute") or 0,
            # no sender is counted from when the agent began, then from when the engine was ready
            "timeIdleFromMs": time_now, "isLive": False, "command": COMMAND_RUN,
        }

    def engine_read(self):
        """(stream info, stream stat) of the one stream, (None, None) while nobody sends."""
        place = f"/vhosts/{VHOST_NAME}/apps/{self.config['app']}/streams"
        name_list = self.api.get(f"/v1{place}")
        if not isinstance(name_list, list) or self.config["stream"] not in name_list:
            return None, None
        info = self.api.get(f"/v1{place}/{self.config['stream']}")
        stat = self.api.get(f"/v1/stats/current{place}/{self.config['stream']}")
        return info if isinstance(info, dict) else {}, stat if isinstance(stat, dict) else {}

    def report_body_build(self, state, stat):
        return {
            "serviceId": self.config["serviceId"], "api": "engineReport",
            "params": {"sessionId": self.config["sessionId"], "token": self.config["reportToken"], "state": state, "stat": stat},
        }

    def load_get(self):
        try:
            return os.getloadavg()[0]
        except (OSError, AttributeError):
            return 0.0

    def step(self):
        """one round: the engine read, the report sent and its answer taken,
        the dead man asked. returns the reason the machine is stopped for, or ''."""
        time_now = self.time_ms_get()
        if not self.is_engine_up and self.api.is_up():
            self.is_engine_up = True
            self.time_engine_up_ms = time_now
            log("the engine answers")
        if self.is_engine_up and not self.is_ready and self.edge_is_through(time_now):
            self.is_ready = True
            self.watch["timeIdleFromMs"] = time_now
            log("ready")
        stream_info, stream_stat = self.engine_read() if self.is_ready else (None, None)
        is_live = stream_info is not None
        if is_live and not self.live["isLive"]:
            self.live["timeLiveStartedMs"] = time_now
            log("a sender is taken in: live")
        if not is_live and self.live["isLive"]:
            self.live["timeLiveStartedMs"] = 0
            self.watch["timeIdleFromMs"] = time_now
            log("the sender left")
        if is_live:
            self.live["timeLastSenderMs"] = time_now
        self.live["isLive"] = is_live
        self.watch["isLive"] = is_live
        if self.is_ready and self.config.get("reportUrl"):
            stat = stat_build(self.config, stream_info, stream_stat, self.live, self.load_get())
            answer = self.report(self.config["reportUrl"], self.report_body_build(STATE_LIVE if is_live else STATE_READY, stat), REPORT_TIMEOUT_SEC)
            report_answer_apply(self.watch, answer)
        elif self.config.get("reportUrl") and self.boot_report_is_due(time_now):
            # not ready yet: the machine says it is there and how it is reached, so the edge is told
            # where the channel goes on air long before the engine is up, and a session stopped
            # meanwhile stops the machine
            self.time_boot_report_ms = time_now
            stat = stat_build(self.config, None, None, self.live, self.load_get())
            report_answer_apply(self.watch, self.report(self.config["reportUrl"], self.report_body_build(STATE_BOOTING, stat), REPORT_TIMEOUT_SEC))
        is_stop, reason = deadman_decide(self.watch, self.time_ms_get())
        if is_stop:
            self.stop(reason)
            return reason
        return ""

    def boot_report_is_due(self, time_now):
        interval_ms = max(2, int(self.config.get("reportIntervalSec") or 10)) * 1000
        return self.time_boot_report_ms is None or time_now - self.time_boot_report_ms >= interval_ms

    def edge_is_through(self, time_now):
        """whether the edge sends the channel to this machine (asked of the
        edge itself); true without an address to ask, and after the longest
        the agent waits for it."""
        url = self.config.get("edgeProbeUrl")
        if not url:
            return True
        if time_now - self.time_engine_up_ms > EDGE_WAIT_SEC_MAX * 1000:
            log("the edge does not send the channel here yet: said ready anyway")
            return True
        return bool(self.probe(url))

    def stop(self, reason):
        """the last report (best effort), then the machine shut down."""
        if self.is_stopped:
            return
        self.is_stopped = True
        log(f"stopping: {reason}")
        if self.config.get("reportUrl"):
            stat = stat_build(self.config, None, None, self.live, self.load_get())
            stat["stopReason"] = reason
            self.report(self.config["reportUrl"], self.report_body_build(STATE_STOPPING, stat), REPORT_LAST_TIMEOUT_SEC)
        self.shutdown(self.is_dry)

    def run(self):
        interval_sec = max(2, int(self.config.get("reportIntervalSec") or 10))
        while not self.is_stopped:
            try:
                self.step()
            except Exception as error:  # a round that failed is not the end of the dead man
                log(f"a round failed: {type(error).__name__}: {error}")
            if self.is_stopped:
                break
            # a machine not ready yet is asked more often, so "ready" is said soon
            time.sleep(interval_sec if self.is_ready else 2)


def config_read(path):
    with open(path) as f:
        config = json.load(f)
    for key in ("serviceId", "sessionId", "keyHash", "secret", "reportToken", "apiPort", "apiToken", "admissionPort", "app", "stream"):
        if not config.get(key):
            raise SystemExit(f"{path}: {key} is missing")
    return config


def main():
    parser = argparse.ArgumentParser(description="the agent of a livestream engine: admission, reports, the dead man")
    parser.add_argument("--config", default=CONFIG_PATH_DEFAULT)
    parser.add_argument("--dry", action="store_true", help="never shut the machine down (a run on a desk)")
    args = parser.parse_args()
    config = config_read(args.config)
    log(f"agent of the session {config['sessionId']} of the channel {config['serviceId']}; ends at {config.get('timeEndMs')} (unix ms)")
    server = admission_server_make(config, lambda: int(time.time()))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"admission: http://{config.get('admissionHost') or ADMISSION_HOST_DEFAULT}:{config['admissionPort']}{ADMISSION_PATH}")
    Agent(config, EngineApi(config["apiPort"], config["apiToken"], config.get("apiHost") or "127.0.0.1"), is_dry=args.dry).run()
    log("the agent ends")


if __name__ == "__main__":
    main()
