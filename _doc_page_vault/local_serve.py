# the vault service on this machine, without aws: the same service
# (backend/vault_service.py) over a table and two buckets in memory
# (vault_store_local.py), answered over http on the loopback address only.
# for working on the portal, and for trying the service: nothing of it lasts
# longer than the process.
#
#   python3 local_serve.py                    serve on http://127.0.0.1:45198
#   python3 local_serve.py --port 45198
#   python3 local_serve.py --seed             start with something in it: a vault holding a
#                                             sample doc page put in from a zip (test_sample.py),
#                                             a doc page as the service makes one, a workspace
#                                             mounting both, and a snapshot; a second workspace
#                                             mounting one of them again and an archived doc
#                                             page, and a doc page in the trash
#   python3 local_serve.py --page DIR         a doc page folder of this machine, zipped and put
#                                             into the seeded vault. repeat for several
#
# who is asking: nobody is signed in here. every request is the one local
# user, and GET /status says so (auth.kind "none", no role, no MFA): a page
# then sends no credential.
#
# a page of another origin (the development server of react-doc) may call it:
# cors as the deployed api answers it. an address the service answers for an
# upload or a download is one of this server ({base}/__object/…), which takes
# and answers the bytes as a signed url of s3 does. the http server itself is
# the one every service of the remote backend is served by on a desk
# (/aws_utils/remote_local_util.py: local_serve).

import argparse
import io
import os
import sys
import time
import zipfile
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import ACCESS_CONFIG_ANY
from aws_utils.remote_local_util import key_door_local_set
from config_gen import CONFIG_KEY, config_load
from test_sample import page_sample_file_dict, page_sample_zip, page_storage_file_dict, workspace_sample_file_dict
from vault_store_local import USER_ID_LOCAL, ThreadRunner, claims_local_build, service_local_make

from aws_utils.remote_local_util import HOST_LOCAL, local_serve

PORT_DEFAULT = 45198
DIR_SKIP_LIST = ["node_modules", ".git", "dist", "__pycache__"]


def dir_zip(dir_page):
    """a folder of this machine as the bytes of a zip, its files at their paths."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for dir_path, dir_name_list, file_name_list in os.walk(dir_page):
            dir_name_list[:] = [name for name in dir_name_list if name not in DIR_SKIP_LIST]
            for name in file_name_list:
                path = os.path.join(dir_path, name)
                zip_file.write(path, os.path.relpath(path, dir_page).replace(os.sep, "/"))
    return buffer.getvalue()


def seed(service, bucket_transfer, dir_page_list):
    """something to look at."""
    claims = claims_local_build()

    def call(method, path, args=None):
        args = args or {}
        _status, answer = service.request(method, path, args if method == "GET" else {}, args if method == "POST" else {}, claims, {})
        if answer["code"] != 0:
            raise SystemExit(f"seed: {method} {path} answered {answer}")
        return answer["data"]

    def action_wait(action):
        while action["status"] in ("queued", "running"):
            time.sleep(0.1)
            action = call("GET", "/action/get", {"actionId": action["actionId"]})["action"]
        if action["status"] != "done":
            raise SystemExit(f"seed: the action {action['kind']} failed: {action['message']}")
        return action

    def page_import(vault_id, name, data):
        page = call("POST", "/doc-page/create", {"vaultId": vault_id, "name": name, "scaffold": "empty"})["docPage"]
        begun = call("POST", "/upload/begin", {"size": len(data), "contentType": "application/zip"})
        bucket_transfer.put_signed(f"{USER_ID_LOCAL}/upload/{begun['uploadId']}", data, "application/zip")
        action_wait(call("POST", "/file/import", {"vaultId": vault_id, "rootId": page["docPageId"], "uploadId": begun["uploadId"]})["action"])
        return page["docPageId"]

    vault_id = call("POST", "/vault/create", {"name": "Main vault", "note": "what the local server starts with"})["vault"]["vaultId"]
    sample_id = page_import(vault_id, "Sample page", page_sample_zip())
    guide_id = call("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Guide"})["docPage"]["docPageId"]
    mount_list = [{"alias": "sample", "docPageId": sample_id}, {"alias": "guide", "docPageId": guide_id}]
    for dir_page in dir_page_list:
        name = os.path.basename(os.path.normpath(dir_page))
        mount_list.append({"alias": name.lower(), "docPageId": page_import(vault_id, name, dir_zip(dir_page))})
        print(f"seeded: {dir_page}")
    workspace_id = call("POST", "/workspace/create", {"vaultId": vault_id, "name": "Site"})["workspace"]["workspaceId"]
    call("POST", "/file/change", {"vaultId": vault_id, "rootId": workspace_id, "changeList": [
        {"op": "write", "path": path, "text": text} for path, text in workspace_sample_file_dict().items()
    ]})
    call("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": workspace_id, "mountList": mount_list})
    action_wait(call("POST", "/snapshot/create", {"vaultId": vault_id, "rootId": sample_id, "note": "as it was put in"})["action"])
    # one doc page in two workspaces; an archived doc page that is still mounted; one in the trash
    past_id = call("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Notes of 2025", "note": "kept as they were"})["docPage"]["docPageId"]
    docs_id = call("POST", "/workspace/create", {"vaultId": vault_id, "name": "Docs"})["workspace"]["workspaceId"]
    call("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": docs_id, "mountList": [
        {"alias": "guide", "docPageId": guide_id}, {"alias": "notes-2025", "docPageId": past_id},
    ]})
    call("POST", "/doc-page/state/set", {"vaultId": vault_id, "docPageId": past_id, "state": "archived"})
    draft_id = call("POST", "/doc-page/create", {"vaultId": vault_id, "name": "Draft"})["docPage"]["docPageId"]
    call("POST", "/doc-page/state/set", {"vaultId": vault_id, "docPageId": draft_id, "state": "trashed"})
    call("POST", "/vault/create", {"name": "Archive"})
    # a template: a workspace whose doc page keeps one partition as files and one at a remote
    # storage point, frozen, offered to every account, and one instance made of it
    reading_id = page_import(vault_id, "Reading", page_sample_zip("reading", dict(page_sample_file_dict(), **page_storage_file_dict())))
    room_id = call("POST", "/workspace/create", {"vaultId": vault_id, "name": "Reading room"})["workspace"]["workspaceId"]
    call("POST", "/workspace/mount/set", {"vaultId": vault_id, "workspaceId": room_id, "mountList": [{"alias": "reading", "docPageId": reading_id}, {"alias": "guide", "docPageId": guide_id}]})
    made = call("POST", "/template/create", {"vaultId": vault_id, "rootId": room_id, "name": "Reading room kit", "says": "A reading list to keep, with its guide: the examples are copied, your own list starts empty."})
    action_wait(made["action"])
    template_id = made["template"]["templateId"]
    call("POST", "/template/access/set", {"templateId": template_id, "use": {"audience": "account", "instanceCountMax": 2}})
    action_wait(call("POST", "/template/instantiate", {"templateId": template_id, "name": "My reading room"})["action"])
    print(f"seeded: a vault with {len(mount_list)} doc page(s), a workspace mounting them, a snapshot, a second workspace, an archived doc page, one in the trash; an empty vault; a template of a workspace, and an instance of it")


def args_parse():
    parser = argparse.ArgumentParser(description="the vault service on this machine, in memory")
    parser.add_argument("--port", type=int, default=PORT_DEFAULT)
    parser.add_argument("--seed", action="store_true", help="start with a vault holding sample doc pages (one archived, one in the trash), two workspaces and a snapshot")
    parser.add_argument("--page", action="append", default=[], metavar="DIR", help="a doc page folder of this machine put into the seeded vault")
    return parser.parse_args()


def main():
    args = args_parse()
    config = config_load()
    # nobody is signed in on this machine: the service asks for no role and no MFA
    config[CONFIG_KEY]["access"] = ACCESS_CONFIG_ANY
    for dir_page in args.page:
        if not os.path.isdir(dir_page):
            raise SystemExit(f"--page is a folder: {dir_page}")
    url_base = f"http://{HOST_LOCAL}:{args.port}"
    service, _db, bucket, bucket_transfer = service_local_make(config, ThreadRunner(), url_base=url_base)
    # the key door: a program pushes versions with a key of the local account (react-doc remote push)
    key_door_local_set(service)
    if args.seed or args.page:
        seed(service, bucket_transfer, args.page)
    local_serve(service, claims_local_build(), args.port, [bucket, bucket_transfer], "the vault service of this machine")


if __name__ == "__main__":
    main()
