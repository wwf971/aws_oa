# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder, so scripts call
# config_load() etc. without arguments. also holds the resource instance
# names, the reader of the generated cognito config, and the config the
# lambda is given (service_config_build).

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import aws_client_make  # noqa: F401  re-exported for scripts

PATH_COGNITO_CONFIG_GEN = DIR_SELF.parent / "_0_auth_cognito" / "config_gen.yaml"

# a dynamodb row holds 400 KB: the two limits that are the size of one row
DATA_INLINE_MAX_CEILING = 358400
ITEM_META_SIZE_MAX_CEILING = 380000

# the stage of the websocket api of the notification channel: a websocket
# api has no $default stage, so its endpoint ends with this name
NOTIFY_STAGE = "main"


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def cognito_gen_load():
    """generated config of _0_auth_cognito: the user pool id, the app client
    ids, and the user table name. the user table belongs to _0_auth_cognito
    and uses that sub-project's own name prefix, so its name is read from
    there instead of being built from this service's prefix."""
    if not PATH_COGNITO_CONFIG_GEN.exists():
        raise SystemExit(
            f"{PATH_COGNITO_CONFIG_GEN} not found, run the ensure scripts of "
            "_0_auth_cognito first"
        )
    with open(PATH_COGNITO_CONFIG_GEN) as f:
        cognito_gen = yaml.safe_load(f) or {}
    if "user_table" not in cognito_gen or "cognito" not in cognito_gen:
        raise SystemExit(
            "cognito / user_table not found in _0_auth_cognito/config_gen.yaml, "
            "run the ensure scripts of _0_auth_cognito first"
        )
    return cognito_gen


def client_id_federated_list_get(cognito_gen):
    """the app clients that sign in through another identity provider
    (Google): a session of one never passed the MFA of the pool, which the
    service knows from this list (user_identity_util.claims_is_federated)."""
    return sorted((cognito_gen["cognito"].get("app_client_federated_ids") or {}).values())


def client_id_list_get(cognito_gen):
    """every app client of the user pool: a token of any of them is accepted
    (the audience list of the jwt authorizer, clientIdList of GET /status),
    those of another identity provider among them. sorted, so the list does
    not change with the order of the file."""
    return sorted(set(cognito_gen["cognito"]["app_client_ids"].values()) | set(client_id_federated_list_get(cognito_gen)))


def names_build(config):
    """names of the aws resource instances of the storage service:
    {prefix}--{resource-name} (/doc/aws_oa.md#sub-project-namespace). an s3
    bucket name holds no '_', which the time stamp of a test prefix has
    ({prefix}-temp-20261114_16390000p09), so the bucket name writes it as '-'."""
    prefix = config["name_prefix"]
    return {
        "table_data": f"{prefix}--data",
        "bucket_data": f"{prefix}--data".replace("_", "-"),
        "lambda_role": f"{prefix}--api-role",
        "lambda_function": f"{prefix}--api",
        "http_api": f"{prefix}--api",
        # the notification channel, when the config turns it on
        "table_notify": f"{prefix}--notify",
        "websocket_api": f"{prefix}--notify",
    }


def notify_is_enabled(config):
    return bool(((config["doc_page_storage"].get("notify") or {}).get("enabled")))


def service_config_build(config, cognito_gen, notify_url=""):
    """what the lambda needs to know of the deployment, as one json value
    (env SERVICE_CONFIG): the limits GET /status answers, the user pool it
    trusts, the group it asks for, the notification channel (notify_url: the
    wss endpoint a page opens a channel at, '' while it is not made yet).
    keys are in the camelCase of the contract."""
    service = config["doc_page_storage"]
    limit = service["limit"]
    data = service["data"]
    if limit["data_inline_max"] > DATA_INLINE_MAX_CEILING:
        raise SystemExit(
            f"limit.data_inline_max is at most {DATA_INLINE_MAX_CEILING}: "
            "a version of that size is kept in one dynamodb row"
        )
    if limit["item_meta_size_max"] > ITEM_META_SIZE_MAX_CEILING:
        raise SystemExit(
            f"limit.item_meta_size_max is at most {ITEM_META_SIZE_MAX_CEILING}: "
            "the metadata of an item is one dynamodb row"
        )
    if limit["data_row_auto_max"] > limit["data_inline_max"]:
        raise SystemExit(
            "limit.data_row_auto_max is at most limit.data_inline_max: a row "
            "keeps only bytes small enough to travel inline"
        )
    return {
        "groupAccess": service["cognito"]["group_access"] or "",
        "auth": {
            "kind": "cognito",
            "region": config["aws"]["region_name"],
            "userPoolId": cognito_gen["cognito"]["user_pool_id"],
            "clientIdList": client_id_list_get(cognito_gen),
            "clientIdFederatedList": client_id_federated_list_get(cognito_gen),
        },
        "limit": {
            "dataInlineMax": int(limit["data_inline_max"]),
            "dataRowAutoMax": int(limit["data_row_auto_max"]),
            "dataSizeMax": int(limit["data_size_max"]),
            "requestListMax": int(limit["request_list_max"]),
            "spaceCountMax": int(limit["space_count_max"]),
            "spaceSizeMax": int(limit["space_size_max"]),
            "itemMetaSizeMax": int(limit["item_meta_size_max"]),
        },
        "answerInlineMax": int(data["answer_inline_max"]),
        "urlGetExpireSec": int(data["url_get_expire_sec"]),
        "urlPutExpireSec": int(data["url_put_expire_sec"]),
        "notify": notify_config_build(config, notify_url),
        "uploadParted": upload_parted_config_build(config),
    }


def upload_parted_config_build(config):
    """the config of uploads in parts (doc_page_storage_impl.md#uploads-in-parts),
    isEnabled false when the config turns them off."""
    parted = config["doc_page_storage"].get("upload_parted") or {}
    if not parted.get("enabled"):
        return {"isEnabled": False}
    if int(parted["part_size_min"]) < 5242880:
        raise SystemExit("upload_parted.part_size_min is at least 5242880: s3 refuses a smaller part that is not the last")
    if int(parted["part_count_max"]) > 10000:
        raise SystemExit("upload_parted.part_count_max is at most 10000: s3 takes no more parts")
    return {
        "isEnabled": True,
        "partSizeMin": int(parted["part_size_min"]),
        "partSizeDefault": int(parted["part_size_default"]),
        "partSizeMax": int(parted["part_size_max"]),
        "partCountMax": int(parted["part_count_max"]),
        "expireDay": int(parted["expire_day"]),
    }


def notify_config_build(config, notify_url=""):
    """the config of the notification channel (aws_utils
    notify_channel_util.CONFIG_DEFAULT), isEnabled false when the config
    turns it off or its endpoint is not made yet."""
    notify = config["doc_page_storage"].get("notify") or {}
    if not notify_is_enabled(config):
        return {"isEnabled": False}
    return {
        "isEnabled": bool(notify_url),
        "url": notify_url,
        "ticketExpireSec": int(notify.get("ticket_expire_sec", 60)),
        "topicMax": int(notify.get("topic_max", 20)),
        "pingIntervalSec": int(notify.get("ping_interval_sec", 300)),
    }
