# test of the obj service:
#
#   backend  (default) needs no deployed obj architecture: creates a
#            TEMPORARY stack from zero (2 dag tables + 2 timeline tables +
#            rel-head table + lambda) under the prefix
#            {prefix}-temp-{timestamp}, runs the api flows through the temp
#            lambda with claims of a real admin cognito user (fabricated
#            authorizer event), then removes every temp resource. this
#            reproduces ensurement, operation and removal of the
#            architecture. 'backend' is shorthand for all of the following
#            flow items, each of which can also be selected alone (the temp
#            stack is created either way):
#     model     the mandatory ?model= query parameter is checked
#     dag       dag model: object CRUD with soft delete/restore, aliases of
#               the object and of versions, version graph (branch, merge,
#               parent list edit with cycle prohibition, empty parent list =
#               second root, set parents to null, HEAD moves, delete
#               updating children in one transaction), permanent removal
#     timeline  timeline model: versions along the timeline (automatic and
#               explicit parent entries incl. empty = no parent, range
#               query, duplicate time stamp refusal, time point move,
#               implicit HEAD, delete with parent relink), permanent removal
#     rel       relationships between objects: automatic versioning of both
#               sides, per-side in-place variant (is_..._version_new false),
#               rel-head rows following the host HEAD, guest version pinning
#     rollback  permanent removal with denied version deletes must roll back
#               as one transaction, leaving everything intact
#            exception to the from-zero rule: the lambda execution roles
#            (including the denied role of the rollback item) use STABLE
#            names (still containing the -temp- marker so --clean finds
#            them) and are kept across runs, because in this aws account a
#            freshly created role can stay un-assumable by lambda for many
#            minutes. only their inline policies are rewritten each run for
#            the current timestamped tables. the very first run (roles not
#            created yet) may still fail on role assumability: simply rerun
#            a few minutes later.
#   api      checks that the DEPLOYED http api rejects requests without a
#            cognito jwt; requires ensure_architect.py to have been run
#            (reads the api endpoint from config_gen.yaml).
#
# external dependency of both items: _0_auth_cognito must be deployed
# (cognito user pool with an admin user, user table with its user_id
# mapping). type ids in this service are plain references (not validated
# against the tag/type service), so the flows use generated fake type ids.
#
# run the default item:  python test.py
# run selected items:    python test.py api backend
#                        python test.py rel
#                        python test.py dag timeline
# clean test residue:    python test.py --clean
# clean old-prefix residue:
#                        python test.py --clean --assume-prefix old-prefix

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_utils import (
    TestFail,
    check,
    check_count,
    id_generate,
    lambda_delete,
    lambda_role_delete,
    lambda_role_ensure,
    step,
    table_delete,
    timestamp_resource_make,
)
from config_gen import (
    aws_client_make,
    cognito_gen_load,
    config_gen_load,
    config_load,
    names_build,
)
from ensure_architect import (
    api_lambda_ensure,
    api_role_ensure,
    obj_tables_ensure,
    role_policy_build,
)

# the flow items of the backend test; 'backend' selects all of them
FLOW_ITEM_LIST = ["model", "dag", "timeline", "rel", "rollback"]
ITEM_LIST = ["api", "backend"] + FLOW_ITEM_LIST
ITEM_LIST_DEFAULT = ["backend"]

MINUTE_MS = 60 * 1000
TIMEZONE_TEST = 540  # +09:00 in minutes
# iam policy changes are not always visible on the next request
IAM_PROPAGATE_SEC = 10

# table name suffixes of this service, for --clean matching
TABLE_SUFFIX_LIST = (
    "-obj-dag",
    "-obj-version-dag",
    "-obj-timeline",
    "-obj-version-timeline",
    "-rel-head",
)


def test_run(args):
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    if args.clean:
        test_resources_clean(config)
        return

    item_list = args.items or ITEM_LIST_DEFAULT
    if "api" in item_list:
        test_api()
    if "backend" in item_list:
        flow_item_list = FLOW_ITEM_LIST
    else:
        flow_item_list = [item for item in FLOW_ITEM_LIST if item in item_list]
    if flow_item_list:
        test_backend(config, flow_item_list)
    print(f"\nall {check_count()} checks passed")


# ------------------------------------------------------------------ item: api


def test_api():
    step("api: deployed http api rejects a request without a jwt")
    config_gen = config_gen_load().get("obj_service")
    if config_gen is None:
        raise SystemExit(
            "obj_service not found in config_gen.yaml: the api item tests "
            "the deployed http api, run ensure_architect.py first"
        )
    try:
        urlopen(f"{config_gen['api_endpoint']}/api/obj?model=dag", timeout=30)
        status = 200
    except HTTPError as error:
        status = error.code
    check(status in (401, 403), "/api/obj rejects a request without a jwt")


# -------------------------------------------------------------- item: backend


def test_backend(config, flow_item_list):
    """create temp architecture from zero -> run the selected api flows ->
    remove it."""
    prefix_temp = f"{config['name_prefix']}-temp-{timestamp_resource_make()}"
    names = names_build({"name_prefix": prefix_temp})
    names["table_user"] = cognito_gen_load()["user_table"]["table_name"]
    # the execution roles keep stable names (no timestamp) and are reused
    # across runs: a freshly created role stays un-assumable by lambda for
    # many minutes in this aws account, so the roles are kept by the cleanup
    # and only their inline policies are rewritten each run to point at the
    # current timestamped tables. the denied role is for the rollback check:
    # its policy never allows DeleteItem on the version tables (see
    # test_permanent_removal_rollback)
    names["lambda_role"] = f"{config['name_prefix']}-temp-api-role"
    names["lambda_role_denied"] = f"{config['name_prefix']}-temp-api-denied-role"

    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    sts = aws_client_make(config, "sts")
    cognito = aws_client_make(config, "cognito-idp")

    temp_resources_absent_check(dynamodb, lambda_client, names)
    claims = admin_claims_get(config, cognito)

    try:
        step(f"backend: create temp architecture, prefix {prefix_temp}")
        region = config["aws"]["region_name"]
        account_id = sts.get_caller_identity()["Account"]
        obj_tables_ensure(dynamodb, names)
        role_arn = api_role_ensure(iam, names, region, account_id)
        lambda_role_ensure(
            iam,
            names["lambda_role_denied"],
            role_policy_build(names, region, account_id, is_version_delete_allowed=False),
        )
        api_lambda_ensure(lambda_client, names, config, role_arn)
        lambda_client.get_waiter("function_active_v2").wait(
            FunctionName=names["lambda_function"]
        )
        # the reused roles had their inline policies rewritten above for the
        # new table names; give iam a moment to propagate the policies
        time.sleep(IAM_PROPAGATE_SEC)

        def call(method, path, body=None, query=None):
            return lambda_api_call(
                lambda_client, names["lambda_function"], claims, method, path, body, query
            )

        user_id = admin_user_id_get(call)
        if "model" in flow_item_list:
            test_model_param(call)
        if "dag" in flow_item_list:
            test_dag_flow(call, user_id)
        if "timeline" in flow_item_list:
            test_timeline_flow(call, user_id)
        if "rel" in flow_item_list:
            test_rel_flow(call, user_id)
        if "rollback" in flow_item_list:
            test_permanent_removal_rollback(call, lambda_client, iam, names)
    finally:
        step("backend: remove temp architecture")
        error_list = temp_resource_set_delete(dynamodb, lambda_client, names)
        if error_list and sys.exc_info()[0] is None:
            raise error_list[0]


# ------------------------------------------------------------ flow: parameter


def admin_user_id_get(call):
    """resolve the user_id of the admin test user through the temp lambda;
    every flow item needs it, so this runs before the selected flows."""
    step("backend: resolve the admin test user")
    response = call("GET", "/api/me")
    check(response["code"] == 0, f"me request succeeds: {response}")
    check(response["data"]["role"] == "admin", "selected test user has the admin role")
    return response["data"]["user_id"]


def test_model_param(call):
    step("backend: the model query parameter is required and checked")
    response = call("GET", "/api/obj")
    check(response["code"] < 0, f"obj list without model parameter fails: {response}")
    response = call("GET", "/api/obj", query={"model": "xxx"})
    check(response["code"] < 0, f"obj list with unknown model fails: {response}")
    for model in ("dag", "timeline"):
        response = call("GET", "/api/obj", query={"model": model})
        check(
            response["code"] == 0 and response["data"]["objs"] == [],
            f"freshly created {model} table has no object",
        )


# ------------------------------------------------------------------ flow: dag


def test_dag_flow(call, user_id):
    step("backend: dag model, object CRUD and version graph")
    query = {"model": "dag"}
    type_id = type_id_make()
    data = [{"note": f"content {index}", "count": index} for index in range(6)]

    # ------------------------------------------------------------- obj create
    response = call(
        "POST", "/api/obj",
        {"type_id": type_id, "data": data[1], "obj_alias": "graph object",
         "alias": "initial", "time_zone": TIMEZONE_TEST},
        query,
    )
    check(response["code"] == 0, f"dag object creation succeeds: {response}")
    obj_id = response["data"]["obj"]["obj_id"]
    v1 = response["data"]["version"]["version_id"]
    check(
        response["data"]["obj"]["head_version_id"] == v1,
        "HEAD of the fresh object is its first version",
    )
    check(
        response["data"]["obj"]["alias"] == "graph object",
        "obj_alias given at object creation is on the object metadata",
    )
    check(
        response["data"]["version"]["parent_list"] == [],
        "first version is a root version (empty parent list)",
    )
    check(
        response["data"]["version"]["alias"] == "initial",
        "alias given at object creation is on the first version",
    )

    response = call("POST", "/api/obj", {"data": data[1]}, query)
    check(response["code"] < 0, f"object creation without type_id fails: {response}")

    response = call("GET", f"/api/obj/{obj_id}", query=query)
    check(
        response["code"] == 0 and response["data"]["obj"]["type_id"] == type_id,
        "object metadata stores the type id",
    )

    # ------------------------------------------------------------ object alias
    response = call("PATCH", f"/api/obj/{obj_id}", {"alias": "graph, renamed"}, query)
    check(response["code"] == 0, f"object rename succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}", query=query)
    check(
        response["data"]["obj"]["alias"] == "graph, renamed",
        "edited object alias is stored",
    )
    response = call("PATCH", f"/api/obj/{obj_id}", {"alias": 5}, query)
    check(response["code"] < 0, f"a non-string object alias is refused: {response}")
    response = call("GET", "/api/obj", query=query)
    check(
        [obj["alias"] for obj in response["data"]["objs"]] == ["graph, renamed"],
        "object listing carries the object alias",
    )
    response = call("GET", f"/api/obj/{obj_id}", query={"model": "timeline"})
    check(
        response["code"] < 0,
        f"dag object is not visible through the timeline model: {response}",
    )
    response = call("GET", f"/api/obj/{obj_id}/head", query=query)
    check(
        response["data"]["version"]["data"] == data[1],
        f"HEAD version carries the creation data: {response}",
    )

    # -------------------------------------------- version graph: chain, branch,
    # merge; v1 <- v2, v1 <- v3, (v3, v2) <- v4, HEAD moves to each new version
    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[2], "change_log": "edit 2", "alias": "second draft"}, query,
    )
    check(response["code"] == 0, f"version 2 creation succeeds: {response}")
    v2 = response["data"]["version"]["version_id"]
    check(
        response["data"]["version"]["alias"] == "second draft",
        "alias given at version creation is stored",
    )
    check(
        response["data"]["version"]["parent_list"] == [{
            "parent_id": v1,
            "parent_type": "base",
            "change_log": "edit 2",
            "user_id": user_id,
        }],
        "default parent is one 'base' entry pointing at HEAD, with change log"
        f" and user id filled: {response['data']['version']['parent_list']}",
    )
    response = call("GET", f"/api/obj/{obj_id}", query=query)
    check(
        response["data"]["obj"]["head_version_id"] == v2,
        "HEAD moved to the created version",
    )

    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[3], "parent_list": [{"parent_id": v1, "parent_type": "base"}]},
        query,
    )
    check(response["code"] == 0, f"branch version 3 creation succeeds: {response}")
    v3 = response["data"]["version"]["version_id"]

    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[4], "parent_list": [
            {"parent_id": v3, "parent_type": "base"},
            {"parent_id": v2, "parent_type": "merge", "change_log": "merge v2"},
        ]},
        query,
    )
    check(response["code"] == 0, f"merge version 4 creation succeeds: {response}")
    v4 = response["data"]["version"]["version_id"]

    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[5], "parent_list": [{"parent_id": v1, "parent_type": "parent"}]},
        query,
    )
    check(response["code"] < 0, f"non-standard parent_type fails: {response}")
    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[5], "parent_list": [
            {"parent_id": "nonexist0version", "parent_type": "base"},
        ]},
        query,
    )
    check(response["code"] < 0, f"nonexistent parent version fails: {response}")

    response = call("GET", f"/api/obj/{obj_id}/version", query=query)
    check(response["code"] == 0, f"version graph listing succeeds: {response}")
    versions_by_id = {
        version["version_id"]: version for version in response["data"]["versions"]
    }
    check(len(versions_by_id) == 4, "graph has the 4 created versions")
    parent_id_list = [
        (entry["parent_type"], entry["parent_id"])
        for entry in versions_by_id[v4]["parent_list"]
    ]
    check(
        parent_id_list == [("base", v3), ("merge", v2)],
        f"merge version holds both parents: {parent_id_list}",
    )
    check(
        versions_by_id[v2]["alias"] == "second draft"
        and versions_by_id[v3]["alias"] == "",
        "version listing carries the aliases; an unnamed version has ''",
    )

    # ------------------------------- null parents: second root, set to null
    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[5], "parent_list": []}, query,
    )
    check(response["code"] == 0, f"version creation with empty parent list succeeds: {response}")
    v5 = response["data"]["version"]["version_id"]
    check(
        response["data"]["version"]["parent_list"] == [],
        "the created version is a second root (no parent)",
    )
    response = call("GET", f"/api/obj/{obj_id}", query=query)
    check(
        response["data"]["obj"]["head_version_id"] == v5,
        "HEAD moved to the new root",
    )
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{v5}",
        {"parent_list": [{"parent_id": v2, "parent_type": "base"}]}, query,
    )
    check(response["code"] == 0, f"the root gains a parent by edit: {response}")
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{v5}", {"parent_list": []}, query
    )
    check(response["code"] == 0, f"parents set back to null: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version/{v5}", query=query)
    check(
        response["data"]["version"]["parent_list"] == [],
        "the version has no parent again",
    )
    # restore the graph of the following checks: HEAD back to v4, root gone
    response = call("PATCH", f"/api/obj/{obj_id}", {"head_version_id": v4}, query)
    check(response["code"] == 0, f"HEAD move back to version 4 succeeds: {response}")
    response = call("DELETE", f"/api/obj/{obj_id}/version/{v5}", query=query)
    check(response["code"] == 0, f"second root deletion succeeds: {response}")

    # --------------------------------------------------------- version editing
    response = call("GET", f"/api/obj/{obj_id}/version/{v2}", query=query)
    check(
        response["data"]["version"]["data"] == data[2],
        "version 2 carries its own data",
    )
    data_2_new = {"note": "content 2 edited"}
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{v2}", {"data": data_2_new}, query
    )
    check(response["code"] == 0, f"version data edit succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version/{v2}", query=query)
    check(response["data"]["version"]["data"] == data_2_new, "edited data is stored")

    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{v2}", {"alias": "second, edited"}, query
    )
    check(response["code"] == 0, f"alias edit succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version/{v2}", query=query)
    check(
        response["data"]["version"]["alias"] == "second, edited",
        "edited alias is stored",
    )
    response = call("PATCH", f"/api/obj/{obj_id}/version/{v2}", {"alias": 5}, query)
    check(response["code"] < 0, f"a non-string alias is refused: {response}")

    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{v1}",
        {"parent_list": [{"parent_id": v4, "parent_type": "base"}]}, query,
    )
    check(
        response["code"] < 0,
        f"parent edit creating a cycle is prohibited: {response}",
    )
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{v3}",
        {"parent_list": [{"parent_id": v2, "parent_type": "base"}]}, query,
    )
    check(response["code"] == 0, f"history edit (reparent v3 onto v2) succeeds: {response}")

    # ------------------------------------------------------------- HEAD moving
    response = call("DELETE", f"/api/obj/{obj_id}/version/{v4}", query=query)
    check(response["code"] < 0, f"deleting the HEAD version is refused: {response}")
    response = call(
        "PATCH", f"/api/obj/{obj_id}", {"head_version_id": "nonexist0version"}, query
    )
    check(response["code"] < 0, f"moving HEAD to a nonexistent version fails: {response}")
    response = call("PATCH", f"/api/obj/{obj_id}", {"head_version_id": v3}, query)
    check(response["code"] == 0, f"moving HEAD to version 3 succeeds: {response}")

    # ------------------------------------- version delete updates the children
    # after the reparent above, v2 is parent of v3 (base) and of v4 (merge)
    response = call(
        "DELETE", f"/api/obj/{obj_id}/version/{v2}",
        query={**query, "is_parent_relinked": "true"},
    )
    check(
        response["code"] < 0,
        f"is_parent_relinked (a timeline option) is refused by the dag model: {response}",
    )
    response = call("DELETE", f"/api/obj/{obj_id}/version/{v2}", query=query)
    check(response["code"] == 0, f"version 2 deletion succeeds: {response}")
    check(
        response["data"]["child_count_updated"] == 2,
        "deletion updated the parent list of both children in the transaction",
    )
    response = call("GET", f"/api/obj/{obj_id}/version/{v3}", query=query)
    check(
        response["data"]["version"]["parent_list"] == [],
        "version 3 lost its parent entry pointing at the deleted version",
    )
    response = call("GET", f"/api/obj/{obj_id}/version/{v4}", query=query)
    check(
        [(entry["parent_type"], entry["parent_id"])
         for entry in response["data"]["version"]["parent_list"]] == [("base", v3)],
        "version 4 kept only its parent entry not pointing at the deleted version",
    )
    response = call("GET", f"/api/obj/{obj_id}/version", query=query)
    check(len(response["data"]["versions"]) == 3, "graph has 3 versions left")

    # ---------------------------------------------------- soft delete / restore
    response = call("DELETE", f"/api/obj/{obj_id}", query=query)
    check(response["code"] == 0, f"object soft delete succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}", query=query)
    check(
        response["data"]["obj"]["is_deleted"] is True,
        "deleted status is recorded in the metadata",
    )
    response = call("POST", f"/api/obj/{obj_id}/version", {"data": data[5]}, query)
    check(response["code"] < 0, f"version write on a deleted object is refused: {response}")
    response = call("GET", "/api/obj", query=query)
    check(
        response["data"]["objs"] == [],
        "deleted object is excluded from the default listing",
    )
    response = call("GET", "/api/obj", query={**query, "is_deleted_included": "true"})
    check(
        [obj["obj_id"] for obj in response["data"]["objs"]] == [obj_id],
        "deleted object appears when is_deleted_included=true",
    )
    response = call("PATCH", f"/api/obj/{obj_id}", {"is_deleted": False}, query)
    check(response["code"] == 0, f"object restore succeeds: {response}")
    response = call("POST", f"/api/obj/{obj_id}/version", {"data": data[5]}, query)
    check(response["code"] == 0, f"version write works again after restore: {response}")

    # ------------------------------------- only-version limit, permanent removal
    response = call(
        "POST", "/api/obj", {"type_id": type_id, "data": data[0]}, query
    )
    obj_single = response["data"]["obj"]["obj_id"]
    version_single = response["data"]["version"]["version_id"]
    response = call(
        "DELETE", f"/api/obj/{obj_single}/version/{version_single}", query=query
    )
    check(
        response["code"] < 0,
        f"deleting the only remaining version is refused: {response}",
    )
    response = call(
        "DELETE", f"/api/obj/{obj_single}", query={**query, "permanent": "true"}
    )
    check(response["code"] == 0, f"permanent removal succeeds: {response}")
    check(
        response["data"]["version_count_deleted"] == 1,
        "permanent removal deleted the version together with the metadata",
    )
    response = call("GET", f"/api/obj/{obj_single}", query=query)
    check(response["code"] < 0, "permanently removed object is not found any more")

    response = call("DELETE", f"/api/obj/{obj_id}", query={**query, "permanent": "true"})
    check(response["code"] == 0, f"cleanup removal of the graph object succeeds: {response}")


# ------------------------------------------------------------- flow: timeline


def test_timeline_flow(call, user_id):
    step("backend: timeline model, versions along the timeline")
    query = {"model": "timeline"}
    type_id = type_id_make()
    data = [{"note": f"state {index}"} for index in range(6)]

    # five time points, one minute apart: t[i] = time_base + i minutes
    time_base = int(time.time() * 1000)
    t = [time_base + index * MINUTE_MS for index in range(5)]

    # ---------------------------------- obj create + version chain t0, t1, t3
    response = call(
        "POST", "/api/obj",
        {"type_id": type_id, "data": data[0], "time_stamp": t[0],
         "time_zone": TIMEZONE_TEST},
        query,
    )
    check(response["code"] == 0, f"timeline object creation succeeds: {response}")
    obj_id = response["data"]["obj"]["obj_id"]
    check(
        response["data"]["version"]["time_stamp"] == t[0]
        and response["data"]["version"]["parent_list"] == [],
        "first version sits at the requested time stamp, with no parent",
    )
    for index in (1, 3):
        response = call(
            "POST", f"/api/obj/{obj_id}/version",
            {"data": data[index], "time_stamp": t[index],
             "change_log": f"state {index}", "time_zone": TIMEZONE_TEST},
            query,
        )
        check(response["code"] == 0, f"version at t{index} creation succeeds: {response}")
    check(
        response["data"]["version"]["parent_list"] == [{
            "parent_id": str(t[1]),
            "parent_type": "base",
            "change_log": "state 3",
            "user_id": user_id,
        }],
        "automatic parent of the t3 version is the previous version t1: "
        f"{response['data']['version']['parent_list']}",
    )

    # a version inserted in the middle gets the version before it as parent
    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[2], "time_stamp": t[2], "alias": "mid insert",
         "time_zone": TIMEZONE_TEST},
        query,
    )
    check(response["code"] == 0, f"mid-timeline insert at t2 succeeds: {response}")
    check(
        response["data"]["version"]["parent_list"][0]["parent_id"] == str(t[1]),
        "automatic parent of the inserted t2 version is t1, not the latest",
    )
    check(
        response["data"]["version"]["alias"] == "mid insert",
        "alias given at version creation is stored",
    )
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t[2]}", {"alias": "mid, renamed"}, query
    )
    check(response["code"] == 0, f"alias edit succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version/{t[2]}", query=query)
    check(
        response["data"]["version"]["alias"] == "mid, renamed",
        "edited alias is stored",
    )

    response = call("GET", f"/api/obj/{obj_id}/head", query=query)
    check(
        response["data"]["version"]["time_stamp"] == t[3],
        "HEAD is the latest version",
    )

    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[5], "time_stamp": t[2]}, query,
    )
    check(
        response["code"] < 0,
        f"a second version at an occupied time stamp is refused: {response}",
    )

    # ---------------- explicit parent list at creation: null or overridden
    t5 = time_base + 5 * MINUTE_MS
    t6 = time_base + 6 * MINUTE_MS
    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[4], "time_stamp": t5, "parent_list": []}, query,
    )
    check(
        response["code"] == 0
        and response["data"]["version"]["parent_list"] == [],
        f"creation with empty parent list makes a version with no parent: {response}",
    )
    response = call(
        "POST", f"/api/obj/{obj_id}/version",
        {"data": data[4], "time_stamp": t6,
         "parent_list": [{"parent_id": str(t[0]), "parent_type": "base"}]},
        query,
    )
    check(
        response["code"] == 0
        and response["data"]["version"]["parent_list"][0]["parent_id"] == str(t[0]),
        f"explicit parent entry overrides the automatic previous version: {response}",
    )
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t5}",
        {"parent_list": [{"parent_id": str(t[3]), "parent_type": "base"}]}, query,
    )
    check(response["code"] == 0, f"the parentless version gains a parent by edit: {response}")
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t5}", {"parent_list": []}, query
    )
    check(response["code"] == 0, f"parents set back to null: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version/{t5}", query=query)
    check(
        response["data"]["version"]["parent_list"] == [],
        "the version has no parent again",
    )
    # restore the timeline of the following checks
    for stamp in (t6, t5):
        response = call("DELETE", f"/api/obj/{obj_id}/version/{stamp}", query=query)
        check(response["code"] == 0, f"cleanup delete at {stamp} succeeds: {response}")

    # ------------------------------------------------------------ range query
    response = call(
        "GET", f"/api/obj/{obj_id}/version",
        query={**query, "time_start": t[1], "time_end": t[2]},
    )
    check(response["code"] == 0, f"range query succeeds: {response}")
    stamp_list = [version["time_stamp"] for version in response["data"]["versions"]]
    check(
        stamp_list == [t[1], t[2]],
        f"range [t1, t2] returns the versions in time order: {stamp_list}",
    )

    # ----------------------------------------------- history edit: move + data
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t[1]}", {"time_stamp": t[4]}, query
    )
    check(response["code"] == 0, f"version move t1 -> t4 succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version/{t[1]}", query=query)
    check(response["code"] < 0, "old time point of the moved version is empty")
    response = call("GET", f"/api/obj/{obj_id}/head", query=query)
    check(
        response["data"]["version"]["time_stamp"] == t[4]
        and response["data"]["version"]["data"] == data[1],
        "moved version is now the latest, keeping its data",
    )
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t[4]}", {"time_stamp": t[3]}, query
    )
    check(
        response["code"] < 0,
        f"moving onto an occupied time stamp is refused: {response}",
    )

    data_4_new = {"note": "state 1 edited"}
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t[4]}", {"data": data_4_new}, query
    )
    check(response["code"] == 0, f"version data edit succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version/{t[4]}", query=query)
    check(response["data"]["version"]["data"] == data_4_new, "edited data is stored")

    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t[4]}",
        {"parent_list": [
            {"parent_id": str(t[3]), "parent_type": "base", "change_log": "re-recorded"},
        ]},
        query,
    )
    check(response["code"] == 0, f"parent record edit succeeds: {response}")
    response = call(
        "PATCH", f"/api/obj/{obj_id}/version/{t[4]}",
        {"parent_list": [
            {"parent_id": str(t[2]), "parent_type": "base"},
            {"parent_id": str(t[3]), "parent_type": "base"},
        ]},
        query,
    )
    check(
        response["code"] < 0,
        f"a timeline version accepts at most one parent entry: {response}",
    )

    response = call("PATCH", f"/api/obj/{obj_id}", {"head_version_id": "x"}, query)
    check(
        response["code"] < 0,
        f"timeline model refuses an explicit HEAD move: {response}",
    )

    # -------------------------------------------- delete, limits, permanent
    response = call("DELETE", f"/api/obj/{obj_id}/version/{t[0]}", query=query)
    check(response["code"] == 0, f"version at t0 deletion succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_id}/version", query=query)
    check(len(response["data"]["versions"]) == 3, "3 versions left after the delete")

    response = call("POST", "/api/obj", {"type_id": type_id, "data": data[0]}, query)
    obj_single = response["data"]["obj"]["obj_id"]
    time_stamp_single = response["data"]["version"]["time_stamp"]
    response = call(
        "DELETE", f"/api/obj/{obj_single}/version/{time_stamp_single}", query=query
    )
    check(
        response["code"] < 0,
        f"deleting the only remaining version is refused: {response}",
    )

    # ------------------------- delete with parent relink (backup chain use)
    # chain a <- b <- c by automatic parents; deleting the middle with
    # is_parent_relinked=true reconnects c to a, deleting the (parentless)
    # start disconnects c, both in the delete's own transaction
    ts_a = time_stamp_single
    ts_b = ts_a + MINUTE_MS
    ts_c = ts_a + 2 * MINUTE_MS
    response = call(
        "POST", f"/api/obj/{obj_single}/version",
        {"data": data[1], "time_stamp": ts_b}, query,
    )
    check(response["code"] == 0, f"chain version b creation succeeds: {response}")
    response = call(
        "POST", f"/api/obj/{obj_single}/version",
        {"data": data[2], "time_stamp": ts_c, "change_log": "from b"}, query,
    )
    check(response["code"] == 0, f"chain version c creation succeeds: {response}")
    response = call(
        "DELETE", f"/api/obj/{obj_single}/version/{ts_b}",
        query={**query, "is_parent_relinked": "true"},
    )
    check(
        response["code"] == 0 and response["data"]["child_count_relinked"] == 1,
        f"deleting the middle of the chain relinked its child: {response}",
    )
    response = call("GET", f"/api/obj/{obj_single}/version/{ts_c}", query=query)
    check(
        response["data"]["version"]["parent_list"][0]["parent_id"] == str(ts_a)
        and response["data"]["version"]["parent_list"][0]["change_log"] == "from b",
        "the child now points at the deleted version's parent, keeping its "
        f"own entry fields: {response['data']['version']['parent_list']}",
    )
    response = call(
        "DELETE", f"/api/obj/{obj_single}/version/{ts_a}",
        query={**query, "is_parent_relinked": "true"},
    )
    check(response["code"] == 0, f"deleting the chain start succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_single}/version/{ts_c}", query=query)
    check(
        response["data"]["version"]["parent_list"] == [],
        "the deleted version had no parent, so the child has none now",
    )

    response = call(
        "DELETE", f"/api/obj/{obj_single}", query={**query, "permanent": "true"}
    )
    check(response["code"] == 0, f"permanent removal succeeds: {response}")

    response = call("DELETE", f"/api/obj/{obj_id}", query={**query, "permanent": "true"})
    check(
        response["code"] == 0
        and response["data"]["version_count_deleted"] == 3,
        f"permanent removal deleted the 3 remaining versions: {response}",
    )
    response = call("GET", f"/api/obj/{obj_id}", query=query)
    check(response["code"] < 0, "permanently removed object is not found any more")


# ------------------------------------------------------- flow: relationships


def test_rel_flow(call, user_id):
    """relationships between objects: automatic versioning of both sides,
    rel-head rows following the host HEAD, historical logging in version
    items, guest version pinning."""
    step("backend: relationships between objects")
    query_dag = {"model": "dag"}
    query_timeline = {"model": "timeline"}
    rel_type = type_id_make()

    # host: a dag object; guest: a timeline object with an explicit t0
    t0 = int(time.time() * 1000) - 10 * MINUTE_MS
    response = call(
        "POST", "/api/obj", {"type_id": type_id_make(), "data": {"note": "host"}},
        query_dag,
    )
    check(response["code"] == 0, f"host object creation succeeds: {response}")
    obj_host = response["data"]["obj"]["obj_id"]
    v_host_1 = response["data"]["version"]["version_id"]
    response = call(
        "POST", "/api/obj",
        {"type_id": type_id_make(), "data": {"note": "guest"}, "time_stamp": t0},
        query_timeline,
    )
    check(response["code"] == 0, f"guest object creation succeeds: {response}")
    obj_guest = response["data"]["obj"]["obj_id"]

    # -------------------------------------------------------------- rel create
    response = call(
        "POST", f"/api/obj/{obj_host}/rel",
        {"type_id": rel_type, "guest_model": "timeline", "guest_obj_id": obj_guest,
         "params": {"weight": 1}, "change_log": "link host to guest"},
        query_dag,
    )
    check(response["code"] == 0, f"relationship creation succeeds: {response}")
    rel_1 = response["data"]["rel"]["rel_id"]
    v_host_2 = response["data"]["host_version_id"]
    guest_stamp_2 = int(response["data"]["guest_version_id_new"])
    check(
        response["data"]["rel"]["guest_version_id"] == "HEAD",
        "guest version reference defaults to the floating HEAD",
    )

    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        [row["rel_id"] for row in response["data"]["rels"]] == [rel_1],
        f"host-side query finds the relationship: {response}",
    )
    response = call("GET", f"/api/obj/{obj_guest}/rel-guest", query=query_timeline)
    check(
        [row["host_obj_id"] for row in response["data"]["rels"]] == [obj_host],
        f"guest-side (reverse) query finds the host: {response}",
    )
    response = call("GET", f"/api/obj/{obj_host}/rel-guest", query=query_dag)
    check(response["data"]["rels"] == [], "host object is guest of nothing")

    # both sides got an automatic new version logging the relationship
    response = call("GET", f"/api/obj/{obj_host}", query=query_dag)
    check(
        response["data"]["obj"]["head_version_id"] == v_host_2,
        "host HEAD moved to the automatic version",
    )
    response = call("GET", f"/api/obj/{obj_host}/head", query=query_dag)
    version_head = response["data"]["version"]
    check(
        [entry["rel_id"] for entry in version_head["rel_host_list"]] == [rel_1]
        and version_head["data"] == {"note": "host"},
        "host HEAD logs the relationship and keeps the data",
    )
    check(
        version_head["parent_list"][0]["parent_id"] == v_host_1
        and version_head["parent_list"][0]["change_log"] == "link host to guest",
        "automatic host version is a child of the old HEAD, with the change log",
    )
    response = call("GET", f"/api/obj/{obj_guest}/head", query=query_timeline)
    check(
        response["data"]["version"]["time_stamp"] == guest_stamp_2
        and [entry["rel_id"] for entry in response["data"]["version"]["rel_guest_list"]]
        == [rel_1],
        "guest HEAD is the automatic version logging the relationship",
    )
    response = call("GET", f"/api/obj/{obj_host}/version/{v_host_1}", query=query_dag)
    check(
        response["data"]["version"]["rel_host_list"] == [],
        "the pre-relationship host version still logs no relationship (history)",
    )

    # ------------------------------------------------------------- limitations
    response = call(
        "POST", f"/api/obj/{obj_host}/rel",
        {"type_id": rel_type, "guest_model": "dag", "guest_obj_id": obj_host},
        query_dag,
    )
    check(response["code"] < 0, f"self relationship is refused: {response}")
    response = call(
        "POST", f"/api/obj/{obj_host}/rel",
        {"type_id": rel_type, "guest_model": "xxx", "guest_obj_id": obj_guest},
        query_dag,
    )
    check(response["code"] < 0, f"unknown guest model is refused: {response}")

    # -------------------------------------------------------------- rel update
    response = call(
        "PATCH", f"/api/obj/{obj_host}/rel/{rel_1}",
        {"params": {"weight": 2}, "change_log": "reweight"},
        query_dag,
    )
    check(response["code"] == 0, f"relationship update succeeds: {response}")
    v_host_3 = response["data"]["host_version_id"]
    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        response["data"]["rels"][0]["params"] == {"weight": 2},
        "updated params are in the rel-head row",
    )
    response = call("GET", f"/api/obj/{obj_host}/version/{v_host_2}", query=query_dag)
    check(
        response["data"]["version"]["rel_host_list"][0]["params"] == {"weight": 1},
        "the version before the update still logs the old params (history)",
    )

    # --------------------------- in-place variant (no automatic new version)
    # the api caller chooses per side whether a relationship operation makes
    # an automatic new version; with is_..._version_new false the lists of
    # that side's current HEAD version are updated in place
    response = call("GET", f"/api/obj/{obj_guest}/head", query=query_timeline)
    guest_stamp_head = response["data"]["version"]["time_stamp"]

    response = call(
        "PATCH", f"/api/obj/{obj_host}/rel/{rel_1}",
        {"params": {"weight": 3},
         "is_host_version_new": False, "is_guest_version_new": False},
        query_dag,
    )
    check(response["code"] == 0, f"in-place relationship update succeeds: {response}")
    check(
        response["data"]["host_version_id"] == v_host_3
        and int(response["data"]["guest_version_id_new"]) == guest_stamp_head,
        "no new version was made on either side",
    )
    response = call("GET", f"/api/obj/{obj_host}", query=query_dag)
    check(
        response["data"]["obj"]["head_version_id"] == v_host_3,
        "host HEAD did not move",
    )
    response = call("GET", f"/api/obj/{obj_host}/version/{v_host_3}", query=query_dag)
    check(
        response["data"]["version"]["rel_host_list"][0]["params"] == {"weight": 3},
        "the host HEAD version was updated in place",
    )
    response = call(
        "GET", f"/api/obj/{obj_guest}/version/{guest_stamp_head}", query=query_timeline
    )
    check(
        response["data"]["version"]["rel_guest_list"][0]["params"] == {"weight": 3},
        "the guest HEAD version was updated in place",
    )
    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        response["data"]["rels"][0]["params"] == {"weight": 3},
        "the rel-head row carries the in-place update",
    )

    # in-place create and delete of a second relationship
    response = call(
        "POST", f"/api/obj/{obj_host}/rel",
        {"type_id": rel_type, "guest_model": "timeline", "guest_obj_id": obj_guest,
         "params": {"tag": "x"},
         "is_host_version_new": False, "is_guest_version_new": False},
        query_dag,
    )
    check(response["code"] == 0, f"in-place relationship creation succeeds: {response}")
    rel_inplace = response["data"]["rel"]["rel_id"]
    check(
        response["data"]["host_version_id"] == v_host_3,
        "in-place creation made no new host version",
    )
    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        sorted(row["rel_id"] for row in response["data"]["rels"])
        == sorted([rel_1, rel_inplace]),
        "in-place created relationship is current",
    )
    response = call(
        "DELETE", f"/api/obj/{obj_host}/rel/{rel_inplace}",
        query={**query_dag, "is_host_version_new": "false",
               "is_guest_version_new": "false"},
    )
    check(response["code"] == 0, f"in-place relationship deletion succeeds: {response}")
    check(
        response["data"]["host_version_id"] == v_host_3
        and int(response["data"]["guest_version_id_new"]) == guest_stamp_head,
        "in-place deletion made no new version on either side",
    )
    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        [row["rel_id"] for row in response["data"]["rels"]] == [rel_1],
        "in-place deleted relationship is not current any more",
    )
    response = call("GET", f"/api/obj/{obj_host}/version", query=query_dag)
    check(
        len(response["data"]["versions"]) == 3,
        "the in-place operations added no version to the host graph",
    )

    # mixed choice: host versioned, guest in place
    response = call(
        "PATCH", f"/api/obj/{obj_host}/rel/{rel_1}",
        {"params": {"weight": 2}, "change_log": "reweight back",
         "is_guest_version_new": False},
        query_dag,
    )
    check(
        response["code"] == 0,
        f"mixed update (host versioned, guest in place) succeeds: {response}",
    )
    v_host_3b = response["data"]["host_version_id"]
    check(
        v_host_3b != v_host_3
        and int(response["data"]["guest_version_id_new"]) == guest_stamp_head,
        "the host got a new version while the guest was updated in place",
    )

    # ------------------------------------------------- pinned guest version
    response = call(
        "POST", f"/api/obj/{obj_host}/rel",
        {"type_id": rel_type, "guest_model": "timeline", "guest_obj_id": obj_guest,
         "guest_version_id": t0, "params": {"weight": 9}},
        query_dag,
    )
    check(response["code"] == 0, f"pinned relationship creation succeeds: {response}")
    rel_2 = response["data"]["rel"]["rel_id"]
    v_host_4 = response["data"]["host_version_id"]
    check(
        response["data"]["rel"]["guest_version_id"] == str(t0),
        "explicit guest version is recorded",
    )
    response = call("DELETE", f"/api/obj/{obj_guest}/version/{t0}", query=query_timeline)
    check(
        response["code"] < 0,
        f"deleting a pinned guest version is refused: {response}",
    )
    response = call(
        "PATCH", f"/api/obj/{obj_guest}/version/{t0}",
        {"time_stamp": t0 - MINUTE_MS}, query_timeline,
    )
    check(
        response["code"] < 0,
        f"moving a pinned guest version is refused: {response}",
    )
    response = call(
        "DELETE", f"/api/obj/{obj_guest}", query={**query_timeline, "permanent": "true"}
    )
    check(
        response["code"] < 0,
        f"permanent removal with current relationships is refused: {response}",
    )

    # ------------------------------------ the rel-head table follows host HEAD
    response = call(
        "PATCH", f"/api/obj/{obj_host}", {"head_version_id": v_host_1}, query_dag
    )
    check(response["code"] == 0, f"host HEAD move to the pre-rel version succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        response["data"]["rels"] == [],
        "rel-head rows are gone while HEAD logs no relationship",
    )
    response = call("GET", f"/api/obj/{obj_guest}/rel-guest", query=query_timeline)
    check(
        response["data"]["rels"] == [],
        "the reverse query is empty too",
    )
    response = call(
        "PATCH", f"/api/obj/{obj_host}", {"head_version_id": v_host_4}, query_dag
    )
    check(response["code"] == 0, f"host HEAD move back succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        sorted(row["rel_id"] for row in response["data"]["rels"])
        == sorted([rel_1, rel_2]),
        "rel-head rows are restored from the HEAD's relationship list",
    )

    # -------------------------------------------------------------- rel delete
    response = call(
        "DELETE", f"/api/obj/{obj_host}/rel/{rel_2}",
        query={**query_dag, "change_log": "unpin"},
    )
    check(response["code"] == 0, f"pinned relationship deletion succeeds: {response}")
    response = call("GET", f"/api/obj/{obj_host}/rel-host", query=query_dag)
    check(
        [row["rel_id"] for row in response["data"]["rels"]] == [rel_1],
        "only the first relationship is current after the delete",
    )
    response = call("GET", f"/api/obj/{obj_host}/version/{v_host_4}", query=query_dag)
    check(
        sorted(entry["rel_id"] for entry in response["data"]["version"]["rel_host_list"])
        == sorted([rel_1, rel_2]),
        "the version before the delete still logs both relationships (history)",
    )
    response = call("DELETE", f"/api/obj/{obj_host}/rel/{rel_1}", query=query_dag)
    check(response["code"] == 0, f"relationship deletion succeeds: {response}")

    # without current relationships both objects can be permanently removed
    response = call(
        "DELETE", f"/api/obj/{obj_host}", query={**query_dag, "permanent": "true"}
    )
    check(response["code"] == 0, f"host permanent removal succeeds: {response}")
    response = call(
        "DELETE", f"/api/obj/{obj_guest}", query={**query_timeline, "permanent": "true"}
    )
    check(response["code"] == 0, f"guest permanent removal succeeds: {response}")


# ------------------------------------------------------------- flow: rollback


def test_permanent_removal_rollback(call, lambda_client, iam, names):
    """permanent removal must be atomic: when the version deletes of its
    transaction are denied, the object metadata must survive too. the lambda
    is switched to the denied role (whose policy never allows DeleteItem on
    the version tables) instead of rewriting the policy of the in-use role,
    which can take minutes to take effect in this aws account."""
    step("backend: permanent removal rolls back as one transaction")
    query = {"model": "timeline"}

    response = call("POST", "/api/obj", {"type_id": type_id_make(), "data": {"note": "a"}}, query)
    check(response["code"] == 0, f"rollback test object creation succeeds: {response}")
    obj_id = response["data"]["obj"]["obj_id"]
    response = call("POST", f"/api/obj/{obj_id}/version", {"data": {"note": "b"}}, query)
    check(response["code"] == 0, f"rollback test version creation succeeds: {response}")

    api_lambda_role_switch(lambda_client, iam, names, names["lambda_role_denied"])
    response = call("DELETE", f"/api/obj/{obj_id}", query={**query, "permanent": "true"})
    check(
        response["code"] < 0,
        f"permanent removal fails when version deletes are denied: {response}",
    )
    api_lambda_role_switch(lambda_client, iam, names, names["lambda_role"])

    response = call("GET", f"/api/obj/{obj_id}", query=query)
    check(
        response["code"] == 0,
        f"rolled-back removal left the object metadata: {response}",
    )
    response = call("GET", f"/api/obj/{obj_id}/version", query=query)
    check(
        len(response["data"]["versions"]) == 2,
        "rolled-back removal left both versions",
    )

    response = call("DELETE", f"/api/obj/{obj_id}", query={**query, "permanent": "true"})
    check(response["code"] == 0, f"permanent removal succeeds with the normal role: {response}")


def api_lambda_role_switch(lambda_client, iam, names, role_name):
    """point the api lambda at another execution role. both roles are
    persistent and long-established, so the switch takes effect as soon as
    the configuration update completes: the new execution environments get
    the new role's credentials."""
    role_arn = iam.get_role(RoleName=role_name)["Role"]["Arn"]
    lambda_client.update_function_configuration(
        FunctionName=names["lambda_function"], Role=role_arn
    )
    lambda_client.get_waiter("function_updated_v2").wait(
        FunctionName=names["lambda_function"]
    )


# ------------------------------------------------------------ cleanup helpers


def temp_resource_set_delete(dynamodb, lambda_client, names):
    """Try every delete even if one delete fails, so one failure does not
    prevent cleanup of the remaining resource objects. the two execution
    roles are intentionally NOT deleted: they are reused across runs (see
    test_backend); --clean removes them together with everything else."""
    operation_list = [
        (lambda_delete, lambda_client, names["lambda_function"]),
        (table_delete, dynamodb, names["table_obj_dag"]),
        (table_delete, dynamodb, names["table_version_dag"]),
        (table_delete, dynamodb, names["table_obj_timeline"]),
        (table_delete, dynamodb, names["table_version_timeline"]),
        (table_delete, dynamodb, names["table_rel_head"]),
    ]
    error_list = []
    for operation, client, resource_name in operation_list:
        try:
            operation(client, resource_name)
        except Exception as error:
            error_list.append(error)
            print(f"cleanup failed for {resource_name}: {error}")
    return error_list


def test_resources_clean(config):
    """Locate test resources by the configured prefix + '-temp-' marker and
    attempt to remove all of them. Only resource types created by the backend
    test are considered (lambda / roles / the five table kinds)."""
    prefix = config["name_prefix"]
    name_marker = f"{prefix}-temp-"
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")

    function_name_list = [
        function["FunctionName"]
        for page in lambda_client.get_paginator("list_functions").paginate()
        for function in page["Functions"]
        if function["FunctionName"].startswith(name_marker)
        and function["FunctionName"].endswith("-api")
    ]
    role_name_list = [
        role["RoleName"]
        for page in iam.get_paginator("list_roles").paginate()
        for role in page["Roles"]
        if role["RoleName"].startswith(name_marker)
        and role["RoleName"].endswith("-role")
    ]
    table_name_list = [
        table_name
        for page in dynamodb.get_paginator("list_tables").paginate()
        for table_name in page["TableNames"]
        if table_name.startswith(name_marker)
        and table_name.endswith(TABLE_SUFFIX_LIST)
    ]

    resource_count = (
        len(function_name_list) + len(role_name_list) + len(table_name_list)
    )
    step(f"clean test resources matching {name_marker}*")
    if resource_count == 0:
        print("  no matching test resources found")
        return

    print(f"  found {resource_count} resource(s)")
    error_list = []
    for operation, client, resource_name_list in [
        (lambda_delete, lambda_client, function_name_list),
        (lambda_role_delete, iam, role_name_list),
        (table_delete, dynamodb, table_name_list),
    ]:
        for resource_name in resource_name_list:
            try:
                operation(client, resource_name)
            except Exception as error:
                error_list.append(error)
                print(f"cleanup failed for {resource_name}: {error}")
    if error_list:
        raise error_list[0]
    print("  all matching test resources removed or scheduled for deletion")


def temp_resources_absent_check(dynamodb, lambda_client, names):
    """suspend the test if a resource instance with the name and type of a
    temp resource object to be created already exists. the two execution
    roles are not checked: they are expected to persist across runs (see
    test_backend)."""
    for table_name in (
        names["table_obj_dag"],
        names["table_version_dag"],
        names["table_obj_timeline"],
        names["table_version_timeline"],
        names["table_rel_head"],
    ):
        try:
            dynamodb.describe_table(TableName=table_name)
            raise SystemExit(f"test suspended: table already exists: {table_name}")
        except dynamodb.exceptions.ResourceNotFoundException:
            pass
    try:
        lambda_client.get_function(FunctionName=names["lambda_function"])
        raise SystemExit(
            f"test suspended: lambda already exists: {names['lambda_function']}"
        )
    except lambda_client.exceptions.ResourceNotFoundException:
        pass


# --------------------------------------------------------------------- helpers


def admin_claims_get(config, cognito):
    cognito_gen = cognito_gen_load()
    pool_id = cognito_gen["cognito"]["user_pool_id"]
    group_access = config["obj_service"]["cognito"]["group_access"]
    group_admin = config["obj_service"]["cognito"]["group_admin"]

    paginator = cognito.get_paginator("list_users")
    for page in paginator.paginate(UserPoolId=pool_id):
        for user in page["Users"]:
            username = user["Username"]
            groups = set()
            paginator_group = cognito.get_paginator("admin_list_groups_for_user")
            for page_group in paginator_group.paginate(
                UserPoolId=pool_id, Username=username
            ):
                groups.update(group["GroupName"] for group in page_group["Groups"])
            if group_access not in groups or group_admin not in groups:
                continue

            attrs = {item["Name"]: item["Value"] for item in user["Attributes"]}
            return {
                "sub": attrs["sub"],
                "cognito:username": username,
                "email": attrs.get("email"),
                "cognito:groups": sorted(groups),
            }
    raise SystemExit(
        f"no cognito user belongs to both {group_access!r} and {group_admin!r}"
    )


def lambda_api_call(lambda_client, function_name, claims, method, path, body=None, query=None):
    event = {
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": claims}},
        },
        "rawPath": path,
    }
    if body is not None:
        event["body"] = json.dumps(body)
    if query is not None:
        event["queryStringParameters"] = {key: str(value) for key, value in query.items()}

    response = lambda_client.invoke(
        FunctionName=function_name,
        InvocationType="RequestResponse",
        Payload=json.dumps(event).encode(),
    )
    payload = json.loads(response["Payload"].read())
    if response.get("FunctionError"):
        raise TestFail(f"lambda invocation failed: {payload}")
    return json.loads(payload["body"])


def type_id_make():
    """a fake type id: type ids are plain references to the tag/type service,
    not validated by this service."""
    return id_generate()


def args_parse():
    parser = argparse.ArgumentParser(description="test the obj service")
    parser.add_argument(
        "items",
        nargs="*",
        help=f"test items, defaults to: {', '.join(ITEM_LIST_DEFAULT)}."
        f" 'backend' is shorthand for all flow items ({', '.join(FLOW_ITEM_LIST)}),"
        " each selectable alone; they create temp resources from zero. 'api'"
        " needs the deployed architecture (ensure_architect.py)",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="remove resources left by previous backend test runs",
    )
    parser.add_argument(
        "--assume-prefix",
        help="with --clean, find residue under this prefix instead of local config",
    )
    args = parser.parse_args()
    if args.clean and args.items:
        parser.error("--clean cannot be combined with test items")
    if args.assume_prefix is not None and not args.clean:
        parser.error("--assume-prefix can only be used with --clean")
    item_invalid_list = [item for item in args.items if item not in ITEM_LIST]
    if item_invalid_list:
        parser.error(
            f"invalid test item: {item_invalid_list[0]!r}; "
            f"choose from {', '.join(ITEM_LIST)}"
        )
    return args


if __name__ == "__main__":
    try:
        test_run(args_parse())
    except TestFail as error:
        raise SystemExit(f"\ntest FAILED: {error}")
