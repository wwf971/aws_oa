# the source of a build: a workspace of the vault service and every doc page
# it mounts, read at one moment and laid out as a desk has them, so that the
# main project of react-doc builds it as it builds a workspace folder.
#
# this is the one module of the deployment service that knows the folder
# convention of react-doc (@react-doc/main/doc_page_impl_dir.md): where a
# workspace file lies, what it says of its doc pages and of its config. the
# rest of the service keeps zips and rows.
#
#   the vault                              the source (one folder, then one zip)
#   workspace W   files, mounts            workspace/.doc-workspace/workspace.yaml   written again:
#     guide -> doc page A (the main one)                                             its doc pages,
#     notes -> doc page B                                                            the config of the build
#   doc page A    files                    page/guide/…
#   doc page B    files                    page/notes/…
#
# a vault keeps the mounts of a workspace itself (a workspace file there names
# no doc page: nothing lies beside a root). a desk names doc pages by their
# folders. so the workspace file of a source is the one of the vault with its
# docPageList written from the mounts, each a folder of the source.
#
# every root is read AT ONE REVISION: its files are listed (the answer says
# the revision of the root), then read in parts, and every part says the
# revision it was read at. a part of another revision means the root changed
# meanwhile: the root is read again from its start, a few times, then the
# build is told. so a source never holds a root half changed.
#
# a deployment that NAMES VERSIONS of its doc pages (its pin, mode "version")
# reads each doc page as one of its versions: the zip of that version, which
# never changes, in the place of the files the doc page holds now. the
# workspace folder is read as it is. a mounted doc page the pin names no
# version of stops the source: the deployment says its versions again.
#
# the vault service is asked through a peer (peer.call(user_id, method, path,
# args) -> { code, message, data }): the door between subsystems
# (/aws_utils/remote_service_util.py). nothing here knows what is behind it.

import base64
import os
import shutil
import zipfile

import yaml

DIR_WORKSPACE = "workspace"
DIR_PAGE = "page"
WORKSPACE_FILE_LIST = [".doc-workspace/workspace.yaml", "workspace.yaml"]
WORKSPACE_FILE_DEFAULT = WORKSPACE_FILE_LIST[0]

# how many paths one read of the vault names (its limit readFileCountMax is
# above it), and how often a root that changes meanwhile is read again
READ_PATH_COUNT = 100
ROOT_TRY_MAX = 3

STATE_TRASHED = "trashed"

# what a deployment names of its doc pages: what they hold now, or one version of each
PIN_MODE_LIVE = "live"
PIN_MODE_VERSION = "version"
PIN_MODE_LIST = [PIN_MODE_LIVE, PIN_MODE_VERSION]


class SourceError(Exception):
    """a source cannot be read as asked: said to the person, in words."""


def page_dir(alias):
    return f"{DIR_PAGE}/{alias}"


class VaultReader:
    """the vault service, asked as one account. transfer.get(url) -> the
    bytes behind an address the vault answered for a file too large to
    travel inline."""

    def __init__(self, peer, user_id, transfer):
        self.peer = peer
        self.user_id = user_id
        self.transfer = transfer

    def call(self, method, path, args, code_ok_list=(0,)):
        answer = self.peer.call(self.user_id, method, path, args)
        if answer.get("code") not in code_ok_list:
            raise SourceError(f"the vault service answered {method} {path} with {answer.get('code')}: {answer.get('message')}")
        return answer

    def workspace_get(self, vault_id, workspace_id):
        answer = self.call("GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": workspace_id}, (0, -3))
        return answer["data"]["workspace"] if answer["code"] == 0 else None

    def doc_page_get(self, vault_id, doc_page_id):
        answer = self.call("GET", "/doc-page/get", {"vaultId": vault_id, "docPageId": doc_page_id}, (0, -3))
        return answer["data"]["docPage"] if answer["code"] == 0 else None

    def model_get(self, vault_id, root_id, version=0):
        """the model of a root, or of one version of a doc page."""
        args = {"vaultId": vault_id, "rootId": root_id}
        if version:
            args["version"] = int(version)
        answer = self.call("GET", "/model/get", args, (0, -3))
        return answer["data"]["model"] if answer["code"] == 0 else None

    def version_get(self, vault_id, doc_page_id, version):
        answer = self.call("GET", "/version/get", {"vaultId": vault_id, "docPageId": doc_page_id, "version": int(version)}, (0, -3))
        return answer["data"]["version"] if answer["code"] == 0 else None

    def version_zip_get(self, vault_id, doc_page_id, version):
        """the bytes of the zip of a version of a doc page."""
        data = self.call("POST", "/version/url", {"vaultId": vault_id, "docPageId": doc_page_id, "version": int(version)})["data"]
        return self.transfer.get(data["url"])

    def file_list(self, vault_id, root_id):
        """(revision, [file]) of every file of a root. a root without a file is one too."""
        answer = self.call("GET", "/file/list", {"vaultId": vault_id, "rootId": root_id, "path": "", "isDeep": "true"}, (0, -3))
        if answer["code"] != 0:
            root = self.call("GET", "/model/get", {"vaultId": vault_id, "rootId": root_id})["data"]
            return int(root["revision"]), []
        return int(answer["data"]["revision"]), answer["data"]["fileList"]

    def file_read(self, vault_id, root_id, path_list):
        """(revision, { path: bytes }) of some files of a root."""
        data = self.call("POST", "/file/read", {"vaultId": vault_id, "rootId": root_id, "pathList": path_list})["data"]
        byte_by_path = {}
        for one in data["fileList"]:
            if one.get("isMissing"):
                continue
            if "text" in one:
                byte_by_path[one["path"]] = one["text"].encode("utf-8")
            elif "dataBase64" in one:
                byte_by_path[one["path"]] = base64.b64decode(one["dataBase64"])
            else:
                byte_by_path[one["path"]] = self.transfer.get(one["url"])
        return int(data["revision"]), byte_by_path


def path_safe_join(dir_root, path):
    """where a file of a root lies below dir_root. a vault keeps no path that
    leaves its root; this is the second lock."""
    path_full = os.path.normpath(os.path.join(dir_root, *path.split("/")))
    if not path_full.startswith(os.path.normpath(dir_root) + os.sep):
        raise SourceError(f"a path leaves its root: {path}")
    return path_full


def root_read(reader, vault_id, root_id, dir_root, label, count_left, size_left, log):
    """the files of one root written below dir_root, all of one revision.
    returns (revision, file count, size)."""
    for attempt in range(ROOT_TRY_MAX):
        shutil.rmtree(dir_root, ignore_errors=True)
        os.makedirs(dir_root, exist_ok=True)
        revision, file_list = reader.file_list(vault_id, root_id)
        size = sum(int(one.get("size") or 0) for one in file_list)
        if len(file_list) > count_left:
            raise SourceError(f"{label} holds more files than a source may ({len(file_list)}): limit sourceFileCountMax")
        if size > size_left:
            raise SourceError(f"{label} is larger than a source may be ({size} bytes): limit sourceSizeMax")
        path_list = [one["path"] for one in file_list]
        is_changed = False
        for index in range(0, len(path_list), READ_PATH_COUNT):
            revision_read, byte_by_path = reader.file_read(vault_id, root_id, path_list[index:index + READ_PATH_COUNT])
            if revision_read != revision or len(byte_by_path) != len(path_list[index:index + READ_PATH_COUNT]):
                is_changed = True
                break
            for path, data in byte_by_path.items():
                path_file = path_safe_join(dir_root, path)
                os.makedirs(os.path.dirname(path_file), exist_ok=True)
                with open(path_file, "wb") as f:
                    f.write(data)
        if not is_changed:
            log(f"{label}: {len(path_list)} files at revision {revision}")
            return revision, len(path_list), size
        log(f"{label} changed while it was read: read again ({attempt + 1} of {ROOT_TRY_MAX})")
    raise SourceError(f"{label} kept changing while it was read: build again once it rests")


def version_read(reader, vault_id, doc_page_id, version, dir_root, label, count_left, size_left, log):
    """the files of one version of a doc page written below dir_root. a
    version never changes, so it is read once. returns (revision, file count, size)."""
    one = reader.version_get(vault_id, doc_page_id, version)
    if one is None:
        raise SourceError(f"{label} has no version {version} any more: the deployment names another one, or follows what it holds")
    if int(one.get("fileCount") or 0) > count_left:
        raise SourceError(f"{label} holds more files than a source may ({one.get('fileCount')}): limit sourceFileCountMax")
    if int(one.get("size") or 0) > size_left:
        raise SourceError(f"{label} is larger than a source may be ({one.get('size')} bytes): limit sourceSizeMax")
    shutil.rmtree(dir_root, ignore_errors=True)
    os.makedirs(dir_root, exist_ok=True)
    path_zip = f"{dir_root}.version.zip"
    with open(path_zip, "wb") as f:
        f.write(reader.version_zip_get(vault_id, doc_page_id, version))
    file_count, size = 0, 0
    with zipfile.ZipFile(path_zip) as zip_file:
        for info in zip_file.infolist():
            if info.is_dir():
                continue
            path_file = path_safe_join(dir_root, info.filename)
            os.makedirs(os.path.dirname(path_file), exist_ok=True)
            with zip_file.open(info) as source, open(path_file, "wb") as target:
                shutil.copyfileobj(source, target)
            file_count += 1
            size += info.file_size
    os.remove(path_zip)
    log(f"{label}: version {version}, {file_count} files")
    return int(one.get("revision") or 0), file_count, size


def config_override_merge(config, override):
    """the config section of a workspace file with a layer over it. the
    section is a mapping of keys, a mapping naming a file, or a list of both
    (@react-doc/main/doc_page_impl_config.md#the-doc-page-layers): a layer
    declared last is over the ones before it."""
    if not override:
        return config
    if config is None:
        return dict(override)
    if isinstance(config, list):
        return list(config) + [dict(override)]
    if isinstance(config, dict) and "file" not in config:
        return dict(config, **override)
    return [config, dict(override)]


def workspace_file_build(text, path_file, alias_list, config_override):
    """the workspace file of a source: the one of the vault (text, or None
    when it has none) with its doc pages written from the mounts, each the
    folder of the source it lies in, and the config of the build over its own.
    path_file: where the file lies in the workspace folder."""
    try:
        value = yaml.safe_load(text) if text else {}
    except yaml.YAMLError as error:
        raise SourceError(f"the workspace file {path_file} is no yaml: {str(error).splitlines()[0]}")
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise SourceError(f"the workspace file {path_file} is no mapping")
    # from the folder of the workspace file up to the source, then down to the doc page
    up = "/".join([".."] * (path_file.count("/") + 1))
    value["docPageList"] = [{"alias": alias, "dir": f"{up}/{page_dir(alias)}"} for alias in alias_list]
    config = config_override_merge(value.get("config"), config_override)
    if config is not None:
        value["config"] = config
    head = (
        "# The workspace file of a source of the deployment service: the one the vault keeps, with\n"
        "# its doc pages written from the mounts of the workspace (each a folder of this source) and\n"
        "# the config of the build over its own.\n"
    )
    return head + yaml.safe_dump(value, sort_keys=False, allow_unicode=True, default_flow_style=False)


def portal_config_build(portal_param):
    """the config keys that say which portals a built page shows
    (@react-doc/main/doc_page_impl_portal.md#config), from the param of a build."""
    override = {}
    if portal_param.get("hiddenList"):
        override["PortalHiddenList"] = list(portal_param["hiddenList"])
    if portal_param.get("defaultId"):
        override["PortalDefault"] = portal_param["defaultId"]
    if portal_param.get("isSwitcherOn") is False:
        override["PortalSwitcherIsOn"] = False
    return override


def source_read(reader, vault_id, workspace_id, dir_source, limit, portal_param, log, pin=None):
    """the source of a build written below dir_source. pin: what the
    deployment names of its doc pages ({ mode: "live" | "version",
    versionByDocPageId }). returns what the build remembers of it:
      { vaultId, workspaceId, name, revision, mountRevision, mountList (each
        with the version it was read at, 0: what the doc page held), fileCount,
        size, workspaceDir, pageDirByAlias, pinMode }"""
    pin = pin or {}
    version_by_page = pin.get("versionByDocPageId") or {} if pin.get("mode") == PIN_MODE_VERSION else None
    workspace = reader.workspace_get(vault_id, workspace_id)
    if workspace is None:
        raise SourceError("the workspace is no longer in its vault")
    if workspace.get("status") != "ready":
        raise SourceError("the workspace is being removed")
    mount_list = workspace.get("mountList") or []
    if not mount_list:
        raise SourceError("the workspace mounts no doc page: there is nothing to build")
    count_left = int(limit["sourceFileCountMax"])
    size_left = int(limit["sourceSizeMax"])
    dir_workspace = os.path.join(dir_source, DIR_WORKSPACE)
    revision, file_count, size = root_read(
        reader, vault_id, workspace_id, dir_workspace, f"the workspace {workspace.get('name') or workspace_id}", count_left, size_left, log,
    )
    count_all, size_all = file_count, size
    mount_answer_list = []
    for index, mount in enumerate(mount_list):
        page = reader.doc_page_get(vault_id, mount["docPageId"])
        if page is None:
            raise SourceError(f"the doc page mounted as {mount['alias']} is no longer in the vault")
        if page.get("state") == STATE_TRASHED:
            raise SourceError(f"the doc page {page.get('name')} (mounted as {mount['alias']}) is in the trash")
        label = f"the doc page {page.get('name') or mount['docPageId']}"
        dir_page = os.path.join(dir_source, DIR_PAGE, mount["alias"])
        version = 0
        if version_by_page is not None:
            version = int(version_by_page.get(mount["docPageId"]) or 0)
            if not version:
                raise SourceError(f"{label} (mounted as {mount['alias']}) is not one the deployment names a version of: say its versions again")
            page_revision, page_count, page_size = version_read(reader, vault_id, mount["docPageId"], version, dir_page, label, count_left - count_all, size_left - size_all, log)
        else:
            page_revision, page_count, page_size = root_read(reader, vault_id, mount["docPageId"], dir_page, label, count_left - count_all, size_left - size_all, log)
        count_all += page_count
        size_all += page_size
        mount_answer_list.append({
            "alias": mount["alias"], "docPageId": mount["docPageId"], "name": page.get("name") or "",
            "revision": page_revision, "version": version, "isMain": index == 0,
        })
    # the mounts as they were when the files were read: changed meanwhile, the source is another workspace
    workspace_after = reader.workspace_get(vault_id, workspace_id)
    if workspace_after is None or int(workspace_after.get("mountRevision") or 0) != int(workspace.get("mountRevision") or 0):
        raise SourceError("the mounts of the workspace changed while it was read: build again")

    path_file = next((one for one in WORKSPACE_FILE_LIST if os.path.isfile(os.path.join(dir_workspace, *one.split("/")))), WORKSPACE_FILE_DEFAULT)
    path_full = os.path.join(dir_workspace, *path_file.split("/"))
    text = None
    if os.path.isfile(path_full):
        with open(path_full, encoding="utf-8") as f:
            text = f.read()
    os.makedirs(os.path.dirname(path_full), exist_ok=True)
    with open(path_full, "w", encoding="utf-8") as f:
        f.write(workspace_file_build(text, path_file, [one["alias"] for one in mount_answer_list], portal_config_build(portal_param)))
    return {
        "vaultId": vault_id, "workspaceId": workspace_id, "name": workspace.get("name") or "",
        "revision": revision, "mountRevision": int(workspace.get("mountRevision") or 0), "mountList": mount_answer_list,
        "fileCount": count_all, "size": size_all, "pinMode": PIN_MODE_VERSION if version_by_page is not None else PIN_MODE_LIVE,
        "workspaceDir": DIR_WORKSPACE, "pageDirByAlias": {one["alias"]: page_dir(one["alias"]) for one in mount_answer_list},
    }


def dir_zip_write(dir_from, path_zip):
    """a folder as one zip, every file at its path, in the order of the paths
    (the same folder gives the same list). returns [(path, size)]."""
    file_list = []
    for dir_path, dir_name_list, file_name_list in os.walk(dir_from):
        dir_name_list.sort()
        for name in sorted(file_name_list):
            path_full = os.path.join(dir_path, name)
            file_list.append((os.path.relpath(path_full, dir_from).replace(os.sep, "/"), path_full))
    file_list.sort()
    answer_list = []
    with zipfile.ZipFile(path_zip, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for path, path_full in file_list:
            zip_file.write(path_full, path)
            answer_list.append((path, os.path.getsize(path_full)))
    return answer_list
