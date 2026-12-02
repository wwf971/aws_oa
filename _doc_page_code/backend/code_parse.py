# the parser of the code service: the file tree of one commit -> the things of
# react-doc it declares (its entries). it reads the manifests a react-doc page
# is built from, as files, and runs no code of the commit. what it reads and
# what each entry says: @react-doc/backend_remote/code/doc/remote-code-parse.md.
#
# START READING HERE: commit_parse().
#
#   commit_parse(tree)
#     -> the main project (a react-doc checkout at the top of the tree): the
#        package itself, its built-in types, the components its config names,
#        its service templates
#     -> every package (a folder with doc-package.yaml): its components
#        (comp.yaml under comp-mdx/), its types, auth kinds, storage types,
#        service templates
#     -> every doc page that is no package (a folder with .doc-page/entry.yaml):
#        the same, from the folders of a doc page
#     -> the types marked: which are frontend object types (below frontend.object)
#     -> { parserVersion, entryList, problemList, summary }
#
# a manifest that cannot be read never stops the parse: it is a problem of the
# result, and what else the commit declares is still found.
#
# a tree is anything with path_list() and read(path) (ZipTree: the zip of a
# commit). no aws here.

import json
import re
import zipfile

import yaml

# raised when what a parse finds changes: a result says which parser made it,
# so two parses of one commit can differ
PARSER_VERSION = 1

KIND_PACKAGE = "package"
KIND_DOC_PAGE = "doc-page"
KIND_COMP = "comp-mdx"
KIND_TYPE = "type"
KIND_AUTH_KIND = "auth-kind"
KIND_STORAGE_TYPE = "asset-storage-type"
KIND_SERVICE_TEMPLATE = "service-template"
KIND_LIST = [
    KIND_PACKAGE,
    KIND_DOC_PAGE,
    KIND_COMP,
    KIND_TYPE,
    KIND_AUTH_KIND,
    KIND_STORAGE_TYPE,
    KIND_SERVICE_TEMPLATE,
]

# a kind in words, one and several: for what a log or a message says
KIND_WORD_DICT = {
    KIND_PACKAGE: ("package", "packages"),
    KIND_DOC_PAGE: ("doc page", "doc pages"),
    KIND_COMP: ("component", "components"),
    KIND_TYPE: ("type", "types"),
    KIND_AUTH_KIND: ("auth kind", "auth kinds"),
    KIND_STORAGE_TYPE: ("storage type", "storage types"),
    KIND_SERVICE_TEMPLATE: ("service template", "service templates"),
}

OWNER_MAIN = "main"
OWNER_PACKAGE = "package"
OWNER_DOC_PAGE = "docPage"

# the layout of a react-doc checkout (its command line finds itself by the same files)
MAIN_CONFIG_FILE = "main/config.yaml"
MAIN_PACKAGE_FILE = "main/frontend/package.json"
MAIN_CLI_FILE = "main/frontend/cli/doc-cli.js"
MAIN_BUILT_IN_DIR = "built-in"
MAIN_TYPE_FILE = "built-in/type.yaml"

PACKAGE_CONFIG_FILE = "doc-package.yaml"
PACKAGE_DOC_ROOT_FILE = "doc/README.md"
PACKAGE_COMP_DIR = "comp-mdx"
PACKAGE_NAME_REGEX = re.compile(r"^[a-z][a-z0-9-]*$")
DOC_PAGE_DIR = ".doc-page"
DOC_PAGE_ENTRY_FILE = ".doc-page/entry.yaml"
COMP_MANIFEST_FILE = "comp.yaml"
COMP_GROUP_DEPTH_MAX = 8
TAG_NAME_REGEX = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
TYPE_FILE = "type.yaml"
AUTH_KIND_FILE = "auth-kind.yaml"
STORAGE_TYPE_FILE = "asset-storage-type.yaml"
SERVICE_TEMPLATE_FILE = "service-template.yaml"
SERVICE_TEMPLATE_DIR_LIST = [("service-template-app", "app"), ("service-template-infra", "infra")]
OBJECT_FRONTEND_DIR = "object-frontend"

# folders never read: what is installed or built, not written
DIR_SKIP_LIST = ["node_modules", "dist"]
TYPE_OBJECT_FRONTEND = "frontend.object"
TYPE_ITEM = "frontend.item"
TYPE_ROOT_OBJECT = "core.object"
TYPE_ROOT_RELATION = "core.relation"
TYPE_FRONTEND_KEY_LIST = ["modeList", "kindList", "assetKindList", "partitionList", "portalList"]

MANIFEST_SIZE_MAX = 2 * 1024 * 1024
DESCRIPTION_LENGTH_MAX = 1000
PROBLEM_COUNT_MAX = 500


class ZipTree:
    """the file tree of a commit, read from its zip."""

    def __init__(self, path_zip):
        self.zip_file = zipfile.ZipFile(path_zip)
        self.size_by_path = {info.filename: info.file_size for info in self.zip_file.infolist() if not info.is_dir()}

    def path_list(self):
        return list(self.size_by_path)

    def size_get(self, path):
        return self.size_by_path.get(path, 0)

    def read(self, path):
        return self.zip_file.read(path)

    def close(self):
        self.zip_file.close()


class DictTree:
    """a file tree given as { path: text or bytes } (tests)."""

    def __init__(self, file_by_path):
        self.file_by_path = {
            path: data.encode("utf-8") if isinstance(data, str) else data for path, data in file_by_path.items()
        }

    def path_list(self):
        return list(self.file_by_path)

    def size_get(self, path):
        return len(self.file_by_path.get(path, b""))

    def read(self, path):
        return self.file_by_path[path]


# ---------------------------------------------------------------- the parse


def commit_parse(tree):
    """the entries a commit declares: { parserVersion, entryList, problemList,
    summary: { countByKind, problemCount } }."""
    parse = _Parse(tree)
    is_main = parse.main_read()
    for dir_package in parse.dir_list_with(PACKAGE_CONFIG_FILE):
        parse.package_read(dir_package)
    for dir_page in parse.dir_list_with(DOC_PAGE_ENTRY_FILE):
        if dir_page not in parse.dir_package_set:
            parse.doc_page_read(dir_page)
    if is_main:
        parse.comp_built_in_read()
    parse.package_depend_name()
    parse.type_mark()
    entry_list = sorted(parse.entry_by_id.values(), key=lambda entry: (KIND_LIST.index(entry["kind"]), entry["name"]))
    count_by_kind = {kind: 0 for kind in KIND_LIST}
    for entry in entry_list:
        count_by_kind[entry["kind"]] += 1
    return {
        "parserVersion": PARSER_VERSION,
        "entryList": entry_list,
        "problemList": parse.problem_list[:PROBLEM_COUNT_MAX],
        "summary": {"countByKind": count_by_kind, "problemCount": len(parse.problem_list)},
    }


def count_text_get(count_by_kind):
    """what a parse found, in words: "6 packages, 94 components"; the kinds
    with nothing are left out."""
    part_list = [
        f"{count} {KIND_WORD_DICT[kind][0 if count == 1 else 1]}"
        for kind, count in ((kind, int(count_by_kind.get(kind) or 0)) for kind in KIND_LIST) if count
    ]
    return ", ".join(part_list) or "nothing of react-doc"


def entry_id_build(kind, name):
    return f"{kind}:{name}"


class _Parse:
    def __init__(self, tree):
        self.tree = tree
        self.path_set = set(tree.path_list())
        self.dir_set = set()
        for path in self.path_set:
            part_list = path.split("/")
            for index in range(1, len(part_list)):
                self.dir_set.add("/".join(part_list[:index]))
        self.entry_by_id = {}
        self.problem_list = []
        self.dir_package_set = set()
        self.main_owner = None

    # ------------------------------------------------------------- reading

    def problem_add(self, path, message):
        self.problem_list.append({"path": path, "message": message})

    def is_file(self, path):
        return path in self.path_set

    def is_dir(self, path):
        return path == "" or path in self.dir_set

    def dir_list_with(self, file_rel):
        """the folders holding file_rel (a path below them), in path order.
        a folder below one that is installed or built is left out."""
        dir_list = []
        suffix = "/" + file_rel
        for path in self.path_set:
            if path == file_rel:
                dir_list.append("")
            elif path.endswith(suffix):
                dir_list.append(path[: -len(suffix)])
        return sorted(one for one in dir_list if not _is_skipped(one))

    def child_dir_list(self, dir_path):
        prefix = f"{dir_path}/" if dir_path else ""
        name_set = set()
        for one in self.dir_set:
            if one.startswith(prefix) and "/" not in one[len(prefix):] and one != dir_path:
                name_set.add(one[len(prefix):])
        return sorted(name_set)

    def yaml_read(self, path):
        """a yaml file as a value; None (with a problem) when it cannot be
        read. an empty file is an empty mapping."""
        if self.tree.size_get(path) > MANIFEST_SIZE_MAX:
            self.problem_add(path, "the file is too large to be a manifest")
            return None
        text = ""
        try:
            text = self.tree.read(path).decode("utf-8")
            value = yaml.safe_load(text)
        except (yaml.YAMLError, UnicodeDecodeError) as error:
            # a file with placeholders ({{name}}) is a template files are made from, not a manifest
            if "{{" not in text:
                self.problem_add(path, f"not readable as yaml: {str(error).splitlines()[0] if str(error) else type(error).__name__}")
            return None
        return {} if value is None else value

    def entry_add(self, kind, name, owner, path, data, label="", description=""):
        """one entry. a name declared twice keeps the first, as the page does,
        and says so."""
        entry_id = entry_id_build(kind, name)
        if entry_id in self.entry_by_id:
            first = self.entry_by_id[entry_id]
            self.problem_add(path, f"{kind} {name} is declared twice: the one of {first['path']} is kept")
            return None
        entry = {
            "entryId": entry_id,
            "kind": kind,
            "name": name,
            "label": _text(label) or name,
            "description": _text(description)[:DESCRIPTION_LENGTH_MAX],
            "owner": owner,
            "path": path,
            "data": data,
        }
        self.entry_by_id[entry_id] = entry
        return entry

    # ---------------------------------------------------- the main project

    def main_read(self):
        """the react-doc checkout at the top of the tree, when the commit is
        one: the main project package, with what it brings itself."""
        if not (self.is_file(MAIN_CONFIG_FILE) and self.is_file(MAIN_CLI_FILE) and self.is_dir(MAIN_BUILT_IN_DIR)):
            return False
        package = {}
        if self.is_file(MAIN_PACKAGE_FILE):
            try:
                package = json.loads(self.tree.read(MAIN_PACKAGE_FILE).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self.problem_add(MAIN_PACKAGE_FILE, "not readable as json")
        name = _text(package.get("name")) or "react-doc"
        self.main_owner = {"kind": OWNER_MAIN, "name": name, "path": ""}
        self.entry_add(
            KIND_PACKAGE,
            name,
            self.main_owner,
            "",
            {
                "isMain": True,
                "version": _text(package.get("version")),
                "packageFile": MAIN_PACKAGE_FILE if package else "",
                "configFile": MAIN_CONFIG_FILE,
            },
            description=package.get("description"),
        )
        if self.is_file(MAIN_TYPE_FILE):
            self.type_file_read(MAIN_TYPE_FILE, self.main_owner, is_built_in=True)
        self.service_template_dir_read(MAIN_BUILT_IN_DIR, self.main_owner)
        return True

    def comp_built_in_read(self):
        """the components the main project defines in its own code: its config
        names them (compRegistry: tag -> id). an id a manifest of the commit
        declares is that component under one more tag; the others are the
        main project's own, with no manifest to read more from."""
        config = self.yaml_read(MAIN_CONFIG_FILE)
        registry = config.get("compRegistry") if isinstance(config, dict) else None
        if not isinstance(registry, dict):
            return
        tag_list_by_id = {}
        for tag_name, comp_id in registry.items():
            if isinstance(tag_name, str) and isinstance(comp_id, str) and comp_id:
                tag_list_by_id.setdefault(comp_id, []).append(tag_name)
        for comp_id in sorted(tag_list_by_id):
            tag_list = sorted(tag_list_by_id[comp_id])
            entry = self.entry_by_id.get(entry_id_build(KIND_COMP, comp_id))
            if entry is not None:
                entry["data"]["tagNameAliasList"] = [tag for tag in tag_list if tag != entry["data"]["tagName"]]
                continue
            self.entry_add(
                KIND_COMP,
                comp_id,
                self.main_owner,
                MAIN_CONFIG_FILE,
                {"tagName": tag_list[0], "tagNameAliasList": tag_list[1:], "isBuiltIn": True},
            )

    # ------------------------------------------------------------ packages

    def package_read(self, dir_package):
        path_config = _join(dir_package, PACKAGE_CONFIG_FILE)
        config = self.yaml_read(path_config)
        if not isinstance(config, dict):
            if config is not None:
                self.problem_add(path_config, "the config of a package is a mapping")
            return
        name = config.get("name")
        if isinstance(name, str) and "{{" in name:
            return  # a template a package is made from, not a package
        if not isinstance(name, str) or not PACKAGE_NAME_REGEX.match(name):
            self.problem_add(path_config, f"name is not the name of a package: {json.dumps(name)}")
            return
        self.dir_package_set.add(dir_package)
        owner = {"kind": OWNER_PACKAGE, "name": name, "path": dir_package}
        depend_list = []
        for one in config.get("packageDependList") or []:
            if isinstance(one, dict) and isinstance(one.get("name"), str):
                depend_list.append({"name": one["name"]})
            elif isinstance(one, dict) and isinstance(one.get("dir"), str):
                depend_list.append({"dir": one["dir"], "path": _path_resolve(dir_package, one["dir"])})
        if not self.is_file(_join(dir_package, PACKAGE_DOC_ROOT_FILE)):
            self.problem_add(path_config, f"the package {name} has no {PACKAGE_DOC_ROOT_FILE}")
        entry = self.entry_add(
            KIND_PACKAGE,
            name,
            owner,
            dir_package,
            {
                "isMain": False,
                "packageDependList": depend_list,
                "isDocPage": self.is_file(_join(dir_package, DOC_PAGE_ENTRY_FILE)),
            },
            description=config.get("description"),
        )
        if entry is None:
            return
        self.comp_dir_read(_join(dir_package, PACKAGE_COMP_DIR), owner, name)
        for file_name, reader in (
            (TYPE_FILE, self.type_file_read),
            (AUTH_KIND_FILE, self.auth_kind_file_read),
            (STORAGE_TYPE_FILE, self.storage_type_file_read),
        ):
            path = _join(dir_package, file_name)
            if self.is_file(path):
                reader(path, owner)
        self.service_template_dir_read(dir_package, owner)

    def package_depend_name(self):
        """a package another one needs by its folder ({ dir }) is given its
        name, when the commit holds a package there."""
        name_by_path = {
            entry["path"]: entry["name"] for entry in self.entry_by_id.values()
            if entry["kind"] == KIND_PACKAGE and not entry["data"].get("isMain")
        }
        for entry in self.entry_by_id.values():
            if entry["kind"] != KIND_PACKAGE:
                continue
            for depend in entry["data"].get("packageDependList") or []:
                if "name" not in depend and depend.get("path") in name_by_path:
                    depend["name"] = name_by_path[depend["path"]]

    # ----------------------------------------------------------- doc pages

    def doc_page_read(self, dir_page):
        path_entry = _join(dir_page, DOC_PAGE_ENTRY_FILE)
        config = self.yaml_read(path_entry)
        if not isinstance(config, dict):
            return
        doc_entry = config.get("docEntry") if isinstance(config.get("docEntry"), dict) else {}
        # a doc page has no name of its own (a workspace gives it an alias): its folder names it
        name = dir_page or "."
        folder_name = dir_page.split("/")[-1] if dir_page else "root"
        owner = {"kind": OWNER_DOC_PAGE, "name": name, "path": dir_page}
        package_list = [
            one for one in config.get("packageList") or [] if isinstance(one, dict) and ("name" in one or "dir" in one)
        ]
        self.entry_add(
            KIND_DOC_PAGE,
            name,
            owner,
            dir_page,
            {"title": _text(doc_entry.get("title")), "packageList": package_list},
            label=doc_entry.get("title") or folder_name,
        )
        dir_meta = _join(dir_page, DOC_PAGE_DIR)
        for dir_comp in self.doc_page_comp_dir_list(dir_meta):
            self.comp_dir_read(dir_comp, owner, folder_name)
        path_type = _join(dir_meta, TYPE_FILE)
        if self.is_file(path_type):
            self.type_file_read(path_type, owner)
        # the types travelling with one object
        dir_object = _join(dir_meta, OBJECT_FRONTEND_DIR)
        for child in self.child_dir_list(dir_object):
            path_type = _join(dir_object, child, TYPE_FILE)
            if self.is_file(path_type):
                self.type_file_read(path_type, owner)
        self.service_template_dir_read(dir_meta, owner)

    def doc_page_comp_dir_list(self, dir_meta):
        """the component folders of a doc page: those its comp.yaml names, or
        its comp-mdx/ folder."""
        path_config = _join(dir_meta, COMP_MANIFEST_FILE)
        if not self.is_file(path_config):
            return [_join(dir_meta, PACKAGE_COMP_DIR)]
        config = self.yaml_read(path_config)
        folder_list = config.get("folderList") if isinstance(config, dict) else None
        if not isinstance(folder_list, list):
            return [_join(dir_meta, PACKAGE_COMP_DIR)]
        dir_list = []
        for one in folder_list:
            path = one.get("path") if isinstance(one, dict) else one
            if isinstance(path, str):
                dir_list.append(_path_resolve(dir_meta, path))
        return dir_list

    # ---------------------------------------------------------- components

    def comp_dir_read(self, dir_comp, owner, id_prefix):
        """the manifests of a component folder: one at its top and any in its
        group folders, a folder before its children."""

        def folder_read(dir_current, depth):
            path_manifest = _join(dir_current, COMP_MANIFEST_FILE)
            if self.is_file(path_manifest):
                self.comp_manifest_read(path_manifest, owner, id_prefix)
            if depth >= COMP_GROUP_DEPTH_MAX:
                return
            for child in self.child_dir_list(dir_current):
                if not child.startswith(".") and child not in DIR_SKIP_LIST:
                    folder_read(_join(dir_current, child), depth + 1)

        if self.is_dir(dir_comp):
            folder_read(dir_comp, 0)

    def comp_manifest_read(self, path_manifest, owner, id_prefix):
        manifest = self.yaml_read(path_manifest)
        if not isinstance(manifest, dict):
            return
        mount_list = manifest.get("compList") if "compList" in manifest else [manifest]
        if not isinstance(mount_list, list):
            self.problem_add(path_manifest, "compList is a list")
            return
        dir_manifest = path_manifest.rsplit("/", 1)[0] if "/" in path_manifest else ""
        for index, mount in enumerate(mount_list):
            if not isinstance(mount, dict):
                self.problem_add(path_manifest, f"entry {index} of compList is not a mapping")
                continue
            tag_name = mount.get("tagName")
            if not isinstance(tag_name, str) or not TAG_NAME_REGEX.match(tag_name):
                self.problem_add(path_manifest, f"entry {index}: tagName is not a tag name: {json.dumps(tag_name)}")
                continue
            entry_rel = mount.get("entry")
            if not isinstance(entry_rel, str) or not entry_rel:
                self.problem_add(path_manifest, f"{tag_name}: entry (its module) is missing")
                continue
            entry_path = _path_resolve(dir_manifest, entry_rel)
            if not self.is_file(entry_path):
                self.problem_add(path_manifest, f"{tag_name}: its module {entry_rel} is not in the commit")
            comp_id = mount.get("id") if isinstance(mount.get("id"), str) and mount.get("id") else f"{id_prefix}/{tag_name}"
            data = {
                "tagName": tag_name,
                "entry": entry_rel,
                "entryPath": entry_path,
                "export": _text(mount.get("export")) or tag_name,
                "isIdDeclared": bool(mount.get("id")),
                "manifestPath": path_manifest,
            }
            if isinstance(mount.get("defineOptionsExport"), str):
                data["defineOptionsExport"] = mount["defineOptionsExport"]
            self.entry_add(KIND_COMP, comp_id, owner, dir_manifest, data, label=tag_name)

    # --------------------------------------------------------------- types

    def type_file_read(self, path, owner, is_built_in=False):
        config = self.yaml_read(path)
        type_list = config.get("typeList") if isinstance(config, dict) else None
        if not isinstance(type_list, list):
            if config is not None:
                self.problem_add(path, "a type file holds typeList, a list")
            return
        for index, declared in enumerate(type_list):
            if not isinstance(declared, dict) or not isinstance(declared.get("id"), str) or not declared["id"]:
                self.problem_add(path, f"entry {index} of typeList has no id")
                continue
            self.type_add(path, owner, declared, is_built_in)

    def type_add(self, path, owner, declared, is_built_in):
        type_id = declared["id"]
        type_kind = declared.get("kind") if declared.get("kind") in ("object", "relation") else "object"
        is_frontend_keys = any(declared.get(key) for key in TYPE_FRONTEND_KEY_LIST)
        extend_list = [one for one in declared.get("extendList") or [] if isinstance(one, str)]
        if not extend_list and type_id not in (TYPE_ROOT_OBJECT, TYPE_ROOT_RELATION):
            # the parents a type has when it names none
            if is_frontend_keys:
                extend_list = [TYPE_OBJECT_FRONTEND]
            else:
                extend_list = [TYPE_ROOT_RELATION if type_kind == "relation" else TYPE_ROOT_OBJECT]
        kind_list = declared.get("kindList") or declared.get("assetKindList") or []
        data = {
            "typeKind": type_kind,
            "icon": _text(declared.get("icon")),
            "extendList": extend_list,
            "isBuiltIn": bool(is_built_in),
            "isObjectFrontend": False,
            "isItemKind": False,
            "modeList": _brief_list(declared.get("modeList"), ["id", "label", "comp", "category", "isDefault"]),
            "kindList": _brief_list(kind_list, ["id", "kind", "label", "isInternal", "isHeld"]),
            "partitionList": _brief_list(declared.get("partitionList"), ["id", "label", "isGitIgnored", "isDefault"]),
            "portalList": _brief_list(declared.get("portalList"), ["id", "label", "comp", "deviceList"]),
            "declared": declared,
            "filePath": path,
        }
        entry = self.entry_add(
            KIND_TYPE, type_id, owner, path, data, label=declared.get("label"), description=declared.get("description")
        )
        if entry is None:
            return
        # a kind of data items a type declares is a type of its own, below frontend.item
        for kind in kind_list:
            if not isinstance(kind, dict) or not isinstance(kind.get("id"), str) or kind.get("kind"):
                continue  # a kind held from another type is declared there
            if kind.get("isInternal"):
                continue
            content = kind.get("content")
            self.entry_add(
                KIND_TYPE,
                f"{type_id}.{kind['id']}",
                owner,
                path,
                {
                    "typeKind": "object",
                    "icon": _text(kind.get("icon")),
                    "extendList": [one for one in kind.get("extendList") or [] if isinstance(one, str)] or [TYPE_ITEM],
                    "isBuiltIn": bool(is_built_in),
                    "isObjectFrontend": False,
                    "isItemKind": True,
                    "typeIdOfKind": type_id,
                    "contentForm": content.get("form") if isinstance(content, dict) else _text(content),
                    "modeList": [],
                    "kindList": [],
                    "partitionList": [],
                    "portalList": [],
                    "declared": kind,
                    "filePath": path,
                },
                label=kind.get("label") or kind["id"],
                description=kind.get("description"),
            )

    def type_mark(self):
        """which types are frontend object types: those below frontend.object
        along extendList, as far as the commit declares the way (a commit of
        packages alone has no built-in types: the rule of absent parents has
        named frontend.object already)."""
        type_by_id = {entry["name"]: entry for entry in self.entry_by_id.values() if entry["kind"] == KIND_TYPE}

        def is_below(type_id, seen):
            if type_id == TYPE_OBJECT_FRONTEND:
                return True
            entry = type_by_id.get(type_id)
            if entry is None or type_id in seen:
                return False
            seen.add(type_id)
            return any(is_below(parent, seen) for parent in entry["data"]["extendList"])

        for type_id, entry in type_by_id.items():
            if type_id != TYPE_OBJECT_FRONTEND and not entry["data"]["isItemKind"]:
                entry["data"]["isObjectFrontend"] = is_below(type_id, set())

    # ------------------------------------------ auth kinds, storage types

    def auth_kind_file_read(self, path, owner):
        self.declare_list_read(path, owner, "authKindList", KIND_AUTH_KIND, ["typeId"], "module")

    def storage_type_file_read(self, path, owner):
        self.declare_list_read(path, owner, "storageTypeList", KIND_STORAGE_TYPE, ["extends", "panelComp"], "driver")

    def declare_list_read(self, path, owner, list_key, kind, key_list, module_key):
        """a file of a package declaring things of one sort, each with an id
        and a module of the page."""
        config = self.yaml_read(path)
        declare_list = config.get(list_key) if isinstance(config, dict) else None
        if not isinstance(declare_list, list):
            if config is not None:
                self.problem_add(path, f"the file holds {list_key}, a list")
            return
        dir_file = path.rsplit("/", 1)[0] if "/" in path else ""
        for index, declared in enumerate(declare_list):
            if not isinstance(declared, dict) or not isinstance(declared.get("id"), str) or not declared["id"]:
                self.problem_add(path, f"entry {index} of {list_key} has no id")
                continue
            data = {key: declared[key] for key in key_list if key in declared}
            module = declared.get(module_key)
            if isinstance(module, dict) and isinstance(module.get("entry"), str):
                data["entry"] = module["entry"]
                data["entryPath"] = _path_resolve(dir_file, module["entry"])
                data["export"] = _text(module.get("export"))
                if not self.is_file(data["entryPath"]):
                    self.problem_add(path, f"{declared['id']}: its module {module['entry']} is not in the commit")
            else:
                self.problem_add(path, f"{declared['id']}: {module_key} (its module) is missing")
            data["declared"] = declared
            self.entry_add(
                kind, declared["id"], owner, path, data, label=declared.get("label"), description=declared.get("description")
            )

    # --------------------------------------------------- service templates

    def service_template_dir_read(self, dir_base, owner):
        """the service templates below the template folders of dir_base: a
        template is a folder {templateId}--{name} with its yaml file, any
        other folder a group searched in turn."""

        def folder_read(dir_current, template_kind, depth):
            for child in self.child_dir_list(dir_current):
                dir_child = _join(dir_current, child)
                path_config = _join(dir_child, SERVICE_TEMPLATE_FILE)
                if self.is_file(path_config):
                    self.service_template_read(path_config, dir_child, owner, template_kind)
                elif depth < COMP_GROUP_DEPTH_MAX and child not in DIR_SKIP_LIST + ["__pycache__"] and not child.startswith("."):
                    folder_read(dir_child, template_kind, depth + 1)

        for dir_name, template_kind in SERVICE_TEMPLATE_DIR_LIST:
            dir_template = _join(dir_base, dir_name)
            if self.is_dir(dir_template):
                folder_read(dir_template, template_kind, 0)

    def service_template_read(self, path_config, dir_template, owner, template_kind):
        config = self.yaml_read(path_config)
        if not isinstance(config, dict):
            return
        name = config.get("name")
        template_id = config.get("templateId")
        if not isinstance(name, str) or not isinstance(template_id, str):
            self.problem_add(path_config, "a service template has templateId and name")
            return
        self.entry_add(
            KIND_SERVICE_TEMPLATE,
            name,
            owner,
            dir_template,
            {
                "templateId": template_id,
                "templateKind": config.get("kind") or template_kind,
                "provision": _text(config.get("provision")),
                "versionId": _text(config.get("versionId")),
                "isScriptFound": self.is_file(_join(dir_template, "service.py")),
            },
            description=config.get("description"),
        )


# -------------------------------------------------------------------- pieces


def _text(value):
    return value if isinstance(value, str) else ""


def _join(*part_list):
    return "/".join(part for part in part_list if part)


def _is_skipped(dir_path):
    return any(part in DIR_SKIP_LIST for part in dir_path.split("/"))


def _path_resolve(dir_base, path_rel):
    """a path written relative to a folder of the tree -> its path in the
    tree. one leading out of the tree stays as it is: no file is there."""
    part_list = [part for part in dir_base.split("/") if part]
    for part in path_rel.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not part_list:
                return path_rel
            part_list.pop()
        else:
            part_list.append(part)
    return "/".join(part_list)


def _brief_list(value, key_list):
    """the mappings of a declared list, cut to the keys a listing shows."""
    if not isinstance(value, list):
        return []
    return [{key: one[key] for key in key_list if key in one} for one in value if isinstance(one, dict)]
