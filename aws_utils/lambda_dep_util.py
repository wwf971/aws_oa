# the packages a lambda needs beyond its runtime, installed for the platform
# of lambda into a folder a deployment zip takes in
# (lambda_zip_build(..., dir_list_extra=[the folder])).
#
#   dep_dir_ensure(dir_generated, requirement_list, runtime)
#     -> the folder holding them: {dir_generated}/lambda-dep/, installed for
#        linux x86_64 and the python of the runtime, whatever machine runs this
#
# the folder is made by pip once and kept: it is made again only when the
# list, or the runtime, changes (a marker beside it says what it holds).
# dir_generated is the generated/ folder of a sub-project, which git ignores.
# boto3 and what it needs come with the runtime of lambda and are not packed
# (--no-deps: a requirement names everything it brings).
#
# the scripts of this machine import the same packages from their own
# environment: /requirements.txt names them, in the same versions.

import json
import shutil
import subprocess
import sys
from pathlib import Path

PLATFORM = "manylinux2014_x86_64"
DEP_DIR_NAME = "lambda-dep"


def dep_dir_ensure(dir_generated, requirement_list, runtime):
    """runtime: the runtime of the lambdas as their config names it
    (python3.12). returns the folder of the packages."""
    dir_dep = Path(dir_generated) / DEP_DIR_NAME
    # beside the folder, not in it: what is in the folder goes into the lambdas
    path_marker = Path(dir_generated) / f"{DEP_DIR_NAME}.json"
    python_version = runtime[len("python"):]
    marker = {"requirementList": list(requirement_list), "platform": PLATFORM, "pythonVersion": python_version}
    if path_marker.exists() and json.loads(path_marker.read_text()) == marker:
        print(f"lambda packages: ok ({', '.join(requirement_list)})")
        return dir_dep
    shutil.rmtree(dir_dep, ignore_errors=True)
    dir_dep.mkdir(parents=True)
    subprocess.run(
        [
            sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
            "--target", str(dir_dep), "--platform", PLATFORM, "--implementation", "cp",
            "--python-version", python_version, "--only-binary=:all:", "--no-deps",
        ] + list(requirement_list),
        check=True,
    )
    path_marker.write_text(json.dumps(marker))
    print(f"lambda packages: installed for {PLATFORM}, python {python_version} ({', '.join(requirement_list)})")
    return dir_dep
