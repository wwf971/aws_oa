# the deployment service on this machine, without aws: backend_local_make()
# puts the service (backend/deploy_service.py) on a table and two stores of
# objects in memory, with the two services it stands on beside it (the code
# service of /_doc_page_code and the vault service of /_doc_page_vault, each
# on its own stand-ins), an edge in memory and a builder. used by the local
# test (test.py) and by the local server (local_serve.py); it is also the
# proof that deploy_service.py needs nothing of aws.
#
#   on aws                                   here
#   the door between subsystems: the api     LocalPeer: request_peer() of the
#   function of a service invoked            service, in this process
#   the key value store of the edge          LocalEdge: a mapping
#   a signed url of s3                       LocalTransfer: the object of a
#                                            bucket in memory, or http
#   route 53, the certificate manager        LocalDomainHost: what was asked, kept
#
# the stand-ins of a table, a bucket and of how an action is started are
# those every service of the remote backend is run on:
# /aws_utils/remote_local_util.py.

import os
import sys
import urllib.request
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

import aws_utils  # noqa: E402
from config_gen import DIR_BACKEND, SUB_NAME_CODE, SUB_NAME_VAULT, service_config_build  # noqa: E402

from aws_utils.remote_local_util import (  # noqa: E402,F401
    HOST_LOCAL,
    OBJECT_ROUTE,
    USER_ID_LOCAL,
    LocalBucket,
    LocalDb,
    QueueRunner,
    ThreadRunner,
    backend_path_add,
    id_local_make,
    key_door_local_set,
    role_list_local_get,
    sub_module_load,
    user_local_build,
)
from aws_utils.remote_local_util import claims_local_build as _claims_local_build  # noqa: E402

DIR_CODE = DIR_SELF.parent / SUB_NAME_CODE
DIR_VAULT = DIR_SELF.parent / SUB_NAME_VAULT
# the two services this one stands on, each made by its own sub-project
code_local = sub_module_load(DIR_CODE, "code_store_local")
vault_local = sub_module_load(DIR_VAULT, "vault_store_local")
backend_path_add(DIR_BACKEND)
sys.path.insert(0, str(DIR_SELF / "builder"))

from builder_core import BuildFailure, Builder  # noqa: E402

ROLE_LOCAL = "doc-page-manage"
BUCKET_NAME_DATA = "deploy-data"
BUCKET_NAME_SITE = "deploy-site"
SECRET_LOCAL = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
MEMORY_URL = "memory://"
SITE_ROUTE = "/__site"


def claims_local_build(user_id=USER_ID_LOCAL, role_list=None, auth_time_sec=10 ** 9):
    """the claims of a token of the local user: in the role of the service unless said otherwise."""
    return _claims_local_build(user_id, [ROLE_LOCAL] if role_list is None else role_list, auth_time_sec)


class LocalPeer:
    """another service of the backend, asked at its door between subsystems, in this process."""

    def __init__(self, service):
        self.service = service
        self.is_reached = True

    def call(self, user_id, method, path, args):
        if not self.is_reached:
            raise ConnectionError("the service is switched off")
        return self.service.request_peer(user_id, method, path, args)[1]


class LocalEdge:
    """what the targets answer, kept in a mapping. url_base: where the edge
    is reached (local_serve.py: {its address}/__site)."""

    def __init__(self, url_base, secret=SECRET_LOCAL):
        self.url_base = url_base
        self.secret = secret.encode("ascii")
        self.entry_by_name = {}

    def put(self, name, text):
        self.entry_by_name[name] = text

    def delete(self, name):
        self.entry_by_name.pop(name, None)

    def get(self, name):
        return self.entry_by_name.get(name)

    def sync(self, entry_by_name):
        self.entry_by_name = dict(entry_by_name)


class LocalTransfer:
    """the bytes behind an address a service answered. bucket_list: the
    buckets in memory an address may name (memory://get/{key}: a test, where
    nothing is served); an address of a local server is read over http."""

    def __init__(self, bucket_list):
        self.bucket_list = bucket_list

    def get(self, url):
        if url.startswith(MEMORY_URL):
            for bucket in self.bucket_list:
                status, data = bucket.url_get_read(url)
                if status == 200:
                    return data
            raise FileNotFoundError(url)
        if url.startswith(OBJECT_ROUTE):
            # an address of a bucket that is served nowhere (a test): {OBJECT_ROUTE}{bucket name}/{key}?name=…
            name, _sep, key = url[len(OBJECT_ROUTE):].partition("?")[0].partition("/")
            for bucket in self.bucket_list:
                data = bucket.get(key) if bucket.name == name else None
                if data is not None:
                    return data
            raise FileNotFoundError(url)
        with urllib.request.urlopen(url) as response:
            return response.read()

    def get_file(self, url, path):
        with open(path, "wb") as f:
            f.write(self.get(url))

    def put_file(self, url, header_map, path):
        with open(path, "rb") as f:
            data = f.read()
        if url.startswith(MEMORY_URL):
            status_list = [bucket.url_put_send(url, header_map, data) for bucket in self.bucket_list if url[len(MEMORY_URL) + len("put/"):] in bucket.put_by_key]
            return status_list[0] if status_list else 404
        request = urllib.request.Request(url, data=data, method="PUT", headers=dict(header_map))
        try:
            with urllib.request.urlopen(request) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code


class LocalDomainHost:
    """who attaches domains, on a desk: nothing is attached anywhere, what
    was asked is kept (call_list), so a test and the portal walk every path.
    zone_name_list: the domains "the platform knows"."""

    def __init__(self, zone_name_list=()):
        self.zone_name_list = list(zone_name_list)
        self.call_list = []
        self.fail_text = ""

    def zone_find(self, name):
        return {"zoneRef": f"zone-{name}", "name": name} if name in self.zone_name_list else None

    def _call(self, *call, log=None):
        if self.fail_text:
            raise RuntimeError(self.fail_text)
        self.call_list.append(call)
        if log is not None:
            log(f"on this machine nothing is attached: {call[0]} {call[1]}")

    def domain_attach(self, name, zone_ref, name_list, log):
        self._call("domainAttach", name, tuple(sorted(name_list)), log=log)
        return f"cert-{name}"

    def domain_detach(self, name, zone_ref, name_list, log):
        self._call("domainDetach", name, tuple(sorted(name_list)), log=log)

    def endpoint_address_place(self, endpoint, host, zone_ref, cert_ref, log):
        self._call("addressPlace", host, endpoint["endpointId"], log=log)

    def endpoint_address_remove(self, endpoint, host, zone_ref, log):
        self._call("addressRemove", host, endpoint["endpointId"], log=log)


def sample_build(dir_workspace, dir_out, dir_package_list, log):
    """a build_fn that needs no node: a bundle that says what it was made of
    (the workspace file, the documents of every doc page). for the tests of
    the service, which are about everything around a build."""
    path_file = os.path.join(dir_workspace, ".doc-workspace", "workspace.yaml")
    if not os.path.isfile(path_file):
        raise BuildFailure("the source has no workspace file")
    with open(path_file, encoding="utf-8") as f:
        workspace_text = f.read()
    if "FAIL-THE-BUILD" in workspace_text:
        raise BuildFailure("the workspace asked the sample build to fail")
    dir_source = os.path.dirname(dir_workspace)
    doc_list = []
    for dir_path, _dir_name_list, file_name_list in os.walk(os.path.join(dir_source, "page")):
        doc_list += [os.path.relpath(os.path.join(dir_path, name), dir_source).replace(os.sep, "/") for name in file_name_list if name.endswith(".md")]
    os.makedirs(os.path.join(dir_out, "assets"))
    with open(os.path.join(dir_out, "index.html"), "w", encoding="utf-8") as f:
        f.write(
            "<!doctype html><meta charset=\"utf-8\"><title>sample build</title><script src=\"./assets/app.js\"></script>\n"
            "<h1>A sample build</h1><p>Made on this machine without the main project: it lists what it was made of.</p>\n<ul>\n"
            + "".join(f"<li>{path}</li>\n" for path in sorted(doc_list)) + "</ul>\n<pre>" + workspace_text.replace("<", "&lt;") + "</pre>\n"
        )
    with open(os.path.join(dir_out, "assets", "app.js"), "w", encoding="utf-8") as f:
        f.write(f"document.documentElement.dataset.packageDirCount = '{len(dir_package_list)}';\n")
    log(f"the sample build: {len(doc_list)} documents")


class BackendLocal:
    """the three services on this machine, and what stands between them."""


def backend_local_make(
    config, runner_make=QueueRunner, url_base_by_name=None, user_get=None, role_list_get=None, limit_patch=None,
    source_by_url=None, zone_name_list=(), endpoint_list=(), build_fn=None, is_domain_on=True, shared_config=None,
):
    """the deployment service over stand-ins, with the code service and the
    vault service beside it. runner_make: how the actions of each service are
    started (a runner each). url_base_by_name: { code, vault, deploy } where
    each is served, when it is (a test: nothing). returns a BackendLocal:
      .service .db .bucket .bucket_site .edge .runner .transfer .domain_host .builder
      .code   { service, db, bucket, runner }      .vault  { service, db, bucket, bucket_transfer, runner }"""
    from deploy_service import DeployService
    from id_util import id_generate

    url_base_by_name = url_base_by_name or {}
    user_get = user_get or (lambda claims: user_local_build(claims.get("userId") or USER_ID_LOCAL))
    role_list_get = role_list_get or role_list_local_get
    backend = BackendLocal()

    code_runner = runner_make()
    code_service, code_db, code_bucket = code_local.service_local_make(
        aws_utils.config_load(DIR_CODE), code_runner, source_by_url=source_by_url, url_base=url_base_by_name.get("code", ""),
        user_get=user_get, role_list_get=role_list_get, shared_config=shared_config,
    )
    backend.code = type("Code", (), {"service": code_service, "db": code_db, "bucket": code_bucket, "runner": code_runner})
    vault_runner = runner_make()
    vault_service, vault_db, vault_bucket, vault_bucket_transfer = vault_local.service_local_make(
        aws_utils.config_load(DIR_VAULT), vault_runner, url_base=url_base_by_name.get("vault", ""), user_get=user_get, role_list_get=role_list_get,
        shared_config=shared_config,
    )
    # a program pushes versions with a key of the local account (react-doc remote push)
    key_door_local_set(vault_service)
    backend.vault = type("Vault", (), {
        "service": vault_service, "db": vault_db, "bucket": vault_bucket, "bucket_transfer": vault_bucket_transfer, "runner": vault_runner,
    })

    service_config = service_config_build(config)
    service_config["limit"].update(limit_patch or {})
    url_base = url_base_by_name.get("deploy", "")
    backend.db = LocalDb()
    backend.bucket = LocalBucket(url_base, BUCKET_NAME_DATA)
    backend.bucket_site = LocalBucket(url_base, BUCKET_NAME_SITE)
    backend.edge = LocalEdge(f"{url_base}{SITE_ROUTE}" if url_base else "https://edge.local")
    backend.transfer = LocalTransfer([backend.bucket, code_bucket, vault_bucket, vault_bucket_transfer])
    backend.domain_host = LocalDomainHost(zone_name_list) if is_domain_on else None
    backend.peer_code = LocalPeer(code_service)
    backend.peer_vault = LocalPeer(vault_service)
    backend.runner = runner_make()
    backend.service = DeployService(
        backend.db, backend.bucket, backend.bucket_site, service_config,
        role_list_get=role_list_get, user_get=user_get, id_make=id_local_make, id_random_make=id_generate, runner=backend.runner,
        peer_code=backend.peer_code, peer_vault=backend.peer_vault, transfer=backend.transfer, edge=backend.edge,
        domain_host=backend.domain_host, endpoint_list=endpoint_list, shared_config=shared_config,
    )
    backend.runner.service = backend.service
    backend.builder = Builder(
        lambda user_id, method, path, args: backend.service.request_as(user_id, method, path, args)[1],
        backend.transfer, build_fn or sample_build, "local", {"name": "sample", "version": "0", "commit": ""},
    )
    return backend
