# the code service on this machine, without aws: the same service
# (backend/code_service.py) over a table and a bucket in memory
# (code_store_local.py), answered over http on the loopback address only.
# for working on the portal, and for trying the service: nothing of it lasts
# longer than the process.
#
#   python3 local_serve.py                    serve on http://127.0.0.1:45199
#   python3 local_serve.py --port 45199
#   python3 local_serve.py --seed             start with something in it: a small sample
#                                             repository (test_sample.py) added, two commits
#                                             taken out and parsed, a library importing both
#   python3 local_serve.py --source URL=DIR   the url is fetched from a folder of this machine
#                                             (a checkout), not from its host. repeat for several.
#                                             with --seed, each is added, its latest commit
#                                             taken out and parsed
#
# who is asking: nobody is signed in here. every request is the one local
# user, and GET /status says so (auth.kind "none", no role, no MFA): a page
# then sends no credential. a url the service may fetch is still one of the
# allowed hosts; --source only says where its bytes come from.
#
# a page of another origin (the development server of react-doc) may call it:
# cors as the deployed api answers it. the http server itself is the one every
# service of the remote backend is served by on a desk
# (/aws_utils/remote_local_util.py: local_serve).

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import ACCESS_CONFIG_ANY
from code_store_local import ThreadRunner, claims_local_build, service_local_make
from config_gen import config_load
from test_sample import repo_sample_make

from aws_utils.remote_local_util import HOST_LOCAL, local_serve

PORT_DEFAULT = 45199
URL_SAMPLE = "https://github.com/sample-owner/sample-repo"


def seed(service, url_list):
    """something to look at: each url added, its latest commits taken out and
    parsed, and a library of components importing the parses."""
    claims = claims_local_build()

    def call(method, path, args):
        _status, answer = service.request(method, path, args if method == "GET" else {}, args if method == "POST" else {}, claims, {})
        if answer["code"] != 0:
            raise SystemExit(f"seed: {method} {path} answered {answer}")
        return answer["data"]

    def action_wait(action):
        while action["status"] in ("queued", "running"):
            time.sleep(0.2)
            action = call("GET", "/action/get", {"actionId": action["actionId"]})["action"]
        if action["status"] != "done":
            raise SystemExit(f"seed: the action {action['kind']} failed: {action['message']}")
        return action

    parse_id_list = []
    for url in url_list:
        added = call("POST", "/repo/add", {"url": url})
        action_wait(added["action"])
        repo = call("GET", "/repo/get", {"repoId": added["repo"]["repoId"]})["repo"]
        # the commit before the latest first, so the latest is the later import
        sha_list = [one["sha"] for one in repo["commitRecentList"][:2]][::-1]
        for sha in sha_list:
            extracted = action_wait(call("POST", "/commit/extract", {"repoId": repo["repoId"], "ref": sha})["action"])
            parsed = action_wait(call("POST", "/parse/run", {"commitId": extracted["result"]["commitId"]})["action"])
            parse_id_list.append(parsed["result"]["parseId"])
        print(f"seeded: {url} ({len(sha_list)} commit(s) taken out and parsed)")
    library = call("POST", "/library/create", {"libraryType": "comp-mdx", "name": "Components of the pages"})["library"]
    call("POST", "/library/import/set", {"libraryId": library["libraryId"], "importList": [{"parseId": parse_id} for parse_id in parse_id_list]})
    call("POST", "/library/create", {"libraryType": "type"})


def args_parse():
    parser = argparse.ArgumentParser(description="the code service on this machine, in memory")
    parser.add_argument("--port", type=int, default=PORT_DEFAULT)
    parser.add_argument("--seed", action="store_true", help="start with a sample repository, commits, parses and a library")
    parser.add_argument("--source", action="append", default=[], metavar="URL=DIR", help="fetch this url from a folder of this machine")
    return parser.parse_args()


def main():
    args = args_parse()
    config = config_load()
    # nobody is signed in on this machine: the service asks for no role and no MFA
    config["doc_page_code"]["access"] = ACCESS_CONFIG_ANY
    source_by_url = {}
    for text in args.source:
        url, _sep, dir_source = text.partition("=")
        if not dir_source or not os.path.isdir(dir_source):
            raise SystemExit(f"--source is URL=DIR, DIR a folder holding a git repository: {text}")
        source_by_url[url.rstrip("/")] = os.path.abspath(dir_source)
    with tempfile.TemporaryDirectory(prefix="code-local-") as dir_temp:
        url_seed_list = list(source_by_url)
        if args.seed:
            dir_sample = os.path.join(dir_temp, "sample")
            repo_sample_make(dir_sample)
            source_by_url[URL_SAMPLE] = dir_sample
            url_seed_list = [URL_SAMPLE] + url_seed_list
        url_base = f"http://{HOST_LOCAL}:{args.port}"
        service, _db, bucket = service_local_make(config, ThreadRunner(), source_by_url=source_by_url, url_base=url_base)
        if args.seed:
            seed(service, url_seed_list)
        local_serve(service, claims_local_build(), args.port, [bucket], "the code service of this machine")


if __name__ == "__main__":
    main()
