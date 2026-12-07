# the proof of the engine and the edge on real aws, without the provider and
# without the subsystem: ONE machine started as the provider starts one
# (backend/livestream_engine.py), a stream sent to it, watched through the
# edge, and the machine ended.
#
#   python3 engine_check.py [--region R] [--profile P]
#       an engine launched with a spec made by hand (a key and secrets of this run)
#       -> waited for until ec2 says how it is reached; the entry of the edge written
#       -> waited for until the engine answers THROUGH THE EDGE (https)
#       -> a sender with a wrong key is refused (rtmp)
#       -> a test picture and a tone sent by rtmp with ffmpeg
#       -> ll-hls answers through the edge with a token, and not without one
#       -> a browser without a window plays it with the player of the package
#          (engine_check_play.mjs): webrtc signalling through the edge (wss), frames
#          decoded, the level of the sound above zero; then once more through the tcp relay,
#          and once for longer than the edge waits for an origin (the websocket stays open)
#       -> the test signal of the player sent by WHIP through the edge (https), and played: the
#          picture carries the moment it was drawn, so the delay of the whole way is measured
#       -> the machine terminated, the entry removed, and what is left of this
#          deployment listed (it must be nothing)
#   python3 engine_check.py --keep      the machine is NOT ended: how to end it is printed
#   python3 engine_check.py --clean     every engine of this deployment terminated (every
#                                       region of engine.region_list), the entries of
#                                       checks removed
#
# IT COSTS: a machine for a few minutes (cents). whatever happens, what this
# run started is terminated before it ends (also on ctrl+c), and the machine
# ends itself anyway after TIME_END_MINUTE, or IDLE_STOP_MINUTE without a sender.
#
# it needs: engine_architect.py run (the security groups, the edge), ffmpeg,
# node and playwright (a node_modules above this folder, or PLAYWRIGHT_DIR).

import argparse
import json
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF))

import engine_architect  # noqa: E402,F401  puts backend/ on the path
from config_gen import CONFIG_KEY, PATH_ENGINE_AGENT, PATH_ENGINE_SERVER, aws_client_make, config_gen_load, config_load, names_build, service_config_build  # noqa: E402
from engine_local import ffmpeg_push_command  # noqa: E402
from livestream_edge import EdgeTable, edge_client_make  # noqa: E402
from livestream_engine import APP_NAME, STREAM_NAME, Ec2Launcher, engine_user_data_build  # noqa: E402
from livestream_token import TOKEN_KIND_PLAY, key_hash, secret_make, token_sign  # noqa: E402

PATH_TOKEN_MODULE = DIR_SELF / "backend" / "livestream_token.py"
PATH_PLAY = DIR_SELF / "engine_check_play.mjs"
# the service id of a check: what --clean finds its entries by
CHECK_PREFIX = "check"
TIME_END_MINUTE = 25
IDLE_STOP_MINUTE = 10
BOOT_WAIT_SEC = 420
# longer than the edge waits for an answer of its origin (60 s): a websocket nobody speaks on must stay open
LONG_PLAY_SEC = 100
POLL_SEC = 5

count = {"ok": 0, "fail": 0}


def check(is_ok, text):
    count["ok" if is_ok else "fail"] += 1
    print(f"  {'ok  ' if is_ok else 'FAIL'} {text}", flush=True)
    return is_ok


def step(text):
    print(f"\n== {text}", flush=True)


def http_get(url, timeout=10):
    """(status, body) of a GET; (0, the error) when nothing answered."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "livestream-engine-check"}), timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except (urllib.error.URLError, OSError) as error:
        return 0, str(error).encode("utf-8")


def spec_check_build(config, names, region, profile_name, edge_url):
    """a spec as the provider builds one, made by hand. the agent reports to
    an address of the edge that answers a refusal: it must keep running."""
    engine = service_config_build(config, names)["engine"]
    profile = engine["profileByName"][profile_name]
    key = secret_make(24)
    service_id = CHECK_PREFIX + secret_make(8)
    spec = {
        "serviceId": service_id, "sessionId": secret_make(11), "userId": "check0000000user",
        "region": region, "instanceType": profile["instanceType"],
        "imageParameter": engine["imageParameter"], "image": engine["image"],
        "profileName": profile_name, "profile": profile, "isLlhlsOn": True,
        "keyHash": key_hash(key), "secret": secret_make(), "reportToken": secret_make(),
        "reportUrl": f"{edge_url}/e/offair0000000/report", "reportIntervalSec": int(config[CONFIG_KEY]["session"]["report_interval_sec"]),
        "timeEndMs": int(time.time() * 1000) + TIME_END_MINUTE * 60000, "idleStopMinute": IDLE_STOP_MINUTE,
        "port": dict(engine["port"]), "securityGroupName": engine["securityGroupName"], "namePrefix": engine["namePrefix"],
        "sshKeyName": engine.get("sshKeyName") or "", "apiToken": secret_make(), "admissionSecret": secret_make(),
    }
    return spec, key


def play_run(arg_list, timeout=180):
    """the browser without a window (engine_check_play.mjs) -> what it saw."""
    done = subprocess.run(["node", str(PATH_PLAY)] + arg_list, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
    line_list = [line for line in done.stdout.splitlines() if line.startswith("{")]
    if done.returncode != 0 or not line_list:
        print(f"  the browser run failed: {done.stderr.strip()[-600:]}")
        return {}
    return json.loads(line_list[-1])


def console_tail(launcher_client_make, region, instance_id, line_count=40):
    """the last lines the machine wrote on its console (its boot, the agent)."""
    try:
        output = launcher_client_make("ec2", region).get_console_output(InstanceId=instance_id, Latest=True).get("Output") or ""
    except Exception as error:  # reading the console is for a person: never the reason a check fails
        return f"(the console was not read: {type(error).__name__})"
    line_list = [line for line in output.splitlines() if "livestream" in line or "admission" in line or "the engine" in line or "sender" in line]
    return "\n".join("    " + line[-200:] for line in line_list[-line_count:])


def clean(config, names, launcher, edge):
    step("every engine of this deployment terminated, the entries of checks removed")
    for region in config[CONFIG_KEY]["engine"]["region_list"]:
        for one in launcher.list(region):
            launcher.terminate(region, one["instanceId"])
            print(f"  terminated: {one['instanceId']} in {region} ({one['state']}, service {one['serviceId']})")
    if edge is not None:
        for service_id in edge.entry_dict():
            if service_id.startswith(CHECK_PREFIX) or service_id == engine_architect.CHECK_SERVICE_ID:
                edge.delete(service_id)
                print(f"  entry removed: e/{service_id}")
    left_report(config, launcher, edge)


def left_report(config, launcher, edge):
    """what is left of this deployment: the machines of every region (one that is shutting down is on its way out), the entries of the edge."""
    is_clean = True
    for region in config[CONFIG_KEY]["engine"]["region_list"]:
        found_list = launcher.list(region)
        alive_list = [one for one in found_list if one["state"] != "shutting-down"]
        print(f"  {region}: {[(one['instanceId'], one['state']) for one in found_list] or 'no engine'}")
        is_clean = is_clean and not alive_list
    if edge is not None:
        entry_by_id = edge.entry_dict()
        print(f"  entries of the edge: {sorted(entry_by_id) or 'none'}")
        is_clean = is_clean and not [one for one in entry_by_id if one.startswith(CHECK_PREFIX)]
    return is_clean


def run(args, config, names, gen, launcher, edge, client_make):
    region = args.region or config[CONFIG_KEY]["engine"]["region_list"][0]
    edge_url, edge_domain = gen["edge_url"], gen["edge_domain"]
    spec, key = spec_check_build(config, names, region, args.profile, edge_url)
    service_id = spec["serviceId"]
    port = spec["port"]
    place = f"e/{service_id}/{APP_NAME}/{STREAM_NAME}"
    token = token_sign(spec["secret"], {"k": TOKEN_KIND_PLAY, "e": int(time.time()) + 3600})
    url_llhls = f"{edge_url}/{place}/llhls.m3u8"
    url_webrtc = f"wss://{edge_domain}/{place}?t={token}"
    url_whip = f"{edge_url}/{place}?direction=whip&key={key}"
    user_data = engine_user_data_build(spec, PATH_ENGINE_AGENT.read_text(), PATH_TOKEN_MODULE.read_text(), PATH_ENGINE_SERVER.read_text())
    number = {}

    step(f"an engine launched in {region}: {spec['instanceType']} ({args.profile}), user data {len(user_data)} bytes")
    time_launch = time.time()
    launched = launcher.launch(spec, user_data)
    instance_id = launched["instanceId"]
    print(f"  {instance_id}; the channel of this check: {service_id}")
    ffmpeg = None
    try:
        described = {}
        while time.time() - time_launch < BOOT_WAIT_SEC:
            described = launcher.describe(region, instance_id)
            if described["state"] == "running" and described["publicName"]:
                break
            time.sleep(POLL_SEC)
        if not check(described.get("state") == "running" and bool(described.get("publicName")), f"ec2 says it runs and how it is reached ({time.time() - time_launch:.0f} s after the launch)"):
            return
        public_name = described["publicName"]
        instance = client_make("ec2", region).describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
        check(
            not instance.get("IamInstanceProfile") and instance["MetadataOptions"]["HttpTokens"] == "required"
            and all(one["Ebs"]["DeleteOnTermination"] for one in instance.get("BlockDeviceMappings") or [{"Ebs": {"DeleteOnTermination": False}}]),
            "no role on the machine, IMDSv2 only, its volume removed with it",
        )
        behavior = client_make("ec2", region).describe_instance_attribute(InstanceId=instance_id, Attribute="instanceInitiatedShutdownBehavior")
        check(behavior["InstanceInitiatedShutdownBehavior"]["Value"] == "terminate", "a machine that shuts down terminates")

        step("the entry of the edge written; the engine waited for THROUGH THE EDGE")
        edge.put(service_id, {"d": public_name, "p": port["signalling"]})
        status, body = 0, b""
        while time.time() - time_launch < BOOT_WAIT_SEC:
            # nobody sends yet: an engine that is up answers 404 for the playlist (503: the entry has not
            # reached the edge; 502/504: the machine does not answer yet)
            status, body = http_get(f"{url_llhls}?t={token}")
            if status in (200, 404):
                break
            time.sleep(POLL_SEC)
        number["bootSec"] = round(time.time() - time_launch)
        if not check(status in (200, 404), f"the engine answers through the edge {number['bootSec']} s after the launch (https {status})"):
            print(console_tail(client_make, region, instance_id))
            return

        step("a sender")
        wrong = subprocess.run(
            ffmpeg_push_command(f"rtmp://{public_name}:{port['rtmp']}/{APP_NAME}/{STREAM_NAME}?key=wrong{secret_make(8)}", 6),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60,
        )
        status, _body = http_get(f"{url_llhls}?t={token}")
        check(wrong.returncode != 0 and status == 404, "a sender with a wrong key is refused (rtmp), and nothing is on air")
        ffmpeg = subprocess.Popen(
            ffmpeg_push_command(f"rtmp://{public_name}:{port['rtmp']}/{APP_NAME}/{STREAM_NAME}?key={key}", 400),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time_push = time.time()
        while time.time() - time_push < 40:
            status, body = http_get(f"{url_llhls}?t={token}")
            if status == 200:
                break
            time.sleep(2)
        check(status == 200 and b"#EXTM3U" in body, f"a sender with the key is taken in (rtmp): ll-hls answers through the edge {time.time() - time_push:.0f} s after ffmpeg began")

        step("ll-hls through the edge")
        chunk_list = [line for line in body.decode("utf-8", "replace").splitlines() if line and not line.startswith("#")]
        check(bool(chunk_list) and not chunk_list[0].startswith("/") and "://" not in chunk_list[0], "the playlist names its chunk lists by paths relative to itself (it works below /e/{serviceId}/)")
        if chunk_list:
            status_chunk, body_chunk = http_get(f"{edge_url}/{place}/{chunk_list[0]}")
            check(status_chunk == 200 and b"#EXT-X-PART" in body_chunk, "a chunk list answers through the edge, with parts")
        check(http_get(url_llhls)[0] == 401 and http_get(f"{url_llhls}?t=v1.abc.def")[0] == 401, "without a token, or with one that is none: 401")
        other = token_sign(secret_make(), {"k": TOKEN_KIND_PLAY, "e": int(time.time()) + 3600})
        ended = token_sign(spec["secret"], {"k": TOKEN_KIND_PLAY, "e": int(time.time()) - 10})
        check(http_get(f"{url_llhls}?t={other}")[0] == 401 and http_get(f"{url_llhls}?t={ended}")[0] == 401, "a token of another session, a token that ended: 401")

        step("webrtc: the signalling through the edge (wss), the media over udp straight to the machine")
        seen = play_run(["--play", json.dumps([{"kind": "webrtc", "url": url_webrtc}]), "--seconds", "20", "--screenshot", str(args.screenshot)] if args.screenshot else ["--play", json.dumps([{"kind": "webrtc", "url": url_webrtc}]), "--seconds", "20"])
        play = seen.get("play") or {}
        stat, stat_max = play.get("stat") or {}, play.get("statMax") or {}
        check((play.get("state") or {}).get("status") == "playing" and play.get("kindPlayed") == "webrtc", f"it plays: {play.get('stateList')}")
        check(stat_max.get("frameDecoded", 0) > 100 and stat.get("width") == (spec["profile"].get("video") or {}).get("width", 1280), f"frames decoded: {stat_max.get('frameDecoded')} of {stat.get('width')}x{stat.get('height')}, {stat.get('framerate')} a second, {stat.get('bitrate', 0) / 1e6:.2f} Mbps")
        check(stat_max.get("audioLevel", 0) > 0.01, f"the level of the sound is above zero: {stat_max.get('audioLevel', 0):.3f}")
        number.update(
            secondToPlaying=play.get("secondToPlaying"), jitterBufferDelayMs=stat.get("jitterBufferDelayMs"), packetLost=stat.get("packetLost"),
            framerate=stat.get("framerate"), bitrate=stat.get("bitrate"),
        )
        wrong_play = play_run(["--play", json.dumps([{"kind": "webrtc", "url": f"wss://{edge_domain}/{place}?t={other}"}]), "--seconds", "1", "--wait-playing", "40"])
        check(((wrong_play.get("play") or {}).get("state") or {}).get("status") == "failed", "a viewer with a token of another session does not get in (webrtc)")
        relay = play_run(["--play", json.dumps([{"kind": "webrtc", "url": f"{url_webrtc}&transport=relay"}]), "--seconds", "10"])
        relay_play = relay.get("play") or {}
        check((relay_play.get("state") or {}).get("status") == "playing" and (relay_play.get("statMax") or {}).get("frameDecoded", 0) > 30, f"it plays through the tcp relay too: {relay_play.get('stateList')}")

        step(f"the signalling stays open through the edge: {LONG_PLAY_SEC} seconds of playing")
        long_seen = play_run(["--play", json.dumps([{"kind": "webrtc", "url": url_webrtc}]), "--seconds", str(LONG_PLAY_SEC)], timeout=LONG_PLAY_SEC + 120)
        long_play = long_seen.get("play") or {}
        check(
            (long_play.get("state") or {}).get("status") == "playing" and (long_play.get("statMax") or {}).get("frameDecoded", 0) > LONG_PLAY_SEC * 20,
            f"it still plays: {long_play.get('stateList')}, {(long_play.get('statMax') or {}).get('frameDecoded')} frames",
        )

        step("the agent on the machine")
        tail = console_tail(client_make, region, instance_id, 14)
        print(tail)
        check("admission" in tail and "allowed" in tail and "refused" in tail, "it let the sender and the viewers in, and refused the others (its lines on the console)")

        step("the test signal of the player, sent by WHIP through the edge (https)")
        ffmpeg.terminate()
        ffmpeg.wait(timeout=10)
        ffmpeg = None
        time.sleep(4)
        refused = play_run(["--signal", f"{edge_url}/{place}?direction=whip&key=wrong", "--seconds", "2"])
        check(((refused.get("signal") or {}).get("state") or {}).get("status") == "failed", f"a browser with a wrong key is refused: {((refused.get('signal') or {}).get('state') or {}).get('message')}")
        signal_seen = play_run(["--signal", url_whip, "--play", json.dumps([{"kind": "webrtc", "url": url_webrtc}]), "--seconds", "15"])
        signal_state = ((signal_seen.get("signal") or {}).get("state") or {}).get("status")
        signal_play = signal_seen.get("play") or {}
        sent = (signal_seen.get("signal") or {}).get("sent") or {}
        check(signal_state == "sending", f"the browser sends ({sent.get('codec')}, {sent.get('width')}x{sent.get('height')}, {sent.get('framesPerSecond')} a second)")
        check((signal_play.get("state") or {}).get("status") == "playing" and (signal_play.get("statMax") or {}).get("frameDecoded", 0) > 30 and (signal_play.get("statMax") or {}).get("audioLevel", 0) > 0.01, f"and what it sends is played back: {(signal_play.get('statMax') or {}).get('frameDecoded')} frames, level {(signal_play.get('statMax') or {}).get('audioLevel', 0):.3f}")
        delay_list = sorted(signal_play.get("delayList") or [])
        check(bool(delay_list), f"the picture it plays carries the moment it was drawn: from this browser to the engine and back in {delay_list[len(delay_list) // 2] if delay_list else '?'} ms (the middle of {len(delay_list)} seconds; the least {delay_list[0] if delay_list else '?'})")
        number.update(whipSecondToPlaying=signal_play.get("secondToPlaying"), delayMsMedian=delay_list[len(delay_list) // 2] if delay_list else None, delayMsMin=delay_list[0] if delay_list else None)
    finally:
        if ffmpeg is not None:
            ffmpeg.terminate()
        if args.keep:
            print(f"\n--keep: the machine {instance_id} in {region} and the entry e/{service_id} are LEFT. to end them: python3 engine_check.py --clean")
            print(f"  it ends itself {TIME_END_MINUTE} minutes after its launch, or {IDLE_STOP_MINUTE} minutes without a sender")
            print(f"  send: rtmp://{described.get('publicName', '')}:{port['rtmp']}/{APP_NAME}/{STREAM_NAME}?key={key}")
            print(f"  watch (webrtc): {url_webrtc}")
        else:
            step("the machine terminated, the entry removed")
            launcher.terminate(region, instance_id)
            edge.delete(service_id)
            time.sleep(3)
            state = launcher.describe(region, instance_id)["state"]
            check(state in ("shutting-down", "terminated", "gone"), f"ec2 says: {state}")
            time_gone = time.time()
            while time.time() - time_gone < 40 and http_get(f"{url_llhls}?t={token}")[0] != 503:
                time.sleep(3)
            check(http_get(f"{url_llhls}?t={token}")[0] == 503, "the edge answers 503 for the channel again (off air)")
    print(f"\nnumbers: {json.dumps(number)}")


def main():
    parser = argparse.ArgumentParser(description="the proof of the engine and the edge of the livestream on aws")
    parser.add_argument("--region", help="where the engine runs (default: the first of engine.region_list)")
    parser.add_argument("--profile", default=None, help="the profile of the engine (default: engine.profile_default)")
    parser.add_argument("--keep", action="store_true", help="do not end the machine: how to end it is printed")
    parser.add_argument("--clean", action="store_true", help="terminate every engine of this deployment, remove the entries of checks")
    parser.add_argument("--screenshot", help="a file the picture of the webrtc run is saved to")
    args = parser.parse_args()
    config = config_load()
    names = names_build(config)
    gen = config_gen_load().get(CONFIG_KEY) or {}
    args.profile = args.profile or config[CONFIG_KEY]["engine"]["profile_default"]

    def client_make(service, region):
        return aws_client_make(config, service, region)

    launcher = Ec2Launcher(client_make, config["name_prefix"])
    edge = EdgeTable(edge_client_make(client_make), gen["edge_store_arn"]) if gen.get("edge_store_arn") else None
    if args.clean:
        clean(config, names, launcher, edge)
        return 0
    if edge is None or not gen.get("edge_url"):
        raise SystemExit("config_gen.yaml has no edge: run engine_architect.py (or ensure_architect.py) first")
    if not shutil.which("node") or not Path(ffmpeg_push_command("x", 1)[0]).exists() and not shutil.which("ffmpeg"):
        raise SystemExit("this check sends with ffmpeg and watches with node (playwright): both are needed")

    def interrupt(_number, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        run(args, config, names, gen, launcher, edge, client_make)
    finally:
        step("what is left of this deployment")
        is_clean = left_report(config, launcher, edge)
        if not args.keep:
            check(is_clean, "no engine runs, no entry of a check is left")
    print(f"\n{count['ok']} ok, {count['fail']} failed")
    return 1 if count["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
