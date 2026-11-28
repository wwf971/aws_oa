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
# cors as the deployed api answers it.

import argparse
import json
import os
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from code_store_local import ThreadRunner, claims_local_build, service_local_make
from config_gen import config_load
from test_sample import repo_sample_make

HOST = "127.0.0.1"
PORT_DEFAULT = 45199
URL_SAMPLE = "https://github.com/sample-owner/sample-repo"
CORS_HEADER_DICT = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "authorization, content-type, x-client-instance-id",
    "Access-Control-Max-Age": "3600",
}
OBJECT_PREFIX = "/__object/"


def handler_make(service, bucket):
    claims = claims_local_build()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format_text, *args):
            if "/overview" not in (args[0] if args else ""):
                sys.stderr.write(f"  {format_text % args}\n")

        def answer(self, status, body, content_type="application/json; charset=utf-8", header_dict=None):
            self.send_response(status)
            for key, value in dict(CORS_HEADER_DICT, **(header_dict or {})).items():
                self.send_header(key, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.answer(204, b"")

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path.startswith(OBJECT_PREFIX):
                self.object_answer(url)
                return
            self.request_answer("GET", url, {})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                self.answer(400, json.dumps({"code": -1, "message": "the body must be json"}).encode("utf-8"))
                return
            self.request_answer("POST", urlsplit(self.path), body)

        def request_answer(self, method, url, body):
            header_dict = {key.lower(): value for key, value in self.headers.items()}
            status, answer = service.request(method, url.path, dict(parse_qsl(url.query)), body, claims, header_dict)
            self.answer(status, json.dumps(answer, ensure_ascii=False).encode("utf-8"))

        def object_answer(self, url):
            """an object of the bucket, as the signed url of the deployed service answers it."""
            data = bucket.get(unquote(url.path[len(OBJECT_PREFIX):]))
            if data is None:
                self.answer(404, json.dumps({"code": -3, "message": "no such object"}).encode("utf-8"))
                return
            name = dict(parse_qsl(url.query)).get("name") or "download"
            self.answer(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{name}"'})

    return Handler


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
    config["remote_code"]["access"] = {"role": "", "is_mfa_required": False}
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
        url_base = f"http://{HOST}:{args.port}"
        service, _db, bucket = service_local_make(config, ThreadRunner(), source_by_url=source_by_url, url_base=url_base)
        if args.seed:
            seed(service, url_seed_list)
        server = ThreadingHTTPServer((HOST, args.port), handler_make(service, bucket))
        print(f"the code service of this machine: {url_base} (GET /status); in memory, gone when this stops")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
