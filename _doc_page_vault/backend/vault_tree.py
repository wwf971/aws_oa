# the files of a root, as far as they are plain values: what a path is, how a
# folder is listed from the rows of its files, what a change list asks for,
# how a zip names its files. no table, no bucket, no react-doc here: this
# module is the grammar of the virtual file system, and vault_service.py puts
# it on rows and objects (@react-doc/backend_remote/aws/remote-vault-aws.md).
#
# a root is the folder of one doc page or of one workspace. a path is relative
# to its root and never leaves it:
#
#   guide/install.md        segments joined by "/"
#   .doc-page/entry.yaml    a segment may start with a dot
#   no "", ".", ".." segment, no "\", no control character, no leading or
#   trailing "/": there is nothing above a root, and no second spelling of a path
#
# a folder is not kept: it is there while a file lies below it (as git and an
# object storage have it). so a path is a file, or a folder, never both.

import hashlib
import mimetypes
import unicodedata

PATH_LENGTH_MAX = 1000          # in bytes of utf-8: a path is the sort key of its row
SEGMENT_LENGTH_MAX = 255
OP_WRITE = "write"
OP_DELETE = "delete"
OP_MOVE = "move"
OP_LIST = [OP_WRITE, OP_DELETE, OP_MOVE]

KIND_DIR = "dir"
KIND_FILE = "file"

# the content types a browser is told for what a doc page holds most; the
# rest by the table of the platform, else bytes
CONTENT_TYPE_BY_EXT = {
    "md": "text/markdown; charset=utf-8",
    "mdx": "text/markdown; charset=utf-8",
    "yaml": "text/yaml; charset=utf-8",
    "yml": "text/yaml; charset=utf-8",
    "json": "application/json",
    "txt": "text/plain; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "jsx": "text/javascript; charset=utf-8",
    "mjs": "text/javascript; charset=utf-8",
    "ts": "text/plain; charset=utf-8",
    "tsx": "text/plain; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "py": "text/x-python; charset=utf-8",
    "svg": "image/svg+xml",
    "rdoc": "application/octet-stream",
    "pack": "application/octet-stream",
}
CONTENT_TYPE_DEFAULT = "application/octet-stream"

# what a zip made on a desk carries beside the files of the folder
ZIP_SKIP_SEGMENT_LIST = ["__MACOSX"]
ZIP_SKIP_NAME_LIST = [".DS_Store", "Thumbs.db"]


class PathError(ValueError):
    """a path that is none."""


def path_read(value, label="path", is_empty_ok=False):
    """a path as a request gives it -> the one spelling kept. '' is the root
    itself (is_empty_ok: a folder to list)."""
    if not isinstance(value, str):
        raise PathError(f"{label} is a text")
    if value == "":
        if is_empty_ok:
            return ""
        raise PathError(f"{label} is not empty")
    if value.startswith("/") or value.endswith("/"):
        raise PathError(f'{label} neither starts nor ends with "/": {value!r}')
    path = unicodedata.normalize("NFC", value)
    if len(path.encode("utf-8")) > PATH_LENGTH_MAX:
        raise PathError(f"{label} is longer than a path may be ({PATH_LENGTH_MAX} bytes)")
    for segment in path.split("/"):
        if segment in ("", ".", ".."):
            raise PathError(f'{label} has a segment that is "", "." or "..": a path stays inside its root ({value!r})')
        if len(segment.encode("utf-8")) > SEGMENT_LENGTH_MAX:
            raise PathError(f"{label} has a segment longer than {SEGMENT_LENGTH_MAX} bytes")
        if "\\" in segment or any(ord(char) < 32 or ord(char) == 127 for char in segment):
            raise PathError(f'{label} has a "\\" or a control character: {value!r}')
    return path


def path_ancestor_list(path):
    """a/b/c.md -> ["a", "a/b"]: the folders the file lies in."""
    part_list = path.split("/")
    return ["/".join(part_list[:index]) for index in range(1, len(part_list))]


def path_name(path):
    return path.rsplit("/", 1)[-1]


def is_below(path, dir_path):
    """whether path lies below the folder dir_path ('' : the root)."""
    return dir_path == "" or path.startswith(f"{dir_path}/")


def content_type_guess(path):
    name = path_name(path)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in CONTENT_TYPE_BY_EXT:
        return CONTENT_TYPE_BY_EXT[ext]
    return mimetypes.guess_type(name)[0] or CONTENT_TYPE_DEFAULT


def hash_of(data):
    """the hash of the bytes of a file: what says that two contents are the
    same, and what a write names the content it changes by."""
    return hashlib.sha256(data).hexdigest()


def text_of(data):
    """the bytes as text when they are text (utf-8), else None."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def dir_item_list(file_list, dir_path):
    """the folders and files directly below dir_path, folders first, from the
    files lying below it: [{ name, kind, size, fileCount? , …file }]. a folder
    says how many files lie below it and their size. file_list: [{ path, size, … }]."""
    prefix = f"{dir_path}/" if dir_path else ""
    dir_dict = {}
    item_list = []
    for one in file_list:
        if not one["path"].startswith(prefix):
            continue
        rest = one["path"][len(prefix):]
        if "/" in rest:
            name = rest.split("/", 1)[0]
            folder = dir_dict.setdefault(name, {"name": name, "kind": KIND_DIR, "size": 0, "fileCount": 0})
            folder["size"] += int(one.get("size") or 0)
            folder["fileCount"] += 1
        else:
            item_list.append(dict(one, name=rest, kind=one.get("kind") or KIND_FILE))
    return [dir_dict[name] for name in sorted(dir_dict)] + sorted(item_list, key=lambda one: one["name"])


def tree_conflict_find(path_list, path_before_list=()):
    """a path that is a file and a folder at once among path_list (with the
    files already there, path_before_list), or None: (file path, a path below it)."""
    file_set = set(path_list) | set(path_before_list)
    for path in sorted(file_set):
        for ancestor in path_ancestor_list(path):
            if ancestor in file_set:
                return ancestor, path
    return None


# ---------------------------------------------------------------- change list
#
# every write of a root is one change list, applied whole or not at all
# (remote-vault-contract.md#files):
#
#   { op: "write", path, text | dataBase64 | uploadId, hashBase?, contentType? }
#   { op: "delete", path, hashBase? }          a file, or a folder with what lies below
#   { op: "move", from, to }                   a file, or a folder with what lies below


def change_list_read(value):
    """changeList as a request gives it -> [{ op, path | (from, to), … }], its
    paths in the one spelling kept. what a change brings (text, dataBase64,
    uploadId) is read by the service, which knows its limits."""
    if not isinstance(value, list) or not value:
        raise PathError("changeList is a list of at least one change")
    change_list = []
    for index, one in enumerate(value):
        label = f"change {index}"
        if not isinstance(one, dict) or one.get("op") not in OP_LIST:
            raise PathError(f"{label}: op is one of {', '.join(OP_LIST)}")
        change = dict(one)
        if one["op"] == OP_MOVE:
            change["from"] = path_read(one.get("from"), f"{label}: from")
            change["to"] = path_read(one.get("to"), f"{label}: to")
            if change["from"] == change["to"] or is_below(change["to"], change["from"]):
                raise PathError(f"{label}: a thing is not moved onto or into itself")
        else:
            change["path"] = path_read(one.get("path"), f"{label}: path")
        hash_base = one.get("hashBase")
        if hash_base is not None and not isinstance(hash_base, str):
            raise PathError(f"{label}: hashBase is a text")
        change_list.append(change)
    return change_list


# ------------------------------------------------------------------------ zip
#
# a root travels as one zip of its files, each at its path: what an import
# reads, what a snapshot is, what a person downloads (the same form as the
# zip of a commit of the code service).


def zip_name_list_read(name_list, is_top_folder_stripped=True):
    """the names of the files of a zip -> ([(name in the zip, path in the
    root)], skipped count). a zip of a folder made on a desk holds that
    folder at its top: when every file lies in one top folder, the paths are
    read from below it (is_top_folder_stripped). what a desk adds beside the
    files (__MACOSX/, .DS_Store) is skipped. raises PathError for a name that
    is no path."""
    kept_list = []
    skipped_count = 0
    for name in name_list:
        if name.endswith("/"):
            continue
        part_list = name.split("/")
        if any(part in ZIP_SKIP_SEGMENT_LIST for part in part_list) or part_list[-1] in ZIP_SKIP_NAME_LIST:
            skipped_count += 1
            continue
        kept_list.append(name)
    top_set = {name.split("/", 1)[0] for name in kept_list if "/" in name}
    is_stripped = is_top_folder_stripped and len(top_set) == 1 and all("/" in name for name in kept_list)
    pair_list = []
    for name in kept_list:
        path = name.split("/", 1)[1] if is_stripped else name
        pair_list.append((name, path_read(path.replace("\\", "/") if "\\" in path and "/" not in path else path, f"the file {name!r} of the zip")))
    if len({path for _name, path in pair_list}) != len(pair_list):
        raise PathError("the zip holds two files of one path")
    return pair_list, skipped_count
