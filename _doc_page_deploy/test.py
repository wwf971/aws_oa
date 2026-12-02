# the test of the deployment service on this machine, without aws.
#
#   python3 test.py            the default item: local
#   python3 test.py local      the whole service (backend/deploy_service.py) over stand-ins
#                              (deploy_store_local.py), with the code service and the vault
#                              service beside it, each on its own stand-ins: a workspace of
#                              a vault and libraries of a sample repository put together by
#                              an environment and a deployment, built by a builder (a sample
#                              build: no node), placed at a target, seen by its audience
#                              through the edge, given an address
#   python3 test.py edge       the edge function of cloudfront (edge/edge-function.js) run in
#                              node on the same requests as backend/deploy_edge.py: both must
#                              decide the same (needs node)
#   python3 test.py build      one build made by the main project of react-doc itself
#                              (builder/builder_core.py: react-doc build), of a workspace the
#                              vault scaffolds: slow, needs node and the checkout the config
#                              names (builder.react_doc_dir)
#
# the deployed service is checked by check_deploy.py: over https, with a
# throwaway account of the user pool and real sessions.

import argparse
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import TestFail, check, check_count, step
from config_gen import DIR_EDGE, config_load, react_doc_dir_get
from deploy_store_local import (
    DIR_CODE,
    DIR_VAULT,
    ROLE_LOCAL,
    USER_ID_LOCAL,
    backend_local_make,
    claims_local_build,
    user_local_build,
)

import deploy_edge  # noqa: E402  backend/ (on the path since deploy_store_local)
from builder_core import Builder, package_own_find, react_doc_build_make, toolchain_read  # noqa: E402

USER_ID_OTHER = "local0000other00"
USER_ID_THIRD = "local0000third00"
URL_SAMPLE = "https://github.com/sample-owner/sample-repo"
CONTENT_TYPE_ZIP = "application/zip"
ZONE_NAME = "example.dev"
ENDPOINT_LIST = [
    {"endpointId": "site-vault", "kind": "site", "label": "Vault portal", "group": "portal", "url": "https://d111.cloudfront.net/", "ref": {}},
    {"endpointId": "api-vault", "kind": "api", "label": "Vault api", "group": "api", "url": "https://abc.execute-api.local/", "ref": {}},
]


def module_from_path(name, path):
    """a module of another sub-project under a name of its own (both the code
    service and the vault service have a test_sample.py)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


code_sample = module_from_path("code_test_sample", DIR_CODE / "test_sample.py")
vault_sample = module_from_path("vault_test_sample", DIR_VAULT / "test_sample.py")


class Client:
    """requests of one account, as a page sends them."""

    def __init__(self, service, claims):
        self.service = service
        self.claims = claims

    def call(self, method, path, args=None):
        args = args or {}
        _http_status, answer = self.service.request(
            method, path, args if method == "GET" else {}, args if method == "POST" else {}, self.claims, {}
        )
        if set(answer) - {"code", "message", "data"}:
            raise TestFail(f"an answer has another key than code, message, data: {sorted(answer)}")
        return answer

    def get(self, path, args=None):
        return self.call("GET", path, args)

    def post(self, path, args=None):
        return self.call("POST", path, args)

    def data(self, method, path, args=None):
        answer = self.call(method, path, args)
        if answer["code"] != 0:
            raise TestFail(f"{method} {path} answered {answer['code']}: {answer.get('message')}")
        return answer["data"]


class Env:
    """what the items of the test share: the three services, and something
    in the two this one stands on."""

    def __init__(self, dir_temp, build_fn=None):
        self.user_by_id = {
            USER_ID_LOCAL: user_local_build(),
            USER_ID_OTHER: user_local_build(USER_ID_OTHER, username="other", email="Other@Example.com"),
            USER_ID_THIRD: user_local_build(USER_ID_THIRD, username="third", email="third@example.com"),
        }
        dir_repo = os.path.join(dir_temp, "sample-repo")
        self.sha_list = code_sample.repo_sample_make(dir_repo)
        self.backend = backend_local_make(
            config_load(), user_get=lambda claims: dict(self.user_by_id[claims["userId"]]), source_by_url={URL_SAMPLE: dir_repo},
            zone_name_list=[ZONE_NAME], endpoint_list=ENDPOINT_LIST, build_fn=build_fn,
        )
        self.client = Client(self.backend.service, claims_local_build())
        self.code = Client(self.backend.code.service, claims_local_build())
        self.vault = Client(self.backend.vault.service, claims_local_build())

    def run(self, part):
        """the worker of one service: every action that waits, carried out."""
        row_list = part.runner.run_all()
        if any(row is None or row["status"] != "done" for row in row_list):
            raise TestFail(f"an action did not end as done: {[(row or {}).get('message') for row in row_list]}")
        return row_list

    def run_one(self):
        row_list = self.backend.runner.run_all()
        if len(row_list) != 1 or row_list[0] is None:
            raise TestFail(f"one action was expected to run, got {row_list}")
        return row_list[0]

    def vault_seed(self):
        """a vault with a doc page put in from a zip, a doc page the service
        scaffolds, and a workspace mounting both."""
        vault_id = self.vault.data("POST", "/vault/create", {"name": "Main vault"})["vault"]["vaultId"]
        page_id = self.vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Sample page", "scaffold": "empty"})["docPage"]["docPageId"]
        data = vault_sample.page_sample_zip()
        begun = self.vault.data("POST", "/upload/begin", {"size": len(data), "contentType": CONTENT_TYPE_ZIP})
        self.backend.vault.bucket_transfer.put_signed(f"{USER_ID_LOCAL}/upload/{begun['uploadId']}", data, CONTENT_TYPE_ZIP)
        self.vault.data("POST", "/file/import", {"vaultId": vault_id, "rootId": page_id, "uploadId": begun["uploadId"]})
        self.run(self.backend.vault)
        guide_id = self.vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]["docPageId"]
        workspace_id = self.vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Site"})["workspace"]["workspaceId"]
        self.vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [
            {"alias": "sample", "docPageId": page_id}, {"alias": "guide", "docPageId": guide_id},
        ]})
        self.vault_id, self.page_id, self.guide_id, self.workspace_id = vault_id, page_id, guide_id, workspace_id

    def code_seed(self):
        """the sample repository added, its latest commit taken out and
        parsed, and two libraries importing the parse, both exposed."""
        added = self.code.data("POST", "/repo/add", {"url": URL_SAMPLE})
        self.run(self.backend.code)
        action = self.code.data("POST", "/commit/extract", {"repoId": added["repo"]["repoId"]})["action"]
        self.run(self.backend.code)
        commit_id = self.code.data("GET", "/action/get", {"actionId": action["actionId"]})["action"]["result"]["commitId"]
        action = self.code.data("POST", "/parse/run", {"commitId": commit_id})["action"]
        self.run(self.backend.code)
        parse_id = self.code.data("GET", "/action/get", {"actionId": action["actionId"]})["action"]["result"]["parseId"]
        self.library_id_by_type = {}
        for library_type in ("package", "type", "comp-mdx"):
            library_id = self.code.data("POST", "/library/create", {"libraryType": library_type})["library"]["libraryId"]
            self.code.data("POST", "/library/import/set", {"libraryId": library_id, "importList": [{"parseId": parse_id}]})
            self.library_id_by_type[library_type] = library_id
        for library_type in ("package", "type"):
            self.code.data("POST", "/library/meta/set", {"libraryId": self.library_id_by_type[library_type], "isExposed": True})

    def resolve(self, uri, host="edge.local", cookie=None, query=""):
        edge = self.backend.edge
        return deploy_edge.request_resolve(edge.get, edge.secret, host, uri, query, cookie or {}, self.backend.service.time_ms_get() // 1000)

    def build_make(self, deployment_id):
        """one build of a deployment, through both hands: its source frozen
        by the worker, its bundle made by the builder."""
        build_id = self.client.data("POST", "/build/create", {"deploymentId": deployment_id})["build"]["buildId"]
        self.run_one()
        self.backend.builder.take_one()
        return self.client.data("GET", "/build/get", {"buildId": build_id})["build"]


# ------------------------------------------------------------------- local


def test_service(env):
    step("the service: its status, who is served")
    status = env.client.data("GET", "/status")
    check(status["service"] == "react-doc-deploy" and status["contractVersion"] == 1, "service react-doc-deploy, contractVersion 1")
    rule_user, rule_manage = {"role": "doc-page-user", "isMfaRequired": False}, {"role": ROLE_LOCAL, "isMfaRequired": True}
    check(status["access"] == {"use": [rule_user, rule_manage], "system": [rule_manage]}, "its access rules: who uses it, and who changes what every account shares")
    check([one["id"] for one in status["audienceList"]] == ["public", "account", "member", "owner"], "the four audiences")
    check(status["targetTypeList"] == [{"id": "static-site", "label": "Static site", "editAudienceList": ["none"]}, {"id": "product", "label": "Product", "editAudienceList": ["none"]}], "two target types: one deployment, or a product; edited by nobody")
    check(status["isDomainOn"] is True and status["gate"]["cookiePrefix"] == "rdg_", "domains are on here; the cookie prefix of the way in")
    check(set(status["limit"]) >= {"deploymentCountMax", "buildKeepMax", "bundleSizeMax", "actionOpenCountMax"}, "the limits")
    no_role = Client(env.backend.service, claims_local_build(role_list=[]))
    answer = no_role.get("/overview")
    check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired", "without the role: -8 roleRequired")
    env.user_by_id[USER_ID_LOCAL]["mfa_enabled_time"] = 0
    answer = env.client.get("/overview")
    check(answer["code"] == -8 and answer["data"]["reason"] == "mfaSetupRequired", "without an authenticator app: -8 mfaSetupRequired")
    env.user_by_id[USER_ID_LOCAL]["mfa_enabled_time"] = 1
    overview = env.client.data("GET", "/overview")
    check(all(overview[key] == [] for key in ("environmentList", "deploymentList", "buildList", "targetList", "releaseList", "productList", "domainList", "addressList")), "an account that holds nothing")
    check([one["endpointId"] for one in overview["endpointList"]] == ["site-vault", "api-vault"] and overview["workOpenCount"] == 0, "the endpoints of the backend are listed")
    check(env.client.get("/nothing")["code"] == -3 and env.client.get("/maintain/account/list")["code"] == -8, "no such route -3; a maintenance route at the page door -8")


def test_source(env):
    step("what the other two services hold")
    source = env.client.data("GET", "/source/list")
    check(source["vault"]["isReached"] and [one["name"] for one in source["vault"]["workspaceList"]] == ["Site"], "the workspaces of the vault service")
    workspace = source["vault"]["workspaceList"][0]
    check(workspace["vaultName"] == "Main vault" and [one["alias"] for one in workspace["mountList"]] == ["sample", "guide"], "each with its vault and its mounts")
    check(source["code"]["isReached"] and sorted(one["libraryType"] for one in source["code"]["libraryList"]) == ["package", "type"], "the exposed libraries of the code service only")
    env.backend.peer_vault.is_reached = False
    source = env.client.data("GET", "/source/list")
    check(source["vault"]["isReached"] is False and source["vault"]["workspaceList"] == [] and source["code"]["isReached"], "a service that is not reached says so, and the other is answered")
    answer = env.client.post("/deployment/create", {"vaultId": env.vault_id, "workspaceId": env.workspace_id})
    check(answer["code"] == -2 and answer["data"] == {"reason": "notReached", "service": "vault"}, "what needs it: -2 notReached")
    env.backend.peer_vault.is_reached = True
    check(env.backend.vault.service.request_peer(USER_ID_LOCAL, "GET", "/maintain/account/list", {})[1]["code"] == -8, "the door between subsystems answers no maintenance route")
    check(env.backend.vault.service.request_peer(USER_ID_LOCAL, "GET", "/overview", {})[1]["code"] == 0, "and the routes of the account")


def test_environment(env):
    step("environments")
    environment = env.client.data("POST", "/environment/create")["environment"]
    check(environment["name"] == "Environment" and environment["libraryList"] == [] and environment["revision"] == 0, "made at once, with no library")
    environment_id = environment["environmentId"]
    env.environment_id = environment_id
    library_list = [{"libraryId": env.library_id_by_type["package"]}, {"libraryId": env.library_id_by_type["type"]}]
    environment = env.client.data("POST", "/environment/library/set", {"environmentId": environment_id, "libraryList": library_list})["environment"]
    check(environment["revision"] == 1 and [one["libraryType"] for one in environment["libraryList"]] == ["package", "type"], "its libraries are chosen: revision 1")
    check(all(one["revision"] == 1 and one["libraryName"] and one["entryCount"] > 0 for one in environment["libraryList"]), "each at the revision it has now, with its name")
    answer = env.client.post("/environment/library/set", {"environmentId": environment_id, "libraryList": [{"libraryId": env.library_id_by_type["comp-mdx"]}]})
    check(answer["code"] == -3, "a library that is not exposed: -3")
    answer = env.client.post("/environment/library/set", {"environmentId": environment_id, "libraryList": library_list + library_list[:1]})
    check(answer["code"] == -1, "two libraries of one type: -1")
    answer = env.client.post("/environment/library/set", {"environmentId": environment_id, "libraryList": [], "revisionBase": 0})
    check(answer["code"] == -2 and answer["data"]["reason"] == "changed", "a revisionBase that no longer holds: -2 changed")
    env.client.data("POST", "/environment/meta/set", {"environmentId": environment_id, "name": "Sample kit", "note": "the sample repository"})
    check(env.client.data("GET", "/environment/get", {"environmentId": environment_id})["environment"]["name"] == "Sample kit", "renamed")
    empty = env.client.data("POST", "/environment/create", {"name": "Bare"})["environment"]
    check(env.client.post("/environment/delete", {"environmentId": empty["environmentId"]})["code"] == 0, "one nothing names is removed")


def test_deployment(env):
    step("a deployment: a workspace under an environment")
    answer = env.client.post("/deployment/create", {"vaultId": env.vault_id, "workspaceId": env.guide_id})
    check(answer["code"] == -3, "a workspace the vault service does not know: -3")
    deployment = env.client.data("POST", "/deployment/create", {"vaultId": env.vault_id, "workspaceId": env.workspace_id, "environmentId": env.environment_id})["deployment"]
    env.deployment_id = deployment["deploymentId"]
    check(deployment["name"] == "Site" and deployment["source"]["workspaceName"] == "Site" and deployment["environmentName"] == "Sample kit", "named after its workspace, under the environment")
    check(deployment["access"]["view"] == {"audience": "owner", "memberList": [], "roleList": []} and deployment["access"]["edit"] == {"audience": "none"}, "seen by its owner only, edited by nobody")
    check(len(deployment["access"]["viewHistory"]) == 1 and deployment["portal"]["mode"] == "all" and deployment["buildLatest"] is None, "its history begins; every portal; nothing built")
    answer = env.client.post("/environment/delete", {"environmentId": env.environment_id})
    check(answer["code"] == -2 and answer["data"] == {"reason": "held", "deploymentIdList": [env.deployment_id]}, "its environment is held by it")

    step("the check: what the workspace needs, what the environment provides")
    check_answer = env.client.data("GET", "/deployment/check", {"deploymentId": env.deployment_id})["check"]
    check(check_answer["isBuildable"] and [one["alias"] for one in check_answer["source"]["mountList"]] == ["sample", "guide"], "buildable; its doc pages")
    need_by_name = {one["name"]: one for one in check_answer["needList"]}
    check(need_by_name["cloud-dev-vis"]["state"] == "missing" and need_by_name["cloud-dev-vis"]["byList"] == ["sample"], "a package no library declares: missing, with who needs it")
    check(need_by_name["example.list"]["state"] == "found" and need_by_name["example.list"]["kind"] == "type", "a type a library declares: found")
    check(any(one["kind"] == "needMissing" for one in check_answer["problemList"]), "what is missing is a problem, and does not stop a build")
    portal_id_list = [one["portalId"] for one in check_answer["portalList"]]
    check(portal_id_list[:2] == ["docPage:sample/doc", "docPage:guide/doc"], "the documents of every doc page are portals")
    portal_object = next(one for one in check_answer["portalList"] if one["kind"] == "object")
    check(portal_object["portalId"] == f"frontend:{vault_sample.OBJECT_ID}/desk" and portal_object["typeId"] == "example.list", "and the portal the type of an object declares, found along what the type is below")
    check(all(one["isShown"] for one in check_answer["portalList"]), "every one is shown")
    env.portal_object_id = portal_object["portalId"]
    library = check_answer["environment"]["libraryList"][0]
    check(library["isFound"] and library["revisionLatest"] == library["revision"], "the libraries are found, at their latest revision")


def test_build(env):
    step("a build: frozen by the service, made by a builder")
    answer = env.client.post("/release/create", {"deploymentId": env.deployment_id, "targetId": "none0"})
    check(answer["code"] == -3, "a release at no target: -3")
    created = env.client.data("POST", "/build/create", {"deploymentId": env.deployment_id})
    build_id = created["build"]["buildId"]
    check(created["build"]["status"] == "sourcing" and created["action"]["kind"] == "buildSource" and created["action"]["target"] == {"kind": "build", "id": build_id}, "begun: sourcing, by an action")
    check(env.backend.builder.take_one() is None, "a builder finds nothing yet")
    env.run_one()
    build = env.client.data("GET", "/build/get", {"buildId": build_id})["build"]
    check(build["status"] == "queued" and [one["status"] for one in build["statusHistory"]] == ["sourcing", "queued"], "its source is frozen: queued, its history kept")
    check(build["source"]["revision"] >= 0 and [(one["alias"], one["isMain"]) for one in build["source"]["mountList"]] == [("sample", True), ("guide", False)], "it remembers the revisions of what it read")
    check(build["source"]["fileCount"] > 20 and build["environment"]["revision"] == 1 and len(build["environment"]["libraryList"]) == 2, "and what its environment was")
    check(any("cloud-dev-vis" in one for one in build["noteList"]), "what is missing is a note of the build")
    overview = env.client.data("GET", "/overview")
    check(overview["workOpenCount"] == 1 and overview["actionOpenCount"] == 0, "the overview counts it as work of a builder, not as an action")

    step("the source: one zip, as a desk has a workspace")
    key_source = f"{USER_ID_LOCAL}/build/{build_id}/source.zip"
    path_zip = os.path.join(env.dir_temp, "source.zip")
    env.backend.bucket.file_get(key_source, path_zip)
    with zipfile.ZipFile(path_zip) as zip_file:
        name_list = zip_file.namelist()
        workspace_text = zip_file.read("workspace/.doc-workspace/workspace.yaml").decode("utf-8")
    check("page/sample/index.md" in name_list and "page/guide/.doc-page/entry.yaml" in name_list and "page/sample/guide/名前.md" in name_list, "every doc page under its alias, its paths kept")
    check("alias: sample" in workspace_text and "dir: ../../page/sample" in workspace_text and "dir: ../../page/guide" in workspace_text, "the workspace file names the doc pages by their folders, the main one first")
    check("title: Site" in workspace_text and "PortalHiddenList" not in workspace_text, "and keeps what it said; no portal is hidden")

    step("a builder takes it")
    built = env.backend.builder.take_one()
    check(built["status"] == "built" and built["builder"] == {"name": "local", "toolchain": {"name": "sample", "version": "0", "commit": ""}}, "built, by the builder that took it")
    check(built["result"]["fileCount"] == 2 and built["result"]["zipSize"] > 0, "its bundle: two files")
    check(any("names the main project at commit" in one for one in built["noteList"]), "a main project of another commit than the library names is a note")
    check(env.backend.builder.take_one() is None, "nothing waits any more")
    item_list = env.client.data("GET", "/build/file/list", {"buildId": build_id})["itemList"]
    check([(one["name"], one["kind"]) for one in item_list] == [("assets", "dir"), ("index.html", "file")], "the files of the bundle, a folder at a time")
    for part in ("bundle", "source", "log"):
        check(env.client.data("POST", "/build/url", {"buildId": build_id, "part": part})["size"] > 0, f"its {part} is downloaded")
    deployment = env.client.data("GET", "/deployment/get", {"deploymentId": env.deployment_id})
    check(deployment["deployment"]["buildReady"]["buildId"] == build_id and len(deployment["buildList"]) == 1, "the deployment says its latest build that was built")
    env.build_id = build_id

    step("a build that fails, one canceled, a builder that is gone")
    env.vault.data("POST", "/file/change", {"vaultId": env.vault_id, "rootId": env.workspace_id, "changeList": [
        {"op": "write", "path": ".doc-workspace/workspace.yaml", "text": "title: FAIL-THE-BUILD\n"},
    ]})
    failed = env.build_make(env.deployment_id)
    check(failed["status"] == "failed" and "asked the sample build to fail" in failed["message"], "a build the builder cannot make: failed, with why")
    check(env.client.data("POST", "/build/url", {"buildId": failed["buildId"], "part": "log"})["size"] > 0, "its log is kept")
    env.vault.data("POST", "/file/change", {"vaultId": env.vault_id, "rootId": env.workspace_id, "changeList": [
        {"op": "write", "path": ".doc-workspace/workspace.yaml", "text": "title: Sample workspace\n"},
    ]})
    queued_id = env.client.data("POST", "/build/create", {"deploymentId": env.deployment_id})["build"]["buildId"]
    env.run_one()
    canceled = env.client.data("POST", "/build/cancel", {"buildId": queued_id})["build"]
    check(canceled["status"] == "canceled" and env.backend.builder.take_one() is None, "a queued build canceled is no work of a builder")
    taken_id = env.client.data("POST", "/build/create", {"deploymentId": env.deployment_id})["build"]["buildId"]
    env.run_one()
    order = env.backend.service.request_as("", "POST", "/maintain/build/take", {"builder": {"name": "slow"}})[1]["data"]["order"]
    check(order["buildId"] == taken_id and order["workspaceDir"] == "workspace" and order["pageDirByAlias"] == {"sample": "page/sample", "guide": "page/guide"}, "an order says where the workspace and each doc page lie")
    check(order["expect"]["mainProject"]["name"] == "@sample/react-doc" and [one["name"] for one in order["packageList"]] == ["sample-kit"], "what the environment expects, and its packages")
    check(order["packageList"][0]["url"] != "" and order["packageList"][0]["path"] == "package/sample-kit", "each package with the zip of its commit and its folder in it")
    env.backend.service.time_ms_get = lambda: __import__("time").time() * 1000 + 3600 * 1000
    stale = env.client.data("GET", "/build/get", {"buildId": taken_id})["build"]
    check(stale["status"] == "failed" and "builder is gone" in stale["message"], "a build no builder ends in time is failed")
    answer = env.backend.service.request_as(USER_ID_LOCAL, "POST", "/maintain/build/done", {"buildId": taken_id, "takeId": order["takeId"], "isOk": True})[1]
    check(answer["code"] == -2, "and the builder that comes back is told it is no longer its own")
    env.backend.service.time_ms_get = lambda: int(__import__("time").time() * 1000)


def test_release(env):
    step("a target, a release")
    target = env.client.data("POST", "/target/create")["target"]
    env.target_id, env.key = target["targetId"], target["key"]
    check(target["name"] == "Site" and target["release"] is None and target["url"] == f"https://edge.local/{env.key}/" and len(env.key) == 12, "a target made at once, empty, with an address of its own")
    check(env.resolve(f"/{env.key}/") == {"kind": "none", "status": 404}, "it answers 404")
    check(env.client.get("/gate/info", {"key": env.key})["code"] == -3, "and the way in knows nothing there")
    created = env.client.data("POST", "/release/create", {"deploymentId": env.deployment_id, "targetId": env.target_id})
    check(created["release"]["status"] == "placing" and created["release"]["buildId"] == env.build_id and created["action"]["kind"] == "releasePlace", "the latest build that was built is placed, by an action")
    answer = env.client.post("/release/create", {"deploymentId": env.deployment_id, "targetId": env.target_id})
    check(answer["code"] == -2 and answer["data"]["reason"] == "busy", "the target does one thing at a time: -2 busy")
    action = env.run_one()
    check(action["status"] == "done" and action["result"]["fileCount"] == 2, "placed")
    release_id = created["release"]["releaseId"]
    prefix = f"{USER_ID_LOCAL}/target/{env.target_id}/release/{release_id}"
    check(env.backend.bucket_site.key_list() == [f"{prefix}/assets/app.js", f"{prefix}/index.html"], "its files in the site store: the user id, the target, the release")
    check(env.backend.bucket_site.object_by_key[f"{prefix}/index.html"]["contentType"] == "text/html; charset=utf-8", "each with its type")
    target = env.client.data("GET", "/target/get", {"targetId": env.target_id})
    check(target["target"]["release"]["releaseId"] == release_id and target["target"]["view"] == {"audience": "owner"} and target["releaseList"][0]["status"] == "live", "the target shows it; it is seen as its deployment says")
    deployment = env.client.data("GET", "/deployment/get", {"deploymentId": env.deployment_id})["deployment"]
    check([one["targetId"] for one in deployment["placeList"]] == [env.target_id] and deployment["placeList"][0]["url"] == target["target"]["url"], "the deployment says where it is placed")
    env.release_id, env.prefix = release_id, prefix


def test_gate(env):
    step("who sees it: the way in")
    check(env.resolve(f"/{env.key}/") == {"kind": "redirect", "status": 302, "location": f"/{env.key}/__gate/?key={env.key}&to="}, "seen by its owner only: a visitor is sent to the way in")
    check(env.resolve(f"/{env.key}/__gate/") == {"kind": "object", "key": "_system/gate/index.html"}, "the way in is always answered")
    info = env.client.data("GET", "/gate/info", {"key": env.key})
    check(info == {"key": env.key, "name": "Site", "audience": "owner", "auth": {"kind": "none"}, "product": None, "gate": None, "gateList": []}, "it says what is there, and for whom")
    other = Client(env.backend.service, claims_local_build(USER_ID_OTHER, role_list=[]))
    answer = other.post("/gate/enter", {"key": env.key})
    check(answer["code"] == -8 and answer["data"] == {"reason": "notInAudience", "audience": "owner"}, "another account: -8 notInAudience (and no role was asked of it)")
    entered = env.client.data("POST", "/gate/enter", {"key": env.key})
    check(entered["cookieName"] == f"rdg_{env.key}" and entered["maxAgeSec"] == 43200, "the owner is given a token, to keep as a cookie of the target")
    cookie = {entered["cookieName"]: entered["token"]}
    check(env.resolve(f"/{env.key}/", cookie=cookie) == {"kind": "object", "key": f"{env.prefix}/index.html"}, "with it the target answers its files")
    check(env.resolve(f"/{env.key}/assets/app.js", cookie=cookie)["key"] == f"{env.prefix}/assets/app.js", "every one of them")

    step("the audience is changed: at once, at the target")
    deployment = env.client.data("POST", "/deployment/access/set", {"deploymentId": env.deployment_id, "view": {"audience": "member", "memberList": [" Other@example.com "], "roleList": ["editor"]}})["deployment"]
    check(deployment["access"]["view"] == {"audience": "member", "memberList": ["other@example.com"], "roleList": ["editor"]}, "seen by the people listed")
    check([one["audience"] for one in deployment["access"]["viewHistory"]] == ["owner", "member"], "the change is kept in its history")
    check(env.resolve(f"/{env.key}/", cookie=cookie)["kind"] == "redirect", "a cookie given before the change no longer holds")
    check(other.post("/gate/enter", {"key": env.key})["code"] == 0, "a member by its email is let in")
    third = Client(env.backend.service, claims_local_build(USER_ID_THIRD, role_list=[]))
    check(third.post("/gate/enter", {"key": env.key})["code"] == -8, "an account that is not listed is not")
    third_editor = Client(env.backend.service, claims_local_build(USER_ID_THIRD, role_list=["editor"]))
    check(third_editor.post("/gate/enter", {"key": env.key})["code"] == 0, "one holding a listed role is")
    env.client.data("POST", "/deployment/access/set", {"deploymentId": env.deployment_id, "view": {"audience": "account"}})
    check(third.post("/gate/enter", {"key": env.key})["code"] == 0, "seen by anybody signed in: any account is let in")
    env.user_by_id[USER_ID_THIRD]["status"] = "disabled"
    check(third.post("/gate/enter", {"key": env.key})["code"] == -8, "but not a disabled one")
    env.user_by_id[USER_ID_THIRD]["status"] = "active"
    env.client.data("POST", "/deployment/access/set", {"deploymentId": env.deployment_id, "view": {"audience": "public"}})
    check(env.resolve(f"/{env.key}/") == {"kind": "object", "key": f"{env.prefix}/index.html"}, "public: anybody is answered, without the way in")
    check(env.resolve(f"/{env.key}") == {"kind": "redirect", "status": 301, "location": f"/{env.key}/"}, "the address without its slash is sent to the one with it")
    check(env.client.data("GET", "/target/get", {"targetId": env.target_id})["target"]["view"] == {"audience": "public"}, "the target says who sees it now")
    answer = env.client.post("/deployment/access/set", {"deploymentId": env.deployment_id, "view": {"audience": "everyone"}})
    check(answer["code"] == -1, "an audience there is not: -1")


def test_portal(env):
    step("which portals a build shows")
    portal = {"mode": "listed", "shownList": ["docPage:sample/doc", env.portal_object_id], "defaultId": env.portal_object_id, "isSwitcherOn": False}
    deployment = env.client.data("POST", "/deployment/portal/set", {"deploymentId": env.deployment_id, "portal": portal})["deployment"]
    check(deployment["portal"] == portal, "only the ones chosen, one of them at the address")
    check_answer = env.client.data("GET", "/deployment/check", {"deploymentId": env.deployment_id})["check"]
    shown = {one["portalId"]: (one["isShown"], one["isDefault"]) for one in check_answer["portalList"]}
    check(shown["docPage:guide/doc"] == (False, False) and shown[env.portal_object_id] == (True, True), "the check says which are shown")
    build = env.build_make(env.deployment_id)
    check(build["status"] == "built" and build["param"]["portal"] == {"hiddenList": ["docPage:guide/doc"], "defaultId": env.portal_object_id, "isSwitcherOn": False}, "the next build takes it as its param")
    path_zip = os.path.join(env.dir_temp, "source-2.zip")
    env.backend.bucket.file_get(f"{USER_ID_LOCAL}/build/{build['buildId']}/source.zip", path_zip)
    with zipfile.ZipFile(path_zip) as zip_file:
        workspace_text = zip_file.read("workspace/.doc-workspace/workspace.yaml").decode("utf-8")
    check("PortalHiddenList:\n  - docPage:guide/doc" in workspace_text and f"PortalDefault: {env.portal_object_id}" in workspace_text and "PortalSwitcherIsOn: false" in workspace_text, "written into the config of the workspace file of its source")
    check(env.vault.data("GET", "/file/get", {"vaultId": env.vault_id, "rootId": env.workspace_id, "path": ".doc-workspace/workspace.yaml"})["file"]["text"] == "title: Sample workspace\n", "the workspace in the vault is as it was")
    env.build_id_2 = build["buildId"]

    step("the next release, the way back, a withdrawal")
    created = env.client.data("POST", "/release/create", {"deploymentId": env.deployment_id, "targetId": env.target_id})
    env.run_one()
    prefix_2 = f"{USER_ID_LOCAL}/target/{env.target_id}/release/{created['release']['releaseId']}"
    check(env.resolve(f"/{env.key}/")["key"] == f"{prefix_2}/index.html", "the target turned to the new release")
    check(all(key.startswith(prefix_2) for key in env.backend.bucket_site.key_list()), "what it showed before is removed from the site store")
    release_list = env.client.data("GET", "/release/list", {"targetId": env.target_id})["releaseList"]
    check([one["status"] for one in release_list] == ["live", "replaced"], "and is replaced")
    answer = env.client.post("/build/delete", {"buildId": env.build_id_2})
    check(answer["code"] == -2 and answer["data"] == {"reason": "held", "targetIdList": [env.target_id]}, "a build a target shows is held")
    answer = env.client.post("/deployment/delete", {"deploymentId": env.deployment_id})
    check(answer["code"] == -2 and answer["data"]["reason"] == "held", "and so is its deployment")
    env.client.data("POST", "/release/create", {"deploymentId": env.deployment_id, "targetId": env.target_id, "buildId": env.build_id})
    env.run_one()
    check(env.client.data("GET", "/target/get", {"targetId": env.target_id})["target"]["release"]["buildId"] == env.build_id, "an older build placed again: the way back")
    withdrawn = env.client.data("POST", "/release/withdraw", {"targetId": env.target_id})
    check(withdrawn["target"]["release"] is None and env.resolve(f"/{env.key}/") == {"kind": "none", "status": 404}, "withdrawn: the target answers nothing at once")
    env.run_one()
    check(env.backend.bucket_site.key_list() == [], "and its files are removed by an action")
    check(env.client.post("/release/withdraw", {"targetId": env.target_id})["code"] == -3, "a target that shows nothing: -3")
    env.client.data("POST", "/release/create", {"deploymentId": env.deployment_id, "targetId": env.target_id})
    env.run_one()


def test_template(env):
    step("an instance of a template: built under the environment the owner of the template offers")
    made = env.vault.data("POST", "/template/create", {"vaultId": env.vault_id, "rootId": env.workspace_id, "name": "Site kit"})
    env.run(env.backend.vault)
    template_id = made["template"]["templateId"]
    source = env.client.data("GET", "/source/list")
    check(source["vault"]["templateList"] == [{"templateId": template_id, "name": "Site kit", "kind": "workspace", "version": 1}], "the templates the account holds at the vault service are listed with what a deployment is made of")
    offer = {"environmentId": env.environment_id, "templateList": [{"templateId": template_id}]}
    answer = env.client.post("/environment/offer/set", offer)
    library_id_list = [env.library_id_by_type["package"], env.library_id_by_type["type"]]
    check(answer["code"] == -2 and answer["data"] == {"reason": "notShared", "libraryIdList": library_id_list}, "an environment is offered to other accounts with shared libraries only: -2 notShared")
    for library_id in library_id_list:
        env.code.data("POST", "/library/meta/set", {"libraryId": library_id, "isShared": True})
    user = Client(env.backend.service, claims_local_build(USER_ID_OTHER, ["doc-page-user"]))
    answer = user.post("/environment/offer/set", {"environmentId": user.data("POST", "/environment/create")["environment"]["environmentId"], "templateList": [{"templateId": template_id}]})
    check(answer["code"] == -8 and answer["data"]["level"] == "system", "offering one changes what other accounts are built with: the level system (-8)")
    user.data("POST", "/environment/delete", {"environmentId": user.data("GET", "/overview")["environmentList"][0]["environmentId"]})
    check(env.client.post("/environment/offer/set", {"environmentId": env.environment_id, "templateList": [{"templateId": "nosuchtemplate0"}]})["code"] == -3, "a template the account does not hold: -3")
    environment = env.client.data("POST", "/environment/offer/set", offer)["environment"]
    check(environment["offer"]["templateList"] == [{"templateId": template_id, "name": "Site kit", "kind": "workspace"}], "the environment says the templates it is offered to the instances of")
    check(env.backend.db.get("s#offer", template_id) == {"pk": "s#offer", "sk": template_id, "templateId": template_id, "ownerId": USER_ID_LOCAL, "environmentId": env.environment_id}, "the offer is a pointer in the partition that is no account's: the environment stays its owner's")
    second = env.client.data("POST", "/environment/create", {"name": "Second"})["environment"]
    env.client.data("POST", "/environment/offer/set", {"environmentId": second["environmentId"], "templateList": [{"templateId": template_id}]})
    check(env.client.data("GET", "/environment/get", {"environmentId": env.environment_id})["environment"]["offer"]["templateList"] == [], "a template is offered one environment: naming it at another takes it from the first")
    env.client.data("POST", "/environment/offer/set", offer)
    check(env.client.post("/environment/delete", {"environmentId": second["environmentId"]})["code"] == 0 and env.backend.db.get("s#offer", template_id)["environmentId"] == env.environment_id, "and back")
    answer = env.client.post("/environment/library/set", {"environmentId": env.environment_id, "libraryList": [{"libraryId": env.library_id_by_type["comp-mdx"]}]})
    check(answer["code"] == -3, "its libraries are still chosen among the exposed ones")

    step("the instance, in another account: a deployment under an environment it does not hold")
    env.vault.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "account"}})
    vault_user = Client(env.backend.vault.service, claims_local_build(USER_ID_OTHER, ["doc-page-user"]))
    made = vault_user.data("POST", "/template/instantiate", {"templateId": template_id, "name": "My site"})
    env.run(env.backend.vault)
    instance_id, vault_user_id = made["instance"]["instanceId"], made["instance"]["vaultId"]
    deployment = user.data("POST", "/deployment/create", {"vaultId": vault_user_id, "workspaceId": instance_id})["deployment"]
    deployment_id = deployment["deploymentId"]
    check(deployment["environmentId"] == env.environment_id and deployment["environmentName"] == "Sample kit", "a deployment of an instance is under the offered environment, unasked")
    check(deployment["environmentOwner"]["userId"] == USER_ID_LOCAL and deployment["source"]["templateId"] == template_id and deployment["source"]["templateName"] == "Site kit", "it says whose environment it is, and the template its workspace was made of")
    check(user.data("GET", "/overview")["environmentList"] == [], "the account holds no environment: none was made for it")
    listed = next(one for one in user.data("GET", "/source/list")["vault"]["workspaceList"] if one["workspaceId"] == instance_id)
    check(
        listed["template"] == {"templateId": template_id, "templateName": "Site kit", "environmentOffered": {"environmentId": env.environment_id, "name": "Sample kit", "ownerId": USER_ID_LOCAL, "ownerName": "Local user"}},
        "what a deployment is made of says, of a workspace made of a template, the environment offered to it",
    )
    checked = user.data("GET", "/deployment/check", {"deploymentId": deployment_id})["check"]
    check(checked["environment"]["ownerId"] == USER_ID_LOCAL and [one["isFound"] for one in checked["environment"]["libraryList"]] == [True, True], "the check reads the libraries of the owner, for this account")
    check(next(one for one in checked["needList"] if one["kind"] == "type")["state"] == "found", "what its doc pages need is found in them")
    build_id = user.data("POST", "/build/create", {"deploymentId": deployment_id})["build"]["buildId"]
    env.run_one()
    env.backend.builder.take_one()
    build = user.data("GET", "/build/get", {"buildId": build_id})["build"]
    check(build["status"] == "built" and build["environment"]["ownerId"] == USER_ID_LOCAL and build["environment"]["name"] == "Sample kit", f"a build of it is made, and remembers whose environment it took ({build['message']})")
    with zipfile.ZipFile(io.BytesIO(env.backend.bucket.get(f"{USER_ID_OTHER}/build/{build_id}/bundle.zip"))) as zip_file:
        check("packageDirCount = '1'" in zip_file.read("assets/app.js").decode("utf-8"), "the builder was handed the package of the owner's library: its commit was fetched for this account")

    step("what is taken back: a library no longer shared, an offer withdrawn")
    env.code.data("POST", "/library/meta/set", {"libraryId": env.library_id_by_type["package"], "isShared": False})
    checked = user.data("GET", "/deployment/check", {"deploymentId": deployment_id})["check"]
    check([one["isFound"] for one in checked["environment"]["libraryList"]] == [False, True] and any(one["kind"] == "libraryGone" for one in checked["problemList"]), "a library its owner no longer shares is not found by the other account: said, and the rest goes on")
    checked = env.client.data("GET", "/deployment/check", {"deploymentId": env.deployment_id})["check"]
    check(all(one["isFound"] for one in checked["environment"]["libraryList"]), "its owner still builds with it")
    env.code.data("POST", "/library/meta/set", {"libraryId": env.library_id_by_type["package"], "isShared": True})
    env.client.data("POST", "/environment/offer/set", {"environmentId": env.environment_id, "templateList": []})
    check(env.backend.db.get("s#offer", template_id) is None, "an offer withdrawn leaves no pointer")
    checked = user.data("GET", "/deployment/check", {"deploymentId": deployment_id})["check"]
    check(checked["environment"]["environmentId"] == "" and any(one["kind"] == "environmentGone" and "no longer offered" in one["message"] for one in checked["problemList"]), "the deployment then finds no environment: said, and the builder decides")
    check(user.post("/deployment/environment/set", {"deploymentId": deployment_id, "isOffered": True})["code"] == -3, "nor is it set again: -3")
    env.client.data("POST", "/environment/offer/set", offer)
    own = user.data("POST", "/environment/create", {"name": "My own"})["environment"]
    changed = user.data("POST", "/deployment/environment/set", {"deploymentId": deployment_id, "environmentId": own["environmentId"]})["deployment"]
    check(changed["environmentOwner"] is None and changed["environmentName"] == "My own", "a deployment of an instance may be put under an environment of its own account")
    changed = user.data("POST", "/deployment/environment/set", {"deploymentId": deployment_id, "isOffered": True})["deployment"]
    check(changed["environmentOwner"]["userId"] == USER_ID_LOCAL and changed["environmentId"] == env.environment_id, "and back under the offered one")
    plain_id = vault_user.data("POST", "/workspace/create", {"vaultId": vault_user_id, "name": "Plain"})["workspace"]["workspaceId"]
    plain = user.data("POST", "/deployment/create", {"vaultId": vault_user_id, "workspaceId": plain_id})["deployment"]
    check(plain["environmentOwner"] is None and plain["environmentId"] == own["environmentId"], "a workspace made of no template is under an environment of its account, as ever")
    check(user.post("/deployment/environment/set", {"deploymentId": plain["deploymentId"], "isOffered": True})["code"] == -3, "nothing is offered to it: -3")
    check(user.post("/deployment/environment/set", {"deploymentId": plain["deploymentId"], "environmentId": env.environment_id})["code"] == -3, "and an environment of another account is not named by its id: -3")

    # what this item made is removed again: the items after it count what is left
    for one in (plain["deploymentId"], deployment_id):
        user.data("POST", "/deployment/delete", {"deploymentId": one})
    user.data("POST", "/environment/delete", {"environmentId": own["environmentId"]})
    user.data("POST", "/action/clear")
    env.client.data("POST", "/environment/offer/set", {"environmentId": env.environment_id, "templateList": []})
    env.backend.vault.service.request_as(USER_ID_OTHER, "POST", "/maintain/account/remove", {})
    env.vault.data("POST", "/template/delete", {"templateId": template_id})
    for library_id in library_id_list:
        env.code.data("POST", "/library/meta/set", {"libraryId": library_id, "isShared": False})
    check(env.backend.db.query(f"u#{USER_ID_OTHER}", "") == [] and env.backend.db.query("s#offer", "") == [], "removed: the other account holds nothing, no offer is left")


def test_address(env):
    step("domains and addresses")
    answer = env.client.post("/address/create", {"host": f"docs.{ZONE_NAME}", "endpoint": {"kind": "target", "targetId": env.target_id}})
    check(answer["code"] == -3, "no attached domain is above the host: -3")
    check(env.client.post("/domain/attach", {"name": "unknown.dev"})["code"] == -3, "a domain the platform does not know: -3")
    rule_system_list = env.backend.service.config["access"]["system"]
    env.backend.service.config["access"]["system"] = [{"role": "account-admin", "isMfaRequired": False}]
    answer = env.client.post("/domain/attach", {"name": ZONE_NAME})
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "roleRequired", "role": "account-admin", "roleList": ["account-admin"], "level": "system"},
        "attaching a domain asks for a role of the level system",
    )
    check(env.client.data("GET", "/account")["account"]["isSystemServed"] is False, "and the account says that this session is not served there")
    env.backend.service.config["access"]["system"] = rule_system_list
    check(env.client.data("GET", "/account")["account"]["isSystemServed"] is True, "with the role of the level it is")
    attached = env.client.data("POST", "/domain/attach", {"name": ZONE_NAME})
    check(attached["domain"]["status"] == "attaching" and attached["action"]["kind"] == "domainAttach", "attached by an action")
    env.run_one()
    overview = env.client.data("GET", "/overview")
    domain = overview["domainList"][0]
    check(domain["status"] == "ready" and [one["status"] for one in domain["statusHistory"]] == ["attaching", "ready"], "ready, its history kept")
    check(env.backend.domain_host.call_list[-1] == ("domainAttach", ZONE_NAME, (ZONE_NAME,)), "the platform was asked once, for the domains attached")
    address = env.client.data("POST", "/address/create", {"host": f"Docs.{ZONE_NAME}", "endpoint": {"kind": "target", "targetId": env.target_id}})["address"]
    check(address["host"] == f"docs.{ZONE_NAME}" and address["status"] == "live" and address["scope"] == "account" and address["url"] == f"https://docs.{ZONE_NAME}/", "an address of a target holds at once")
    check(env.resolve("/guide/", host=f"docs.{ZONE_NAME}")["key"].endswith("/guide/index.html"), "the target answers at its address, without its key in the path")
    check(env.resolve(f"/{env.key}/")["kind"] == "object", "and still at its generated one")
    answer = env.client.post("/address/create", {"host": f"docs.{ZONE_NAME}", "endpoint": {"kind": "target", "targetId": env.target_id}})
    check(answer["code"] == -2 and answer["data"]["reason"] == "exists", "a host is one address: -2 exists")
    check(env.client.data("GET", "/target/get", {"targetId": env.target_id})["target"]["addressList"][0]["host"] == f"docs.{ZONE_NAME}", "the target lists it")
    system = env.client.data("POST", "/address/create", {"host": f"vault.{ZONE_NAME}", "endpoint": {"kind": "system", "endpointId": "site-vault"}})
    check(system["address"]["scope"] == "system" and system["address"]["status"] == "placing" and system["action"]["kind"] == "addressPlace", "an address of an endpoint of the backend is placed by an action")
    env.run_one()
    overview = env.client.data("GET", "/overview")
    endpoint = next(one for one in overview["endpointList"] if one["endpointId"] == "site-vault")
    check([(one["host"], one["status"]) for one in endpoint["addressList"]] == [(f"vault.{ZONE_NAME}", "live")], "the endpoint lists it, live")
    answer = env.client.post("/domain/detach", {"domainId": domain["domainId"]})
    check(answer["code"] == -2 and sorted(answer["data"]["hostList"]) == [f"docs.{ZONE_NAME}", f"vault.{ZONE_NAME}"], "a domain with addresses below it is held")
    env.client.data("POST", "/address/delete", {"addressId": system["address"]["addressId"]})
    env.run_one()
    env.client.data("POST", "/address/delete", {"addressId": address["addressId"]})
    check(env.resolve("/guide/", host=f"docs.{ZONE_NAME}")["kind"] == "none", "an address removed answers nothing")
    env.client.data("POST", "/domain/detach", {"domainId": domain["domainId"]})
    env.run_one()
    check(env.client.data("GET", "/overview")["domainList"] == [], "the domain is detached")

    step("the edge written again from the rows")
    address = env.client.data("POST", "/domain/attach", {"name": ZONE_NAME})
    env.run_one()
    env.client.data("POST", "/address/create", {"host": ZONE_NAME, "endpoint": {"kind": "target", "targetId": env.target_id}})
    before = dict(env.backend.edge.entry_by_name)
    env.backend.edge.entry_by_name = {"t/stale": "{}"}
    synced = env.backend.service.request_as("", "POST", "/maintain/edge/sync", {})[1]["data"]
    check(synced["entryCount"] == 3 and env.backend.edge.entry_by_name == dict(before, **{"s/gate": env.backend.edge.secret.decode("ascii")}), "every entry of a target and of a host, and the secret; what was stale is gone")


class SharedConfigFake:
    """the shared config of a deployment, as a service reads it: sections by name."""

    def __init__(self, section_by_name):
        self.section_by_name = section_by_name

    def section_get(self, name):
        return self.section_by_name.get(name)


def test_product(env):
    step("a product: made by whoever runs the backend")
    user = Client(env.backend.service, claims_local_build(role_list=["doc-page-user"]))
    answer = user.post("/product/create", {})
    check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired" and answer["data"]["level"] == "system", "a product lets other accounts in: making one asks for the level system")
    product = env.client.data("POST", "/product/create", {"says": "Your application documents."})["product"]
    product_id = product["productId"]
    check(product["name"] == "Product" and product["permission"] == {"role": ""} and product["partList"] == [] and product["gateList"] == [] and product["entry"] == {"portalId": ""}, "made at once: no part, no role, no way in of its own")
    check(user.get("/product/get", {"productId": product_id})["code"] == 0 and user.post("/product/meta/set", {"productId": product_id, "name": "X"})["code"] == -8, "reading it is the account's; every change asks for the level system")
    product = env.client.data("POST", "/product/meta/set", {"productId": product_id, "name": "CV"})["product"]
    check(product["name"] == "CV" and product["says"] == "Your application documents.", "its name and what it says")
    check_first = env.client.data("GET", "/product/check", {"productId": product_id})["check"]
    check(check_first["isPlaceable"] is False and [one["kind"] for one in check_first["problemList"]] == ["noPart", "noRole"], "its check: no part, no role")

    step("a target of the type product")
    check(env.client.post("/target/create", {"targetType": "product"})["code"] == -1, "it is made for a product: -1 without one")
    check(env.client.post("/target/create", {"targetType": "product", "productId": "nothing0"})["code"] == -3 and env.client.post("/target/create", {"productId": product_id})["code"] == -1, "no such product -3; a target of one deployment takes none -1")
    target = env.client.data("POST", "/target/create", {"targetType": "product", "productId": product_id})["target"]
    target_id, key = target["targetId"], target["key"]
    check(target["name"] == "CV" and target["targetType"] == "product" and target["product"] == {"productId": product_id, "name": "CV"} and target["view"] == {"audience": "permission", "role": ""}, "named after its product, which says who sees it: who holds its role")
    answer = env.client.post("/release/create", {"targetId": target_id})
    check(answer["code"] == -2 and answer["data"]["reason"] == "notPlaceable", "a product without an entry part is not placed: -2 notPlaceable")
    check(env.client.post("/product/delete", {"productId": product_id})["data"] == {"reason": "held", "targetIdList": [target_id]}, "a product is held by the targets made for it")

    step("its parts: deployments, each at a path")
    second = env.client.data("POST", "/deployment/create", {"vaultId": env.vault_id, "workspaceId": env.workspace_id, "environmentId": env.environment_id, "name": "Guide site"})["deployment"]
    part_set = lambda part_list: env.client.post("/product/part/set", {"productId": product_id, "partList": part_list})  # noqa: E731
    check(part_set([{"path": "", "deploymentId": env.deployment_id}, {"path": "", "deploymentId": second["deploymentId"]}])["code"] == -1, "two parts at one path: -1")
    check(part_set([{"path": "Guide!", "deploymentId": env.deployment_id}])["code"] == -1 and part_set([{"path": "__gate", "deploymentId": env.deployment_id}])["code"] == -1, "a path is one word of an address")
    check(part_set([{"path": "", "deploymentId": "nothing0"}])["code"] == -3, "a part is a deployment of the account: -3 otherwise")
    product = env.client.data("POST", "/product/part/set", {"productId": product_id, "partList": [{"path": "guide", "deploymentId": second["deploymentId"]}, {"path": "", "deploymentId": env.deployment_id}]})["product"]
    check([(one["path"], one["deploymentName"], one["isEntry"]) for one in product["partList"]] == [("", "Site", True), ("guide", "Guide site", False)], "the part at / is the entry part")
    check(product["partList"][0]["buildReady"]["status"] == "built" and product["partList"][1]["buildReady"] is None, "each says its latest build that was built")
    answer = env.client.post("/release/create", {"targetId": target_id})
    check(answer["code"] == -2 and answer["data"]["reason"] == "notBuilt" and answer["data"]["path"] == "guide", "a part with nothing built is said: -2 notBuilt, with its path")
    answer = env.client.post("/deployment/delete", {"deploymentId": second["deploymentId"]})
    check(answer["code"] == -2 and answer["data"] == {"reason": "held", "productIdList": [product_id]}, "a deployment a product names is held")
    build_second = env.build_make(second["deploymentId"])
    check(build_second["status"] == "built", "the second part built")
    deployment = env.client.data("GET", "/deployment/get", {"deploymentId": second["deploymentId"]})["deployment"]
    check(deployment["productList"] == [{"productId": product_id, "name": "CV", "path": "guide"}], "a deployment says the products it is a part of")

    step("its permission, its ways in, its entry")
    product = env.client.data("POST", "/product/permission/set", {"productId": product_id, "permission": {"role": "product-cv"}})["product"]
    check(product["permission"] == {"role": "product-cv"} and env.client.post("/product/permission/set", {"productId": product_id, "permission": {"role": "two words"}})["code"] == -1, "the permission is one role, by its name")
    gate_set = lambda gate_list: env.client.post("/product/gate/set", {"productId": product_id, "gateList": gate_list})  # noqa: E731
    check(gate_set([{"key": "guide"}])["code"] == -1 and gate_set([{"key": "join"}, {"key": "join"}])["code"] == -1, "a way in is a word no part and no other way in has")
    check(gate_set([{"key": "join", "isDefault": True}, {"key": "signin", "isDefault": True}])["code"] == -1 and gate_set([{"key": "join", "intent": "browse"}])["code"] == -1 and gate_set([{"key": "join", "policy": "Not A Name"}])["code"] == -1, "one default; an intent and a policy that read")
    product = env.client.data("POST", "/product/gate/set", {"productId": product_id, "gateList": [
        {"key": "join", "title": "Make your CV", "says": "Register to start.", "intent": "signUp", "policy": "cv"},
        {"key": "signin", "intent": "signIn"},
    ]})["product"]
    check(product["gateList"] == [
        {"key": "join", "title": "Make your CV", "says": "Register to start.", "intent": "signUp", "policy": "cv", "isDefault": True},
        {"key": "signin", "title": "", "says": "", "intent": "signIn", "policy": "", "isDefault": False},
    ], "two ways in: one registers under a sign-up policy, one signs in; the first is the default")
    check(part_set([{"path": "", "deploymentId": env.deployment_id}, {"path": "join", "deploymentId": second["deploymentId"]}])["code"] == -1, "a part takes no word of a way in")
    env.backend.service.limit["productGateCountMax"] = 1
    check(gate_set([{"key": "a"}, {"key": "b"}])["data"] == {"limit": "productGateCountMax"}, "past the limit of ways in: -10")
    env.backend.service.limit["productGateCountMax"] = 8
    product = env.client.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": "docPage:guide/doc"}})["product"]
    check(product["entry"] == {"portalId": "docPage:guide/doc"}, "its entry: a portal of the entry part")

    step("the check of a product: against the sign-up policies of the backend")
    shared_before = env.backend.service.shared_config
    check(env.client.data("GET", "/product/check", {"productId": product_id})["check"]["policyList"] == [], "a backend without a shared config says no policy")
    env.backend.service.shared_config = SharedConfigFake({"signUp": {"mode": "closed", "roleList": ["doc-page-user"], "policyByName": {
        "cv": {"mode": "allowList", "wayList": ["password"], "allowList": ["someone@example.com"], "roleList": ["doc-storage", "product-cv"]},
        "beta": {"mode": "open", "wayList": ["password"], "roleList": ["product-beta"]},
    }}})
    checked = env.client.data("GET", "/product/check", {"productId": product_id})["check"]
    check(checked["isPlaceable"] is True and checked["problemList"] == [], "every part built, the role given by the policy of its way in: nothing to say")
    check(checked["policyList"] == [
        {"name": "beta", "mode": "open", "wayList": ["password"], "roleList": ["product-beta"], "isRoleGiven": False},
        {"name": "cv", "mode": "allowList", "wayList": ["password"], "roleList": ["doc-storage", "product-cv"], "isRoleGiven": True},
    ] and checked["roleList"] == ["doc-storage", "product-beta", "product-cv"], "the policies there are, never who they list; the roles a permission is picked among")
    check([(one["portalId"], one["isEntry"]) for one in checked["portalList"] if one["kind"] == "doc"] == [("docPage:sample/doc", False), ("docPage:guide/doc", True)], "the portals of the entry part: what the entry is picked among")
    env.client.data("POST", "/product/gate/set", {"productId": product_id, "gateList": [{"key": "join", "intent": "signUp", "policy": "nope"}, {"key": "beta", "policy": "beta"}]})
    env.client.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": "frontend:gone/app"}})
    checked = env.client.data("GET", "/product/check", {"productId": product_id})["check"]
    check(checked["isPlaceable"] is True and [(one["kind"], one.get("gateKey")) for one in checked["problemList"]] == [("entryUnknown", None), ("policyUnknown", "join"), ("policyRoleNotGiven", "beta")], "what does not agree is said, and stops nothing: an entry the part has not, a policy there is not, one that does not give the role")
    env.client.data("POST", "/product/gate/set", {"productId": product_id, "gateList": [
        {"key": "join", "title": "Make your CV", "says": "Register to start.", "intent": "signUp", "policy": "cv"}, {"key": "signin", "intent": "signIn"},
    ]})
    env.client.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": "docPage:guide/doc"}})
    env.backend.service.shared_config = shared_before

    step("the product placed: every part, one release")
    check(env.client.post("/release/create", {"targetId": target_id, "deploymentId": env.deployment_id})["code"] == -1, "a target of a product is asked for by itself: -1 with a deployment")
    check(env.client.post("/release/create", {"targetId": env.target_id})["code"] == -1, "and a target of one deployment not without one")
    created = env.client.data("POST", "/release/create", {"targetId": target_id})
    release = created["release"]
    check(release["productId"] == product_id and release["productName"] == "CV" and [(one["path"], one["deploymentName"]) for one in release["partList"]] == [("", "Site"), ("guide", "Guide site")], "the release says the product and its parts, each at its build")
    check(release["deploymentId"] == env.deployment_id and release["partList"][1]["buildId"] == build_second["buildId"], "its deployment and build are those of the entry part")
    action = env.run_one()
    prefix = f"{USER_ID_LOCAL}/target/{target_id}/release/{release['releaseId']}"
    key_list = [one for one in env.backend.bucket_site.key_list() if one.startswith(prefix)]
    check(action["status"] == "done" and action["result"]["fileCount"] == 4 and key_list == [f"{prefix}/assets/app.js", f"{prefix}/guide/assets/app.js", f"{prefix}/guide/index.html", f"{prefix}/index.html"], "placed: the entry part at the address, the other below its path")
    target = env.client.data("GET", "/target/get", {"targetId": target_id})["target"]
    check(target["release"]["releaseId"] == release["releaseId"] and target["view"] == {"audience": "permission", "role": "product-cv"}, "the target shows it, seen by who holds the role")
    product = env.client.data("GET", "/product/get", {"productId": product_id})
    check([one["targetId"] for one in product["product"]["placeList"]] == [target_id] and product["product"]["targetCount"] == 1 and [one["targetId"] for one in product["targetList"]] == [target_id], "the product says where it is placed")
    place = next(one for one in env.client.data("GET", "/deployment/get", {"deploymentId": second["deploymentId"]})["deployment"]["placeList"])
    check(place["productId"] == product_id and place["path"] == "guide" and place["url"] == f"https://edge.local/{key}/guide/", "and each deployment says as which part")
    answer = env.client.post("/build/delete", {"buildId": build_second["buildId"]})
    check(answer["code"] == -2 and answer["data"]["targetIdList"] == [target_id], "a build a product target shows is held, whichever part it is")
    answer = env.client.post("/deployment/delete", {"deploymentId": second["deploymentId"]})
    check(answer["code"] == -2 and answer["data"] == {"reason": "held", "targetIdList": [target_id]}, "and its deployment")

    step("the way in of a product")
    check(env.resolve(f"/{key}/")["location"] == f"/{key}/__gate/?key={key}&to=", "its address without a cookie leads to its way in")
    check(env.resolve(f"/{key}/signin")["location"] == f"/{key}/__gate/?key={key}&gate=signin", "a way in is opened by its word")
    info = env.client.data("GET", "/gate/info", {"key": key})
    check(info["name"] == "CV" and info["audience"] == "permission" and info["product"] == {"name": "CV", "says": "Your application documents."}, "the way in says the product")
    check(info["gate"] == {"key": "join", "title": "Make your CV", "says": "Register to start.", "intent": "signUp", "policy": "cv"} and info["gateList"] == [{"key": "join", "title": "Make your CV", "intent": "signUp"}, {"key": "signin", "title": "", "intent": "signIn"}], "its default way in, and the ways in there are")
    check(env.client.data("GET", "/gate/info", {"key": key, "gate": "signin"})["gate"]["intent"] == "signIn" and env.client.data("GET", "/gate/info", {"key": key, "gate": "nope"})["gate"]["key"] == "join", "one asked for by its word; a word there is not: the default")
    env.client.data("POST", "/address/create", {"host": f"cv.{ZONE_NAME}", "endpoint": {"kind": "target", "targetId": target_id}})
    check(env.client.data("GET", "/gate/info", {"host": f"cv.{ZONE_NAME}"})["key"] == key and env.client.get("/gate/info", {"host": f"none.{ZONE_NAME}"})["code"] == -3, "a way in without a key in its address is known by its host")
    other = Client(env.backend.service, claims_local_build(USER_ID_OTHER, role_list=[]))
    answer = other.post("/gate/enter", {"key": key})
    check(answer["code"] == -8 and answer["data"] == {"reason": "notInAudience", "audience": "permission", "role": "product-cv", "policy": "cv"}, "an account without the role is refused, with the sign-up policy of the way in: what the page may ask the account service for")
    check(other.post("/gate/enter", {"key": key, "gate": "signin"})["data"]["policy"] == "", "a way in that names no policy offers none")
    member = Client(env.backend.service, claims_local_build(USER_ID_OTHER, role_list=["product-cv"]))
    entered = member.data("POST", "/gate/enter", {"key": key})
    check(entered["audience"] == "permission" and entered["cookieName"] == f"rdg_{key}", "an account that holds the role is let in: no role of the consoles is asked")
    check(env.client.post("/gate/enter", {"key": key})["code"] == 0, "and its owner, whatever its roles")
    cookie = {entered["cookieName"]: entered["token"]}
    check(env.resolve(f"/{key}/", cookie=cookie) == {"kind": "redirect", "status": 302, "location": f"/{key}/?portal=docPage%3Aguide%2Fdoc"}, "let in, the address leads to the entry of the product")
    check(env.resolve(f"/{key}/", cookie=cookie, query="portal=docPage%3Aguide%2Fdoc") == {"kind": "object", "key": f"{prefix}/index.html"} and env.resolve(f"/{key}/guide/", cookie=cookie)["key"] == f"{prefix}/guide/index.html", "which the page of the entry part opens; the other part answers below its path")
    check(env.resolve("/", host=f"cv.{ZONE_NAME}", cookie=cookie)["location"] == "/?portal=docPage%3Aguide%2Fdoc" and env.resolve("/join", host=f"cv.{ZONE_NAME}")["location"] == f"/__gate/?key={key}&gate=join", "the same at a name of a domain")
    env.client.data("POST", "/product/entry/set", {"productId": product_id, "entry": {"portalId": ""}})
    check(env.resolve(f"/{key}/", cookie=cookie)["kind"] == "object", "an entry changed holds at once, without a build: none named, the page opens what its build opens")
    env.client.data("POST", "/product/permission/set", {"productId": product_id, "permission": {"role": "product-next"}})
    check(env.resolve(f"/{key}/", cookie=cookie)["kind"] == "redirect" and member.post("/gate/enter", {"key": key})["code"] == -8, "the role changed: every cookie given before is turned away, and who held the old role is not let in")
    synced = env.backend.service.request_as("", "POST", "/maintain/edge/sync", {})[1]["data"]
    check(synced["entryCount"] == 5 and json.loads(env.backend.edge.entry_by_name[f"t/{key}"])["w"] == ["join", "signin"], "the edge written again from the rows knows the product target as it is")

    step("a product taken away")
    env.client.data("POST", "/release/withdraw", {"targetId": target_id})
    env.run_one()
    check(env.resolve(f"/{key}/")["kind"] == "none" and env.client.get("/gate/info", {"key": key})["code"] == -3, "withdrawn, the target answers nothing")
    env.client.data("POST", "/target/delete", {"targetId": target_id})
    env.run_one()
    check(env.client.post("/deployment/delete", {"deploymentId": second["deploymentId"]})["data"]["productIdList"] == [product_id], "its parts are still held by the product")
    check(env.client.post("/product/delete", {"productId": product_id})["code"] == 0 and env.client.data("GET", "/overview")["productList"] == [], "no target left, the product is removed")
    check(env.client.post("/deployment/delete", {"deploymentId": second["deploymentId"]})["code"] == 0, "and its parts are free")


def test_other_account(env):
    step("another account, the limits, what is removed")
    other = Client(env.backend.service, claims_local_build(USER_ID_OTHER))
    check(other.get("/deployment/get", {"deploymentId": env.deployment_id})["code"] == -3, "a deployment of another account is no such thing")
    check(other.post("/release/create", {"deploymentId": env.deployment_id, "targetId": env.target_id})["code"] == -3, "nor is it placed by it")
    accounts = env.backend.service.request_as("", "GET", "/maintain/account/list", {})[1]["data"]["accountList"]
    check(accounts == [{"userId": USER_ID_LOCAL, "deploymentCount": 1, "targetCount": 1}], "the maintenance door lists who holds something")
    env.backend.service.limit["targetCountMax"] = 1
    answer = env.client.post("/target/create")
    check(answer["code"] == -10 and answer["data"] == {"limit": "targetCountMax"}, "past a limit: -10")
    env.backend.service.limit["targetCountMax"] = 50
    removed = env.client.data("POST", "/target/delete", {"targetId": env.target_id})
    check(removed["action"]["kind"] == "targetRemove" and env.resolve(f"/{env.key}/")["kind"] == "none" and env.resolve("/", host=ZONE_NAME)["kind"] == "none", "a target removed answers nothing at once, at no address")
    env.run_one()
    check(env.backend.bucket_site.key_list() == [] and env.client.data("GET", "/overview")["targetList"] == [], "its files, its addresses and itself are gone")
    env.client.data("POST", "/deployment/delete", {"deploymentId": env.deployment_id})
    check(env.backend.bucket.key_list() == [], "a deployment removed takes its builds with it: the data store is empty")
    env.client.data("POST", "/environment/delete", {"environmentId": env.environment_id})
    overview = env.client.data("GET", "/overview")
    domain_id = overview["domainList"][0]["domainId"]
    env.client.data("POST", "/domain/detach", {"domainId": domain_id})
    env.run_one()
    env.client.data("POST", "/action/clear")
    check(env.backend.db.key_scan() == [], "and the table is empty")


def test_local():
    with tempfile.TemporaryDirectory(prefix="deploy-test-") as dir_temp:
        env = Env(dir_temp)
        env.dir_temp = dir_temp
        step("something in the two services this one stands on")
        env.vault_seed()
        env.code_seed()
        check(True, "a vault with a workspace mounting two doc pages; a repository parsed into two exposed libraries")
        test_service(env)
        test_source(env)
        test_environment(env)
        test_deployment(env)
        test_build(env)
        test_release(env)
        test_gate(env)
        test_portal(env)
        test_template(env)
        test_address(env)
        test_product(env)
        test_other_account(env)


# ------------------------------------------------------------------ versions


def test_version():
    """a deployment that names versions of its doc pages; a product at a version, upgraded."""
    with tempfile.TemporaryDirectory(prefix="deploy-test-") as dir_temp:
        env = Env(dir_temp)
        env.vault_seed()
        page_of = lambda page_id: {"vaultId": env.vault_id, "docPageId": page_id}  # noqa: E731

        def vault_version_make(page_id):
            env.vault.data("POST", "/version/create", page_of(page_id))
            env.run(env.backend.vault)

        def source_text(build_id, path):
            with zipfile.ZipFile(io.BytesIO(env.backend.bucket.object_by_key[f"{USER_ID_LOCAL}/build/{build_id}/source.zip"]["data"])) as zip_file:
                return zip_file.read(path).decode("utf-8")

        step("a deployment names versions of its doc pages, or follows what they hold")
        deployment = env.client.data("POST", "/deployment/create", {"vaultId": env.vault_id, "workspaceId": env.workspace_id})["deployment"]
        deployment_id = deployment["deploymentId"]
        check(deployment["pin"] == {"mode": "live", "versionByDocPageId": {}}, "a new deployment builds what its doc pages hold now")
        answer = env.client.post("/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "isLatest": True})
        check(answer["code"] == -2 and answer["data"]["reason"] == "noVersion" and sorted(answer["data"]["docPageIdList"]) == sorted([env.page_id, env.guide_id]), "the latest versions of doc pages that have none: -2 noVersion, naming them")
        vault_version_make(env.page_id)
        vault_version_make(env.guide_id)
        deployment = env.client.data("POST", "/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "isLatest": True})["deployment"]
        check(deployment["pin"] == {"mode": "version", "versionByDocPageId": {env.page_id: 1, env.guide_id: 1}}, "each at its latest version: 1")
        check(env.client.post("/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "versionByDocPageId": {env.page_id: 1}})["code"] == -1, "a version of every doc page it mounts, or none: -1")
        check(env.client.post("/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "versionByDocPageId": {env.page_id: 1, env.guide_id: 7}})["code"] == -3, "a version there is not: -3")
        check(env.client.post("/deployment/version/set", {"deploymentId": deployment_id, "mode": "versions"})["code"] == -1, "a mode there is not: -1")

        step("a build reads the versions it names, whatever the doc pages hold since")
        guide_index = next(path for path in env.vault.data("GET", "/file/list", {"vaultId": env.vault_id, "rootId": env.guide_id, "isDeep": "true"})["fileList"] if path["path"].endswith(".md"))["path"]
        env.vault.data("POST", "/file/change", {"vaultId": env.vault_id, "rootId": env.guide_id, "changeList": [{"op": "write", "path": guide_index, "text": "# Guide\n\nchanged after version 1\n"}]})
        checked = env.client.data("GET", "/deployment/check", {"deploymentId": deployment_id})["check"]
        guide_mount = next(one for one in checked["source"]["mountList"] if one["docPageId"] == env.guide_id)
        check((guide_mount["versionPinned"], guide_mount["versionLast"], guide_mount["versionAt"]) == (1, 1, 0) and checked["isBuildable"] is True, "its check says the version it names, the latest, and that the doc page holds more")
        build = env.build_make(deployment_id)
        check(build["status"] == "built" and [(one["alias"], one["version"]) for one in build["source"]["mountList"]] == [("sample", 1), ("guide", 1)], "built: each doc page as its version 1")
        check("changed after version 1" not in source_text(build["buildId"], f"page/guide/{guide_index}"), "what was written after version 1 is not in it")
        env.client.data("POST", "/deployment/version/set", {"deploymentId": deployment_id, "mode": "live"})
        live = env.build_make(deployment_id)
        check("changed after version 1" in source_text(live["buildId"], f"page/guide/{guide_index}") and live["source"]["mountList"][1]["version"] == 0, "following what they hold: it is in")
        env.client.data("POST", "/deployment/version/set", {"deploymentId": deployment_id, "mode": "version", "isLatest": True})
        notes_id = env.vault.data("POST", "/doc-page/create", {"vaultId": env.vault_id, "name": "Notes"})["docPage"]["docPageId"]
        env.vault.data("POST", "/workspace/mount/set", {"vaultId": env.vault_id, "workspaceId": env.workspace_id, "mountList": [
            {"alias": "sample", "docPageId": env.page_id}, {"alias": "guide", "docPageId": env.guide_id}, {"alias": "notes", "docPageId": notes_id},
        ]})
        checked = env.client.data("GET", "/deployment/check", {"deploymentId": deployment_id})["check"]
        check(checked["isBuildable"] is False and [one["kind"] for one in checked["problemList"] if one["kind"].startswith("version")] == ["versionNone"], "a doc page mounted since, which it names no version of: it builds no more until it says its versions again")
        env.vault.data("POST", "/workspace/mount/set", {"vaultId": env.vault_id, "workspaceId": env.workspace_id, "mountList": [
            {"alias": "sample", "docPageId": env.page_id}, {"alias": "guide", "docPageId": env.guide_id},
        ]})

        step("a product at a version; upgraded: every part built at the latest versions, then placed")
        check(env.build_make(deployment_id)["source"]["mountList"][1]["version"] == 1, "built again at the versions it names")
        product_id = env.client.data("POST", "/product/create", {"name": "Guide app"})["product"]["productId"]
        env.client.data("POST", "/product/part/set", {"productId": product_id, "partList": [{"path": "", "deploymentId": deployment_id}]})
        target = env.client.data("POST", "/target/create", {"targetType": "product", "productId": product_id})["target"]
        env.client.data("POST", "/release/create", {"targetId": target["targetId"]})
        env.run_one()
        product = env.client.data("GET", "/product/get", {"productId": product_id})["product"]
        check(product["partList"][0]["pin"]["mode"] == "version" and product["placeList"][0]["partList"][0]["versionByDocPageId"] == {env.page_id: 1, env.guide_id: 1}, "it says which version of each doc page it shows where it is placed")
        vault_version_make(env.guide_id)
        user = Client(env.backend.service, claims_local_build(role_list=["doc-page-user"]))
        check(user.post("/product/upgrade", {"productId": product_id})["data"]["level"] == "system", "an upgrade changes what other accounts see: the level system")
        product = env.client.data("POST", "/product/upgrade", {"productId": product_id})["product"]
        check(product["upgrade"]["status"] == "building" and product["upgrade"]["versionByDocPageId"] == {env.page_id: 1, env.guide_id: 2} and product["upgrade"]["targetIdList"] == [target["targetId"]], "the guide is at version 2 now: its part names it, and is being built")
        check(env.client.post("/product/upgrade", {"productId": product_id})["data"]["reason"] == "busy", "one upgrade at a time")
        env.run_one()
        env.backend.builder.take_one()
        product = env.client.data("GET", "/product/get", {"productId": product_id})["product"]
        check(product["upgrade"]["status"] == "placed", "once its build is built, the upgrade places it")
        env.run_one()
        product = env.client.data("GET", "/product/get", {"productId": product_id})["product"]
        check(product["placeList"][0]["partList"][0]["versionByDocPageId"] == {env.page_id: 1, env.guide_id: 2}, "the target shows the guide at version 2")

        step("an upgrade whose build does not come out places nothing")
        env.vault.data("POST", "/file/change", {"vaultId": env.vault_id, "rootId": env.page_id, "changeList": [{"op": "write", "path": "doc/later.md", "text": "# Later\n"}]})
        vault_version_make(env.page_id)
        env.client.data("POST", "/product/upgrade", {"productId": product_id})
        build_id = env.client.data("GET", "/product/get", {"productId": product_id})["product"]["upgrade"]["buildIdList"][0]
        env.run_one()
        env.client.data("POST", "/build/cancel", {"buildId": build_id})
        product = env.client.data("GET", "/product/get", {"productId": product_id})["product"]
        check(product["upgrade"]["status"] == "building", "read alone, the product does not decide")
        overview = env.client.data("GET", "/overview")
        product = next(one for one in overview["productList"] if one["productId"] == product_id)
        check(product["upgrade"]["status"] == "failed" and product["placeList"][0]["partList"][0]["versionByDocPageId"] == {env.page_id: 1, env.guide_id: 2}, "the overview finds the build canceled: the upgrade failed, the target shows what it showed")


# -------------------------------------------------------------------- edge


def test_edge():
    """the edge function of cloudfront and deploy_edge.request_resolve on the same requests."""
    step("the edge function (node) against the edge of this machine (python)")
    secret = "00112233445566778899aabbccddeeff"
    time_now = 1800000000
    token = deploy_edge.token_sign(secret.encode("ascii"), "k1gated00001", "user0001", time_now + 60, 4)
    token_old = deploy_edge.token_sign(secret.encode("ascii"), "k1gated00001", "user0001", time_now - 1, 4)
    token_epoch = deploy_edge.token_sign(secret.encode("ascii"), "k1gated00001", "user0001", time_now + 60, 3)
    token_other = deploy_edge.token_sign(secret.encode("ascii"), "k2public0001", "user0001", time_now + 60, 4)
    token_product = deploy_edge.token_sign(secret.encode("ascii"), "k3product001", "user0002", time_now + 60, 2)
    entry_query = deploy_edge.entry_query_build("frontend:w5j7ozoijzl/desk")
    entry_by_name = {
        "s/gate": secret,
        "t/k1gated00001": deploy_edge.entry_text(deploy_edge.entry_build("u1/target/t1/release/r1", "member", 4)),
        "t/k2public0001": deploy_edge.entry_text(deploy_edge.entry_build("u1/target/t2/release/r2", "public", 1)),
        # a target that shows a product: its ways in by their words, its bare address sent on to its entry
        "t/k3product001": deploy_edge.entry_text(deploy_edge.entry_build("u1/target/t3/release/r3", "permission", 2, entry_query, ["join", "signin"])),
        "h/docs.example.dev": "k1gated00001",
        "h/www.example.dev": "k2public0001",
        "h/cv.example.dev": "k3product001",
    }
    request_list = []
    for host in ("d1.cloudfront.net", "docs.example.dev", "www.example.dev", "cv.example.dev", "unknown.example.dev"):
        for uri in ("/", "/k1gated00001", "/k1gated00001/", "/k1gated00001/guide/a.html", "/k2public0001/", "/k2public0001/assets/x.js", "/k2public0001/guide/",
                    "/nothing000000/", "/k1gated00001/__gate/", "/k1gated00001/__gate", "/k1gated00001/__gate/assets/a.js", "/__gate/", "/guide/", "/a b/c",
                    "/k3product001/", "/k3product001/join", "/k3product001/join/", "/k3product001/signin", "/k3product001/joiner", "/k3product001/guide/", "/k3product001/__gate/",
                    "/join", "/signin/", "/k1gated00001/join"):
            for query_text in ("", "doc=/x&portal=frontend:a/b"):
                for cookie in ({}, {"rdg_k1gated00001": token}, {"rdg_k1gated00001": token_old}, {"rdg_k1gated00001": token_epoch}, {"rdg_k1gated00001": token_other}, {"rdg_k1gated00001": "junk"},
                               {"rdg_k3product001": token_product}):
                    request_list.append({"host": host, "uri": uri, "queryText": query_text, "cookieByName": cookie})
    done = subprocess.run(
        ["node", str(DIR_EDGE / "edge-run.mjs")], input=json.dumps({"entryByName": entry_by_name, "timeNowSec": time_now, "requestList": request_list}),
        capture_output=True, text=True, timeout=120,
    )
    if done.returncode != 0:
        raise TestFail(f"node edge-run.mjs failed: {done.stderr.strip()[-600:]}")
    answer_list = json.loads(done.stdout)
    differ_list = []
    kind_count = {}
    for request, answer in zip(request_list, answer_list):
        expect = deploy_edge.request_resolve(entry_by_name.get, secret.encode("ascii"), request["host"], request["uri"], request["queryText"], request["cookieByName"], time_now)
        kind_count[expect["kind"]] = kind_count.get(expect["kind"], 0) + 1
        if answer != expect:
            differ_list.append((request, answer, expect))
    for one in differ_list[:5]:
        print(f"  differs: {one[0]}\n    node   {one[1]}\n    python {one[2]}")
    check(len(answer_list) == len(request_list) and not differ_list, f"{len(request_list)} requests are decided the same way by both")
    check(set(kind_count) == {"object", "redirect", "none"} and min(kind_count.values()) > 20, f"and every kind of answer is among them ({kind_count})")
    resolve = lambda host, uri, cookie: deploy_edge.request_resolve(entry_by_name.get, secret.encode("ascii"), host, uri, "", cookie, time_now)  # noqa: E731
    check(resolve("d1.cloudfront.net", "/k1gated00001/guide/a.html", {"rdg_k1gated00001": token})["kind"] == "object", "a token that holds lets its visitor in")
    check(all(resolve("d1.cloudfront.net", "/k1gated00001/", {"rdg_k1gated00001": one})["kind"] == "redirect" for one in (token_old, token_epoch, token_other, "junk")), "an expired one, one of another epoch, one of another target, and no token do not")
    let_in = {"rdg_k3product001": token_product}
    check(resolve("d1.cloudfront.net", "/k3product001/join", {}) == {"kind": "redirect", "status": 302, "location": "/k3product001/__gate/?key=k3product001&gate=join"}, "a product: a way in is opened by its word")
    check(resolve("cv.example.dev", "/signin/", let_in)["location"] == "/__gate/?key=k3product001&gate=signin", "at a name of a domain too, and whoever asks: the way in lets a person in who is")
    check(resolve("d1.cloudfront.net", "/k3product001/", {})["location"] == "/k3product001/__gate/?key=k3product001&to=", "its bare address without a cookie leads to its way in")
    check(resolve("d1.cloudfront.net", "/k3product001/", let_in) == {"kind": "redirect", "status": 302, "location": f"/k3product001/?{entry_query}"}, "let in, the bare address is sent on to the entry of the product")
    check(deploy_edge.request_resolve(entry_by_name.get, secret.encode("ascii"), "d1.cloudfront.net", "/k3product001/", entry_query, let_in, time_now) == {"kind": "object", "key": "u1/target/t3/release/r3/index.html"}, "an address that names something is answered as it is: the page opens what it names")
    check(resolve("d1.cloudfront.net", "/k3product001/guide/", let_in)["key"] == "u1/target/t3/release/r3/guide/index.html" and resolve("d1.cloudfront.net", "/k3product001/joiner", let_in)["kind"] == "object", "a part lies below its path; a word that only starts like a way in is a file")
    check(resolve("d1.cloudfront.net", "/k1gated00001/join", {"rdg_k1gated00001": token})["kind"] == "object", "a target of one deployment has no such words")


# ------------------------------------------------------------------- build


def test_build_real():
    """one build by the main project of react-doc itself."""
    config = config_load()
    dir_react_doc = react_doc_dir_get(config, "builder")
    toolchain = toolchain_read(dir_react_doc)
    step(f"a build by react-doc build ({toolchain['name']} {toolchain['version']}, {dir_react_doc})")
    with tempfile.TemporaryDirectory(prefix="deploy-test-") as dir_temp:
        env = Env(dir_temp)
        env.dir_temp = dir_temp
        vault_id = env.vault.data("POST", "/vault/create", {"name": "Main vault"})["vault"]["vaultId"]
        page_id = env.vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]["docPageId"]
        notes_id = env.vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Notes"})["docPage"]["docPageId"]
        workspace_id = env.vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Site"})["workspace"]["workspaceId"]
        env.vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [
            {"alias": "guide", "docPageId": page_id}, {"alias": "notes", "docPageId": notes_id},
        ]})
        deployment_id = env.client.data("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": workspace_id})["deployment"]["deploymentId"]
        env.backend.builder = Builder(
            env.backend.builder.door, env.backend.transfer, react_doc_build_make(str(dir_react_doc), int(config["doc_page_deploy"]["builder"]["build_timeout_sec"])),
            "test", toolchain, package_own_find=lambda name: package_own_find(str(dir_react_doc), name),
        )
        build = env.build_make(deployment_id)
        if build["status"] != "built":
            path_log = os.path.join(dir_temp, "log.txt")
            env.backend.bucket.file_get(f"{USER_ID_LOCAL}/build/{build['buildId']}/log.txt", path_log)
            print(open(path_log, encoding="utf-8").read()[-3000:])
        check(build["status"] == "built", f"built: {build['message'] or 'ok'}")
        check(build["builder"]["toolchain"]["version"] == toolchain["version"] and build["result"]["fileCount"] > 5, f"by this checkout: {build['result']['fileCount']} files, {build['result']['zipSize']} bytes zipped")
        item_list = env.client.data("GET", "/build/file/list", {"buildId": build["buildId"]})["itemList"]
        check("index.html" in [one["name"] for one in item_list] and "assets" in [one["name"] for one in item_list], "index.html and assets/ at its top")
        target = env.client.data("POST", "/target/create")["target"]
        env.client.data("POST", "/release/create", {"deploymentId": deployment_id, "targetId": target["targetId"]})
        check(env.run_one()["status"] == "done", "and placed at a target")
        index_key = next(key for key in env.backend.bucket_site.key_list() if key.endswith("/index.html"))
        html = env.backend.bucket_site.get(index_key).decode("utf-8")
        check('src="./assets/' in html or "src=\"./assets/" in html or "./assets/" in html, "its index.html names its files beside itself, so it opens below any path")


TEST_DICT = {"local": test_local, "version": test_version, "edge": test_edge, "build": test_build_real}


def main():
    parser = argparse.ArgumentParser(description="test the deployment service on this machine")
    parser.add_argument("items", nargs="*", default=["local", "version", "edge"], help=f"test items, defaults to: local version edge. one of {', '.join(TEST_DICT)}")
    args = parser.parse_args()
    for item in args.items:
        if item not in TEST_DICT:
            parser.error(f"unknown test item: {item}")
    try:
        for item in args.items:
            TEST_DICT[item]()
    except TestFail as error:
        print(f"\nFAILED: {error}")
        raise SystemExit(1)
    print(f"\nall {check_count()} checks passed")


if __name__ == "__main__":
    main()
