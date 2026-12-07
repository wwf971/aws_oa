# the template "livestream" registered at the backend service subsystem of the deployment
# (/_doc_page_service; @react-doc/backend_remote/service/doc/README.md#what-is-registered).
#
#   python3 service_register.py             registered, or registered again after the script changed
#   python3 service_register.py --show      the template as the subsystem holds it
#   python3 service_register.py --remove    no longer registered (its channels stay listed, answered as gone)
#
# registering does three things, each an ensure:
#   - the roles of the subsystem may invoke the provider function (a permission on
#     this function: the subsystem is given nothing that names a provider)
#   - the subsystem asks the provider what it exposes and keeps the answer: the
#     declaration is never typed here. a declaration that changed is a new
#     version of the template
#   - the first time: who may make a channel (config.yaml: livestream.use).
#     afterwards that is the subsystem's to keep, and this script never overwrites
#     it (change it in the console Services, or at the maintenance door)
#
# run ensure_architect.py first (the provider function must be there), and the
# ensure script of /_doc_page_service before that.

import argparse
import json
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from config_gen import CONFIG_KEY, config_gen_load, config_initial_build, config_load, subsystem_gen_load, use_build

from aws_utils.service_register_util import template_get, template_register, template_remove

TEMPLATE_DESCRIPTION = "A channel to stream to from OBS or a browser, watched in real time; its engine runs only while it is on air"


def args_parse():
    parser = argparse.ArgumentParser(description="register the livestream template at the backend service subsystem")
    parser.add_argument("--show", action="store_true", help="print the template as the subsystem holds it")
    parser.add_argument("--remove", action="store_true", help="take the template out of the subsystem")
    parser.add_argument("--note", default="", help="what changed, kept with a new version of the template")
    return parser.parse_args()


def main():
    args = args_parse()
    config = config_load()
    subsystem_gen = subsystem_gen_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    template_name = config[CONFIG_KEY]["template_name"]
    if args.show:
        print(json.dumps(template_get(config, subsystem_gen, template_name), indent=2, ensure_ascii=False))
        return 0
    if args.remove:
        template_remove(config, subsystem_gen, template_name)
        return 0
    if not gen.get("provider_function_arn"):
        raise SystemExit("config_gen.yaml has no provider function: run ensure_architect.py first")
    template_register(
        config, subsystem_gen, gen["provider_function"], None,
        {
            "name": template_name, "kind": "app", "description": TEMPLATE_DESCRIPTION,
            "config": config_initial_build(config), "note": args.note,
        },
        use_build(config),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
