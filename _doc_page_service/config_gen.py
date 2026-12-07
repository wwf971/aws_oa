# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder, so scripts call
# config_load() etc. without arguments. also holds the resource instance
# names, the reader of the generated cognito config, the files the lambdas
# are zipped from, and the config the subsystem is given (service_config_build).

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import (  # noqa: F401  aws_client_make is re-exported for scripts
    PATH_ACCESS_RULE_UTIL,
    PATH_CLIENT_INSTANCE_UTIL,
    PATH_ID_UTIL,
    PATH_LAMBDA_DOOR_UTIL,
    PATH_REMOTE_KEY_UTIL,
    PATH_REMOTE_SERVICE_UTIL,
    PATH_SHARED_CONFIG_UTIL,
    PATH_TIME_TEXT_UTIL,
    PATH_USER_IDENTITY_UTIL,
    aws_client_make,
)

from aws_utils.service_architect_util import (  # noqa: E402,F401  re-exported for scripts
    client_id_list_get,
    service_access_build,
    service_auth_build,
)

# the name of the subsystem in the shared config (access.serviceByName), as backend/service_subsystem.py says it
SERVICE_KEY = "service"
CONFIG_KEY = "doc_page_service"
DIR_BACKEND = DIR_SELF / "backend"
PATH_COGNITO_CONFIG_GEN = DIR_SELF.parent / "_0_auth_cognito" / "config_gen.yaml"
# the table adapter of the doc storage service, used as it is
PATH_STORAGE_DB = DIR_SELF.parent / "_doc_page_storage" / "backend" / "storage_db.py"

# an action (the job of an async api) left open longer than its worker lives plus this is ended as failed
ACTION_TIMEOUT_MARGIN_SEC = 60
# what the worker keeps of its own time when it waits for a provider
WORKER_MARGIN_SEC = 20


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def cognito_gen_load():
    """generated config of _0_auth_cognito: the user pool id, the app client
    ids, the user table name, and what an auth provider of a page declares."""
    if not PATH_COGNITO_CONFIG_GEN.exists():
        raise SystemExit(f"{PATH_COGNITO_CONFIG_GEN} not found, run the ensure scripts of _0_auth_cognito first")
    with open(PATH_COGNITO_CONFIG_GEN) as f:
        cognito_gen = yaml.safe_load(f) or {}
    if "user_table" not in cognito_gen or "cognito" not in cognito_gen:
        raise SystemExit(
            "cognito / user_table not found in _0_auth_cognito/config_gen.yaml, run the ensure scripts of _0_auth_cognito first"
        )
    return cognito_gen


def names_build(config):
    """names of the aws resource instances of the subsystem:
    {prefix}--{resource-name} (/doc/aws_oa.md#sub-project-namespace). an s3
    bucket name holds no '_', which the time stamp of a test prefix has, so a
    bucket name writes it as '-'."""
    prefix = config["name_prefix"]
    return {
        "table_data": f"{prefix}--data",
        "api_role": f"{prefix}--api-role",
        "api_function": f"{prefix}--api",
        "worker_role": f"{prefix}--worker-role",
        "worker_function": f"{prefix}--worker",
        "http_api": f"{prefix}--api",
        # the site of the portal (ensure_frontend.py)
        "bucket_site": f"{prefix}--site".replace("_", "-"),
        "site_oac": f"{prefix}--site-oac",
        "site_distribution": f"{prefix}--site",
    }


def react_doc_dir_get(config):
    """the react-doc checkout the portal is made and built with, and whose
    service_define.py the subsystem reads declarations with."""
    return (DIR_SELF / config[CONFIG_KEY]["frontend"]["react_doc_dir"]).resolve()


def service_define_path_get(config):
    """service_define.py of react-doc: what a service script is declared
    with. the subsystem checks the parameters of a call against a declaration
    and writes its apis as OpenRPC with the functions of that file, so a desk
    and a cloud read a declaration with the same code."""
    path = react_doc_dir_get(config) / "main" / "service-backend" / "service_define.py"
    if not path.exists():
        raise SystemExit(f"{path} is not there: frontend.react_doc_dir of config.yaml names the checkout of react-doc")
    return path


def module_shared_list_get(config):
    """the standalone modules zipped into the lambdas beside backend/*.py,
    and put on the path of a script that runs the subsystem on this machine. the
    frame of the service and its door in lambda are two of them: what every
    service of the remote backend shares."""
    return [
        PATH_REMOTE_SERVICE_UTIL,
        PATH_REMOTE_KEY_UTIL,
        PATH_LAMBDA_DOOR_UTIL,
        PATH_ID_UTIL,
        PATH_USER_IDENTITY_UTIL,
        PATH_SHARED_CONFIG_UTIL,
        PATH_ACCESS_RULE_UTIL,
        PATH_CLIENT_INSTANCE_UTIL,
        PATH_TIME_TEXT_UTIL,
        PATH_STORAGE_DB,
        service_define_path_get(config),
    ]


def service_config_build(config, cognito_gen=None):
    """what the subsystem needs to know of the deployment, as one json value
    (env SERVICE_CONFIG of both lambdas): who it serves, its limits, how long
    it waits for a provider. keys are in the camelCase of the contract.
    cognito_gen None: a subsystem run on this machine, with no user pool behind it."""
    service = config[CONFIG_KEY]
    limit = service["limit"]
    worker_timeout_sec = int(service["lambda"]["worker"]["timeout_sec"])
    return {
        # the rules of the subsystem when the deployment has no shared config
        "access": service_access_build(service["access"]),
        "auth": service_auth_build(config, cognito_gen),
        "limit": {
            "accountInstanceCountMax": int(limit["account_instance_count_max"]),
            "templateCountMax": int(limit["template_count_max"]),
            "templateInstanceCountMaxDefault": int(limit["template_instance_count_max_default"]),
            "templateInstanceCountMax": int(limit["template_instance_count_max"]),
            "templateMemberCountMax": int(limit["template_member_count_max"]),
            "exposeSizeMax": int(limit["expose_size_max"]),
            "configSizeMax": int(limit["config_size_max"]),
            "paramSizeMax": int(limit["param_size_max"]),
            "actionOpenCountMax": int(limit["action_open_count_max"]),
            "actionKeepMax": int(limit["action_keep_max"]),
        },
        "provider": {
            "timeoutSec": int(service["provider"]["timeout_sec"]),
            # a job: what the worker waits for the provider
            "timeoutJobSec": max(30, worker_timeout_sec - WORKER_MARGIN_SEC),
        },
        "actionTimeoutSec": worker_timeout_sec + ACTION_TIMEOUT_MARGIN_SEC,
    }
