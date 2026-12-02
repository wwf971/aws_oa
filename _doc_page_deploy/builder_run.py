# a builder of the deployed deployment service, on this machine: it takes the
# builds that wait and makes each with the main project of react-doc of a
# checkout of this machine (react-doc build), as doc_page_deploy_impl.md#the-builder
# says. the service builds nothing itself: until a builder runs, a build
# waits (queued).
#
#   python3 builder_run.py                 every build that waits now, then stop
#   python3 builder_run.py --watch         go on: ask again every 5 seconds
#   python3 builder_run.py --watch 20      … every 20 seconds
#   --react-doc DIR    the checkout to build with (config: builder.react_doc_dir)
#   --name NAME        what this builder is known by in the builds it makes (config: builder.name)
#
# it asks the service at its maintenance door: the api function invoked
# directly (/aws_utils/lambda_door_util.py: maintain_invoke). nobody signs in;
# whoever may invoke the function may be a builder. what it reads and puts
# (the source of a build, the zip of a commit, its bundle) goes through the
# signed addresses an order names, over https. the program itself is
# builder/builder_core.py, which knows nothing of aws.

import argparse
import sys
import time
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "builder"))

from aws_utils import maintain_invoke
from builder_core import Builder, HttpTransfer, package_own_find, react_doc_build_make, toolchain_read
from config_gen import CONFIG_KEY, aws_client_make, config_gen_load, config_load, react_doc_dir_get

WATCH_SEC_DEFAULT = 5


class TransferFile(HttpTransfer):
    """the addresses of an order, used over https."""


def args_parse():
    parser = argparse.ArgumentParser(description="a builder of the deployed deployment service, on this machine")
    parser.add_argument("--watch", nargs="?", type=int, const=WATCH_SEC_DEFAULT, metavar="SEC", help="go on asking for work, every SEC seconds")
    parser.add_argument("--react-doc", metavar="DIR", help="the checkout of react-doc to build with")
    parser.add_argument("--name", help="what this builder is known by")
    parser.add_argument("--package-dir", action="append", default=[], metavar="DIR", help="a folder of packages this builder brings beside its checkout ({DIR}/{name}/doc-package.yaml); repeat for several. added to builder.package_dir_list of the config")
    return parser.parse_args()


def main():
    args = args_parse()
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    if not gen.get("api_function"):
        raise SystemExit("config_gen.yaml names no api function: run ensure_architect.py first")
    dir_react_doc = str(Path(args.react_doc).resolve()) if args.react_doc else str(react_doc_dir_get(config, "builder"))
    toolchain = toolchain_read(dir_react_doc)
    lambda_client = aws_client_make(config, "lambda")
    # the packages this builder brings beside its checkout: folders of the config (relative to this folder), and of the command line
    dir_package_own_list = [str((Path(__file__).resolve().parent / one).resolve()) for one in config[CONFIG_KEY]["builder"].get("package_dir_list") or []]
    dir_package_own_list += [str(Path(one).resolve()) for one in args.package_dir]
    for dir_package in dir_package_own_list:
        if not Path(dir_package).is_dir():
            raise SystemExit(f"a folder of packages of the builder is not there: {dir_package}")
    builder = Builder(
        lambda user_id, method, path, call_args: maintain_invoke(lambda_client, gen["api_function"], user_id, method, path, call_args),
        TransferFile(), react_doc_build_make(dir_react_doc, int(config[CONFIG_KEY]["builder"]["build_timeout_sec"]), dir_package_own_list),
        args.name or config[CONFIG_KEY]["builder"]["name"], toolchain, package_own_find=lambda name: package_own_find(dir_react_doc, name, dir_package_own_list),
    )
    print(f"the builder {builder.name}: {toolchain['name']} {toolchain['version']} at {toolchain['commit'][:10] or 'no commit'}, {dir_react_doc}" + (f"; its own packages also in {', '.join(dir_package_own_list)}" if dir_package_own_list else ""))
    count = 0
    try:
        while True:
            build = builder.take_one()
            if build is not None:
                count += 1
                continue
            if args.watch is None:
                break
            time.sleep(max(1, args.watch))
    except KeyboardInterrupt:
        print("\nstopped")
    print(f"{count} build(s) made" if count else "no build waits")


if __name__ == "__main__":
    main()
