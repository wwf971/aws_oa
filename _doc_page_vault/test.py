# the test of the vault service on this machine, without aws.
#
#   python3 test.py            the default: local, then template
#   python3 test.py local      the whole service (backend/vault_service.py) over a table
#                              and two buckets in memory (vault_store_local.py), a doc
#                              page folder made here put into a vault (test_sample.py):
#                              every route, the access rule, the files and their change
#                              lists, uploads, imports, the model, mounts (one doc page in
#                              several workspaces), the state of a doc page (archive, trash)
#                              with its history, snapshots, the actions, the maintenance
#                              door, the keys of the buckets, the limits
#   python3 test.py template   templates: a workspace with its doc pages frozen, what a
#                              version holds, who it is offered to (its audience, the
#                              catalogue, an allowance of an account), instances made in
#                              another account, the storage points of an instance each at
#                              a space of its own, how many instances an account may hold
#   python3 test.py large      the worker on a root that is not small: some hundreds of files
#                              and one larger than it holds in memory, imported from a zip,
#                              kept as a snapshot, restored; every file compared by its hash
#
# the deployed service is checked by check_deploy.py: over https, with a
# throwaway account of the user pool and real sessions. it makes no stack of
# its own: the deployed one keeps everything per account, so the throwaway
# account is its own corner of it, removed afterwards.

import argparse
import base64
import io
import re
import sys
import zipfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import SECTION_ACCESS, SharedConfig, TestFail, check, check_count, section_reader_static, step
from config_gen import config_load
from test_sample import (
    ASSET_ITEM_ID,
    CARD_ITEM_ID,
    OBJECT_DIR,
    OBJECT_ID,
    PARTITION_REMOTE,
    PNG_BYTES,
    STORAGE_POINT_ID,
    STORAGE_URL,
    WORKSPACE_POINT_ID,
    WORKSPACE_POINT_SPACE,
    page_sample_file_dict,
    page_sample_zip,
    page_storage_file_dict,
    workspace_storage_file_dict,
)
from vault_store_local import (
    ROLE_LOCAL,
    ROLE_USER,
    USER_ID_LOCAL,
    QueueRunner,
    claims_local_build,
    service_local_make,
    user_local_build,
)

USER_ID_OTHER = "local0000other00"
USER_ID_BEFORE = "local000before00"
CONTENT_TYPE_ZIP = "application/zip"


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
    """what the items of the test share."""

    def __init__(self):
        self.user_by_id = {user_id: user_local_build(user_id) for user_id in (USER_ID_LOCAL, USER_ID_OTHER, USER_ID_BEFORE)}
        self.runner = QueueRunner()
        self.service, self.db, self.bucket, self.bucket_transfer = service_local_make(
            config_load(), self.runner, user_get=lambda claims: dict(self.user_by_id[claims["userId"]]),
        )
        self.client = Client(self.service, claims_local_build())

    def root(self, vault_id, root_id, **more):
        return dict({"vaultId": vault_id, "rootId": root_id}, **more)

    def change(self, vault_id, root_id, change_list, **more):
        return self.client.post("/file/change", self.root(vault_id, root_id, changeList=change_list, **more))

    def change_ok(self, vault_id, root_id, change_list, **more):
        return self.client.data("POST", "/file/change", self.root(vault_id, root_id, changeList=change_list, **more))

    def path_list(self, vault_id, root_id):
        return [one["path"] for one in self.client.data("GET", "/file/list", self.root(vault_id, root_id, isDeep="true"))["fileList"]]

    def upload(self, data, content_type="application/octet-stream"):
        """bytes sent as a page sends them: an address asked for, then a PUT to it."""
        begun = self.client.data("POST", "/upload/begin", {"size": len(data), "contentType": content_type})
        key = f"{USER_ID_LOCAL}/upload/{begun['uploadId']}"
        status = self.bucket_transfer.put_signed(key, data, begun["headerMap"]["Content-Type"])
        if status != 200:
            raise TestFail(f"the upload was refused: {status}")
        return begun["uploadId"]

    def run_one(self):
        row_list = self.runner.run_all()
        if len(row_list) != 1 or row_list[0] is None:
            raise TestFail(f"one action was expected to run, got {row_list}")
        return row_list[0]


def test_local():
    env = Env()
    local_access(env)
    local_vault_default(env)
    vault_id = local_vault(env)
    page_id = local_doc_page(env, vault_id)
    local_file(env, vault_id, page_id)
    local_upload(env, vault_id, page_id)
    import_id = local_import(env, vault_id)
    local_model(env, vault_id, import_id, page_id)
    workspace_id = local_workspace(env, vault_id, page_id, import_id)
    local_state(env, vault_id, page_id)
    local_snapshot(env, vault_id, import_id, workspace_id)
    local_bucket_keys(env, vault_id)
    local_account_apart(env, vault_id, page_id)
    local_action(env, vault_id, page_id)
    local_maintain(env, vault_id, page_id)
    local_remove(env, vault_id)


def local_access(env):
    step("the access rule: a role, an account that is not disabled, a session that passed MFA")
    service, client, user_by_id = env.service, env.client, env.user_by_id
    status = client.get("/status")
    check(status["code"] == 0 and status["data"]["service"] == "react-doc-vault", "GET /status is answered without a token")
    rule_user, rule_manage = {"role": ROLE_USER, "isMfaRequired": False}, {"role": ROLE_LOCAL, "isMfaRequired": True}
    check(status["data"]["access"] == {"use": [rule_user, rule_manage], "system": [rule_user, rule_manage]}, "/status says its access rules: a role served as it is, a role served with MFA only")
    check([one["id"] for one in status["data"]["rootKindList"]] == ["docPage", "workspace"] and status["data"]["modelVersion"] >= 1, "and the kinds of roots, and the version of its model")
    http_status, answer = service.request("GET", "/overview", {}, {}, None, {})
    check(http_status == 401 and answer["code"] == -7, "no token: -7")
    answer = Client(service, claims_local_build(role_list=["doc-storage"])).get("/overview")
    check(
        answer["code"] == -8 and answer["data"] == {"reason": "roleRequired", "role": ROLE_USER, "roleList": [ROLE_USER, ROLE_LOCAL], "level": "use"},
        "an account holding the role of no rule: -8 roleRequired, with the roles that open the service",
    )
    user_by_id[USER_ID_LOCAL]["status"] = "disabled"
    answer = client.get("/overview")
    check(answer["code"] == -8 and answer["data"]["reason"] == "accountDisabled", "a disabled account: -8 accountDisabled")
    user_by_id[USER_ID_LOCAL].update(status="active", mfa_enabled_time=0)
    answer = client.get("/overview")
    check(answer["code"] == -8 and answer["data"]["reason"] == "mfaSetupRequired", "an account without an authenticator app: -8 mfaSetupRequired")
    user_by_id[USER_ID_LOCAL]["mfa_enabled_time"] = 2 * 10 ** 12
    answer = client.get("/overview")
    check(answer["code"] == -7 and answer["data"]["reason"] == "mfaSignInRequired", "a session older than the app: -7 mfaSignInRequired")
    user_by_id[USER_ID_LOCAL]["mfa_enabled_time"] = 1
    overview = client.get("/overview")
    check(overview["code"] == 0 and overview["data"]["docPageList"] == [], "a session that passed MFA is served; the account holds no doc page yet")

    step("the access rules: one rule is enough; a session of another identity provider; the shared config")
    user_by_id[USER_ID_LOCAL]["mfa_enabled_time"] = 0
    check(Client(service, claims_local_build(role_list=[ROLE_USER])).get("/overview")["code"] == 0, "the role whose rule asks no MFA is served without an authenticator app")
    check(Client(service, claims_local_build(role_list=[ROLE_USER, ROLE_LOCAL])).get("/overview")["code"] == 0, "an account holding both roles is served by that rule too")
    user_by_id[USER_ID_LOCAL]["mfa_enabled_time"] = 1
    service.config["auth"]["clientIdFederatedList"] = ["client-google"]
    claims_google = dict(claims_local_build(), client_id="client-google")
    answer = Client(service, claims_google).get("/overview")
    check(
        answer["code"] == -7 and answer["data"]["reason"] == "mfaSignInRequired" and "another identity provider" in answer["message"],
        "where MFA is asked, a session signed in through another identity provider never passed it: -7 mfaSignInRequired",
    )
    check(Client(service, dict(claims_google, roleList=[ROLE_USER])).get("/overview")["code"] == 0, "where none is asked, such a session is served")
    check(Client(service, dict(claims_local_build(), client_id="client-doc")).get("/overview")["code"] == 0, "a session of a client people sign in to directly is not taken for one")
    service.config["auth"].pop("clientIdFederatedList")
    section = {"serviceByName": {"vault": {"use": [{"role": "editor", "isMfaRequired": False}]}}}
    service.shared_config = SharedConfig(section_reader_static({SECTION_ACCESS: section}))
    check(client.get("/status")["data"]["access"]["use"] == [{"role": "editor", "isMfaRequired": False}], "with a shared config, its rules are the ones the service says")
    check(client.get("/overview")["data"]["reason"] == "roleRequired", "and holds: the role of the service's own config opens nothing")
    check(Client(service, claims_local_build(role_list=["editor"])).get("/overview")["code"] == 0, "the role the shared config names does")
    service.shared_config = SharedConfig(section_reader_static({SECTION_ACCESS: {"serviceByName": {"code": {"use": [{"role": "x"}]}}}}))
    check(client.get("/overview")["code"] == 0, "a shared config that does not name the service leaves the rules of its own config")
    service.shared_config = SharedConfig(section_reader_static({SECTION_ACCESS: {"serviceByName": {"vault": {"use": []}}}}))
    http_status, answer = service.request("GET", "/overview", {}, {}, claims_local_build(), {})
    check(http_status == 500 and answer["code"] == -1, "rules that do not read are a failure of the service, never everybody served")
    service.shared_config = SharedConfig()
    check(client.get("/nowhere")["code"] == -3, "an unknown route: -3")
    check(client.get("/overview", {"timeZone": "0900"})["code"] == -1, "a zone that is none: -1")
    answer = client.get("/maintain/account/list")
    check(answer["code"] == -8 and answer["data"]["reason"] == "maintainDoorOnly", "a route of the maintenance door is not answered to a page: -8")


def local_vault_default(env):
    step("the default vault: every account has one, and it is never removed")
    client = env.client
    overview = client.data("GET", "/overview")
    vault = overview["vaultList"][0]
    check(len(overview["vaultList"]) == 1 and vault["isDefault"] is True and vault["name"] == "My vault", "an account that was served has a vault already: its default vault")
    check(overview["account"]["vaultIdDefault"] == vault["vaultId"] and overview["account"]["vaultCount"] == 1, "the account says which one it is")
    answer = client.post("/vault/delete", {"vaultId": vault["vaultId"]})
    check(answer["code"] == -2 and answer["data"] == {"reason": "default"}, "it is not removed, although it holds nothing: -2 default")
    renamed = client.data("POST", "/vault/meta/set", {"vaultId": vault["vaultId"], "name": "My vault", "note": "what I keep"})["vault"]
    check(renamed["isDefault"] is True and renamed["note"] == "what I keep", "its name and note are changed like those of any vault")
    check(client.data("GET", "/doc-page/list")["docPageList"] == [], "a request that names no vault is about the default vault")
    made = client.data("POST", "/doc-page/create", {"name": "First", "scaffold": "empty"})["docPage"]
    check(made["vaultId"] == vault["vaultId"], "so a doc page made without naming a vault lies in it")
    client.data("POST", "/doc-page/delete", {"docPageId": made["docPageId"]})
    env.run_one()
    # an account from before default vaults: it holds vaults, and no row of its own
    pk = f"u#{USER_ID_BEFORE}"
    for index, vault_id in enumerate(["oldvault00001", "oldvault00002"]):
        env.db.transact([{"op": "put", "row": {"pk": pk, "sk": f"vault#{vault_id}", "vaultId": vault_id, "name": f"Old {index + 1}", "note": "", "timeCreated": 1000 + index, "timeUpdated": 1000 + index}}])
    before = Client(env.service, claims_local_build(USER_ID_BEFORE))
    vault_list = before.data("GET", "/vault/list")["vaultList"]
    check([(one["name"], one["isDefault"]) for one in vault_list] == [("Old 1", True), ("Old 2", False)], "an account that holds vaults already: its oldest becomes the default, none is made")
    check(before.post("/vault/delete", {"vaultId": "oldvault00001"})["data"] == {"reason": "default"} and before.data("POST", "/vault/delete", {"vaultId": "oldvault00002"}) == {}, "that one is kept, the other removed as before")
    _status, answer = env.service.request_as(USER_ID_BEFORE, "POST", "/maintain/account/remove", {})
    check(answer["code"] == 0 and answer["data"]["removedRowCount"] == 2 and before.data("GET", "/vault/list")["vaultList"][0]["name"] == "My vault", "the maintenance door removes everything of an account, its default vault too; served again, it starts anew")
    env.service.request_as(USER_ID_BEFORE, "POST", "/maintain/account/remove", {})
    check(client.post("/maintain/account/remove", {})["data"]["reason"] == "maintainDoorOnly", "a page never removes an account whole")


def local_vault(env):
    step("vaults: the top resource of an account")
    client = env.client
    vault = client.data("POST", "/vault/create")["vault"]
    check(vault["name"] == "Vault" and vault["docPageCount"] == 0, "made at once, with the next free name")
    second = client.data("POST", "/vault/create", {"name": "Notes", "note": "for the test"})["vault"]
    check(second["name"] == "Notes" and second["note"] == "for the test", "or with the name given")
    check(client.data("POST", "/vault/create")["vault"]["name"] == "Vault 2", "the next one is Vault 2")
    renamed = client.data("POST", "/vault/meta/set", {"vaultId": vault["vaultId"], "name": "Main"})["vault"]
    check(renamed["name"] == "Main", "a vault is renamed")
    check(sorted(one["name"] for one in client.data("GET", "/vault/list")["vaultList"]) == ["Main", "My vault", "Notes", "Vault 2"], "the vaults of the account, its default vault among them")
    check(client.get("/vault/get", {"vaultId": "nosuchvault"})["code"] == -3, "a vault that is none: -3")
    check(client.data("POST", "/vault/delete", {"vaultId": second["vaultId"]}) == {}, "a vault that holds nothing is removed")
    return vault["vaultId"]


def local_doc_page(env, vault_id):
    step("a doc page: a root folder kept by the vault, made with the files a doc page starts with")
    client = env.client
    page = client.data("POST", "/doc-page/create", {"vaultId": vault_id})["docPage"]
    page_id = page["docPageId"]
    check(page["name"] == "Doc page" and page["status"] == "ready", "made at once, with the next free name")
    check(page["fileCount"] == 4 and page["revision"] == 1 and page["size"] > 0, "it holds its entry, its source rules, its side panel and a home document, written as one change")
    check(env.path_list(vault_id, page_id) == [".doc-page/entry.yaml", ".doc-page/side-panel.yaml", ".doc-page/source.yaml", "index.md"], "laid out by the folder convention")
    entry = client.data("GET", "/file/get", env.root(vault_id, page_id, path=".doc-page/entry.yaml"))["file"]
    check("homeDoc: ~doc-page/index.md" in entry["text"] and "title: Doc page" in entry["text"], "its entry names its home document by the alias made of its name")
    named = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "営業 Report 2", "alias": "report"})["docPage"]
    source = client.data("GET", "/file/get", env.root(vault_id, named["docPageId"], path=".doc-page/source.yaml"))["file"]
    check("alias: report" in source["text"], "an alias can be given; a name may be in any language")
    check(client.post("/doc-page/create", {"vaultId": vault_id, "alias": "two words"})["code"] == -1, "an alias that is not one word: -1")
    empty = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "scaffold": "empty", "name": "Empty"})["docPage"]
    check(empty["fileCount"] == 0 and empty["revision"] == 0, "scaffold empty: a root with no file, for an import to fill")
    check(client.data("POST", "/doc-page/meta/set", {"vaultId": vault_id, "docPageId": page_id, "name": "Guide", "note": "n"})["docPage"]["name"] == "Guide", "name and note are set")
    check(sorted(one["name"] for one in client.data("GET", "/doc-page/list", {"vaultId": vault_id})["docPageList"]) == ["Empty", "Guide", "営業 Report 2"], "the doc pages of a vault")
    check(client.get("/doc-page/get", {"vaultId": vault_id, "docPageId": "nosuchpage"})["code"] == -3, "a doc page that is none: -3")
    for one in (named, empty):
        client.data("POST", "/doc-page/delete", {"vaultId": vault_id, "docPageId": one["docPageId"]})
    check(all(row["status"] == "done" for row in env.runner.run_all()), "a doc page is removed by an action")
    check(len(client.data("GET", "/doc-page/list", {"vaultId": vault_id})["docPageList"]) == 1, "and is gone")
    return page_id


def local_file(env, vault_id, page_id):
    step("files: every write of a root is one change list, applied whole or not at all")
    client = env.client
    root = env.root(vault_id, page_id)
    top = client.data("GET", "/file/list", root)
    check([(one["name"], one["kind"]) for one in top["itemList"]] == [(".doc-page", "dir"), ("index.md", "file")], "a folder listed: folders first")
    check(top["itemList"][0]["fileCount"] == 3 and top["revision"] == 1, "a folder says how many files lie below it; the list says the revision of the root")
    written = env.change_ok(vault_id, page_id, [{"op": "write", "path": "guide/install.md", "text": "# Install\n", "hashBase": ""}])
    check(written["revision"] == 2 and written["fileList"][0]["size"] == 10 and len(written["fileList"][0]["hash"]) == 64, "a file written: the next revision, its size and the hash of its bytes")
    hash_first = written["fileList"][0]["hash"]
    got = client.data("GET", "/file/get", dict(root, path="guide/install.md"))
    check(got["file"]["text"] == "# Install\n" and got["file"]["contentType"].startswith("text/markdown") and got["revision"] == 2, "and read back as text, with its type")
    again = env.change(vault_id, page_id, [{"op": "write", "path": "guide/install.md", "text": "x", "hashBase": ""}])
    check(again["code"] == -2 and again["data"]["reason"] == "exists" and again["data"]["hash"] == hash_first, "hashBase '' is \"it must not be there\": -2 exists, with what is there")
    stale = env.change(vault_id, page_id, [{"op": "write", "path": "guide/install.md", "text": "x", "hashBase": "0" * 64}])
    check(stale["code"] == -2 and stale["data"]["reason"] == "changed" and stale["data"]["hash"] == hash_first, "a hashBase that no longer holds: -2 changed, with the hash it has now")
    over = env.change_ok(vault_id, page_id, [{"op": "write", "path": "guide/install.md", "text": "# Install\n\nmore\n", "hashBase": hash_first}])
    check(over["revision"] == 3 and over["fileList"][0]["hash"] != hash_first, "with the hash it has, it is written over")
    same = env.change_ok(vault_id, page_id, [{"op": "write", "path": "guide/install.md", "text": "# Install\n\nmore\n"}])
    check(same["revision"] == 3 and same["fileList"] == [], "the same bytes again: nothing is written, the revision stays")
    object_count = len(env.bucket.key_list())
    check(object_count == 5, "one object per file: the bytes written over and the bytes not used are gone")

    binary = env.change_ok(vault_id, page_id, [{"op": "write", "path": "image/dot.png", "dataBase64": base64.b64encode(PNG_BYTES).decode("ascii")}])
    check(binary["fileList"][0]["contentType"] == "image/png", "bytes are written as dataBase64")
    got = client.data("GET", "/file/get", dict(root, path="image/dot.png"))["file"]
    check(base64.b64decode(got["dataBase64"]) == PNG_BYTES and "text" not in got, "and read back as dataBase64, since they are no text")
    check("url" in client.data("GET", "/file/get", dict(root, path="image/dot.png", content="url"))["file"], "content url: an address to read them from")
    check("text" not in client.data("GET", "/file/get", dict(root, path="index.md", content="none"))["file"], "content none: what the file is, without what it holds")
    url = client.data("POST", "/file/url", dict(root, path="image/dot.png"))
    check(url["fileName"] == "dot.png" and url["size"] == len(PNG_BYTES), "a file can be downloaded")

    step("files: what a path is, and that a path is a file or a folder, never both")
    for path in ["../outside.md", "/abs.md", "a//b.md", "a/./b.md", "a\\b.md", "trail/", ""]:
        check(env.change(vault_id, page_id, [{"op": "write", "path": path, "text": "x"}])["code"] == -1, f"refused: {path!r}")
    conflict = env.change(vault_id, page_id, [{"op": "write", "path": "index.md/below.md", "text": "x"}])
    check(conflict["code"] == -2 and conflict["data"]["path"] == "index.md", "nothing is written below a file")
    conflict = env.change(vault_id, page_id, [{"op": "write", "path": "guide", "text": "x"}])
    check(conflict["code"] == -2 and conflict["data"]["path"] == "guide", "nor a file where a folder is")
    check(env.change(vault_id, page_id, [{"op": "write", "path": "n/a", "text": "x"}, {"op": "write", "path": "n/a/b", "text": "x"}])["code"] == -1, "nor both in one change list")
    unicode_write = env.change_ok(vault_id, page_id, [{"op": "write", "path": "guide/名前.md", "text": "# 名前\n"}])
    check(unicode_write["fileList"][0]["path"] == "guide/名前.md", "a path may be in any language")

    step("files: several changes at once, moves, removals")
    revision = client.data("GET", "/file/list", root)["revision"]
    bad = env.change(vault_id, page_id, [
        {"op": "write", "path": "guide/use.md", "text": "# Use\n"},
        {"op": "delete", "path": "nowhere.md"},
    ])
    check(bad["code"] == -3 and "guide/use.md" not in env.path_list(vault_id, page_id), "one change that cannot be applied: nothing of the list is written")
    check(client.data("GET", "/file/list", root)["revision"] == revision, "and the revision stays")
    many = env.change_ok(vault_id, page_id, [
        {"op": "write", "path": "guide/use.md", "text": "# Use\n"},
        {"op": "write", "path": "reference/api.md", "text": "# API\n"},
        {"op": "move", "from": "guide/install.md", "to": "guide/setup.md"},
        {"op": "delete", "path": "image/dot.png"},
    ])
    check(many["revision"] == revision + 1 and many["removedCount"] == 1 and sorted(one["path"] for one in many["fileList"]) == ["guide/setup.md", "guide/use.md", "reference/api.md"], "a list of changes is one revision")
    check(client.data("GET", "/file/get", dict(root, path="guide/setup.md"))["file"]["text"] == "# Install\n\nmore\n", "a file moved keeps what it holds")
    check(env.change(vault_id, page_id, [{"op": "move", "from": "guide/use.md", "to": "guide/setup.md"}])["code"] == -2, "nothing is moved onto a file that is there")
    check(env.change(vault_id, page_id, [{"op": "move", "from": "guide", "to": "guide/inner"}])["code"] == -1, "nor into itself")
    moved = env.change_ok(vault_id, page_id, [{"op": "move", "from": "guide", "to": "manual/part-1"}])
    check(sorted(one["path"] for one in moved["fileList"]) == ["manual/part-1/setup.md", "manual/part-1/use.md", "manual/part-1/名前.md"], "a folder is moved with what lies below it")
    check(client.get("/file/list", dict(root, path="guide"))["code"] == -3, "a folder with no file below it is no folder")
    removed = env.change_ok(vault_id, page_id, [{"op": "delete", "path": "manual"}])
    check(removed["removedCount"] == 3, "a folder is removed with what lies below it")
    stale = env.change(vault_id, page_id, [{"op": "write", "path": "x.md", "text": "x"}], revisionBase=revision)
    check(stale["code"] == -2 and stale["data"]["reason"] == "changed" and stale["data"]["revision"] == removed["revision"], "revisionBase: the root must still be at that revision, else -2 with the one it is at")
    read = client.data("POST", "/file/read", dict(root, pathList=["index.md", "nowhere.md", "reference/api.md"]))
    check([one.get("text") for one in read["fileList"]] == ["# Doc page\n\nThe home document of this doc page. Write documents (`.md`, `.mdx`) beside it, in any folders; the side panel lists them as `.doc-page/side-panel.yaml` says.\n", None, "# API\n"], "several files read at once, in the order asked")
    check(read["fileList"][1] == {"path": "nowhere.md", "isMissing": True}, "one that is not there says so")
    limit_before = env.service.limit["changeFileCountMax"]
    env.service.limit["changeFileCountMax"] = 2
    refused = env.change(vault_id, page_id, [{"op": "write", "path": f"many/{index}.md", "text": "x"} for index in range(3)])
    check(refused["code"] == -10 and refused["data"]["limit"] == "changeFileCountMax", "more files than one change list touches: -10")
    env.service.limit["changeFileCountMax"] = limit_before
    limit_before = env.service.limit["rootFileCountMax"]
    env.service.limit["rootFileCountMax"] = 5
    refused = env.change(vault_id, page_id, [{"op": "write", "path": "one-more.md", "text": "x"}])
    check(refused["code"] == -10 and refused["data"]["limit"] == "rootFileCountMax", "more files than a root holds: -10")
    env.service.limit["rootFileCountMax"] = limit_before
    page = client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": page_id})["docPage"]
    path_list = env.path_list(vault_id, page_id)
    check(page["fileCount"] == len(path_list) == 5 and len(env.bucket.key_list()) == 5, "the root counts its files, and the bucket holds one object each")


def local_upload(env, vault_id, page_id):
    step("uploads: bytes larger than a request carries are sent to an address, then named by a write")
    client = env.client
    data = bytes(range(256)) * 400
    begun = client.data("POST", "/upload/begin", {"size": len(data), "contentType": "application/octet-stream"})
    check(begun["method"] == "PUT" and begun["url"] and begun["expireSec"] > 0, "an address to send them to, for a while")
    key = f"{USER_ID_LOCAL}/upload/{begun['uploadId']}"
    check(env.bucket_transfer.put_signed(key, data[:-1], "application/octet-stream") == 403, "the address takes exactly the size it was made for")
    check(env.bucket_transfer.put_signed(key, data, "application/octet-stream") == 200, "and then the bytes")
    written = env.change_ok(vault_id, page_id, [{"op": "write", "path": "data/table.bin", "uploadId": begun["uploadId"]}])
    import hashlib
    check(written["fileList"][0]["size"] == len(data) and written["fileList"][0]["hash"] == hashlib.sha256(data).hexdigest(), "a write names the upload: the service takes it in and says its hash")
    check(env.bucket_transfer.key_list() == [], "what was taken in leaves the transfer bucket")
    check(env.change(vault_id, page_id, [{"op": "write", "path": "data/none.bin", "uploadId": "nosuchupload"}])["code"] == -3, "an upload that is none: -3")
    limit_before = env.service.limit["fileInlineMax"]
    env.service.limit["fileInlineMax"] = 10
    refused = env.change(vault_id, page_id, [{"op": "write", "path": "big.md", "text": "x" * 11}])
    check(refused["code"] == -10 and refused["data"]["limit"] == "fileInlineMax", "more than a request says inline: -10, send it as an upload")
    large = client.data("GET", "/file/get", env.root(vault_id, page_id, path="data/table.bin"))["file"]
    check("url" in large and "dataBase64" not in large, "a file larger than travels inline is answered as an address")
    env.service.limit["fileInlineMax"] = limit_before
    check(client.post("/upload/begin", {"size": env.service.limit["uploadSizeMax"] + 1})["code"] == -10, "an upload larger than one may be: -10")
    env.change_ok(vault_id, page_id, [{"op": "delete", "path": "data"}])


def local_import(env, vault_id):
    step("an import: the zip of a folder made on a desk, written into a root by an action")
    client = env.client
    page_id = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Sample page", "scaffold": "empty"})["docPage"]["docPageId"]
    root = env.root(vault_id, page_id)
    file_dict = page_sample_file_dict()
    upload_id = env.upload(page_sample_zip(), CONTENT_TYPE_ZIP)
    started = client.data("POST", "/file/import", dict(root, uploadId=upload_id))
    check(started["action"]["kind"] == "fileImport" and started["action"]["status"] == "queued", "an import is an action")
    busy = env.change(vault_id, page_id, [{"op": "write", "path": "x.md", "text": "x"}])
    check(busy["code"] == -2 and busy["data"]["reason"] == "busy" and busy["data"]["actionId"] == started["action"]["actionId"], "the root is held by it: a change meanwhile is -2 busy")
    check(client.post("/snapshot/create", root)["code"] == -2, "and so is a second action on it")
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["fileCount"] == len(file_dict), f"the action is done ({row.get('message')})")
    check(row["result"]["skippedCount"] == 2, "what a desk adds beside the files (.DS_Store, __MACOSX) is left out")
    check(sorted(env.path_list(vault_id, page_id)) == sorted(file_dict), "the top folder of the zip is left out: the files are at their paths")
    page = client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": page_id})["docPage"]
    check(page["fileCount"] == len(file_dict) and page["revision"] == 1 and page["actionIdActive"] == "", "the root counts them, is at its next revision, and is free again")
    check(client.data("GET", "/file/get", dict(root, path="guide/名前.md"))["file"]["text"] == file_dict["guide/名前.md"], "a file of the zip holds what it held")
    check(env.bucket_transfer.key_list() == [], "the zip leaves the transfer bucket")

    merge_dict = {"guide/install.md": "# Install\n\nchanged\n", "extra/new.md": "# New\n"}
    client.data("POST", "/file/import", dict(root, uploadId=env.upload(page_sample_zip("", merge_dict), CONTENT_TYPE_ZIP), mode="merge"))
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["fileCount"] == len(file_dict) + 1 and row["result"]["writtenCount"] == 2, "mode merge: the files of the zip over what the root has")
    check(client.data("GET", "/file/get", dict(root, path="guide/install.md"))["file"]["text"].endswith("changed\n"), "a file of both is the zip's")
    client.data("POST", "/file/import", dict(root, uploadId=env.upload(page_sample_zip("", {"index.md/below.md": "x", "other.md": "y"}), CONTENT_TYPE_ZIP), mode="merge"))
    row = env.run_one()
    check(row["status"] == "failed" and "a file and a folder at once" in row["message"], "a zip that would make a file a folder is refused, and nothing is written")
    client.data("POST", "/file/import", dict(root, uploadId=env.upload(b"this is no zip", CONTENT_TYPE_ZIP)))
    row = env.run_one()
    check(row["status"] == "failed" and "not a zip" in row["message"], "what is no zip: the action fails and says so")
    client.data("POST", "/file/import", dict(root, uploadId=env.upload(page_sample_zip(), CONTENT_TYPE_ZIP), mode="replace"))
    row = env.run_one()
    check(row["status"] == "done" and sorted(env.path_list(vault_id, page_id)) == sorted(file_dict), "mode replace: the root holds what the zip holds, and nothing else")
    check(client.post("/file/import", dict(root, uploadId="nosuchupload"))["code"] == -3, "an upload that is none: -3")
    check(client.post("/file/import", dict(root, uploadId=env.upload(b"x"), mode="other"))["code"] == -1, "a mode that is none: -1")
    env.bucket_transfer.delete(env.bucket_transfer.key_list())
    return page_id


def local_model(env, vault_id, page_id, page_id_plain):
    step("the model: what a root holds, read by the folder convention of react-doc")
    client = env.client
    root = env.root(vault_id, page_id)
    answer = client.data("GET", "/model/get", root)
    model = answer["model"]
    check(answer["kind"] == "docPage" and model["modelVersion"] >= 1, "a model says its kind and the version that read it")
    check(model["entry"] == {"path": ".doc-page/entry.yaml", "title": "Sample page", "titleShort": "", "homeDoc": "~sample/index.md", "packageList": [{"name": "cloud-dev-vis"}]}, "its entry: title, home document, the packages it names")
    count = model["countByPart"]
    check(count["document"] == 4 and count["file"] == 1 and count["meta"] == 3, "its documents, its other files, its metadata files")
    check(count["assetItem"] == 1 and count["objectFrontend"] == 1 and count["objectItem"] == 2 and count["component"] == 1, "its asset items, frontend objects with their items, components")
    check(count["managedRoot"] == 1 and count["managedDoc"] == 1, "its virtual roots of managed documents")
    object_one = model["objectFrontendList"][0]
    check(object_one["objectId"] == OBJECT_ID and object_one["name"] == "Reading list" and object_one["type"] == "example.list", "a frontend object says its name and type, read from its entry asset")
    check(object_one["path"] == OBJECT_DIR and object_one["partitionList"] == [{"name": "example", "isBound": False}], "and its folder and partitions")
    check(model["problemList"] == [], "a doc page that stays inside its folder has no problem")
    check(client.data("GET", "/model/get", root)["model"] is not None, "asked again at the same revision, it is answered from what was read")

    env.change_ok(vault_id, page_id, [
        {"op": "write", "path": ".doc-page/source.yaml", "text": "rules:\n  - action: addFolder\n    alias: sample\n    path: ..\n  - action: addFolder\n    alias: out\n    path: ../../other\n  - action: addFolder\n    alias: abs\n    path: /etc\n"},
        {"op": "write", "path": ".doc-page/entry.yaml", "text": "docEntry:\n  title: Sample page\npackageList:\n  - dir: ../../my-package\nsource:\n  file: ./source.yaml\n"},
    ])
    problem_list = client.data("GET", "/model/get", root)["model"]["problemList"]
    check(len(problem_list) == 3 and all("vault" in one["message"] for one in problem_list), "what reaches outside the folder is a problem of the model: a package by its folder, a rule above the root, an absolute path")
    env.change_ok(vault_id, page_id, [{"op": "write", "path": path, "text": page_sample_file_dict()[path]} for path in (".doc-page/source.yaml", ".doc-page/entry.yaml")])
    env.change_ok(vault_id, page_id, [{"op": "write", "path": ".doc-page/comp-mdx/broken/comp.yaml", "text": "compList: [unclosed\n"}])
    model = client.data("GET", "/model/get", root)["model"]
    check(len(model["problemList"]) == 1 and model["problemList"][0]["path"].endswith("broken/comp.yaml") and model["countByPart"]["component"] == 1, "a manifest that cannot be read is a problem, and the rest is still found")
    env.change_ok(vault_id, page_id, [{"op": "delete", "path": ".doc-page/comp-mdx/broken"}])

    step("the model: the asset items of a doc page, for a maintenance run to rewrite")
    listed = client.data("GET", "/model/item/list", root)
    by_id = {item["itemId"]: item for item in listed["itemList"]}
    check(sorted(by_id) == sorted([ASSET_ITEM_ID, CARD_ITEM_ID, "w6x0sample02"]), "every item of its convention folders")
    card = by_id[CARD_ITEM_ID]
    check(card["objectId"] == OBJECT_ID and card["partition"] == "example" and card["owner"] == {"ref": f"frontend:{OBJECT_ID}", "role": "item"}, "an item says its object, its partition and its owner")
    check(card["headPath"].endswith(f"{CARD_ITEM_ID}--dune/w6x0sample05.yaml") and len(card["headHash"]) == 64 and len(card["metaHash"]) == 64, "and the files to read and write: its item.yaml and its head version, each with its hash")
    check(by_id[ASSET_ITEM_ID]["objectId"] == "" and by_id[ASSET_ITEM_ID]["name"] == "stock", "an item of the asset folder belongs to no object")
    only = client.data("GET", "/model/item/list", dict(root, objectId=OBJECT_ID))["itemList"]
    check(len(only) == 2, "the items of one object")
    # what a maintenance run does: read the head, rewrite it with its hash as the condition
    head = client.data("POST", "/file/read", dict(root, pathList=[card["headPath"]]))["fileList"][0]
    rewritten = env.change_ok(vault_id, page_id, [{"op": "write", "path": card["headPath"], "text": head["text"] + "format: 2\n", "hashBase": card["headHash"]}])
    check(rewritten["fileList"][0]["path"] == card["headPath"], "an item is rewritten through the files the model names")
    limit_before = env.service.limit["itemListCountMax"]
    env.service.limit["itemListCountMax"] = 2
    check(client.get("/model/item/list", root)["data"]["limit"] == "itemListCountMax", "more items than one answer lists: -10")
    check(len(client.data("GET", "/model/item/list", dict(root, pathPrefix=".doc-page/asset"))["itemList"]) == 1, "a pathPrefix names fewer")
    env.service.limit["itemListCountMax"] = limit_before
    plain = client.data("GET", "/model/get", env.root(vault_id, page_id_plain))["model"]
    check(plain["entry"]["title"] == "Doc page" and plain["problemList"] == [], "a doc page as the vault makes it reads without a problem")


def local_workspace(env, vault_id, page_id, import_id):
    step("a workspace: a root folder of its own, mounting doc pages of its vault")
    client = env.client
    workspace = client.data("POST", "/workspace/create", {"vaultId": vault_id})["workspace"]
    workspace_id = workspace["workspaceId"]
    check(workspace["name"] == "Workspace" and workspace["mountList"] == [] and workspace["fileCount"] == 1, "made at once, with its workspace file")
    model = client.data("GET", "/model/get", env.root(vault_id, workspace_id))["model"]
    check(model["kind"] == "workspace" and model["workspaceFile"]["title"] == "Workspace" and model["problemList"] == [], "its model reads the workspace file")
    mounted = client.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [
        {"alias": "guide", "docPageId": page_id}, {"alias": "sample", "docPageId": import_id},
    ]})["workspace"]
    check([(one["alias"], one["docPageName"], one["isMain"]) for one in mounted["mountList"]] == [("guide", "Guide", True), ("sample", "Sample page", False)], "the mounts in their order, the first its main doc page")
    check(client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": page_id})["docPage"]["mountCount"] == 1, "a doc page counts the workspaces that mount it")
    held = client.post("/doc-page/delete", {"vaultId": vault_id, "docPageId": page_id})
    check(held["code"] == -2 and held["data"]["workspaceIdList"] == [workspace_id], "a mounted doc page is not removed: -2, with the workspaces that hold it")
    for mount_list, text in (
        ([{"alias": "a", "docPageId": page_id}, {"alias": "a", "docPageId": import_id}], "two mounts of one alias"),
        ([{"alias": "a", "docPageId": page_id}, {"alias": "b", "docPageId": page_id}], "a doc page mounted twice"),
        ([{"alias": "two words", "docPageId": page_id}], "an alias that is not one word"),
    ):
        check(client.post("/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": mount_list})["code"] == -1, f"refused: {text}")
    check(client.post("/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [{"alias": "x", "docPageId": "nosuchpage"}]})["code"] == -3, "a doc page that is none: -3")
    check(client.post("/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [{"alias": "x", "docPageId": workspace_id}]})["code"] == -3, "a workspace is no doc page to mount: -3")
    stale = client.post("/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [], "revisionBase": 0})
    check(stale["code"] == -2 and stale["data"]["mountRevision"] == 1, "a change of mounts that are no longer the latest: -2")
    one = client.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "revisionBase": 1, "mountList": [{"alias": "sample", "docPageId": import_id}]})["workspace"]
    check(len(one["mountList"]) == 1 and client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": page_id})["docPage"]["mountCount"] == 0, "a doc page taken out of the mounts is free again")
    second = client.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Second"})["workspace"]
    client.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": second["workspaceId"], "mountList": [{"alias": "s", "docPageId": import_id}]})
    check(client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": import_id})["docPage"]["mountCount"] == 2, "a doc page can be mounted by several workspaces")
    removed = client.data("POST", "/workspace/delete", {"vaultId": vault_id, "workspaceId": second["workspaceId"]})
    check(removed["action"]["kind"] == "rootRemove" and client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": import_id})["docPage"]["mountCount"] == 1, "a workspace removed frees what it mounted, at once")
    check(client.data("GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": second["workspaceId"]})["workspace"]["status"] == "removing", "and says so while its action runs")
    check(env.run_one()["status"] == "done" and client.get("/workspace/get", {"vaultId": vault_id, "workspaceId": second["workspaceId"]})["code"] == -3, "then it is gone")
    return workspace_id


def local_state(env, vault_id, guide_id):
    step("a doc page of several workspaces: each workspace has its own mount of it")
    client = env.client
    shared_id = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Shared"})["docPage"]["docPageId"]
    shared = {"vaultId": vault_id, "docPageId": shared_id}
    root = env.root(vault_id, shared_id)
    first_id = client.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "First"})["workspace"]["workspaceId"]
    second_id = client.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Second"})["workspace"]["workspaceId"]
    mount_guide = {"alias": "guide", "docPageId": guide_id}
    mount_shared = {"alias": "common", "docPageId": shared_id}

    def mount_set(workspace_id, mount_list):
        return client.post("/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": mount_list})

    def workspace_get(workspace_id):
        return client.data("GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": workspace_id})["workspace"]

    def page_get():
        return client.data("GET", "/doc-page/get", shared)["docPage"]

    def state_set(state):
        return client.post("/doc-page/state/set", dict(shared, state=state))

    def mount_of(workspace_id):
        return [(one["alias"], one["isMain"]) for one in workspace_get(workspace_id)["mountList"] if one["docPageId"] == shared_id]

    check(mount_set(first_id, [{"alias": "shared", "docPageId": shared_id}])["code"] == 0 and mount_set(second_id, [mount_guide, mount_shared])["code"] == 0, "two workspaces mount one doc page")
    check(page_get()["mountCount"] == 2, "the doc page counts two mounts, one per workspace")
    check(mount_of(first_id) == [("shared", True)] and mount_of(second_id) == [("common", False)], "each workspace mounts it under its own alias, at its own place")
    held = client.post("/doc-page/delete", shared)
    check(held["code"] == -2 and held["data"]["reason"] == "held" and sorted(held["data"]["workspaceIdList"]) == sorted([first_id, second_id]), "it is held by both: -2, with the two workspaces")
    revision_second = workspace_get(second_id)["mountRevision"]
    client.data("POST", "/workspace/delete", {"vaultId": vault_id, "workspaceId": first_id})
    check(env.run_one()["status"] == "done" and page_get()["mountCount"] == 1, "one of the workspaces removed: one mount less")
    second = workspace_get(second_id)
    check([one["alias"] for one in second["mountList"]] == ["guide", "common"] and second["mountRevision"] == revision_second, "the mounts of the other workspace are as they were")
    held = client.post("/doc-page/delete", shared)
    check(held["code"] == -2 and held["data"]["workspaceIdList"] == [second_id], "and it still holds the doc page")

    step("a doc page filed: active, archived, in the trash; its state kept as its history")
    check([one["id"] for one in client.data("GET", "/status")["docPageStateList"]] == ["active", "archived", "trashed"], "/status says the states of a doc page")
    page = page_get()
    check(page["state"] == "active" and [one["state"] for one in page["stateHistory"]] == ["active"], "a new doc page is active: the first entry of its history")
    entry = page["stateHistory"][0]
    check(entry["actor"] == {"userId": USER_ID_LOCAL, "clientInstanceId": ""} and re.match(r"^\d{8}_\d{8}\+00$", entry["time"]) is not None, "an entry says when and who")
    same = state_set("active")
    check(same["code"] == 0 and len(same["data"]["docPage"]["stateHistory"]) == 1, "the state it has already: nothing changes, no entry")
    check(state_set("gone")["code"] == -1 and state_set(None)["code"] == -1, "a state that is none: -1")
    check(client.post("/doc-page/state/set", {"vaultId": vault_id, "docPageId": second_id, "state": "archived"})["code"] == -3, "a workspace has no state: -3")
    held = state_set("trashed")
    check(held["code"] == -2 and held["data"] == {"reason": "held", "workspaceIdList": [second_id]} and page_get()["state"] == "active", "the trash is refused while a workspace mounts it: -2 held, with the workspaces")

    step("archived: kept and read, its files not changed, its mounts as they are")
    archived = client.data("POST", "/doc-page/state/set", dict(shared, state="archived"))["docPage"]
    check(archived["state"] == "archived" and [one["state"] for one in archived["stateHistory"]] == ["active", "archived"], "archived: the history has the change, newest last")
    check(archived["mountCount"] == 1 and mount_of(second_id) == [("common", False)], "the mount it has stays")
    vault = client.data("GET", "/vault/get", {"vaultId": vault_id})["vault"]
    check(vault["docPageArchivedCount"] == 1 and vault["docPageTrashedCount"] == 0 and vault["docPageCount"] == 3, "its vault counts it among its doc pages, and among the archived ones")
    refused = env.change(vault_id, shared_id, [{"op": "write", "path": "new.md", "text": "x"}])
    check(refused["code"] == -2 and refused["data"]["reason"] == "archived", "a change of its files: -2 archived")
    refused = client.post("/file/import", dict(root, uploadId=env.upload(page_sample_zip(), CONTENT_TYPE_ZIP)))
    check(refused["code"] == -2 and refused["data"]["reason"] == "archived", "an import into it: -2 archived")
    check_before = env.service.root_file_open_check
    env.service.root_file_open_check = lambda row: None
    late = env.change(vault_id, shared_id, [{"op": "write", "path": "late.md", "text": "x"}])
    env.service.root_file_open_check = check_before
    check(late["code"] == -2 and "late.md" not in env.path_list(vault_id, shared_id), "the write itself is conditional on the state: nothing is written even past the check before it")
    check(
        client.data("GET", "/file/get", dict(root, path="index.md"))["file"]["text"].startswith("# Shared")
        and client.data("GET", "/model/get", root)["model"]["entry"]["title"] == "Shared"
        and client.data("POST", "/file/url", dict(root, path="index.md"))["fileName"] == "index.md",
        "it is still read: its files, its model, a download",
    )
    client.data("POST", "/snapshot/create", root)
    row = env.run_one()
    check(row["status"] == "done", "a snapshot of it is still taken")
    snapshot_id = row["result"]["snapshotId"]
    refused = client.post("/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id})
    check(refused["code"] == -2 and refused["data"]["reason"] == "archived", "a restore into it: -2 archived")
    check(client.data("POST", "/doc-page/meta/set", dict(shared, note="kept for the record"))["docPage"]["note"] == "kept for the record", "its name and note are still set")
    check(mount_set(second_id, [mount_guide])["code"] == 0 and page_get()["mountCount"] == 0, "it is taken out of a workspace")
    check(mount_set(second_id, [mount_guide, mount_shared])["code"] == 0 and page_get()["mountCount"] == 1, "and an archived doc page is still mounted")
    mount_set(second_id, [mount_guide])
    active = client.data("POST", "/doc-page/state/set", dict(shared, state="active"))["docPage"]
    check(active["state"] == "active" and env.change(vault_id, shared_id, [{"op": "write", "path": "new.md", "text": "x"}])["code"] == 0, "unarchived: active again, and its files are changed again")

    step("trashed: its files not changed, not mounted, until it is restored or removed for good")
    trashed = client.data("POST", "/doc-page/state/set", dict(shared, state="trashed"))["docPage"]
    check(trashed["state"] == "trashed" and [one["state"] for one in trashed["stateHistory"]] == ["active", "archived", "active", "trashed"], "moved to the trash once no workspace mounts it")
    vault = client.data("GET", "/vault/get", {"vaultId": vault_id})["vault"]
    check(vault["docPageTrashedCount"] == 1 and vault["docPageArchivedCount"] == 0 and vault["docPageCount"] == 3, "its vault counts it among its doc pages, and among the trashed ones")
    check(next(one for one in client.data("GET", "/overview")["docPageList"] if one["docPageId"] == shared_id)["state"] == "trashed", "the overview says the state of every doc page")
    refused = env.change(vault_id, shared_id, [{"op": "write", "path": "more.md", "text": "x"}])
    check(refused["code"] == -2 and refused["data"]["reason"] == "trashed", "a change of its files: -2 trashed")
    refused = client.post("/file/import", dict(root, uploadId=env.upload(page_sample_zip(), CONTENT_TYPE_ZIP)))
    check(refused["code"] == -2 and refused["data"]["reason"] == "trashed", "an import into it: -2 trashed")
    refused = client.post("/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id})
    check(refused["code"] == -2 and refused["data"]["reason"] == "trashed", "a restore into it: -2 trashed")
    revision_second = workspace_get(second_id)["mountRevision"]
    refused = mount_set(second_id, [mount_guide, mount_shared])
    check(refused["code"] == -2 and refused["data"] == {"reason": "trashed", "docPageIdList": [shared_id]}, "a workspace does not mount it: -2 trashed, with the doc page")
    second = workspace_get(second_id)
    check([one["alias"] for one in second["mountList"]] == ["guide"] and second["mountRevision"] == revision_second and page_get()["mountCount"] == 0, "and nothing of the mounts was written")
    check(client.get("/file/list", root)["code"] == 0, "it is still read")
    limit_before = env.service.limit["docPageCountMax"]
    env.service.limit["docPageCountMax"] = 3
    refused = client.post("/doc-page/create", {"vaultId": vault_id})
    check(refused["code"] == -10 and refused["data"]["limit"] == "docPageCountMax", "a doc page in the trash still counts for the limit of its vault: -10")
    env.service.limit["docPageCountMax"] = limit_before
    restored = state_set("archived")
    check(restored["code"] == 0 and restored["data"]["docPage"]["state"] == "archived", "restored by setting it archived, or active")
    started = client.data("POST", "/snapshot/create", root)
    busy = state_set("active")
    check(busy["code"] == -2 and busy["data"]["reason"] == "busy" and busy["data"]["actionId"] == started["action"]["actionId"], "while an action works on it, its state is not set: -2 busy")
    snapshot_second_id = env.run_one()["result"]["snapshotId"]
    # another page sets the state between the read and the write of this one
    patch_before = env.service.root_state_patch
    history_count = len(page_get()["stateHistory"])

    def patch_late(ctx, row, state):
        env.service.root_state_patch = patch_before
        state_set("active")
        return patch_before(ctx, row, state)

    env.service.root_state_patch = patch_late
    late = state_set("trashed")
    page = page_get()
    check(late["code"] == -2 and late["data"]["reason"] == "changed" and page["state"] == "active" and len(page["stateHistory"]) == history_count + 1, "two changes of its state at once: the later one is -2 changed, and no entry is lost")
    _status, answer = env.service.request("POST", "/doc-page/state/set", {}, dict(shared, state="archived", timeZone="+09"), client.claims, {"X-Client-Instance-Id": "tab0000000000001"})
    entry = answer["data"]["docPage"]["stateHistory"][-1]
    check(entry["state"] == "archived" and entry["actor"]["clientInstanceId"] == "tab0000000000001" and entry["time"].endswith("+09"), "an entry says the running page that asked, and its time in the zone asked")
    for index in range(52):
        state_set("active" if index % 2 == 0 else "archived")
    page = page_get()
    check(len(page["stateHistory"]) == 50 and page["stateHistory"][-1]["state"] == page["state"] == "archived", "the history keeps its latest 50 entries; the last one is what it is now")

    step("a doc page is removed for good from any state")
    state_set("trashed")
    removing = client.data("POST", "/doc-page/delete", shared)
    check(removing["action"]["kind"] == "rootRemove", "one in the trash is removed")
    late = state_set("active")
    check(late["code"] == -2 and late["data"]["reason"] == "removing", "while it is removed, its state is not set: -2 removing")
    check(env.run_one()["status"] == "done" and client.get("/doc-page/get", shared)["code"] == -3, "then it is gone")
    old_id = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Old"})["docPage"]["docPageId"]
    client.data("POST", "/doc-page/state/set", {"vaultId": vault_id, "docPageId": old_id, "state": "archived"})
    client.data("POST", "/doc-page/delete", {"vaultId": vault_id, "docPageId": old_id})
    check(env.run_one()["status"] == "done" and client.get("/doc-page/get", {"vaultId": vault_id, "docPageId": old_id})["code"] == -3, "an archived one too")
    # what this item made is taken away: the items after it count what the vault holds
    client.data("POST", "/workspace/delete", {"vaultId": vault_id, "workspaceId": second_id})
    check(env.run_one()["status"] == "done" and client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": guide_id})["docPage"]["mountCount"] == 0, "the second workspace is removed, and what it mounted is free")
    for one in (snapshot_id, snapshot_second_id):
        client.data("POST", "/snapshot/delete", {"vaultId": vault_id, "snapshotId": one})
    env.bucket_transfer.delete(env.bucket_transfer.key_list())


def local_snapshot(env, vault_id, page_id, workspace_id):
    step("a snapshot: the files of a root at one moment, kept as one zip")
    client = env.client
    root = env.root(vault_id, page_id)
    path_before_list = sorted(env.path_list(vault_id, page_id))
    revision = client.data("GET", "/file/list", root)["revision"]
    started = client.data("POST", "/snapshot/create", dict(root, note="before the change"))
    check(started["action"]["kind"] == "snapshotCreate", "a snapshot is an action")
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["fileCount"] == len(path_before_list), f"the action is done ({row.get('message')})")
    snapshot_id = row["result"]["snapshotId"]
    snapshot = client.data("GET", "/snapshot/get", {"vaultId": vault_id, "snapshotId": snapshot_id})["snapshot"]
    check(snapshot["source"] == {"rootId": page_id, "kind": "docPage", "name": "Sample page", "revision": revision} and snapshot["note"] == "before the change", "it remembers the root it was taken of, and at which revision")
    check(snapshot["zipSize"] > 0 and snapshot["isSourceThere"] is True, "and its size")
    top = client.data("GET", "/snapshot/file/list", {"vaultId": vault_id, "snapshotId": snapshot_id})["itemList"]
    check([one["name"] for one in top] == [".doc-page", "guide", "image", "index.md"], "its files, one folder at a time")
    below = client.data("GET", "/snapshot/file/list", {"vaultId": vault_id, "snapshotId": snapshot_id, "path": "guide"})["itemList"]
    check([one["name"] for one in below] == ["install.md", "use.md", "名前.md"] and len(below[0]["hash"]) == 64, "a folder further down, each file with its hash")
    check(client.get("/snapshot/file/list", {"vaultId": vault_id, "snapshotId": snapshot_id, "path": "nowhere"})["code"] == -3, "a folder it has not: -3")
    url = client.data("POST", "/snapshot/url", {"vaultId": vault_id, "snapshotId": snapshot_id})
    check(url["fileName"] == f"Sample-page-{snapshot_id}.zip" and url["size"] == snapshot["zipSize"], "its zip can be downloaded")
    zip_key = next(key for key in env.bucket.key_list() if key.endswith("tree.zip"))
    with zipfile.ZipFile(io.BytesIO(env.bucket.get(zip_key))) as zip_file:
        check(sorted(zip_file.namelist()) == path_before_list and zip_file.read("image/dot.png") == PNG_BYTES, "the zip holds every file at its path: a folder a desk can open")

    step("a snapshot restored: the root made to hold what the snapshot holds")
    env.change_ok(vault_id, page_id, [{"op": "delete", "path": "guide"}, {"op": "write", "path": "index.md", "text": "changed\n"}, {"op": "write", "path": "new.md", "text": "new\n"}])
    restoring = client.data("POST", "/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id})
    check(restoring["action"]["kind"] == "snapshotRestore", "a restore is an action")
    blocked = client.post("/snapshot/delete", {"vaultId": vault_id, "snapshotId": snapshot_id})
    check(blocked["code"] == -2 and blocked["data"]["actionId"] == restoring["action"]["actionId"], "a snapshot an action restores from is not removed meanwhile")
    row = env.run_one()
    check(row["status"] == "done" and sorted(env.path_list(vault_id, page_id)) == path_before_list, "the root holds the files of the snapshot again, and no other")
    check(client.data("GET", "/file/get", dict(root, path="index.md"))["file"]["text"].startswith("# Sample page"), "each with what it held")
    check(client.data("GET", "/snapshot/list", {"vaultId": vault_id, "rootId": page_id})["snapshotList"][0]["snapshotId"] == snapshot_id, "the snapshots of one root")
    check(client.post("/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id, "rootId": workspace_id})["code"] == -1, "a snapshot of a doc page does not fill a workspace: -1")
    client.data("POST", "/snapshot/create", env.root(vault_id, workspace_id))
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["fileCount"] == 1, "a workspace has snapshots too")
    client.data("POST", "/snapshot/delete", {"vaultId": vault_id, "snapshotId": row["result"]["snapshotId"]})

    step("a snapshot stands alone: its root may be removed")
    copy = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Copy", "scaffold": "empty"})["docPage"]
    client.data("POST", "/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id, "rootId": copy["docPageId"]})
    check(env.run_one()["status"] == "done" and sorted(env.path_list(vault_id, copy["docPageId"])) == path_before_list, "it fills another doc page: a copy of the first")
    client.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [{"alias": "copy", "docPageId": copy["docPageId"]}]})
    client.data("POST", "/doc-page/delete", {"vaultId": vault_id, "docPageId": page_id})
    check(env.run_one()["status"] == "done", "the doc page it was taken of is removed")
    snapshot = client.data("GET", "/snapshot/get", {"vaultId": vault_id, "snapshotId": snapshot_id})["snapshot"]
    check(snapshot["isSourceThere"] is False and snapshot["source"]["name"] == "Sample page" and snapshot["fileCount"] == len(path_before_list), "the snapshot stays whole, remembering it")
    check(client.post("/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id})["code"] == -3, "with its root gone, a restore names the root to fill: -3 without")
    check(client.data("POST", "/snapshot/meta/set", {"vaultId": vault_id, "snapshotId": snapshot_id, "note": "kept"})["snapshot"]["note"] == "kept", "its note is set")
    limit_before = env.service.limit["snapshotCountMax"]
    env.service.limit["snapshotCountMax"] = 1
    refused = client.post("/snapshot/create", env.root(vault_id, copy["docPageId"]))
    check(refused["code"] == -10 and refused["data"]["limit"] == "snapshotCountMax", "more snapshots than a vault holds: -10")
    env.service.limit["snapshotCountMax"] = limit_before


def local_bucket_keys(env, vault_id):
    step("the buckets: the user id, the vault, then one prefix per kind of resource; no key holds a name")
    key_list = env.bucket.key_list()
    kind_set = set()
    for key in key_list:
        part_list = key.split("/")
        check(part_list[:3] == [USER_ID_LOCAL, "vault", vault_id], f"{'/'.join(part_list[3:])} lies below the user id and the vault")
        kind_set.add(part_list[3])
        if part_list[3] in ("doc-page", "workspace"):
            if not (len(part_list) == 7 and part_list[5] == "file" and part_list[6].isalnum()):
                raise TestFail(f"the key of a file is {{kind}}/{{rootId}}/file/{{dataId}}: {key}")
    check(kind_set == {"doc-page", "workspace", "snapshot"}, f"the kinds: {sorted(kind_set)}")
    check(not any("index.md" in key or "guide" in key or "Sample" in key for key in key_list), "no key holds a path or a name of what it keeps")
    pk_set = {key[0].split("#")[0] for key in env.db.row_by_key}
    check(pk_set == {"u", "f", "a"}, "the rows: what the account holds, the files of each root in a partition of their own, the actions")
    check(all(key[0].split("#")[1] == USER_ID_LOCAL for key in env.db.row_by_key), "every row is below the user id")
    file_key_list = [key for key in env.db.row_by_key if key[0].startswith("f#")]
    check(all(row_key[1] == env.db.row_by_key[row_key]["path"] for row_key in file_key_list), "the sort key of a file is its path")
    object_count = len([key for key in key_list if key.split("/")[5:6] == ["file"]])
    check(object_count == len(file_key_list), "one object per file row, no more")


def local_account_apart(env, vault_id, page_id):
    step("accounts: nothing of another account is seen")
    client = env.client
    other = Client(env.service, claims_local_build(USER_ID_OTHER))
    overview = other.data("GET", "/overview")
    check([one["isDefault"] for one in overview["vaultList"]] == [True] and overview["docPageList"] == [] and overview["actionList"] == [], "another account starts with its default vault, and nothing else")
    check(other.get("/vault/get", {"vaultId": vault_id})["code"] == -3, "a vault of another account is not found")
    check(other.get("/file/list", env.root(vault_id, page_id))["code"] == -3, "nor a file of it")
    vault = other.data("POST", "/vault/create")["vault"]
    check(vault["name"] == "Vault" and other.data("POST", "/vault/delete", {"vaultId": vault["vaultId"]}) == {}, "it has vaults of its own")
    check(len(client.data("GET", "/vault/list")["vaultList"]) == 3, "the first account still has its own")


def local_action(env, vault_id, page_id):
    step("actions: listed, limited, ended when their worker is gone")
    client, service, runner = env.client, env.service, env.runner
    action_list = client.data("GET", "/action/list", {"limit": 3})
    check(len(action_list["actionList"]) == 3 and action_list["actionCount"] > 3, "the latest actions first, as many as asked")
    action = client.data("GET", "/action/get", {"actionId": action_list["actionList"][0]["actionId"]})["action"]
    check(action["target"]["kind"] == "root" and action["durationMs"] >= 0 and len(action["logList"]) >= 1, "an action says what it worked on, and keeps its log")
    overview = client.data("GET", "/overview")
    target = next(one for one in overview["docPageList"] if one["name"] == "Guide")
    root = env.root(vault_id, target["docPageId"])
    limit_before = service.limit["actionOpenCountMax"]
    service.limit["actionOpenCountMax"] = 1
    client.data("POST", "/snapshot/create", root)
    copy = next(one for one in overview["docPageList"] if one["name"] == "Copy")
    refused = client.post("/snapshot/create", env.root(vault_id, copy["docPageId"]))
    check(refused["code"] == -10 and refused["data"]["limit"] == "actionOpenCountMax", "more open actions than allowed: -10")
    service.limit["actionOpenCountMax"] = limit_before
    # the worker never comes: the action is ended once it is older than a worker lives
    runner.queue.clear()
    time_real = service.time_ms_get
    service.time_ms_get = lambda: time_real() + (service.config["actionTimeoutSec"] + 5) * 1000
    overview = client.data("GET", "/overview")
    check(overview["actionList"][0]["status"] == "failed" and "did not end in time" in overview["actionList"][0]["message"], "an action left open is ended as failed")
    check(next(one for one in overview["docPageList"] if one["name"] == "Guide")["actionIdActive"] == "", "its root is free again")
    service.time_ms_get = time_real
    check(env.change(vault_id, target["docPageId"], [{"op": "write", "path": "after.md", "text": "x"}])["code"] == 0, "and is written again")
    env.change_ok(vault_id, target["docPageId"], [{"op": "delete", "path": "after.md"}])
    removed = client.data("POST", "/action/clear")["removedCount"]
    check(removed > 0 and client.data("GET", "/action/list")["actionList"] == [], "the ended actions are cleared, what they made stays")


def local_maintain(env, vault_id, page_id):
    step("the maintenance door: the same routes asked as an account, by whoever runs the backend")
    service = env.service
    _status, answer = service.request_as(USER_ID_LOCAL, "GET", "/overview", {})
    check(answer["code"] == 0 and len(answer["data"]["vaultList"]) == 3, "a route of the contract, as the account named, without a session")
    _status, answer = service.request_as("", "GET", "/overview", {})
    check(answer["code"] == -1, "a route about an account, with no account named: -1")
    _status, answer = service.request_as("", "GET", "/maintain/account/list", {})
    check(answer["code"] == 0 and answer["data"]["accountList"] == [
        {"userId": USER_ID_LOCAL, "vaultCount": 3, "rootCount": 3, "snapshotCount": 1},
        {"userId": USER_ID_OTHER, "vaultCount": 1, "rootCount": 0, "snapshotCount": 0},
    ], "the accounts that hold something, with how much")
    guide_id = next(one["docPageId"] for one in env.client.data("GET", "/doc-page/list", {"vaultId": vault_id})["docPageList"] if one["name"] == "Guide")
    args = env.root(vault_id, guide_id)
    _status, answer = service.request_as(USER_ID_LOCAL, "GET", "/maintain/root/check", args)
    check(answer["code"] == 0 and answer["data"]["check"]["isCounterRight"] and answer["data"]["check"]["orphanCount"] == 0 and answer["data"]["check"]["missingList"] == [], "a root that is whole: every row has its bytes, no bytes without a row, the counters right")
    # what a write that died halfway leaves: bytes no row names, a counter that is off
    env.bucket.put(f"{USER_ID_LOCAL}/vault/{vault_id}/doc-page/{guide_id}/file/orphan0000000001", b"left behind", "text/plain")
    row_key = (f"u#{USER_ID_LOCAL}", f"root#{vault_id}#{guide_id}")
    env.db.row_by_key[row_key]["fileCount"] += 7
    _status, answer = service.request_as(USER_ID_LOCAL, "GET", "/maintain/root/check", args)
    found = answer["data"]["check"]
    check(found["orphanCount"] == 1 and found["orphanSize"] == 11 and found["isCounterRight"] is False, "bytes no row names and a counter that is off are found")
    _status, answer = service.request_as(USER_ID_LOCAL, "POST", "/maintain/root/repair", args)
    check(answer["code"] == 0 and answer["data"]["removedCount"] == 1, "and repaired")
    _status, answer = service.request_as(USER_ID_LOCAL, "GET", "/maintain/root/check", args)
    check(answer["data"]["check"]["orphanCount"] == 0 and answer["data"]["check"]["isCounterRight"], "the root is whole again")
    _status, answer = service.request_as("", "GET", "/maintain/root/check", args)
    check(answer["code"] == -1, "a check names the account it is of")

    step("the door in lambda: one handler for a request of a page, an action of the worker, a request of the maintenance door")
    import json

    from lambda_door_util import door_build

    handler = door_build(lambda: service)
    answer = handler({"kind": "maintain", "userId": USER_ID_LOCAL, "method": "GET", "path": "/vault/list", "args": {}}, None)
    check(answer["code"] == 0 and len(answer["data"]["vaultList"]) == 3, "a maintenance event is answered with the answer of the service itself")
    event = {"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": claims_local_build()}}}, "rawPath": "/vault/list", "headers": {"Accept-Encoding": "gzip"}}
    response = handler(event, None)
    check(response["statusCode"] == 200 and json.loads(response["body"])["code"] == 0, "an event of api gateway is one request, answered in the response format")
    response = handler(dict(event, rawPath="/maintain/account/list"), None)
    check(response["statusCode"] == 403 and json.loads(response["body"])["data"]["reason"] == "maintainDoorOnly", "a route of the maintenance door asked over the api: 403")
    response = handler({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/vault/create", "body": "{not json", "headers": {}}, None)
    check(response["statusCode"] == 400 and json.loads(response["body"])["code"] == -1, "a body that is not json: 400, in the response format")
    answer = handler({"kind": "action", "userId": USER_ID_LOCAL, "actionId": "nosuchaction"}, None)
    check(answer == {"code": 0, "data": {"status": "", "isRun": False}}, "an action event of an action that is none does nothing")


def local_remove(env, vault_id):
    step("removal: a vault goes last, after what it holds")
    client = env.client
    held = client.post("/vault/delete", {"vaultId": vault_id})
    check(held["code"] == -2 and held["data"]["docPageCount"] == 2 and held["data"]["workspaceCount"] == 1 and held["data"]["snapshotCount"] == 1, "a vault that holds something is not removed: -2, with what it holds")
    overview = client.data("GET", "/overview")
    for workspace in overview["workspaceList"]:
        client.data("POST", "/workspace/delete", {"vaultId": vault_id, "workspaceId": workspace["workspaceId"]})
    for page in overview["docPageList"]:
        check(client.data("POST", "/doc-page/delete", {"vaultId": vault_id, "docPageId": page["docPageId"]})["action"]["kind"] == "rootRemove", f"the doc page {page['name']} is removed")
    check(all(row["status"] == "done" for row in env.runner.run_all()), "the removals are done")
    for snapshot in overview["snapshotList"]:
        check(client.data("POST", "/snapshot/delete", {"vaultId": vault_id, "snapshotId": snapshot["snapshotId"]}) == {}, "a snapshot is removed")
    check(env.bucket.key_list() == [], "the data bucket is empty again")
    for vault in client.data("GET", "/vault/list")["vaultList"]:
        if not vault["isDefault"]:
            check(client.data("POST", "/vault/delete", {"vaultId": vault["vaultId"]}) == {}, f"the vault {vault['name']} is removed")
    client.data("POST", "/action/clear")
    account = client.data("GET", "/account")["account"]
    check(account["vaultCount"] == 1 and account["docPageCount"] == 0 and account["size"] == 0, "the account holds its default vault and nothing else")
    for user_id in (USER_ID_LOCAL, USER_ID_OTHER):
        env.service.request_as(user_id, "POST", "/maintain/account/remove", {})
    check(env.db.row_by_key == {}, "the accounts removed whole at the maintenance door, the table is empty")


def test_template():
    env = Env()
    client, service = env.client, env.service
    owner_pk = f"u#{USER_ID_LOCAL}"

    step("a template: a workspace with the doc pages it mounts, frozen")
    vault_id = client.data("GET", "/overview")["account"]["vaultIdDefault"]
    page_id = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Reading", "scaffold": "empty"})["docPage"]["docPageId"]
    file_dict = dict(page_sample_file_dict(), **page_storage_file_dict())
    client.data("POST", "/file/import", env.root(vault_id, page_id, uploadId=env.upload(page_sample_zip("reading", file_dict), CONTENT_TYPE_ZIP)))
    check(env.run_one()["status"] == "done", "a doc page with a remote storage point and a partition bound to it is in the vault")
    plain_id = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]["docPageId"]
    workspace_id = client.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Reading room"})["workspace"]["workspaceId"]
    env.change_ok(vault_id, workspace_id, [{"op": "write", "path": path, "text": text} for path, text in workspace_storage_file_dict().items()])
    client.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [
        {"alias": "reading", "docPageId": page_id}, {"alias": "guide", "docPageId": plain_id},
    ]})
    workspace_root = env.root(vault_id, workspace_id)
    checked = client.data("GET", "/template/check", workspace_root)["check"]
    check([one["key"] for one in checked["rootList"]] == ["workspace", "reading", "guide"], "the check of a root says what a template of it would hold: the workspace, then its doc pages by their aliases")
    fate_by_partition = {one["partition"]: one["fate"] for one in checked["partitionList"]}
    check(fate_by_partition == {"example": "copied", PARTITION_REMOTE: "ownSpace"}, "and what becomes of each partition: one of files is copied, one at a remote point starts empty at a space of the instance")
    check(checked["copiedItemCount"] == 1 and checked["ownSpaceCount"] == 2 and checked["problemList"] == [], "one item is copied, two remote points get a space, nothing is in the way")
    made = client.data("POST", "/template/create", dict(workspace_root, name="Reading room kit", says="A reading list to keep, with its guide."))
    template_id = made["template"]["templateId"]
    check(made["template"]["version"] == 0 and made["template"]["access"]["use"]["audience"] == "owner", "a template is made at once: not frozen yet, its owner's alone")
    refused = client.post("/template/instantiate", {"templateId": template_id})
    check(refused["code"] == -2 and refused["data"]["reason"] == "notFrozen", "no instance of a template that has no version yet: -2")
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["version"] == 1 and row["result"]["rootCount"] == 3, f"its first version is frozen by an action ({row.get('message')})")
    template = client.data("GET", "/template/get", {"templateId": template_id})["template"]
    version = template["versionList"][0]
    check(template["version"] == 1 and template["kind"] == "workspace" and template["isOwn"] and template["source"]["rootId"] == workspace_id, "the template says its head version, its kind and what it was frozen of")
    check([(one["index"], one["kind"], one["alias"]) for one in version["rootList"]] == [(0, "workspace", ""), (1, "docPage", "reading"), (2, "docPage", "guide")], "a version lists its roots, the main one first")
    check(version["check"]["ownSpaceCount"] == 2 and version["fileCount"] == sum(one["fileCount"] for one in version["rootList"]), "and keeps the check of what was frozen")
    key_list = sorted(key for key in env.bucket.key_list() if "/template/" in key)
    check(key_list == [f"{USER_ID_LOCAL}/template/{template_id}/version/1/root/{index}/tree.zip" for index in range(3)], "a version is one zip per root, below a prefix of the template: no key holds a name")
    with zipfile.ZipFile(io.BytesIO(env.bucket.get(key_list[1]))) as zip_file:
        check(f"{OBJECT_DIR}/item/{PARTITION_REMOTE}/partition.yaml" in zip_file.namelist() and "index.md" in zip_file.namelist(), "the zip of a doc page holds its files, the bind of the remote partition among them")
    env.change_ok(vault_id, page_id, [{"op": "write", "path": "index.md", "text": "# Reading\n\nChanged after the freeze.\n"}])
    check(client.data("GET", "/overview")["templateList"][0]["templateId"] == template_id, "the overview lists the templates of the account")

    step("an instance: roots of the account that asked, which say where they came from")
    made = client.data("POST", "/template/instantiate", {"templateId": template_id, "name": "My reading room"})
    instance_id = made["instance"]["instanceId"]
    check(made["workspace"]["workspaceId"] == instance_id and made["workspace"]["actionIdActive"] == made["action"]["actionId"], "its main root is made at once, held by the action that fills it")
    check(env.change(vault_id, instance_id, [{"op": "write", "path": "a.md", "text": "x"}])["data"]["reason"] == "busy", "nothing writes it meanwhile: -2 busy")
    row = env.run_one()
    check(row["status"] == "done" and len(row["result"]["docPageIdList"]) == 2, f"the instance is made ({row.get('message')})")
    workspace = client.data("GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": instance_id})["workspace"]
    check([(one["alias"], one["isMain"]) for one in workspace["mountList"]] == [("reading", True), ("guide", False)], "a workspace mounts its doc pages under the aliases of the template")
    check(workspace["from"]["templateId"] == template_id and workspace["from"]["version"] == 1 and workspace["from"]["instanceId"] == instance_id, "and says the template and the version it was made of")
    page_new_id = workspace["mountList"][0]["docPageId"]
    page_new = client.data("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": page_new_id})["docPage"]
    check(page_new["mountCount"] == 1 and page_new["from"]["instanceId"] == instance_id and page_new["actionIdActive"] == "" and page_new["state"] == "active", "its doc pages are doc pages like any other: mounted once, active, free, saying the instance they were made with")
    check(sorted(env.path_list(vault_id, page_new_id)) == sorted(file_dict), "a doc page of the instance holds the files the template froze")
    text = client.data("GET", "/file/get", env.root(vault_id, page_new_id, path="index.md"))["file"]["text"]
    check(text == file_dict["index.md"], "as they were frozen, not as their source is now")
    text = client.data("GET", "/file/get", env.root(vault_id, page_new_id, path=f"{OBJECT_DIR}/item/example/{CARD_ITEM_ID}--dune/{'w6x0sample05'}.yaml"))["file"]["text"]
    check("Dune" in text, "the items of a partition of files are copied")

    step("where an instance keeps its items: every remote point at a space of its own")
    storage_text = client.data("GET", "/file/get", env.root(vault_id, page_new_id, path=".doc-page/asset-storage.yaml"))["file"]["text"]
    space_page = f"{STORAGE_POINT_ID}-{instance_id}"
    check(f"space: {space_page}" in storage_text and STORAGE_URL in storage_text and "frontend:w6x0sample10" in storage_text, "the storage point of the doc page is written with a space of this instance; where it is reached and who signs in are as the template said")
    check(storage_text.startswith("# The storage points of this doc page.") and "pack-small" in storage_text, "the head of the file and its other points are kept")
    storage_text = client.data("GET", "/file/get", env.root(vault_id, instance_id, path=".doc-workspace/asset-storage.yaml"))["file"]["text"]
    space_workspace = f"{WORKSPACE_POINT_SPACE}-{instance_id}"
    check(f"space: {space_workspace}" in storage_text, "a point that named a space keeps that name, with the id of the instance")
    bind_text = client.data("GET", "/file/get", env.root(vault_id, page_new_id, path=f"{OBJECT_DIR}/item/{PARTITION_REMOTE}/partition.yaml"))["file"]["text"]
    check(bind_text == file_dict[f"{OBJECT_DIR}/item/{PARTITION_REMOTE}/partition.yaml"], "the bind of the partition is as it was: the same point, now at another space")
    storage_list = workspace["from"]["storageList"]
    check(
        sorted((one["pointId"], one["space"], one["spaceTemplate"], one["rootId"]) for one in storage_list)
        == sorted([(STORAGE_POINT_ID, space_page, STORAGE_POINT_ID, page_new_id), (WORKSPACE_POINT_ID, space_workspace, WORKSPACE_POINT_SPACE, instance_id)]),
        "the instance says which space each of its points was given",
    )
    source_text = client.data("GET", "/file/get", env.root(vault_id, page_id, path=".doc-page/asset-storage.yaml"))["file"]["text"]
    check("space:" not in source_text, "what the template was frozen of is not touched")
    instance_list = client.data("GET", "/instance/list")["instanceList"]
    check(len(instance_list) == 1 and [one["alias"] for one in instance_list[0]["docPageList"]] == ["reading", "guide"], "the instances of the account are listed, each with its doc pages")
    account = client.data("GET", "/account")["account"]
    check(account["templateCount"] == 1 and account["instanceCount"] == 1, "the account says how many templates and instances it holds")

    step("how many: an account holds as many instances of a template as it may")
    refused = client.post("/template/instantiate", {"templateId": template_id})
    check(refused["code"] == -10 and refused["data"] == {"limit": "instanceCountMax", "instanceCount": 1, "instanceCountMax": 1}, "one more than it may hold: -10 instanceCountMax")
    client.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "owner", "instanceCountMax": 2}})
    usage = client.data("GET", "/template/get", {"templateId": template_id})["template"]["usage"]
    check(usage == {"isAllowed": True, "reason": "", "instanceCount": 1, "instanceCountMax": 2}, "the template says how many: its usage is counted from the roots of the account")
    made = client.data("POST", "/template/instantiate", {"templateId": template_id})
    check(env.run_one()["status"] == "done" and made["workspace"]["name"] == "Reading room kit", "a second instance, named after the template")
    second_id = made["instance"]["instanceId"]
    client.data("POST", "/workspace/delete", {"vaultId": vault_id, "workspaceId": second_id})
    env.run_one()
    usage = client.data("GET", "/template/get", {"templateId": template_id})["template"]["usage"]
    check(usage["instanceCount"] == 1, "a removed instance no longer counts: nothing is kept beside the roots")

    step("whom a template is offered to: its audience, the catalogue, the level system")
    other = Client(service, claims_local_build(USER_ID_OTHER, [ROLE_USER]))
    check(other.data("GET", "/template/list")["templateList"] == [] and other.get("/template/get", {"templateId": template_id})["code"] == -3, "a template of its owner alone is no such thing to another account")
    section = {"serviceByName": {"vault": {"use": [{"role": ROLE_USER}, {"role": ROLE_LOCAL, "isMfaRequired": True}], "system": [{"role": ROLE_LOCAL, "isMfaRequired": True}]}}}
    service.shared_config = SharedConfig(section_reader_static({SECTION_ACCESS: section}))
    user_template = other.data("POST", "/template/create", {"vaultId": other.data("GET", "/overview")["account"]["vaultIdDefault"], "rootId": other.data("POST", "/doc-page/create", {"name": "Notes"})["docPage"]["docPageId"]})["template"]
    check(env.run_one()["status"] == "done" and user_template["kind"] == "docPage", "any account makes templates of its own roots: here of one doc page")
    refused = other.post("/template/access/set", {"templateId": user_template["templateId"], "use": {"audience": "account"}})
    check(refused["code"] == -8 and refused["data"]["level"] == "system", "offering one to other accounts changes what they find: it asks for the level system (-8)")
    offered = client.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "member", "memberList": ["Someone@Example.com"], "roleList": ["reader"], "instanceCountMax": 1}})["template"]
    check(offered["access"]["use"]["memberList"] == ["someone@example.com"] and [one["audience"] for one in offered["access"]["useHistory"]] == ["owner", "member"], "the audience of a template is kept as its history")
    check(env.db.get("t#catalogue", template_id) == {"pk": "t#catalogue", "sk": template_id, "templateId": template_id, "ownerId": USER_ID_LOCAL}, "a template offered to others has a pointer in the catalogue: the template itself stays a row of its owner")
    check(other.data("GET", "/template/list")["templateList"][0]["templateId"] == user_template["templateId"] and len(other.data("GET", "/template/list")["templateList"]) == 1, "an account that is not of its audience does not find it")
    env.user_by_id[USER_ID_OTHER]["email"] = "someone@example.com"
    listed = other.data("GET", "/template/list")["templateList"]
    theirs = next(one for one in listed if one["templateId"] == template_id)
    check(not theirs["isOwn"] and theirs["owner"]["userId"] == USER_ID_LOCAL and theirs["usage"]["isAllowed"], "a listed account finds it, with who offers it")
    check(theirs["source"] is None and theirs["access"]["use"]["memberList"] == [] and len(theirs["versionList"]) == 1 and theirs["note"] == "", "and not what is its owner's: what it was frozen of, who else is listed")
    env.user_by_id[USER_ID_OTHER]["email"] = ""
    reader = Client(service, claims_local_build(USER_ID_OTHER, [ROLE_USER, "reader"]))
    check(any(one["templateId"] == template_id for one in reader.data("GET", "/template/list")["templateList"]), "an account holding a listed role finds it too")
    for route in ("/template/meta/set", "/template/access/set", "/template/delete", "/template/version/create"):
        check(reader.post(route, {"templateId": template_id, "name": "x", "use": {"audience": "owner"}})["code"] == -3, f"{route} of a template of another account: -3")

    step("an instance in another account: its own roots, its own spaces")
    made = reader.data("POST", "/template/instantiate", {"templateId": template_id})
    row = env.run_one()
    other_id = made["instance"]["instanceId"]
    check(row["status"] == "done" and made["workspace"]["from"]["ownerId"] == USER_ID_LOCAL, f"an account of the audience makes an instance in its default vault ({row.get('message')})")
    other_vault_id = made["instance"]["vaultId"]
    other_workspace = reader.data("GET", "/workspace/get", {"vaultId": other_vault_id, "workspaceId": other_id})["workspace"]
    storage_text = reader.data("GET", "/file/get", {"vaultId": other_vault_id, "rootId": other_workspace["mountList"][0]["docPageId"], "path": ".doc-page/asset-storage.yaml"})["file"]["text"]
    check(f"space: {STORAGE_POINT_ID}-{other_id}" in storage_text and space_page not in storage_text, "its storage point has a space of its own: two instances never share one")
    check(all(key.startswith(f"{USER_ID_OTHER}/vault/{other_vault_id}/") for key in env.bucket.key_list() if key.startswith(USER_ID_OTHER) and "/template/" not in key), "its files are objects of that account, below its own vault")
    check(client.get("/workspace/get", {"vaultId": other_vault_id, "workspaceId": other_id})["code"] == -3, "the owner of the template sees nothing of it")
    check(reader.post("/template/instantiate", {"templateId": template_id})["data"]["limit"] == "instanceCountMax", "the account holds as many as the template lets one account hold: -10")

    step("an allowance of an account: what an account admin gave it beside what the template offers")
    env.user_by_id[USER_ID_OTHER]["allowance"] = {f"template/{template_id}": {"instanceCountMax": 2}}
    check(reader.data("GET", "/template/get", {"templateId": template_id})["template"]["usage"]["instanceCountMax"] == 2, "an allowance of the account says its own number for this template")
    env.user_by_id[USER_ID_OTHER]["allowance"] = {"template/*": {"isAllowed": False}}
    check(reader.get("/template/get", {"templateId": template_id})["code"] == -3 and reader.post("/template/instantiate", {"templateId": template_id})["code"] == -3, "an allowance that says no takes a template away from one account")
    env.user_by_id[USER_ID_OTHER]["allowance"] = {f"template/{template_id}": {"isAllowed": True, "instanceCountMax": 3}, "template/*": {"isAllowed": False}}
    check(other.data("GET", "/template/get", {"templateId": template_id})["template"]["usage"] == {"isAllowed": True, "reason": "", "instanceCount": 1, "instanceCountMax": 3}, "the allowance of one template comes before the one of every template, and opens a listed template to an account that is not listed")
    env.user_by_id[USER_ID_OTHER]["allowance"] = {}
    check(other.get("/template/get", {"templateId": template_id})["code"] == -3, "without it the account is not of the audience again")

    step("versions: a template frozen again; what was made of it stays")
    made = client.data("POST", "/template/version/create", {"templateId": template_id, "note": "after the change"})
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["version"] == 2, "a new version is frozen of the root it was frozen of last")
    template = client.data("GET", "/template/get", {"templateId": template_id})["template"]
    check(template["version"] == 2 and [one["version"] for one in template["versionList"]] == [1, 2] and template["versionList"][1]["note"] == "after the change", "the template is at its new head, and keeps the one before")
    check(len(reader.data("GET", "/template/get", {"templateId": template_id})["template"]["versionList"]) == 1, "another account sees the head only")
    client.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "member", "instanceCountMax": 3}})
    client.data("POST", "/template/instantiate", {"templateId": template_id, "name": "Second"})
    row = env.run_one()
    second_workspace = client.data("GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": row["result"]["instanceId"]})["workspace"]
    text = client.data("GET", "/file/get", env.root(vault_id, second_workspace["mountList"][0]["docPageId"], path="index.md"))["file"]["text"]
    check("Changed after the freeze" in text and second_workspace["from"]["version"] == 2, "an instance is made of the head: what the source held when it was frozen again")
    client.data("POST", "/template/instantiate", {"templateId": template_id, "version": 1, "name": "Of the first version"})
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["version"] == 1, "its owner makes an instance of an older version it keeps")
    check(reader.post("/template/instantiate", {"templateId": template_id, "version": 1})["code"] in (-3, -10), "another account, of the head only")
    service.limit["templateVersionKeepMax"] = 2
    client.data("POST", "/template/version/create", {"templateId": template_id})
    env.run_one()
    template = client.data("GET", "/template/get", {"templateId": template_id})["template"]
    check([one["version"] for one in template["versionList"]] == [2, 3] and not any(f"/template/{template_id}/version/1/" in key for key in env.bucket.key_list()), "a template keeps its latest versions: the oldest is removed with its zips")
    text = client.data("GET", "/file/get", env.root(vault_id, page_new_id, path="index.md"))["file"]["text"]
    check(text == file_dict["index.md"], "an instance made before is as it was: nothing follows a template")

    step("an instance that cannot be made leaves nothing")
    count_before = len(client.data("GET", "/overview")["docPageList"])
    key_zip = f"{USER_ID_LOCAL}/template/{template_id}/version/3/root/2/tree.zip"
    zip_bytes = env.bucket.get(key_zip)
    env.bucket.put(key_zip, b"not a zip", CONTENT_TYPE_ZIP)
    client.data("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "member", "instanceCountMax": 9}})
    made = client.data("POST", "/template/instantiate", {"templateId": template_id, "name": "Broken"})
    row = env.run_one()
    check(row["status"] == "failed" and "not a zip" in row["message"], "an instantiation that fails ends as failed, with why")
    overview = client.data("GET", "/overview")
    check(len(overview["docPageList"]) == count_before and not any(one["name"] == "Broken" for one in overview["workspaceList"]), "and what it had made is removed: no workspace, no doc page")
    check(not any(made["instance"]["instanceId"] in key for key in env.bucket.key_list()), "nor a byte of them")
    env.bucket.put(key_zip, zip_bytes, CONTENT_TYPE_ZIP)

    step("a template removed: out of the catalogue, its zips gone, its instances as they are")
    check(client.post("/template/delete", {"templateId": user_template["templateId"]})["code"] == -3, "a template of another account is not removed: -3")
    client.data("POST", "/template/delete", {"templateId": template_id})
    check(env.db.get("t#catalogue", template_id) is None and env.db.get(owner_pk, f"template#{template_id}") is None, "its row and its pointer are gone")
    check(not any(f"/template/{template_id}/" in key for key in env.bucket.key_list()), "and every zip of it")
    check(reader.get("/template/get", {"templateId": template_id})["code"] == -3, "nobody finds it any more")
    workspace = reader.data("GET", "/workspace/get", {"vaultId": other_vault_id, "workspaceId": other_id})["workspace"]
    check(workspace["from"]["templateId"] == template_id and len(workspace["mountList"]) == 2, "what was made of it stays, and still says where it came from")
    _status, answer = service.request_as(USER_ID_OTHER, "POST", "/maintain/account/remove", {})
    check(answer["code"] == 0 and env.db.query("t#catalogue", "") == [], "an account removed whole takes its templates out of the catalogue")
    service.shared_config = SharedConfig()


class KeyClient:
    """requests of a program with a key, at the key door."""

    def __init__(self, service, token):
        self.service = service
        self.token = token

    def call(self, method, path, args=None):
        args = args or {}
        _http_status, answer = self.service.request_key(
            method, path, args if method == "GET" else {}, args if method == "POST" else {}, {"authorization": f"Key {self.token}"},
        )
        if set(answer) - {"code", "message", "data"}:
            raise TestFail(f"an answer has another key than code, message, data: {sorted(answer)}")
        return answer


def test_version():
    """versions of a doc page, a push from a desk, and the key a program pushes with."""
    env = Env()
    role_by_user = {USER_ID_LOCAL: [ROLE_LOCAL]}
    env.service.key_door_set(lambda user_id: dict(env.user_by_id[user_id]) if user_id in env.user_by_id else None, lambda user: list(role_by_user.get(user["user_id"]) or []))
    vault_id = env.client.data("POST", "/vault/create", {"name": "Versions"})["vault"]["vaultId"]
    page_id = env.client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]["docPageId"]
    page = {"vaultId": vault_id, "docPageId": page_id}

    step("a version: the files of a doc page frozen, numbered by the doc page")
    doc_page = env.client.data("GET", "/doc-page/get", page)["docPage"]
    check(doc_page["version"] == {"last": 0, "at": 0, "isChanged": False}, "a new doc page has no version, and holds nothing a version would miss (what it starts with is nobody's work)")
    action = env.client.data("POST", "/version/create", dict(page, note="first"))["action"]
    check(action["kind"] == "versionFreeze" and action["status"] == "queued", "freezing is an action, which holds the doc page")
    result = env.run_one()["result"]
    check(result["version"] == 1 and result["isSame"] is False and result["fileCount"] >= 2, "version 1, of what the doc page holds")
    check(env.client.data("GET", "/doc-page/get", page)["docPage"]["version"] == {"last": 1, "at": 1, "isChanged": False}, "the doc page is at version 1")
    answer = env.client.post("/version/create", page)
    check(answer["code"] == -2 and answer["data"]["reason"] == "unchanged", "nothing changed since: no version to freeze (-2 unchanged)")
    env.change_ok(vault_id, page_id, [{"op": "write", "path": "doc/more.md", "text": "# More\n"}])
    check(env.client.data("GET", "/doc-page/get", page)["docPage"]["version"] == {"last": 1, "at": 0, "isChanged": True}, "a change in the vault: it holds what no version holds")

    step("a push: what a desk sent becomes the next version")
    file_dict = {".doc-page/entry.yaml": "docEntry:\n  title: Guide\n", "index.md": "# Guide\n\npushed from a desk\n", "doc/a.md": "# A\n"}
    upload_id = env.upload(page_sample_zip("guide", file_dict), CONTENT_TYPE_ZIP)
    answer = env.client.post("/version/push", dict(page, uploadId=upload_id))
    check(answer["code"] == -2 and answer["data"]["reason"] == "unversioned" and answer["data"]["version"] == 1, "refused while the doc page holds what no version holds: a push would replace it (-2 unversioned)")
    answer = env.client.post("/version/push", dict(page, uploadId=upload_id, versionBase=0, isForced=True))
    check(answer["code"] == -2 and answer["data"]["reason"] == "changed" and answer["data"]["version"] == 1, "a push that thought another version was the latest: -2 changed")
    env.client.data("POST", "/version/push", dict(page, uploadId=upload_id, versionBase=1, isForced=True, note="from the desk", origin={"tool": {"name": "react-doc", "version": "0.1"}, "git": {"commit": "a1b2c3", "isDirty": False}}))
    result = env.run_one()["result"]
    check(result["version"] == 2 and result["isSame"] is False, "pushed with force: version 2")
    check(sorted(env.path_list(vault_id, page_id)) == sorted(file_dict), "the doc page holds what was sent, and nothing else (the top folder and what a desk adds left out)")
    version_list = env.client.data("GET", "/version/list", page)["versionList"]
    check([(one["version"], one["isLatest"]) for one in version_list] == [(2, True), (1, False)], "its versions, the newest first")
    check(version_list[0]["origin"] == {"kind": "console", "tool": {"name": "react-doc", "version": "0.1"}, "git": {"commit": "a1b2c3", "branch": "", "isDirty": False}} and version_list[0]["note"] == "from the desk", "a version says where it came from, as the pusher said it")
    upload_id = env.upload(page_sample_zip("guide", file_dict), CONTENT_TYPE_ZIP)
    env.client.data("POST", "/version/push", dict(page, uploadId=upload_id))
    result = env.run_one()["result"]
    check(result == dict(result, version=2, isSame=True), "the same files pushed again make no version: the doc page is at version 2 again")
    check(env.client.data("GET", "/doc-page/get", page)["docPage"]["version"] == {"last": 2, "at": 2, "isChanged": False}, "and holds nothing beyond it")

    step("a version is read whole and never changed")
    item_list = env.client.data("GET", "/version/file/list", dict(page, version=2))["itemList"]
    check(sorted(one["name"] for one in item_list) == [".doc-page", "doc", "index.md"], "its files, one folder at a time")
    url = env.client.data("POST", "/version/url", dict(page, version=2))["url"]
    key = next(key for key in env.bucket.object_by_key if key.endswith("/version/2/tree.zip"))
    with zipfile.ZipFile(io.BytesIO(env.bucket.object_by_key[key]["data"])) as zip_file:
        check(sorted(zip_file.namelist()) == sorted(file_dict), f"its zip holds the files at their paths ({url.split('?')[0][-40:]})")
    check(key.startswith(f"{USER_ID_LOCAL}/vault/{vault_id}/doc-page/{page_id}/version/2/"), "kept below its doc page: the user id, the vault, the doc page, the version")
    env.client.data("POST", "/version/meta/set", dict(page, version=1, note="the first one"))
    check(env.client.data("GET", "/version/get", dict(page, version=1))["version"]["note"] == "the first one", "its note is changed; nothing else of it is")
    answer = env.client.post("/version/delete", dict(page, version=2))
    check(answer["code"] == -2 and answer["data"]["reason"] == "latest", "the latest version is not removed: it is what the doc page is at")
    env.client.data("POST", "/version/delete", dict(page, version=1))
    check([one["version"] for one in env.client.data("GET", "/version/list", page)["versionList"]] == [2], "an older one is")
    check(env.client.get("/version/get", dict(page, version=1))["code"] == -3, "and is no more")

    step("a key: what a program pushes with, as the account, and nothing else")
    status = env.client.data("GET", "/status")
    check([one["permission"] for one in status["key"]["permissionList"]] == ["version.push"] and status["key"]["isKeyDoorOn"] is True and status["key"]["pathPrefix"] == "/k", "the status says what a key may be given, and where keys are taken")
    check(env.client.post("/key/create", {"grantList": [{"permission": "version.push"}]})["code"] == -1, "a grant names what it opens: a vault at least (-1)")
    check(env.client.post("/key/create", {"grantList": [{"permission": "vault.delete", "vaultId": vault_id}]})["code"] == -1, "a permission the service does not give: -1")
    check(env.client.post("/key/create", {"grantList": [{"permission": "version.push", "vaultId": vault_id, "docPageId": "nothing00"}]})["code"] == -3, "a doc page the account has not: -3")
    made = env.client.data("POST", "/key/create", {"name": "Desk of Ada", "grantList": [{"permission": "version.push", "vaultId": vault_id, "docPageId": page_id}], "expireDay": 30})
    token = made["token"]
    check(token.startswith(f"rdk_{USER_ID_LOCAL}_{made['key']['keyId']}_") and made["key"]["tokenHint"] == f"rdk_…{token[-4:]}", "its token is answered once; the key says the end of it only")
    check(made["key"]["isMfaPassed"] is True and made["key"]["isExpired"] is False, "made by a session that passed MFA, for 30 days")
    key_list = env.client.data("GET", "/key/list")["keyList"]
    check([one["name"] for one in key_list] == ["Desk of Ada"] and "token" not in key_list[0] and "hash" not in key_list[0], "the keys of the account: never their tokens")
    program = KeyClient(env.service, token)
    check(program.call("GET", "/doc-page/get", page)["data"]["docPage"]["version"]["last"] == 2, "a program reads the doc page its key names")
    begun = program.call("POST", "/upload/begin", {"size": 10, "contentType": CONTENT_TYPE_ZIP})["data"]
    data = page_sample_zip("guide", dict(file_dict, **{"doc/b.md": "# B\n"}))
    begun = program.call("POST", "/upload/begin", {"size": len(data), "contentType": CONTENT_TYPE_ZIP})["data"]
    env.bucket_transfer.put_signed(f"{USER_ID_LOCAL}/upload/{begun['uploadId']}", data, CONTENT_TYPE_ZIP)
    pushed = program.call("POST", "/version/push", dict(page, uploadId=begun["uploadId"], versionBase=2, origin={"kind": "console"}))
    check(pushed["code"] == 0 and pushed["data"]["action"]["actor"]["keyId"] == made["key"]["keyId"], "and pushes: its action says the key")
    env.run_one()
    action = program.call("GET", "/action/get", {"actionId": pushed["data"]["action"]["actionId"]})["data"]["action"]
    check(action["result"]["version"] == 3 and action["status"] == "done", "it follows the action it started: version 3")
    check(env.client.data("GET", "/version/get", dict(page, version=3))["version"]["origin"]["kind"] == "cli", "a version pushed with a key says so, whatever the pusher said")
    other_action = env.client.data("POST", "/snapshot/create", env.root(vault_id, page_id))["action"]
    env.run_one()
    check(program.call("GET", "/action/get", {"actionId": other_action["actionId"]})["code"] == -3, "no other action of the account")
    other_page = env.client.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Other"})["docPage"]["docPageId"]
    answer = program.call("GET", "/version/list", {"vaultId": vault_id, "docPageId": other_page})
    check(answer["code"] == -8 and answer["data"]["reason"] == "keyNotAllowed", "nor another doc page (-8 keyNotAllowed)")
    check(program.call("GET", "/vault/list")["data"]["reason"] == "keyNotAllowed" and program.call("POST", "/file/change", env.root(vault_id, page_id, changeList=[]))["data"]["reason"] == "keyNotAllowed", "nor any other route")
    check(program.call("POST", "/key/create", {"grantList": [{"permission": "version.push", "vaultId": vault_id}]})["data"]["reason"] == "keyNotAllowed", "a key makes no key")
    check(program.call("GET", "/status")["code"] == 0, "what anybody is answered, it is too")
    check(KeyClient(env.service, token[:-1] + ("0" if token[-1] != "0" else "1")).call("GET", "/doc-page/get", page)["code"] == -7, "a token of another secret: -7")
    check(KeyClient(env.service, "").call("GET", "/doc-page/get", page)["code"] == -7, "no token: -7")

    step("a key holds while the account is served as the rules say")
    role_by_user[USER_ID_LOCAL] = []
    answer = program.call("GET", "/doc-page/get", page)
    check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired", "the account lost its role: its keys are refused too, at once")
    role_by_user[USER_ID_LOCAL] = [ROLE_LOCAL]
    row = env.db.get(f"u#{USER_ID_LOCAL}", f"key#{made['key']['keyId']}")
    env.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"isMfaPassed": False}, "cond": [("exists",)]}])
    answer = program.call("GET", "/doc-page/get", page)
    check(answer["code"] == -8 and answer["data"]["reason"] == "keyMfaRequired", "where the rules ask MFA, a key made by a session that had not passed it is refused")
    role_by_user[USER_ID_LOCAL] = [ROLE_USER]
    check(program.call("GET", "/doc-page/get", page)["code"] == 0, "with a role the rules serve without MFA, it holds")
    env.user_by_id[USER_ID_LOCAL]["status"] = "disabled"
    check(program.call("GET", "/doc-page/get", page)["data"]["reason"] == "accountDisabled", "a disabled account: -8")
    env.user_by_id[USER_ID_LOCAL]["status"] = "active"
    env.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"timeExpire": 1}, "cond": [("exists",)]}])
    answer = program.call("GET", "/doc-page/get", page)
    check(answer["code"] == -7 and answer["data"]["reason"] == "keyExpired", "a key past its end: -7 keyExpired")
    env.client.data("POST", "/key/revoke", {"keyId": made["key"]["keyId"]})
    check(program.call("GET", "/doc-page/get", page)["code"] == -7 and env.client.data("GET", "/key/list")["keyList"] == [], "revoked: refused, and gone from the list")
    vault_key = env.client.data("POST", "/key/create", {"grantList": [{"permission": "version.push", "vaultId": vault_id}]})
    check(KeyClient(env.service, vault_key["token"]).call("GET", "/version/list", {"vaultId": vault_id, "docPageId": other_page})["code"] == 0, "a key of a whole vault opens every doc page of it")
    role_by_user[USER_ID_LOCAL] = [ROLE_LOCAL]

    step("a template says the version of each doc page it was frozen of; versions go with their doc page")
    workspace_id = env.client.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Site"})["workspace"]["workspaceId"]
    env.client.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [{"alias": "guide", "docPageId": page_id}, {"alias": "other", "docPageId": other_page}]})
    made = env.client.data("POST", "/template/create", {"vaultId": vault_id, "rootId": workspace_id, "name": "Site kit"})
    env.run_one()
    root_list = env.client.data("GET", "/template/get", {"templateId": made["template"]["templateId"]})["template"]["versionList"][-1]["rootList"]
    check([(one["key"], one["docPageVersion"]) for one in root_list] == [("workspace", 0), ("guide", 3), ("other", 0)], "the doc page at version 3 says so; one with no version says 0")
    env.client.data("POST", "/template/delete", {"templateId": made["template"]["templateId"]})
    env.client.data("POST", "/workspace/delete", {"vaultId": vault_id, "workspaceId": workspace_id})
    env.run_one()
    env.client.data("POST", "/doc-page/delete", page)
    env.run_one()
    check(env.db.query(f"u#{USER_ID_LOCAL}", f"version#{vault_id}#{page_id}#") == [] and not any(f"/doc-page/{page_id}/" in key for key in env.bucket.object_by_key), "a doc page removed: its versions, their rows and their zips, with it")


def test_large():
    """the paths of the worker a small root does not take: windows of files
    put and read several at once, and a file that goes through its work folder."""
    import hashlib
    import os

    step("a root of some hundreds of files, one of them larger than the worker holds in memory")
    env = Env()
    client = env.client
    file_dict = {f"doc/part-{index // 50:02d}/page-{index:04d}.md": f"# Page {index}\n\n{'text ' * (index % 40)}\n" for index in range(430)}
    file_dict["data/large.bin"] = os.urandom(9 * 1024 * 1024 + 123)
    file_dict["data/empty.txt"] = ""
    hash_by_path = {path: hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest() for path, data in file_dict.items()}
    vault_id = client.data("POST", "/vault/create")["vault"]["vaultId"]
    page_id = client.data("POST", "/doc-page/create", {"vaultId": vault_id, "scaffold": "empty"})["docPage"]["docPageId"]
    root = env.root(vault_id, page_id)
    client.data("POST", "/file/import", dict(root, uploadId=env.upload(page_sample_zip("big-page", file_dict), CONTENT_TYPE_ZIP)))
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["fileCount"] == len(file_dict), f"imported: {row['result'].get('fileCount')} files ({row.get('message')})")
    listed = client.data("GET", "/file/list", dict(root, isDeep="true"))["fileList"]
    check({one["path"]: one["hash"] for one in listed} == hash_by_path, "every file is there, with the hash of what the zip held")
    check(next(one for one in listed if one["path"] == "data/empty.txt")["size"] == 0, "an empty file is a file")
    large = client.data("GET", "/file/get", dict(root, path="data/large.bin"))["file"]
    check("url" in large and large["size"] == len(file_dict["data/large.bin"]), "the large file is answered as an address")
    top = client.data("GET", "/file/list", dict(root, path="doc"))["itemList"]
    check(len(top) == 9 and top[0]["fileCount"] == 50, "a folder of folders is listed with what lies below each")
    client.data("POST", "/snapshot/create", root)
    row = env.run_one()
    check(row["status"] == "done" and row["result"]["fileCount"] == len(file_dict), f"a snapshot of it is taken ({row.get('message')})")
    snapshot_id = row["result"]["snapshotId"]
    zip_key = next(key for key in env.bucket.key_list() if key.endswith("tree.zip"))
    with zipfile.ZipFile(io.BytesIO(env.bucket.get(zip_key))) as zip_file:
        check(zip_file.testzip() is None and hashlib.sha256(zip_file.read("data/large.bin")).hexdigest() == hash_by_path["data/large.bin"], "its zip is whole, the large file in it as it was")
    env.change_ok(vault_id, page_id, [{"op": "write", "path": "data/large.bin", "text": "small now\n"}, {"op": "delete", "path": "data/empty.txt"}])
    refused = env.change(vault_id, page_id, [{"op": "delete", "path": "doc"}])
    check(refused["code"] == -10 and refused["data"]["limit"] == "changeFileCountMax", "a folder of more files than one change list touches is not removed in one: -10")
    client.data("POST", "/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id})
    row = env.run_one()
    listed = client.data("GET", "/file/list", dict(root, isDeep="true"))["fileList"]
    check(row["status"] == "done" and {one["path"]: one["hash"] for one in listed} == hash_by_path, "restored: every file as the snapshot held it")
    _status, answer = env.service.request_as(USER_ID_LOCAL, "GET", "/maintain/root/check", root)
    whole = answer["data"]["check"]
    check(whole["isCounterRight"] and whole["orphanCount"] == 0 and whole["missingList"] == [] and whole["fileCount"] == len(file_dict), "the root is whole: no bytes without a file, the counters right")
    client.data("POST", "/doc-page/delete", {"vaultId": vault_id, "docPageId": page_id})
    client.data("POST", "/snapshot/delete", {"vaultId": vault_id, "snapshotId": snapshot_id})
    check(env.run_one()["status"] == "done" and env.bucket.key_list() == [], "removed: the bucket is empty again")


def main():
    parser = argparse.ArgumentParser(description="the test of the vault service on this machine")
    parser.add_argument("item", nargs="?", default="default", choices=["default", "local", "template", "version", "large"])
    args = parser.parse_args()
    try:
        for item in (["local", "template", "version"] if args.item == "default" else [args.item]):
            {"local": test_local, "template": test_template, "version": test_version, "large": test_large}[item]()
    except TestFail as error:
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    print(f"\nall {check_count()} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
