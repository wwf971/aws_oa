# the check of the DEPLOYED deployment service (ensure_architect.py must have
# been run, and those of the code service and the vault service).
#
#   python3 check_deploy.py            both parts: https, flow
#   python3 check_deploy.py https      what the api answers over https without an account:
#                                      GET /status in the response format, the cors of a page of
#                                      another origin, 401 without a token; what the way in says
#                                      of an address nothing is at; what the edge answers there.
#                                      reads only
#   python3 check_deploy.py flow       a throwaway account of the user pool works the service as a
#                                      page does, over https, with real sessions:
#                                        the role rule, the MFA rule   as for the other two services
#                                        the work    a workspace made at the vault service; seen here
#                                                    through the door between subsystems; a deployment
#                                                    of it, its check, a build frozen by the worker and
#                                                    made by a builder of THIS machine (react-doc
#                                                    build), placed at a target; the target asked over
#                                                    https as a visitor: sent to the way in, let in with
#                                                    the cookie of the account, open to anybody once it
#                                                    is public; withdrawn
#                                        the maintenance door          the account listed there
#                                      then everything it made is removed at both services, and the
#                                      account. needs node and the checkout the config names
#                                      (builder.react_doc_dir)
#   python3 check_deploy.py account    a throwaway account made ready for the portal: prints its user
#                                      name, its password and the key of its app. nothing is kept on disk
#   python3 check_deploy.py account-remove --username N --password P --totp-secret S
#                                      that account removed, with what it holds at the service
#   python3 check_deploy.py orphan     what the service still holds of user ids the user table knows
#                                      no more: listed. --remove: their rows and objects removed
#
# what every service of the remote backend is checked the same way for is
# /aws_utils/service_check_util.py. here: what the deployment service does.
#
# exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
# check was denied to the deploying iam user (listed, with the iam policy).

import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))
sys.path.insert(0, str(DIR_SELF / "builder"))

from aws_utils import TestFail, aws_client_make, check, maintain_invoke, step
from builder_core import Builder, HttpTransfer, package_own_find, react_doc_build_make, toolchain_read
from config_gen import CONFIG_KEY, SERVICE_KEY, SUB_NAME_VAULT, cognito_gen_load, config_gen_load, config_load, names_build, peer_gen_load, react_doc_dir_get

from aws_utils.service_check_util import (
    ServicePage,
    access_expected_get,
    check_access_flow,
    check_context_make,
    check_https,
    check_main,
    http_call,
    orphan_check,
)

SERVICE_NAME = "react-doc-deploy"
BUILD_WAIT_SEC = 900
EDGE_WAIT_SEC = 600
# how long the edge may take to learn what the service told it
EDGE_SETTLE_SEC = 90
KEY_NOTHING = "nothing00000"


def context_make():
    config = config_load()
    gen = config_gen_load().get(CONFIG_KEY) or {}
    ctx = check_context_make(config, gen.get("api_endpoint"), access_expected_get(config, config[CONFIG_KEY]["access"], SERVICE_KEY), cognito_gen_load())
    ctx["gen"] = gen
    ctx["vault_api"] = peer_gen_load(SUB_NAME_VAULT)["api_endpoint"]
    return ctx


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def edge_get(url, cookie=""):
    """one GET of the edge as a browser sends it, a redirect not followed ->
    (status, location, content type, body)."""
    request = urllib.request.Request(url, headers={"Cookie": cookie} if cookie else {})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
            return response.status, "", response.headers.get("Content-Type", ""), response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Location", ""), error.headers.get("Content-Type", ""), error.read()


def edge_wait(ctx):
    """the edge once cloudfront answers at its address: a distribution made
    a moment ago takes a few minutes."""
    url = f"{ctx['gen']['edge_url']}/{KEY_NOTHING}/"
    time_end = time.time() + EDGE_WAIT_SEC
    while True:
        try:
            return edge_get(url)
        except (urllib.error.URLError, OSError) as error:
            if time.time() > time_end:
                raise TestFail(f"the edge does not answer at {ctx['gen']['edge_url']} ({error}): cloudfront is still deploying it, check again in a few minutes")
            print("      the edge does not answer yet (cloudfront deploys a new distribution in a few minutes): waiting")
            time.sleep(20)


def edge_settled_get(url, is_settled, cookie=""):
    """a GET of the edge once it answers as expected: what the service tells
    the edge reaches its places within seconds, not at once."""
    time_end = time.time() + EDGE_SETTLE_SEC
    while True:
        answer = edge_get(url, cookie)
        if is_settled(answer[0]) or time.time() > time_end:
            return answer
        time.sleep(2)


def https(ctx):
    check_https(ctx, SERVICE_NAME, "/build/create")
    step("https: the way in and the edge, where nothing is")
    status, _headers, payload = http_call("GET", f"{ctx['api']}/gate/info?key={KEY_NOTHING}")
    check(status == 404 and payload == {"code": -3, "message": "nothing is at that address"}, "the way in of an address nothing is at: -3, without a token")
    status, _headers, payload = http_call("POST", f"{ctx['api']}/gate/enter", body={"key": KEY_NOTHING})
    check(status == 401, "entering asks for a token: 401")
    status, _location, _type, body = edge_wait(ctx)
    check(status == 404 and body == b"Nothing is here.", "the edge answers 404 there, by its function")
    status, _location, content_type, _body = edge_get(f"{ctx['gen']['edge_url']}/{KEY_NOTHING}")
    check(status == 301, "an address without its slash is sent to the one with it")


def vault_page_of(page):
    return ServicePage(dict(page.ctx, api=page.ctx["vault_api"]), page.user)


def data_remove(page, overview):
    """everything an account holds here, in the order of what holds what;
    then what it made at the vault service for the check."""
    for target in overview["targetList"]:
        page.call("POST", "/target/delete", {"targetId": target["targetId"]})
    overview = page.overview_settled_get()
    for build in overview["buildList"]:
        page.call("POST", "/build/cancel", {"buildId": build["buildId"]})
    for deployment in overview["deploymentList"]:
        page.call("POST", "/deployment/delete", {"deploymentId": deployment["deploymentId"]})
    for environment in overview["environmentList"]:
        page.call("POST", "/environment/delete", {"environmentId": environment["environmentId"]})
    page.call("POST", "/action/clear", {})
    vault = vault_page_of(page)
    held = vault.call("GET", "/overview")
    if held["code"] != 0:
        return
    for workspace in held["data"]["workspaceList"]:
        vault.call("POST", "/workspace/delete", {"vaultId": workspace["vaultId"], "workspaceId": workspace["workspaceId"]})
    for doc_page in held["data"]["docPageList"]:
        vault.call("POST", "/doc-page/delete", {"vaultId": doc_page["vaultId"], "docPageId": doc_page["docPageId"]})
    held = vault.overview_settled_get()
    for one in held["vaultList"]:
        if not one["isDefault"]:
            vault.call("POST", "/vault/delete", {"vaultId": one["vaultId"]})
    vault.call("POST", "/action/clear", {})
    # the default vault of an account is never removed by a page: the maintenance door of the
    # vault service removes what is left of the throwaway account there, whole
    ctx = page.ctx
    answer = maintain_invoke(
        aws_client_make(ctx["config"], "lambda"), peer_gen_load(SUB_NAME_VAULT)["api_function"], held["account"]["userId"],
        "POST", "/maintain/account/remove", {},
    )
    if answer.get("code") != 0:
        print(f"  what the throwaway account held at the vault service was not removed whole: {answer}")


def builder_make(ctx):
    """a builder of this machine, asking the deployed service at its maintenance door."""
    config = ctx["config"]
    dir_react_doc = str(react_doc_dir_get(config, "builder"))
    lambda_client = aws_client_make(config, "lambda")
    return Builder(
        lambda user_id, method, path, args: maintain_invoke(lambda_client, ctx["gen"]["api_function"], user_id, method, path, args),
        HttpTransfer(), react_doc_build_make(dir_react_doc, int(config[CONFIG_KEY]["builder"]["build_timeout_sec"])), "check",
        toolchain_read(dir_react_doc), package_own_find=lambda name: package_own_find(dir_react_doc, name), say=lambda text: print(f"      {text}"),
    )


def flow_work(ctx, page):
    step("flow: a workspace at the vault service, seen through the door between subsystems")
    vault = vault_page_of(page)
    vault_id = vault.data("POST", "/vault/create", {"name": "Check vault"})["vault"]["vaultId"]
    guide_id = vault.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]["docPageId"]
    workspace_id = vault.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Check site"})["workspace"]["workspaceId"]
    vault.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [{"alias": "guide", "docPageId": guide_id}]})
    source = page.data("GET", "/source/list")
    check(source["vault"]["isReached"] and [one["name"] for one in source["vault"]["workspaceList"]] == ["Check site"], "the vault service is reached as the account: its workspace is listed")
    check(source["code"]["isReached"] and source["code"]["libraryList"] == [], "and the code service: it exposes no library to this account")

    step("flow: a deployment, its check, a build")
    deployment = page.data("POST", "/deployment/create", {"vaultId": vault_id, "workspaceId": workspace_id})["deployment"]
    deployment_id = deployment["deploymentId"]
    check(deployment["name"] == "Check site" and deployment["access"]["view"]["audience"] == "owner" and deployment["environmentName"] == "Default", "made under an environment made for it, seen by its owner")
    checked = page.data("GET", "/deployment/check", {"deploymentId": deployment_id})["check"]
    check(checked["isBuildable"] and [one["portalId"] for one in checked["portalList"]] == ["docPage:guide/doc"], "buildable; its portals are the documents of its doc page")
    created = page.data("POST", "/build/create", {"deploymentId": deployment_id})
    action = page.action_wait(created["action"])
    check(action["status"] == "done", "its source is frozen by the worker")
    build_id = created["build"]["buildId"]
    check(page.data("GET", "/build/get", {"buildId": build_id})["build"]["status"] == "queued" and page.data("GET", "/overview")["workOpenCount"] == 1, "it waits for a builder")
    builder = builder_make(ctx)
    time_end = time.time() + BUILD_WAIT_SEC
    build = None
    while time.time() < time_end:
        builder.take_one()
        build = page.data("GET", "/build/get", {"buildId": build_id})["build"]
        if build["status"] not in ("queued", "building"):
            break
        time.sleep(3)
    check(build["status"] == "built", f"built by a builder of this machine: {build['message'] or build['result']}")
    check(build["builder"]["name"] == "check" and build["result"]["fileCount"] > 5 and page.data("POST", "/build/url", {"buildId": build_id})["size"] == build["result"]["zipSize"], "its bundle is kept, and downloaded")

    step("flow: a target, a release, a visitor")
    target = page.data("POST", "/target/create", {"name": "Check target"})["target"]
    url = target["url"]
    check(url == f"{ctx['gen']['edge_url']}/{target['key']}/", f"a target with an address of its own: {url}")
    placed = page.data("POST", "/release/create", {"deploymentId": deployment_id, "targetId": target["targetId"]})
    action = page.action_wait(placed["action"])
    check(action["status"] == "done" and action["result"]["fileCount"] == build["result"]["fileCount"], "the build is placed by the worker")
    edge_wait(ctx)
    status, location, _type, _body = edge_settled_get(url, lambda status: status == 302)
    check(status == 302 and location == f"/{target['key']}/__gate/?key={target['key']}&to=", f"seen by its owner only: a visitor is sent to the way in ({status} {location})")
    status, _headers, payload = http_call("GET", f"{ctx['api']}/gate/info?key={target['key']}")
    check(payload["code"] == 0 and payload["data"]["name"] == "Check site" and payload["data"]["audience"] == "owner" and payload["data"]["auth"]["kind"] == "cognito", "the way in says what is there, for whom, and who signs people in")
    entered = page.data("POST", "/gate/enter", {"key": target["key"]})
    status, _location, content_type, body = edge_settled_get(url, lambda status: status == 200, f"{entered['cookieName']}={entered['token']}")
    check(status == 200 and content_type.startswith("text/html") and b"<title>" in body, f"with the cookie of the way in, the owner is answered the page ({status})")
    page.data("POST", "/deployment/access/set", {"deploymentId": deployment_id, "view": {"audience": "public"}})
    status, _location, content_type, body = edge_settled_get(url, lambda status: status == 200)
    check(status == 200 and content_type.startswith("text/html"), "public: anybody is answered, without the way in (the edge learned it within seconds)")
    asset = body.decode("utf-8", "replace").split('src="./')[1].split('"')[0] if b'src="./' in body else ""
    # every place of the edge learns of a change on its own, within seconds: a request answered
    # the new way may be followed by one answered the old way, so each is asked until it settles
    status, _location, content_type, _body = edge_settled_get(f"{url}{asset}", lambda status: status == 200) if asset else (0, "", "", b"")
    check(status == 200 and "javascript" in content_type, f"and the files beside it ({asset}: {status})")
    status, _location, _type, _body = edge_settled_get(f"{url}?doc=/__doc-item/x&portal=docPage:guide/doc", lambda status: status == 200)
    check(status == 200, f"with the address of a document or a portal in its query ({status})")

    step("flow: withdrawn; the maintenance door")
    withdrawn = page.data("POST", "/release/withdraw", {"targetId": target["targetId"]})
    page.action_wait(withdrawn["action"])
    status, _location, _type, _body = edge_settled_get(url, lambda status: status == 404)
    check(status == 404, "the target answers nothing")
    lambda_client = aws_client_make(ctx["config"], "lambda")
    answer = maintain_invoke(lambda_client, ctx["gen"]["api_function"], "", "GET", "/maintain/account/list")
    user_id = page.data("GET", "/account")["account"]["userId"]
    check(answer["code"] == 0 and any(one["userId"] == user_id and one["deploymentCount"] == 1 for one in answer["data"]["accountList"]), "the maintenance door lists the account")
    check(page.call("GET", "/maintain/account/list")["code"] == -8, "which the door of a page does not")


def orphan(ctx, is_remove):
    names = names_build(ctx["config"])
    orphan_check(ctx, names["table_data"], [names["bucket_data"], names["bucket_edge"]], is_remove)


def main():
    return check_main(
        "check the deployed deployment service",
        context_make,
        https,
        lambda ctx, args: check_access_flow(ctx, lambda page: flow_work(ctx, page), data_remove, key_empty="deploymentList"),
        data_remove,
        orphan,
    )


if __name__ == "__main__":
    sys.exit(main())
