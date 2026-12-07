# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder. also holds the names
# of its resource instances (the site) and which sub-projects its page names.

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import aws_client_make  # noqa: F401  re-exported for scripts

SUB_NAME = DIR_SELF.name
CONFIG_KEY = "doc_page_center"
# what the page of the center names: each sub-project with the key of its
# config_gen.yaml that says where it is reached
SUB_NEEDED_LIST = [
    ("_0_auth_cognito", "auth_provider"),
    ("_doc_page_deploy", "doc_page_deploy"),
    ("_doc_page_vault", "doc_page_vault"),
    ("_doc_page_code", "doc_page_code"),
    ("_doc_page_service", "doc_page_service"),
    ("_doc_page_storage", "doc_page_storage"),
]


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def sub_missing_list():
    """the sub-projects the page names that were not ensured yet."""
    missing_list = []
    for sub_name, key in SUB_NEEDED_LIST:
        path = DIR_SELF.parent / sub_name / "config_gen.yaml"
        gen = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
        if not gen.get(key):
            missing_list.append(sub_name)
    return missing_list


def names_build(config):
    """names of the aws resource instances of the center: its site."""
    prefix = config["name_prefix"]
    return {
        "bucket_site": f"{prefix}--site".replace("_", "-"),
        "site_oac": f"{prefix}--site-oac",
        "site_distribution": f"{prefix}--site",
    }


def react_doc_dir_get(config):
    return (DIR_SELF / config[CONFIG_KEY]["frontend"]["react_doc_dir"]).resolve()
