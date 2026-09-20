# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder, so scripts call
# config_load() etc. without arguments. also holds the resource instance
# names and the reader of the generated cognito config.

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import aws_client_make  # noqa: F401  re-exported for scripts

PATH_COGNITO_CONFIG_GEN = DIR_SELF.parent / "_0_auth_cognito" / "config_gen.yaml"

# the two tables of the dag model, the two tables of the timeline model, and
# the shared relationship table, in names_build key order. ensure/test
# scripts loop over this list.
TABLE_KEY_LIST = [
    "table_obj_dag",
    "table_version_dag",
    "table_obj_timeline",
    "table_version_timeline",
    "table_rel_head",
]


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def cognito_gen_load():
    """generated config of _0_auth_cognito: cognito ids (user pool id, app
    client ids) and the user table name. the user table belongs to
    _0_auth_cognito and uses that sub-project's own name prefix, so its name
    is read from there instead of being built from this service's prefix."""
    if not PATH_COGNITO_CONFIG_GEN.exists():
        raise SystemExit(
            f"{PATH_COGNITO_CONFIG_GEN} not found, run _0_auth_cognito/"
            "ensure_cognito.py and ensure_user_table.py first"
        )
    with open(PATH_COGNITO_CONFIG_GEN) as f:
        return yaml.safe_load(f)


def names_build(config):
    """names of the aws resource instances of the obj service, built from
    this service's own name prefix (each service has its own prefix). the
    prefix is terminated by the '--' separator per
    /doc/aws_oa.md#sub-project-namespace: {prefix}--{resource-name}. objects
    of the two history models (obj-version-dag / obj-version-timeline) are
    stored in different tables: each model owns an object metadata table and
    a version table, named after the model. the rel-head table (relationships
    between objects, as logged by the host object's HEAD version) is shared
    by both models."""
    prefix = config["name_prefix"]
    return {
        "table_obj_dag": f"{prefix}--obj-dag",
        "table_version_dag": f"{prefix}--obj-version-dag",
        "table_obj_timeline": f"{prefix}--obj-timeline",
        "table_version_timeline": f"{prefix}--obj-version-timeline",
        "table_rel_head": f"{prefix}--rel-head",
        "lambda_role": f"{prefix}--api-role",
        "lambda_function": f"{prefix}--api",
        "http_api": f"{prefix}--api",
    }
