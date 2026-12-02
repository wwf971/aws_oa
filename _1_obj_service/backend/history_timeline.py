# timeline history model (obj-version-timeline): each version of an object
# is identified by a unix millisecond time stamp, which naturally gives a
# linear history along the timeline. the current version (HEAD) is always
# the latest one, so nothing is stored in the object metadata for it and
# HEAD can not be moved explicitly.
#
# each version carries a parent_list of the same shape as the dag model
# ({parent_id, parent_type, change_log, user_id}), but with at most ONE
# entry: semantically the parent is the previous version in the timeline, so
# by default the entry is filled automatically at creation (parent_id = the
# previous version's time stamp as a string; the first version has an empty
# list). an explicit parent_list in the create body overrides the automatic
# entry, and an empty list means no parent: a version is always allowed to
# have, or be set (PATCH) to have, no parent. the parent_list is a
# historical record: it is not rewritten when versions are later moved or
# deleted — except when a delete asks for it explicitly with
# ?is_parent_relinked=true: then every version whose parent points at the
# deleted version gets the deleted version's parent instead (or no parent,
# when the deleted version had none), in the same transaction as the delete.
# this serves application layers that maintain backup chains (e.g.
# _app_prompt): deleting one backup keeps the chain connected.
#
# history of an object can be manipulated with few limitations: a version
# can be moved to another time point (delete + put in one transaction), any
# version except the only remaining one can be deleted. two versions can not
# share one time stamp (the time stamp IS the version identity).
#
# relationship lists (rel_host_list / rel_guest_list, see relationship.py)
# are inherited from the previous version when a version is created, and the
# rel-head table is kept in line with the HEAD (latest) version's
# rel_host_list in the same transaction whenever an operation changes which
# version is the latest (create after the latest, move, delete of the
# latest).
#
# the api layer (lambda_function.py) is shared with the dag model; this
# module holds everything specific to the timeline model. in api paths the
# version id of this model is the time stamp written as a plain integer.

from boto3.dynamodb.conditions import Key

import relationship
from service_shared import (
    ApiError,
    alias_parse,
    bool_parse,
    data_parse,
    item_typed,
    now_ms,
    obj_touch_build,
    parent_entry_build,
    parent_entry_normalize,
    resp_ok,
    time_stamp_parse,
    timezone_parse,
    transact_delete,
    transact_put,
    transact_run,
)


# ------------------------------------------------------------ version storage


def version_get(model, obj_id, time_stamp):
    item = model["table_version"].get_item(
        Key={"obj_id": obj_id, "time_stamp": time_stamp}
    ).get("Item")
    if item is None:
        raise ApiError(-2, f"version not found at time stamp: {time_stamp}", http_status=404)
    return item


def version_exist_check(model, obj_id, version_id):
    """used when a relationship pins an explicit guest version. returns the
    normalized version id string (the time stamp as a plain integer)."""
    time_stamp = version_time_parse(version_id)
    version_get(model, obj_id, time_stamp)
    return str(time_stamp)


def version_list_range(model, obj_id, time_start=None, time_end=None):
    """versions of the object in time order; the optional bounds are
    inclusive. the time stamp is the sort key, so this is one key-condition
    query."""
    condition = Key("obj_id").eq(obj_id)
    if time_start is not None and time_end is not None:
        condition = condition & Key("time_stamp").between(time_start, time_end)
    elif time_start is not None:
        condition = condition & Key("time_stamp").gte(time_start)
    elif time_end is not None:
        condition = condition & Key("time_stamp").lte(time_end)

    versions = []
    params = {"KeyConditionExpression": condition}
    while True:
        page = model["table_version"].query(**params)
        versions.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return versions


def version_previous_get(model, obj_id, time_stamp):
    """the version right before the given time point (the semantic parent of
    a version created there), or None."""
    page = model["table_version"].query(
        KeyConditionExpression=(
            Key("obj_id").eq(obj_id) & Key("time_stamp").lt(time_stamp)
        ),
        ScanIndexForward=False,
        Limit=1,
    )
    return page["Items"][0] if page["Items"] else None


def version_public(version, is_full=False):
    found = {
        "time_stamp": version["time_stamp"],
        "time_stamp_timezone": version["time_stamp_timezone"],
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
        {"obj_id": obj_id, "time_stamp": version["time_stamp"]}
        for version in version_list_range(model, obj_id)
    ]


def version_time_parse(version_id):
    """in api paths the version id of this model is the time stamp itself."""
    return time_stamp_parse(version_id, "version id (a unix ms time stamp)")


def version_item_build(obj, body, parent_list, rel_host_list, rel_guest_list,
                       time_stamp, time_zone):
    return {
        "obj_id": obj["obj_id"],
        "time_stamp": time_stamp,
        "time_stamp_timezone": time_zone,
        "alias": alias_parse(body.get("alias", "")),
        "user_id": obj["user_id"],
        "parent_list": parent_list,
        "data": data_parse(body),
        "rel_host_list": rel_host_list,
        "rel_guest_list": rel_guest_list,
        "create_at": now_ms(),
        "create_at_timezone": time_zone,
    }


def parent_entry_auto_build(previous, change_log, user_id):
    """the automatic parent of a timeline version: one 'base' entry pointing
    at the previous version in the timeline, or no entry when there is no
    previous version."""
    if previous is None:
        return []
    return [parent_entry_build(str(int(previous["time_stamp"])), change_log, user_id)]


def parent_list_check(model, obj, parent_list):
    """for PATCH of a version: the timeline model assumes at most ONE parent
    entry (the previous version in the timeline). the entry is a semantic
    record, so the referenced time stamp is not checked for existence."""
    if not isinstance(parent_list, list):
        raise ApiError(-1, "parent_list must be a list of parent entries")
    if len(parent_list) > 1:
        raise ApiError(
            -1, "the timeline model assumes at most one parent_list entry"
        )
    return [
        parent_entry_normalize(entry, obj["user_id"]) for entry in parent_list
    ]


def head_sync_action_list(model, obj, version_head):
    """rel-head sync actions for the version that is (about to be) the
    latest. a no-op action list when the table already matches."""
    return relationship.rel_sync_action_list(
        model, obj, version_head.get("rel_host_list", [])
    )


# ------------------------------------------------------------------------ apis


def first_version_build(model, obj, body, time_stamp, time_zone):
    """the first version of a new object, at the given time stamp of the
    creation body (default: creation time), with an empty parent list and
    empty relationship lists. returns (transact put action, metadata extra,
    public version) for the object creation transaction of the shared api
    layer; the metadata stores nothing for HEAD (it is always the latest
    version)."""
    if "time_stamp" in body:
        time_stamp = time_stamp_parse(body["time_stamp"], "time_stamp")
    version = version_item_build(obj, body, [], [], [], time_stamp, time_zone)
    action = transact_put(model["table_version_name"], version)
    return action, {}, version_public(version)


def head_version_get(model, obj):
    """HEAD of the timeline model is the latest version."""
    page = model["table_version"].query(
        KeyConditionExpression=Key("obj_id").eq(obj["obj_id"]),
        ScanIndexForward=False,
        Limit=1,
    )
    if not page["Items"]:
        raise ApiError(-5, "object has no version", http_status=500)
    return page["Items"][0]


def api_head_change(model, obj, version_id_new, time_zone):
    raise ApiError(
        -1,
        "the timeline model has no movable HEAD: it is always the latest version",
    )


def api_version_create(model, obj, body):
    """new version at the given time stamp (default: now). the time stamp is
    the version identity, so a version at an already occupied time stamp is
    refused. the parent entry defaults to the previous version in the
    timeline; an explicit parent_list (at most one entry) overrides it, and
    an empty list makes a version with no parent (e.g. the start of a new
    series). the inherited relationship lists always come from the previous
    version regardless of the recorded parent, so the relationship state of
    the timeline is continued; when the new version becomes the latest (the
    normal case), the rel-head table follows it in the same transaction."""
    time_zone = timezone_parse(body.get("time_zone", 0), "time_zone")
    if "time_stamp" in body:
        time_stamp = time_stamp_parse(body["time_stamp"], "time_stamp")
    else:
        time_stamp = now_ms()

    previous = version_previous_get(model, obj["obj_id"], time_stamp)
    if "parent_list" in body:
        parent_list = parent_list_check(model, obj, body["parent_list"])
    else:
        parent_list = parent_entry_auto_build(
            previous, body.get("change_log", ""), obj["user_id"]
        )
    if previous is None:
        rel_host_list, rel_guest_list = [], []
    else:
        rel_host_list = previous.get("rel_host_list", [])
        rel_guest_list = previous.get("rel_guest_list", [])
    version = version_item_build(
        obj, body, parent_list, rel_host_list, rel_guest_list, time_stamp, time_zone
    )

    latest = head_version_get(model, obj)
    action_list = [
        transact_put(
            model["table_version_name"], version,
            condition="attribute_not_exists(obj_id)",
        ),
        obj_touch_build(model, obj, now_ms(), time_zone),
    ]
    if time_stamp > int(latest["time_stamp"]):
        action_list.extend(head_sync_action_list(model, obj, version))
    transact_run(
        action_list,
        message_condition_fail=(
            f"a version already exists at time stamp {time_stamp}: "
            "each time stamp identifies one version"
        ),
    )
    return resp_ok({"version": version_public(version)})


def api_version_list(model, obj, query):
    """versions in time order (data and relationship lists excluded: fetch
    one version for those); ?time_start= and ?time_end= give an inclusive
    range."""
    time_start = query.get("time_start")
    if time_start is not None:
        time_start = time_stamp_parse(time_start, "time_start")
    time_end = query.get("time_end")
    if time_end is not None:
        time_end = time_stamp_parse(time_end, "time_end")
    versions = version_list_range(model, obj["obj_id"], time_start, time_end)
    return resp_ok({"versions": [version_public(version) for version in versions]})


def api_version_get(model, obj, version_id):
    version = version_get(model, obj["obj_id"], version_time_parse(version_id))
    return resp_ok({"version": version_public(version, is_full=True)})


def api_version_update(model, obj, version_id, body):
    """edit a version in place (no new version appears): replace its data,
    its alias, its parent_list, and/or move it to another time stamp. the
    move is the history manipulation of this model; the time stamp is part
    of the key, so a move is a put of the new item plus a delete of the old
    one, in one transaction. when the move changes which version is the
    latest, the rel-head table follows in the same transaction. a version
    pinned as guest version of a current relationship can not be moved."""
    time_stamp_old = version_time_parse(version_id)
    version = version_get(model, obj["obj_id"], time_stamp_old)
    is_changed = False
    if "data" in body:
        version["data"] = data_parse(body)
        is_changed = True
    if "alias" in body:
        version["alias"] = alias_parse(body["alias"])
        is_changed = True
    if "parent_list" in body:
        version["parent_list"] = parent_list_check(model, obj, body["parent_list"])
        is_changed = True
    if "time_zone" in body:
        version["time_stamp_timezone"] = timezone_parse(body["time_zone"], "time_zone")
    time_stamp_new = time_stamp_old
    if "time_stamp" in body:
        time_stamp_new = time_stamp_parse(body["time_stamp"], "time_stamp")
        is_changed = True
    if not is_changed:
        raise ApiError(
            -1,
            "body must contain 'data', 'alias', 'parent_list' and/or 'time_stamp'",
        )

    touch = obj_touch_build(model, obj, now_ms(), version["time_stamp_timezone"])
    if time_stamp_new == time_stamp_old:
        transact_run([
            transact_put(model["table_version_name"], version),
            touch,
        ])
        return resp_ok({"version": version_public(version)})

    # a move: the version must not be pinned by a relationship, and when the
    # latest version changes, the rel-head table follows the new latest
    relationship.rel_pin_check(obj["obj_id"], str(time_stamp_old))
    version["time_stamp"] = time_stamp_new
    stamp_set_after = {
        int(key["time_stamp"]) for key in version_key_list(model, obj["obj_id"])
    }
    stamp_set_after.discard(time_stamp_old)
    stamp_set_after.add(time_stamp_new)
    stamp_latest_after = max(stamp_set_after)
    if stamp_latest_after == time_stamp_new:
        version_latest_after = version
    else:
        version_latest_after = version_get(model, obj["obj_id"], stamp_latest_after)

    transact_run(
        [
            transact_put(
                model["table_version_name"], version,
                condition="attribute_not_exists(obj_id)",
            ),
            transact_delete(
                model["table_version_name"],
                {"obj_id": obj["obj_id"], "time_stamp": time_stamp_old},
            ),
            touch,
        ]
        + head_sync_action_list(model, obj, version_latest_after),
        message_condition_fail=(
            f"a version already exists at time stamp {time_stamp_new}: "
            "each time stamp identifies one version"
        ),
    )
    return resp_ok({"version": version_public(version)})


def api_version_delete(model, obj, version_id, query):
    """delete one version. necessary limitations: the only remaining version
    can not be deleted, and a version pinned as guest version of a current
    relationship can not be deleted. HEAD needs no special treatment beyond
    the rel-head table: after deleting the latest version, the version before
    it is the HEAD, and the table follows its rel_host_list in the same
    transaction.

    by default the parent_list of the other versions is a historical record
    and stays untouched; with ?is_parent_relinked=true every version whose
    parent points at the deleted version gets the deleted version's parent
    instead (or no parent, when the deleted version had none), in the SAME
    transaction."""
    time_stamp = version_time_parse(version_id)
    version_deleted = version_get(model, obj["obj_id"], time_stamp)
    versions = version_list_range(model, obj["obj_id"])
    if len(versions) == 1:
        raise ApiError(-1, "deleting the only remaining version is not allowed")
    relationship.rel_pin_check(obj["obj_id"], str(time_stamp))

    time_zone = timezone_parse(query.get("time_zone", 0), "time_zone")
    action_list = [
        transact_delete(
            model["table_version_name"],
            {"obj_id": obj["obj_id"], "time_stamp": time_stamp},
        ),
        obj_touch_build(model, obj, now_ms(), time_zone),
    ]

    child_count_relinked = 0
    if bool_parse(query, "is_parent_relinked", False):
        for child in child_relink_list_build(versions, version_deleted):
            action_list.append(transact_put(model["table_version_name"], child))
            child_count_relinked += 1

    stamp_set = {int(version["time_stamp"]) for version in versions}
    if time_stamp == max(stamp_set):
        stamp_set.discard(time_stamp)
        version_latest_after = version_get(model, obj["obj_id"], max(stamp_set))
        action_list.extend(head_sync_action_list(model, obj, version_latest_after))
    transact_run(action_list)
    return resp_ok({"child_count_relinked": child_count_relinked})


def child_relink_list_build(versions, version_deleted):
    """the versions whose parent entry points at the deleted version, with
    that entry rewritten to point at the deleted version's own parent (the
    entry keeps its change_log etc, only parent_id changes); when the deleted
    version has no parent, the child ends up with no parent either."""
    stamp_deleted = str(int(version_deleted["time_stamp"]))
    parent_list_deleted = version_deleted["parent_list"]
    child_list = []
    for child in versions:
        if int(child["time_stamp"]) == int(version_deleted["time_stamp"]):
            continue
        parent_list_child = child["parent_list"]
        if not parent_list_child or parent_list_child[0]["parent_id"] != stamp_deleted:
            continue
        if parent_list_deleted:
            entry = dict(parent_list_child[0])
            entry["parent_id"] = parent_list_deleted[0]["parent_id"]
            child["parent_list"] = [entry]
        else:
            child["parent_list"] = []
        child_list.append(child)
    return child_list


# --------------------------------------------------- relationship integration


def rel_version_action_build(model, obj, rel_host_list, rel_guest_list,
                             change_log, time_zone):
    """transact actions of the automatic version made by a relationship
    operation: it carries the latest version's data and the given
    relationship lists, and is placed at max(now, latest + 1ms) so that it
    always becomes the new latest (= HEAD). returns (action list, the new
    version's time stamp as a string)."""
    latest = head_version_get(model, obj)
    time_stamp = max(now_ms(), int(latest["time_stamp"]) + 1)
    version = {
        "obj_id": obj["obj_id"],
        "time_stamp": time_stamp,
        "time_stamp_timezone": time_zone,
        "alias": "",
        "user_id": obj["user_id"],
        "parent_list": [parent_entry_build(
            str(int(latest["time_stamp"])), change_log, obj["user_id"]
        )],
        "data": latest["data"],
        "rel_host_list": rel_host_list,
        "rel_guest_list": rel_guest_list,
        "create_at": now_ms(),
        "create_at_timezone": time_zone,
    }
    action_list = [
        transact_put(model["table_version_name"], version),
        obj_touch_build(model, obj, now_ms(), time_zone),
    ]
    return action_list, str(time_stamp)


def rel_lists_update_action_build(model, obj, rel_host_list, rel_guest_list, time_zone):
    """transact actions of the IN-PLACE variant of a relationship operation
    (is_host_version_new / is_guest_version_new false): the relationship
    lists of the current HEAD (latest) version are overwritten, no new
    version appears. returns (action list, the unchanged HEAD time stamp as
    a string)."""
    latest = head_version_get(model, obj)
    action = {"Update": {
        "TableName": model["table_version_name"],
        "Key": item_typed({
            "obj_id": obj["obj_id"], "time_stamp": latest["time_stamp"],
        }),
        "UpdateExpression": "SET rel_host_list = :h, rel_guest_list = :g",
        "ExpressionAttributeValues": item_typed({
            ":h": rel_host_list, ":g": rel_guest_list,
        }),
    }}
    action_list = [action, obj_touch_build(model, obj, now_ms(), time_zone)]
    return action_list, str(int(latest["time_stamp"]))
