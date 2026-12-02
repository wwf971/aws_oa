# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder, so scripts call
# config_load() etc. without arguments. also holds the resource instance
# names, the reader of the generated cognito config, and the config the
# lambda is given (service_config_build).
#
# the old web drive of this sub-project (legacy/) has a config_gen.py of its
# own; nothing here reads or writes its config.

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import aws_client_make  # noqa: F401  re-exported for scripts

PATH_COGNITO_CONFIG_GEN = DIR_SELF.parent / "_0_auth_cognito" / "config_gen.yaml"

# the top key of config_gen.yaml this sub-project writes
CONFIG_GEN_KEY = "share"


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def share_gen_load():
    """what ensure_architect.py saved: the api endpoint, the names, the ids."""
    share_gen = config_gen_load().get(CONFIG_GEN_KEY)
    if not share_gen:
        raise SystemExit(f"{CONFIG_GEN_KEY} not found in config_gen.yaml: run ensure_architect.py first")
    return share_gen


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


def client_id_list_get(cognito_gen):
    """every app client of the user pool: a token of any of them is accepted
    (the audience list of the jwt authorizer, clientIdList of GET /status).
    sorted, so the list does not change with the order of the file."""
    return sorted(cognito_gen["cognito"]["app_client_ids"].values())


def names_build(config):
    """names of the aws resource instances of the share service:
    {prefix}--{resource-name} (/doc/aws_oa.md#sub-project-namespace). an s3
    bucket name holds no '_', which the time stamp of a test prefix has
    ({prefix}-temp-20261116_16390000p09), so a bucket name writes it as '-'.
    a distribution has no name: it is found by its comment."""
    prefix = config["name_prefix"]
    return {
        "bucket_share": f"{prefix}--share".replace("_", "-"),
        "bucket_site": f"{prefix}--site".replace("_", "-"),
        "oac": f"{prefix}--oac",
        "site_comment": f"{prefix}--site",
        "share_comment_prefix": f"{prefix}--share-",
        "lambda_role": f"{prefix}--api-role",
        "lambda_function": f"{prefix}--api",
        "http_api": f"{prefix}--api",
    }


def origin_domain_get(bucket_name, region):
    """the regional domain of a bucket, as the origin of a distribution."""
    return f"{bucket_name}.s3.{region}.amazonaws.com"


def react_doc_dir_get(config):
    """the react-doc repository whose cli builds the pages (ensure_frontend.py)."""
    return (DIR_SELF / config["share"]["frontend"]["react_doc_dir"]).resolve()


def service_config_build(config, cognito_gen, names, oac_id):
    """what the lambda needs to know of the deployment, as one json value
    (env SERVICE_CONFIG): the limits GET /status answers, the user pool it
    trusts, the group it asks for, the expiry of a signed url, and the form of
    the distribution of a share (the bucket as its origin, the origin access
    control, the price class, the prefix its comment starts with). keys are
    in the camelCase of the contract."""
    share = config["share"]
    limit = share["limit"]
    return {
        "groupAccess": share["cognito"]["group_access"] or "",
        "auth": {
            "kind": "cognito",
            "region": config["aws"]["region_name"],
            "userPoolId": cognito_gen["cognito"]["user_pool_id"],
            "clientIdList": client_id_list_get(cognito_gen),
        },
        "limit": {
            "fileCountMax": int(limit["file_count_max"]),
            "fileSizeMax": int(limit["file_size_max"]),
            "shareSizeMax": int(limit["share_size_max"]),
            "shareCountMax": int(limit["share_count_max"]),
        },
        "urlPutExpireSec": int(share["upload"]["url_put_expire_sec"]),
        "namePrefix": config["name_prefix"],
        "distribution": {
            "originDomain": origin_domain_get(names["bucket_share"], config["aws"]["region_name"]),
            "oacId": oac_id,
            "priceClass": share["cloudfront"]["price_class"],
        },
    }
