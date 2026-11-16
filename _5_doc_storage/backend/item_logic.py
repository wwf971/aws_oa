# the rules of one asset item, with nothing behind them: no boto3, no clock,
# no id source. every function takes an item (a plain dict) and changes it;
# the caller (storage_service.py) reads the item before and writes it after.
# it is the python port of the item part of the local asset store of
# react-doc (@react-doc/main/frontend/plugin/doc-asset-store.ts, design in
# @react-doc/main/doc_page_impl_asset.md#stores-items-versions), so an item
# behaves the same wherever it is held: same events, same lock rules, same
# relinking when a version is deleted, same defaults from lang, same codes.
#
# START READING HERE. what one write does to an item:
#
#   item_create          a new item with its first version            event create
#   item_update          hashBase checked (-2) -> the head rewritten  event updateInPlace
#                        in place, or a new version made from it      event versionCreate
#   item_meta_set        lang, contentType, saveMode, component,      event metaSet
#                        owner, storagePreference
#   item_move            groupPath                                    event move
#   item_delete/restore  the deletion mark                            event delete / restore
#   item_lock_set        the item lock                                event lock / unlock
#   version_checkout     the head moves                               event checkout
#   version_delete       a version goes, the versions made from it    event versionDelete
#                        name its predecessors
#   version_lock_set     the lock of one version                      event lock / unlock
#   version_metadata_set the metadata of one version                  event versionMetadataSet
#   dependency_list_set/add/remove   what a version depends on        event dependencySet
#   item_import          an item built from the history it is given   no event
#
#   locks   a locked item accepts only item_lock_set; a locked version is
#           neither rewritten in place, deleted, nor given other metadata or
#           dependencies
#
# what differs from the local store, by the storage contract
# (@react-doc/package/aws-utils/doc/storage-contract.md): an item has no name
# (always ""), groupPath is the place inside the partition, every event
# carries the userId of the account, and the last EVENT_COUNT_MAX events are
# kept.
#
# an item as these functions hold it is the item of the contract plus, in
# every version, what the service keeps of its data:
#
#   isText     the bytes are valid utf-8 without a NUL byte
#   metadata   what the writer of the data says about it (a mapping)
#   dataId, dataPlace   where the bytes are: dataPlace row (a row of the
#              table) or s3 (an object of the bucket); set by the storage when
#              it places the bytes, by data_place_choose(), kept as they are here
#
# where the bytes of a version are kept is a wish of the item,
# storagePreference ('' the service decides, database, objectStorage), never a
# condition: data_place_choose() follows it as far as a row holds the bytes,
# for every version written after it. changing it moves no bytes.
#
# item_public() / version_public() give the shapes of the contract; the
# contract names the places database and objectStorage (DATA_PLACE_PUBLIC).
#
# env of a write: { time, userId, idMake }: the time text of the write
# (20261020_18495741+09), the user id of the account, a function making a new
# ms_48 id.
#
# errors are ItemError with the codes of the contract:
#   -1 bad request (a value out of its grammar, a rule broken),
#   -2 conflict (the data changed since it was read), -3 not found

import codecs
import copy
import hashlib
import json
import re

EVENT_COUNT_MAX = 200
GROUP_DEPTH_MAX = 8

SAVE_MODE_LIST = ("inPlace", "newVersion")
# '' (absent): the service decides by the size; the others are a wish
STORAGE_PREFERENCE_LIST = ("", "database", "objectStorage")
# where the bytes of a version are, as the service keeps it in the item, and
# as the contract answers it (versionList[].dataPlace)
DATA_PLACE_ROW = "row"
DATA_PLACE_S3 = "s3"
DATA_PLACE_PUBLIC = {DATA_PLACE_ROW: "database", DATA_PLACE_S3: "objectStorage"}
EVENT_TYPE_LIST = (
    "create", "updateInPlace", "versionCreate", "checkout", "versionDelete", "metaSet",
    "delete", "restore", "lock", "unlock", "dependencySet", "versionMetadataSet", "move",
)

CONTENT_TYPE_DEFAULT = "application/octet-stream"
FILE_EXT_DEFAULT = "bin"

# the file extension and the media type the data of a language gets
FILE_EXT_BY_LANG = {
    "": "txt", "yaml": "yaml", "yml": "yaml", "json": "json", "md": "md", "markdown": "md",
    "mdx": "mdx", "html": "html", "css": "css", "js": "js", "ts": "ts", "csv": "csv",
    "mermaid": "mmd",
}
CONTENT_TYPE_BY_LANG = {
    "": "text/plain", "yaml": "text/yaml", "yml": "text/yaml", "json": "application/json",
    "md": "text/markdown", "markdown": "text/markdown", "mdx": "text/mdx", "html": "text/html",
    "css": "text/css", "js": "text/javascript", "ts": "text/typescript", "csv": "text/csv",
    "mermaid": "text/plain",
}

ID_REGEX = re.compile(r"^[0-9a-z]{1,13}$")
OWNER_REF_REGEX = re.compile(r"^[a-zA-Z][a-zA-Z0-9.-]*:.+$", re.S)
GROUP_PART_BAD_REGEX = re.compile(r'[\\:*?"<>|\x00-\x1f]')
ASCII_PRINTABLE_REGEX = re.compile(r"^[\x20-\x7e]*$")


class ItemError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


# ----------------------------------------------------------- bytes of a version


def bytes_is_text(data):
    """a version is text when its bytes are valid utf-8 without a NUL byte."""
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def data_info_get(data):
    """what the item records of the bytes of a version: { size, hash, isText }.
    hash is the sha1 of the bytes, in hex."""
    return {"size": len(data), "hash": hashlib.sha1(data).hexdigest(), "isText": bytes_is_text(data)}


class DataInfoBuilder:
    """data_info_get for bytes that arrive in chunks (a large upload is never
    held whole)."""

    def __init__(self):
        self._hash = hashlib.sha1()
        self._size = 0
        self._is_text = True
        self._decoder = codecs.getincrementaldecoder("utf-8")("strict")

    def update(self, chunk):
        self._size += len(chunk)
        self._hash.update(chunk)
        if not self._is_text:
            return
        if b"\x00" in chunk:
            self._is_text = False
            return
        try:
            self._decoder.decode(chunk)
        except UnicodeDecodeError:
            self._is_text = False

    def result(self):
        if self._is_text:
            try:
                self._decoder.decode(b"", True)
            except UnicodeDecodeError:
                self._is_text = False
        return {"size": self._size, "hash": self._hash.hexdigest(), "isText": self._is_text}


# ------------------------------------------------------------------ normalizing


def id_is(value):
    return isinstance(value, str) and ID_REGEX.match(value) is not None


def text_get(value, name):
    """a text argument: absent is ''. numbers are written as text; anything
    else is a bad request."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    raise ItemError(-1, f"{name} must be a text")


def lang_normalize(lang):
    lang_text = text_get(lang, "lang").strip().lower()
    if lang_text == "asset":
        raise ItemError(-1, 'lang "asset" names a reference, not data')
    return lang_text


def file_ext_normalize(file_ext):
    text = text_get(file_ext, "fileExt").strip().lstrip(".").lower()
    return re.sub(r"[^0-9a-z]", "", text)


def content_type_get(content_type, lang):
    return text_get(content_type, "contentType").strip() or CONTENT_TYPE_BY_LANG.get(lang) or CONTENT_TYPE_DEFAULT


def save_mode_get(item):
    """the effective save mode: the written one, else in place."""
    return "newVersion" if item.get("saveMode") == "newVersion" else "inPlace"


def storage_preference_get(value):
    """where an item wishes the bytes of its versions kept: '', database or
    objectStorage. absent and null are '' (the service decides), as in the
    local store (storagePreferenceNormalize); anything else is a bad request."""
    if value is None:
        return ""
    if not isinstance(value, str) or value not in STORAGE_PREFERENCE_LIST:
        raise ItemError(-1, f"storagePreference must be '', database or objectStorage, got {json.dumps(value)}")
    return value


def data_place_choose(storage_preference, size, limit):
    """where the bytes of a version written now are kept: row or s3.
    limit: { dataInlineMax, dataRowAutoMax } of the deployment.
      ''              a row up to dataRowAutoMax, the bucket when larger
      database        a row while the bytes fit one (dataInlineMax)
      objectStorage   the bucket, however small
    a row never holds more than dataInlineMax, whatever is asked: a wish
    that cannot be met is not a refusal, the bytes go to the bucket."""
    if storage_preference == "objectStorage":
        return DATA_PLACE_S3
    size_row_max = limit["dataInlineMax"] if storage_preference == "database" else limit["dataRowAutoMax"]
    return DATA_PLACE_ROW if size <= min(size_row_max, limit["dataInlineMax"]) else DATA_PLACE_S3


def data_place_public(version):
    """the place of the bytes of a version as the contract names it. every
    version the service holds was placed (an item written before the
    preference existed has row or s3 too); None while a write has not placed
    the bytes yet."""
    return DATA_PLACE_PUBLIC.get(version.get("dataPlace"))


def name_refuse(name):
    """an item of a remote partition has no name: what people call it is the
    name of its record."""
    if text_get(name, "name").strip() != "":
        raise ItemError(-1, "an item held by the storage service has no name; name its record instead")


def group_path_normalize(value):
    """a path of group folders: "a/b", trimmed of slashes; '' is the top. a
    part may not be empty, nor start with a dot, and is in ASCII."""
    text = text_get(value, "groupPath").strip().replace("\\", "/").strip("/")
    if text == "":
        return ""
    part_list = text.split("/")
    if len(part_list) > GROUP_DEPTH_MAX:
        raise ItemError(-1, f"a group is at most {GROUP_DEPTH_MAX} folders deep")
    for part in part_list:
        if part == "" or part.startswith(".") or GROUP_PART_BAD_REGEX.search(part):
            raise ItemError(-1, f'not a group folder name: "{part}"')
        if not ASCII_PRINTABLE_REGEX.match(part):
            raise ItemError(-1, f'a group folder name is in ASCII only: "{part}"')
    return "/".join(part_list)


def group_path_is_in(group_path, group):
    """the group itself, or a group inside it."""
    return group_path == group or group_path.startswith(f"{group}/")


def component_normalize(value):
    """the component the data of an item is for: { name }, or None for null."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ItemError(-1, "component must be a mapping { name }, or null to remove it")
    name = text_get(value.get("name"), "component.name").strip()
    if not name:
        raise ItemError(-1, "component needs a name (the tag name of the component)")
    return {"name": name}


def owner_normalize(value):
    """the object the data of an item belongs to: { ref, role? } with a
    reference {namespace}:{local}, or None for null."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ItemError(-1, "owner must be a mapping { ref, role? }, or null to remove it")
    ref = text_get(value.get("ref"), "owner.ref").strip()
    if not OWNER_REF_REGEX.match(ref):
        raise ItemError(-1, "owner.ref must be an item reference {namespace}:{local}")
    role = text_get(value.get("role"), "owner.role").strip()
    return {"ref": ref, "role": role} if role else {"ref": ref}


def version_metadata_normalize(value):
    """a mapping of plain values; a copy, so the caller's is not kept."""
    if not isinstance(value, dict):
        raise ItemError(-1, "versionMetadata must be a mapping")
    return copy.deepcopy(value)


def source_path_normalize(value):
    text = text_get(value, "path").strip().replace("\\", "/")
    text = re.sub(r"/{2,}", "/", text)
    if len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    return text


def source_path_is_rooted(text):
    """a source path names a root: ~root/..., ~page:root/..."""
    return len(text) > 1 and text.startswith("~") and text[1] != "/"


def dependency_normalize(one):
    """what the data of a version depends on: { type: source, path } or
    { type: asset, itemId, versionId? }."""
    if not isinstance(one, dict):
        raise ItemError(-1, "a dependency must be a mapping with a type")
    if one.get("type") == "source":
        path_text = source_path_normalize(one.get("path"))
        if not source_path_is_rooted(path_text):
            raise ItemError(
                -1,
                f"a source dependency names a file by its source path (~page:root/...): {json.dumps(one.get('path'))}",
            )
        return {"type": "source", "path": path_text}
    if one.get("type") == "asset":
        item_id = one.get("itemId")
        if not id_is(item_id):
            raise ItemError(-1, f"an asset dependency names an item by id: {json.dumps(item_id)}")
        version_id = one.get("versionId")
        if version_id is None or version_id == "" or version_id == "head":
            return {"type": "asset", "itemId": item_id}
        return {"type": "asset", "itemId": item_id, "versionId": text_get(version_id, "versionId")}
    raise ItemError(-1, f"unknown dependency type: {json.dumps(one.get('type'))} (source or asset)")


def dependency_is_same(a, b):
    if a["type"] != b["type"]:
        return False
    if a["type"] == "source":
        return a["path"] == b["path"]
    return a["itemId"] == b["itemId"] and a.get("versionId", "") == b.get("versionId", "")


def dependency_list_normalize(list_input):
    if not isinstance(list_input, list):
        raise ItemError(-1, "dependencyList must be a list")
    result = []
    for one in list_input:
        dependency = dependency_normalize(one)
        if not any(dependency_is_same(kept, dependency) for kept in result):
            result.append(dependency)
    return result


def dependency_list_read(list_input):
    """the list as an imported item holds it: what is not a dependency is dropped."""
    if not isinstance(list_input, list):
        return []
    result = []
    for one in list_input:
        try:
            result.append(dependency_normalize(one))
        except ItemError:
            pass
    return result


def event_normalize(one):
    """an event of an imported item, or None when it is not one."""
    if not isinstance(one, dict):
        return None
    event_type = one.get("eventType")
    if event_type not in EVENT_TYPE_LIST:
        return None
    time_text = one.get("time")
    event = {"eventType": event_type, "time": time_text if isinstance(time_text, str) else ""}
    if isinstance(one.get("versionId"), str) and one["versionId"] != "":
        event["versionId"] = one["versionId"]
    if isinstance(one.get("placeFrom"), str):
        event["placeFrom"] = one["placeFrom"]
    if isinstance(one.get("placeTo"), str):
        event["placeTo"] = one["placeTo"]
    if isinstance(one.get("userId"), str) and one["userId"] != "":
        event["userId"] = one["userId"]
    return event


# --------------------------------------------------------------- inside an item


def event_add(item, env, event_type, version_id=None, place_from=None, place_to=None):
    """every write appends its event, with the user id of the account; the
    last EVENT_COUNT_MAX events are kept."""
    event = {"eventType": event_type, "time": env["time"]}
    if version_id is not None:
        event["versionId"] = version_id
    if place_from is not None:
        event["placeFrom"] = place_from
        event["placeTo"] = place_to
    event["userId"] = env["userId"]
    item["eventList"].append(event)
    del item["eventList"][:-EVENT_COUNT_MAX]


def version_get(item, version_id):
    for version in item["versionList"]:
        if version["versionId"] == version_id:
            return version
    raise ItemError(-3, f"version {version_id} not found in item {item['itemId']}")


def version_id_resolve(item, version_id_requested):
    """'head', '' or nothing names the head of the item."""
    if version_id_requested is None or version_id_requested == "" or version_id_requested == "head":
        version_id = item["versionIdHead"]
    else:
        version_id = text_get(version_id_requested, "versionId")
    version_get(item, version_id)
    return version_id


def item_unlocked_check(item):
    if item["isLocked"]:
        raise ItemError(-1, f"item {item['itemId']} is locked; unlock it first")


def version_unlocked_check(item, version_id, action):
    """action: what the locked version cannot be, for the message."""
    if version_get(item, version_id)["isLocked"]:
        raise ItemError(-1, f"version {version_id} is locked and cannot be {action}")


def version_build(version_id, version_id_prev_list, time_text, note, data_info, dependency_list, metadata):
    return {
        "versionId": version_id,
        "versionIdPrevList": version_id_prev_list,
        "time": time_text,
        "note": text_get(note, "note"),
        "size": data_info["size"],
        "hash": data_info["hash"],
        "isLocked": False,
        "dependencyList": dependency_list,
        "isText": data_info["isText"],
        "metadata": metadata,
    }


def version_id_make(item, env):
    version_id_list = [version["versionId"] for version in item["versionList"]]
    while True:
        version_id = env["idMake"]()
        if version_id not in version_id_list:
            return version_id


def item_size_get(item):
    """the bytes the item holds: every version of it."""
    return sum(version["size"] for version in item["versionList"])


# ------------------------------------------------------------------------ writes


def item_create(input, data_info, env):
    """a new item with its first version.
    input: lang, contentType?, fileExt?, component?, owner?, saveMode?,
    storagePreference?, groupPath?, note?, dependencyList?, versionMetadata?,
    and the ids the caller brings: itemId?, versionId? (made here when
    absent). the item always says its storagePreference ('' when absent)."""
    group_path = group_path_normalize(input.get("groupPath"))
    owner = owner_normalize(input.get("owner"))
    dependency_list = dependency_list_normalize(input["dependencyList"] if input.get("dependencyList") is not None else [])
    version_metadata = version_metadata_normalize(input["versionMetadata"] if input.get("versionMetadata") is not None else {})
    component = component_normalize(input.get("component"))
    if "saveMode" in input and input["saveMode"] not in SAVE_MODE_LIST:
        raise ItemError(-1, f"saveMode must be inPlace or newVersion, got {json.dumps(input['saveMode'])}")
    storage_preference = storage_preference_get(input.get("storagePreference"))
    name_refuse(input.get("name"))
    lang = lang_normalize(input.get("lang"))
    item_id = id_brought_get(input.get("itemId"), "itemId") or env["idMake"]()
    version_id = id_brought_get(input.get("versionId"), "versionId") or env["idMake"]()
    time_text = env["time"]
    item = {
        "itemId": item_id,
        "name": "",
        "lang": lang,
        "contentType": content_type_get(input.get("contentType"), lang),
        "fileExt": file_ext_normalize(input.get("fileExt")) or FILE_EXT_BY_LANG.get(lang) or FILE_EXT_DEFAULT,
        "storagePreference": storage_preference,
        "versionIdHead": version_id,
        "isDeleted": False,
        "isLocked": False,
        "timeCreated": time_text,
        "groupPath": group_path,
        "revision": 0,
        "versionList": [
            version_build(version_id, [], time_text, input.get("note"), data_info, dependency_list, version_metadata)
        ],
        "eventList": [],
    }
    if component:
        item["component"] = component
    if owner:
        item["owner"] = owner
    if "saveMode" in input:
        item["saveMode"] = input["saveMode"]
    event_add(item, env, "create", version_id)
    return item


def id_brought_get(value, name):
    """an id the caller brings: '' when it brings none."""
    if value is None or value == "":
        return ""
    if not id_is(value):
        raise ItemError(-1, f"{name} is not an id (ms_48: 1 to 13 characters of 0-9 a-z): {json.dumps(value)}")
    return value


def item_update(item, input, data_info, env):
    """the data of the head replaced, or a new version made from the head.
    input: hashBase, mode?, note?, dependencyList?, versionMetadata?
      hashBase         the hash of the head the caller started from; another
                       head here means somebody else wrote meanwhile (-2)
      mode             inPlace | newVersion; absent: the saveMode of the item,
                       in place when it has none
      dependencyList   absent: the list of the version the data replaces or is
                       made from is kept
      versionMetadata  absent: the metadata of that version is kept
    returns { versionId, mode }: the version that holds the new data."""
    dependency_list_next = None
    if "dependencyList" in input:
        dependency_list_next = dependency_list_normalize(input["dependencyList"])
    version_metadata_next = None
    if "versionMetadata" in input:
        version_metadata_next = version_metadata_normalize(input["versionMetadata"])
    item_unlocked_check(item)
    if item["isDeleted"]:
        raise ItemError(-1, "the item is deleted; restore it first")
    mode = input.get("mode") if input.get("mode") is not None else save_mode_get(item)
    if mode not in SAVE_MODE_LIST:
        raise ItemError(-1, f"mode must be inPlace or newVersion, got {json.dumps(mode)}")
    head = version_get(item, item["versionIdHead"])
    if mode == "inPlace":
        version_unlocked_check(item, head["versionId"], "rewritten in place; save as a new version")
    if not isinstance(input.get("hashBase"), str) or head["hash"] != input["hashBase"]:
        raise ItemError(-2, "the asset changed since it was loaded; the update was not applied")
    time_text = env["time"]
    if mode == "newVersion":
        version_id = version_id_make(item, env)
        dependency_list = dependency_list_next
        if dependency_list is None:
            dependency_list = copy.deepcopy(head["dependencyList"])
        metadata = version_metadata_next
        if metadata is None:
            metadata = copy.deepcopy(head.get("metadata") or {})
        item["versionList"].append(
            version_build(version_id, [head["versionId"]], time_text, input.get("note"), data_info, dependency_list, metadata)
        )
        item["versionIdHead"] = version_id
        event_add(item, env, "versionCreate", version_id)
        return {"versionId": version_id, "mode": mode}
    head["size"] = data_info["size"]
    head["hash"] = data_info["hash"]
    head["isText"] = data_info["isText"]
    if "note" in input and input["note"] is not None:
        head["note"] = text_get(input["note"], "note")
    if dependency_list_next is not None:
        head["dependencyList"] = dependency_list_next
    if version_metadata_next is not None:
        head["metadata"] = version_metadata_next
    event_add(item, env, "updateInPlace", head["versionId"])
    return {"versionId": head["versionId"], "mode": mode}


def item_delete(item, env):
    """the deletion mark: every version stays; undone by item_restore."""
    item_unlocked_check(item)
    item["isDeleted"] = True
    event_add(item, env, "delete")


def item_restore(item, env):
    item_unlocked_check(item)
    item["isDeleted"] = False
    event_add(item, env, "restore")


def item_meta_set(item, change, env):
    """lang, contentType, saveMode, component, owner, storagePreference of
    the item; a key that is absent is kept. saveMode null removes the key (the
    item falls back to in place); component null and owner null remove them;
    storagePreference null is '' (the service decides). the file extension is
    decided at creation and kept. a new storagePreference moves no bytes: the
    versions written before stay where they are, the next write follows it."""
    item_unlocked_check(item)
    name_refuse(change.get("name"))
    if "storagePreference" in change:
        item["storagePreference"] = storage_preference_get(change["storagePreference"])
    if "lang" in change:
        item["lang"] = lang_normalize(change["lang"])
    if "contentType" in change:
        item["contentType"] = text_get(change["contentType"], "contentType").strip() or CONTENT_TYPE_DEFAULT
    if "saveMode" in change:
        if change["saveMode"] is None:
            item.pop("saveMode", None)
        elif change["saveMode"] in SAVE_MODE_LIST:
            item["saveMode"] = change["saveMode"]
        else:
            raise ItemError(-1, f"saveMode must be inPlace or newVersion, got {json.dumps(change['saveMode'])}")
    if "component" in change:
        component = component_normalize(change["component"])
        if component:
            item["component"] = component
        else:
            item.pop("component", None)
    if "owner" in change:
        owner = owner_normalize(change["owner"])
        if owner:
            item["owner"] = owner
        else:
            item.pop("owner", None)
    event_add(item, env, "metaSet")


def item_move(item, group_path_input, env):
    """the item put into other groups ('' the top). returns False when it is
    there already: nothing is written."""
    item_unlocked_check(item)
    group_path = group_path_normalize(group_path_input)
    if group_path == item["groupPath"]:
        return False
    place_from = item["groupPath"]
    item["groupPath"] = group_path
    event_add(item, env, "move", place_from=place_from, place_to=group_path)
    return True


def group_move_list_get(item_list, group_path_from_input, group_path_to_input, is_target_checked=True):
    """a group renamed or moved: the items that go with it, each with the
    group path it gets, as [(item, groupPathNext)]. refused when the target
    holds items already, or when a locked item is inside.
    is_target_checked False: for the rest of a group that moves in several
    writes, whose target holds the items moved before."""
    group_path_from = group_path_normalize(group_path_from_input)
    group_path_to = group_path_normalize(group_path_to_input)
    if not group_path_from or not group_path_to:
        raise ItemError(-1, "a group is named by a path of folders inside the partition")
    if group_path_from == group_path_to:
        return []
    move_list = []
    for item in item_list:
        if not group_path_is_in(item["groupPath"], group_path_from):
            continue
        if item["isLocked"]:
            raise ItemError(-1, f"the item {item['itemId']} in the group is locked")
        move_list.append((item, group_path_to + item["groupPath"][len(group_path_from):]))
    if not move_list:
        return []
    if is_target_checked and any(group_path_is_in(item["groupPath"], group_path_to) for item in item_list):
        raise ItemError(-1, f"the group {group_path_to} exists already")
    return move_list


def item_group_set(item, group_path, env):
    """the place of an item that goes with its group (group_move_list_get)."""
    place_from = item["groupPath"]
    item["groupPath"] = group_path
    event_add(item, env, "move", place_from=place_from, place_to=group_path)


def version_checkout(item, version_id_requested, env):
    """the head moves to an existing version; a later new version branches from it."""
    item_unlocked_check(item)
    version_id = version_id_resolve(item, version_id_requested)
    item["versionIdHead"] = version_id
    event_add(item, env, "checkout", version_id)
    return version_id


def version_delete(item, version_id_requested, env):
    """a version goes. the head cannot be deleted. the versions made from the
    deleted one now name its own previous versions, so the ancestry of every
    remaining version is kept. returns the version taken off."""
    item_unlocked_check(item)
    version_id = version_id_resolve(item, version_id_requested)
    version = version_get(item, version_id)
    version_unlocked_check(item, version_id, "deleted")
    if item["versionIdHead"] == version_id:
        raise ItemError(-1, "the head version cannot be deleted; set another head first")
    if len(item["versionList"]) == 1:
        raise ItemError(-1, "the only version of an item cannot be deleted; delete the item")
    item["versionList"] = [one for one in item["versionList"] if one["versionId"] != version_id]
    for one in item["versionList"]:
        if version_id not in one["versionIdPrevList"]:
            continue
        prev_list_next = []
        for prev_id in one["versionIdPrevList"]:
            replacement_list = version["versionIdPrevList"] if prev_id == version_id else [prev_id]
            for id_text in replacement_list:
                if id_text not in prev_list_next:
                    prev_list_next.append(id_text)
        one["versionIdPrevList"] = prev_list_next
    event_add(item, env, "versionDelete", version_id)
    return version


def is_locked_check(is_locked):
    if not isinstance(is_locked, bool):
        raise ItemError(-1, "isLocked must be true or false")


def item_lock_set(item, is_locked, env):
    """the item lock: the one write a locked item accepts is its unlock.
    returns False when the lock is that already: nothing is written."""
    is_locked_check(is_locked)
    if item["isLocked"] == is_locked:
        return False
    item["isLocked"] = is_locked
    event_add(item, env, "lock" if is_locked else "unlock")
    return True


def version_lock_set(item, version_id_requested, is_locked, env):
    """the lock of one version; changing it is a change of the item, so a
    locked item refuses it. returns False when nothing is written."""
    item_unlocked_check(item)
    is_locked_check(is_locked)
    version_id = version_id_resolve(item, version_id_requested)
    version = version_get(item, version_id)
    if version["isLocked"] == is_locked:
        return False
    version["isLocked"] = is_locked
    event_add(item, env, "lock" if is_locked else "unlock", version_id)
    return True


def version_metadata_set(item, version_id_requested, metadata_input, env):
    """the metadata of one version replaced. it describes the data of the
    version, so a locked version keeps it, like its bytes. returns the id of
    the version."""
    metadata = version_metadata_normalize(metadata_input)
    item_unlocked_check(item)
    version_id = version_id_resolve(item, version_id_requested)
    version_unlocked_check(item, version_id, "given other metadata")
    version_get(item, version_id)["metadata"] = metadata
    event_add(item, env, "versionMetadataSet", version_id)
    return version_id


def dependency_list_set(item, version_id_requested, dependency_list_input, env):
    """the dependencies of one version replaced; a locked version keeps them."""
    item_unlocked_check(item)
    version_id = version_id_resolve(item, version_id_requested)
    version_unlocked_check(item, version_id, "given other dependencies")
    version_get(item, version_id)["dependencyList"] = dependency_list_normalize(dependency_list_input)
    event_add(item, env, "dependencySet", version_id)
    return True


def dependency_add(item, version_id_requested, dependency_input, env):
    """one dependency added. returns False when the version has it already:
    nothing is written."""
    dependency = dependency_normalize(dependency_input)
    version_id = version_id_resolve(item, version_id_requested)
    dependency_list = version_get(item, version_id)["dependencyList"]
    if any(dependency_is_same(one, dependency) for one in dependency_list):
        return False
    return dependency_list_set(item, version_id, dependency_list + [dependency], env)


def dependency_remove(item, version_id_requested, dependency_input, env):
    """one dependency taken off. returns False when the version does not have it."""
    dependency = dependency_normalize(dependency_input)
    version_id = version_id_resolve(item, version_id_requested)
    dependency_list = version_get(item, version_id)["dependencyList"]
    dependency_list_next = [one for one in dependency_list if not dependency_is_same(one, dependency)]
    if len(dependency_list_next) == len(dependency_list):
        return False
    return dependency_list_set(item, version_id, dependency_list_next, env)


# ------------------------------------------------------------------------ import


def item_import(input, version_input_by_id, env):
    """an item built from the history it is given: its metadata, its versions
    in their order with their ids, its events. no event is added: the history
    is the one given.
    input: the item as another storage point answered it.
    version_input_by_id: { versionId: { dataInfo, metadata? } }: what was
    read of the bytes given for each version, and its metadata. every version
    of the item needs its bytes, and bytes are given for its versions only.
    what the item says of size and hash is not trusted: they are those of the
    bytes; nor what its versions say of dataPlace: the bytes are placed here,
    by the storagePreference the item brings (kept, so the target keeps the
    bytes as the source was asked to)."""
    if not isinstance(input, dict):
        raise ItemError(-1, "item must be a mapping")
    # a name the item had in a local store is not kept: its record names it
    item_id = id_brought_get(input.get("itemId"), "item.itemId") or env["idMake"]()
    lang = lang_normalize(input.get("lang"))
    # the contract refuses a preference outside the three on every write, an
    # import too (absent or null, as from an item written before it, is '')
    storage_preference = storage_preference_get(input.get("storagePreference"))
    time_created = text_get(input.get("timeCreated"), "item.timeCreated") or env["time"]
    version_list_input = input.get("versionList")
    if not isinstance(version_list_input, list) or len(version_list_input) == 0:
        raise ItemError(-1, "item.versionList must be a list with one version at least")
    version_list = []
    version_id_seen = set()
    for version_input in version_list_input:
        if not isinstance(version_input, dict):
            raise ItemError(-1, "a version of item.versionList must be a mapping")
        version_id = id_brought_get(version_input.get("versionId"), "versionId")
        if not version_id:
            raise ItemError(-1, "a version of item.versionList needs its versionId")
        if version_id in version_id_seen:
            raise ItemError(-1, f"version {version_id} is twice in item.versionList")
        version_id_seen.add(version_id)
        data_input = version_input_by_id.get(version_id)
        if data_input is None:
            raise ItemError(-1, f"the data of version {version_id} is missing in versionList")
        prev_list_input = version_input.get("versionIdPrevList")
        prev_list = [one for one in prev_list_input if isinstance(one, str)] if isinstance(prev_list_input, list) else []
        metadata = data_input.get("metadata")
        version = version_build(
            version_id,
            prev_list,
            text_get(version_input.get("time"), "version.time") or time_created,
            version_input.get("note"),
            data_input["dataInfo"],
            dependency_list_read(version_input.get("dependencyList")),
            version_metadata_normalize(metadata if metadata is not None else {}),
        )
        version["isLocked"] = version_input.get("isLocked") is True
        version_list.append(version)
    for version_id in version_input_by_id:
        if version_id not in version_id_seen:
            raise ItemError(-1, f"version {version_id} of versionList is not a version of the item")
    version_id_head = input.get("versionIdHead")
    if version_id_head not in version_id_seen:
        raise ItemError(-1, f"item.versionIdHead is not a version of the item: {json.dumps(version_id_head)}")
    event_list = []
    event_list_input = input.get("eventList")
    for one in event_list_input if isinstance(event_list_input, list) else []:
        event = event_normalize(one)
        if event:
            event_list.append(event)
    if not event_list:
        event_list.append({"eventType": "create", "time": time_created})
    item = {
        "itemId": item_id,
        "name": "",
        "lang": lang,
        "contentType": content_type_get(input.get("contentType"), lang),
        "fileExt": file_ext_normalize(input.get("fileExt")) or FILE_EXT_DEFAULT,
        "storagePreference": storage_preference,
        "versionIdHead": version_id_head,
        "isDeleted": input.get("isDeleted") is True,
        "isLocked": input.get("isLocked") is True,
        "timeCreated": time_created,
        "groupPath": group_path_normalize(input.get("groupPath")),
        "revision": 0,
        "versionList": version_list,
        "eventList": event_list[-EVENT_COUNT_MAX:],
    }
    if input.get("saveMode") in SAVE_MODE_LIST:
        item["saveMode"] = input["saveMode"]
    # an owner or a component that is not well formed is left out, as on a read
    for key, normalize in (("component", component_normalize), ("owner", owner_normalize)):
        try:
            value = normalize(input.get(key))
        except ItemError:
            value = None
        if value:
            item[key] = value
    return item


# ------------------------------------------------------- the shapes of the contract

VERSION_KEY_PUBLIC_LIST = (
    "versionId", "versionIdPrevList", "time", "note", "size", "hash", "isLocked", "dependencyList",
)


def version_entry_public(version):
    """a version of the versionList of an item, as the contract answers it:
    no data, and of where the service keeps it only the place
    (database | objectStorage), so a reader of the index knows what a read
    costs. the blob id stays inside."""
    entry = {key: version[key] for key in VERSION_KEY_PUBLIC_LIST}
    data_place = data_place_public(version)
    if data_place is not None:
        entry["dataPlace"] = data_place
    return entry


def item_public(item):
    """the item as the contract answers it: no data of a version. an item
    written before storagePreference existed has none: it is ''."""
    result = {
        "itemId": item["itemId"],
        "name": "",
        "lang": item["lang"],
        "contentType": item["contentType"],
        "fileExt": item["fileExt"],
    }
    for key in ("component", "owner", "saveMode"):
        if key in item:
            result[key] = item[key]
    result.update({
        "storagePreference": item.get("storagePreference", ""),
        "versionIdHead": item["versionIdHead"],
        "isDeleted": item["isDeleted"],
        "isLocked": item["isLocked"],
        "timeCreated": item["timeCreated"],
        "groupPath": item["groupPath"],
        "revision": item.get("revision", 0),
        "versionList": [version_entry_public(version) for version in item["versionList"]],
        "eventList": item["eventList"],
    })
    return result


def version_public(version):
    """a version as the contract answers it, without its data."""
    return {
        "versionId": version["versionId"],
        "size": version["size"],
        "hash": version["hash"],
        "isText": version["isText"],
        "metadata": version.get("metadata") or {},
    }
