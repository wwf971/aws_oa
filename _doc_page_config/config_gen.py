# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder. also holds the name
# of its table, and what a section is checked with before it is written.

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import (  # noqa: F401  aws_client_make is re-exported for scripts
    SECTION_ACCESS,
    SECTION_SIGN_UP,
    access_section_read,
    aws_client_make,
    signup_policy_read,
)

CONFIG_KEY = "doc_page_config"

# the services of the remote backend an access rule can be about
# (RemoteService.SERVICE_KEY of each)
SERVICE_KEY_LIST = ["code", "vault", "deploy", "service"]

# the sections there are: name -> what reads and checks its value (a mapping
# out, ValueError for what is none). a section of another name is a typing
# mistake, and nothing is written. a new section is one more entry here, and
# a reader in whatever service uses it.
SECTION_READ_BY_NAME = {
    SECTION_SIGN_UP: signup_policy_read,
    SECTION_ACCESS: lambda value: access_section_read(value, SERVICE_KEY_LIST),
}


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def names_build(config):
    """names of the aws resource instances of the sub-project:
    {prefix}--{resource-name} (/doc/aws_oa.md#sub-project-namespace)."""
    return {"table_config": f"{config['name_prefix']}--config"}


def section_by_name_read(config):
    """the sections of the layered config, each checked: { name: value }.
    raises ValueError naming what is wrong: nothing is written then."""
    section_by_name = (config.get(CONFIG_KEY) or {}).get("section") or {}
    if not isinstance(section_by_name, dict):
        raise ValueError(f"{CONFIG_KEY}.section: a mapping of sections")
    name_unknown_list = sorted(set(section_by_name) - set(SECTION_READ_BY_NAME))
    if name_unknown_list:
        raise ValueError(f"{CONFIG_KEY}.section: no such section: {', '.join(name_unknown_list)} (the sections are {', '.join(SECTION_READ_BY_NAME)})")
    return {name: SECTION_READ_BY_NAME[name](value) for name, value in section_by_name.items()}
