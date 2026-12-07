# the engine of a session on this machine, in docker: the same engine config
# and the same agent a machine on aws is started with
# (backend/livestream_engine.py), so the admission, the reports and the config
# are tried before a machine is paid for. nothing of aws is touched.
#
#   python3 engine_local.py start [--profile passthrough] [--report-url URL] [--no-llhls]
#       the agent started (it never shuts this machine down: --dry) and the
#       engine run as the container livestream-engine-local; prints how to
#       send and how to watch
#   python3 engine_local.py push [--seconds 30]
#       a test picture and a tone sent by rtmp with ffmpeg
#   python3 engine_local.py status      what the engine and the agent say
#   python3 engine_local.py watch [--port 45214]
#       the watch page (watch/) served on this machine against the engine of this machine,
#       with a stand-in for the subsystem that answers watchEnter: the links it prints show the
#       page on air, off air, asking a passcode (it is "open"), closed, and for no such link
#   python3 engine_local.py stop        both stopped, their files removed
#
# what differs from a machine on aws: the ports of the engine are mapped (docker
# on a mac has no network of the host), the engine asks the agent at
# host.docker.internal, and the media of webrtc over udp may not arrive (the
# signalling, the admission, rtmp, the REST api and ll-hls do). what it writes
# is in generated/engine-local/, which git ignores.

import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF))
sys.path.insert(0, str(DIR_SELF / "backend"))

from config_gen import CONFIG_KEY, DIR_GENERATED, PATH_ENGINE_AGENT, PATH_ENGINE_SERVER, config_load, names_build, service_config_build  # noqa: E402
from livestream_engine import APP_NAME, STREAM_NAME, engine_config_build, server_config_build  # noqa: E402
from livestream_token import TOKEN_KIND_PLAY, key_hash, secret_make, token_sign  # noqa: E402

DIR_RUN = DIR_GENERATED / "engine-local"
PATH_STATE = DIR_RUN / "state.json"
PATH_TOKEN_MODULE = DIR_SELF / "backend" / "livestream_token.py"
CONTAINER_NAME = "livestream-engine-local"
HOST = "127.0.0.1"
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg"


def spec_local_build(config, profile_name, report_url, is_llhls_on, minute=120):
    """a spec as the provider builds one (backend/livestream_service.py:
    engine_spec_build), made by hand: a key and the secrets of a session that
    is none."""
    engine = service_config_build(config, names_build(config))["engine"]
    key = secret_make(24)
    spec = {
        "serviceId": "local0service", "sessionId": "local0session", "userId": "local0000000user",
        "region": "local", "instanceType": engine["profileByName"][profile_name]["instanceType"],
        "imageParameter": engine["imageParameter"], "image": engine["image"],
        "profileName": profile_name, "profile": engine["profileByName"][profile_name], "isLlhlsOn": is_llhls_on,
        "keyHash": key_hash(key), "secret": secret_make(), "reportToken": secret_make(), "reportUrl": report_url,
        "reportIntervalSec": int(config[CONFIG_KEY]["session"]["report_interval_sec"]),
        "timeEndMs": int(time.time() * 1000) + minute * 60000, "idleStopMinute": 0,
        "port": dict(engine["port"]), "securityGroupName": engine["securityGroupName"], "namePrefix": engine["namePrefix"],
        "sshKeyName": "", "apiToken": secret_make(), "admissionSecret": secret_make(),
    }
    return spec, key


def url_dict_build(state):
    port = state["spec"]["port"]
    token = token_sign(state["spec"]["secret"], {"k": TOKEN_KIND_PLAY, "e": int(time.time()) + 3600})
    place = f"{APP_NAME}/{STREAM_NAME}"
    return {
        "rtmp": f"rtmp://{HOST}:{port['rtmp']}/{place}?key={state['key']}",
        "whip": f"http://{HOST}:{port['signalling']}/{place}?direction=whip&key={state['key']}",
        "webrtc": f"ws://{HOST}:{port['signalling']}/{place}?t={token}",
        "llhls": f"http://{HOST}:{port['signalling']}/{place}/llhls.m3u8?t={token}",
        "api": f"http://{HOST}:{port['api']}/v1/vhosts/default/apps/{APP_NAME}/streams",
    }


def state_read():
    if not PATH_STATE.exists():
        raise SystemExit("no engine of this machine: python3 engine_local.py start")
    return json.loads(PATH_STATE.read_text())


def docker(*arg_list, is_check=True):
    return subprocess.run(["docker", *arg_list], check=is_check, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True).stdout.strip()


def start(args):
    if PATH_STATE.exists():
        raise SystemExit("an engine of this machine is there already: python3 engine_local.py stop")
    config = config_load()
    spec, key = spec_local_build(config, args.profile, args.report_url, not args.no_llhls)
    port = spec["port"]
    DIR_RUN.mkdir(parents=True, exist_ok=True)
    # the engine in its container asks the agent on this machine, and names this machine in its ice candidates
    (DIR_RUN / "Server.xml").write_text(server_config_build(
        spec, PATH_ENGINE_SERVER.read_text(), ice_ip=HOST, admission_url=f"http://host.docker.internal:{port['admission']}/admission",
    ))
    agent_config = dict(engine_config_build(spec), publicName="localhost", publicIp=HOST, admissionHost="0.0.0.0")
    (DIR_RUN / "engine.json").write_text(json.dumps(agent_config, indent=1))
    shutil.copy(PATH_ENGINE_AGENT, DIR_RUN / "engine_agent.py")
    shutil.copy(PATH_TOKEN_MODULE, DIR_RUN / "livestream_token.py")
    log = open(DIR_RUN / "agent.log", "w")
    agent = subprocess.Popen(
        [sys.executable, "-u", str(DIR_RUN / "engine_agent.py"), "--config", str(DIR_RUN / "engine.json"), "--dry"],
        stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
    )
    docker("rm", "-f", CONTAINER_NAME, is_check=False)
    print(docker(
        "run", "-d", "--name", CONTAINER_NAME,
        "-p", f"{port['signalling']}:{port['signalling']}", "-p", f"{port['rtmp']}:{port['rtmp']}", "-p", f"{port['api']}:{port['api']}",
        "-p", f"{port['iceUdpFrom']}-{port['iceUdpTo']}:{port['iceUdpFrom']}-{port['iceUdpTo']}/udp", "-p", f"{port['iceTcpRelay']}:{port['iceTcpRelay']}",
        "-v", f"{DIR_RUN / 'Server.xml'}:/opt/ovenmediaengine/bin/origin_conf/Server.xml:ro", spec["image"],
    ))
    state = {"spec": spec, "key": key, "agentPid": agent.pid}
    PATH_STATE.write_text(json.dumps(state, indent=1))
    print(f"the agent runs (pid {agent.pid}, its log: {DIR_RUN / 'agent.log'}); the engine: container {CONTAINER_NAME}")
    for name, url in url_dict_build(state).items():
        print(f"  {name:7} {url}")


def stop(_args):
    if PATH_STATE.exists():
        state = json.loads(PATH_STATE.read_text())
        subprocess.run(["kill", str(state["agentPid"])], check=False, stderr=subprocess.DEVNULL)
    docker("rm", "-f", CONTAINER_NAME, is_check=False)
    shutil.rmtree(DIR_RUN, ignore_errors=True)
    print("stopped: the agent, the container, their files")


def status(_args):
    state = state_read()
    url = url_dict_build(state)
    print(docker("ps", "--filter", f"name={CONTAINER_NAME}", "--format", "{{.Names}}  {{.Status}}", is_check=False) or "the container does not run")
    import base64

    request = urllib.request.Request(url["api"], headers={"Authorization": "Basic " + base64.b64encode(state["spec"]["apiToken"].encode()).decode()})
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            print(f"the engine: streams {json.loads(response.read()).get('response')}")
    except OSError as error:
        print(f"the engine does not answer its api: {error}")
    for name, one in url.items():
        print(f"  {name:7} {one}")
    print("the last lines of the agent:")
    print("".join((DIR_RUN / "agent.log").read_text().splitlines(True)[-12:]), end="")


def push(args):
    """a generated picture (the time burnt in is its own clock) and a tone, as
    a sender set up well sends them: h264 baseline, no B-frames, a key frame a
    second, aac."""
    state = state_read()
    command = ffmpeg_push_command(url_dict_build(state)["rtmp"], args.seconds)
    print(" ".join(command[:6]), "…")
    subprocess.run(command, check=False)


def ffmpeg_push_command(url, seconds, size="1280x720", rate=30, bitrate="2500k"):
    return [
        FFMPEG, "-hide_banner", "-loglevel", "warning", "-re",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", str(seconds),
        "-c:v", "libx264", "-profile:v", "baseline", "-preset", "veryfast", "-tune", "zerolatency",
        "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", "5000k", "-pix_fmt", "yuv420p", "-g", str(rate), "-bf", "0",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-f", "flv", url,
    ]


WATCH_LINK_SAYS = {
    "live": "on air (what the engine of this machine sends now)",
    "ready": "the engine is up, nobody sends yet",
    "offline": "off air",
    "passcode": "asks a passcode: open",
    "locked": "closed for a while (too many wrong passcodes)",
    "none": "no such link",
}


def watch_enter_answer(state, link_id, passcode):
    """what the stand-in for the subsystem answers a watchEnter of the watch page:
    the answers of the provider (backend/livestream_service.py), chosen by the
    link id."""
    url = url_dict_build(state)
    live = {"title": "The channel of this machine", "state": "live", "pollSecond": 3, "sourceList": [{"kind": "webrtc", "url": url["webrtc"]}, {"kind": "llhls", "url": url["llhls"]}]}
    if link_id == "live":
        return 200, {"code": 0, "data": live}
    if link_id in ("ready", "offline"):
        return 200, {"code": 0, "data": {"title": "The channel of this machine", "state": link_id, "pollSecond": 3}}
    if link_id == "passcode":
        if passcode == "open":
            return 200, {"code": 0, "data": live}
        reason = "passcodeWrong" if passcode else "passcodeRequired"
        return 403, {"code": -8, "message": "the link asks a passcode", "data": {"reason": reason}}
    if link_id == "locked":
        return 403, {"code": -8, "message": "too many wrong passcodes", "data": {"reason": "locked"}}
    return 404, {"code": -3, "message": "no such link"}


def watch(args):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    state = state_read()
    path_player = DIR_SELF / "package" / "comp-mdx" / "player" / "livestream-player.js"
    type_by_ext = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".json": "application/json"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format_text, *arg_list):
            pass

        def answer(self, status, data, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "content-type")
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):
            self.answer(204, b"", "text/plain")

        def do_GET(self):
            name = self.path.split("?")[0]
            if name == "/watch":
                self.send_response(301)
                self.send_header("Location", "/watch/" + (("?" + self.path.split("?", 1)[1]) if "?" in self.path else ""))
                self.end_headers()
                return
            name = name[len("/watch/"):] if name.startswith("/watch/") else ""
            if name == "config.json":
                self.answer(200, json.dumps({"serviceUrl": f"http://{HOST}:{args.port}"}).encode(), type_by_ext[".json"])
                return
            path = path_player if name == path_player.name else DIR_SELF / "watch" / (name or "index.html")
            if "/" in name or not path.is_file():
                self.answer(404, b"nothing is here", "text/plain")
                return
            self.answer(200, path.read_bytes(), type_by_ext.get(path.suffix, "application/octet-stream"))

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            params = body.get("params") or {}
            status, answer = watch_enter_answer(state, params.get("linkId"), params.get("passcode") or "")
            self.answer(status, json.dumps(answer).encode(), type_by_ext[".json"])

    server = ThreadingHTTPServer((HOST, args.port), Handler)
    print("the watch page of this machine (ctrl+c stops it):", flush=True)
    for link_id, says in WATCH_LINK_SAYS.items():
        print(f"  http://{HOST}:{args.port}/watch/?c=local0service&l={link_id}    {says}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description="the engine of a session on this machine, in docker")
    sub = parser.add_subparsers(dest="command")
    one = sub.add_parser("start")
    one.add_argument("--profile", default="passthrough")
    one.add_argument("--report-url", default="", help="where the agent reports (the public call route of a subsystem); empty: nowhere")
    one.add_argument("--no-llhls", action="store_true")
    one.set_defaults(run=start)
    sub.add_parser("stop").set_defaults(run=stop)
    sub.add_parser("status").set_defaults(run=status)
    one = sub.add_parser("watch")
    one.add_argument("--port", type=int, default=45214)
    one.set_defaults(run=watch)
    one = sub.add_parser("push")
    one.add_argument("--seconds", type=int, default=30)
    one.set_defaults(run=push)
    args = parser.parse_args()
    if not args.command:
        parser.error("say what to do: start, push, watch, status or stop")
    args.run(args)


if __name__ == "__main__":
    main()
