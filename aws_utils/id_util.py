# random id issuing, shared by all sub-projects (id-format.md): an id is a
# plain random 0-9 a-z string with no semantic prefix/suffix.
#
# this module must stay standalone (stdlib only, no imports from the rest of
# aws_utils), because lambda backends do not have the aws_utils package: the
# ensure scripts zip THIS FILE into the deployment zip at the top level
# (lambda_zip_build(..., [PATH_ID_UTIL])), and the backend code imports it as
# a top level module:
#
#   from id_util import id_generate

import secrets
import string
from pathlib import Path

ID_LENGTH = 16
ID_CHARS = string.digits + string.ascii_lowercase

# for lambda_zip_build path_list_extra of sub-projects whose backend uses ids
PATH_ID_UTIL = Path(__file__).resolve()


def id_generate(length=ID_LENGTH):
    return "".join(secrets.choice(ID_CHARS) for _ in range(length))
