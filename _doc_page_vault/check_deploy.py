# the check of the DEPLOYED vault service (ensure_architect.py must have been run).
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
#                                        the work           a vault, a doc page, files written, read and
#                                                           moved, an upload sent to its address, the
#                                                           zip of a folder imported by the worker, its
#                                                           model, a workspace mounting it, a snapshot
#                                                           taken, downloaded and restored, a doc
#                                                           page filed in the archive and in the trash
#                                        the maintenance    the same account asked for at the
#                                        door               maintenance door, by the deploying iam user
#                                      then everything it made is removed, and the account
#   python3 check_deploy.py account    a throwaway account made ready for the portal (in the role,
#                                      its password set, its authenticator app on): prints its user
#                                      name, its password and the key of its app, for a look at the
#                                      portal by hand or from a browser test. nothing is kept on disk
#   python3 check_deploy.py account-remove --username N --password P --totp-secret S
#                                      that account removed, with what it holds at the service
#   python3 check_deploy.py orphan     what the service still holds of user ids the user table knows
#                                      no more: listed, by user id. --remove: their rows and objects removed
#
# what every service of the remote backend is checked the same way for (the
# api without an account, the access rule, the throwaway account, the orphans,
# the command line) is /aws_utils/service_check_util.py. here: what the vault
# service does, and how what an account holds at it is removed.
#
# exit code: 0 all checks passed, 1 a check failed, 2 an aws call of the
# check was denied to the deploying iam user (listed, with the iam policy).

import hashlib
import io
import sys
import zipfile
from pathlib import Path
from urllib.request import urlopen

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import aws_client_make, check, maintain_invoke, step, step_try
from config_gen import CONFIG_KEY, SERVICE_KEY, cognito_gen_load, config_gen_load, config_load, names_build
from test_sample import OBJECT_ID, page_sample_file_dict, page_sample_zip

from aws_utils.service_check_util import (
    access_expected_get,
    check_access_flow,
    check_context_make,
    check_https,
    check_main,
    http_call,
    orphan_check,
)

SERVICE_NAME = "react-doc-vault"
CONTENT_TYPE_ZIP = "application/zip"


def context_make():
    config = config_load()
    return check_context_make(
        config, (config_gen_load().get(CONFIG_KEY) or {}).get("api_endpoint"),
        access_expected_get(config, config[CONFIG_KEY]["access"], SERVICE_KEY), cognito_gen_load(),
    )


def data_remove(page, overview):
    """everything an account holds at the service, in the order of what holds what."""
    for workspace in overview["workspaceList"]:
        page.call("POST", "/workspace/delete", {"vaultId": workspace["vaultId"], "workspaceId": workspace["workspaceId"]})
    for doc_page in overview["docPageList"]:
        page.call("POST", "/doc-page/delete", {"vaultId": doc_page["vaultId"], "docPageId": doc_page["docPageId"]})
    overview = page.overview_settled_get()
    for snapshot in overview["snapshotList"]:
        page.call("POST", "/snapshot/delete", {"vaultId": snapshot["vaultId"], "snapshotId": snapshot["snapshotId"]})
    for vault in overview["vaultList"]:
        if not vault["isDefault"]:
            page.call("POST", "/vault/delete", {"vaultId": vault["vaultId"]})
    page.call("POST", "/action/clear", {})
    # the default vault of an account is never removed by a page: the maintenance door removes
    # what is left of the throwaway account, whole
    ctx = page.ctx
    answer = maintain_invoke(
        aws_client_make(ctx["config"], "lambda"), names_build(ctx["config"])["api_function"], overview["account"]["userId"],
        "POST", "/maintain/account/remove", {},
    )
    if answer.get("code") != 0:
        print(f"  what the throwaway account held at the vault service was not removed whole: {answer}")


def upload_send(page, data, content_type):
    """bytes sent as a page sends them: an address asked for, then a PUT to it."""
    begun = page.data("POST", "/upload/begin", {"size": len(data), "contentType": content_type})
    status, _headers, _payload = http_call(begun["method"], begun["url"], header_dict=begun["headerMap"], data=data)
    check(status == 200, f"{len(data)} bytes are sent to the address of an upload")
    return begun["uploadId"]


def flow_work(ctx, page):
    step("flow: a vault, a doc page, its files")
    vault_id = page.data("POST", "/vault/create", {"name": "Check"})["vault"]["vaultId"]
    made = page.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]
    guide_id = made["docPageId"]
    root = {"vaultId": vault_id, "rootId": guide_id}
    check(made["fileCount"] == 4 and made["revision"] == 1, "a doc page is made with its entry, its source rules, its side panel and a home document")
    written = page.data("POST", "/file/change", dict(root, changeList=[
        {"op": "write", "path": "guide/install.md", "text": "# Install\n", "hashBase": ""},
        {"op": "write", "path": "guide/名前.md", "text": "# 名前\n"},
    ]))
    check(written["revision"] == 2 and len(written["fileList"]) == 2, "two files are written as one change")
    got = page.data("GET", "/file/get", dict(root, path="guide/名前.md"))["file"]
    check(got["text"] == "# 名前\n" and got["hash"] == hashlib.sha256("# 名前\n".encode("utf-8")).hexdigest(), "a file is read back, its path in any language, its hash the sha-256 of its bytes")
    stale = page.call("POST", "/file/change", dict(root, changeList=[{"op": "write", "path": "guide/install.md", "text": "x", "hashBase": "0" * 64}]))
    check(stale["code"] == -2 and stale["data"]["reason"] == "changed", "a write whose hashBase no longer holds: -2 changed")
    moved = page.data("POST", "/file/change", dict(root, changeList=[{"op": "move", "from": "guide", "to": "manual"}]))
    check(sorted(one["path"] for one in moved["fileList"]) == ["manual/install.md", "manual/名前.md"], "a folder is moved with what lies below it")
    top = page.data("GET", "/file/list", root)["itemList"]
    check([one["name"] for one in top] == [".doc-page", "manual", "index.md"], "a folder is listed: folders first")

    step("flow: an upload, sent to its address, taken in by a write")
    data = bytes(range(256)) * 2048
    upload_id = upload_send(page, data, "application/octet-stream")
    taken = page.data("POST", "/file/change", dict(root, changeList=[{"op": "write", "path": "data/table.bin", "uploadId": upload_id}]))
    check(taken["fileList"][0]["size"] == len(data) and taken["fileList"][0]["hash"] == hashlib.sha256(data).hexdigest(), "the service takes it in and says its hash")
    url = page.data("POST", "/file/url", dict(root, path="data/table.bin"))
    with urlopen(url["url"], timeout=120) as response:
        check(response.read() == data, "it is read back from a signed url")

    step("flow: the zip of a folder imported by the worker; its model")
    sample_id = page.data("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Sample page", "scaffold": "empty"})["docPage"]["docPageId"]
    sample = {"vaultId": vault_id, "rootId": sample_id}
    file_dict = page_sample_file_dict()
    action = page.action_wait(page.data("POST", "/file/import", dict(sample, uploadId=upload_send(page, page_sample_zip(), CONTENT_TYPE_ZIP)))["action"])
    check(action["status"] == "done" and action["result"]["fileCount"] == len(file_dict), f"the worker wrote its files ({action.get('message')})")
    listed = page.data("GET", "/file/list", dict(sample, isDeep="true"))["fileList"]
    check(sorted(one["path"] for one in listed) == sorted(file_dict), "each at its path, the top folder of the zip left out")
    read = page.data("POST", "/file/read", dict(sample, pathList=["index.md", "image/dot.png", "nowhere.md"]))["fileList"]
    check(read[0]["text"] == file_dict["index.md"] and "dataBase64" in read[1] and read[2].get("isMissing") is True, "several files are read at once: text, bytes, and one that is not there")
    model = page.data("GET", "/model/get", sample)["model"]
    check(model["entry"]["title"] == "Sample page" and model["objectFrontendList"][0]["objectId"] == OBJECT_ID and model["problemList"] == [], "its model: its entry, its frontend object, no problem")
    item_list = page.data("GET", "/model/item/list", sample)["itemList"]
    check(len(item_list) == 3 and all(len(one["metaHash"]) == 64 for one in item_list), "and its asset items, each with the files to rewrite")

    step("flow: a workspace mounting doc pages; a snapshot taken, downloaded and restored")
    workspace_id = page.data("POST", "/workspace/create", {"vaultId": vault_id, "name": "Site"})["workspace"]["workspaceId"]
    mounted = page.data("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": [
        {"alias": "sample", "docPageId": sample_id}, {"alias": "guide", "docPageId": guide_id},
    ]})["workspace"]
    check([one["alias"] for one in mounted["mountList"]] == ["sample", "guide"] and mounted["mountList"][0]["isMain"], "a workspace mounts doc pages of its vault, the first its main doc page")
    held = page.call("POST", "/doc-page/delete", {"vaultId": vault_id, "docPageId": sample_id})
    check(held["code"] == -2 and held["data"]["workspaceIdList"] == [workspace_id], "a mounted doc page is not removed")
    action = page.action_wait(page.data("POST", "/snapshot/create", dict(sample, note="check"))["action"])
    check(action["status"] == "done", f"a snapshot is taken ({action.get('message')})")
    snapshot_id = action["result"]["snapshotId"]
    url = page.data("POST", "/snapshot/url", {"vaultId": vault_id, "snapshotId": snapshot_id})
    with urlopen(url["url"], timeout=120) as response:
        with zipfile.ZipFile(io.BytesIO(response.read())) as zip_file:
            check(sorted(zip_file.namelist()) == sorted(file_dict), "its zip is downloaded by a signed url: every file at its path")
    page.data("POST", "/file/change", dict(sample, changeList=[{"op": "delete", "path": "guide"}, {"op": "write", "path": "new.md", "text": "new\n"}]))
    action = page.action_wait(page.data("POST", "/snapshot/restore", {"vaultId": vault_id, "snapshotId": snapshot_id})["action"])
    listed = page.data("GET", "/file/list", dict(sample, isDeep="true"))["fileList"]
    check(action["status"] == "done" and sorted(one["path"] for one in listed) == sorted(file_dict), "restored: the doc page holds the files of the snapshot again, and no other")

    flow_state(page, vault_id, guide_id, workspace_id)

    step("flow: the maintenance door, asked by the deploying iam user")
    user_id = page.data("GET", "/account")["account"]["userId"]
    function_name = names_build(ctx["config"])["api_function"]
    lambda_client = aws_client_make(ctx["config"], "lambda")
    is_ok, answer = step_try(
        "the api function invoked as the maintenance door (lambda:InvokeFunction)",
        maintain_invoke, lambda_client, function_name, user_id, "GET", "/maintain/root/check", sample,
    )
    if is_ok:
        check(answer["code"] == 0 and answer["data"]["check"]["isCounterRight"] and answer["data"]["check"]["orphanCount"] == 0 and answer["data"]["check"]["missingList"] == [], "the doc page is whole: every file has its bytes, no bytes without a file, the counters right")
        answer = maintain_invoke(lambda_client, function_name, "", "GET", "/maintain/account/list")
        check(answer["code"] == 0 and user_id in [one["userId"] for one in answer["data"]["accountList"]], "the accounts that hold something are listed, this one among them")
        answer = maintain_invoke(lambda_client, function_name, user_id, "GET", "/overview")
        check(answer["code"] == 0 and len(answer["data"]["docPageList"]) == 2, "a route of the contract is answered as the account named, without a session")
    status, _headers, payload = http_call("GET", f"{ctx['api']}/maintain/account/list", token=page.user["token"]["AccessToken"])
    check(status == 403 and payload["data"]["reason"] == "maintainDoorOnly", "over https a route of the maintenance door is refused: -8")

    step("flow: removal")
    data_remove(page, page.data("GET", "/overview"))
    overview = page.data("GET", "/overview")
    account = overview["account"]
    check(
        account["docPageCount"] == 0 and account["workspaceCount"] == 0 and account["snapshotCount"] == 0 and account["size"] == 0,
        "everything the account held is removed",
    )
    check(
        [one["isDefault"] for one in overview["vaultList"]] == [True] and account["vaultIdDefault"] == overview["vaultList"][0]["vaultId"],
        "served again, it has its default vault: an account is never without one",
    )
    answer = page.call("POST", "/vault/delete", {"vaultId": account["vaultIdDefault"]})
    check(answer["code"] == -2 and answer["data"] == {"reason": "default"}, "which a page does not remove: -2 default")


def flow_state(page, vault_id, guide_id, workspace_id):
    """where a doc page is filed, on the real table: what the trash and a mount
    ask of each other, and that the files of a doc page filed away stay."""
    step("flow: a doc page filed in the archive, then in the trash, then in use again")
    guide = {"vaultId": vault_id, "docPageId": guide_id}
    change = {"vaultId": vault_id, "rootId": guide_id, "changeList": [{"op": "write", "path": "late.md", "text": "late\n"}]}
    mounted = page.data("GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": workspace_id})["workspace"]["mountList"]
    mount_list = [{"alias": one["alias"], "docPageId": one["docPageId"]} for one in mounted]
    mount_args = {"vaultId": vault_id, "workspaceId": workspace_id}
    held = page.call("POST", "/doc-page/state/set", dict(guide, state="trashed"))
    check(held["code"] == -2 and held["data"]["reason"] == "held" and held["data"]["workspaceIdList"] == [workspace_id], "a mounted doc page is not moved to the trash: -2 held")
    archived = page.data("POST", "/doc-page/state/set", dict(guide, state="archived"))["docPage"]
    check(archived["state"] == "archived" and [one["state"] for one in archived["stateHistory"]] == ["active", "archived"] and archived["mountCount"] == 1, "archived: its history says so, and its mount stays")
    refused = page.call("POST", "/file/change", change)
    check(refused["code"] == -2 and refused["data"]["reason"] == "archived", "its files are not changed: -2 archived")
    page.data("POST", "/workspace/mount/set", dict(mount_args, mountList=[one for one in mount_list if one["docPageId"] != guide_id]))
    trashed = page.data("POST", "/doc-page/state/set", dict(guide, state="trashed"))["docPage"]
    check(trashed["state"] == "trashed" and trashed["mountCount"] == 0, "taken out of the workspace, it is moved to the trash")
    refused = page.call("POST", "/workspace/mount/set", dict(mount_args, mountList=mount_list))
    check(refused["code"] == -2 and refused["data"]["reason"] == "trashed" and refused["data"]["docPageIdList"] == [guide_id], "a doc page in the trash is not mounted: -2 trashed")
    restored = page.data("POST", "/doc-page/state/set", dict(guide, state="active"))["docPage"]
    check(restored["state"] == "active" and [one["state"] for one in restored["stateHistory"]] == ["active", "archived", "trashed", "active"], "restored: in use again, every change in its history")
    check(page.call("POST", "/file/change", change)["code"] == 0, "and its files are changed again")


def orphan(ctx, is_remove):
    names = names_build(ctx["config"])
    orphan_check(ctx, names["table_data"], [names["bucket_data"], names["bucket_transfer"]], is_remove)


def main():
    return check_main(
        "check the deployed vault service",
        context_make,
        lambda ctx: check_https(ctx, SERVICE_NAME, "/file/change"),
        lambda ctx, args: check_access_flow(ctx, lambda page: flow_work(ctx, page), data_remove, key_empty="docPageList"),
        data_remove,
        orphan,
    )


if __name__ == "__main__":
    sys.exit(main())
