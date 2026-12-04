# the doc page of the deployment (@react-doc-apps/file-transfer/doc/README.md#a-drive-in-the-cloud),
# made when a script needs it and removed after: script-page/page-create.mjs of the package writes
# it into generated/ of the package (ignored by git there), from the backend of this deployment
# (page_backend.py), with the ids of its objects kept in page-id.yaml of the package (sitePage), so
# it is the same page every time and nothing of it is kept.
#
#   with site_page_made() as dir_page:      {package}/generated/run-{random}/site-page: a folder of
#       ...                                 its own for each run, so a script never removes the page
#                                           site-dev.mjs serves (generated/site-page); its name is
#                                           its alias. build it, read its drive; the folder goes
#                                           afterwards, with the backend written beside it
#
# page-create.mjs runs from react-doc's main/frontend (where tsx is), as its header says; react-doc
# and the package are found by share.frontend.react_doc_dir and package_dir of the config.

import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from config_gen import config_load, package_dir_get, react_doc_dir_get
from page_backend import page_backend_write

# the alias of the page in its links: the name of its folder
PAGE_DIR_NAME = "site-page"
# the backend the page is made with, written beside it for the run
BACKEND_FILE_NAME = "backend.yaml"


def site_page_create(dir_page, path_backend, config=None):
    """the page written into dir_page (inside generated/ of the package, holding no doc page yet)."""
    config = config or config_load()
    dir_react_doc = react_doc_dir_get(config)
    path_page_create = package_dir_get(config) / "script-page" / "page-create.mjs"
    subprocess.run(
        [
            "node", "--import", "tsx", "--import", "./src/lib/node-test-register.js",
            str(path_page_create), "--out", str(dir_page), "--backend", str(path_backend), "--react-doc", str(dir_react_doc),
        ],
        cwd=dir_react_doc / "main" / "frontend", check=True,
    )


@contextmanager
def site_page_made(config=None):
    """the page made in a folder of its own under generated/ of the package, removed when the block ends (also on an error)."""
    config = config or config_load()
    dir_generated = package_dir_get(config) / "generated"
    dir_generated.mkdir(exist_ok=True)
    dir_temp = Path(tempfile.mkdtemp(prefix="run-", dir=str(dir_generated)))
    try:
        path_backend = page_backend_write(dir_temp / BACKEND_FILE_NAME)
        dir_page = dir_temp / PAGE_DIR_NAME
        print(f"making the doc page of the deployment in {dir_page} (script-page/page-create.mjs of the package)...")
        site_page_create(dir_page, path_backend, config)
        yield dir_page
    finally:
        shutil.rmtree(dir_temp, ignore_errors=True)
