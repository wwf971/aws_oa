# dag history model (obj-version-dag): the versions of one object form a
# directed acyclic graph. each version holds its parents in parent_list, a
# list of entries {parent_id, parent_type, change_log, user_id} whose
# parent_type comes from a standard list (base / merge / reference), and the
# current version (HEAD) is stored in the object metadata (head_version_id).
# creating a version moves HEAD to it; HEAD can also be moved freely (PATCH
# the object).
#
# history of an object can be manipulated with few limitations: parent lists
# can be edited (as long as the graph stays acyclic; an empty parent list is
# always allowed, so the graph may have multiple roots), any version except
# the HEAD and the only remaining one can be deleted. deleting a version removes
# its entries from the parent_list of every child version, in the SAME
# dynamodb transaction as the delete itself.
#
# relationship lists (rel_host_list / rel_guest_list, see relationship.py)
# are inherited from the 'base' parent when a version is created, and the
# rel-head table is kept in line with the HEAD version's rel_host_list in
# the same transaction whenever HEAD changes (version create, HEAD move).
#
# the api layer (lambda_function.py) is shared with the timeline model; this
# module holds everything specific to the dag model.

from boto3.dynamodb.conditions import Key

import relationship
from service_shared import (
    ApiError,
    alias_parse,
    data_parse,
    id_generate,
    item_typed,
    now_ms,
    obj_touch_build,
    parent_entry_build,
    parent_entry_normalize,
    resp_ok,
    timezone_parse,
    transact_delete,
    transact_put,
    transact_run,
)


# ------------------------------------------------------------ version storage


def version_get(model, obj_id, version_id):
    item = model["table_version"].get_item(
        Key={"obj_id": obj_id, "version_id": version_id}
    ).get("Item")
    if item is None:
        raise ApiError(-2, f"version not found: {version_id}", http_status=404)
    return item


def version_exist_check(model, obj_id, version_id):
    """used when a relationship pins an explicit guest version. returns the
    normalized version id string."""
    version_get(model, obj_id, version_id)
    return version_id


def version_list_all(model, obj_id):
    """all versions of the object: one partition query. the version count of
    one object is small, so graph checks walk the loaded list in code."""
    versions = []
    params = {"KeyConditionExpression": Key("obj_id").eq(obj_id)}
    while True:
        page = model["table_version"].query(**params)
        versions.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return versions


def version_public(version, is_full=False):
    found = {
        "version_id": version["version_id"],
        "alias": version.get("alias", ""),
        "parent_list": version["parent_list"],
        "user_id": version["user_id"],
        "create_at": version["create_at"],
        "create_at_timezone": version["create_at_timezone"],
    }
    if is_full:
        found["data"] = version["data"]
        found["rel_host_list"] = version.get("rel_host_list", [])
        found["rel_guest_list"] = version.get("rel_guest_list", [])
    return found


def version_key_list(model, obj_id):
    """primary keys of all versions, for the permanent removal transaction."""
    return [
        {"obj_id": obj_id, "version_id": version["version_id"]}
        for version in version_list_all(model, obj_id)
    ]


def version_item_build(obj, version_id, alias, parent_list, data,
                       rel_host_list, rel_guest_list, time_stamp, time_zone):
    return {
        "obj_id": obj["obj_id"],
        "version_id": version_id,
        "alias": alias,
        "user_id": obj["user_id"],
        "parent_list": parent_list,
        "data": data,
        "rel_host_list": rel_host_list,
        "rel_guest_list": rel_guest_list,
        "create_at": time_stamp,
        "create_at_timezone": time_zone,
    }


# -------------------------------------------------------------- graph checks


def parent_list_normalize(model, obj, parent_list, versions_by_id):
    """validate a parent_list against the loaded versions of the object:
    entry fields normalized (defaults filled), every parent must exist."""
    if not isinstance(parent_list, list):
        raise ApiError(-1, "parent_list must be a list of parent entries")
    found = []
    for entry in parent_list:
        entry = parent_entry_normalize(entry, obj["user_id"])
        if entry["parent_id"] not in versions_by_id:
            raise ApiError(-1, f"parent version not found: {entry['parent_id']}")
        found.append(entry)
    return found


def cycle_check(version_id_edited, parent_list_new, versions_by_id):
    """the edited version must not be reachable from any of its new parents
    by walking parent lists upward; otherwise the graph would get a cycle
    (this also rejects a version being its own parent)."""
    pending = [entry["parent_id"] for entry in parent_list_new]
    seen = set()
    while pending:
        current = pending.pop()
        if current == version_id_edited:
            raise ApiError(
                -1,
                "circular parent relationship is prohibited: "
                f"{version_id_edited} would become its own ancestor",
            )
        if current in seen:
            continue
        seen.add(current)
        parent = versions_by_id.get(current)
        if parent is not None:
            pending.extend(entry["parent_id"] for entry in parent["parent_list"])


def rel_lists_inherit(parent_list, versions_by_id):
    """a new version inherits the relationship lists of its 'base' parent
    (the version it was made from); a version without a base parent starts
    with empty lists."""
    for entry in parent_list:
        if entry["parent_type"] == "base":
            parent = versions_by_id[entry["parent_id"]]
            return parent.get("rel_host_list", []), parent.get("rel_guest_list", [])
    return [], []


# ------------------------------------------------------------ metadata update


def head_touch_build(model, obj, version_id, time_stamp, time_zone):
    """transact Update action moving HEAD and bumping the modify time of the
    object metadata in one go."""
    return {"Update": {
        "TableName": model["table_obj_name"],
        "Key": item_typed({"user_id": obj["user_id"], "obj_id": obj["obj_id"]}),
        "UpdateExpression": (
            "SET head_version_id = :h, modify_at = :t, modify_at_timezone = :z"
        ),
        "ExpressionAttributeValues": {
            ":h": {"S": version_id},
            ":t": {"N": str(time_stamp)},
            ":z": {"N": str(time_zone)},
        },
    }}


# ------------------------------------------------------------------------ apis


def first_version_build(model, obj, body, time_stamp, time_zone):
    """the first version of a new object: a root version (empty parent list,
    empty relationship lists). returns (transact put action, metadata extra,
    public version) for the object creation transaction of the shared api
    layer."""
    version = version_item_build(
        obj, id_generate(), alias_parse(body.get("alias", "")), [],
        data_parse(body), [], [], time_stamp, time_zone,
    )
    action = transact_put(model["table_version_name"], version)
    metadata_extra = {"head_version_id": version["version_id"]}
    return action, metadata_extra, version_public(version)


def head_version_get(model, obj):
    """HEAD of the dag model is stored in the object metadata."""
    return version_get(model, obj["obj_id"], obj["head_version_id"])


def api_head_change(model, obj, version_id_new, time_zone):
    """move HEAD to an existing version (used by PATCH of the object). the
    rel-head table is brought in line with the new HEAD's rel_host_list in
    the same transaction."""
    version_new = version_get(model, obj["obj_id"], version_id_new)
    transact_run(
        [head_touch_build(model, obj, version_id_new, now_ms(), time_zone)]
        + relationship.rel_sync_action_list(
            model, obj, version_new.get("rel_host_list", [])
        )
    )
    return resp_ok()


def api_version_create(model, obj, body):
    """new version, by default a child of the current HEAD (one 'base' parent
    entry); an explicit parent_list can attach it anywhere in the graph
    (empty list = a new root). HEAD moves to the created version; the version
    inherits the relationship lists of its base parent, and the rel-head
    table follows the new HEAD, all in one transaction."""
    data = data_parse(body)
    time_zone = timezone_parse(body.get("time_zone", 0), "time_zone")
    versions_by_id = {
        version["version_id"]: version
        for version in version_list_all(model, obj["obj_id"])
    }

    parent_list = body.get("parent_list")
    if parent_list is None:
        parent_list = [parent_entry_build(
            obj["head_version_id"], body.get("change_log", ""), obj["user_id"]
        )]
    parent_list = parent_list_normalize(model, obj, parent_list, versions_by_id)
    rel_host_list, rel_guest_list = rel_lists_inherit(parent_list, versions_by_id)

    time_stamp = now_ms()
    version = version_item_build(
        obj, id_generate(), alias_parse(body.get("alias", "")), parent_list, data,
        rel_host_list, rel_guest_list, time_stamp, time_zone,
    )
    transact_run(
        [
            transact_put(model["table_version_name"], version),
            head_touch_build(model, obj, version["version_id"], time_stamp, time_zone),
        ]
        + relationship.rel_sync_action_list(model, obj, rel_host_list)
    )
    return resp_ok({"version": version_public(version)})


def api_version_list(model, obj, query):
    """the whole version graph of the object (parent lists included; data and
    relationship lists excluded: fetch one version for those), in creation
    time order."""
    versions = version_list_all(model, obj["obj_id"])
    versions.sort(key=lambda version: version["create_at"])
    return resp_ok({"versions": [version_public(version) for version in versions]})


def api_version_get(model, obj, version_id):
    version = version_get(model, obj["obj_id"], version_id)
    return resp_ok({"version": version_public(version, is_full=True)})


def api_version_update(model, obj, version_id, body):
    """edit a version in place (no new version appears): replace its data,
    its alias, and/or its parent_list. editing the parent list is the history
    manipulation of this model; the only limitation is that the graph must
    stay acyclic."""
    version = version_get(model, obj["obj_id"], version_id)
    is_changed = False
    if "data" in body:
        version["data"] = data_parse(body)
        is_changed = True
    if "alias" in body:
        version["alias"] = alias_parse(body["alias"])
        is_changed = True
    if "parent_list" in body:
        versions_by_id = {
            item["version_id"]: item
            for item in version_list_all(model, obj["obj_id"])
        }
        parent_list = parent_list_normalize(model, obj, body["parent_list"], versions_by_id)
        cycle_check(version_id, parent_list, versions_by_id)
        version["parent_list"] = parent_list
        is_changed = True
    if not is_changed:
        raise ApiError(-1, "body must contain 'data', 'alias' and/or 'parent_list'")

    time_zone = timezone_parse(body.get("time_zone", 0), "time_zone")
    transact_run([
        transact_put(model["table_version_name"], version),
        obj_touch_build(model, obj, now_ms(), time_zone),
    ])
    return resp_ok({"version": version_public(version)})


def api_version_delete(model, obj, version_id, query):
    """delete one version. necessary limitations: the only remaining version
    can not be deleted, the HEAD version can not be deleted (move HEAD
    first), and a version pinned as guest version of a current relationship
    can not be deleted. the deleted version's entries disappear from the
    parent_list of every child version, in the SAME transaction as the
    delete."""
    if query.get("is_parent_relinked") is not None:
        raise ApiError(
            -1,
            "is_parent_relinked belongs to the timeline model; the dag model "
            "always removes the deleted version's entries from its children",
        )
    versions = version_list_all(model, obj["obj_id"])
    versions_by_id = {version["version_id"]: version for version in versions}
    if version_id not in versions_by_id:
        raise ApiError(-2, f"version not found: {version_id}", http_status=404)
    if len(versions) == 1:
        raise ApiError(-1, "deleting the only remaining version is not allowed")
    if obj["head_version_id"] == version_id:
        raise ApiError(
            -1,
            "deleting the HEAD version is not allowed: move HEAD first "
            "(PATCH the object with head_version_id)",
        )
    relationship.rel_pin_check(obj["obj_id"], version_id)

    time_zone = timezone_parse(query.get("time_zone", 0), "time_zone")
    action_list = [
        transact_delete(
            model["table_version_name"],
            {"obj_id": obj["obj_id"], "version_id": version_id},
        ),
    ]
    child_count = 0
    for child in versions:
        parent_list_new = [
            entry for entry in child["parent_list"]
            if entry["parent_id"] != version_id
        ]
        if parent_list_new == child["parent_list"]:
            continue
        child["parent_list"] = parent_list_new
        action_list.append(transact_put(model["table_version_name"], child))
        child_count += 1
    action_list.append(obj_touch_build(model, obj, now_ms(), time_zone))

    transact_run(action_list)
    return resp_ok({"child_count_updated": child_count})


# --------------------------------------------------- relationship integration


def rel_version_action_build(model, obj, rel_host_list, rel_guest_list,
                             change_log, time_zone):
    """transact actions of the automatic version made by a relationship
    operation: a child of the current HEAD carrying the HEAD's data and the
    given relationship lists; HEAD moves to it. returns (action list, the new
    version id)."""
    head = head_version_get(model, obj)
    time_stamp = now_ms()
    version = version_item_build(
        obj,
        id_generate(),
        "",
        [parent_entry_build(head["version_id"], change_log, obj["user_id"])],
        head["data"],
        rel_host_list,
        rel_guest_list,
        time_stamp,
        time_zone,
    )
    action_list = [
        transact_put(model["table_version_name"], version),
        head_touch_build(model, obj, version["version_id"], time_stamp, time_zone),
    ]
    return action_list, version["version_id"]


def rel_lists_update_action_build(model, obj, rel_host_list, rel_guest_list, time_zone):
    """transact actions of the IN-PLACE variant of a relationship operation
    (is_host_version_new / is_guest_version_new false): the relationship
    lists of the current HEAD version are overwritten, no new version
    appears. returns (action list, the unchanged HEAD version id)."""
    action = {"Update": {
        "TableName": model["table_version_name"],
        "Key": item_typed({
            "obj_id": obj["obj_id"], "version_id": obj["head_version_id"],
        }),
        "UpdateExpression": "SET rel_host_list = :h, rel_guest_list = :g",
        "ExpressionAttributeValues": item_typed({
            ":h": rel_host_list, ":g": rel_guest_list,
        }),
    }}
    action_list = [action, obj_touch_build(model, obj, now_ms(), time_zone)]
    return action_list, obj["head_version_id"]
