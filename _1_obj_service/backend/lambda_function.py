# obj service api, runs in lambda behind api gateway http api.
# api gateway jwt authorizer already verified the cognito token; this code
# resolves user_id from the user table, checks the role (admin/guest) from
# cognito groups, and serves the obj apis.
#
# an object is a general purpose wrapper: metadata (type, deleted status,
# HEAD, times) plus versions, each version holding the data as one json
# object, its parents (parent_list) and its relationship lists. two history
# models exist, obj-version-dag and obj-version-timeline; every /api/obj*
# request selects one through the query parameter ?model=dag|timeline (one
# merged api set, not two). objects of the two models live in different
# tables; the model specific logic lives in history_dag.py /
# history_timeline.py, both with the same function set, so the apis below
# dispatch through a model descriptor. relationships between objects live in
# relationship.py.
#
# api list (all responses use {code, data, message}; code 0 = success;
# 'm' below is the mandatory model query parameter):
#   GET    /api/me                                    role of the caller
#   GET    /api/obj?m&is_deleted_included=            list own objects
#   POST   /api/obj?m                                 create {type_id, data, obj_alias?,
#                                                       alias? (of the first version),
#                                                       time_zone?, time_stamp? (timeline)}
#   GET    /api/obj/{obj_id}?m                        object metadata
#   PATCH  /api/obj/{obj_id}?m                        {alias?} rename the object,
#                                                       {is_deleted?} restore / mark deleted,
#                                                       {head_version_id?} move HEAD (dag)
#   DELETE /api/obj/{obj_id}?m[&permanent=true]       mark deleted / permanent removal
#                                                       (one transaction: metadata + versions)
#   GET    /api/obj/{obj_id}/head?m                   HEAD version, all attributes
#   GET    /api/obj/{obj_id}/version?m                dag: whole graph;
#                                                       timeline: ?time_start=&time_end=
#   POST   /api/obj/{obj_id}/version?m                dag: {data, alias?, parent_list?,
#                                                       change_log?, time_zone?}; timeline:
#                                                       {data, alias?, time_stamp?,
#                                                       parent_list?, change_log?,
#                                                       time_zone?}. both models:
#                                                       parent_list [] = no parent
#   GET    /api/obj/{obj_id}/version/{version_id}?m   one version, all attributes
#   PATCH  /api/obj/{obj_id}/version/{version_id}?m   in-place edit. dag: {data?, alias?,
#                                                       parent_list?}; timeline: {data?,
#                                                       alias?, parent_list?, time_stamp?}
#   DELETE /api/obj/{obj_id}/version/{version_id}?m   delete version (?time_zone=)
#   POST   /api/obj/{obj_id}/rel?m                    create relationship, this obj = host:
#                                                       {type_id, guest_model, guest_obj_id,
#                                                       guest_version_id?='HEAD', params?,
#                                                       change_log?, time_zone?,
#                                                       is_host_version_new?=true,
#                                                       is_guest_version_new?=true}
#   GET    /api/obj/{obj_id}/rel-host?m&type_id=      current rels hosted by the obj
#   GET    /api/obj/{obj_id}/rel-guest?m&type_id=     current rels pointing at the obj
#   PATCH  /api/obj/{obj_id}/rel/{rel_id}?m           update {params?, guest_version_id?,
#                                                       change_log?, time_zone?,
#                                                       is_host_version_new?,
#                                                       is_guest_version_new?}
#   DELETE /api/obj/{obj_id}/rel/{rel_id}?m           delete rel (?change_log=&time_zone=
#                                                       &is_host_version_new=
#                                                       &is_guest_version_new=)
#
# both the object itself and every version can carry an alias, an optional
# easy to understand name (free text, no uniqueness enforced; naming schemes
# are the application layer's job). the object's alias is in the metadata,
# given at creation (obj_alias) or by PATCH of the object (alias); a
# version's alias is in the version item, given at creation or by PATCH of
# the version (automatic relationship versions have none). relationship
# writes make an automatic new version of each side
# by default; is_host_version_new / is_guest_version_new false updates the
# lists of that side's current HEAD version IN PLACE instead, so the
# application layer decides when a change is worth a version (in-place edits
# of a version's data work the same way, through PATCH of the version).
#
# the version id of the dag model is a random id; of the timeline model it is
# the version's time stamp as a plain integer. type ids (of objects and of
# relationships) are plain references to the _3_tag_and_type service, not
# validated against it (same spirit as asset ids in the asset timeline
# service); an object's type is given at creation and immutable. a deleted
# (not permanently removed) object refuses version and relationship writes
# until restored; reads still work. every user's objects are completely
# separated from other users': all tables are reached through the caller's
# own metadata partition (user_id first), and relationships never cross
# users.
#
# time storage (see time-format.md): time stamps are unix milliseconds stored
# as numbers, each accompanied by a timezone attribute in signed minutes
# (e.g. +09:00 -> 540).

import os
import traceback

from boto3.dynamodb.conditions import Key

import history_dag
import history_timeline
import relationship
from service_shared import (
    ApiError,
    alias_parse,
    body_parse,
    dynamodb,
    id_generate,
    now_ms,
    obj_deleted_check,
    obj_get,
    resp,
    resp_ok,
    timezone_parse,
    transact_delete,
    transact_put,
    transact_run,
)

TABLE_USER = os.environ["TABLE_USER"]
GROUP_ACCESS = os.environ["GROUP_ACCESS"]
GROUP_ADMIN = os.environ["GROUP_ADMIN"]

table_user = dynamodb.Table(TABLE_USER)


def model_build(model_name, impl):
    """descriptor of one history model: its table pair plus the module
    holding the model specific logic. all shared code receives one of these
    and never touches the other model's tables."""
    key = model_name.upper()
    table_obj_name = os.environ[f"TABLE_OBJ_{key}"]
    table_version_name = os.environ[f"TABLE_VERSION_{key}"]
    return {
        "model": model_name,
        "impl": impl,
        "table_obj_name": table_obj_name,
        "table_version_name": table_version_name,
        "table_obj": dynamodb.Table(table_obj_name),
        "table_version": dynamodb.Table(table_version_name),
    }


MODEL_DAG = model_build("dag", history_dag)
MODEL_TIMELINE = model_build("timeline", history_timeline)
MODEL_BY_NAME = {"dag": MODEL_DAG, "timeline": MODEL_TIMELINE}

# sub -> user_id, cached for the lifetime of the lambda container
user_id_cache = {}


# ------------------------------------------------------------------- handler


def lambda_handler(event, context):
    """every answer of this service is {code, message, data} and nothing
    else at the top level. what a route did not foresee (a field of a wrong
    type, an aws call that failed) is answered in that shape too, with http
    500, instead of the error shape of the lambda runtime."""
    try:
        return request_handle(event, context)
    except ApiError as error:
        return resp(error.http_status, error.code, message=error.message)
    except Exception as error:  # noqa: BLE001
        traceback.print_exc()
        return resp(
            500, -1,
            message=f"the service failed unexpectedly ({type(error).__name__})",
        )


def request_handle(event, context):
    method = event["requestContext"]["http"]["method"]
    path = event["rawPath"]
    claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
    query = event.get("queryStringParameters") or {}

    role = role_get(claims)
    if role is None:
        return resp(403, -3, message=f"user is not in group {GROUP_ACCESS}")

    user_id = user_id_resolve(claims["sub"])
    if user_id is None:
        return resp(
            403, -4,
            message="no user_id mapping for this cognito user, run ensure_user_table.py",
        )

    try:
        body = body_parse(event)
        return route(method, path, query, body, user_id, claims, role)
    except ApiError as error:
        return resp(error.http_status, error.code, message=error.message)


def route(method, path, query, body, user_id, claims, role):
    parts = path.strip("/").split("/")
    if len(parts) < 2 or parts[0] != "api":
        raise ApiError(-2, f"unknown path: {path}", http_status=404)

    if method == "GET" and parts[1:] == ["me"]:
        return api_me(user_id, claims, role)

    # every non-GET api writes, and writes are admin only
    if method != "GET" and role != "admin":
        return resp(403, -3, message="this operation needs admin role")

    if parts[1] != "obj":
        raise ApiError(-2, f"unknown api: {method} {path}", http_status=404)
    model = model_parse(query)
    rest = parts[2:]

    if not rest:
        if method == "GET":
            return api_obj_list(model, user_id, query)
        if method == "POST":
            return api_obj_create(model, user_id, body)
    elif len(rest) == 1:
        obj_id = rest[0]
        if method == "GET":
            return api_obj_get(model, user_id, obj_id)
        if method == "PATCH":
            return api_obj_update(model, user_id, obj_id, body)
        if method == "DELETE":
            return api_obj_delete(model, user_id, obj_id, query)
    elif len(rest) == 2 and rest[1] == "head" and method == "GET":
        return api_obj_head(model, user_id, rest[0])
    elif len(rest) == 2 and rest[1] == "version":
        if method == "GET":
            return api_version_list(model, user_id, rest[0], query)
        if method == "POST":
            return api_version_create(model, user_id, rest[0], body)
    elif len(rest) == 3 and rest[1] == "version":
        obj_id, _, version_id = rest
        if method == "GET":
            return api_version_get(model, user_id, obj_id, version_id)
        if method == "PATCH":
            return api_version_update(model, user_id, obj_id, version_id, body)
        if method == "DELETE":
            return api_version_delete(model, user_id, obj_id, version_id, query)
    elif len(rest) == 2 and rest[1] == "rel" and method == "POST":
        return api_rel_create(model, user_id, rest[0], body)
    elif len(rest) == 2 and rest[1] == "rel-host" and method == "GET":
        return relationship.api_rel_host_list(obj_get(model, user_id, rest[0]), query)
    elif len(rest) == 2 and rest[1] == "rel-guest" and method == "GET":
        return relationship.api_rel_guest_list(obj_get(model, user_id, rest[0]), query)
    elif len(rest) == 3 and rest[1] == "rel":
        obj_id, _, rel_id = rest
        if method == "PATCH":
            return api_rel_update(model, user_id, obj_id, rel_id, body)
        if method == "DELETE":
            return api_rel_delete(model, user_id, obj_id, rel_id, query)
    raise ApiError(-2, f"unknown api: {method} {path}", http_status=404)


def model_parse(query, name="model"):
    model_name = query.get(name)
    if model_name not in MODEL_BY_NAME:
        raise ApiError(
            -1,
            f"parameter {name} is required: 'dag' (obj-version-dag) or "
            "'timeline' (obj-version-timeline)",
        )
    return MODEL_BY_NAME[model_name]


# ---------------------------------------------------------------- auth / user


def role_get(claims):
    """role from cognito groups in the jwt: 'admin' / 'guest' / None (no access)."""
    groups = claims.get("cognito:groups", [])
    if isinstance(groups, str):
        # http api authorizer stringifies the list, e.g. "[admin asset-service]"
        groups = groups.strip("[]").split()
    if GROUP_ACCESS not in groups:
        return None
    return "admin" if GROUP_ADMIN in groups else "guest"


def user_id_resolve(sub):
    if sub in user_id_cache:
        return user_id_cache[sub]
    found = table_user.query(
        IndexName="gsi_auth_id",
        KeyConditionExpression=Key("auth_id").eq(f"cognito#{sub}"),
    )["Items"]
    if not found:
        return None
    user_id_cache[sub] = found[0]["user_id"]
    return user_id_cache[sub]


# ------------------------------------------------------------ object storage


def obj_deleted_set(model, user_id, obj_id, is_deleted, time_zone):
    model["table_obj"].update_item(
        Key={"user_id": user_id, "obj_id": obj_id},
        UpdateExpression=(
            "SET is_deleted = :d, modify_at = :t, modify_at_timezone = :z"
        ),
        ExpressionAttributeValues={
            ":d": is_deleted,
            ":t": now_ms(),
            ":z": time_zone,
        },
    )


def obj_alias_set(model, user_id, obj_id, alias, time_zone):
    """rename the object: the alias lives in the metadata ('#alias' because
    attribute names in update expressions may collide with reserved words)."""
    model["table_obj"].update_item(
        Key={"user_id": user_id, "obj_id": obj_id},
        UpdateExpression=(
            "SET #alias = :a, modify_at = :t, modify_at_timezone = :z"
        ),
        ExpressionAttributeNames={"#alias": "alias"},
        ExpressionAttributeValues={
            ":a": alias,
            ":t": now_ms(),
            ":z": time_zone,
        },
    )


# ------------------------------------------------------------- apis: object


def api_me(user_id, claims, role):
    return resp_ok({
        "user_id": user_id,
        "username": claims.get("cognito:username") or claims.get("username"),
        "email": claims.get("email"),
        "role": role,
    })


def api_obj_list(model, user_id, query):
    """all objects of the user under this history model: one partition query
    (the metadata table is partitioned by user first). deleted objects are
    excluded unless ?is_deleted_included=true."""
    objs = []
    params = {"KeyConditionExpression": Key("user_id").eq(user_id)}
    while True:
        page = model["table_obj"].query(**params)
        objs.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        params["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    if query.get("is_deleted_included") != "true":
        objs = [obj for obj in objs if not obj.get("is_deleted")]
    return resp_ok({"objs": objs})


def api_obj_create(model, user_id, body):
    """create an object together with its first version, in one transaction.
    type_id (a type of the _3_tag_and_type service, plain reference) is given
    here and can not be changed later. obj_alias is the optional alias of the
    OBJECT (in the metadata; '' = unnamed); alias is the optional alias of
    the first version."""
    type_id = (body.get("type_id") or "").strip()
    if not type_id:
        raise ApiError(-1, "type_id is required (a type of the tag/type service)")
    time_zone = timezone_parse(body.get("time_zone", 0), "time_zone")

    time_stamp = now_ms()
    obj = {
        "user_id": user_id,
        "obj_id": id_generate(),
        "type_id": type_id,
        "alias": alias_parse(body.get("obj_alias", "")),
        "is_deleted": False,
        "create_at": time_stamp,
        "create_at_timezone": time_zone,
        "modify_at": time_stamp,
        "modify_at_timezone": time_zone,
    }
    action_version, metadata_extra, version = model["impl"].first_version_build(
        model, obj, body, time_stamp, time_zone
    )
    obj.update(metadata_extra)
    transact_run([
        transact_put(model["table_obj_name"], obj),
        action_version,
    ])
    return resp_ok({"obj": obj, "version": version})


def api_obj_get(model, user_id, obj_id):
    return resp_ok({"obj": obj_get(model, user_id, obj_id)})


def api_obj_update(model, user_id, obj_id, body):
    """the mutable metadata: alias (rename the object), is_deleted (true =
    mark deleted, false = restore) and, for the dag model, head_version_id
    (move HEAD). type_id and the history model are immutable."""
    obj = obj_get(model, user_id, obj_id)
    time_zone = timezone_parse(body.get("time_zone", 0), "time_zone")

    is_changed = False
    if "alias" in body:
        alias = alias_parse(body["alias"])
        obj_alias_set(model, user_id, obj_id, alias, time_zone)
        obj["alias"] = alias
        is_changed = True
    if "is_deleted" in body:
        if not isinstance(body["is_deleted"], bool):
            raise ApiError(-1, "is_deleted must be a boolean")
        obj_deleted_set(model, user_id, obj_id, body["is_deleted"], time_zone)
        obj["is_deleted"] = body["is_deleted"]
        is_changed = True
    if "head_version_id" in body:
        obj_deleted_check(obj)
        model["impl"].api_head_change(model, obj, body["head_version_id"], time_zone)
        is_changed = True
    if not is_changed:
        raise ApiError(
            -1, "body must contain 'alias', 'is_deleted' and/or 'head_version_id'"
        )
    return resp_ok()


def api_obj_delete(model, user_id, obj_id, query):
    """without ?permanent=true: record the deleted status in the metadata
    (versions stay, restore is possible). with it: remove the metadata and
    every version in ONE atomic transaction; refused while the object has
    current relationships (as host or guest), so no rel-head row is ever
    left pointing at a removed object."""
    obj = obj_get(model, user_id, obj_id)
    if query.get("permanent") != "true":
        obj_deleted_set(
            model, user_id, obj_id, True,
            timezone_parse(query.get("time_zone", 0), "time_zone"),
        )
        return resp_ok()

    relationship.rel_rows_absent_check(obj_id)
    key_list = model["impl"].version_key_list(model, obj_id)
    action_list = [
        transact_delete(
            model["table_obj_name"], {"user_id": user_id, "obj_id": obj_id}
        ),
    ]
    for key in key_list:
        action_list.append(transact_delete(model["table_version_name"], key))
    transact_run(action_list)
    return resp_ok({"version_count_deleted": len(key_list)})


def api_obj_head(model, user_id, obj_id):
    obj = obj_get(model, user_id, obj_id)
    version = model["impl"].head_version_get(model, obj)
    return resp_ok({"version": model["impl"].version_public(version, is_full=True)})


# ------------------------------------------------------------ apis: version


def api_version_list(model, user_id, obj_id, query):
    obj = obj_get(model, user_id, obj_id)
    return model["impl"].api_version_list(model, obj, query)


def api_version_create(model, user_id, obj_id, body):
    obj = obj_get(model, user_id, obj_id)
    obj_deleted_check(obj)
    return model["impl"].api_version_create(model, obj, body)


def api_version_get(model, user_id, obj_id, version_id):
    obj = obj_get(model, user_id, obj_id)
    return model["impl"].api_version_get(model, obj, version_id)


def api_version_update(model, user_id, obj_id, version_id, body):
    obj = obj_get(model, user_id, obj_id)
    obj_deleted_check(obj)
    return model["impl"].api_version_update(model, obj, version_id, body)


def api_version_delete(model, user_id, obj_id, version_id, query):
    obj = obj_get(model, user_id, obj_id)
    obj_deleted_check(obj)
    return model["impl"].api_version_delete(model, obj, version_id, query)


# ------------------------------------------------------- apis: relationship


def api_rel_create(model, user_id, obj_id, body):
    """create a relationship hosted by the object in the path; the guest
    object is selected by guest_model + guest_obj_id in the body and must
    belong to the caller too (relationships never cross users)."""
    host_obj = obj_get(model, user_id, obj_id)
    obj_deleted_check(host_obj)
    guest_model = model_parse(body, name="guest_model")
    guest_obj = obj_get(guest_model, user_id, body.get("guest_obj_id") or "")
    obj_deleted_check(guest_obj)
    return relationship.api_rel_create(model, host_obj, guest_model, guest_obj, body)


def api_rel_update(model, user_id, obj_id, rel_id, body):
    host_obj = obj_get(model, user_id, obj_id)
    obj_deleted_check(host_obj)
    return relationship.api_rel_update(model, host_obj, rel_id, body, MODEL_BY_NAME)


def api_rel_delete(model, user_id, obj_id, rel_id, query):
    host_obj = obj_get(model, user_id, obj_id)
    obj_deleted_check(host_obj)
    return relationship.api_rel_delete(model, host_obj, rel_id, query, MODEL_BY_NAME)
