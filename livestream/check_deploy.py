# the check of the DEPLOYED livestream (ensure_architect.py, service_register.py
# and ensure_frontend.py must have been run): the whole way a person goes, with
# a real account, a real engine and a real stream.
#
#   python3 check_deploy.py            both parts: https, flow
#   python3 check_deploy.py https      reads only: the template as the subsystem holds it, the edge
#                                      off air (503 in the response format), the watch page
#   python3 check_deploy.py flow       throwaway accounts of the user pool, over https, with
#                                      real sessions, at the subsystem:
#                                        who may          an account without the role of the product is
#                                                         shown no template and makes no channel
#                                        a channel        made, its key, a watch link with a passcode
#                                        on air           an ENGINE STARTED (an ec2 instance); waited for
#                                                         until its agent reported through the route of
#                                                         the subsystem answered to anybody. the schedule that
#                                                         ends the session at its end time is there, and
#                                                         what it sends is answered by the provider
#                                        a stream         sent by rtmp with ffmpeg (a test picture and
#                                                         a tone); the agent reports it live
#                                        watched          the preview of the console and a viewer by the
#                                                         link, each in a browser without a window with
#                                                         the player of the package: frames decoded, the
#                                                         level of the sound above zero
#                                        off air          the engine terminated, the edge answering 503
#                                      then the channel and the accounts are removed
#          --region R                  where the engine of the check runs (default: the first of the config)
#          --profile P                 its profile (default: the default of the config)
#   python3 check_deploy.py account    a throwaway account holding the role of the product, signed in:
#                                      prints its user name and password, for a look at the console
#                                      by hand or from a browser test. nothing is kept on disk
#   python3 check_deploy.py account-remove --username N --password P
#                                      that account removed, with its channels
#   python3 check_deploy.py clean      every engine of this deployment terminated, in every region
#                                      (what a check that died halfway may have left)
#
# IT COSTS: the flow runs one machine for a few minutes (cents). whatever
# happens, the session it started is stopped before it ends (also on ctrl+c),
# and the engine ends itself anyway at its end time.
#
# a throwaway account is named {name_prefix of _0_auth_cognito}-temp-{time},
# has an @example.com address, and no message is sent for it; the configured
# users of the pool are never touched. `python3 test.py --clean` of
# _0_auth_cognito removes every one that is left.
#
# it needs: ffmpeg, node and playwright (a node_modules above this folder, or
# PLAYWRIGHT_DIR), as engine_check.py does.
#
# exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
# check was denied to the deploying iam user (listed, with the iam policy).

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

import engine_architect  # noqa: E402,F401  puts backend/ on the path
from aws_utils import TestFail, check, check_count, denied_report, maintain_invoke, session_start, step, step_try  # noqa: E402
from config_gen import CONFIG_KEY, SCHEDULE_NAME_PREFIX, SUB_NAME_AUTH, aws_client_make, config_gen_load, config_load, subsystem_gen_load  # noqa: E402
from engine_check import console_tail, play_run  # noqa: E402
from engine_local import ffmpeg_push_command  # noqa: E402
from livestream_engine import Ec2Launcher  # noqa: E402

from aws_utils.service_check_util import ServicePage, account_make, account_remove, check_context_make, http_call  # noqa: E402

READY_WAIT_SEC = 420
LIVE_WAIT_SEC = 90
PUSH_SEC = 150
PLAY_SEC = 15
POLL_SEC = 4
SESSION_MINUTE = 20
PASSCODE = "check-passcode"


def ctx_make():
    config = config_load()
    subsystem_gen = subsystem_gen_load()
    with open(DIR_SELF.parent / SUB_NAME_AUTH / "config_gen.yaml") as f:
        cognito_gen = yaml.safe_load(f) or {}
    ctx = check_context_make(config, subsystem_gen["api_endpoint"], subsystem_gen["access"], cognito_gen)
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("provider_function_arn") or not gen.get("edge_url"):
        raise SystemExit("config_gen.yaml has no provider or no edge: run ensure_architect.py first")
    ctx.update({
        "gen": gen, "subsystem_gen": subsystem_gen, "template_name": config[CONFIG_KEY]["template_name"],
        "role": (config[CONFIG_KEY]["use"].get("role_list") or [""])[0],
        "launcher": Ec2Launcher(lambda service, region: aws_client_make(config, service, region), config["name_prefix"]),
    })
    return ctx


def api(page, service_id, name, params=None):
    return page.call("POST", "/api/call", {"target": {"serviceId": service_id}, "api": name, "params": params or {}})


def api_data(page, service_id, name, params=None):
    answer = api(page, service_id, name, params)
    if answer["code"] != 0:
        raise TestFail(f"{name} answered {answer['code']}: {answer.get('message')}")
    return answer["data"]


def public_call(ctx, service_id, name, params):
    _status, _headers, payload = http_call("POST", f"{ctx['api']}/public/api/call", body={"serviceId": service_id, "api": name, "params": params})
    if not isinstance(payload, dict) or "code" not in payload:
        raise TestFail(f"the route answered to anybody was not answered in the response format: {payload}")
    return payload


def channel_wait(page, service_id, state_list, wait_sec, what):
    """the channel asked until its state is one of state_list -> the channel."""
    time_end = time.time() + wait_sec
    channel = {}
    while time.time() < time_end:
        channel = api_data(page, service_id, "channelGet")["channel"]
        if channel["state"] in state_list:
            return channel
        if not channel["isOnAir"]:
            raise TestFail(f"the session ended while {what}: {channel.get('sessionLast')}")
        time.sleep(POLL_SEC)
    raise TestFail(f"{what} did not happen within {wait_sec} seconds (the channel is {channel.get('state')})")


def played_check(ctx, region, service_id, played, what):
    """what the browser without a window saw of a stream. when it did not
    play: what the player went through, and what the agent of the machine
    wrote of who it let in, before the check fails."""
    play = (played or {}).get("play") or {}
    stat_max = play.get("statMax") or {}
    is_playing = (play.get("state") or {}).get("status") == "playing"
    if not is_playing:
        print(f"  the player: {json.dumps(play.get('stateList') or play.get('state') or played)[:900]}")
        for one in ctx["launcher"].list(region):
            if one["serviceId"] == service_id:
                print(console_tail(lambda service, region_one: aws_client_make(ctx["config"], service, region_one), region, one["instanceId"], 30))
    check(is_playing, f"{what}: it plays ({play.get('kindPlayed')}, {play.get('secondToPlaying')} s to the first picture)")
    check((stat_max.get("frameDecoded") or 0) > 30, f"{what}: frames are decoded ({stat_max.get('frameDecoded')}, {stat_max.get('framerate')} a second, {play.get('picture')})")
    check((stat_max.get("audioLevel") or 0) > 0, f"{what}: the sound is heard (level {stat_max.get('audioLevel')})")


def schedule_check(ctx, owner, service_id, session):
    """the second thing that ends a session: a schedule at its end time, which
    invokes the provider. it is there, set to the end time; and what it will
    send is sent now, by hand: the provider answers that the time has not come."""
    scheduler = aws_client_make(ctx["config"], "scheduler")
    is_read, schedule = step_try(
        "the schedule of the session read (only to check that it is there)",
        scheduler.get_schedule, Name=f"{SCHEDULE_NAME_PREFIX}{session['sessionId']}", GroupName=ctx["gen"]["schedule_group"],
    )
    if is_read:
        check(schedule["State"] == "ENABLED" and schedule["Target"]["Arn"] == ctx["gen"]["provider_function_arn"] and schedule.get("ActionAfterCompletion") == "DELETE", f"a schedule ends the session at its end time ({schedule['ScheduleExpression']}), and is removed after")
        event = json.loads(schedule["Target"]["Input"])
        check(event == {"kind": "livestream", "op": "sessionEnd", "userId": event.get("userId"), "serviceId": service_id, "sessionId": session["sessionId"]}, "naming the session")
        answer = aws_client_make(ctx["config"], "lambda").invoke(FunctionName=ctx["gen"]["provider_function"], Payload=json.dumps(event).encode("utf-8"))
        payload = json.loads(answer["Payload"].read() or b"null")
        check(payload == {"code": 0, "data": {"isEnded": False}}, f"what it sends, sent now by hand, is answered: the end time has not come ({payload})")


# ----------------------------------------------------------------------- https


def check_https(ctx):
    step("the template as the subsystem holds it")
    lambda_client = aws_client_make(ctx["config"], "lambda")
    held = maintain_invoke(lambda_client, ctx["subsystem_gen"]["api_function"], "", "GET", "/maintain/template/get", {"templateName": ctx["template_name"]})
    check(held.get("code") == 0, f"the template {ctx['template_name']} is registered ({held.get('message', '')})")
    template = held["data"]["template"]
    api_by_name = {one["name"]: one for one in template["expose"]["apiList"]}
    check(template["status"] == "ready" and template["expose"]["instance"]["mode"] == "multiple", "it is ready, and an account may hold several channels")
    check(api_by_name["watchEnter"]["callerKindList"] == ["public"] and "public" not in api_by_name["sessionStart"]["callerKindList"], "its apis say who they are answered to")
    print(f"  who may use it: {template['use']['audience']} {template['use'].get('roleList') or template['use'].get('nameList') or ''}, {template['use']['instanceCountMax']} each; {template.get('instanceCount', 0)} channel(s) held")

    step("the edge, off air")
    edge_url = ctx["gen"]["edge_url"].rstrip("/")
    status, _headers, payload = http_call("GET", f"{edge_url}/e/nochannel000/app/stream/llhls.m3u8")
    check(status == 503 and isinstance(payload, dict) and payload.get("code") == -4, f"a channel that is not on air: 503 in the response format ({status})")
    status, _headers, _payload = http_call("GET", f"{edge_url}/watch/")
    check(status == 200, f"the watch page is placed ({status})")
    status, _headers, payload = http_call("GET", f"{edge_url}/watch/config.json")
    check(status == 200 and isinstance(payload, dict) and payload.get("serviceUrl") == ctx["api"], "and names the subsystem of this deployment")

    step("the engines of this deployment now")
    for region in ctx["config"][CONFIG_KEY]["engine"]["region_list"]:
        running = ctx["launcher"].list(region)
        print(f"  {region}: {len(running)} running" + "".join(f"\n    {one['instanceId']} {one['state']} channel {one['serviceId']}" for one in running))


# ------------------------------------------------------------------------ flow


def data_remove(page, overview):
    """every channel the account holds (its engine released first)."""
    for instance in overview.get("instanceList") or []:
        page.data("POST", "/instance/delete", {"serviceId": instance["serviceId"]})


def flow(ctx, args):
    config = ctx["config"]
    region = args.region or config[CONFIG_KEY]["engine"]["region_list"][0]
    profile = args.profile or config[CONFIG_KEY]["engine"]["profile_default"]
    edge_url = ctx["gen"]["edge_url"].rstrip("/")

    step("who may make a channel")
    stranger = account_make(ctx, [])
    session_start(ctx, stranger)
    owner = None
    ffmpeg = None
    service_id = ""
    try:
        page_stranger = ServicePage(ctx, stranger)
        check(page_stranger.data("GET", "/registry")["templateList"] == [], "an account without the role of the product is shown no template")
        refused = page_stranger.call("POST", "/instance/create", {"templateName": ctx["template_name"]})
        check(refused["code"] == -8 and refused["data"]["reason"] == "audience", "and makes no channel: -8 audience")
        owner = account_make(ctx, [ctx["role"]])
        session_start(ctx, owner)
        page = ServicePage(ctx, owner)
        shown = page.data("GET", "/registry")["templateList"]
        check(len(shown) == 1 and shown[0]["name"] == ctx["template_name"] and shown[0]["usage"]["isAllowed"], f"an account holding {ctx['role']} is shown it")

        step("a channel")
        instance = page.data("POST", "/instance/create", {"templateName": ctx["template_name"], "name": "Check channel"})["instance"]
        service_id = instance["serviceId"]
        page.data("POST", "/instance/update", {"serviceId": service_id, "config": dict(instance["config"], region=region, profile=profile, durationMinute=SESSION_MINUTE)})
        channel = api_data(page, service_id, "channelGet")["channel"]
        check(channel["state"] == "offline" and channel["setting"]["region"] == region and channel["setting"]["profile"] == profile, f"made, off air, set to {profile} in {region}")
        check(page_stranger.call("POST", "/api/call", {"target": {"serviceId": service_id}, "api": "channelGet", "params": {}})["code"] == -3, "another account does not reach it: -3")
        key = api_data(page, service_id, "streamKeyGet")["key"]
        link = api_data(page, service_id, "linkCreate", {"passcode": PASSCODE})["link"]
        check(link["url"].startswith(f"{edge_url}/watch/?c={service_id}&l="), "a watch link of the edge")
        waiting = public_call(ctx, service_id, "watchEnter", {"linkId": link["linkId"], "passcode": PASSCODE})
        check(waiting["code"] == 0 and waiting["data"]["state"] == "offline", "a viewer is told the channel is off air")

        step(f"on air: an engine is started ({profile} in {region})")
        time_start = time.time()
        session = api_data(page, service_id, "sessionStart")["session"]
        check(session["state"] == "starting", f"the session is starting (until {session['timeEndPlanned']})")
        channel = channel_wait(page, service_id, ["ready", "live"], READY_WAIT_SEC, "the engine reporting ready")
        boot_sec = round(time.time() - time_start)
        public_name = channel["session"]["engine"]["publicName"]
        check(bool(public_name), f"its agent reported through the subsystem {boot_sec} s after going on air: the channel is ready at {public_name}")
        check(len(ctx["launcher"].list(region)) >= 1, "one machine of this deployment runs")
        wrong = public_call(ctx, service_id, "engineReport", {"sessionId": session["sessionId"], "token": "not-the-token", "state": "stopping"})
        check(wrong["code"] == -8, "a report without the token of the session is refused: -8")
        schedule_check(ctx, owner, service_id, channel["session"])

        step("a stream sent by rtmp")
        ingest = api_data(page, service_id, "streamKeyGet")["ingest"]
        check(ingest["rtmp"] is not None and key in ingest["rtmp"]["streamKey"], "the channel says where a sender sends")
        ffmpeg = subprocess.Popen(
            ffmpeg_push_command(f"{ingest['rtmp']['server']}/{ingest['rtmp']['streamKey']}", PUSH_SEC),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        channel = channel_wait(page, service_id, ["live"], LIVE_WAIT_SEC, "the agent reporting the sender")
        stat = channel["session"]["stat"]
        check(stat.get("isLive") is True, f"the agent reports it live: {json.dumps({key_one: stat.get(key_one) for key_one in ('bitrateIn', 'video', 'audio', 'viewerCount')})}")

        step("watched: the preview of the console, and a viewer by the link")
        preview = api_data(page, service_id, "previewGet")
        check(preview["state"] == "live" and preview["sourceList"][0]["kind"] == "webrtc", "the console is given where to watch")
        played_check(ctx, region, service_id, play_run(["--play", json.dumps(preview["sourceList"][:1]), "--seconds", str(PLAY_SEC)]), "the preview")
        need = public_call(ctx, service_id, "watchEnter", {"linkId": link["linkId"]})
        check(need["code"] == -8 and need["data"]["reason"] == "passcodeRequired", "the link asks its passcode")
        entered = public_call(ctx, service_id, "watchEnter", {"linkId": link["linkId"], "passcode": PASSCODE})
        check(entered["code"] == 0 and entered["data"]["state"] == "live" and entered["data"]["title"] == "Check channel", "a viewer is let in without an account")
        played_check(ctx, region, service_id, play_run(["--play", json.dumps(entered["data"]["sourceList"][:1]), "--seconds", str(PLAY_SEC)]), "the viewer")
        llhls = next((one for one in entered["data"]["sourceList"] if one["kind"] == "llhls"), None)
        if llhls is not None:
            status, _headers, _payload = http_call("GET", llhls["url"])
            check(status == 200, f"ll-hls answers through the edge with the viewer's token ({status})")
            status, _headers, _payload = http_call("GET", llhls["url"].split("?")[0])
            check(status != 200, f"and not without one ({status})")
        channel = api_data(page, service_id, "channelGet")["channel"]
        print(f"  viewers the agent counted last: {channel['session']['stat'].get('viewerCount')}")

        step("off air: the engine is released")
        stopped = api_data(page, service_id, "sessionStop")["session"]
        check(stopped["state"] == "ended" and stopped["endReason"] == "stopped", f"the session ended after {round(stopped['durationMs'] / 1000)} s, about ${stopped['costAboutUsd']}")
        time_end = time.time() + 120
        running = ctx["launcher"].list(region)
        while [one for one in running if one["serviceId"] == service_id] and time.time() < time_end:
            time.sleep(POLL_SEC)
            running = ctx["launcher"].list(region)
        check(not [one for one in running if one["serviceId"] == service_id], "its machine is terminated")
        status, _headers, payload = http_call("GET", f"{edge_url}/e/{service_id}/app/stream/llhls.m3u8")
        time_end = time.time() + 60
        while status != 503 and time.time() < time_end:
            time.sleep(POLL_SEC)
            status, _headers, payload = http_call("GET", f"{edge_url}/e/{service_id}/app/stream/llhls.m3u8")
        check(status == 503, "the edge says the channel is not on air")
        check(api_data(page, service_id, "sessionList")["sessionCount"] == 1, "the channel keeps the session in its history")
    finally:
        if ffmpeg is not None and ffmpeg.poll() is None:
            ffmpeg.terminate()
        step("removal")
        # whatever happened above: nothing of this check is left running or kept
        for user in (owner, stranger):
            if user is not None:
                account_remove(ctx, user, data_remove)
        left = [one for one in ctx["launcher"].list(region) if service_id and one["serviceId"] == service_id and one["state"] in ("pending", "running")]
        for one in left:
            ctx["launcher"].terminate(region, one["instanceId"])
        print(f"  engines of the check left running: {len(left)}" + (" (terminated now)" if left else ""))


# --------------------------------------------------------------------- account


def account_print(ctx):
    step(f"a throwaway account holding {ctx['role']}")
    user = account_make(ctx, [ctx["role"]])
    session_start(ctx, user)
    print(f"  user name   {user['username']}")
    print(f"  password    {user['password']}")
    print(f"  remove it   python3 check_deploy.py account-remove --username {user['username']} --password '{user['password']}'")


def account_remove_named(ctx, args):
    if not args.username or not args.password:
        raise SystemExit("name the account: --username and --password, as `check_deploy.py account` printed them")
    user = {"username": args.username, "password": args.password}
    session_start(ctx, user)
    account_remove(ctx, user, data_remove)


def clean(ctx):
    step("every engine of this deployment terminated")
    for region in ctx["config"][CONFIG_KEY]["engine"]["region_list"]:
        running = ctx["launcher"].list(region)
        for one in running:
            ctx["launcher"].terminate(region, one["instanceId"])
            print(f"  {region}: terminated {one['instanceId']} (channel {one['serviceId']})")
        if not running:
            print(f"  {region}: none running")
    print("  a session whose engine was terminated here is closed by the next read of its channel")


def main():
    parser = argparse.ArgumentParser(description="the check of the deployed livestream")
    parser.add_argument("part", nargs="?", default="all", choices=["all", "https", "flow", "account", "account-remove", "clean"])
    parser.add_argument("--region", default="", help="flow: where the engine of the check runs")
    parser.add_argument("--profile", default="", help="flow: the profile of the engine of the check")
    parser.add_argument("--username")
    parser.add_argument("--password")
    args = parser.parse_args()
    ctx = ctx_make()
    try:
        if args.part == "account":
            account_print(ctx)
        elif args.part == "account-remove":
            account_remove_named(ctx, args)
        elif args.part == "clean":
            clean(ctx)
        else:
            if args.part in ("all", "https"):
                check_https(ctx)
            if args.part in ("all", "flow"):
                flow(ctx, args)
            print(f"\nall {check_count()} checks passed")
    except TestFail as error:
        denied_report()
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    return 2 if denied_report() else 0


if __name__ == "__main__":
    sys.exit(main())
