# the livestream service: the script of the service template "livestream" of
# the backend service subsystem (/_doc_page_service; the provider contract:
# @react-doc/backend_remote/service/doc/remote-service-contract.md). what it
# is for and how it is built: ../livestream_impl.md.
#
# a script of the service layer of react-doc: a class with `expose` and
# methods marked @api, as a desk loads one from a folder. here it runs behind
# the frame of a provider (/aws_utils/service_provider_util.py), once per
# call, as the instance the subsystem names. it knows no boto3: what touches a
# platform is handed to it as context.resource, so the same class runs in a
# lambda and in a test of this machine.
#
#   context.owner      { userId, userName }: the account that holds the channel
#   context.service_id the instance: ONE CHANNEL. everything below is kept per
#                      (owner.userId, service_id)
#   context.config     the settings of the channel (the instance config)
#   context.resource   db        the table (get, query, transact, batch_delete)
#                      launcher  the engines (launch, describe, terminate, list)
#                      edge      what is on air at the edge (put, delete)
#                      schedule  what ends a session at its end time (set, delete)
#                      config    what the deployment says (config_gen.service_config_build)
#                      engine_file  { agent, token, server }: what an engine is booted with
#
# START READING HERE: session_start() (an engine started), engine_report()
# (what its agent says, and what it is told), session_settle() (what every
# read does about a session whose engine is not what the row says), and
# session_end() (the one place an engine is released).
#
#   (off air) -- sessionStart --> starting -- the agent says ready --> ready <--> live
#                                    |                                |          |
#                                    +--- no report in time: failed   +----+-----+
#                                                                          |
#                           sessionStop | the end time | no sender | the engine gone
#                                                                          v
#                                                                        ended
#
# three things end a session, each alone enough: the person (sessionStop), a
# schedule at the end time (session_end_scheduled), and the engine itself (its
# agent shuts the machine down, and says so in a last report). whatever reads
# the channel later closes a session whose engine is gone (session_settle).

from service_define import Service, ServiceError, api, param, returns

from livestream_engine import engine_user_data_build
from livestream_token import key_hash, key_hash_is, secret_make, token_sign
from storage_db import DbConflict

STATE_STARTING = "starting"
# what the agent of an engine says before its engine answers: the session stays starting
STATE_BOOTING = "booting"
STATE_READY = "ready"
STATE_LIVE = "live"
STATE_STOPPING = "stopping"
STATE_ENDED = "ended"
STATE_FAILED = "failed"
STATE_OPEN_LIST = [STATE_STARTING, STATE_READY, STATE_LIVE]

END_REASON_STOPPED = "stopped"
END_REASON_TIME_UP = "timeUp"
END_REASON_IDLE = "idle"
END_REASON_ENGINE_GONE = "engineGone"
END_REASON_BOOT = "bootFailed"
END_REASON_REMOVED = "removed"
# what the agent of an engine says it stops for -> why the session ended
END_REASON_BY_STOP = {"idle": END_REASON_IDLE, "timeUp": END_REASON_TIME_UP, "told": END_REASON_STOPPED}

# what a viewer is told of a channel
WATCH_STATE_LIVE = "live"
WATCH_STATE_READY = "ready"
WATCH_STATE_OFFLINE = "offline"

EVENT_KIND = "livestream"
EVENT_OP_SESSION_END = "sessionEnd"

KEY_LENGTH = 24
KEY_HINT_LENGTH = 4
LINK_ID_LENGTH = 16
NAME_LENGTH_MAX = 120
PASSCODE_LENGTH_MAX = 64
STAT_KEY_LIST = ["isLive", "viewerCount", "bitrateIn", "video", "audio", "timeLiveStartedMs", "timeLastSenderMs", "load1"]
# an engine is given this long after its planned end before a read ends the session itself
END_GRACE_MS = 90 * 1000
MINUTE_MS = 60 * 1000
HOUR_MS = 60 * MINUTE_MS
APP_NAME = "app"
STREAM_NAME = "stream"


def pk_user(user_id):
    return f"u#{user_id}"


def sk_channel(service_id):
    return f"channel#{service_id}"


def sk_session_prefix(service_id):
    return f"session#{service_id}#"


def sk_session(service_id, session_id):
    return f"{sk_session_prefix(service_id)}{session_id}"


def sk_link_prefix(service_id):
    return f"link#{service_id}#"


def sk_link(service_id, link_id):
    return f"{sk_link_prefix(service_id)}{link_id}"


class Livestream(Service):
    expose = {
        "meta": {
            "label": "Livestream",
            "description": "A channel to stream to from OBS or a browser, watched in real time. The engine of a channel "
                           "is a machine started when it goes on air and released when it goes off.",
            "author": "aws_oa",
            "version": "1.0.0",
            "tagList": ["media", "livestream"],
        },
        # an account holds several channels, each with its own key, links, sessions and engine
        "instance": {"mode": "multiple", "label": "Channel"},
        "configDefineList": [
            {"key": "profile", "type": "string", "default": "",
             "description": "the machine of the engine and what it does to the picture; empty: the default of the deployment"},
            {"key": "region", "type": "string", "default": "",
             "description": "where the engine runs; empty: the first region of the deployment"},
            {"key": "durationMinute", "type": "integer", "default": 120,
             "description": "how long a session lasts when going on air names no time"},
            {"key": "idleStopMinute", "type": "integer", "default": 15,
             "description": "an engine nobody sends to for this long ends its session by itself"},
            {"key": "isLlhlsOn", "type": "boolean", "default": True,
             "description": "viewers whose browser cannot play WebRTC are offered LL-HLS (a few seconds behind)"},
        ],
    }

    # ================================================================ hooks

    def on_create(self):
        """the channel made, with a stream key of its own."""
        key = secret_make(KEY_LENGTH)
        row = {
            "pk": self.pk, "sk": sk_channel(self.service_id), "serviceId": self.service_id,
            "key": key, "keyHash": key_hash(key), "sessionIdActive": "",
            "timeCreated": self.time_ms, "timeKeyMade": self.time_ms,
        }
        self.db.transact([{"op": "put", "row": row}])

    def stop(self):
        """the channel disabled, or about to be removed: nothing of it is left running."""
        channel = self.db.get(self.pk, sk_channel(self.service_id))
        if channel is None:
            return
        session = self.session_active_get(channel)
        if session is not None:
            self.session_end(channel, session, END_REASON_REMOVED, "the channel was disabled or removed")

    def on_destroy(self):
        """everything kept for the channel removed: its row, its sessions, its links."""
        self.stop()
        key_list = [(self.pk, sk_channel(self.service_id))]
        for prefix in (sk_session_prefix(self.service_id), sk_link_prefix(self.service_id)):
            key_list.extend((row["pk"], row["sk"]) for row in self.db.query(self.pk, prefix))
        self.db.batch_delete(key_list)

    def health(self):
        """what the channel holds that costs now: its engine, when it is on air."""
        channel = self.db.get(self.pk, sk_channel(self.service_id))
        session = self.session_active_get(channel) if channel is not None else None
        if session is None:
            return {"health": "healthy", "message": "off air: nothing is running", "resourceList": []}
        engine = session.get("engine") or {}
        return {
            "health": "healthy",
            "message": f"on air ({session['state']})",
            "resourceList": [{
                "kind": "engine",
                "label": f"{engine.get('instanceType', '')} in {session.get('region', '')}",
                "state": session["state"],
                "timeSince": self.context.time_text(session["timeCreated"]),
                "note": f"about ${price_text(engine.get('pricePerHourUsd'))} an hour, until {self.context.time_text(session['timeEndPlanned'])}",
            }],
        }

    # ============================================================ the channel

    @api(kind="query", description="the channel: its settings, how to send to it, the session on air, its watch links",
         result=returns("object", "{ channel }"))
    def channelGet(self):
        channel = self.channel_get()
        session = self.session_settle(channel, self.session_active_get(channel))
        return {"channel": self.channel_answer(channel, session)}

    @api(kind="query", description="the stream key of the channel and the addresses a sender is set up with",
         result=returns("object", "{ key, ingest }"))
    def streamKeyGet(self):
        channel = self.channel_get()
        session = self.session_settle(channel, self.session_active_get(channel))
        return {"key": channel["key"], "ingest": self.ingest_answer(channel, session, channel["key"])}

    @api(kind="command", description="a new stream key; an engine on air keeps the key it was started with",
         result=returns("object", "{ key, keyHint }"))
    def streamKeyRotate(self):
        channel = self.channel_get()
        key = secret_make(KEY_LENGTH)
        self.db.transact([{
            "op": "update", "pk": channel["pk"], "sk": channel["sk"],
            "set": {"key": key, "keyHash": key_hash(key), "timeKeyMade": self.time_ms}, "cond": [("exists",)],
        }])
        return {"key": key, "keyHint": key_hint(key)}

    # =========================================================== the sessions

    @api(kind="command", description="the channel goes on air: an engine is started for it",
         params=[param("durationMinute", "integer", "how long the session lasts; 0: what the settings of the channel say", default=0)],
         result=returns("object", "{ session }"))
    def sessionStart(self, durationMinute=0):
        channel = self.channel_get()
        session = self.session_settle(channel, self.session_active_get(channel))
        if session is not None:
            raise ServiceError(-2, "the channel is on air already", {"reason": "onAir", "sessionId": session["sessionId"]})
        return {"session": self.session_answer(self.session_start(channel, durationMinute))}

    @api(kind="command", description="the channel goes off air: its engine is released",
         result=returns("object", "{ session }"))
    def sessionStop(self):
        channel = self.channel_get()
        session = self.session_active_get(channel)
        if session is None:
            raise ServiceError(-2, "the channel is not on air", {"reason": "offAir"})
        return {"session": self.session_answer(self.session_end(channel, session, END_REASON_STOPPED))}

    @api(kind="command", description="a later end of the session on air",
         params=[param("minute", "integer", "how many minutes more")],
         result=returns("object", "{ session }"))
    def sessionExtend(self, minute):
        channel = self.channel_get()
        session = self.session_settle(channel, self.session_active_get(channel))
        if session is None:
            raise ServiceError(-2, "the channel is not on air", {"reason": "offAir"})
        minute_max = int(self.limit["sessionMinuteMax"])
        time_end = session["timeEndPlanned"] + int(minute) * MINUTE_MS
        if int(minute) < 1 or time_end - session["timeCreated"] > minute_max * MINUTE_MS:
            raise ServiceError(-10, f"a session lasts {minute_max} minutes at most, extensions included", {"limit": "sessionMinuteMax"})
        self.session_patch(session, {"timeEndPlanned": time_end})
        self.schedule.set(session["sessionId"], time_end, self.schedule_input(session))
        return {"session": self.session_answer(session)}

    @api(kind="query", description="the sessions the channel had, the newest first",
         params=[param("limit", "integer", "how many at most", default=30)],
         result=returns("object", "{ sessionList, sessionCount }"))
    def sessionList(self, limit=30):
        row_list = list(reversed(self.db.query(self.pk, sk_session_prefix(self.service_id))))
        limit = max(1, min(int(limit), 200))
        return {"sessionList": [self.session_answer(row) for row in row_list[:limit]], "sessionCount": len(row_list)}

    @api(kind="query", description="where the person watches their own stream now: sources with a token of a few minutes",
         result=returns("object", "{ state, sourceList, timeExpire, timeExpireMs }"))
    def previewGet(self):
        channel = self.channel_get()
        session = self.session_settle(channel, self.session_active_get(channel))
        if session is None or session["state"] == STATE_STARTING:
            return {"state": session["state"] if session else WATCH_STATE_OFFLINE, "sourceList": [], "timeExpire": "", "timeExpireMs": 0}
        time_expire = self.time_ms + int(self.config_session["previewTokenMinute"]) * MINUTE_MS
        token = token_sign(session["secret"], {"k": "play", "e": time_expire // 1000})
        return {
            "state": session["state"], "sourceList": self.source_list_build(token),
            "timeExpire": self.context.time_text(time_expire), "timeExpireMs": time_expire,
        }

    # ============================================================== the links

    @api(kind="command", description="a watch link: an address viewers open without an account",
         params=[
             param("name", "string", "what the link is called; empty: Link, Link 2, ...", default=""),
             param("passcode", "string", "asked of a viewer before the stream is shown; empty: none", default=""),
             param("expireHour", "integer", "the link ends after this many hours; 0: never", default=0),
         ],
         result=returns("object", "{ link }"))
    def linkCreate(self, name="", passcode="", expireHour=0):
        self.channel_get()
        row_list = self.db.query(self.pk, sk_link_prefix(self.service_id))
        count_max = int(self.limit["linkCountMax"])
        if len(row_list) >= count_max:
            raise ServiceError(-10, f"a channel has {count_max} watch links at most", {"limit": "linkCountMax"})
        link_id = self.context.id_random_make()[:LINK_ID_LENGTH]
        row = {
            "pk": self.pk, "sk": sk_link(self.service_id, link_id), "serviceId": self.service_id, "linkId": link_id,
            "name": name_read(name) or name_next("Link", [one.get("name") for one in row_list]),
            "passcode": passcode_read(passcode), "isEnabled": True,
            "timeExpire": self.time_ms + int(expireHour) * HOUR_MS if int(expireHour) > 0 else 0,
            "enterCount": 0, "failCount": 0, "timeFailLock": 0, "timeCreated": self.time_ms, "timeEntered": 0,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        return {"link": self.link_answer(row)}

    @api(kind="command", description="a watch link changed: its name, its passcode, whether it lets viewers in, its end",
         params=[
             param("linkId", "string", "the link"),
             param("name", "string", "a new name", default=None, isRequired=False),
             param("passcode", "string", "a new passcode; empty: none", default=None, isRequired=False),
             param("isEnabled", "boolean", "false: nobody new is let in", default=None, isRequired=False),
             param("expireHour", "integer", "ends this many hours from now; 0: never", default=None, isRequired=False),
         ],
         result=returns("object", "{ link }"))
    def linkUpdate(self, linkId, name=None, passcode=None, isEnabled=None, expireHour=None):
        row = self.link_get(linkId)
        patch = {}
        if name is not None:
            patch["name"] = name_read(name)
            if not patch["name"]:
                raise ServiceError(-1, "the name of a link is not empty")
        if passcode is not None:
            patch.update({"passcode": passcode_read(passcode), "failCount": 0, "timeFailLock": 0})
        if isEnabled is not None:
            patch["isEnabled"] = bool(isEnabled)
        if expireHour is not None:
            patch["timeExpire"] = self.time_ms + int(expireHour) * HOUR_MS if int(expireHour) > 0 else 0
        if patch:
            self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": patch, "cond": [("exists",)]}])
            row.update(patch)
        return {"link": self.link_answer(row)}

    @api(kind="command", description="a watch link removed: its address lets nobody in any more",
         params=[param("linkId", "string", "the link")],
         result=returns("object", "{ linkId }"))
    def linkRemove(self, linkId):
        row = self.link_get(linkId)
        self.db.batch_delete([(row["pk"], row["sk"])])
        return {"linkId": linkId}

    # ==================================================== answered to anybody

    @api(kind="query", callerKindList=["public"],
         description="a viewer with a watch link let in: what the channel is called, whether it is on air, where it is played",
         params=[
             param("linkId", "string", "the link of the address"),
             param("passcode", "string", "what the viewer typed, when the link asks one", default=""),
         ],
         result=returns("object", "{ title, state, sourceList, pollSecond }"))
    def watchEnter(self, linkId, passcode=""):
        link = self.link_open_get(linkId, passcode)
        channel = self.db.get(self.pk, sk_channel(self.service_id))
        session = self.session_settle(channel, self.session_active_get(channel)) if channel is not None else None
        answer = {"title": self.context.name, "state": WATCH_STATE_OFFLINE, "sourceList": [], "pollSecond": 15}
        if session is None or session["state"] == STATE_STARTING:
            return answer
        time_expire = session["timeEndPlanned"] + END_GRACE_MS
        if link.get("timeExpire"):
            time_expire = min(time_expire, link["timeExpire"])
        token = token_sign(session["secret"], {"k": "play", "e": time_expire // 1000, "l": link["linkId"]})
        answer.update({
            "state": WATCH_STATE_LIVE if session["state"] == STATE_LIVE else WATCH_STATE_READY,
            "sourceList": self.source_list_build(token),
            "pollSecond": 15 if session["state"] == STATE_LIVE else 4,
        })
        self.db.transact([{
            "op": "update", "pk": link["pk"], "sk": link["sk"],
            "set": {"timeEntered": self.time_ms}, "add": {"enterCount": 1}, "cond": [("exists",)],
        }])
        return answer

    @api(kind="command", callerKindList=["public"],
         description="the agent of an engine saying how it is; answered with what it should do",
         params=[
             param("sessionId", "string", "the session the engine was started for"),
             param("token", "string", "the report token of that session"),
             param("state", "string", "booting | ready | live | stopping"),
             param("stat", "object", "what flows: { publicName, publicIp, isLive, viewerCount, bitrateIn, video, audio, stopReason }", default=None, isRequired=False),
         ],
         result=returns("object", "{ command: run | stop, timeEndMs }"))
    def engineReport(self, sessionId, token, state, stat=None):
        return self.engine_report(sessionId, token, state, stat or {})

    # ======================================================== the core logic

    def session_start(self, channel, duration_minute):
        """an engine started for the channel. the session row is written
        first, so an engine that was launched is never one nobody knows of."""
        profile_name, profile, region = self.setting_read()
        minute = int(duration_minute) or int(self.context.config.get("durationMinute") or self.config_session["durationMinuteDefault"])
        minute_max = int(self.limit["sessionMinuteMax"])
        if minute < 1 or minute > minute_max:
            raise ServiceError(-1, f"a session lasts between 1 and {minute_max} minutes")
        session_id = self.context.id_make()
        report_token = secret_make()
        session = {
            "pk": self.pk, "sk": sk_session(self.service_id, session_id), "serviceId": self.service_id, "sessionId": session_id,
            "state": STATE_STARTING, "isOpen": True, "stateList": [{"state": STATE_STARTING, "time": self.time_ms}],
            "profileName": profile_name, "region": region,
            "engine": {"instanceId": "", "instanceType": profile["instanceType"], "publicName": "", "publicIp": "",
                       "pricePerHourUsd": price_get(profile, region)},
            "secret": secret_make(), "reportHash": key_hash(report_token), "keyHash": channel["keyHash"],
            "timeCreated": self.time_ms, "timeEndPlanned": self.time_ms + minute * MINUTE_MS,
            "timeReady": 0, "timeLive": 0, "timeEnded": 0, "timeReport": 0, "endReason": "", "message": "", "stat": {},
            "actor": self.actor_get(),
        }
        try:
            self.db.transact([
                {"op": "put", "row": session, "cond": [("absent",)]},
                {"op": "update", "pk": channel["pk"], "sk": channel["sk"], "set": {"sessionIdActive": session_id},
                 "cond": [("exists",), ("eq", "sessionIdActive", channel.get("sessionIdActive") or "")]},
            ])
        except DbConflict:  # another request took the channel on air meanwhile
            raise ServiceError(-2, "the channel is going on air already", {"reason": "onAir"})
        channel["sessionIdActive"] = session_id
        spec = self.engine_spec_build(channel, session, profile_name, profile, report_token)
        try:
            user_data = engine_user_data_build(spec, self.engine_file["agent"], self.engine_file["token"], self.engine_file["server"])
            launched = self.launcher.launch(spec, user_data)
        except Exception as error:  # the platform refused (a quota, a type the region has not): the session ends as failed
            self.session_end(channel, session, END_REASON_BOOT, f"the engine could not be started: {type(error).__name__}: {error}", state=STATE_FAILED)
            raise ServiceError(-1, f"the engine could not be started: {error}", {"reason": "engineLaunch"})
        engine = dict(session["engine"], instanceId=launched["instanceId"], instanceType=launched.get("instanceType") or profile["instanceType"])
        self.session_patch(session, {"engine": engine})
        self.schedule.set(session_id, session["timeEndPlanned"], self.schedule_input(session))
        return session

    def engine_report(self, session_id, token, state, stat):
        """what the agent of an engine says, written into its session; the
        answer tells it to go on (with the end time as it is now) or to stop.
        a report is believed by its token alone: nobody is signed in here.

        the FIRST report comes while the machine still boots ("booting") and
        says how the machine is reached: the edge is told then, because it
        takes the edge some tens of seconds to send a channel to a new place,
        and the engine needs longer than that to come up. the agent says
        "ready" only once the edge sends the channel to its machine."""
        session = self.db.get(self.pk, sk_session(self.service_id, str(session_id)))
        if session is None or not key_hash_is(str(token), session.get("reportHash") or ""):
            raise ServiceError(-8, "this is no report of an engine of the channel", {"reason": "reportRefused"})
        if not session.get("isOpen"):
            return {"command": "stop", "timeEndMs": session.get("timeEndPlanned") or 0}
        channel = self.db.get(self.pk, sk_channel(self.service_id))
        if state == STATE_STOPPING:
            reason = END_REASON_BY_STOP.get(str(stat.get("stopReason") or ""), END_REASON_ENGINE_GONE)
            self.session_end(channel, session, reason)
            return {"command": "stop", "timeEndMs": session["timeEndPlanned"]}
        patch = {"timeReport": self.time_ms, "stat": {key: stat[key] for key in STAT_KEY_LIST if key in stat}}
        engine = dict(session.get("engine") or {})
        public_name = str(stat.get("publicName") or engine.get("publicName") or "")
        if public_name and public_name != engine.get("publicName"):
            # the engine says where it is: from now on the edge sends the channel there
            engine.update({"publicName": public_name, "publicIp": str(stat.get("publicIp") or "")})
            patch["engine"] = engine
            self.edge.put(self.service_id, {"d": public_name, "p": int(self.config_engine["port"]["signalling"])})
        state_next = STATE_LIVE if state == STATE_LIVE else STATE_READY
        if state == STATE_BOOTING:
            state_next = session["state"]
        if state_next != session["state"]:
            patch.update(self.state_patch(session, state_next))
            if state_next == STATE_READY and not session.get("timeReady"):
                patch["timeReady"] = self.time_ms
            if state_next == STATE_LIVE and not session.get("timeLive"):
                patch["timeLive"] = self.time_ms
        self.session_patch(session, patch)
        return {"command": "run", "timeEndMs": session["timeEndPlanned"]}

    def session_settle(self, channel, session):
        """a session as it really is, before it is answered: one whose engine
        never reported, whose end time passed, or whose engine is gone is
        ended here. returns the session when it is still open, else None."""
        if session is None:
            return None
        age_ms = self.time_ms - session["timeCreated"]
        if session["state"] == STATE_STARTING and age_ms > int(self.config_session["bootTimeoutMinute"]) * MINUTE_MS:
            self.session_end(channel, session, END_REASON_BOOT, "the engine did not report in time", state=STATE_FAILED)
            return None
        if self.time_ms > session["timeEndPlanned"] + END_GRACE_MS:
            self.session_end(channel, session, END_REASON_TIME_UP)
            return None
        # nothing heard of the engine for a while: the platform is asked whether it still runs (once per while)
        time_heard = max(session.get("timeReport") or 0, session.get("timeEngineChecked") or 0, session["timeCreated"])
        if self.time_ms - time_heard > int(self.config_session["reportStaleSec"]) * 1000:
            if self.engine_is_gone(session):
                self.session_end(channel, session, END_REASON_ENGINE_GONE, "the engine ended by itself")
                return None
            self.session_patch(session, {"timeEngineChecked": self.time_ms})
        return session

    def session_end(self, channel, session, reason, message="", state=STATE_ENDED):
        """THE one place an engine is released: its instance terminated, its
        entry of the edge removed, its schedule dropped, the session closed
        and the channel off air. every step holds when it was done before."""
        engine = session.get("engine") or {}
        instance_id = engine.get("instanceId") or self.engine_orphan_find(session)
        if instance_id:
            self.launcher.terminate(session["region"], instance_id)
        self.edge.delete(self.service_id)
        self.schedule.delete(session["sessionId"])
        patch = dict(self.state_patch(session, state, message), isOpen=False, timeEnded=self.time_ms, endReason=reason, message=message)
        self.session_patch(session, patch)
        if channel is not None and channel.get("sessionIdActive") == session["sessionId"]:
            self.db.transact([{
                "op": "update", "pk": channel["pk"], "sk": channel["sk"], "set": {"sessionIdActive": ""}, "cond": [("exists",)],
            }])
            channel["sessionIdActive"] = ""
        self.session_prune()
        return session

    def session_end_scheduled(self, session_id):
        """the schedule of a session fired: the session is ended when its end
        time has come (an extension moved the schedule, so one that fires
        early for the time as it is now only waits for the next)."""
        session = self.db.get(self.pk, sk_session(self.service_id, session_id))
        if session is None or not session.get("isOpen"):
            return {"isEnded": False}
        if self.time_ms + 5000 < session["timeEndPlanned"]:
            self.schedule.set(session_id, session["timeEndPlanned"], self.schedule_input(session))
            return {"isEnded": False}
        self.session_end(self.db.get(self.pk, sk_channel(self.service_id)), session, END_REASON_TIME_UP)
        return {"isEnded": True}

    # ========================================================== small pieces

    @property
    def db(self):
        return self.context.resource["db"]

    @property
    def launcher(self):
        return self.context.resource["launcher"]

    @property
    def edge(self):
        return self.context.resource["edge"]

    @property
    def schedule(self):
        return self.context.resource["schedule"]

    @property
    def engine_file(self):
        return self.context.resource["engine_file"]

    @property
    def limit(self):
        return self.context.resource["config"]["limit"]

    @property
    def config_session(self):
        return self.context.resource["config"]["session"]

    @property
    def config_engine(self):
        return self.context.resource["config"]["engine"]

    @property
    def pk(self):
        return pk_user(self.context.owner["userId"])

    @property
    def service_id(self):
        return self.context.service_id

    @property
    def time_ms(self):
        return self.context.time_ms

    def actor_get(self):
        caller = self.context.caller
        user = getattr(caller, "user", None) or {}
        return {"userId": user.get("userId") or "", "clientInstanceId": getattr(caller, "client_instance_id", "") or ""}

    def channel_get(self):
        channel = self.db.get(self.pk, sk_channel(self.service_id))
        if channel is None:
            raise ServiceError(-3, "the channel is not there: it was never made, or it was removed")
        return channel

    def link_get(self, link_id):
        row = self.db.get(self.pk, sk_link(self.service_id, str(link_id)))
        if row is None:
            raise ServiceError(-3, f"no watch link {link_id}")
        return row

    def link_open_get(self, link_id, passcode):
        """the link a viewer names, when it lets them in. a link that is none,
        disabled or ended is one answer: nothing tells them apart."""
        link = self.db.get(self.pk, sk_link(self.service_id, str(link_id)))
        is_ended = link is not None and link.get("timeExpire") and link["timeExpire"] <= self.time_ms
        if link is None or not link.get("isEnabled") or is_ended:
            raise ServiceError(-3, "this watch link is not there, or it has ended")
        if not link.get("passcode"):
            return link
        if link.get("timeFailLock", 0) > self.time_ms:
            raise ServiceError(-8, "too many wrong passcodes: try again later", {"reason": "locked"})
        if not passcode:
            raise ServiceError(-8, "this link asks a passcode", {"reason": "passcodeRequired"})
        if key_hash_is(str(passcode), key_hash(link["passcode"])):
            return link
        fail_count = int(link.get("failCount") or 0) + 1
        patch = {"failCount": fail_count}
        if fail_count >= int(self.limit["passcodeFailMax"]):
            patch = {"failCount": 0, "timeFailLock": self.time_ms + int(self.limit["passcodeLockMinute"]) * MINUTE_MS}
        self.db.transact([{"op": "update", "pk": link["pk"], "sk": link["sk"], "set": patch, "cond": [("exists",)]}])
        raise ServiceError(-8, "the passcode is not the one of this link", {"reason": "passcodeWrong"})

    def session_active_get(self, channel):
        """the session the channel has open, or None."""
        session_id = (channel or {}).get("sessionIdActive") or ""
        if not session_id:
            return None
        session = self.db.get(self.pk, sk_session(self.service_id, session_id))
        return session if session is not None and session.get("isOpen") else None

    def session_patch(self, session, patch):
        self.db.transact([{"op": "update", "pk": session["pk"], "sk": session["sk"], "set": patch, "cond": [("exists",)]}])
        session.update(patch)

    def state_patch(self, session, state, note=""):
        """the state of a session is its history: one more entry, the current one being the last."""
        entry = {"state": state, "time": self.time_ms}
        if note:
            entry["note"] = note
        return {"state": state, "stateList": list(session.get("stateList") or []) + [entry]}

    def session_prune(self):
        """a channel keeps its latest sessions only."""
        row_list = [row for row in self.db.query(self.pk, sk_session_prefix(self.service_id)) if not row.get("isOpen")]
        keep_max = int(self.limit["sessionKeepMax"])
        if len(row_list) > keep_max:
            self.db.batch_delete([(row["pk"], row["sk"]) for row in row_list[:len(row_list) - keep_max]])

    def engine_is_gone(self, session):
        """whether the machine of a session is no longer running (asked of the platform)."""
        instance_id = (session.get("engine") or {}).get("instanceId")
        if not instance_id:
            return False
        return self.launcher.describe(session["region"], instance_id)["state"] in ("shutting-down", "terminated", "stopped", "gone")

    def engine_orphan_find(self, session):
        """the machine of a session whose row never learned its id (the write
        after the launch was lost): found by the tags it was launched with."""
        for one in self.launcher.list(session["region"]):
            if one.get("sessionId") == session["sessionId"] and one.get("state") in ("pending", "running"):
                return one["instanceId"]
        return ""

    def setting_read(self):
        """the profile and the region the channel is set to, checked against
        what the deployment has -> (profile name, profile, region)."""
        engine = self.config_engine
        config = self.context.config
        profile_name = str(config.get("profile") or engine["profileDefault"])
        region = str(config.get("region") or engine["regionList"][0])
        if profile_name not in engine["profileByName"]:
            raise ServiceError(-1, f"the channel is set to the profile {profile_name}, which this deployment has not ({', '.join(engine['profileByName'])})", {"reason": "settingInvalid", "key": "profile"})
        if region not in engine["regionList"]:
            raise ServiceError(-1, f"the channel is set to the region {region}, where this deployment starts no engine ({', '.join(engine['regionList'])})", {"reason": "settingInvalid", "key": "region"})
        return profile_name, engine["profileByName"][profile_name], region

    def setting_answer(self):
        """the settings as they hold (the defaults of the deployment where the channel says nothing), and what is wrong with them."""
        engine = self.config_engine
        config = self.context.config
        setting = {
            "profile": str(config.get("profile") or engine["profileDefault"]),
            "region": str(config.get("region") or engine["regionList"][0]),
            "durationMinute": int(config.get("durationMinute") or self.config_session["durationMinuteDefault"]),
            "idleStopMinute": int(config.get("idleStopMinute") or self.config_session["idleStopMinuteDefault"]),
            "isLlhlsOn": config.get("isLlhlsOn") is not False,
        }
        problem_list = []
        if setting["profile"] not in engine["profileByName"]:
            problem_list.append({"key": "profile", "message": f"this deployment has no profile {setting['profile']}"})
        if setting["region"] not in engine["regionList"]:
            problem_list.append({"key": "region", "message": f"this deployment starts no engine in {setting['region']}"})
        return setting, problem_list

    def option_answer(self):
        """what a channel may be set to."""
        engine = self.config_engine
        return {
            "profileList": [
                {"name": name, "label": profile["label"], "says": profile["says"], "instanceType": profile["instanceType"],
                 "pricePerHourUsd": dict(profile["pricePerHourUsd"])}
                for name, profile in engine["profileByName"].items()
            ],
            "regionList": list(engine["regionList"]),
            "sessionMinuteMax": int(self.limit["sessionMinuteMax"]),
            "linkCountMax": int(self.limit["linkCountMax"]),
        }

    def engine_spec_build(self, channel, session, profile_name, profile, report_token):
        """what an engine is started with (livestream_engine.py reads it)."""
        engine = self.config_engine
        setting, _problem_list = self.setting_answer()
        return {
            "serviceId": self.service_id, "sessionId": session["sessionId"], "userId": self.context.owner["userId"],
            "region": session["region"], "instanceType": profile["instanceType"],
            "imageParameter": engine["imageParameter"], "image": engine["image"],
            "profileName": profile_name, "profile": profile, "isLlhlsOn": setting["isLlhlsOn"],
            "keyHash": channel["keyHash"], "secret": session["secret"],
            "reportToken": report_token, "reportUrl": self.context.resource["config"]["subsystem"]["reportUrl"],
            "reportIntervalSec": int(self.config_session["reportIntervalSec"]),
            "timeEndMs": session["timeEndPlanned"], "idleStopMinute": setting["idleStopMinute"],
            "port": dict(engine["port"]), "securityGroupName": engine["securityGroupName"],
            "namePrefix": engine["namePrefix"], "sshKeyName": engine.get("sshKeyName") or "",
            "apiToken": secret_make(), "admissionSecret": secret_make(),
            "edgeProbeUrl": f"https://{self.edge_path_get()}/llhls.m3u8",
        }

    def schedule_input(self, session):
        return {
            "kind": EVENT_KIND, "op": EVENT_OP_SESSION_END, "userId": self.context.owner["userId"],
            "serviceId": self.service_id, "sessionId": session["sessionId"],
        }

    def edge_path_get(self):
        """the channel at the edge: {edge}/e/{serviceId}/app/stream."""
        return f"{self.context.resource['config']['edge']['domain']}/e/{self.service_id}/{APP_NAME}/{STREAM_NAME}"

    def source_list_build(self, token):
        """where a stream is played, the one to try first first."""
        setting, _problem_list = self.setting_answer()
        source_list = [{"kind": "webrtc", "url": f"wss://{self.edge_path_get()}?t={token}"}]
        if setting["isLlhlsOn"]:
            source_list.append({"kind": "llhls", "url": f"https://{self.edge_path_get()}/llhls.m3u8?t={token}"})
        return source_list

    def ingest_answer(self, channel, session, key):
        """how a sender is set up. key '': the addresses with the key left out (a listing never holds it)."""
        key_text = key or "{stream key}"
        answer = {
            # the address that never changes, and is encrypted: for OBS (service WHIP) and a browser
            "whip": {"url": f"https://{self.edge_path_get()}?direction=whip&key={key_text}", "isStable": True},
            # straight to the machine: its name is new every session
            "rtmp": None,
        }
        public_name = ((session or {}).get("engine") or {}).get("publicName")
        if public_name:
            answer["rtmp"] = {
                "server": f"rtmp://{public_name}:{self.config_engine['port']['rtmp']}/{APP_NAME}",
                "streamKey": f"{STREAM_NAME}?key={key_text}", "isStable": False,
            }
        return answer

    def link_answer(self, row):
        watch_url = self.context.resource["config"]["edge"]["watchUrl"]
        is_ended = bool(row.get("timeExpire")) and row["timeExpire"] <= self.time_ms
        return {
            "linkId": row["linkId"], "name": row.get("name") or "", "passcode": row.get("passcode") or "",
            "isEnabled": bool(row.get("isEnabled")), "isEnded": is_ended,
            "isLocked": row.get("timeFailLock", 0) > self.time_ms,
            "url": f"{watch_url}?c={self.service_id}&l={row['linkId']}",
            "enterCount": int(row.get("enterCount") or 0),
            "timeCreated": self.context.time_text(row.get("timeCreated")),
            "timeExpire": self.context.time_text(row.get("timeExpire")),
            "timeEntered": self.context.time_text(row.get("timeEntered")),
        }

    def session_answer(self, row):
        engine = row.get("engine") or {}
        time_last = row.get("timeEnded") or self.time_ms
        duration_ms = max(0, time_last - row["timeCreated"])
        price = engine.get("pricePerHourUsd") or 0
        return {
            "sessionId": row["sessionId"], "state": row["state"], "isOpen": bool(row.get("isOpen")),
            "stateList": [dict(one, time=self.context.time_text(one.get("time"))) for one in row.get("stateList") or []],
            "profileName": row.get("profileName") or "", "region": row.get("region") or "",
            "engine": {"instanceType": engine.get("instanceType") or "", "publicName": engine.get("publicName") or "", "pricePerHourUsd": price},
            "endReason": row.get("endReason") or "", "message": row.get("message") or "",
            "stat": dict(row.get("stat") or {}),
            "timeCreated": self.context.time_text(row.get("timeCreated")), "timeReady": self.context.time_text(row.get("timeReady")),
            "timeLive": self.context.time_text(row.get("timeLive")), "timeEnded": self.context.time_text(row.get("timeEnded")),
            "timeEndPlanned": self.context.time_text(row.get("timeEndPlanned")), "timeReport": self.context.time_text(row.get("timeReport")),
            # the same moments as numbers, for what a page counts down
            "timeCreatedMs": row["timeCreated"], "timeEndPlannedMs": row.get("timeEndPlanned") or 0, "timeNowMs": self.time_ms,
            "durationMs": duration_ms, "costAboutUsd": round(price * duration_ms / HOUR_MS, 4),
            "actor": row.get("actor") or {},
        }

    def channel_answer(self, channel, session):
        setting, problem_list = self.setting_answer()
        row_list = self.db.query(self.pk, sk_session_prefix(self.service_id))
        session_last = next((row for row in reversed(row_list) if not row.get("isOpen")), None)
        return {
            "serviceId": self.service_id, "name": self.context.name,
            "isOnAir": session is not None, "state": session["state"] if session else WATCH_STATE_OFFLINE,
            "keyHint": key_hint(channel["key"]), "timeKeyMade": self.context.time_text(channel.get("timeKeyMade")),
            "setting": setting, "settingProblemList": problem_list, "option": self.option_answer(),
            "ingest": self.ingest_answer(channel, session, ""),
            "session": self.session_answer(session) if session else None,
            "sessionLast": self.session_answer(session_last) if session_last else None,
            "sessionCount": len(row_list),
            # in the order they were made (their ids are random, so the table does not say it)
            "linkList": [self.link_answer(row) for row in sorted(self.db.query(self.pk, sk_link_prefix(self.service_id)), key=lambda row: row.get("timeCreated") or 0)],
            "timeCreated": self.context.time_text(channel.get("timeCreated")),
        }


SERVICE_CLASS = Livestream


# ---------------------------------------------------------------- pieces


def event_other(event, provider):
    """an event that is not the subsystem's: the schedule of a session, made by
    session_start(), invoking the function of the provider at the end time
    -> its answer, or None for an event that is none of ours."""
    if not isinstance(event, dict) or event.get("kind") != EVENT_KIND:
        return None
    if event.get("op") != EVENT_OP_SESSION_END:
        return {"code": -3, "message": f"no such event of the livestream: {event.get('op')}"}
    service = provider.service_make({"serviceId": str(event.get("serviceId") or ""), "owner": {"userId": str(event.get("userId") or "")}})
    return {"code": 0, "data": service.session_end_scheduled(str(event.get("sessionId") or ""))}


def key_hint(key):
    return key[-KEY_HINT_LENGTH:]


def name_read(value):
    if not isinstance(value, str) or len(value) > NAME_LENGTH_MAX:
        raise ServiceError(-1, f"a name is a text of at most {NAME_LENGTH_MAX} characters")
    return value.strip()


def passcode_read(value):
    if not isinstance(value, str) or len(value) > PASSCODE_LENGTH_MAX:
        raise ServiceError(-1, f"a passcode is a text of at most {PASSCODE_LENGTH_MAX} characters")
    return value.strip()


def name_next(base, name_used_list):
    """base, base 2, base 3, ...: the first no link of the channel has."""
    name_used_set = set(name_used_list)
    index = 1
    while True:
        name = base if index == 1 else f"{base} {index}"
        if name not in name_used_set:
            return name
        index += 1


def price_get(profile, region):
    """about what an hour of the engine of a profile costs in a region (0 when the config does not say)."""
    price_by_region = profile.get("pricePerHourUsd") or {}
    if region in price_by_region:
        return float(price_by_region[region])
    return float(next(iter(price_by_region.values()), 0))


def price_text(price):
    return f"{float(price or 0):.3f}".rstrip("0").rstrip(".") or "0"
