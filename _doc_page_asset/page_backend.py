# the backend a page of the package file-transfer is made with
# (@react-doc-apps/file-transfer/doc/README.md#the-backend-of-a-page): what the
# scripts of its script-page/ take by --backend FILE. the package names no
# backend; this file is how this deployment hands itself to it, read from the
# config_gen.yaml of the three backends it is made of:
#
#   auth         the auth provider: _0_auth_cognito (auth_provider)
#   storageUrl   the storage service: _doc_page_storage (doc_page_storage.api_endpoint)
#   shareUrl     the share service of this sub-project (share.api_endpoint)
#   linkPage     the ids the share service answers the link page under (link_page,
#                made once by ensure_architect.py)
#
# what is not deployed yet is left out: each script says what it lacks. nothing
# in it is secret (a pool id, a client id, urls, ids).
#
#   python3 page_backend.py --out FILE     written there
#   python3 page_backend.py                printed
#
# for a script: page_backend_write(path) -> path

import argparse
import sys
from pathlib import Path

import yaml

from config_gen import (
    CONFIG_GEN_KEY,
    CONFIG_GEN_KEY_LINK_PAGE,
    PATH_COGNITO_CONFIG_GEN,
    PATH_STORAGE_CONFIG_GEN,
    STORAGE_GEN_KEY,
    config_gen_load,
)

AUTH_KEY_LIST = ["region", "userPoolId", "clientId", "accountApiUrl", "federated"]
HEADER = (
    "# the backend a page of the package file-transfer is made with, written by page_backend.py of\n"
    "# aws_oa/_doc_page_asset (@react-doc-apps/file-transfer/doc/README.md#the-backend-of-a-page)\n"
)


def yaml_file_read(path):
    path = Path(path)
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}


def page_backend_build():
    """-> { auth, storageUrl, shareUrl, linkPage }, each where it is deployed."""
    provider = yaml_file_read(PATH_COGNITO_CONFIG_GEN).get("auth_provider") or {}
    storage_gen = yaml_file_read(PATH_STORAGE_CONFIG_GEN).get(STORAGE_GEN_KEY) or {}
    config_gen = config_gen_load()
    share_gen = config_gen.get(CONFIG_GEN_KEY) or {}
    link_page = config_gen.get(CONFIG_GEN_KEY_LINK_PAGE) or {}
    backend = {}
    auth = {key: provider[key] for key in AUTH_KEY_LIST if provider.get(key)}
    if auth:
        backend["auth"] = auth
    if storage_gen.get("api_endpoint"):
        backend["storageUrl"] = storage_gen["api_endpoint"]
    if share_gen.get("api_endpoint"):
        backend["shareUrl"] = share_gen["api_endpoint"]
    if link_page.get("account_object_id") and link_page.get("drive_object_id"):
        backend["linkPage"] = {"accountObjectId": str(link_page["account_object_id"]), "driveObjectId": str(link_page["drive_object_id"])}
    return backend


def page_backend_text():
    return HEADER + yaml.safe_dump(page_backend_build(), sort_keys=False, allow_unicode=True)


def page_backend_write(path):
    """the backend written to path (its folder made when missing) -> path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page_backend_text(), encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description="write the backend a page of the package file-transfer is made with")
    parser.add_argument("--out", help="the file to write (default: printed)")
    args = parser.parse_args()
    if args.out:
        print(f"the backend of a page -> {page_backend_write(args.out)}")
    else:
        sys.stdout.write(page_backend_text())


if __name__ == "__main__":
    main()
