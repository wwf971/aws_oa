# unit test of the item rules (backend/item_logic.py): pure, no aws, runs in
# well under a second. the rules are those of the local asset store of
# react-doc (doc-asset-store.ts); what is checked here is what that store
# does for one item: events, locks, save modes, the relinking when a version
# is deleted, the defaults from lang, the codes -1 / -2 / -3. and what is the
# service's own: where the bytes of a version are kept (the storagePreference
# of the item, data_place_choose) and how the contract names the place.
#
#   python3 test_item_logic.py

import hashlib
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF / "backend"))
sys.path.insert(0, str(DIR_SELF.parent / "aws_utils"))

from aws_utils import TestFail, check, check_count, step

import item_logic
from id_util import id_ms48_generate, id_ms48_is, id_ms48_time_get
from item_logic import ItemError
from time_text import time_text_get, time_zone_parse

TIME = "20261020_18495741+09"
USER_ID = "user0000000000aa"


def env_make():
    return {"time": TIME, "userId": USER_ID, "idMake": id_ms48_generate}


def info(data):
    return item_logic.data_info_get(data)


def code_of(func, *args):
    """the code of the ItemError a call raises; 0 when it raises none."""
    try:
        func(*args)
    except ItemError as error:
        return error.code
    return 0


def item_make(**input):
    input.setdefault("lang", "yaml")
    return item_logic.item_create(input, info(b"a: 1\n"), env_make())


def event_last(item):
    return item["eventList"][-1]


def test_id_and_time():
    step("ids and times")
    id_text = id_ms48_generate(time_ms=1792493397410)
    check(id_ms48_is(id_text) and len(id_text) == 11, f"an ms_48 id is 0-9 a-z: {id_text}")
    check(id_ms48_time_get(id_text) == 1792493397410, "an ms_48 id carries its time")
    check(not id_ms48_is("W4abc") and not id_ms48_is("") and not id_ms48_is("a" * 14), "what is not an id is refused")
    seen = []
    id_free = id_ms48_generate(is_used=lambda one: (seen.append(one), len(seen) < 3)[1])
    check(len(seen) == 3 and id_free == seen[-1], "a used id is drawn again")
    check(time_text_get(1792493397410, 540) == "20261020_19495741+09", "time text in +09")
    check(time_text_get(1792493397410, 0) == "20261020_10495741+00", "time text in +00")
    check(time_text_get(1792493397410, -300) == "20261020_05495741-05", "time text in -05")
    check(time_zone_parse("+09") == 540 and time_zone_parse("-05") == -300, "a zone is read in minutes")
    check(time_zone_parse("9") is None and time_zone_parse("+15") is None and time_zone_parse(9) is None,
          "what is not a zone is refused")


def test_data_info():
    step("hash and text")
    data = "héllo\n".encode("utf-8")
    check(info(data) == {"size": 7, "hash": hashlib.sha1(data).hexdigest(), "isText": True}, "utf-8 bytes are text")
    check(info(b"a\x00b")["isText"] is False, "a NUL byte is not text")
    check(info(b"\xff\xfe\x00")["isText"] is False, "invalid utf-8 is not text")
    check(info(b"")["isText"] is True and info(b"")["size"] == 0, "no bytes are text")
    builder = item_logic.DataInfoBuilder()
    for index in range(0, len(data), 2):  # a character cut by a chunk border
        builder.update(data[index:index + 2])
    check(builder.result() == info(data), "bytes read in chunks give the same size, hash, text")
    builder = item_logic.DataInfoBuilder()
    builder.update("é".encode("utf-8")[:1])
    check(builder.result()["isText"] is False, "a character cut at the end is not text")


def test_normalize():
    step("normalizing")
    check(item_logic.lang_normalize(" YAML ") == "yaml" and item_logic.lang_normalize(None) == "", "lang is lower case")
    check(code_of(item_logic.lang_normalize, "asset") == -1, 'lang "asset" is refused')
    check(item_logic.file_ext_normalize(" .PnG ") == "png" and item_logic.file_ext_normalize("t-x.t") == "txt",
          "fileExt is letters and digits")
    check(item_logic.group_path_normalize("/a\\b/c/") == "a/b/c" and item_logic.group_path_normalize(None) == "",
          "groupPath is trimmed of slashes")
    for bad in ("a//b", ".hidden", "a/..", "a:b", "é", "/".join("abcdefghi")):
        check(code_of(item_logic.group_path_normalize, bad) == -1, f"groupPath {bad!r} is refused")
    check(item_logic.component_normalize({"name": " Image "}) == {"name": "Image"}, "component { name }")
    check(item_logic.component_normalize(None) is None, "component null is none")
    check(code_of(item_logic.component_normalize, {"name": ""}) == -1 and code_of(item_logic.component_normalize, "x") == -1,
          "a component without a name is refused")
    check(item_logic.owner_normalize({"ref": "frontend:w6abc", "role": " entry "}) == {"ref": "frontend:w6abc", "role": "entry"},
          "owner { ref, role }")
    check(item_logic.owner_normalize({"ref": "frontend:w6abc"}) == {"ref": "frontend:w6abc"}, "owner without role")
    check(code_of(item_logic.owner_normalize, {"ref": "nocolon"}) == -1, "an owner ref without a namespace is refused")
    check(code_of(item_logic.version_metadata_normalize, [1]) == -1 and code_of(item_logic.version_metadata_normalize, None) == -1,
          "version metadata must be a mapping")
    dependency_list = item_logic.dependency_list_normalize([
        {"type": "source", "path": "~page:root//img\\hero.png/"},
        {"type": "asset", "itemId": "w4okcncucnu", "versionId": "head"},
        {"type": "asset", "itemId": "w4okcncucnu"},
        {"type": "asset", "itemId": "w4okcncucnu", "versionId": "w4okcnd0a1x"},
    ])
    check(dependency_list == [
        {"type": "source", "path": "~page:root/img/hero.png"},
        {"type": "asset", "itemId": "w4okcncucnu"},
        {"type": "asset", "itemId": "w4okcncucnu", "versionId": "w4okcnd0a1x"},
    ], "dependencies are normalized, each kept once (versionId head is no versionId)")
    for bad in ({"type": "source", "path": "img/hero.png"}, {"type": "asset", "itemId": "NOT-ID"}, {"type": "x"}, "text"):
        check(code_of(item_logic.dependency_normalize, bad) == -1, f"dependency {bad!r} is refused")
    check(code_of(item_logic.dependency_list_normalize, {"a": 1}) == -1, "dependencyList must be a list")


def test_create():
    step("create")
    item = item_logic.item_create(
        {"lang": "YAML", "note": "first", "groupPath": "book/sci-fi", "saveMode": "newVersion",
         "component": {"name": "Image"}, "owner": {"ref": "frontend:w6abc"},
         "dependencyList": [{"type": "source", "path": "~r/a.png"}], "versionMetadata": {"engine": "x"}},
        info(b"a: 1\n"), env_make(),
    )
    version = item["versionList"][0]
    check(id_ms48_is(item["itemId"]) and id_ms48_is(version["versionId"]), "the item and its version get ms_48 ids")
    check(item["name"] == "" and item["lang"] == "yaml" and item["contentType"] == "text/yaml" and item["fileExt"] == "yaml",
          "contentType and fileExt come from lang")
    check(item["versionIdHead"] == version["versionId"] and not item["isDeleted"] and not item["isLocked"], "the first version is the head")
    check(item["timeCreated"] == TIME and item["groupPath"] == "book/sci-fi" and item["saveMode"] == "newVersion", "time, place, save mode")
    check(item["storagePreference"] == "", "no storagePreference: '' (the service decides)")
    check(version == {
        "versionId": version["versionId"], "versionIdPrevList": [], "time": TIME, "note": "first",
        "size": 5, "hash": hashlib.sha1(b"a: 1\n").hexdigest(), "isLocked": False,
        "dependencyList": [{"type": "source", "path": "~r/a.png"}], "isText": True, "metadata": {"engine": "x"},
    }, "the version records its bytes, dependencies and metadata")
    check(item["eventList"] == [{"eventType": "create", "time": TIME, "versionId": version["versionId"], "userId": USER_ID}],
          "one event create, with the user id")
    item = item_logic.item_create({"lang": "", "contentType": "image/png", "fileExt": ".PNG"}, info(b"\x89PNG\x00"), env_make())
    check(item["contentType"] == "image/png" and item["fileExt"] == "png" and "saveMode" not in item, "contentType and fileExt as given")
    item = item_logic.item_create({"lang": ""}, info(b"x"), env_make())
    check(item["contentType"] == "text/plain" and item["fileExt"] == "txt", "lang '' is plain text")
    item = item_logic.item_create({"lang": "python"}, info(b"x"), env_make())
    check(item["contentType"] == "application/octet-stream" and item["fileExt"] == "bin", "an unknown lang gets the defaults")
    item = item_logic.item_create({"lang": "md", "itemId": "w4aaaaaaaaa", "versionId": "w4bbbbbbbbb"}, info(b"x"), env_make())
    check(item["itemId"] == "w4aaaaaaaaa" and item["versionIdHead"] == "w4bbbbbbbbb", "ids the caller brings are kept")
    check(code_of(item_logic.item_create, {"lang": "md", "itemId": "Bad Id"}, info(b"x"), env_make()) == -1, "an itemId that is not an id is refused")
    check(code_of(item_logic.item_create, {"lang": "md", "saveMode": "other"}, info(b"x"), env_make()) == -1, "an unknown saveMode is refused")
    check(code_of(item_logic.item_create, {"lang": "md", "name": "hero"}, info(b"x"), env_make()) == -1, "a name is refused")
    check(code_of(item_logic.item_create, {"lang": "md", "versionMetadata": [1]}, info(b"x"), env_make()) == -1, "metadata that is not a mapping is refused")


def test_update():
    step("update: save modes, hashBase")
    item = item_make(dependencyList=[{"type": "source", "path": "~r/a.png"}], versionMetadata={"k": 1})
    head = item["versionList"][0]
    hash_first = head["hash"]
    check(code_of(item_logic.item_update, item, {"hashBase": "wrong"}, info(b"b"), env_make()) == -2, "another hashBase is a conflict (-2)")
    check(code_of(item_logic.item_update, item, {}, info(b"b"), env_make()) == -2, "no hashBase is a conflict (-2)")
    check(head["hash"] == hash_first and len(item["eventList"]) == 1, "a refused update changes nothing")
    result = item_logic.item_update(item, {"hashBase": hash_first}, info(b"\x00bin"), env_make())
    check(result == {"versionId": head["versionId"], "mode": "inPlace"}, "without a mode and a saveMode the head is rewritten in place")
    check(head["hash"] == info(b"\x00bin")["hash"] and head["size"] == 4 and head["isText"] is False, "the head records the new bytes")
    check(head["note"] == "" and head["dependencyList"] == [{"type": "source", "path": "~r/a.png"}] and head["metadata"] == {"k": 1},
          "note, dependencies and metadata are kept when the update names none")
    check(event_last(item) == {"eventType": "updateInPlace", "time": TIME, "versionId": head["versionId"], "userId": USER_ID}, "event updateInPlace")
    item_logic.item_update(item, {"hashBase": head["hash"], "note": "n", "dependencyList": [], "versionMetadata": {}}, info(b"c"), env_make())
    check(head["note"] == "n" and head["dependencyList"] == [] and head["metadata"] == {}, "in place, what the update names is replaced")

    result = item_logic.item_update(item, {"hashBase": head["hash"], "mode": "newVersion", "note": "second"}, info(b"d"), env_make())
    version = item_logic.version_get(item, result["versionId"])
    check(result["mode"] == "newVersion" and version["versionId"] != head["versionId"] and len(item["versionList"]) == 2, "a new version is made")
    check(version["versionIdPrevList"] == [head["versionId"]] and item["versionIdHead"] == version["versionId"], "it is made from the head and becomes the head")
    check(version["note"] == "second" and version["isLocked"] is False, "it has its own note and no lock")
    check(event_last(item)["eventType"] == "versionCreate" and event_last(item)["versionId"] == version["versionId"], "event versionCreate")
    head["metadata"] = {"m": [1]}
    item["versionIdHead"] = head["versionId"]
    result = item_logic.item_update(item, {"hashBase": head["hash"], "mode": "newVersion"}, info(b"e"), env_make())
    version = item_logic.version_get(item, result["versionId"])
    version["metadata"]["m"].append(2)
    check(head["metadata"] == {"m": [1]}, "a new version gets a copy of the metadata of the head, its own")

    item["saveMode"] = "newVersion"
    result = item_logic.item_update(item, {"hashBase": version["hash"]}, info(b"f"), env_make())
    check(result["mode"] == "newVersion", "the saveMode of the item decides when the update names no mode")
    result = item_logic.item_update(item, {"hashBase": info(b"f")["hash"], "mode": "inPlace"}, info(b"g"), env_make())
    check(result["mode"] == "inPlace", "the mode of the update comes before the saveMode")
    check(code_of(item_logic.item_update, item, {"hashBase": info(b"g")["hash"], "mode": "x"}, info(b"h"), env_make()) == -1, "an unknown mode is refused")
    item["isDeleted"] = True
    check(code_of(item_logic.item_update, item, {"hashBase": info(b"g")["hash"]}, info(b"h"), env_make()) == -1, "a deleted item is not updated")


def test_lock():
    step("locks")
    item = item_make()
    head = item["versionList"][0]
    check(item_logic.item_lock_set(item, True, env_make()) is True and item["isLocked"], "the item is locked")
    check(event_last(item) == {"eventType": "lock", "time": TIME, "userId": USER_ID}, "event lock, without a version")
    check(item_logic.item_lock_set(item, True, env_make()) is False and len(item["eventList"]) == 2, "locking a locked item writes nothing")
    check(code_of(item_logic.item_lock_set, item, "yes", env_make()) == -1, "isLocked must be true or false")
    refused_list = [
        ("update", lambda: item_logic.item_update(item, {"hashBase": head["hash"]}, info(b"b"), env_make())),
        ("delete", lambda: item_logic.item_delete(item, env_make())),
        ("restore", lambda: item_logic.item_restore(item, env_make())),
        ("meta/set", lambda: item_logic.item_meta_set(item, {"lang": "md"}, env_make())),
        ("move", lambda: item_logic.item_move(item, "a", env_make())),
        ("checkout", lambda: item_logic.version_checkout(item, head["versionId"], env_make())),
        ("version delete", lambda: item_logic.version_delete(item, head["versionId"], env_make())),
        ("version lock", lambda: item_logic.version_lock_set(item, head["versionId"], True, env_make())),
        ("version metadata", lambda: item_logic.version_metadata_set(item, "head", {}, env_make())),
        ("dependency set", lambda: item_logic.dependency_list_set(item, "head", [], env_make())),
        ("dependency add", lambda: item_logic.dependency_add(item, "head", {"type": "source", "path": "~r/x"}, env_make())),
    ]
    for name, write in refused_list:
        check(code_of(write) == -1, f"a locked item refuses {name}")
    check(len(item["eventList"]) == 2, "a refused write leaves no event")
    check(item_logic.item_lock_set(item, False, env_make()) is True and event_last(item)["eventType"] == "unlock", "a locked item accepts its unlock")

    check(item_logic.version_lock_set(item, "head", True, env_make()) is True and head["isLocked"], "the head version is locked")
    check(event_last(item) == {"eventType": "lock", "time": TIME, "versionId": head["versionId"], "userId": USER_ID}, "event lock, with the version")
    check(item_logic.version_lock_set(item, head["versionId"], True, env_make()) is False, "locking a locked version writes nothing")
    check(code_of(item_logic.item_update, item, {"hashBase": head["hash"]}, info(b"b"), env_make()) == -1, "a locked head is not rewritten in place")
    check(code_of(item_logic.version_metadata_set, item, "head", {}, env_make()) == -1, "a locked version keeps its metadata")
    check(code_of(item_logic.dependency_list_set, item, "head", [], env_make()) == -1, "a locked version keeps its dependencies")
    result = item_logic.item_update(item, {"hashBase": head["hash"], "mode": "newVersion"}, info(b"b"), env_make())
    check(result["mode"] == "newVersion", "a new version is still made from a locked head")
    check(code_of(item_logic.version_delete, item, head["versionId"], env_make()) == -1, "a locked version is not deleted")
    item_logic.version_checkout(item, head["versionId"], env_make())
    check(item["versionIdHead"] == head["versionId"], "the head still moves to a locked version")


def test_version():
    step("versions: checkout, delete with relinking")
    item = item_make()
    env = env_make()
    id_list = [item["versionIdHead"]]
    for data in (b"2", b"3", b"4"):
        head = item_logic.version_get(item, item["versionIdHead"])
        id_list.append(item_logic.item_update(item, {"hashBase": head["hash"], "mode": "newVersion"}, info(data), env)["versionId"])
    v1, v2, v3, v4 = id_list
    check([one["versionIdPrevList"] for one in item["versionList"]] == [[], [v1], [v2], [v3]], "the history is a chain")
    check(code_of(item_logic.version_delete, item, v4, env) == -1, "the head is not deleted")
    check(code_of(item_logic.version_delete, item, "head", env) == -1, 'versionId "head" names the head')
    check(code_of(item_logic.version_delete, item, "w4zzzzzzzzz", env) == -3, "an unknown version is not found (-3)")
    removed = item_logic.version_delete(item, v2, env)
    check(removed["versionId"] == v2 and [one["versionId"] for one in item["versionList"]] == [v1, v3, v4], "the version is taken off")
    check(item_logic.version_get(item, v3)["versionIdPrevList"] == [v1], "the version made from it names its predecessor")
    check(event_last(item) == {"eventType": "versionDelete", "time": TIME, "versionId": v2, "userId": USER_ID}, "event versionDelete")

    # a branch: v5 made from v1 beside v3, then a version naming both (a merge)
    item_logic.version_checkout(item, v1, env)
    check(item["versionIdHead"] == v1 and event_last(item)["eventType"] == "checkout", "the head moves to an older version")
    v5 = item_logic.item_update(item, {"hashBase": item_logic.version_get(item, v1)["hash"], "mode": "newVersion"}, info(b"5"), env)["versionId"]
    check(item_logic.version_get(item, v5)["versionIdPrevList"] == [v1], "a new version branches from the head")
    item_logic.version_get(item, v4)["versionIdPrevList"] = [v3, v5]
    item_logic.version_delete(item, v3, env)
    check(item_logic.version_get(item, v4)["versionIdPrevList"] == [v1, v5], "a merge keeps its other predecessor, each once")
    item_logic.version_get(item, v4)["versionIdPrevList"] = [v1, v5]
    item_logic.version_checkout(item, v4, env)
    item_logic.version_delete(item, v5, env)
    check(item_logic.version_get(item, v4)["versionIdPrevList"] == [v1], "a predecessor reached twice is named once")
    check(item_logic.version_checkout(item, "head", env) == v4, 'checkout of "head" stays on the head')

    single = item_make()
    single["versionIdHead"] = "other"
    check(code_of(item_logic.version_delete, single, single["versionList"][0]["versionId"], env) == -1, "the only version is not deleted")


def test_meta_move_delete():
    step("metadata, place, deletion mark")
    item = item_make(component={"name": "Image"}, owner={"ref": "frontend:w6abc"}, saveMode="inPlace")
    env = env_make()
    item_logic.item_meta_set(item, {"lang": "MD", "contentType": " text/x ", "saveMode": None, "component": None, "owner": None}, env)
    check(item["lang"] == "md" and item["contentType"] == "text/x" and item["fileExt"] == "yaml", "lang and contentType change, fileExt stays")
    check("saveMode" not in item and "component" not in item and "owner" not in item, "null removes saveMode, component, owner")
    check(event_last(item) == {"eventType": "metaSet", "time": TIME, "userId": USER_ID}, "event metaSet")
    item_logic.item_meta_set(item, {"contentType": "", "saveMode": "newVersion"}, env)
    check(item["contentType"] == "application/octet-stream" and item["saveMode"] == "newVersion" and item["lang"] == "md", "an absent key is kept")
    check(code_of(item_logic.item_meta_set, item, {"saveMode": "x"}, env) == -1, "an unknown saveMode is refused")
    check(code_of(item_logic.item_meta_set, item, {"name": "hero"}, env) == -1, "a name is refused")
    check(code_of(item_logic.item_meta_set, item, {"owner": {"ref": "x"}}, env) == -1, "a bad owner is refused")

    check(item_logic.item_move(item, "/history/edu/", env) is True and item["groupPath"] == "history/edu", "the item moves into groups")
    check(event_last(item) == {"eventType": "move", "time": TIME, "placeFrom": "", "placeTo": "history/edu", "userId": USER_ID}, "event move, from and to")
    count = len(item["eventList"])
    check(item_logic.item_move(item, "history/edu", env) is False and len(item["eventList"]) == count, "a move to the same place writes nothing")

    item_logic.item_delete(item, env)
    check(item["isDeleted"] and event_last(item)["eventType"] == "delete", "the deletion mark")
    item_logic.item_restore(item, env)
    check(not item["isDeleted"] and event_last(item)["eventType"] == "restore", "the mark is undone")

    step("version metadata, dependencies")
    version_id = item_logic.version_metadata_set(item, None, {"range": "A1:B2"}, env)
    check(version_id == item["versionIdHead"] and item["versionList"][0]["metadata"] == {"range": "A1:B2"}, "the metadata of the head is replaced")
    check(event_last(item) == {"eventType": "versionMetadataSet", "time": TIME, "versionId": version_id, "userId": USER_ID}, "event versionMetadataSet")
    check(code_of(item_logic.version_metadata_set, item, "head", "text", env) == -1, "metadata that is not a mapping is refused")
    dependency = {"type": "asset", "itemId": "w4okcncucnu"}
    check(item_logic.dependency_add(item, "", dependency, env) is True, "a dependency is added")
    check(event_last(item)["eventType"] == "dependencySet", "event dependencySet")
    count = len(item["eventList"])
    check(item_logic.dependency_add(item, "head", dict(dependency, versionId="head"), env) is False and len(item["eventList"]) == count,
          "the same dependency again writes nothing")
    check(item_logic.dependency_remove(item, "head", {"type": "source", "path": "~r/none"}, env) is False, "removing what is not there writes nothing")
    check(item_logic.dependency_remove(item, "head", dependency, env) is True and item["versionList"][0]["dependencyList"] == [], "a dependency is removed")
    item_logic.dependency_list_set(item, "head", [dependency, dependency], env)
    check(item["versionList"][0]["dependencyList"] == [dependency], "the list is replaced, each dependency once")
    check(code_of(item_logic.dependency_list_set, item, "w4zzzzzzzzz", [], env) == -3, "an unknown version is not found (-3)")


def test_event_cap():
    step("the last 200 events are kept")
    item = item_make()
    env = env_make()
    for index in range(item_logic.EVENT_COUNT_MAX + 5):
        item_logic.item_move(item, f"g{index}", env)
    check(len(item["eventList"]) == item_logic.EVENT_COUNT_MAX, f"{item_logic.EVENT_COUNT_MAX} events are kept")
    check(item["eventList"][0]["placeTo"] == "g5" and event_last(item)["placeTo"] == f"g{item_logic.EVENT_COUNT_MAX + 4}", "the oldest go first")


def test_group_move():
    step("moving a group")
    item_list = [item_make(groupPath=group_path) for group_path in ("a", "a/b", "ab", "c", "")]
    move_list = item_logic.group_move_list_get(item_list, "a", "x/y")
    check([(item["groupPath"], to) for item, to in move_list] == [("a", "x/y"), ("a/b", "x/y/b")], "the group and the groups inside it move")
    check(item_logic.group_move_list_get(item_list, "a", "a") == [] and item_logic.group_move_list_get(item_list, "none", "x") == [],
          "the same place, or an empty group, moves nothing")
    check(code_of(item_logic.group_move_list_get, item_list, "a", "c") == -1, "a target that holds items is refused")
    check(len(item_logic.group_move_list_get(item_list, "a", "c", False)) == 2, "unless the target is the rest of the same move")
    check(code_of(item_logic.group_move_list_get, item_list, "", "x") == -1 and code_of(item_logic.group_move_list_get, item_list, "a", "") == -1,
          "the top is not a group")
    item_list[1]["isLocked"] = True
    check(code_of(item_logic.group_move_list_get, item_list, "a", "x") == -1, "a locked item inside refuses the move")
    item_logic.item_group_set(item_list[0], "x/y", env_make())
    check(item_list[0]["groupPath"] == "x/y" and event_last(item_list[0])["placeFrom"] == "a", "an item moved with its group records it")


def test_import():
    step("import")
    env = env_make()
    source = {
        "itemId": "w4aaaaaaaaa", "name": "hero image", "lang": "YAML", "contentType": "", "fileExt": "yaml",
        "versionIdHead": "w4ccccccccc", "isDeleted": True, "isLocked": True, "timeCreated": "20250101_00000000+00",
        "groupPath": "book", "saveMode": "newVersion", "owner": {"ref": "bad"}, "component": {"name": "Image"},
        "revision": 99,
        "versionList": [
            {"versionId": "w4bbbbbbbbb", "versionIdPrevList": [], "time": "20250101_00000000+00", "note": "one",
             "size": 999, "hash": "wrong", "isLocked": True, "dependencyList": [{"type": "x"}, {"type": "source", "path": "~r/a"}]},
            {"versionId": "w4ccccccccc", "versionIdPrevList": ["w4bbbbbbbbb"], "time": "20250102_00000000+00", "note": "two"},
        ],
        "eventList": [
            {"eventType": "create", "time": "20250101_00000000+00", "versionId": "w4bbbbbbbbb"},
            {"eventType": "unknown", "time": "x"},
            {"eventType": "versionCreate", "time": "20250102_00000000+00", "versionId": "w4ccccccccc", "userId": "someone"},
        ],
    }
    version_input_by_id = {
        "w4bbbbbbbbb": {"dataInfo": info(b"one"), "metadata": {"k": 1}},
        "w4ccccccccc": {"dataInfo": info(b"\x00two")},
    }
    item = item_logic.item_import(source, version_input_by_id, env)
    check(item["itemId"] == "w4aaaaaaaaa" and item["name"] == "" and item["lang"] == "yaml" and item["contentType"] == "text/yaml",
          "the item keeps its id; a name of the store is not kept")
    check(item["isDeleted"] and item["isLocked"] and item["timeCreated"] == "20250101_00000000+00" and item["saveMode"] == "newVersion",
          "marks, time and save mode are kept")
    check("owner" not in item and item["component"] == {"name": "Image"}, "an owner that is not well formed is left out")
    first, second = item["versionList"]
    check(first["size"] == 3 and first["hash"] == info(b"one")["hash"] and first["isText"], "size and hash are those of the bytes given")
    check(first["isLocked"] and first["note"] == "one" and first["dependencyList"] == [{"type": "source", "path": "~r/a"}] and first["metadata"] == {"k": 1},
          "lock, note, dependencies (the well formed ones) and metadata are kept")
    check(second["versionIdPrevList"] == ["w4bbbbbbbbb"] and second["isText"] is False and second["metadata"] == {}, "the history is kept")
    check(item["eventList"] == [
        {"eventType": "create", "time": "20250101_00000000+00", "versionId": "w4bbbbbbbbb"},
        {"eventType": "versionCreate", "time": "20250102_00000000+00", "versionId": "w4ccccccccc", "userId": "someone"},
    ], "the events are those given (what is not an event is dropped), no event is added")
    public = item_logic.item_public(item)
    check("isText" not in public["versionList"][0] and "metadata" not in public["versionList"][0] and public["revision"] == 0,
          "the item of the contract has no data of a version")
    check(list(public["versionList"][0]) == list(item_logic.VERSION_KEY_PUBLIC_LIST), "a version of the contract has its 8 keys")
    check(item_logic.version_public(first) == {"versionId": "w4bbbbbbbbb", "size": 3, "hash": info(b"one")["hash"], "isText": True, "metadata": {"k": 1}},
          "the version of the contract")
    check(item["storagePreference"] == "" and public["storagePreference"] == "", "an item that brings no storagePreference has ''")

    check(code_of(item_logic.item_import, dict(source, versionIdHead="w4zzzzzzzzz"), version_input_by_id, env) == -1, "a head that is not a version is refused")
    check(code_of(item_logic.item_import, source, {"w4bbbbbbbbb": version_input_by_id["w4bbbbbbbbb"]}, env) == -1, "a version without its bytes is refused")
    check(code_of(item_logic.item_import, source, dict(version_input_by_id, w4ddddddddd={"dataInfo": info(b"x")}), env) == -1,
          "bytes of a version the item does not have are refused")
    check(code_of(item_logic.item_import, dict(source, versionList=[]), {}, env) == -1, "an item without a version is refused")
    check(code_of(item_logic.item_import, dict(source, versionList=source["versionList"] + [source["versionList"][0]]), version_input_by_id, env) == -1,
          "a version twice is refused")
    bare = item_logic.item_import(
        {"lang": "md", "versionIdHead": "w4bbbbbbbbb", "versionList": [{"versionId": "w4bbbbbbbbb"}]},
        {"w4bbbbbbbbb": {"dataInfo": info(b"x")}}, env,
    )
    check(id_ms48_is(bare["itemId"]) and bare["timeCreated"] == TIME and bare["fileExt"] == "bin" and bare["groupPath"] == "",
          "what the item does not say gets a default")
    check(bare["eventList"] == [{"eventType": "create", "time": TIME}], "an item without events gets the one its creation was")


def test_storage_preference():
    step("where the bytes are kept: storagePreference")
    env = env_make()
    for value, expected in (("", ""), (None, ""), ("database", "database"), ("objectStorage", "objectStorage")):
        check(item_logic.storage_preference_get(value) == expected, f"storagePreference {value!r} is {expected!r}")
    for bad in ("Database", "s3", "row", " database", 5, True, [], {"a": 1}):
        check(code_of(item_logic.storage_preference_get, bad) == -1, f"storagePreference {bad!r} is refused (-1)")

    item = item_make(storagePreference="objectStorage")
    check(item["storagePreference"] == "objectStorage", "item/create keeps the preference it is given")
    check(code_of(lambda: item_make(storagePreference="s3")) == -1, "and refuses one outside the three")
    item_logic.item_meta_set(item, {"storagePreference": "database"}, env)
    check(item["storagePreference"] == "database" and event_last(item) == {"eventType": "metaSet", "time": TIME, "userId": USER_ID},
          "item/meta/set changes it, a metaSet like any other")
    item_logic.item_meta_set(item, {"lang": "md"}, env)
    check(item["storagePreference"] == "database", "a meta/set that does not name it keeps it")
    item_logic.item_meta_set(item, {"storagePreference": None}, env)
    check(item["storagePreference"] == "", "null is '' (the service decides)")
    check(code_of(item_logic.item_meta_set, item, {"storagePreference": "bucket"}, env) == -1, "one outside the three is refused")
    item["versionList"][0]["dataPlace"] = "s3"
    item_logic.item_meta_set(item, {"storagePreference": "database"}, env)
    check(item["versionList"][0]["dataPlace"] == "s3", "changing it moves no bytes: the version keeps its place")
    item["isLocked"] = True
    check(code_of(item_logic.item_meta_set, item, {"storagePreference": ""}, env) == -1, "a locked item keeps it")

    step("where the bytes are kept: the place of a version written now")
    limit = {"dataInlineMax": 1000, "dataRowAutoMax": 100}
    for preference, size, place in (
        ("", 0, "row"), ("", 100, "row"), ("", 101, "s3"), ("", 1000, "s3"), ("", 5000, "s3"),
        ("database", 0, "row"), ("database", 101, "row"), ("database", 1000, "row"), ("database", 1001, "s3"), ("database", 5000, "s3"),
        ("objectStorage", 0, "s3"), ("objectStorage", 1, "s3"), ("objectStorage", 1000, "s3"), ("objectStorage", 5000, "s3"),
    ):
        check(item_logic.data_place_choose(preference, size, limit) == place, f"preference {preference!r}, {size} bytes: {place}")
    check(item_logic.data_place_choose("", 900, {"dataInlineMax": 800, "dataRowAutoMax": 1000}) == "s3",
          "a row never holds more than dataInlineMax, whatever dataRowAutoMax says")

    step("where the bytes are kept: as the contract names it")
    item = item_make()
    version = item["versionList"][0]
    check("dataPlace" not in item_logic.item_public(item)["versionList"][0], "a version not placed yet says no place")
    for kept, public in (("row", "database"), ("s3", "objectStorage")):
        version["dataPlace"] = kept
        entry = item_logic.item_public(item)["versionList"][0]
        check(entry["dataPlace"] == public and list(entry) == list(item_logic.VERSION_KEY_PUBLIC_LIST) + ["dataPlace"],
              f"a version kept as {kept} is answered dataPlace {public}, after the 8 keys")
    version["dataId"] = "abcdefghijklmnop"
    check("dataId" not in item_logic.item_public(item)["versionList"][0], "the blob id stays inside")
    del item["storagePreference"]
    public = item_logic.item_public(item)
    check(public["storagePreference"] == "" and public["versionList"][0]["dataPlace"] == "objectStorage",
          "an item written before the preference existed: '', and its versions the place the service gave them")
    check(list(public)[list(public).index("fileExt") + 1] == "storagePreference", "storagePreference is answered after fileExt and saveMode")

    step("where the bytes are kept: an import brings the preference")
    source = {"lang": "md", "versionIdHead": "w4bbbbbbbbb", "storagePreference": "objectStorage",
              "versionList": [{"versionId": "w4bbbbbbbbb", "dataPlace": "database"}]}
    data_by_id = {"w4bbbbbbbbb": {"dataInfo": info(b"x")}}
    item = item_logic.item_import(source, data_by_id, env)
    check(item["storagePreference"] == "objectStorage", "the item keeps the preference it brings")
    check("dataPlace" not in item["versionList"][0], "the place a version says is not taken: it is placed here, by the preference")
    check(item_logic.item_import(dict(source, storagePreference=None), data_by_id, env)["storagePreference"] == "", "null is ''")
    check(code_of(item_logic.item_import, dict(source, storagePreference="s3"), data_by_id, env) == -1, "one outside the three is refused")


def main():
    try:
        test_id_and_time()
        test_data_info()
        test_normalize()
        test_create()
        test_update()
        test_lock()
        test_version()
        test_meta_move_delete()
        test_event_cap()
        test_group_move()
        test_import()
        test_storage_preference()
    except TestFail as error:
        print(f"\nFAILED: {error}")
        raise SystemExit(1)
    print(f"\nall {check_count()} checks passed")


if __name__ == "__main__":
    main()
