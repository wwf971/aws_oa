# the watch page placed at the edge: the page a viewer opens by a watch link
# (watch/ and the player of the package), in the bucket of the edge under
# watch/, with where the backend service subsystem is asked (config.json beside it).
#
#   python3 ensure_frontend.py            the page placed, what changed invalidated
#
# what the page is and how it is placed: engine_architect.watch_place. run
# ensure_architect.py first (the edge must be there). the console is no site
# of this sub-project: it is a doc page placed as a product by
# /_doc_page_deploy/product_livestream_make.py.

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import denied_report
from config_gen import CONFIG_KEY, config_gen_load, config_load, subsystem_gen_load, names_build
from engine_architect import watch_place


def main():
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("edge_distribution_id"):
        raise SystemExit("config_gen.yaml has no edge: run ensure_architect.py first")
    watch_place(config, names_build(config), gen, subsystem_gen_load()["api_endpoint"])
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
