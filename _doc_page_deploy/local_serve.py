# the remote backend on this machine, without aws: the deployment service
# (backend/deploy_service.py) with the two services it stands on beside it
# (the code service, the vault service), each over its own stand-ins in
# memory (deploy_store_local.py), each answered over http on the loopback
# address only. with them: the edge (the targets are answered below
# {deploy address}/__site/) and a builder (a thread that takes the builds
# that wait). for working on the portals, and for trying a deployment from a
# workspace to an address: nothing of it lasts longer than the process.
#
#   python3 local_serve.py                 deploy 45203, vault 45198, code 45199
#   python3 local_serve.py --seed          start with something in all three: a vault with doc
#                                          pages and two workspaces, a sample repository parsed
#                                          into exposed libraries, an environment, a deployment
#                                          built and placed at a target anybody sees, a second
#                                          one not built yet, a domain with an address, a product
#                                          (the first deployment as its entry part, two ways in)
#                                          placed at a target of its own. the guide and the notes
#                                          have versions (the guide a newer one than Site builds:
#                                          the product can be upgraded), and a key pushes the guide
#   python3 local_serve.py --build sample  builds are made without node, as a page that lists
#                                          what it was made of (the default: react-doc build of
#                                          the checkout the config names, builder.react_doc_dir)
#   --port N --port-vault N --port-code N
#
# the ports of the vault and the code service are those of their own local
# servers (/_doc_page_vault/local_serve.py, /_doc_page_code/local_serve.py),
# so the objects of the packages remote-vault and remote-code name them: stop
# those servers first, or name other ports.
#
# who is asking: nobody is signed in here. every request is the one local
# user, and GET /status of each service says so (auth.kind "none").

import argparse
import importlib.util
import mimetypes
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import ACCESS_CONFIG_ANY, access_read
from config_gen import CONFIG_KEY, DIR_EDGE, config_load, react_doc_dir_get
from deploy_store_local import (
    DIR_CODE,
    DIR_VAULT,
    SITE_ROUTE,
    USER_ID_LOCAL,
    ThreadRunner,
    backend_local_make,
    claims_local_build,
)

import deploy_edge  # noqa: E402
from builder_core import Builder, package_own_find, react_doc_build_make, toolchain_read  # noqa: E402

from aws_utils.remote_local_util import HOST_LOCAL, local_server_make  # noqa: E402

PORT_DEFAULT = 45203
PORT_VAULT_DEFAULT = 45198
PORT_CODE_DEFAULT = 45199
URL_SAMPLE = "https://github.com/sample-owner/sample-repo"
ZONE_NAME_LOCAL = "example.dev"
PATH_GATE_LOCAL = DIR_EDGE / "gate-local.html"
# the sign-up policies the deployment service of this machine is told of (the section signUp of a
# shared config): what the check of a product reads its policies and roles from. nobody registers
# here, so nothing applies them
SIGN_UP_LOCAL = {
    "mode": "closed", "wayList": ["password"], "allowList": [], "accountCountMax": 0, "roleList": ["doc-page-user"],
    "policyByName": {
        "site": {"mode": "open", "wayList": ["password", "google"], "allowList": [], "accountCountMax": 500, "roleList": ["doc-storage", "product-site"]},
        "beta": {"mode": "allowList", "wayList": ["password"], "allowList": ["someone@example.com"], "accountCountMax": 0, "roleList": ["product-beta"]},
    },
}


class SharedConfigLocal:
    """the shared config of this machine: the one section above. the access
    rules stay those of the config (nobody is signed in here)."""

    def section_get(self, name):
        return SIGN_UP_LOCAL if name == "signUp" else None
BUILD_POLL_SEC = 1.0
CONTENT_TYPE_HTML = "text/html; charset=utf-8"


def module_from_path(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def edge_route_build(backend):
    """what the edge answers on this machine: a GET below /__site/ decided by
    deploy_edge.request_resolve (as the cloudfront function decides it), then
    the object of the site store. the page of the way in is a small page of
    this machine (edge/gate-local.html): nobody signs in here."""

    def route(url, header_dict):
        if not (url.path == SITE_ROUTE or url.path.startswith(f"{SITE_ROUTE}/")):
            return None
        edge = backend.edge
        cookie_dict = deploy_edge.cookie_dict_read(header_dict.get("cookie"))
        decision = deploy_edge.request_resolve(edge.get, edge.secret, "", url.path[len(SITE_ROUTE):] or "/", url.query, cookie_dict, int(time.time()))
        if decision["kind"] == "redirect":
            return decision["status"], b"", "text/plain", {"Location": f"{SITE_ROUTE}{decision['location']}"}
        if decision["kind"] == "object":
            if decision["key"] == f"{deploy_edge.PREFIX_GATE}/{deploy_edge.INDEX_NAME}":
                return 200, PATH_GATE_LOCAL.read_bytes(), CONTENT_TYPE_HTML, {}
            one = backend.bucket_site.object_by_key.get(decision["key"])
            if one is not None:
                return 200, one["data"], one.get("contentType") or mimetypes.guess_type(decision["key"])[0] or "application/octet-stream", {}
        return 404, b"Nothing is here.", "text/plain; charset=utf-8", {}

    return route


def seed(backend, dir_temp):
    """something to look at, in all three services."""
    vault_sample = module_from_path("vault_test_sample", DIR_VAULT / "test_sample.py")
    code_sample = module_from_path("code_test_sample", DIR_CODE / "test_sample.py")
    claims = claims_local_build()

    def caller(service, word):
        def call(method, path, args=None):
            args = args or {}
            _status, answer = service.request(method, path, args if method == "GET" else {}, args if method == "POST" else {}, claims, {})
            if answer["code"] != 0:
                raise SystemExit(f"seed: the {word} service answered {method} {path} with {answer}")
            return answer["data"]

        def wait(action):
            while action["status"] in ("queued", "running"):
                time.sleep(0.1)
                action = call("GET", "/action/get", {"actionId": action["actionId"]})["action"]
            if action["status"] != "done":
                raise SystemExit(f"seed: the action {action['kind']} of the {word} service failed: {action['message']}")
            return action

        return call, wait

    vault, vault_wait = caller(backend.vault.service, "vault")
    code, code_wait = caller(backend.code.service, "code")
    deploy, deploy_wait = caller(backend.service, "deployment")

    # the vault: two doc pages the service scaffolds, one put in from a zip, two workspaces
    vault_id = vault("POST", "/vault/create", {"name": "Main vault", "note": "what the local server starts with"})["vault"]["vaultId"]
    guide_id = vault("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]["docPageId"]
    notes_id = vault("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Notes"})["docPage"]["docPageId"]
    sample_id = vault("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Sample page", "scaffold": "empty"})["docPage"]["docPageId"]
    data = vault_sample.page_sample_zip()
    begun = vault("POST", "/upload/begin", {"size": len(data), "contentType": "application/zip"})
    backend.vault.bucket_transfer.put_signed(f"{USER_ID_LOCAL}/upload/{begun['uploadId']}", data, "application/zip")
    vault_wait(vault("POST", "/file/import", {"vaultId": vault_id, "rootId": sample_id, "uploadId": begun["uploadId"]})["action"])
    site_id = vault("POST", "/workspace/create", {"vaultId": vault_id, "name": "Site"})["workspace"]["workspaceId"]
    # one doc page in two workspaces: a workspace is what is deployed, a doc page what is written
    vault("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": site_id, "mountList": [
        {"alias": "guide", "docPageId": guide_id}, {"alias": "notes", "docPageId": notes_id},
    ]})
    handbook_id = vault("POST", "/workspace/create", {"vaultId": vault_id, "name": "Handbook"})["workspace"]["workspaceId"]
    vault("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": handbook_id, "mountList": [
        {"alias": "sample", "docPageId": sample_id}, {"alias": "guide", "docPageId": guide_id},
    ]})

    # the code service: the sample repository, its latest commit parsed, two exposed libraries
    added = code("POST", "/repo/add", {"url": URL_SAMPLE})
    code_wait(added["action"])
    extracted = code_wait(code("POST", "/commit/extract", {"repoId": added["repo"]["repoId"]})["action"])
    parsed = code_wait(code("POST", "/parse/run", {"commitId": extracted["result"]["commitId"]})["action"])
    library_list = []
    for library_type, name in (("package", "Packages of the sample"), ("type", "Types of the sample"), ("comp-mdx", "Components of the sample")):
        library_id = code("POST", "/library/create", {"libraryType": library_type, "name": name})["library"]["libraryId"]
        code("POST", "/library/import/set", {"libraryId": library_id, "importList": [{"parseId": parsed["result"]["parseId"]}]})
        if library_type != "comp-mdx":
            code("POST", "/library/meta/set", {"libraryId": library_id, "isExposed": True})
            library_list.append({"libraryId": library_id})

    # versions of the two doc pages the deployment Site is built of; a key that pushes the guide
    for page_id in (guide_id, notes_id):
        vault_wait(vault("POST", "/version/create", {"vaultId": vault_id, "docPageId": page_id, "note": "what the local server starts with"})["action"])
    vault("POST", "/key/create", {"name": "Desk of the guide", "grantList": [{"permission": "version.push", "vaultId": vault_id, "docPageId": guide_id}]})

    # the deployment service
    bare_id = deploy("POST", "/environment/create", {"name": "Builder's own", "note": "no library: the main project and the packages the builder brings"})["environment"]["environmentId"]
    kit_id = deploy("POST", "/environment/create", {"name": "Sample kit", "note": "the libraries of the sample repository"})["environment"]["environmentId"]
    deploy("POST", "/environment/library/set", {"environmentId": kit_id, "libraryList": library_list})
    deployment_id = deploy("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": site_id, "environmentId": bare_id})["deployment"]["deploymentId"]
    deploy("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": handbook_id, "environmentId": kit_id, "note": "not built yet"})
    # Site builds versions of its doc pages, not what they hold
    deploy("POST", "/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "isLatest": True})
    deploy_wait(deploy("POST", "/build/create", {"deploymentId": deployment_id})["action"])
    time_end = time.time() + 180
    while deploy("GET", "/overview")["workOpenCount"] > 0 and time.time() < time_end:
        time.sleep(0.3)
    build = deploy("GET", "/deployment/get", {"deploymentId": deployment_id})["buildList"][0]
    target = deploy("POST", "/target/create", {"name": "Public site"})["target"]
    deploy("POST", "/target/create", {"name": "Preview"})
    if build["status"] == "built":
        deploy_wait(deploy("POST", "/release/create", {"deploymentId": deployment_id, "targetId": target["targetId"]})["action"])
        deploy("POST", "/deployment/access/set", {"deploymentId": deployment_id, "view": {"audience": "public"}})
    else:
        print(f"seeded: the first build did not come out ({build['status']}: {build['message']}); nothing is placed")
    deploy_wait(deploy("POST", "/domain/attach", {"name": ZONE_NAME_LOCAL})["action"])
    deploy("POST", "/address/create", {"host": f"docs.{ZONE_NAME_LOCAL}", "endpoint": {"kind": "target", "targetId": target["targetId"]}})
    # a product: the deployment Site as its entry part, the role a sign-up policy of this machine gives, two ways in
    product_id = deploy("POST", "/product/create", {"name": "Site app", "says": "The guide and the notes, as an application for the people let in."})["product"]["productId"]
    deploy("POST", "/product/part/set", {"productId": product_id, "partList": [{"path": "", "deploymentId": deployment_id}]})
    deploy("POST", "/product/permission/set", {"productId": product_id, "permission": {"role": "product-site"}})
    deploy("POST", "/product/gate/set", {"productId": product_id, "gateList": [
        {"key": "join", "title": "Join the site", "says": "Register with an email and a password.", "intent": "signUp", "policy": "site"},
        {"key": "signin", "title": "Sign in", "intent": "signIn"},
    ]})
    deploy("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": "docPage:notes/doc"}})
    product_target = deploy("POST", "/target/create", {"targetType": "product", "productId": product_id})["target"]
    if build["status"] == "built":
        deploy_wait(deploy("POST", "/release/create", {"targetId": product_target["targetId"]})["action"])
    # a newer version of the guide: the product can be upgraded
    vault("POST", "/file/change", {"vaultId": vault_id, "rootId": guide_id, "changeList": [{"op": "write", "path": "doc/changes.md", "text": "# Changes\n\nWhat version 2 adds.\n"}]})
    vault_wait(vault("POST", "/version/create", {"vaultId": vault_id, "docPageId": guide_id, "note": "a page of changes"})["action"])
    print(f"seeded: a vault with three doc pages and two workspaces; two exposed libraries; two environments; the deployment Site "
          f"{build['status']} and open to anybody at {target['url']}; the deployment Handbook not built; the domain {ZONE_NAME_LOCAL} (attached nowhere: this machine); "
          f"the product Site app at {product_target['url']}")


def args_parse():
    parser = argparse.ArgumentParser(description="the remote backend on this machine, in memory: the deployment, vault and code services")
    parser.add_argument("--port", type=int, default=PORT_DEFAULT, help="the deployment service")
    parser.add_argument("--port-vault", type=int, default=PORT_VAULT_DEFAULT)
    parser.add_argument("--port-code", type=int, default=PORT_CODE_DEFAULT)
    parser.add_argument("--seed", action="store_true", help="start with something in all three services")
    parser.add_argument("--build", choices=["react-doc", "sample"], default="react-doc", help="how the builder builds (sample: without node)")
    return parser.parse_args()


def main():
    args = args_parse()
    config = config_load()
    # nobody is signed in on this machine: the services ask for no role and no MFA
    config[CONFIG_KEY]["access"] = ACCESS_CONFIG_ANY
    url_base_by_name = {
        "deploy": f"http://{HOST_LOCAL}:{args.port}", "vault": f"http://{HOST_LOCAL}:{args.port_vault}", "code": f"http://{HOST_LOCAL}:{args.port_code}",
    }
    endpoint_list = [
        {"endpointId": f"api-{name}", "kind": "api", "label": f"{label} service", "group": "api", "url": f"{url_base_by_name[name]}/", "ref": {}}
        for name, label in (("deploy", "Deployment"), ("vault", "Vault"), ("code", "Code"))
    ]
    with tempfile.TemporaryDirectory(prefix="deploy-local-") as dir_temp:
        code_sample = module_from_path("code_test_sample_repo", DIR_CODE / "test_sample.py")
        dir_repo = os.path.join(dir_temp, "sample-repo")
        code_sample.repo_sample_make(dir_repo)
        backend = backend_local_make(
            config, runner_make=ThreadRunner, url_base_by_name=url_base_by_name, source_by_url={URL_SAMPLE: dir_repo},
            zone_name_list=[ZONE_NAME_LOCAL], endpoint_list=endpoint_list,
        )
        for part in (backend.code, backend.vault):
            part.service.config["access"] = access_read(ACCESS_CONFIG_ANY)
        backend.service.shared_config = SharedConfigLocal()
        if args.build == "react-doc":
            dir_react_doc = str(react_doc_dir_get(config, "builder"))
            backend.builder = Builder(
                backend.builder.door, backend.transfer,
                react_doc_build_make(dir_react_doc, int(config[CONFIG_KEY]["builder"]["build_timeout_sec"])), "local", toolchain_read(dir_react_doc),
                package_own_find=lambda name: package_own_find(dir_react_doc, name),
            )

        def builder_loop():
            while True:
                try:
                    if backend.builder.take_one() is None:
                        time.sleep(BUILD_POLL_SEC)
                except Exception as error:  # the next build is still taken
                    print(f"the builder: {type(error).__name__}: {error}")
                    time.sleep(BUILD_POLL_SEC)

        threading.Thread(target=builder_loop, daemon=True).start()
        claims = claims_local_build()
        server_list = [
            local_server_make(backend.code.service, claims, args.port_code, [backend.code.bucket]),
            local_server_make(backend.vault.service, claims, args.port_vault, [backend.vault.bucket, backend.vault.bucket_transfer]),
            local_server_make(backend.service, claims, args.port, [backend.bucket, backend.bucket_site], route_extra=edge_route_build(backend)),
        ]
        for server in server_list[:2]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=server_list[2].serve_forever, daemon=True).start()
        if args.seed:
            seed(backend, dir_temp)
        print(f"the deployment service of this machine: {url_base_by_name['deploy']} (GET /status); its targets below {url_base_by_name['deploy']}{SITE_ROUTE}/")
        print(f"the vault service: {url_base_by_name['vault']}    the code service: {url_base_by_name['code']}")
        print(f"builds are made by {'react-doc build' if args.build == 'react-doc' else 'the sample build'}; in memory, gone when this stops")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print("\nstopped")
        finally:
            for server in server_list:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    main()
