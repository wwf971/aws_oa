# the test of the code service on this machine, without aws.
#
#   python3 test.py            the default item: local
#   python3 test.py local      the whole service (backend/code_service.py) over a table
#                              and a bucket in memory (code_store_local.py), a repository
#                              made here fetched in the place of a url (test_sample.py):
#                              every route, the access rule, the actions, what holds what,
#                              the keys of the bucket, the limits
#
# the deployed service is checked by check_deploy.py: over https, with a
# throwaway account of the user pool and real sessions, a small public
# repository fetched from its host by the worker. it makes no stack of its
# own: the deployed one keeps everything per account, so the throwaway account
# is its own corner of it, removed afterwards.
#
# the local item needs dulwich in the environment of the scripts (/requirements.txt).

import argparse
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import TestFail, check, check_count, step
from code_store_local import (
    ROLE_LOCAL,
    USER_ID_LOCAL,
    QueueRunner,
    claims_local_build,
    service_local_make,
    user_local_build,
)
from config_gen import config_load
from test_sample import repo_sample_make

URL_SAMPLE = "https://github.com/sample-owner/sample-repo"
USER_ID_OTHER = "local0000other00"


class Client:
    """requests of one account, as a page sends them."""

    def __init__(self, service, claims):
        self.service = service
        self.claims = claims

    def call(self, method, path, args=None):
        args = args or {}
        http_status, answer = self.service.request(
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


def test_local():
    config = config_load()
    with tempfile.TemporaryDirectory(prefix="code-test-") as dir_temp:
        dir_source = os.path.join(dir_temp, "sample")
        sha_list = repo_sample_make(dir_source)
        user_by_id = {USER_ID_LOCAL: user_local_build(), USER_ID_OTHER: user_local_build(USER_ID_OTHER)}
        runner = QueueRunner()
        service, db, bucket = service_local_make(
            config, runner, source_by_url={URL_SAMPLE: dir_source},
            user_get=lambda claims: dict(user_by_id[claims["userId"]]),
        )
        client = Client(service, claims_local_build())
        local_access(service, client, user_by_id)
        repo_id = local_repo(client, runner, sha_list)
        commit_id_list = local_commit(client, runner, repo_id, sha_list)
        parse_id_list = local_parse(client, runner, commit_id_list)
        local_library(client, parse_id_list, commit_id_list)
        local_bucket_keys(bucket, db)
        local_account_apart(service, client, runner, user_by_id)
        local_action(service, client, runner, repo_id)
        local_remove(client, runner, bucket, repo_id, commit_id_list, parse_id_list)


def local_access(service, client, user_by_id):
    step("the access rule: a role, an account that is not disabled, a session that passed MFA")
    status = client.get("/status")
    check(status["code"] == 0 and status["data"]["service"] == "react-doc-code", "GET /status is answered without a token")
    rule = {"role": ROLE_LOCAL, "isMfaRequired": True}
    check(status["data"]["access"] == {"use": [rule], "system": [rule]}, "/status says its access rules: one role, served with MFA only")
    http_status, answer = service.request("GET", "/overview", {}, {}, None, {})
    check(http_status == 401 and answer["code"] == -7, "no token: -7")
    answer = Client(service, claims_local_build(role_list=["doc-storage"])).get("/overview")
    check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired", "an account without the role: -8 roleRequired")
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
    check(client.get("/overview")["code"] == 0, "a session that passed MFA is served")
    check(client.get("/nowhere")["code"] == -3, "an unknown route: -3")
    check(client.get("/overview", {"timeZone": "0900"})["code"] == -1, "a zone that is none: -1")


def local_repo(client, runner, sha_list):
    step("a repository added from its url, fetched, its zip replaced")
    for url in ["https://example.org/a/b", "not a url", "https://github.com/onlyowner"]:
        check(client.post("/repo/add", {"url": url})["code"] == -1, f"refused: {url}")
    added = client.data("POST", "/repo/add", {"url": "git@github.com:sample-owner/sample-repo.git"})
    repo = added["repo"]
    repo_id = repo["repoId"]
    check(repo["status"] == "adding" and repo["origin"]["url"] == URL_SAMPLE, "the row is there at once, its url in the one form kept")
    check(repo["name"] == "sample-owner/sample-repo", "its name is owner/name when none is given")
    check(added["action"]["status"] == "queued" and added["action"]["kind"] == "repoAdd", "an action is queued")
    again = client.post("/repo/add", {"url": URL_SAMPLE})
    check(again["code"] == -2 and again["data"]["repoId"] == repo_id, "the same url again: -2, with the repository it is")
    check(client.post("/repo/fetch", {"repoId": repo_id})["code"] == -2, "busy with its action: a fetch is -2")
    check(client.post("/repo/delete", {"repoId": repo_id})["code"] == -2, "busy with its action: a removal is -2")
    row = runner.run_all()[0]
    check(row["status"] == "done", f"the action is done ({row.get('message')})")
    repo = client.data("GET", "/repo/get", {"repoId": repo_id})["repo"]
    check(repo["status"] == "ready" and repo["zip"]["size"] > 0, "the repository is ready, with a zip")
    check(repo["refDefault"] == "main" and repo["headSha"] == sha_list[1], "its default branch and the commit it is at")
    check([one["sha"] for one in repo["commitRecentList"]] == [sha_list[1], sha_list[0]], "its latest commits, the newest first")
    check(repo["commitRecentList"][0]["time"].endswith("+09"), "a commit says its time in the zone of who made it")
    check(repo["actionIdActive"] == "", "it is free again")
    action = client.data("GET", "/action/get", {"actionId": added["action"]["actionId"]})["action"]
    check(len(action["logList"]) >= 3 and action["durationMs"] >= 0, "the action keeps its log")
    url = client.data("POST", "/repo/url", {"repoId": repo_id})
    check(url["fileName"] == "sample-owner-sample-repo.git.zip" and url["size"] == repo["zip"]["size"], "its zip can be downloaded")
    fetched = client.data("POST", "/repo/fetch", {"repoId": repo_id})
    check(fetched["action"]["kind"] == "repoFetch", "a fetch is an action")
    check(runner.run_all()[0]["status"] == "done", "the fetch is done")
    renamed = client.data("POST", "/repo/meta/set", {"repoId": repo_id, "name": "Sample", "note": "for the test"})["repo"]
    check(renamed["name"] == "Sample" and renamed["note"] == "for the test", "name and note are set")
    return repo_id


def local_commit(client, runner, repo_id, sha_list):
    step("commits taken out of the zip of the repository, each one zip of its files")
    first = client.data("POST", "/commit/extract", {"repoId": repo_id})
    check(first["action"]["kind"] == "commitExtract" and first["commit"] is None, "an extraction is an action")
    row = runner.run_all()[0]
    check(row["status"] == "done" and row["result"]["sha"] == sha_list[1], "no ref: the commit of the default branch")
    commit_id_head = row["result"]["commitId"]
    client.data("POST", "/commit/extract", {"repoId": repo_id, "ref": sha_list[0][:10]})
    row = runner.run_all()[0]
    check(row["status"] == "done" and row["result"]["sha"] == sha_list[0], "the first characters of a sha name a commit")
    commit_id_first = row["result"]["commitId"]
    same = client.data("POST", "/commit/extract", {"repoId": repo_id, "ref": sha_list[1]})
    check(same["isExisting"] and same["commit"]["commitId"] == commit_id_head and same["action"] is None, "a sha held already is answered at once")
    client.data("POST", "/commit/extract", {"repoId": repo_id, "ref": "main"})
    row = runner.run_all()[0]
    check(row["result"]["isExisting"] and row["result"]["commitId"] == commit_id_head, "a branch at a commit held already gives that commit")
    client.data("POST", "/commit/extract", {"repoId": repo_id, "ref": "no-such-branch"})
    row = runner.run_all()[0]
    check(row["status"] == "failed" and "no branch or tag" in row["message"], "a ref the repository has not: the action fails and says so")
    commit = client.data("GET", "/commit/get", {"commitId": commit_id_head})["commit"]
    check(commit["summary"] == "sample commit 2" and commit["authorName"] == "Sample Author", "a commit says its message and its author")
    check(commit["time"].endswith("+09") and commit["parentShaList"] == [sha_list[0]], "its time and its parents")
    check(commit["source"]["repoId"] == repo_id and commit["source"]["url"] == URL_SAMPLE and commit["source"]["ref"] == "main", "it remembers where it came from")
    commit_list = client.data("GET", "/commit/list")["commitList"]
    check([one["commitId"] for one in commit_list] == [commit_id_first, commit_id_head], "the commits of the account, the latest taken out first")
    top = client.data("GET", "/commit/file/list", {"commitId": commit_id_head})["itemList"]
    check([one["name"] for one in top] == ["built-in", "example_doc", "main", "package", "README.md"], "its files, one folder at a time: folders first")
    check(top[3]["kind"] == "dir" and top[3]["fileCount"] == 8, "a folder says how many files are below it")
    below = client.data("GET", "/commit/file/list", {"commitId": commit_id_head, "path": "package/sample-kit/comp-mdx/chart"})["itemList"]
    check([one["name"] for one in below] == ["chart-comp.js", "comp.yaml"], "a folder further down")
    check(client.get("/commit/file/list", {"commitId": commit_id_head, "path": "nowhere"})["code"] == -3, "a folder it has not: -3")
    url = client.data("POST", "/commit/url", {"commitId": commit_id_head})
    check(url["fileName"] == f"Sample-{sha_list[1][:10]}.zip", "its zip can be downloaded")
    return [commit_id_first, commit_id_head]


def local_parse(client, runner, commit_id_list):
    step("commits parsed: what of react-doc each declares")
    parse_id_list = []
    for commit_id in commit_id_list:
        check(client.data("POST", "/parse/run", {"commitId": commit_id})["action"]["kind"] == "commitParse", "a parse is an action")
        row = runner.run_all()[0]
        check(row["status"] == "done", f"the parse is done ({row.get('message')})")
        parse_id_list.append(row["result"]["parseId"])
    parse_first = client.data("GET", "/parse/get", {"parseId": parse_id_list[0]})
    count = parse_first["parse"]["countByKind"]
    check(count["package"] == 2 and count["doc-page"] == 1, "the main project, a package and a doc page are found")
    check(count["comp-mdx"] == 5, "components: 2 of the package, 1 of the doc page, 2 the main project names itself")
    check(count["auth-kind"] == 1 and count["asset-storage-type"] == 1 and count["service-template"] == 1, "an auth kind, a storage type, a service template")
    check(parse_first["parse"]["problemCount"] == 0 and parse_first["problemList"] == [], "the first commit has no problem")
    parse_head = client.data("GET", "/parse/get", {"parseId": parse_id_list[1]})
    check(parse_head["parse"]["problemCount"] == 1 and parse_head["problemList"][0]["path"].endswith("broken/comp.yaml"), "a manifest that cannot be read is a problem, and the rest is still found")
    entry_list = client.data("GET", "/parse/entry/list", {"parseId": parse_id_list[0], "kind": "comp-mdx"})["entryList"]
    by_name = {entry["name"]: entry for entry in entry_list}
    check(sorted(by_name) == ["common/Note", "common/Tabs", "sample-kit/Chart", "sample-kit/ChartLegend", "specific/DemoCounter"], "the components by their ids")
    chart = by_name["sample-kit/Chart"]
    check(chart["owner"] == {"kind": "package", "name": "sample-kit", "path": "package/sample-kit"}, "a component says its owner")
    check(chart["data"]["entryPath"] == "package/sample-kit/comp-mdx/chart/chart-comp.js" and chart["data"]["tagNameAliasList"] == ["DocChart"], "its module in the commit, and the other tag the main project gives it")
    check(by_name["common/Tabs"]["data"]["isBuiltIn"] is True, "a component the main project defines itself is marked")
    type_list = client.data("GET", "/parse/entry/list", {"parseId": parse_id_list[0], "kind": "type"})["entryList"]
    type_by_name = {entry["name"]: entry for entry in type_list}
    check(type_by_name["sample-kit.board"]["data"]["isObjectFrontend"] and type_by_name["example.list"]["data"]["isObjectFrontend"], "frontend object types are marked, also one below another")
    check(not type_by_name["sample-kit.link"]["data"]["isObjectFrontend"] and type_by_name["sample-kit.link"]["data"]["typeKind"] == "relation", "a relation type is none")
    check(type_by_name["sample-kit.board.card"]["data"]["isItemKind"], "a kind of data items is a type of its own")
    check("declared" not in type_by_name["sample-kit.board"]["data"], "a listing leaves out the declaration as read")
    full = client.data("GET", "/parse/entry/list", {"parseId": parse_id_list[0], "kind": "type", "isDeclaredIncluded": "true"})["entryList"]
    check(any("declared" in entry["data"] for entry in full), "asked for, the declaration is there")
    check(client.get("/parse/entry/list", {"parseId": parse_id_list[0], "kind": "nothing"})["code"] == -1, "a kind that is none: -1")
    check(len(client.data("GET", "/parse/list", {"commitId": commit_id_list[0]})["parseList"]) == 1, "the parses of one commit")
    client.data("POST", "/parse/run", {"commitId": commit_id_list[0]})
    row = runner.run_all()[0]
    check(row["result"]["parseId"] not in parse_id_list, "a commit parsed again has a second parse of its own")
    check(client.data("POST", "/parse/delete", {"parseId": row["result"]["parseId"]}) == {}, "a parse nothing imports is removed")
    return parse_id_list


def local_library(client, parse_id_list, commit_id_list):
    step("libraries: parses imported in an order, a later import taking the place of an earlier one by name")
    check(client.post("/library/create", {"libraryType": "doc-page"})["code"] == -1, "a type that is no library type: -1")
    library = client.data("POST", "/library/create", {"libraryType": "comp-mdx"})["library"]
    library_id = library["libraryId"]
    check(library["name"] == "Components" and library["revision"] == 0 and library["resolveMode"] == "name", "made at once, with the next free name")
    check(client.data("POST", "/library/create", {"libraryType": "comp-mdx"})["library"]["name"] == "Components 2", "the next one is Components 2")
    one = client.data("POST", "/library/import/set", {"libraryId": library_id, "importList": [{"parseId": parse_id_list[0]}]})
    check(one["library"]["revision"] == 1 and one["library"]["entryCount"] == 5, "one import: revision 1, its 5 components")
    two = client.data("POST", "/library/import/set", {
        "libraryId": library_id, "revisionBase": 1,
        "importList": [{"parseId": parse_id_list[0]}, {"parseId": parse_id_list[1], "ownerNameList": ["sample-kit"]}],
    })
    by_name = {entry["name"]: entry for entry in two["entryList"]}
    check(two["library"]["revision"] == 2 and sorted(by_name) == [
        "common/Note", "common/Tabs", "sample-kit/Chart", "sample-kit/ChartAxis", "sample-kit/ChartLegend", "specific/DemoCounter",
    ], "two imports: the names of both")
    check(by_name["sample-kit/Chart"]["parseId"] == parse_id_list[1] and by_name["sample-kit/Chart"]["data"]["export"] == "ChartDefineNext", "a name of both is the later import's")
    check(by_name["sample-kit/Chart"]["commitId"] == commit_id_list[1] and len(by_name["sample-kit/Chart"]["commitSha"]) == 40, "an entry says the parse and the commit it is of")
    check(by_name["common/Tabs"]["parseId"] == parse_id_list[0], "what the later import leaves out (another owner) stays the earlier one's")
    check(two["overrideList"] == [{"name": "sample-kit/Chart", "importIndex": 1, "parseId": parse_id_list[1], "importIndexBefore": 0, "parseIdBefore": parse_id_list[0]}], "what took the place of what is said")
    check(two["importList"][1]["entryCount"] == 2 and two["importList"][1]["commitId"] == commit_id_list[1], "each import says what it gave")
    stale = client.post("/library/import/set", {"libraryId": library_id, "revisionBase": 1, "importList": []})
    check(stale["code"] == -2, "a change of a revision that is no longer the latest: -2")
    before = client.data("GET", "/library/get", {"libraryId": library_id, "revision": 1})
    check(len(before["entryList"]) == 5 and before["revision"] == 1, "an earlier revision is kept as it was resolved")
    check(client.get("/library/get", {"libraryId": library_id, "revision": 9})["code"] == -3, "a revision it has not: -3")
    check(client.post("/library/import/set", {"libraryId": library_id, "importList": [{"parseId": "nosuchparse"}]})["code"] == -3, "an import of a parse that is none: -3")
    blocked = client.post("/parse/delete", {"parseId": parse_id_list[1]})
    check(blocked["code"] == -2 and blocked["data"]["libraryIdList"] == [library_id], "a parse a library imports is not removed")
    blocked = client.post("/commit/delete", {"commitId": commit_id_list[1]})
    check(blocked["code"] == -2 and blocked["data"]["parseIdList"] == [parse_id_list[1]], "a commit a parse reads is not removed")

    step("exposed for deployment: only what is marked")
    check(client.data("GET", "/expose/library/list")["libraryList"] == [], "nothing is exposed unasked")
    check(client.get("/expose/library/get", {"libraryId": library_id})["code"] == -3, "a library that is not exposed: -3")
    exposed = client.data("POST", "/library/meta/set", {"libraryId": library_id, "isExposed": True, "name": "Page components"})["library"]
    check(exposed["isExposed"] and exposed["name"] == "Page components", "a library is marked as exposed")
    check([one["libraryId"] for one in client.data("GET", "/expose/library/list")["libraryList"]] == [library_id], "it is listed")
    content = client.data("GET", "/expose/library/get", {"libraryId": library_id})
    check(len(content["entryList"]) == 6 and content["revision"] == 2, "its entries at its revision")
    url = client.data("POST", "/expose/commit/url", {"libraryId": library_id, "commitId": commit_id_list[1]})
    check(url["url"] and url["fileName"].endswith(".zip"), "the files of a commit its entries are of")
    other = {"forUserId": "other00000000000"}
    check(client.data("GET", "/expose/library/list", other)["libraryList"] == [], "for a deployment of another account, an exposed library is not listed")
    check(client.get("/expose/library/get", dict(other, libraryId=library_id))["code"] == -3, "nor read: -3")
    check(client.post("/expose/commit/url", dict(other, libraryId=library_id, commitId=commit_id_list[1]))["code"] == -3, "nor its commits fetched: -3")
    shared = client.data("POST", "/library/meta/set", {"libraryId": library_id, "isShared": True})["library"]
    check(shared["isShared"] and shared["isExposed"], "a library is shared with other accounts by its owner")
    check([one["libraryId"] for one in client.data("GET", "/expose/library/list", other)["libraryList"]] == [library_id], "then it is listed for a deployment of another account")
    check(len(client.data("GET", "/expose/library/get", dict(other, libraryId=library_id))["entryList"]) == 6, "and read")
    check(client.data("POST", "/expose/commit/url", dict(other, libraryId=library_id, commitId=commit_id_list[1]))["url"], "with the files of its commits")
    check(client.get("/expose/library/get", {"libraryId": library_id, "forUserId": "not an id"})["code"] == -1, "forUserId is an id: -1")
    client.data("POST", "/library/meta/set", {"libraryId": library_id, "isExposed": False})
    check(client.get("/expose/library/get", dict(other, libraryId=library_id))["code"] == -3, "a shared library that is no longer exposed is read by nobody")
    client.data("POST", "/library/meta/set", {"libraryId": library_id, "isExposed": True, "isShared": False})
    type_library = client.data("POST", "/library/create", {"libraryType": "type", "name": "Types of the sample"})["library"]
    types = client.data("POST", "/library/import/set", {"libraryId": type_library["libraryId"], "importList": [{"parseId": parse_id_list[1], "nameList": ["sample-kit.board"]}]})
    check([entry["name"] for entry in types["entryList"]] == ["sample-kit.board"], "an import can take the names named only")


def local_bucket_keys(bucket, db):
    step("the bucket: the user id first, then one prefix per kind of resource")
    key_list = bucket.key_list()
    kind_set = set()
    for key in key_list:
        part_list = key.split("/")
        check(part_list[0] == USER_ID_LOCAL and len(part_list) == 4, f"{'/'.join(part_list[1:])} lies below the user id")
        kind_set.add(part_list[1])
    check(kind_set == {"git-repo", "commit", "parse", "library"}, f"the kinds: {sorted(kind_set)}")
    zip_key = next(key for key in key_list if key.endswith("tree.zip"))
    with zipfile.ZipFile(io.BytesIO(bucket.get(zip_key))) as zip_file:
        check("package/sample-kit/doc-package.yaml" in zip_file.namelist(), "a commit is one zip of its files, each at its path")
    repo_key_list = [key for key in key_list if key.split("/")[1] == "git-repo"]
    check(len(repo_key_list) == 1, "a repository keeps one zip: the fetch replaced the one before")
    with zipfile.ZipFile(io.BytesIO(bucket.get(repo_key_list[0]))) as zip_file:
        check("HEAD" in zip_file.namelist() and any(name.startswith("objects/") for name in zip_file.namelist()), "a repository is one zip of what a .git folder holds")
    check(all(key[0] in (f"u#{USER_ID_LOCAL}", f"a#{USER_ID_LOCAL}") for key in db.row_by_key), "every row is below the user id")


def local_account_apart(service, client, runner, user_by_id):
    step("accounts: nothing of another account is seen")
    other = Client(service, claims_local_build(USER_ID_OTHER))
    overview = other.data("GET", "/overview")
    check(overview["repoList"] == [] and overview["commitList"] == [] and overview["actionList"] == [], "another account starts empty")
    repo_id = client.data("GET", "/repo/list")["repoList"][0]["repoId"]
    check(other.get("/repo/get", {"repoId": repo_id})["code"] == -3, "a repository of another account is not found")
    added = other.data("POST", "/repo/add", {"url": URL_SAMPLE})
    check(added["repo"]["status"] == "adding", "the same url is another repository there")
    runner.run_all()
    check(other.data("POST", "/repo/delete", {"repoId": added["repo"]["repoId"]}) == {}, "and is removed there")
    check(len(client.data("GET", "/repo/list")["repoList"]) == 1, "the first account still has its own")


def local_action(service, client, runner, repo_id):
    step("actions: listed, limited, ended when their worker is gone")
    action_list = client.data("GET", "/action/list", {"limit": 3})
    check(len(action_list["actionList"]) == 3 and action_list["actionCount"] > 3, "the latest actions first, as many as asked")
    check(action_list["actionList"][0]["timeCreated"] >= action_list["actionList"][1]["timeCreated"], "in the order of their time")
    limit_before = service.limit["actionOpenCountMax"]
    service.limit["actionOpenCountMax"] = 1
    client.data("POST", "/repo/fetch", {"repoId": repo_id})
    refused = client.post("/parse/run", {"commitId": client.data("GET", "/commit/list")["commitList"][0]["commitId"]})
    check(refused["code"] == -10 and refused["data"]["limit"] == "actionOpenCountMax", "more open actions than allowed: -10")
    service.limit["actionOpenCountMax"] = limit_before
    # the worker never comes: the action is ended once it is older than a worker lives
    runner.queue.clear()
    time_real = service.time_ms_get
    service.time_ms_get = lambda: time_real() + (service.config["actionTimeoutSec"] + 5) * 1000
    overview = client.data("GET", "/overview")
    check(overview["actionList"][0]["status"] == "failed" and "did not end in time" in overview["actionList"][0]["message"], "an action left open is ended as failed")
    check(overview["repoList"][0]["actionIdActive"] == "" and overview["repoList"][0]["status"] == "ready", "its repository is free, and still has its zip")
    service.time_ms_get = time_real
    count_before = client.data("GET", "/action/list", {"limit": 200})["actionCount"]
    keep_before = service.limit["actionKeepMax"]
    service.limit["actionKeepMax"] = 3
    client.data("POST", "/repo/fetch", {"repoId": repo_id})
    runner.run_all()
    check(client.data("GET", "/action/list", {"limit": 200})["actionCount"] == 3 < count_before, "an account keeps the latest ended actions only")
    service.limit["actionKeepMax"] = keep_before
    check(client.data("POST", "/action/clear")["removedCount"] == 3 and client.data("GET", "/action/list")["actionList"] == [], "the ended actions are cleared, what they made stays")
    check(len(client.data("GET", "/commit/list")["commitList"]) == 2, "the commits are still there")
    limit_before = service.limit["repoCountMax"]
    service.limit["repoCountMax"] = 1
    refused = client.post("/repo/add", {"url": "https://github.com/sample-owner/another"})
    check(refused["code"] == -10 and refused["data"]["limit"] == "repoCountMax", "more repositories than allowed: -10")
    service.limit["repoCountMax"] = limit_before


def local_remove(client, runner, bucket, repo_id, commit_id_list, parse_id_list):
    step("removal: a repository goes without asking its commits; a commit, a parse and a library in the order of what holds what")
    check(client.data("POST", "/repo/delete", {"repoId": repo_id}) == {}, "the repository is removed")
    check(not [key for key in bucket.key_list() if "/git-repo/" in key], "its zip is gone")
    commit = client.data("GET", "/commit/get", {"commitId": commit_id_list[1]})["commit"]
    check(commit["source"]["repoId"] == repo_id and commit["fileCount"] == 20, "its commits stay whole, remembering it")
    check(len(client.data("GET", "/commit/file/list", {"commitId": commit_id_list[1]})["itemList"]) == 5, "and are still read")
    check(client.data("POST", "/parse/run", {"commitId": commit_id_list[1]})["action"]["status"] == "queued" and runner.run_all()[0]["status"] == "done", "and still parsed")
    for library in client.data("GET", "/library/list")["libraryList"]:
        check(client.data("POST", "/library/delete", {"libraryId": library["libraryId"]}) == {}, f"the library {library['name']} is removed")
    for parse in client.data("GET", "/parse/list")["parseList"]:
        client.data("POST", "/parse/delete", {"parseId": parse["parseId"]})
    for commit_id in commit_id_list:
        check(client.data("POST", "/commit/delete", {"commitId": commit_id}) == {}, "a commit no parse reads is removed")
    check(bucket.key_list() == [], "the bucket is empty again")
    account = client.data("GET", "/account")["account"]
    check(account["repoCount"] == 0 and account["commitCount"] == 0 and account["size"] == 0, "the account holds nothing")


def main():
    parser = argparse.ArgumentParser(description="the test of the code service on this machine")
    parser.add_argument("item", nargs="?", default="local", choices=["local"])
    parser.parse_args()
    try:
        test_local()
    except TestFail as error:
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    print(f"\nall {check_count()} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
