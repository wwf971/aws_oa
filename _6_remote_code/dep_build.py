# the packages the lambdas of the code service need beyond their runtime:
# dulwich (git in python: backend/code_git.py) and PyYAML (the parser:
# backend/code_parse.py). boto3 and urllib3, which dulwich fetches with, come
# with the runtime of lambda and are not packed.
#
#   dep_dir_ensure(runtime)   -> the folder holding them, installed for the
#                                platform of lambda (linux x86_64, the python
#                                of the runtime), whatever machine runs this
#
# the folder is generated/lambda-dep/ (git-ignored). it is made by pip once
# and kept: it is made again only when the list below, or the runtime,
# changes. ensure_architect.py zips its content into both lambdas
# (aws_utils lambda_zip_build dir_list_extra).
#
# the scripts of this machine (test.py local, local_serve.py) import the same
# two packages from their own environment: /requirements.txt names them, in
# the same versions.

import json
import shutil
import subprocess
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
DIR_DEP = DIR_SELF / "generated" / "lambda-dep"
# beside the folder, not in it: what is in the folder goes into the lambdas
PATH_MARKER = DIR_SELF / "generated" / "lambda-dep.json"

REQUIREMENT_LIST = ["dulwich==0.22.4", "PyYAML==6.0.2"]
PLATFORM = "manylinux2014_x86_64"


def dep_dir_ensure(runtime):
    """runtime: the runtime of the lambdas as their config names it
    (python3.12). returns the folder of the packages."""
    python_version = runtime[len("python"):]
    marker = {"requirementList": REQUIREMENT_LIST, "platform": PLATFORM, "pythonVersion": python_version}
    if PATH_MARKER.exists() and json.loads(PATH_MARKER.read_text()) == marker:
        print(f"lambda packages: ok ({', '.join(REQUIREMENT_LIST)})")
        return DIR_DEP
    shutil.rmtree(DIR_DEP, ignore_errors=True)
    DIR_DEP.mkdir(parents=True)
    # --no-deps: what they need further (urllib3) is in the runtime of lambda
    subprocess.run(
        [
            sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
            "--target", str(DIR_DEP), "--platform", PLATFORM, "--implementation", "cp",
            "--python-version", python_version, "--only-binary=:all:", "--no-deps",
        ] + REQUIREMENT_LIST,
        check=True,
    )
    PATH_MARKER.write_text(json.dumps(marker))
    print(f"lambda packages: installed for {PLATFORM}, python {python_version} ({', '.join(REQUIREMENT_LIST)})")
    return DIR_DEP
