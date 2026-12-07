# the site of the portal: the doc page of the deployment (script-page/page-create.mjs: the portal
# Services of the subsystem and the account of the person), built as one html file and served by a
# cloudfront distribution from a private bucket.
#
#   python3 ensure_frontend.py            the site ensured and the page placed
#   python3 ensure_frontend.py --delete   the site removed
#
# what the site is made of, how the page is made, built and placed: /aws_utils/site_util.py
# (PortalSite), the same for every service that hosts its portal. run ensure_architect.py first:
# the page names the api endpoint it wrote to config_gen.yaml.

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from config_gen import CONFIG_KEY, config_gen_load, config_gen_save, config_load, names_build, react_doc_dir_get

from aws_utils.site_util import PortalSite


def main():
    config = config_load()
    site = PortalSite(
        DIR_SELF, config, names_build(config), config[CONFIG_KEY]["frontend"]["price_class"], react_doc_dir_get(config),
        config_gen_load, config_gen_save,
    )
    site.main(
        lambda config_gen: bool((config_gen.get(CONFIG_KEY) or {}).get("api_endpoint")),
        "config_gen.yaml has no api endpoint: run ensure_architect.py first",
    )


if __name__ == "__main__":
    main()
