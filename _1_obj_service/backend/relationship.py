# relationships between objects: (host object @ version, type, guest object
# @ version, params). the type is a plain reference to a type of the
# _3_tag_and_type service; params is an arbitrary json object interpreted by
# the application layer.
#
# a relationship is logged HISTORICALLY in the version items of both sides:
# each version carries a rel_host_list (relationships where the object is
# host) and a rel_guest_list (where it is guest), attributes separate from
# the data attribute. by default every relationship create/update/delete
# automatically makes a new version of both objects (data unchanged, lists
# changed), in ONE dynamodb transaction; old versions keep the old lists, so
# history queries go through the version items. the api caller chooses per
# side whether the automatic version is made (is_host_version_new /
# is_guest_version_new, default true): with false, the lists of that side's
# current HEAD version are updated IN PLACE instead, so the application
# layer decides when a relationship change is worth a version.
#
# efficient queries exist only for the CURRENT relationships: the rel-head
# table mirrors the rel_host_list of every object's HEAD version, one row
# per relationship. every operation that changes which version is HEAD, or
# the HEAD's rel_host_list, updates this table in the same transaction
# (rel_sync_action_list): relationship writes, dag HEAD moves, dag creates
# branching from an old version, timeline moves/deletes of the latest
# version.
#
# the guest side of a relationship references a guest version: the special
# value 'HEAD' (the default) always means the guest's current HEAD; an
# explicit version id pins one version (which is then protected against
# deletion/move). relationships can go across objects of different history
# models, but not across users, and not from an object to itself.

import os

from boto3.dynamodb.conditions import Key

from service_shared import (
    ApiError,
    bool_parse,
    dynamodb,
    id_generate,
    now_ms,
    obj_deleted_check,
    obj_get,
    resp_ok,
    timezone_parse,
    transact_delete,
    transact_put,
    transact_run,
)

TABLE_REL_HEAD = os.environ["TABLE_REL_HEAD"]
table_rel = dynamodb.Table(TABLE_REL_HEAD)

GUEST_VERSION_HEAD = "HEAD"


# ------------------------------------------------------------- rel-head rows


def rel_rows_of_host(obj_id):
    """current relationships hosted by the object: one partition query."""
    rows = []
    params = {"KeyConditionExpression": Key("host_obj_id").eq(obj_id)}
    while True:
        page = table_rel.query(**params)
        rows.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return rows


def rel_rows_of_guest(obj_id):
    """current relationships pointing at the object as guest: gsi keys, then
    one lookup per row (KEYS_ONLY projection)."""
    key_list = []
    params = {
        "IndexName": "gsi_guest_obj_id",
        "KeyConditionExpression": Key("guest_obj_id").eq(obj_id),
    }
    while True:
        page = table_rel.query(**params)
        key_list.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    rows = []
    for key in key_list:
        row = table_rel.get_item(
            Key={"host_obj_id": key["host_obj_id"], "rel_id": key["rel_id"]}
        ).get("Item")
        if row is not None:
            rows.append(row)
    return rows


def rel_row_build(host_model_name, host_obj_id, host_entry):
    """rel-head row = the host-side list entry plus the host identity."""
    return {
        **host_entry,
        "host_model": host_model_name,
        "host_obj_id": host_obj_id,
    }


def rel_sync_action_list(model, obj, rel_host_list_new):
    """transact actions bringing the rel-head rows of the object (as host) in
    line with the given rel_host_list (normally the list of the version that
    is about to become HEAD). unchanged rows are skipped, so this is a no-op
    when the list matches the table."""
    rows_by_id = {row["rel_id"]: row for row in rel_rows_of_host(obj["obj_id"])}
    actions = []
    rel_id_new_set = set()
    for entry in rel_host_list_new:
        rel_id_new_set.add(entry["rel_id"])
        row_new = rel_row_build(model["model"], obj["obj_id"], entry)
        if rows_by_id.get(entry["rel_id"]) != row_new:
            actions.append(transact_put(TABLE_REL_HEAD, row_new))
    for rel_id in rows_by_id:
        if rel_id not in rel_id_new_set:
            actions.append(transact_delete(
                TABLE_REL_HEAD, {"host_obj_id": obj["obj_id"], "rel_id": rel_id}
            ))
    return actions


def rel_pin_check(obj_id, version_id):
    """a version pinned as the explicit guest version of a current
    relationship can not be deleted or moved: the relationship must be
    updated or deleted first. (the floating 'HEAD' guest version pins
    nothing.)"""
    for row in rel_rows_of_guest(obj_id):
        if row["guest_version_id"] == str(version_id):
            raise ApiError(
                -1,
                f"version {version_id} is pinned as the guest version of "
                f"relationship {row['rel_id']}: update or delete the "
                "relationship first",
            )


def rel_rows_absent_check(obj_id):
    """an object with current relationships (as host or guest) can not be
    permanently removed: its relationships must be deleted first, so no
    rel-head row is ever left pointing at a removed object."""
    if rel_rows_of_host(obj_id) or rel_rows_of_guest(obj_id):
        raise ApiError(
            -1,
            f"object has current relationships: {obj_id}, delete them first",
        )


# ----------------------------------------------------- list entries of a rel


def host_entry_update(host_entry, updates, time_stamp, time_zone):
    return {
        **host_entry,
        **updates,
        "modify_at": time_stamp,
        "modify_at_timezone": time_zone,
    }


def guest_entry_build(host_entry, host_model_name, host_obj_id):
    """the guest-side list entry of a relationship: the host identity plus
    the shared fields. the host version is not recorded (it changes with
    every host edit); the rel-head table answers what is current."""
    return {
        "rel_id": host_entry["rel_id"],
        "type_id": host_entry["type_id"],
        "host_model": host_model_name,
        "host_obj_id": host_obj_id,
        "params": host_entry["params"],
        "user_id": host_entry["user_id"],
        "create_at": host_entry["create_at"],
        "create_at_timezone": host_entry["create_at_timezone"],
        "modify_at": host_entry["modify_at"],
        "modify_at_timezone": host_entry["modify_at_timezone"],
    }


def list_entry_replace(entry_list, rel_id, entry_new):
    """the list with the entry of rel_id replaced (appended if absent, which
    can only happen after heavy history manipulation)."""
    found = [entry for entry in entry_list if entry["rel_id"] != rel_id]
    found.append(entry_new)
    return found


def list_entry_remove(entry_list, rel_id):
    return [entry for entry in entry_list if entry["rel_id"] != rel_id]


def params_parse(body):
    params = body.get("params", {})
    if not isinstance(params, dict):
        raise ApiError(-1, "params must be a json object")
    return params


def guest_version_parse(guest_model, guest_obj_id, value):
    """'HEAD' (float with the guest's HEAD) or an explicit, existing guest
    version id, normalized to a string."""
    if value == GUEST_VERSION_HEAD:
        return GUEST_VERSION_HEAD
    if not isinstance(value, (str, int)):
        raise ApiError(-1, "guest_version_id must be 'HEAD' or a version id")
    return guest_model["impl"].version_exist_check(guest_model, guest_obj_id, str(value))


def change_log_parse(source, name="change_log"):
    change_log = source.get(name, "")
    if not isinstance(change_log, str):
        raise ApiError(-1, f"{name} must be a string")
    return change_log


# -------------------------------------------------------------- version step


def rel_version_step(model, obj, rel_host_list, rel_guest_list, change_log,
                     time_zone, is_version_new):
    """transact actions applying new relationship lists to one side of a
    relationship operation. is_version_new is the api caller's choice for
    this side: true (the default) makes an automatic new version with the
    HEAD's data and the given lists, becoming the new HEAD; false overwrites
    the lists of the current HEAD version in place, so no new version
    appears (and the change_log has no place to land). either way the second
    element returned is the version now carrying the lists."""
    if is_version_new:
        return model["impl"].rel_version_action_build(
            model, obj, rel_host_list, rel_guest_list, change_log, time_zone
        )
    return model["impl"].rel_lists_update_action_build(
        model, obj, rel_host_list, rel_guest_list, time_zone
    )


def rel_lists_of_head(model, obj):
    """(rel_host_list, rel_guest_list) of the object's HEAD version."""
    head = model["impl"].head_version_get(model, obj)
    return head.get("rel_host_list", []), head.get("rel_guest_list", [])


def rel_row_resolve(host_obj_id, rel_id):
    row = table_rel.get_item(
        Key={"host_obj_id": host_obj_id, "rel_id": rel_id}
    ).get("Item")
    if row is None:
        raise ApiError(
            -2,
            f"relationship not found among current relationships: {rel_id} "
            f"(host {host_obj_id})",
            http_status=404,
        )
    return row


def guest_resolve(model_by_name, user_id, row):
    guest_model = model_by_name[row["guest_model"]]
    guest_obj = obj_get(guest_model, user_id, row["guest_obj_id"])
    return guest_model, guest_obj


# ------------------------------------------------------------------------ apis


def api_rel_create(host_model, host_obj, guest_model, guest_obj, body):
    """create a relationship: the host-side entry added on the host, the
    guest-side entry added on the guest (each on an automatic new version or
    in place on the HEAD version, per the is_..._version_new choices), and
    the rel-head row, in one transaction."""
    if host_obj["obj_id"] == guest_obj["obj_id"]:
        raise ApiError(-1, "an object can not have a relationship with itself")
    type_id = (body.get("type_id") or "").strip()
    if not type_id:
        raise ApiError(-1, "type_id is required (a type of the tag/type service)")
    guest_version_id = guest_version_parse(
        guest_model, guest_obj["obj_id"], body.get("guest_version_id", GUEST_VERSION_HEAD)
    )
    params = params_parse(body)
    change_log = change_log_parse(body)
    time_zone = timezone_parse(body.get("time_zone", 0), "time_zone")
    is_host_version_new = bool_parse(body, "is_host_version_new", True)
    is_guest_version_new = bool_parse(body, "is_guest_version_new", True)
    time_stamp = now_ms()

    host_entry = {
        "rel_id": id_generate(),
        "type_id": type_id,
        "guest_model": guest_model["model"],
        "guest_obj_id": guest_obj["obj_id"],
        "guest_version_id": guest_version_id,
        "params": params,
        "user_id": host_obj["user_id"],
        "create_at": time_stamp,
        "create_at_timezone": time_zone,
        "modify_at": time_stamp,
        "modify_at_timezone": time_zone,
    }
    guest_entry = guest_entry_build(host_entry, host_model["model"], host_obj["obj_id"])

    host_rel_host, host_rel_guest = rel_lists_of_head(host_model, host_obj)
    guest_rel_host, guest_rel_guest = rel_lists_of_head(guest_model, guest_obj)
    host_rel_host = host_rel_host + [host_entry]
    guest_rel_guest = guest_rel_guest + [guest_entry]

    action_list_host, host_version_id = rel_version_step(
        host_model, host_obj, host_rel_host, host_rel_guest, change_log,
        time_zone, is_host_version_new,
    )
    action_list_guest, guest_version_id_new = rel_version_step(
        guest_model, guest_obj, guest_rel_host, guest_rel_guest, change_log,
        time_zone, is_guest_version_new,
    )
    # the guest's rel_host_list is unchanged, so only the host needs a
    # rel-head sync (which puts the new row)
    transact_run(
        action_list_host + action_list_guest
        + rel_sync_action_list(host_model, host_obj, host_rel_host)
    )
    return resp_ok({
        "rel": rel_row_build(host_model["model"], host_obj["obj_id"], host_entry),
        "host_version_id": host_version_id,
        "guest_version_id_new": guest_version_id_new,
    })


def api_rel_update(host_model, host_obj, rel_id, body, model_by_name):
    """update params and/or the guest version reference of a current
    relationship: the entry replaced on both sides (each on an automatic new
    version or in place on the HEAD version, per the is_..._version_new
    choices), plus the rel-head row, in one transaction."""
    row = rel_row_resolve(host_obj["obj_id"], rel_id)
    guest_model, guest_obj = guest_resolve(model_by_name, host_obj["user_id"], row)
    obj_deleted_check(guest_obj)

    updates = {}
    if "params" in body:
        updates["params"] = params_parse(body)
    if "guest_version_id" in body:
        updates["guest_version_id"] = guest_version_parse(
            guest_model, guest_obj["obj_id"], body["guest_version_id"]
        )
    if not updates:
        raise ApiError(-1, "body must contain 'params' and/or 'guest_version_id'")
    change_log = change_log_parse(body)
    time_zone = timezone_parse(body.get("time_zone", 0), "time_zone")
    is_host_version_new = bool_parse(body, "is_host_version_new", True)
    is_guest_version_new = bool_parse(body, "is_guest_version_new", True)

    # the entry is rebuilt from the row (row = entry + host identity), so an
    # update works even if history manipulation removed it from the HEAD list
    host_entry_old = {
        key: value for key, value in row.items()
        if key not in ("host_model", "host_obj_id")
    }
    host_entry = host_entry_update(host_entry_old, updates, now_ms(), time_zone)
    guest_entry = guest_entry_build(host_entry, host_model["model"], host_obj["obj_id"])

    host_rel_host, host_rel_guest = rel_lists_of_head(host_model, host_obj)
    guest_rel_host, guest_rel_guest = rel_lists_of_head(guest_model, guest_obj)
    host_rel_host = list_entry_replace(host_rel_host, rel_id, host_entry)
    guest_rel_guest = list_entry_replace(guest_rel_guest, rel_id, guest_entry)

    action_list_host, host_version_id = rel_version_step(
        host_model, host_obj, host_rel_host, host_rel_guest, change_log,
        time_zone, is_host_version_new,
    )
    action_list_guest, guest_version_id_new = rel_version_step(
        guest_model, guest_obj, guest_rel_host, guest_rel_guest, change_log,
        time_zone, is_guest_version_new,
    )
    transact_run(
        action_list_host + action_list_guest
        + rel_sync_action_list(host_model, host_obj, host_rel_host)
    )
    return resp_ok({
        "rel": rel_row_build(host_model["model"], host_obj["obj_id"], host_entry),
        "host_version_id": host_version_id,
        "guest_version_id_new": guest_version_id_new,
    })


def api_rel_delete(host_model, host_obj, rel_id, query, model_by_name):
    """delete a current relationship: the entry removed on both sides (each
    on an automatic new version or in place on the HEAD version, per the
    is_..._version_new choices), plus the rel-head row delete, in one
    transaction. the relationship stays logged in older versions."""
    row = rel_row_resolve(host_obj["obj_id"], rel_id)
    guest_model, guest_obj = guest_resolve(model_by_name, host_obj["user_id"], row)
    obj_deleted_check(guest_obj)
    change_log = change_log_parse(query)
    time_zone = timezone_parse(query.get("time_zone", 0), "time_zone")
    is_host_version_new = bool_parse(query, "is_host_version_new", True)
    is_guest_version_new = bool_parse(query, "is_guest_version_new", True)

    host_rel_host, host_rel_guest = rel_lists_of_head(host_model, host_obj)
    guest_rel_host, guest_rel_guest = rel_lists_of_head(guest_model, guest_obj)
    host_rel_host = list_entry_remove(host_rel_host, rel_id)
    guest_rel_guest = list_entry_remove(guest_rel_guest, rel_id)

    action_list_host, host_version_id = rel_version_step(
        host_model, host_obj, host_rel_host, host_rel_guest, change_log,
        time_zone, is_host_version_new,
    )
    action_list_guest, guest_version_id_new = rel_version_step(
        guest_model, guest_obj, guest_rel_host, guest_rel_guest, change_log,
        time_zone, is_guest_version_new,
    )
    transact_run(
        action_list_host + action_list_guest
        + rel_sync_action_list(host_model, host_obj, host_rel_host)
    )
    return resp_ok({
        "host_version_id": host_version_id,
        "guest_version_id_new": guest_version_id_new,
    })


def api_rel_host_list(obj, query):
    """current relationships hosted by the object; ?type_id= narrows to one
    relationship type."""
    rows = rel_rows_of_host(obj["obj_id"])
    type_id = query.get("type_id")
    if type_id:
        rows = [row for row in rows if row["type_id"] == type_id]
    return resp_ok({"rels": rows})


def api_rel_guest_list(obj, query):
    """current relationships pointing at the object as guest; ?type_id=
    narrows to one relationship type."""
    rows = rel_rows_of_guest(obj["obj_id"])
    type_id = query.get("type_id")
    if type_id:
        rows = [row for row in rows if row["type_id"] == type_id]
    return resp_ok({"rels": rows})
