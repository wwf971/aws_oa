# the packages the lambdas of the code service need beyond their runtime:
# dulwich (git in python: backend/code_git.py) and PyYAML (the parser:
# backend/code_parse.py). boto3 and urllib3, which dulwich fetches with, come
# with the runtime of lambda and are not packed.
#
#   dep_dir_ensure(runtime)   -> the folder holding them, installed for the
#                                platform of lambda (linux x86_64, the python
#                                of the runtime), whatever machine runs this
#
# the folder is generated/lambda-dep/ (git-ignored), made by pip once and
# kept: how is /aws_utils/lambda_dep_util.py, shared with the other services.
# ensure_architect.py zips its content into both lambdas (aws_utils
# lambda_zip_build dir_list_extra).
#
# the scripts of this machine (test.py local, local_serve.py) import the same
# two packages from their own environment: /requirements.txt names them, in
# the same versions.

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import dep_dir_ensure as _dep_dir_ensure  # noqa: E402

REQUIREMENT_LIST = ["dulwich==0.22.4", "PyYAML==6.0.2"]


def dep_dir_ensure(runtime):
    """runtime: the runtime of the lambdas as their config names it
    (python3.12). returns the folder of the packages."""
    return _dep_dir_ensure(DIR_SELF / "generated", REQUIREMENT_LIST, runtime)
