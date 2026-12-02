# the doc page of the deployment (doc/README.md#a-drive-in-the-cloud), made when a script needs it and
# removed after: script-page/page-create.mjs writes it into generated/ of this folder (ignored by
# git, the root .gitignore of aws_oa), from the config_gen.yaml of the backends, with the ids of its
# objects recorded in this sub-project's config_gen.yaml (site_page), so it is the same page every
# time and nothing of it is kept.
#
#   with site_page_made() as dir_page:      generated/run-{random}/site-page: a folder of its own for
#       ...                                 each run, so a script never removes the page site-dev.mjs
#                                           serves (generated/site-page); its name is its alias. build
#                                           it, read its drive; the folder goes afterwards
#
# page-create.mjs runs from react-doc's main/frontend (where tsx is), as its header says; react-doc
# is found by share.frontend.react_doc_dir of the config (config_gen.react_doc_dir_get).

import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from config_gen import config_load, react_doc_dir_get

DIR_SELF = Path(__file__).resolve().parent
PATH_PAGE_CREATE = DIR_SELF / "script-page" / "page-create.mjs"
# where every page of this sub-project is generated (page-create.mjs refuses another place)
DIR_GENERATED = DIR_SELF / "generated"
# the alias of the page in its links: the name of its folder
PAGE_DIR_NAME = "site-page"


def site_page_create(dir_page, config=None):
    """the page written into dir_page (which must not hold a doc page yet)."""
    dir_react_doc = react_doc_dir_get(config or config_load())
    dir_frontend = dir_react_doc / "main" / "frontend"
    subprocess.run(
        [
            "node", "--import", "tsx", "--import", "./src/lib/node-test-register.js",
            str(PATH_PAGE_CREATE), "--out", str(dir_page), "--react-doc", str(dir_react_doc),
        ],
        cwd=dir_frontend, check=True,
    )


@contextmanager
def site_page_made(config=None):
    """the page made in a folder of its own under generated/, removed when the block ends (also on an error)."""
    DIR_GENERATED.mkdir(exist_ok=True)
    dir_temp = Path(tempfile.mkdtemp(prefix="run-", dir=str(DIR_GENERATED)))
    try:
        dir_page = dir_temp / PAGE_DIR_NAME
        print(f"making the doc page of the deployment in {dir_page} (script-page/page-create.mjs)...")
        site_page_create(dir_page, config)
        yield dir_page
    finally:
        shutil.rmtree(dir_temp, ignore_errors=True)
