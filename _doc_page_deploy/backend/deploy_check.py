# the check of a deployment: what its workspace needs, against what its
# environment provides
# (@react-doc/backend_remote/deploy/doc/remote-deploy-contract.md#the-check).
# plain values only: the models of the doc pages as the vault service answers
# them, the entries of the libraries as the code service answers them. no
# table, no peer, no platform.
#
#   a doc page needs            read from its model              found in the library of type
#   the packages it names       entry.packageList: [{ name }]    package
#   the types of its objects    objectFrontendList[].type        type
#
#   found     a library of the environment declares it
#   missing   the environment has a library of that type, and it does not
#   unknown   the environment has no library of that type: the builder decides
#
# and the portals a build of the workspace has, as far as it can be known
# without running anything: the documents of every doc page, and the portals
# the types of its frontend objects declare (portalList of a type, as a parse
# of the code service keeps it). a portal an object declares itself
# (portal.yaml in its folder) is not in a model, and so not here.

LIBRARY_TYPE_PACKAGE = "package"
LIBRARY_TYPE_TYPE = "type"
NEED_KIND_PACKAGE = "package"
NEED_KIND_TYPE = "type"
NEED_STATE_FOUND = "found"
NEED_STATE_MISSING = "missing"
NEED_STATE_UNKNOWN = "unknown"
PORTAL_KIND_DOC = "doc"
PORTAL_KIND_OBJECT = "object"
PORTAL_MODE_ALL = "all"
PORTAL_MODE_LISTED = "listed"
PORTAL_MODE_LIST = [PORTAL_MODE_ALL, PORTAL_MODE_LISTED]
PORTAL_MODE_LABEL_DICT = {PORTAL_MODE_ALL: "Every portal", PORTAL_MODE_LISTED: "Only the ones chosen"}


def portal_doc_id(alias):
    return f"docPage:{alias}/doc"


def portal_object_id(object_id, name):
    return f"frontend:{object_id}/{name}"


def need_list_build(mount_list, model_by_alias, library_by_type):
    """what the doc pages need, each with who needs it and whether the
    environment provides it. library_by_type: { libraryType: { libraryId,
    isFound, entryByName } } of the libraries the environment names."""
    need_by_key = {}

    def add(kind, name, alias):
        need = need_by_key.setdefault((kind, name), {"kind": kind, "name": name, "byList": []})
        if alias not in need["byList"]:
            need["byList"].append(alias)

    for mount in mount_list:
        model = model_by_alias.get(mount["alias"]) or {}
        for one in (model.get("entry") or {}).get("packageList") or []:
            if one.get("name"):
                add(NEED_KIND_PACKAGE, one["name"], mount["alias"])
        for one in model.get("objectFrontendList") or []:
            if one.get("type"):
                add(NEED_KIND_TYPE, one["type"], mount["alias"])
    need_list = []
    for (kind, name), need in sorted(need_by_key.items()):
        library = library_by_type.get(LIBRARY_TYPE_PACKAGE if kind == NEED_KIND_PACKAGE else LIBRARY_TYPE_TYPE)
        if library is None or not library.get("isFound"):
            need["state"] = NEED_STATE_UNKNOWN
        elif name in library["entryByName"]:
            need["state"] = NEED_STATE_FOUND
            need["libraryId"] = library["libraryId"]
        else:
            need["state"] = NEED_STATE_MISSING
            need["libraryId"] = library["libraryId"]
        need_list.append(need)
    return need_list


TYPE_DEPTH_MAX = 12


def type_portal_list(type_by_name, type_name):
    """the portals every object of a type provides: those the type declares,
    and those of the types it is below (extendList), the nearest declaration
    of an id first."""
    portal_by_id = {}
    name_list, seen_set = [type_name], set()
    for _depth in range(TYPE_DEPTH_MAX):
        name_next_list = []
        for name in name_list:
            data = (type_by_name.get(name) or {}).get("data") or {}
            if name in seen_set or not data:
                continue
            seen_set.add(name)
            for portal in data.get("portalList") or []:
                if portal.get("id") and portal["id"] not in portal_by_id:
                    portal_by_id[portal["id"]] = portal
            name_next_list += [one for one in data.get("extendList") or [] if isinstance(one, str)]
        if not name_next_list:
            break
        name_list = name_next_list
    return list(portal_by_id.values())


def portal_list_build(mount_list, model_by_alias, library_by_type):
    """the portals a build of the workspace has, as far as they are known."""
    type_library = library_by_type.get(LIBRARY_TYPE_TYPE)
    type_by_name = type_library["entryByName"] if type_library and type_library.get("isFound") else {}
    portal_list = []
    for mount in mount_list:
        portal_list.append({
            "portalId": portal_doc_id(mount["alias"]), "label": f"Documents of {mount.get('name') or mount['alias']}",
            "kind": PORTAL_KIND_DOC, "alias": mount["alias"], "objectId": "", "objectName": "", "typeId": "",
        })
    for mount in mount_list:
        model = model_by_alias.get(mount["alias"]) or {}
        for one in model.get("objectFrontendList") or []:
            for portal in type_portal_list(type_by_name, one.get("type") or ""):
                portal_list.append({
                    "portalId": portal_object_id(one["objectId"], portal["id"]),
                    "label": f"{portal.get('label') or portal['id']} of {one.get('name') or one['objectId']}",
                    "kind": PORTAL_KIND_OBJECT, "alias": mount["alias"], "objectId": one["objectId"],
                    "objectName": one.get("name") or "", "typeId": one.get("type") or "",
                })
    return portal_list


def portal_param_build(portal, portal_list):
    """the param of a build that says which portals it shows, from what the
    deployment says (portal: { mode, shownList, defaultId, isSwitcherOn }) and
    the portals that are known. mode "listed" hides every known portal that is
    not listed; one nobody knows of cannot be hidden by a list."""
    hidden_list = []
    if portal.get("mode") == PORTAL_MODE_LISTED:
        shown_set = set(portal.get("shownList") or [])
        hidden_list = [one["portalId"] for one in portal_list if one["portalId"] not in shown_set]
    return {
        "hiddenList": hidden_list,
        "defaultId": portal.get("defaultId") or "",
        "isSwitcherOn": portal.get("isSwitcherOn") is not False,
    }


def portal_shown_mark(portal_list, portal):
    """every known portal with whether a build shows it, and which one the address opens."""
    param = portal_param_build(portal, portal_list)
    hidden_set = set(param["hiddenList"])
    return [dict(one, isShown=one["portalId"] not in hidden_set, isDefault=one["portalId"] == param["defaultId"]) for one in portal_list]


def problem_list_build(workspace, mount_list, model_by_alias, library_list, need_list):
    """what stands in the way of a build, or will show in it: each with words."""
    problem_list = []
    if workspace is None:
        problem_list.append({"kind": "sourceGone", "message": "The workspace is no longer in its vault."})
        return problem_list
    if not mount_list:
        problem_list.append({"kind": "noMount", "message": "The workspace mounts no doc page: there is nothing to build."})
    for mount in mount_list:
        if mount.get("state") == "trashed":
            problem_list.append({"kind": "pageTrashed", "alias": mount["alias"], "message": f"The doc page {mount.get('name')} is in the trash."})
        model = model_by_alias.get(mount["alias"])
        if model is None:
            continue
        for one in model.get("problemList") or []:
            problem_list.append({"kind": "model", "alias": mount["alias"], "path": one.get("path") or "", "message": one.get("message") or ""})
    for library in library_list:
        if not library.get("isFound"):
            problem_list.append({
                "kind": "libraryGone",
                "message": f"The library {library.get('libraryName') or library['libraryId']} is no longer exposed by the code service: the builder decides what it would have provided.",
            })
        elif int(library.get("revisionLatest") or 0) > int(library.get("revision") or 0):
            problem_list.append({
                "kind": "libraryBehind",
                "message": f"The library {library.get('libraryName')} is at revision {library['revisionLatest']}; the environment takes revision {library['revision']}.",
            })
    for need in need_list:
        if need["state"] == NEED_STATE_MISSING:
            word = "package" if need["kind"] == NEED_KIND_PACKAGE else "type"
            problem_list.append({
                "kind": "needMissing",
                "message": f"The {word} {need['name']} (needed by {', '.join(need['byList'])}) is in no library of the environment.",
            })
    return problem_list


BLOCKING_KIND_LIST = ["sourceGone", "noMount", "pageTrashed", "versionNone", "versionGone"]


def is_buildable(problem_list):
    return not any(one["kind"] in BLOCKING_KIND_LIST for one in problem_list)
