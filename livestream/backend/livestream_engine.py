# the engine of a session (../livestream_impl.md#the-engine): what a machine is
# started with, and who starts, reads and ends it.
#
# no boto3 is imported here: Ec2Launcher is handed a factory of clients, so the
# same module runs in the provider function, in a script of this machine and,
# with EngineLocal, without any machine at all.
#
# START READING HERE: engine_user_data_build(), what a machine does when it
# boots, then Ec2Launcher.launch().
#
#   a spec                      everything a machine of a session is started with (the provider
#                               builds it from the channel and the config of the deployment):
#     serviceId, sessionId, userId       the channel, its session, its account
#     region, instanceType               where, and which machine
#     imageParameter                     the public ssm parameter naming the machine image
#     image                              the docker image of the engine
#     profileName, profile               the profile of the channel: { label, says, instanceType,
#                                        pricePerHourUsd, video?: { width, height, bitrate,
#                                        framerate } }; no video: the picture as it is sent
#     isLlhlsOn                          whether the engine hands out LL-HLS beside WebRTC
#     keyHash                            sha256 of the stream key
#     secret                             what the tokens of viewers are signed with
#     reportToken, reportUrl, reportIntervalSec
#     timeEndMs, idleStopMinute          the dead man
#     port                               the ports of the engine: { signalling, rtmp, iceUdpFrom,
#                                        iceUdpTo, iceTcpRelay, api, admission }
#     apiToken, admissionSecret          random texts of the session: the REST api of the
#                                        engine, what it signs its questions to the agent with
#     securityGroupName, namePrefix      what the machine is found by
#     sshKeyName                         "" but for debugging
#
#   engine_user_data_build(spec, agent_text, token_text, server_template_text) -> bytes
#   server_config_build(spec, server_template_text, ice_ip, admission_url)     -> the engine config
#   engine_config_build(spec)                                                  -> the config of the agent
#   Ec2Launcher(client_make, name_prefix)   launch / describe / terminate / list
#   EngineLocal()                           the same four, with no machine behind

import gzip
import json
import time

USER_DATA_SIZE_MAX = 16384
DIR_ENGINE = "/opt/livestream"
APP_NAME = "app"
STREAM_NAME = "stream"
# what marks the place of the public address of the machine in the engine config: only the
# machine knows it, so the boot script fills it in
ICE_IP_MARK = "{{ICE_IP}}"
# a machine that still runs this long after its boot shuts itself down whatever the agent does
# (no session lasts that long: a net below the dead man of the agent)
HARD_STOP_MINUTE = 1440

TAG_NAME_PREFIX = "name-prefix"
TAG_SERVICE_ID = "livestream-service-id"
TAG_SESSION_ID = "livestream-session-id"

STATE_GONE = "gone"
# what ec2 answers when one zone cannot start a machine of a type: the next zone is tried
ZONE_REFUSAL_CODE_LIST = ["Unsupported", "InsufficientInstanceCapacity", "InvalidParameterCombination"]
STATE_ALIVE_LIST = ["pending", "running", "shutting-down", "stopping", "stopped"]


# ------------------------------------------------------ what a machine holds


def section_choose(text, name, is_kept):
    """a part of the engine config between <!--{name}_BEGIN--> and
    <!--{name}_END--> (every one of that name): kept, without its two
    comments, or left out whole."""
    mark_begin, mark_end = f"<!--{name}_BEGIN-->", f"<!--{name}_END-->"
    line_list, is_inside = [], False
    for line in text.split("\n"):
        if line.strip() == mark_begin:
            is_inside = True
        elif line.strip() == mark_end:
            is_inside = False
        elif is_kept or not is_inside:
            line_list.append(line)
    if is_inside:
        raise ValueError(f"the engine config opens the part {name} and never ends it")
    return "\n".join(line_list)


def server_config_build(spec, server_template_text, ice_ip=None, admission_url=None):
    """the config of the engine for this spec, from the template
    (../engine/engine_server.xml): the parts the profile and the settings of
    the channel choose, then the marks filled in. ice_ip None: its mark is
    left for the machine to fill in. admission_url None: the agent on the
    machine itself."""
    port = spec["port"]
    video = (spec.get("profile") or {}).get("video")
    is_llhls_on = spec.get("isLlhlsOn") is not False
    text = section_choose(server_template_text, "LLHLS", is_llhls_on)
    text = section_choose(text, "VIDEO_BYPASS", not video)
    text = section_choose(text, "VIDEO_ENCODE", bool(video))
    value_by_mark = {
        "PORT_API": int(port["api"]),
        "PORT_RTMP": int(port["rtmp"]),
        "PORT_SIGNALLING": int(port["signalling"]),
        "ICE_UDP": f"{int(port['iceUdpFrom'])}-{int(port['iceUdpTo'])}",
        "PORT_ICE_TCP_RELAY": int(port["iceTcpRelay"]),
        "API_TOKEN": spec["apiToken"],
        "ADMISSION_URL": admission_url or f"http://127.0.0.1:{int(port['admission'])}/admission",
        "ADMISSION_SECRET": spec["admissionSecret"],
        "ADMISSION_PUBLISHERS": "webrtc,llhls" if is_llhls_on else "webrtc",
        "PROFILE_NAME": str(spec.get("profileName") or "profile").replace("-", "_"),
    }
    if video:
        value_by_mark.update({
            "VIDEO_WIDTH": int(video["width"]), "VIDEO_HEIGHT": int(video["height"]),
            "VIDEO_BITRATE": int(video["bitrate"]), "VIDEO_FRAMERATE": int(video.get("framerate") or 30),
        })
    for mark, value in value_by_mark.items():
        text = text.replace("{{" + mark + "}}", str(value))
    if ice_ip is not None:
        text = text.replace(ICE_IP_MARK, ice_ip)
    left = [part.split("}}")[0] for part in text.split("{{")[1:] if part.split("}}")[0] != "ICE_IP"]
    if left:
        raise ValueError(f"the engine config has marks nothing fills: {', '.join(sorted(set(left)))}")
    return text


def engine_config_build(spec):
    """the one file the agent reads (../engine/engine_agent.py), but for how
    the machine is reached (publicName, publicIp), which the machine adds."""
    port = spec["port"]
    return {
        "serviceId": spec["serviceId"], "sessionId": spec["sessionId"],
        "keyHash": spec["keyHash"], "secret": spec["secret"],
        "reportToken": spec["reportToken"], "reportUrl": spec.get("reportUrl") or "", "reportIntervalSec": int(spec.get("reportIntervalSec") or 10),
        "timeEndMs": int(spec["timeEndMs"]), "idleStopMinute": spec.get("idleStopMinute") or 0,
        "apiPort": int(port["api"]), "apiToken": spec["apiToken"],
        "admissionPort": int(port["admission"]), "admissionSecret": spec["admissionSecret"],
        "app": APP_NAME, "stream": STREAM_NAME, "publicName": "", "publicIp": "",
        # an address of the channel at the edge: the agent says ready once the edge sends it to this machine
        "edgeProbeUrl": spec.get("edgeProbeUrl") or "",
    }


def _file_block(name, text, mark):
    """a file of the machine written from the boot script: a here-document
    whose end mark does not occur in the text, taken letter for letter."""
    if mark in text:
        raise ValueError(f"{name} holds the line the boot script ends it with: {mark}")
    return f"cat > {DIR_ENGINE}/{name} <<'{mark}'\n{text.rstrip(chr(10))}\n{mark}\n"


BOOT_SCRIPT = r"""#!/bin/bash
# the boot of a livestream engine: the session __SESSION_ID__ of the channel __SERVICE_ID__.
# written by backend/livestream_engine.py of aws_oa/livestream. everything it does is said
# on the console of the machine (ec2 get-console-output) and in /var/log/livestream-boot.log.
exec > >(tee -a /var/log/livestream-boot.log /dev/console) 2>&1
say() { echo "[livestream-boot $(date -u +%H:%M:%S)] $*"; }
say "begin: session __SESSION_ID__ of channel __SERVICE_ID__"
# a net below the dead man of the agent: no session lasts this long
shutdown -h +__HARD_STOP_MINUTE__ "livestream engine: the longest a machine lives" || true

mkdir -p __DIR_ENGINE__
__FILE_BLOCKS__
chmod 600 __DIR_ENGINE__/engine.json __DIR_ENGINE__/Server.xml

# how the machine is reached, as it reads it itself (IMDSv2)
META=http://169.254.169.254/latest
META_TOKEN=$(curl -s -m 5 -X PUT "$META/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 300")
PUBLIC_IP=$(curl -s -m 5 -H "X-aws-ec2-metadata-token: $META_TOKEN" "$META/meta-data/public-ipv4")
PUBLIC_NAME=$(curl -s -m 5 -H "X-aws-ec2-metadata-token: $META_TOKEN" "$META/meta-data/public-hostname")
say "reached at: $PUBLIC_NAME ($PUBLIC_IP)"
sed -i "s/__ICE_IP_MARK__/$PUBLIC_IP/g" __DIR_ENGINE__/Server.xml
PUBLIC_NAME="$PUBLIC_NAME" PUBLIC_IP="$PUBLIC_IP" python3 - <<'LIVESTREAM_END_PATCH'
import json, os
path = "__DIR_ENGINE__/engine.json"
config = json.load(open(path))
config["publicName"] = os.environ.get("PUBLIC_NAME", "")
config["publicIp"] = os.environ.get("PUBLIC_IP", "")
json.dump(config, open(path, "w"))
LIVESTREAM_END_PATCH

# the agent first: its dead man watches from now on, whatever becomes of the engine
cat > /etc/systemd/system/livestream-agent.service <<'LIVESTREAM_END_UNIT'
[Unit]
Description=the agent of a livestream engine: admission, reports, the dead man
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 -u __DIR_ENGINE__/engine_agent.py --config __DIR_ENGINE__/engine.json
Restart=always
RestartSec=2
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
LIVESTREAM_END_UNIT
systemctl daemon-reload
systemctl enable --now livestream-agent.service
say "the agent runs"

# an image with docker in it (the one the config names) skips the install: about a minute less.
# its container agent of ECS is of no use here (the machine has no role to join anything with)
systemctl disable --now ecs >/dev/null 2>&1 || true
if command -v docker >/dev/null 2>&1; then
  say "docker is there"
else
  say "installing docker"
  for try in 1 2 3; do dnf install -y -q docker && break; say "dnf failed (try $try)"; sleep 5; done
fi
systemctl enable --now docker
say "pulling __IMAGE__"
for try in 1 2 3 4; do docker pull -q __IMAGE__ && break; say "the pull failed (try $try)"; sleep 5; done
say "starting the engine"
docker run -d --name ome --restart unless-stopped --network host --log-opt max-size=20m \
  -v __DIR_ENGINE__/Server.xml:/opt/ovenmediaengine/bin/origin_conf/Server.xml:ro __IMAGE__
sleep 3
docker ps --format '{{.Names}} {{.Status}}'
say "done"
"""


def engine_user_data_build(spec, agent_text, token_text, server_template_text):
    """the user data of the machine of a session: the boot script, gzipped
    (cloud-init unpacks it). it writes the agent, the token module, the config
    of the engine and the config of the agent into /opt/livestream, reads how
    the machine is reached, starts the agent, installs docker, pulls the image
    and starts the engine on the network of the machine itself. ec2 takes
    16 KB of user data at most: a spec that does not fit raises ValueError."""
    file_blocks = "".join([
        _file_block("engine_agent.py", agent_text, "LIVESTREAM_END_AGENT"),
        _file_block("livestream_token.py", token_text, "LIVESTREAM_END_TOKEN"),
        _file_block("Server.xml", server_config_build(spec, server_template_text), "LIVESTREAM_END_SERVER"),
        _file_block("engine.json", json.dumps(engine_config_build(spec), indent=1), "LIVESTREAM_END_CONFIG"),
    ])
    text = BOOT_SCRIPT
    for mark, value in (
        ("__FILE_BLOCKS__", file_blocks),
        ("__SESSION_ID__", spec["sessionId"]), ("__SERVICE_ID__", spec["serviceId"]),
        ("__DIR_ENGINE__", DIR_ENGINE), ("__IMAGE__", spec["image"]),
        ("__HARD_STOP_MINUTE__", str(HARD_STOP_MINUTE)), ("__ICE_IP_MARK__", ICE_IP_MARK),
    ):
        text = text.replace(mark, value)
    data = gzip.compress(text.encode("utf-8"), 9, mtime=0)
    if len(data) > USER_DATA_SIZE_MAX:
        raise ValueError(f"the boot script of an engine is {len(data)} bytes gzipped ({len(text)} as text): ec2 takes {USER_DATA_SIZE_MAX} at most")
    return data


# ----------------------------------------------------------------------- aws


def engine_tag_list(spec):
    return [
        {"Key": TAG_NAME_PREFIX, "Value": spec["namePrefix"]},
        {"Key": TAG_SERVICE_ID, "Value": spec["serviceId"]},
        {"Key": TAG_SESSION_ID, "Value": spec["sessionId"]},
        {"Key": "Name", "Value": f"{spec['namePrefix']}--engine-{spec['sessionId']}"},
    ]


class EngineRefusal(Exception):
    """a machine could not be started for a reason a person can act on (no
    security group in that region, no zone offering that machine)."""


class Ec2Launcher:
    """the machines of the engines on aws. client_make(service, region) -> a
    boto3 client. name_prefix: the name prefix of the deployment, which every
    machine it starts is tagged with and found by."""

    def __init__(self, client_make, name_prefix):
        self.client_make = client_make
        self.name_prefix = name_prefix

    def launch(self, spec, user_data):
        """one machine started for a session: in a default subnet, with the
        security group of the engines, a public address, no role, and
        terminated when it shuts down. a zone that does not offer the type, or
        has none left, is passed over for the next one."""
        region = spec["region"]
        ec2 = self.client_make("ec2", region)
        image_id = self.client_make("ssm", region).get_parameter(Name=spec["imageParameter"])["Parameter"]["Value"]
        subnet_list = self.subnet_list_get(ec2, region)
        group_id = self.group_id_get(ec2, spec["securityGroupName"], subnet_list[0]["VpcId"], region)
        tag_list = engine_tag_list(spec)
        params = {
            "ImageId": image_id,
            "InstanceType": spec["instanceType"],
            "MinCount": 1,
            "MaxCount": 1,
            "UserData": user_data,
            # a machine that shuts itself down is gone: the dead man of the agent ends it for good
            "InstanceInitiatedShutdownBehavior": "terminate",
            "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled", "HttpPutResponseHopLimit": 1},
            "TagSpecifications": [{"ResourceType": "instance", "Tags": tag_list}, {"ResourceType": "volume", "Tags": tag_list}],
        }
        if spec.get("sshKeyName"):
            params["KeyName"] = spec["sshKeyName"]
        refusal_list = []
        for subnet in subnet_list:
            params["NetworkInterfaces"] = [{
                "DeviceIndex": 0, "SubnetId": subnet["SubnetId"], "Groups": [group_id],
                "AssociatePublicIpAddress": True, "DeleteOnTermination": True,
            }]
            try:
                instance = ec2.run_instances(**params)["Instances"][0]
            except ec2.exceptions.ClientError as error:
                code = error.response["Error"]["Code"]
                if code not in ZONE_REFUSAL_CODE_LIST:
                    raise
                refusal_list.append(f"{subnet['AvailabilityZone']}: {code}")
                continue
            return {
                "instanceId": instance["InstanceId"], "region": region, "instanceType": instance["InstanceType"],
                "timeLaunchedMs": int(instance["LaunchTime"].timestamp() * 1000),
            }
        raise EngineRefusal(f"no zone of {region} starts a {spec['instanceType']} now ({'; '.join(refusal_list)})")

    def subnet_list_get(self, ec2, region):
        """the default subnets of the region, by the name of their zone."""
        subnet_list = ec2.describe_subnets(Filters=[{"Name": "default-for-az", "Values": ["true"]}])["Subnets"]
        if not subnet_list:
            raise EngineRefusal(f"{region} has no default subnet: an engine is started in one")
        return sorted(subnet_list, key=lambda one: one["AvailabilityZone"])

    def group_id_get(self, ec2, group_name, vpc_id, region):
        group_list = ec2.describe_security_groups(
            Filters=[{"Name": "group-name", "Values": [group_name]}, {"Name": "vpc-id", "Values": [vpc_id]}],
        )["SecurityGroups"]
        if not group_list:
            raise EngineRefusal(f"the security group {group_name} is not in {region}: run ensure_architect.py (engine.region_list names the regions)")
        return group_list[0]["GroupId"]

    def describe(self, region, instance_id):
        """how a machine is: { state, publicName, publicIp }. state is the one
        of ec2 (pending, running, shutting-down, terminated, stopped), or gone
        for a machine ec2 no longer knows."""
        ec2 = self.client_make("ec2", region)
        try:
            reservation_list = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"]
        except ec2.exceptions.ClientError as error:
            if error.response["Error"]["Code"] in ("InvalidInstanceID.NotFound", "InvalidInstanceID.Malformed"):
                return {"state": STATE_GONE, "publicName": "", "publicIp": ""}
            raise
        instance_list = [one for reservation in reservation_list for one in reservation["Instances"]]
        if not instance_list:
            return {"state": STATE_GONE, "publicName": "", "publicIp": ""}
        instance = instance_list[0]
        return {
            "state": instance["State"]["Name"],
            "publicName": instance.get("PublicDnsName") or "",
            "publicIp": instance.get("PublicIpAddress") or "",
        }

    def terminate(self, region, instance_id):
        """the machine ended. one that is gone already is fine."""
        ec2 = self.client_make("ec2", region)
        try:
            ec2.terminate_instances(InstanceIds=[instance_id])
        except ec2.exceptions.ClientError as error:
            if error.response["Error"]["Code"] not in ("InvalidInstanceID.NotFound", "InvalidInstanceID.Malformed"):
                raise

    def list(self, region):
        """every machine of this deployment in a region that is not
        terminated: for a reconcile, and for a check script to say that
        nothing is left."""
        ec2 = self.client_make("ec2", region)
        found_list = []
        for page in ec2.get_paginator("describe_instances").paginate(Filters=[
            {"Name": f"tag:{TAG_NAME_PREFIX}", "Values": [self.name_prefix]},
            {"Name": "instance-state-name", "Values": STATE_ALIVE_LIST},
        ]):
            for reservation in page["Reservations"]:
                for instance in reservation["Instances"]:
                    tag = {one["Key"]: one["Value"] for one in instance.get("Tags") or []}
                    found_list.append({
                        "instanceId": instance["InstanceId"], "state": instance["State"]["Name"],
                        "serviceId": tag.get(TAG_SERVICE_ID, ""), "sessionId": tag.get(TAG_SESSION_ID, ""),
                        "timeLaunchedMs": int(instance["LaunchTime"].timestamp() * 1000),
                    })
        return sorted(found_list, key=lambda one: one["timeLaunchedMs"])


# --------------------------------------------------------------- no machine


class EngineLocal:
    """the four calls of Ec2Launcher with no machine behind, in memory: what
    test.py and local_serve.py run the provider on. a test moves a machine
    itself: ready(instance_id) (it runs and has an address), gone(instance_id)
    (it ended by itself)."""

    def __init__(self, time_ms_get=None):
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))
        self.instance_by_id = {}
        self.count = 0
        # what a test reads: every spec a machine was started with, and its user data
        self.launch_list = []

    def launch(self, spec, user_data):
        self.count += 1
        instance_id = f"i-local{self.count:011d}"
        self.instance_by_id[instance_id] = {
            "instanceId": instance_id, "region": spec["region"], "instanceType": spec["instanceType"], "state": "pending",
            "publicName": "", "publicIp": "", "serviceId": spec["serviceId"], "sessionId": spec["sessionId"],
            "timeLaunchedMs": self.time_ms_get(),
        }
        self.launch_list.append({"instanceId": instance_id, "spec": dict(spec), "userData": user_data})
        return {key: self.instance_by_id[instance_id][key] for key in ("instanceId", "region", "instanceType", "timeLaunchedMs")}

    def describe(self, region, instance_id):
        instance = self.instance_by_id.get(instance_id)
        if instance is None or instance["region"] != region:
            return {"state": STATE_GONE, "publicName": "", "publicIp": ""}
        return {key: instance[key] for key in ("state", "publicName", "publicIp")}

    def terminate(self, region, instance_id):
        instance = self.instance_by_id.get(instance_id)
        if instance is not None and instance["region"] == region:
            instance.update(state="terminated", publicName="", publicIp="")

    def list(self, region):
        return sorted(
            (
                {key: instance[key] for key in ("instanceId", "state", "serviceId", "sessionId", "timeLaunchedMs")}
                for instance in self.instance_by_id.values() if instance["region"] == region and instance["state"] in STATE_ALIVE_LIST
            ),
            key=lambda one: one["timeLaunchedMs"],
        )

    def ready(self, instance_id, public_name=None, public_ip="203.0.113.10"):
        """the machine runs and is reached."""
        instance = self.instance_by_id[instance_id]
        instance.update(state="running", publicName=public_name or f"ec2-{public_ip.replace('.', '-')}.compute.example", publicIp=public_ip)
        return self.describe(instance["region"], instance_id)

    def gone(self, instance_id):
        """the machine ended by itself (its agent shut it down)."""
        self.instance_by_id[instance_id].update(state="terminated", publicName="", publicIp="")
