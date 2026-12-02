# the check of the DEPLOYED code service (ensure_architect.py must have been run).
#
#   python3 check_deploy.py            both parts: https, flow
#   python3 check_deploy.py https      what the api answers over https without an account:
#                                      GET /status in the response format, the cors of a page of
#                                      another origin, 401 without a token. reads only
#   python3 check_deploy.py flow       a throwaway account of the user pool works the service as a
#                                      page does, over https, with real sessions:
#                                        the role rule      refused without the role, served once
#                                                           the account holds it and its token says so
#                                        the MFA rule       refused without an authenticator app,
#                                                           refused with a session older than the app,
#                                                           served with a session that passed MFA
#                                        the work           a small public repository fetched from its
#                                                           host by the worker, a commit taken out and
#                                                           parsed, a library, a zip downloaded
#                                      then everything it made is removed, and the account
#                                      (--url: another repository to fetch)
#   python3 check_deploy.py account    a throwaway account made ready for the portal (in the role,
#                                      its password set, its authenticator app on): prints its user
#                                      name, its password and the key of its app, for a look at the
#                                      portal by hand or from a browser test. nothing is kept on disk
#   python3 check_deploy.py account-remove --username N --password P --totp-secret S
#                                      that account removed, with what it holds at the service
#   python3 check_deploy.py orphan     what the service still holds of user ids the user table knows
#                                      no more (an account deleted in the account console leaves the
#                                      data other services hold under its user id): listed, by user id.
#                                      --remove: their rows and objects removed
#
# a throwaway account is named {name_prefix of _0_auth_cognito}-temp-{time},
# has an @example.com address, and no message is sent for it; the configured
# users of the pool are never touched. `python3 test.py --clean` of
# _0_auth_cognito removes every one that is left.
#
# what every service of the remote backend is checked the same way for (the
# api without an account, the access rule, the throwaway account, the orphans,
# the command line) is /aws_utils/service_check_util.py. here: what the code
# service does, and how what an account holds at it is removed.
#
# exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
# check was denied to the deploying iam user (listed, with the iam policy).

import io
import json
import sys
import zipfile
from pathlib import Path
from urllib.request import urlopen

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import check, step
from config_gen import SERVICE_KEY, cognito_gen_load, config_gen_load, config_load, names_build

from aws_utils.service_check_util import access_expected_get, check_access_flow, check_context_make, check_https, check_main, orphan_check

URL_REPO_DEFAULT = "https://github.com/octocat/Hello-World"
SERVICE_NAME = "react-doc-code"


def context_make():
    config = config_load()
    return check_context_make(
        config, (config_gen_load().get("doc_page_code") or {}).get("api_endpoint"), access_expected_get(config, config["doc_page_code"]["access"], SERVICE_KEY),
        cognito_gen_load(),
    )


def data_remove(page, overview):
    """everything an account holds at the service, in the order of what holds what."""
    for library in overview["libraryList"]:
        page.call("POST", "/library/delete", {"libraryId": library["libraryId"]})
    for parse in overview["parseList"]:
        page.call("POST", "/parse/delete", {"parseId": parse["parseId"]})
    for commit in overview["commitList"]:
        page.call("POST", "/commit/delete", {"commitId": commit["commitId"]})
    for repo in overview["repoList"]:
        page.call("POST", "/repo/delete", {"repoId": repo["repoId"]})
    page.call("POST", "/action/clear", {})


def flow_work(page, url_repo):
    step(f"flow: {url_repo} fetched by the worker, a commit taken out and parsed")
    added = page.data("POST", "/repo/add", {"url": url_repo})
    repo_id = added["repo"]["repoId"]
    check(added["repo"]["status"] == "adding" and added["action"]["status"] in ("queued", "running"), "the repository is added, its fetch an action")
    action = page.action_wait(added["action"])
    check(action["status"] == "done", f"the worker fetched it ({action.get('message')})")
    repo = page.data("GET", "/repo/get", {"repoId": repo_id})["repo"]
    check(repo["status"] == "ready" and repo["zip"]["size"] > 0 and repo["headSha"], f"it has a zip of {repo['zip']['size']} bytes, and is at {repo['headSha'][:10]} of {repo['refDefault']}")
    url = page.data("POST", "/repo/url", {"repoId": repo_id})
    with urlopen(url["url"], timeout=120) as response:
        data = response.read()
    with zipfile.ZipFile(io.BytesIO(data)) as zip_file:
        check(len(data) == repo["zip"]["size"] and "HEAD" in zip_file.namelist(), "its zip is downloaded by a signed url: what a .git folder holds")
    action = page.action_wait(page.data("POST", "/commit/extract", {"repoId": repo_id})["action"])
    check(action["status"] == "done" and action["result"]["sha"] == repo["headSha"], f"a commit is taken out ({action.get('message')})")
    commit_id = action["result"]["commitId"]
    commit = page.data("GET", "/commit/get", {"commitId": commit_id})["commit"]
    check(commit["fileCount"] > 0 and commit["source"]["repoId"] == repo_id, f"{commit['fileCount']} file(s): {commit['summary']}")
    item_list = page.data("GET", "/commit/file/list", {"commitId": commit_id})["itemList"]
    check(len(item_list) > 0, f"its files are listed: {', '.join(one['name'] for one in item_list[:5])}")
    url = page.data("POST", "/commit/url", {"commitId": commit_id})
    with urlopen(url["url"], timeout=120) as response:
        with zipfile.ZipFile(io.BytesIO(response.read())) as zip_file:
            check(len(zip_file.namelist()) == len([1 for one in zip_file.infolist() if not one.is_dir()]) > 0, "its zip is downloaded: one zip of its files")
    action = page.action_wait(page.data("POST", "/parse/run", {"commitId": commit_id})["action"])
    check(action["status"] == "done", f"the commit is parsed ({action.get('message')})")
    parse_id = action["result"]["parseId"]
    parse = page.data("GET", "/parse/get", {"parseId": parse_id})["parse"]
    print(f"      found: {json.dumps(parse['countByKind'])}, {parse['problemCount']} problem(s)")
    library = page.data("POST", "/library/create", {"libraryType": "comp-mdx"})["library"]
    resolved = page.data("POST", "/library/import/set", {"libraryId": library["libraryId"], "importList": [{"parseId": parse_id}]})
    check(resolved["library"]["revision"] == 1 and len(resolved["entryList"]) == parse["countByKind"]["comp-mdx"], "a library imports the parse")
    fetched = page.data("POST", "/repo/fetch", {"repoId": repo_id})
    check(page.action_wait(fetched["action"])["status"] == "done", "the repository is fetched again")
    step("flow: removal")
    page.data("POST", "/repo/delete", {"repoId": repo_id})
    check(page.data("GET", "/commit/get", {"commitId": commit_id})["commit"]["sha"] == repo["headSha"], "the repository is removed, its commit stays")
    data_remove(page, page.data("GET", "/overview"))
    account = page.data("GET", "/overview")["account"]
    check(account["commitCount"] == 0 and account["libraryCount"] == 0 and account["size"] == 0, "everything the account held is removed")


def orphan(ctx, is_remove):
    names = names_build(ctx["config"])
    orphan_check(ctx, names["table_data"], [names["bucket_data"]], is_remove)


def main():
    return check_main(
        "check the deployed code service",
        context_make,
        lambda ctx: check_https(ctx, SERVICE_NAME, "/repo/add"),
        lambda ctx, args: check_access_flow(ctx, lambda page: flow_work(page, args.url), data_remove, key_empty="repoList"),
        data_remove,
        orphan,
        args_add=lambda parser: parser.add_argument("--url", default=URL_REPO_DEFAULT, help="flow: the repository fetched"),
    )


if __name__ == "__main__":
    sys.exit(main())
