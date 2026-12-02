# what a root holds, read by the folder convention of react-doc
# (@react-doc/main/doc_page_impl_dir.md): the one place of the vault service
# that knows what a doc page folder and a workspace folder are. it reads files
# and runs nothing; vault_service.py hands it the files of a root.
#
# START READING HERE: model_read() and item_list_read().
#
#   scaffold_build(kind, name, alias)    the files a new doc page or workspace
#                                        starts with (as `react-doc init` writes them)
#   model_read(kind, reader)             what the root holds: its entry, its parts
#                                        counted, its frontend objects, its virtual
#                                        roots of managed documents, and what of it
#                                        does not work in a vault (problemList)
#   item_list_read(reader, …)            its asset items, one by one: what a
#                                        maintenance run walks to rewrite them
#   storage_read(kind, reader)           where its asset items are kept: the storage
#                                        points it declares, the partitions of its
#                                        frontend objects with the point each is bound to
#   template_check_build(root_list)      what a template of some roots holds, and what
#                                        becomes of each partition in an instance
#   storage_space_set(data, space_by_id) the file of the storage points of an instance:
#                                        every remote point at a space of its own
#
# what does not work in a vault is what reaches outside the folder: a root has
# no path above it, and no folder beside it. such a thing is never refused on
# the way in (a root is files): it is a problem of the model, said with its path.
#
# a reader is anything with path_list(), read(path) -> bytes and
# read_many(path_list) -> { path: bytes } (DictReader: tests). no aws here.
#
# when the convention or the scaffold of react-doc changes, this module
# follows and MODEL_VERSION is raised: a model says which version read it.

import posixpath
import re
import zipfile

import yaml

MODEL_VERSION = 2

KIND_DOC_PAGE = "docPage"
KIND_WORKSPACE = "workspace"
KIND_LIST = [KIND_DOC_PAGE, KIND_WORKSPACE]
KIND_LABEL_DICT = {KIND_DOC_PAGE: "Doc page", KIND_WORKSPACE: "Workspace"}

DOC_PAGE_META_DIR = ".doc-page"
WORKSPACE_META_DIR = ".doc-workspace"
ENTRY_FILE = "entry.yaml"
ENTRY_SUFFIX = "-entry.yaml"
WORKSPACE_FILE = "workspace.yaml"
ASSET_DIR = f"{DOC_PAGE_META_DIR}/asset"
OBJECT_FRONTEND_DIR = f"{DOC_PAGE_META_DIR}/object-frontend"
DOC_MANAGED_DIR = f"{DOC_PAGE_META_DIR}/doc-managed"
COMP_DIR = f"{DOC_PAGE_META_DIR}/comp-mdx"
SERVICE_TEMPLATE_DIR_LIST = [f"{DOC_PAGE_META_DIR}/service-template-app", f"{DOC_PAGE_META_DIR}/service-template-infra"]
SERVICE_INSTANCE_DIR_LIST = [f"{DOC_PAGE_META_DIR}/service-app", f"{DOC_PAGE_META_DIR}/service-infra"]
OBJECT_META_FILE = "object.yaml"
OBJECT_ITEM_DIR = "item"
ITEM_META_FILE = "item.yaml"
ITEM_LIST_FILE = "item-list.yaml"
PARTITION_FILE = "partition.yaml"
# where a doc page and a workspace declare storage points
# (@react-doc/main/doc_page_impl_asset_storage.md#declaring-storage-points)
STORAGE_FILE = "asset-storage.yaml"
# the storage types whose bytes lie in the folder itself: every other type is
# brought by a package, and a type of a package is a remote one (its driver
# runs in the page, against a backend)
STORAGE_TYPE_FILE_TREE = "file-tree"
STORAGE_TYPE_LOCAL_LIST = [STORAGE_TYPE_FILE_TREE, "file-pack"]
STORAGE_PLACE_LOCAL = "local"
STORAGE_PLACE_REMOTE = "remote"
# what becomes of a partition when an instance is made of a template
FATE_COPIED = "copied"          # its items are files of the root: every instance gets them
FATE_OWN_SPACE = "ownSpace"     # its items are at a storage point: an instance starts empty, at a space of its own
SPACE_LENGTH_MAX = 64
MANAGED_ROOT_FILE = "root.yaml"
COMP_MANIFEST_FILE = "comp.yaml"
SERVICE_TEMPLATE_FILE = "service-template.yaml"
SERVICE_INSTANCE_FILE = "service.yaml"
DOCUMENT_EXT_LIST = ["md", "mdx"]

ALIAS_REGEX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
MANIFEST_SIZE_MAX = 2 * 1024 * 1024
PROBLEM_COUNT_MAX = 200
TEXT_LENGTH_MAX = 400


class DictReader:
    """the files of a root given as { path: text or bytes } (tests)."""

    def __init__(self, file_by_path):
        self.file_by_path = {
            path: data.encode("utf-8") if isinstance(data, str) else data for path, data in file_by_path.items()
        }

    def path_list(self):
        return sorted(self.file_by_path)

    def read(self, path):
        return self.file_by_path[path]

    def read_many(self, path_list):
        return {path: self.file_by_path[path] for path in path_list if path in self.file_by_path}


class ZipReader:
    """the files of a root given as one zip of them, each at its path (a
    snapshot, a root of a template)."""

    def __init__(self, path_zip):
        self.zip_file = zipfile.ZipFile(path_zip)
        self.name_set = {info.filename for info in self.zip_file.infolist() if not info.is_dir()}

    def path_list(self):
        return sorted(self.name_set)

    def read(self, path):
        return self.zip_file.read(path)

    def read_many(self, path_list):
        return {path: self.zip_file.read(path) for path in path_list if path in self.name_set}

    def close(self):
        self.zip_file.close()


# -------------------------------------------------------------------- scaffold


def alias_build(name, fallback="page"):
    """a name a person gave -> one word a doc page is called by in a
    workspace and in its own links (~alias/…): its ASCII letters and digits,
    lower case, the rest "-"."""
    alias = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return alias or fallback


def alias_read(value):
    """an alias a request gives -> itself, or ValueError."""
    if not isinstance(value, str) or not ALIAS_REGEX.match(value) or len(value) > 64:
        raise ValueError(f'an alias is one word of letters, digits, "_", "-", ".": {value!r}')
    return value


def scaffold_build(kind, name, alias):
    """the files a new root starts with: { path: text }. a doc page: its entry
    naming its source rules and its side panel, and a home document, as
    `react-doc init page` writes them. a workspace: its workspace file, without
    a docPageList (in a vault the doc pages of a workspace are its mounts)."""
    title = _yaml_text(name)
    if kind == KIND_WORKSPACE:
        return {
            f"{WORKSPACE_META_DIR}/{WORKSPACE_FILE}": (
                "# The workspace file of a workspace kept in a vault. The doc pages it serves are its\n"
                "# mounts, kept by the vault service (a mount names a doc page of the vault by its id), so\n"
                "# this file has no docPageList. The rest is as on a desk:\n"
                "# main/doc_page_impl_source.md#the-workspace-file\n"
                f"title: {title}\n"
                "\n"
                "# optional:\n"
                "# homeItem: guide / Install   what \"/\" opens: an item by its path in the side panel\n"
                "# packageList:                packages, by name\n"
                "#   - name: cloud-dev-vis\n"
                "# config:                     the workspace config layer, over the main doc page's\n"
                "# hotkey:                     the keyboard map of the workspace\n"
                "#   file: ./hotkey.yaml\n"
            ),
        }
    return {
        f"{DOC_PAGE_META_DIR}/{ENTRY_FILE}": (
            "# The entry of the doc page. The doc page is this folder: its documents beside .doc-page/,\n"
            "# its metadata and its managed folders (components, asset items, services) inside it.\n"
            "# design: main/doc_page_impl_dir.md (the layout), main/doc_page_impl_side_panel.md#the-document-entry\n"
            "docEntry:\n"
            f"  title: {title}\n"
            f"  homeDoc: ~{alias}/index.md\n"
            "\n"
            "# one file per section, named here (paths relative to this file)\n"
            "source:\n"
            "  file: ./source.yaml\n"
            "sidePanelById:\n"
            "  main:\n"
            "    file: ./side-panel.yaml\n"
        ),
        f"{DOC_PAGE_META_DIR}/source.yaml": (
            "# The source rules of the doc page (main/doc_page_impl_source.md): which files are its\n"
            "# documents. Paths are relative to this file, so \"..\" is the doc page folder; .doc-page/ and\n"
            "# the managed folders inside it are never collected.\n"
            "rules:\n"
            "  - action: addFolder\n"
            f"    alias: {alias}\n"
            "    path: ..\n"
            "    collect: recursive\n"
        ),
        f"{DOC_PAGE_META_DIR}/side-panel.yaml": (
            "# The side panel of the doc page (main/doc_page_impl_side_panel.md): a free tree, not\n"
            "# required to mirror the folder.\n"
            "sidePanelById:\n"
            "  main:\n"
            "    tree:\n"
            f"      - doc: ~{alias}/index.md\n"
            f"        text: {title}\n"
        ),
        "index.md": (
            f"# {name}\n"
            "\n"
            "The home document of this doc page. Write documents (`.md`, `.mdx`) beside it, in any folders; "
            "the side panel lists them as `.doc-page/side-panel.yaml` says.\n"
        ),
    }


def _yaml_text(value):
    """a text as a value of one yaml line."""
    return yaml.safe_dump(str(value), default_flow_style=True, allow_unicode=True, width=10 ** 6).strip().split("\n...")[0]


# ----------------------------------------------------------------------- model


def model_read(kind, reader):
    """what a root holds by the convention -> the model of the contract
    (remote-vault-contract.md#the-model)."""
    read = _Read(reader)
    if kind == KIND_WORKSPACE:
        return read.workspace_model()
    return read.doc_page_model()


class _Read:
    def __init__(self, reader):
        self.reader = reader
        self.path_list = sorted(reader.path_list())
        self.path_set = set(self.path_list)
        self.problem_list = []

    def problem_add(self, path, message):
        if len(self.problem_list) < PROBLEM_COUNT_MAX:
            self.problem_list.append({"path": path, "message": message[:TEXT_LENGTH_MAX]})

    def below(self, dir_path):
        prefix = f"{dir_path}/"
        return [path for path in self.path_list if path.startswith(prefix)]

    def yaml_many(self, path_list):
        """{ path: mapping } of the manifests that are yaml mappings; one that
        is not is a problem and left out."""
        result = {}
        data_by_path = self.reader.read_many(path_list)
        for path in path_list:
            data = data_by_path.get(path)
            if data is None:
                continue
            if len(data) > MANIFEST_SIZE_MAX:
                self.problem_add(path, "larger than a manifest is read")
                continue
            try:
                value = yaml.safe_load(data.decode("utf-8"))
            except (yaml.YAMLError, UnicodeDecodeError) as error:
                self.problem_add(path, f"not valid yaml: {str(error).splitlines()[0]}")
                continue
            if not isinstance(value, dict):
                self.problem_add(path, "not a yaml mapping")
                continue
            result[path] = value
        return result

    # ---------------------------------------------------------------- a doc page

    def doc_page_model(self):
        entry = self.entry_read()
        object_list = self.object_frontend_list()
        managed_list = self.managed_root_list()
        inner_list = sorted({
            path[: -len(f"/{DOC_PAGE_META_DIR}/{ENTRY_FILE}")]
            for path in self.path_list if path.endswith(f"/{DOC_PAGE_META_DIR}/{ENTRY_FILE}")
        })
        count = {
            "document": 0, "file": 0, "meta": 0, "assetItem": 0, "objectFrontend": len(object_list),
            "objectItem": sum(one["itemCount"] for one in object_list), "managedRoot": len(managed_list),
            "managedDoc": sum(one["docCount"] for one in managed_list), "component": 0,
            "serviceTemplate": 0, "serviceInstance": 0, "docPageInner": len(inner_list),
        }
        comp_manifest_list = []
        for path in self.path_list:
            part_list = path.split("/")
            if part_list[0] != DOC_PAGE_META_DIR:
                # a doc page inside counts by itself; its files are its own
                if any(path.startswith(f"{inner}/") for inner in inner_list):
                    continue
                count["document" if _ext(path) in DOCUMENT_EXT_LIST else "file"] += 1
            elif len(part_list) == 2:
                count["meta"] += 1
            elif path.startswith(f"{ASSET_DIR}/") and part_list[-1] == ITEM_META_FILE:
                count["assetItem"] += 1
            elif path.startswith(f"{COMP_DIR}/") and part_list[-1] == COMP_MANIFEST_FILE:
                comp_manifest_list.append(path)
            elif any(path.startswith(f"{one}/") for one in SERVICE_TEMPLATE_DIR_LIST) and part_list[-1] == SERVICE_TEMPLATE_FILE:
                count["serviceTemplate"] += 1
            elif any(path.startswith(f"{one}/") for one in SERVICE_INSTANCE_DIR_LIST) and len(part_list) == 4 and part_list[-1] == SERVICE_INSTANCE_FILE:
                count["serviceInstance"] += 1
        for manifest in self.yaml_many(comp_manifest_list).values():
            count["component"] += len(manifest.get("compList") or []) if isinstance(manifest.get("compList"), list) else 0
        return {
            "modelVersion": MODEL_VERSION,
            "kind": KIND_DOC_PAGE,
            "entry": entry,
            "countByPart": count,
            "objectFrontendList": object_list,
            "managedRootList": managed_list,
            "docPageInnerList": inner_list,
            "problemList": self.problem_list,
        }

    def entry_find(self):
        """the entry of the folder, as react-doc finds it
        (doc_page_impl_dir.md#finding-the-entry-from-a-folder)."""
        for dir_path in (DOC_PAGE_META_DIR, ""):
            exact = _join(dir_path, ENTRY_FILE)
            if exact in self.path_set:
                return exact
            prefix = f"{dir_path}/" if dir_path else ""
            other_list = [
                path for path in self.path_list
                if path.startswith(prefix) and "/" not in path[len(prefix):] and path.endswith(ENTRY_SUFFIX)
            ]
            if len(other_list) == 1:
                return other_list[0]
            if len(other_list) > 1:
                self.problem_add(dir_path or "/", f"several entry files: {', '.join(other_list)}")
                return None
        return None

    def entry_read(self):
        path = self.entry_find()
        if path is None:
            if not self.problem_list:
                self.problem_add(f"{DOC_PAGE_META_DIR}/{ENTRY_FILE}", "the folder has no entry: it is not a doc page yet")
            return None
        entry = self.yaml_many([path]).get(path)
        if entry is None:
            return None
        doc_entry = entry.get("docEntry") if isinstance(entry.get("docEntry"), dict) else {}
        package_list = []
        for index, one in enumerate(entry.get("packageList") or [] if isinstance(entry.get("packageList"), list) else []):
            if isinstance(one, dict) and isinstance(one.get("name"), str):
                package_list.append({"name": one["name"]})
            elif isinstance(one, dict) and isinstance(one.get("dir"), str):
                package_list.append({"dir": one["dir"]})
                self.problem_add(path, f"packageList[{index}] names a package by its folder ({one['dir']}): a vault reaches no folder outside the doc page; name the package by its name")
        self.source_check(path, entry)
        return {
            "path": path,
            "title": _text(doc_entry.get("title")),
            "titleShort": _text(doc_entry.get("titleShort")),
            "homeDoc": _text(doc_entry.get("homeDoc")),
            "packageList": package_list,
        }

    def source_check(self, path_entry, entry):
        """the folders the source rules collect: one outside the folder of the
        doc page is a problem, since a root has no path above it."""
        source = entry.get("source")
        path_rule = path_entry
        if isinstance(source, dict) and isinstance(source.get("file"), str):
            path_rule = _resolve(posixpath.dirname(path_entry), source["file"])
            if path_rule is None:
                self.problem_add(path_entry, f"source.file leaves the folder of the doc page: {source['file']}")
                return
            source = self.yaml_many([path_rule]).get(path_rule) if path_rule in self.path_set else None
            if source is None:
                if path_rule not in self.path_set:
                    self.problem_add(path_entry, f"source.file names a file that is not there: {path_rule}")
                return
        rule_list = source.get("rules") if isinstance(source, dict) else source
        for index, rule in enumerate(rule_list if isinstance(rule_list, list) else []):
            if not isinstance(rule, dict) or not isinstance(rule.get("path"), str):
                continue
            if rule["path"].startswith("/") or re.match(r"^[A-Za-z]:[\\/]", rule["path"]):
                self.problem_add(path_rule, f"rule {index} names an absolute path ({rule['path']}): a vault has none")
            elif _resolve(posixpath.dirname(path_rule), rule["path"]) is None:
                self.problem_add(path_rule, f"rule {index} collects a folder outside the doc page ({rule['path']}): a vault reaches none")

    def object_frontend_list(self):
        """the frontend objects of the doc page: one folder each, object.yaml
        saying its id and its entry asset, whose head says its name and type."""
        prefix = f"{OBJECT_FRONTEND_DIR}/"
        dir_set = sorted({path[len(prefix):].split("/", 1)[0] for path in self.path_list if path.startswith(prefix) and "/" in path[len(prefix):]})
        meta_by_path = self.yaml_many([f"{prefix}{name}/{OBJECT_META_FILE}" for name in dir_set if f"{prefix}{name}/{OBJECT_META_FILE}" in self.path_set])
        object_list = []
        for name in dir_set:
            dir_object = f"{prefix}{name}"
            meta = meta_by_path.get(f"{dir_object}/{OBJECT_META_FILE}")
            if meta is None:
                if f"{dir_object}/{OBJECT_META_FILE}" not in self.path_set:
                    self.problem_add(dir_object, f"a folder of {OBJECT_FRONTEND_DIR} without {OBJECT_META_FILE}: not a frontend object")
                continue
            dir_item = f"{dir_object}/{OBJECT_ITEM_DIR}"
            item_path_list = [path for path in self.below(dir_item) if path.endswith(f"/{ITEM_META_FILE}")]
            partition_dict = {}
            for path in self.below(dir_item):
                rest = path[len(dir_item) + 1:].split("/")
                if len(rest) == 2 and rest[1] in (ITEM_LIST_FILE, PARTITION_FILE):
                    partition = partition_dict.setdefault(rest[0], {"name": rest[0], "isBound": False})
                    partition["isBound"] = partition["isBound"] or rest[1] == PARTITION_FILE
            object_list.append({
                "objectId": _text(meta.get("id")),
                "dirName": name,
                "path": dir_object,
                "entryItemId": _text(meta.get("entry")),
                "name": "",
                "type": "",
                "itemCount": len(item_path_list),
                "partitionList": [partition_dict[key] for key in sorted(partition_dict)],
            })
            if not object_list[-1]["objectId"]:
                self.problem_add(f"{dir_object}/{OBJECT_META_FILE}", "has no id")
        self.object_entry_read(object_list)
        return object_list

    def object_entry_read(self, object_list):
        """the name and the type of each object, from the head of its entry asset."""
        item_path_by_object = {}
        for one in object_list:
            if one["entryItemId"]:
                for path in self.below(f"{one['path']}/{OBJECT_ITEM_DIR}"):
                    folder = posixpath.dirname(path)
                    if path.endswith(f"/{ITEM_META_FILE}") and posixpath.basename(folder).split("--", 1)[0] == one["entryItemId"]:
                        item_path_by_object[one["path"]] = path
                        break
        item_by_path = self.yaml_many(list(item_path_by_object.values()))
        head_path_by_object = {}
        for one in object_list:
            item = item_by_path.get(item_path_by_object.get(one["path"]))
            if item and item.get("versionIdHead"):
                head = f"{posixpath.dirname(item_path_by_object[one['path']])}/{item['versionIdHead']}.{item.get('fileExt') or 'yaml'}"
                if head in self.path_set:
                    head_path_by_object[one["path"]] = head
        head_by_path = self.yaml_many(list(head_path_by_object.values()))
        for one in object_list:
            head = head_by_path.get(head_path_by_object.get(one["path"])) or {}
            one["name"] = _text(head.get("name"))
            one["type"] = _text(head.get("type"))

    def managed_root_list(self):
        prefix = f"{DOC_MANAGED_DIR}/"
        root_list = []
        for path in self.path_list:
            if not path.startswith(prefix) or not path.endswith(f"/{MANAGED_ROOT_FILE}") or path.count("/") != 3:
                continue
            dir_root = posixpath.dirname(path)
            name = posixpath.basename(dir_root)
            doc_count = len([one for one in self.below(dir_root) if one.endswith(".doc.yaml") or one.endswith(".rdoc")])
            root_list.append({"rootId": name.split("--", 1)[0], "alias": name.split("--", 1)[1] if "--" in name else "", "path": dir_root, "docCount": doc_count})
        return root_list

    # --------------------------------------------------------------- a workspace

    def workspace_model(self):
        path_file = next((path for path in (f"{WORKSPACE_META_DIR}/{WORKSPACE_FILE}", WORKSPACE_FILE) if path in self.path_set), None)
        workspace_file = None
        if path_file is None:
            self.problem_add(f"{WORKSPACE_META_DIR}/{WORKSPACE_FILE}", "the folder has no workspace file")
        else:
            content = self.yaml_many([path_file]).get(path_file)
            if content is not None:
                package_list = []
                for index, one in enumerate(content.get("packageList") or [] if isinstance(content.get("packageList"), list) else []):
                    if isinstance(one, dict) and isinstance(one.get("name"), str):
                        package_list.append({"name": one["name"]})
                    elif isinstance(one, dict) and isinstance(one.get("dir"), str):
                        package_list.append({"dir": one["dir"]})
                        self.problem_add(path_file, f"packageList[{index}] names a package by its folder ({one['dir']}): a vault reaches no folder outside; name the package by its name")
                if content.get("docPageList") is not None:
                    self.problem_add(path_file, "docPageList is not read in a vault: the doc pages of a workspace are its mounts")
                workspace_file = {"path": path_file, "title": _text(content.get("title")), "packageList": package_list}
        count = {"file": 0, "meta": 0}
        for path in self.path_list:
            count["meta" if path.startswith(f"{WORKSPACE_META_DIR}/") else "file"] += 1
        return {
            "modelVersion": MODEL_VERSION,
            "kind": KIND_WORKSPACE,
            "workspaceFile": workspace_file,
            "countByPart": count,
            "problemList": self.problem_list,
        }

    # ------------------------------------------------------------------ storage

    def storage_file_find(self, kind):
        """the file a root declares its storage points in: the one its entry
        (or its workspace file) names with assetStorage: { file }, else the
        one found by convention; None when it has none, or says assetStorage: false."""
        dir_meta = WORKSPACE_META_DIR if kind == KIND_WORKSPACE else DOC_PAGE_META_DIR
        path_head = next((path for path in (f"{WORKSPACE_META_DIR}/{WORKSPACE_FILE}", WORKSPACE_FILE) if path in self.path_set), None) if kind == KIND_WORKSPACE else self.entry_find()
        head = self.yaml_many([path_head]).get(path_head) if path_head else None
        said = (head or {}).get("assetStorage")
        if said is False:
            return None
        if isinstance(said, dict) and isinstance(said.get("file"), str):
            path = _resolve(posixpath.dirname(path_head), said["file"])
            if path is None or path not in self.path_set:
                self.problem_add(path_head, f"assetStorage.file names a file that is not in the folder: {said['file']}")
                return None
            return path
        path = f"{dir_meta}/{STORAGE_FILE}"
        return path if path in self.path_set else None

    def storage_point_list(self, kind):
        """the storage points a root declares, each with where its file is."""
        path = self.storage_file_find(kind)
        content = self.yaml_many([path]).get(path) if path else None
        point_list = []
        for index, one in enumerate((content or {}).get("storagePointList") or [] if isinstance((content or {}).get("storagePointList"), list) else []):
            if not isinstance(one, dict) or not isinstance(one.get("id"), str) or not isinstance(one.get("type"), str):
                self.problem_add(path, f"storagePointList[{index}] has no id or no type")
                continue
            config = one.get("config") if isinstance(one.get("config"), dict) else {}
            auth = one.get("auth") if isinstance(one.get("auth"), dict) else {}
            place = storage_place_of(one["type"])
            point = {
                "path": path, "id": one["id"], "type": one["type"], "place": place, "label": _text(one.get("label")),
                "isEnabled": one.get("isEnabled") is not False,
                # the area of a remote point at its backend: its own key, else its id
                "space": (_text(config.get("space")) or one["id"]) if place == STORAGE_PLACE_REMOTE else "",
                "url": _text(config.get("url")), "authProvider": _text(auth.get("provider")),
            }
            if place == STORAGE_PLACE_REMOTE and not point["url"]:
                self.problem_add(path, f"the storage point {one['id']} does not say where it is reached (config.url)")
            point_list.append(point)
        return point_list

    def storage_partition_list(self):
        """the partitions of the frontend objects of a doc page, each with the
        point it is bound to (its partition.yaml; without one: file-tree) and
        how many items lie in its folder."""
        object_list = self.object_frontend_list()
        bind_path_list = [
            f"{one['path']}/{OBJECT_ITEM_DIR}/{partition['name']}/{PARTITION_FILE}"
            for one in object_list for partition in one["partitionList"] if partition["isBound"]
        ]
        bind_by_path = self.yaml_many(bind_path_list)
        partition_list = []
        for one in object_list:
            for partition in one["partitionList"]:
                dir_partition = f"{one['path']}/{OBJECT_ITEM_DIR}/{partition['name']}"
                bind = bind_by_path.get(f"{dir_partition}/{PARTITION_FILE}") or {}
                storage_type = _text(bind.get("storageType")) or STORAGE_TYPE_FILE_TREE
                partition_list.append({
                    "objectId": one["objectId"], "objectName": one["name"], "objectType": one["type"],
                    "partition": partition["name"], "path": dir_partition,
                    "storagePoint": _text(bind.get("storagePoint")) or STORAGE_TYPE_FILE_TREE, "storageType": storage_type,
                    "place": storage_place_of(storage_type),
                    # what lies in the folder: items of a file-tree partition. a packed one says none
                    # here (its items are in its pack files), a remote one holds none in the folder
                    "itemCount": len([path for path in self.below(dir_partition) if path.endswith(f"/{ITEM_META_FILE}")]),
                    "fileCount": len([path for path in self.below(dir_partition) if posixpath.basename(path) != PARTITION_FILE]),
                })
        return partition_list

    # -------------------------------------------------------------------- items

    def item_list(self, object_id="", path_prefix=""):
        """the asset items of a doc page lying in its convention folders
        (.doc-page/asset/, the item/ folder of every frontend object), each
        from its item.yaml. an item merged into a pack file by its storage
        point has no item.yaml and is not listed."""
        object_by_dir = {one["path"]: one for one in self.object_frontend_list()}
        meta_path_list = []
        for path in self.path_list:
            if not path.endswith(f"/{ITEM_META_FILE}") or not path.startswith(path_prefix):
                continue
            if path.startswith(f"{ASSET_DIR}/"):
                if not object_id:
                    meta_path_list.append(path)
            elif path.startswith(f"{OBJECT_FRONTEND_DIR}/"):
                dir_object = "/".join(path.split("/")[:3])
                owner = object_by_dir.get(dir_object)
                if owner is not None and f"/{OBJECT_ITEM_DIR}/" in path and (not object_id or owner["objectId"] == object_id):
                    meta_path_list.append(path)
        meta_by_path = self.yaml_many(meta_path_list)
        item_list = []
        for path in meta_path_list:
            meta = meta_by_path.get(path)
            if meta is None:
                continue
            folder = posixpath.dirname(path)
            owner = meta.get("owner") if isinstance(meta.get("owner"), dict) else {}
            dir_object = "/".join(path.split("/")[:3]) if path.startswith(f"{OBJECT_FRONTEND_DIR}/") else ""
            partition = ""
            if dir_object:
                rest = folder[len(f"{dir_object}/{OBJECT_ITEM_DIR}") + 1:].split("/")
                partition = rest[0] if len(rest) > 1 and f"{dir_object}/{OBJECT_ITEM_DIR}/{rest[0]}/{ITEM_LIST_FILE}" in self.path_set else ""
            head_path = f"{folder}/{meta.get('versionIdHead')}.{meta.get('fileExt') or 'yaml'}" if meta.get("versionIdHead") else ""
            item_list.append({
                "itemId": _text(meta.get("itemId")),
                "name": _text(meta.get("name")),
                "contentType": _text(meta.get("contentType")),
                "fileExt": _text(meta.get("fileExt")),
                "lang": _text(meta.get("lang")),
                "owner": {"ref": _text(owner.get("ref")), "role": _text(owner.get("role"))},
                "objectId": object_by_dir[dir_object]["objectId"] if dir_object else "",
                "partition": partition,
                "versionIdHead": _text(meta.get("versionIdHead")),
                "versionCount": len(meta.get("versionList") or []) if isinstance(meta.get("versionList"), list) else 0,
                "isDeleted": bool(meta.get("isDeleted")),
                "isLocked": bool(meta.get("isLocked")),
                "path": folder,
                "metaPath": path,
                "headPath": head_path if head_path in self.path_set else "",
            })
        return item_list


def item_list_read(reader, object_id="", path_prefix=""):
    """the asset items of a doc page -> ([item], [problem])."""
    read = _Read(reader)
    return read.item_list(object_id, path_prefix), read.problem_list


# --------------------------------------------------------------------- storage
#
# where the asset items of a root are kept
# (@react-doc/main/doc_page_impl_asset_storage.md). the bytes of a local
# partition are files of the root. a partition bound to a remote point holds
# nothing in the folder but its bind: its items are at the backend of the
# point, in a space of the account that wrote them, which no vault reads.


def storage_place_of(type_id):
    return STORAGE_PLACE_LOCAL if type_id in STORAGE_TYPE_LOCAL_LIST else STORAGE_PLACE_REMOTE


def storage_read(kind, reader):
    """what a root says of asset storage -> { pointList, partitionList,
    problemList }. a workspace has points only (its doc pages may all use
    them); a doc page has points of its own and the partitions of its objects."""
    read = _Read(reader)
    return {
        "pointList": read.storage_point_list(kind),
        "partitionList": read.storage_partition_list() if kind == KIND_DOC_PAGE else [],
        "problemList": read.problem_list,
    }


def template_check_build(root_list):
    """what a template of some roots holds, and what becomes of it in an
    instance -> the check of the contract (remote-vault-contract.md#templates).
    root_list: [{ key, kind, name, alias, storage }], the main root first
    (storage: storage_read of that root).

      a partition whose items are files of the root (file-tree, file-pack)
          copied: every instance gets its items as they were frozen
      a partition bound to a remote point
          ownSpace: the template holds nothing of it; in an instance it is
          bound as before, and its point is given a space of its own, so it
          starts empty and is the instance's alone
    """
    point_list, partition_list, problem_list = [], [], []
    point_shared_by_id = {}
    for root in root_list:
        if root["kind"] == KIND_WORKSPACE:
            point_shared_by_id = {point["id"]: point for point in root["storage"]["pointList"]}
    for root in root_list:
        storage = root["storage"]
        problem_list += [dict(one, rootKey=root["key"]) for one in storage["problemList"]]
        point_by_id = {point["id"]: point for point in storage["pointList"]}
        for point in storage["pointList"]:
            point_list.append({
                "rootKey": root["key"], "path": point["path"], "id": point["id"], "type": point["type"], "place": point["place"],
                "label": point["label"], "space": point["space"], "url": point["url"], "authProvider": point["authProvider"],
                "fate": FATE_OWN_SPACE if point["place"] == STORAGE_PLACE_REMOTE else "",
            })
        for partition in storage["partitionList"]:
            fate = FATE_COPIED if partition["place"] == STORAGE_PLACE_LOCAL else FATE_OWN_SPACE
            partition_list.append(dict(partition, rootKey=root["key"], fate=fate))
            if fate != FATE_OWN_SPACE:
                continue
            point = point_by_id.get(partition["storagePoint"]) or point_shared_by_id.get(partition["storagePoint"])
            if point is None:
                problem_list.append({
                    "rootKey": root["key"], "path": f"{partition['path']}/{PARTITION_FILE}",
                    "message": f"the partition {partition['partition']} of {partition['objectName'] or partition['objectId']} is bound to the storage point {partition['storagePoint']}, which nothing of the template declares: an instance cannot reach it",
                })
            elif point["type"] != partition["storageType"]:
                problem_list.append({
                    "rootKey": root["key"], "path": f"{partition['path']}/{PARTITION_FILE}",
                    "message": f"the partition {partition['partition']} was written by the type {partition['storageType']}, and its point {point['id']} is of the type {point['type']}",
                })
    return {
        "pointList": point_list,
        "partitionList": partition_list,
        "problemList": problem_list[:PROBLEM_COUNT_MAX],
        "copiedItemCount": sum(one["itemCount"] for one in partition_list if one["fate"] == FATE_COPIED),
        "ownSpaceCount": len([one for one in point_list if one["fate"] == FATE_OWN_SPACE]),
    }


def storage_space_build(space, instance_id):
    """the space of a remote point in one instance: the space the template
    said, and the id of the instance. a key of a space is lower case letters,
    digits, ".", "_", "-", at most 64."""
    base = re.sub(r"[^a-z0-9._-]+", "-", str(space or "").lower()).strip("-") or "space"
    suffix = f"-{instance_id}"
    return f"{base[:SPACE_LENGTH_MAX - len(suffix)]}{suffix}"


def storage_space_set(data, space_by_point_id):
    """the file of the storage points of a root with config.space of the
    points named set -> its new bytes, or None when it names none of them.
    the comment lines at the head of the file are kept; the rest is written
    again as plain yaml."""
    text = data.decode("utf-8")
    content = yaml.safe_load(text)
    point_list = content.get("storagePointList") if isinstance(content, dict) else None
    is_changed = False
    for one in point_list if isinstance(point_list, list) else []:
        if isinstance(one, dict) and one.get("id") in space_by_point_id:
            config = one.get("config") if isinstance(one.get("config"), dict) else {}
            one["config"] = dict(config, space=space_by_point_id[one["id"]])
            is_changed = True
    if not is_changed:
        return None
    head_list = []
    for line in text.splitlines():
        if not line.startswith("#") and line.strip():
            break
        head_list.append(line)
    head = "\n".join(head_list).strip("\n")
    body = yaml.safe_dump(content, default_flow_style=False, allow_unicode=True, sort_keys=False, width=10 ** 6)
    return ((f"{head}\n" if head else "") + body).encode("utf-8")


# ---------------------------------------------------------------------- pieces


def _text(value):
    return str(value)[:TEXT_LENGTH_MAX] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def _ext(path):
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _join(*part_list):
    return "/".join(part for part in part_list if part)


def _resolve(dir_base, path_rel):
    """a path relative to a folder of the root -> its path in the root ('' the
    root itself), or None when it leaves the root."""
    part_list = [part for part in dir_base.split("/") if part]
    for part in path_rel.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not part_list:
                return None
            part_list.pop()
        else:
            part_list.append(part)
    return "/".join(part_list)
