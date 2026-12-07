# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder, so scripts call
# config_load() etc. without arguments. also holds the resource instance
# names, the readers of the generated config of the sub-projects this one
# stands on, and where the files of the engine and of the page are.

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import (  # noqa: F401  aws_client_make is re-exported for scripts
    PATH_ID_UTIL,
    PATH_SCHEDULE_ONCE_UTIL,
    PATH_SERVICE_PROVIDER_UTIL,
    PATH_TIME_TEXT_UTIL,
    aws_client_make,
)

CONFIG_KEY = "livestream"
DIR_BACKEND = DIR_SELF / "backend"
DIR_ENGINE = DIR_SELF / "engine"
DIR_EDGE = DIR_SELF / "edge"
DIR_WATCH = DIR_SELF / "watch"
DIR_PACKAGE = DIR_SELF / "package"
DIR_GENERATED = DIR_SELF / "generated"

# the sub-projects this one stands on, each with the key of its config_gen.yaml
SUB_NAME_SUBSYSTEM = "_doc_page_service"
CONFIG_KEY_SUBSYSTEM = "doc_page_service"
SUB_NAME_AUTH = "_0_auth_cognito"

# what runs on the machine of an engine: zipped into the provider beside the
# backend, which writes them into the boot script of every engine
PATH_ENGINE_AGENT = DIR_ENGINE / "engine_agent.py"
PATH_ENGINE_SERVER = DIR_ENGINE / "engine_server.xml"

# the table adapter of the doc storage service, used as it is
PATH_STORAGE_DB = DIR_SELF.parent / "_doc_page_storage" / "backend" / "storage_db.py"

# the name of a schedule: {this}{sessionId}
SCHEDULE_NAME_PREFIX = "session-"
# the path of the route of the subsystem an engine reports at
SUBSYSTEM_PUBLIC_CALL_PATH = "/public/api/call"


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def sub_gen_load(sub_name, key):
    """what the ensure script of another sub-project recorded under key, or
    SystemExit naming the script to run first."""
    path = DIR_SELF.parent / sub_name / "config_gen.yaml"
    value = ((yaml.safe_load(path.read_text()) or {}) if path.exists() else {}).get(key)
    if not value:
        raise SystemExit(f"{path} has no {key}: run the ensure scripts of {sub_name} first")
    return value


def subsystem_gen_load():
    """the backend service subsystem of the deployment: its api endpoint, its api function."""
    return sub_gen_load(SUB_NAME_SUBSYSTEM, CONFIG_KEY_SUBSYSTEM)


def names_build(config):
    """names of the aws resource instances of the sub-project:
    {prefix}--{resource-name} (/doc/aws_oa.md#sub-project-namespace). an s3
    bucket name holds no '_', which the time stamp of a test prefix has, so a
    bucket name writes it as '-'."""
    prefix = config["name_prefix"]
    return {
        "table_data": f"{prefix}--data",
        "provider_role": f"{prefix}--provider-role",
        "provider_function": f"{prefix}--provider",
        # the schedules that end sessions at their end time, and the role the scheduler invokes the provider with
        "schedule_group": f"{prefix}--session",
        "scheduler_role": f"{prefix}--scheduler-role",
        # the security group of the engines, one of this name in every region of engine.region_list
        "security_group": f"{prefix}--engine",
        # the edge: the watch page, the store of what is on air, the function, the distribution
        "bucket_edge": f"{prefix}--edge".replace("_", "-"),
        "edge_oac": f"{prefix}--edge-oac",
        "edge_store": f"{prefix}--edge",
        "edge_function": f"{prefix}--edge",
        "edge_distribution": f"{prefix}--edge",
    }


def react_doc_dir_get(config):
    """the react-doc checkout the pages are made and built with."""
    return (DIR_SELF / config[CONFIG_KEY]["frontend"]["react_doc_dir"]).resolve()


def service_define_path_get(config):
    """service_define.py of react-doc: what a service script is declared
    with (Service, @api). the provider runs the script of this sub-project
    with it, as a desk does."""
    return react_doc_dir_get(config) / "main" / "service-backend" / "service_define.py"


def module_shared_list_get(config):
    """the files zipped into the provider beside backend/*.py, and put on the
    path of a script that runs the service on this machine."""
    return [
        PATH_SERVICE_PROVIDER_UTIL,
        service_define_path_get(config),
        PATH_SCHEDULE_ONCE_UTIL,
        PATH_ID_UTIL,
        PATH_TIME_TEXT_UTIL,
        PATH_STORAGE_DB,
        PATH_ENGINE_AGENT,
        PATH_ENGINE_SERVER,
    ]


def config_initial_build(config):
    """the config a new channel starts with: the settings of the deployment."""
    service = config[CONFIG_KEY]
    return {
        "profile": service["engine"]["profile_default"],
        "region": service["engine"]["region_list"][0],
        "durationMinute": int(service["session"]["duration_minute_default"]),
        "idleStopMinute": int(service["session"]["idle_stop_minute_default"]),
        "isLlhlsOn": True,
    }


def use_build(config):
    """who may make a channel, as the template is first registered."""
    use = config[CONFIG_KEY]["use"]
    return {
        "audience": use["audience"],
        "nameList": list(use.get("name_list") or []),
        "roleList": list(use.get("role_list") or []),
        "instanceCountMax": int(use["instance_count_max"]),
    }


def service_config_build(config, names, edge=None, subsystem_url="", schedule=None):
    """what the script is told of the deployment, as one json value
    (context.resource["config"]; env SERVICE_CONFIG of the provider). keys
    are in the camelCase of the contract.
      edge        { domain, url, storeArn }: what engine_architect.py recorded
                  (None: a service run on this machine, with no edge)
      subsystem_url  the api endpoint of the backend service subsystem: where an engine reports
      schedule    { group, roleArn, targetArn } of the schedules that end sessions"""
    service = config[CONFIG_KEY]
    limit = service["limit"]
    session = service["session"]
    engine = service["engine"]
    edge = edge or {"domain": "edge.invalid", "url": "https://edge.invalid/", "storeArn": ""}
    return {
        "limit": {
            "linkCountMax": int(limit["link_count_max"]),
            "sessionKeepMax": int(limit["session_keep_max"]),
            "sessionMinuteMax": int(limit["session_minute_max"]),
            "passcodeFailMax": int(limit["passcode_fail_max"]),
            "passcodeLockMinute": int(limit["passcode_lock_minute"]),
        },
        "session": {
            "durationMinuteDefault": int(session["duration_minute_default"]),
            "idleStopMinuteDefault": int(session["idle_stop_minute_default"]),
            "bootTimeoutMinute": int(session["boot_timeout_minute"]),
            "reportIntervalSec": int(session["report_interval_sec"]),
            "reportStaleSec": int(session["report_stale_sec"]),
            "previewTokenMinute": int(session["preview_token_minute"]),
        },
        "engine": {
            "image": engine["image"],
            "imageParameter": engine["image_parameter"],
            "regionList": list(engine["region_list"]),
            "profileDefault": engine["profile_default"],
            "profileByName": {
                name: {
                    "label": profile["label"],
                    "says": profile["says"],
                    "instanceType": profile["instance_type"],
                    "pricePerHourUsd": {region: float(price) for region, price in (profile.get("price_per_hour_usd") or {}).items()},
                    **({"video": dict(profile["video"])} if profile.get("video") else {}),
                }
                for name, profile in engine["profile_by_name"].items()
            },
            "port": {
                "signalling": int(engine["port"]["signalling"]),
                "rtmp": int(engine["port"]["rtmp"]),
                "iceUdpFrom": int(engine["port"]["ice_udp_from"]),
                "iceUdpTo": int(engine["port"]["ice_udp_to"]),
                "iceTcpRelay": int(engine["port"]["ice_tcp_relay"]),
                "api": int(engine["port"]["api"]),
                "admission": int(engine["port"]["admission"]),
            },
            "securityGroupName": names["security_group"],
            "namePrefix": config["name_prefix"],
            "sshKeyName": (engine.get("ssh") or {}).get("key_name") or "",
        },
        "edge": {
            "domain": edge["domain"],
            "url": edge["url"],
            "watchUrl": f"{edge['url'].rstrip('/')}/watch/",
            "storeArn": edge.get("storeArn") or "",
        },
        "subsystem": {"url": subsystem_url, "reportUrl": f"{subsystem_url.rstrip('/')}{SUBSYSTEM_PUBLIC_CALL_PATH}" if subsystem_url else ""},
        "schedule": dict(schedule or {}, namePrefix=SCHEDULE_NAME_PREFIX) if schedule else None,
    }
