# the site of the management center: its doc page (script-page/page-create.mjs:
# the portals Deploy, Vault, Code and Services, the account of the person, an asset
# storage), built as one html file and served by a cloudfront distribution
# from a private bucket.
#
#   python3 ensure_frontend.py            the site ensured and the page placed
#   python3 ensure_frontend.py --delete   the site removed
#
# what the site is made of, how the page is made, built and placed:
# /aws_utils/site_util.py (PortalSite), the same for every sub-project that
# hosts a page. the center has no backend of its own: run the ensure scripts
# of what its page names first (config_gen.SUB_NEEDED_LIST). after its site is
# made, ensure_architect.py of _doc_page_deploy lists it among the endpoints
# of the backend, so it can be given an address of a domain.

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from config_gen import CONFIG_KEY, config_gen_load, config_gen_save, config_load, names_build, react_doc_dir_get, sub_missing_list

from aws_utils.site_util import PortalSite


def main():
    config = config_load()
    site = PortalSite(
        DIR_SELF, config, names_build(config), config[CONFIG_KEY]["frontend"]["price_class"], react_doc_dir_get(config),
        config_gen_load, config_gen_save,
    )
    missing_list = sub_missing_list()
    site.main(
        lambda config_gen: not missing_list,
        f"the page of the center names what is not there yet: run the ensure scripts of {', '.join(missing_list)} first",
    )


if __name__ == "__main__":
    main()
