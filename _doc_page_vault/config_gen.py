# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder, so scripts call
# config_load() etc. without arguments. also holds the resource instance
# names, the reader of the generated cognito config, the files the lambdas
# are zipped from, and the config the service is given (service_config_build).

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import (  # noqa: F401  aws_client_make is re-exported for scripts
    PATH_ACCESS_RULE_UTIL,
    PATH_SHARED_CONFIG_UTIL,
    PATH_CLIENT_INSTANCE_UTIL,
    PATH_ID_UTIL,
    PATH_LAMBDA_DOOR_UTIL,
    PATH_REMOTE_KEY_UTIL,
    PATH_REMOTE_SERVICE_UTIL,
    PATH_TIME_TEXT_UTIL,
    PATH_USER_IDENTITY_UTIL,
    aws_client_make,
)

from aws_utils.service_architect_util import (  # noqa: E402,F401  re-exported for scripts
    client_id_list_get,
    service_access_build,
    service_auth_build,
)

SUB_NAME = DIR_SELF.name
CONFIG_KEY = "doc_page_vault"
# the name of the service in the shared config (access.serviceByName), as backend/vault_service.py says it
SERVICE_KEY = "vault"
DIR_BACKEND = DIR_SELF / "backend"
DIR_GENERATED = DIR_SELF / "generated"
PATH_COGNITO_CONFIG_GEN = DIR_SELF.parent / "_0_auth_cognito" / "config_gen.yaml"
# the table and bucket adapters of the doc storage service, used as they are
# (backend/vault_store.py)
DIR_DOC_PAGE_STORAGE_BACKEND = DIR_SELF.parent / "_doc_page_storage" / "backend"
PATH_STORAGE_DB = DIR_DOC_PAGE_STORAGE_BACKEND / "storage_db.py"
PATH_STORAGE_S3 = DIR_DOC_PAGE_STORAGE_BACKEND / "storage_s3.py"

# the standalone modules zipped into the lambdas beside backend/*.py. the
# frame of the service and its door in lambda are two of them
# (remote_service_util.py, lambda_door_util.py): what every service of the
# remote backend shares
PATH_MODULE_SHARED_LIST = [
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
    PATH_STORAGE_S3,
]
# the packages the lambdas need beyond their runtime: the reader of yaml, for
# the model of a root (backend/vault_model.py). the scripts of this machine
# import the same from their own environment (/requirements.txt)
LAMBDA_REQUIREMENT_LIST = ["PyYAML==6.0.2"]

# an action left open longer than its worker lives plus this is ended as failed
ACTION_TIMEOUT_MARGIN_SEC = 60

# the keys of limit in config.yaml, as the contract names them
LIMIT_KEY_LIST = [
    "vaultCountMax", "docPageCountMax", "workspaceCountMax", "snapshotCountMax", "mountCountMax",
    "rootFileCountMax", "rootSizeMax", "fileSizeMax", "fileInlineMax", "readInlineMax", "readFileCountMax",
    "changeFileCountMax", "uploadSizeMax", "itemListCountMax", "actionOpenCountMax", "actionKeepMax",
    "templateCountMax", "templateVersionKeepMax", "templateInstanceCountMaxDefault", "templateInstanceCountMax",
    "templateMemberCountMax", "versionCountMax",
]


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def cognito_gen_load():
    """generated config of _0_auth_cognito: the user pool id, the app client
    ids, the user table name, and what an auth provider of a page declares.
    the user table belongs to _0_auth_cognito and uses that sub-project's own
    name prefix, so its name is read from there."""
    if not PATH_COGNITO_CONFIG_GEN.exists():
        raise SystemExit(f"{PATH_COGNITO_CONFIG_GEN} not found, run the ensure scripts of _0_auth_cognito first")
    with open(PATH_COGNITO_CONFIG_GEN) as f:
        cognito_gen = yaml.safe_load(f) or {}
    if "user_table" not in cognito_gen or "cognito" not in cognito_gen:
        raise SystemExit(
            "cognito / user_table not found in _0_auth_cognito/config_gen.yaml, run the ensure scripts of _0_auth_cognito first"
        )
    return cognito_gen


# every app client of the user pool is accepted (the audience list of the jwt
# authorizer): /aws_utils/service_architect_util.py client_id_list_get, re-exported above


def names_build(config):
    """names of the aws resource instances of the vault service:
    {prefix}--{resource-name} (/doc/aws_oa.md#sub-project-namespace). an s3
    bucket name holds no '_', which the time stamp of a test prefix has, so a
    bucket name writes it as '-'."""
    prefix = config["name_prefix"]
    return {
        "table_data": f"{prefix}--data",
        "bucket_data": f"{prefix}--data".replace("_", "-"),
        "bucket_transfer": f"{prefix}--transfer".replace("_", "-"),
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
    """the react-doc checkout the portal is made and built with."""
    return (DIR_SELF / config[CONFIG_KEY]["frontend"]["react_doc_dir"]).resolve()


def _snake(key):
    return "".join(f"_{char.lower()}" if char.isupper() else char for char in key)


def service_config_build(config, cognito_gen=None):
    """what the service needs to know of the deployment, as one json value
    (env SERVICE_CONFIG of both lambdas): who may use it, the limits GET
    /status answers. keys are in the camelCase of the contract. cognito_gen
    None: a service run on this machine, with no user pool behind it."""
    service = config[CONFIG_KEY]
    return {
        # the rules of the service when the deployment has no shared config
        "access": service_access_build(service["access"]),
        "auth": service_auth_build(config, cognito_gen),
        "vaultDefaultName": str(service["vault"]["default_name"]),
        "limit": {key: int(service["limit"][_snake(key)]) for key in LIMIT_KEY_LIST},
        "urlExpireSec": int(service["data"]["url_expire_sec"]),
        "uploadExpireSec": int(service["data"]["upload_expire_sec"]),
        "actionTimeoutSec": int(service["lambda"]["worker"]["timeout_sec"]) + ACTION_TIMEOUT_MARGIN_SEC,
    }
