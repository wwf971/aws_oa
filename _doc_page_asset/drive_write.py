# write into the drive of an account (@react-doc-apps/file-transfer/doc/README.md#writing-into-a-drive-from-outside-the-page),
# for the owner of the deployment, without the account's password:
#
#   python3 drive_write.py legacy --username NAME
#       the former web drive of the account (legacy/: its node table and asset
#       bucket) into its drive. every folder of its tree becomes a group holding
#       what the folder held, in its order; a file becomes an upload of a file, an
#       uploaded folder an upload of a folder kept as it is. run again, it skips
#       what it wrote before (each upload and group says which node it came from)
#   python3 drive_write.py upload --username NAME --dir DIR [--group NAME]
#       an upload prepared by script-page/upload-prepare.mjs of the package
#       (encrypted there, by its ciphers), into a group of that name (made when missing)
#   python3 drive_write.py share --username NAME --group NAME [--title TITLE]
#       a temporary page of a group (share-contract.md of the package), recorded in the drive
#   python3 drive_write.py clear --username NAME --page DIR [--yes]
#       everything the account keeps in the drive of that doc page removed FOR
#       GOOD: the public links of its canvases removed at the share service
#       (link-contract.md of the package), its uploads in parts given up, its partition
#       purged at the storage service (the rows and the bytes: every canvas,
#       upload, holder, card and group of it). it says what it found and asks
#       for the word `clear` first (--yes: asked by a script). the drive itself
#       stays: the next thing put on it makes the partition again
#
#   --page DIR   the doc page whose drive is written: its drive object, the partition
#                its type binds to the storage point, the space of that point (default:
#                the doc page of the deployment, made for the run by site_page.py and
#                removed after; its drive keeps the id kept in page-id.yaml of the package)
#
# how: the storage service and the share service are asked through their own
# lambda functions, with the identity of the account (its sub and its groups,
# read from the user pool), past the jwt authorizer: the services apply every
# rule of theirs as for a request of the page. this is for the owner of the
# deployment (the deploy user may invoke the functions), never for something a
# person can do in the page. the bytes travel as the page sends them: small ones
# inside the request, larger ones by the signed upload url of the service.

import argparse
import json
import mimetypes
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import boto3  # noqa: E402
import yaml  # noqa: E402

from aws_utils import config_load  # noqa: E402
from aws_utils.time_text_util import time_text_get  # noqa: E402
from config_gen import package_dir_get  # noqa: E402
from site_page import site_page_made  # noqa: E402

DIR_PROJECT = DIR_SELF.parent
BLOB_PART_SIZE_MAX = 32 * 1024 * 1024
KIND_GROUP_PATH = {"file": "entry", "folder": "entry", "blob": "blob", "group": "group", "cipher": "cipher", "share": "share"}
LEGACY_SYSTEM = "asset-service-legacy"
FOLDER_MARKER = "__@@FOLDER@@__"


class DriveWriteError(Exception):
    pass


def yaml_text(data):
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def zone_min_local():
    offset = datetime.now().astimezone().utcoffset()
    return int(offset.total_seconds() // 60) if offset else 0


def time_now_text():
    return time_text_get(int(time.time() * 1000), zone_min_local())


def gen_load(dir_sub):
    file = DIR_PROJECT / dir_sub / "config_gen.yaml"
    if not file.exists():
        raise DriveWriteError(f"{file} is not there: run the ensure script of {dir_sub} first")
    return yaml.safe_load(file.read_text()) or {}


# ---------------------------------------------------------------- the doc page


def page_read(dir_page):
    """the drive of a doc page: { ownerRef, ownerTypeId, partition, space }"""
    dir_meta = dir_page / ".doc-page"
    if not dir_meta.exists():
        raise DriveWriteError(f"{dir_page} is no doc page (run script-page/page-create.mjs of the package)")
    point_list = (yaml.safe_load((dir_meta / "asset-storage.yaml").read_text()) or {}).get("storagePointList", [])
    point = next((one for one in point_list if one.get("type") == "aws-utils.remote"), None)
    if not point:
        raise DriveWriteError("the doc page declares no storage point of aws-utils.remote")
    type_list = (yaml.safe_load((dir_meta / "type.yaml").read_text()) or {}).get("typeList", [])
    for dir_object in sorted((dir_meta / "object-frontend").iterdir()):
        meta_file = dir_object / "object.yaml"
        if not meta_file.exists():
            continue
        meta = yaml.safe_load(meta_file.read_text())
        dir_entry = dir_object / "item" / meta["entry"]
        head = yaml.safe_load((dir_entry / "item.yaml").read_text())["versionIdHead"]
        entry = yaml.safe_load((dir_entry / f"{head}.yaml").read_text()) or {}
        type_decl = next((one for one in type_list if one.get("id") == entry.get("type")), None)
        if not type_decl or "file-transfer.drive" not in (type_decl.get("extendList") or []):
            continue
        partition = next((one["id"] for one in type_decl.get("partitionList", []) if one.get("storagePoint") == point["id"]), None)
        if not partition:
            raise DriveWriteError(f"the type {type_decl['id']} binds no partition to the point {point['id']}")
        return {
            "ownerRef": f"frontend:{meta['id']}",
            "ownerTypeId": type_decl["id"],
            "partition": partition,
            "space": (point.get("config") or {}).get("space") or point["id"],
            "name": entry.get("name", ""),
        }
    raise DriveWriteError(f"{dir_page} has no drive (an object of a type extending file-transfer.drive)")


# ------------------------------------------------------------- aws, as the account


class Context:
    def __init__(self, username):
        aws = config_load(DIR_SELF)["aws"]
        kw = dict(region_name=aws["region_name"], aws_access_key_id=aws["access_key_id"], aws_secret_access_key=aws["secret_access_key"])
        self.lambda_client = boto3.client("lambda", **kw)
        self.s3 = boto3.client("s3", **kw)
        self.dynamodb = boto3.client("dynamodb", **kw)
        cognito = boto3.client("cognito-idp", **kw)
        gen_auth = gen_load("_0_auth_cognito")
        pool_id = gen_auth["cognito"]["user_pool_id"]
        try:
            user = cognito.admin_get_user(UserPoolId=pool_id, Username=username)
        except cognito.exceptions.UserNotFoundException:
            raise DriveWriteError(f"the user pool has no account {username}")
        sub = next(attr["Value"] for attr in user["UserAttributes"] if attr["Name"] == "sub")
        group_list = [group["GroupName"] for group in cognito.admin_list_groups_for_user(UserPoolId=pool_id, Username=username)["Groups"]]
        client_id = list((gen_auth["cognito"].get("app_client_ids") or {}).values())[0]
        now = int(time.time())
        # the claims of an access token of the account, signed in now, as api gateway hands them on
        self.claims = {
            "sub": sub, "username": username, "token_use": "access", "client_id": client_id,
            "cognito:groups": f"[{' '.join(group_list)}]", "auth_time": str(now), "iat": str(now), "exp": str(now + 3600),
        }
        self.username = username
        self.group_list = group_list
        self.storage_lambda = gen_load("_doc_page_storage")["doc_page_storage"]["lambda_function"]
        self.share_lambda = gen_load("_doc_page_asset")["share"]["lambda_function"]


def lambda_call(ctx, function_name, method, route, args=None):
    event = {"version": "2.0", "rawPath": route, "headers": {}, "requestContext": {"http": {"method": method, "path": route}, "authorizer": {"jwt": {"claims": ctx.claims}}}}
    if method == "GET":
        event["queryStringParameters"] = {key: str(value) for key, value in (args or {}).items() if value is not None}
    else:
        event["body"] = json.dumps(args or {})
    response = ctx.lambda_client.invoke(FunctionName=function_name, InvocationType="RequestResponse", Payload=json.dumps(event).encode())
    payload = json.loads(response["Payload"].read())
    if response.get("FunctionError"):
        raise DriveWriteError(f"{route}: the function failed: {payload}")
    answer = json.loads(payload["body"])
    if answer.get("code") != 0:
        raise DriveWriteError(f"{route}: {answer.get('code')} {answer.get('message', '')} {json.dumps(answer.get('data') or {})}")
    return answer.get("data") or {}


def bytes_put(url, header_map, data):
    request = urllib.request.Request(url, data=data, method="PUT", headers=header_map or {})
    with urllib.request.urlopen(request, timeout=600) as response:
        if response.status not in (200, 204):
            raise DriveWriteError(f"the upload was answered {response.status}")


# ----------------------------------------------------------------- the drive


class Drive:
    """the partition of a drive at the storage service, as the account"""

    def __init__(self, ctx, page):
        self.ctx = ctx
        self.page = page
        status = lambda_call(ctx, ctx.storage_lambda, "GET", "/status")
        self.inline_max = int(status["limit"]["dataInlineMax"])
        made = lambda_call(ctx, ctx.storage_lambda, "POST", "/partition/create", {
            "space": page["space"], "ownerRef": page["ownerRef"], "ownerTypeId": page["ownerTypeId"], "partition": page["partition"],
        })
        self.partition_id = made["partition"]["partitionId"]
        if made["partition"].get("isDeleted"):
            raise DriveWriteError("the partition of the drive is marked deleted at the storage service: restore it first")
        self.index_read()

    def call(self, route, args):
        return lambda_call(self.ctx, self.ctx.storage_lambda, "POST", route, {"space": self.page["space"], "partitionId": self.partition_id, "timeZone": f"{zone_min_local() // 60:+03d}", **args})

    def index_read(self):
        data = lambda_call(self.ctx, self.ctx.storage_lambda, "GET", "/partition/get", {"space": self.page["space"], "partitionId": self.partition_id})
        self.record_list = data.get("recordList") or []
        self.key_set = {record["key"] for record in self.record_list}

    def key_free(self, kind):
        index = 1
        while f"{kind}-{index}" in self.key_set:
            index += 1
        key = f"{kind}-{index}"
        self.key_set.add(key)
        return key

    def data_args(self, data, content_type):
        """how bytes travel: inside the request while small, else by an upload"""
        if len(data) <= self.inline_max:
            try:
                return {"text": data.decode("utf-8")} if b"\x00" not in data else {"dataBase64": base64_text(data)}
            except UnicodeDecodeError:
                return {"dataBase64": base64_text(data)}
        begun = self.call("/data/upload/begin", {"size": len(data), "contentType": content_type})
        bytes_put(begun["url"], begun.get("headerMap") or {}, data)
        return {"uploadId": begun["uploadId"]}

    def item_create(self, kind, data, name="", lang="", content_type="application/octet-stream", file_ext="bin", storage_preference=""):
        key = self.key_free(kind)
        record = {"key": key, "kind": kind}
        if name:
            record["name"] = name
        args = {
            "lang": lang, "contentType": content_type, "fileExt": file_ext, "groupPath": KIND_GROUP_PATH[kind],
            "owner": {"ref": self.page["ownerRef"]}, "record": record, "note": f"{kind} of the drive, written by drive_write.py",
            **self.data_args(data, content_type),
        }
        if storage_preference:
            args["storagePreference"] = storage_preference
        made = self.call("/item/create", args)
        self.record_list.append(made.get("record") or {**record, "itemId": made["item"]["itemId"]})
        return key

    def yaml_create(self, kind, name, data):
        return self.item_create(kind, yaml_text(data).encode("utf-8"), name=name, lang="yaml", content_type="text/yaml", file_ext="yaml")

    def blob_write(self, data, content_type, file_ext, label):
        """stored bytes as blobs of at most 32 MB: { size, blobList }"""
        blob_list = []
        offset = 0
        while True:
            part = data[offset:offset + BLOB_PART_SIZE_MAX]
            print(f"    {label}: {len(part)} bytes")
            key = self.item_create("blob", part, content_type=content_type, file_ext=file_ext)
            blob_list.append({"key": key, "size": len(part)})
            offset += len(part)
            if offset >= len(data):
                break
        return {"size": len(data), "blobList": blob_list}

    def head_data_list(self, kind_list):
        """the yaml data of the records of some kinds: [(record, data)]"""
        result = []
        record_list = [record for record in self.record_list if record.get("kind") in kind_list and record.get("itemId")]
        for start in range(0, len(record_list), 40):
            chunk = record_list[start:start + 40]
            answer = lambda_call(self.ctx, self.ctx.storage_lambda, "POST", "/item/get/list", {
                "space": self.page["space"], "partitionId": self.partition_id, "requestList": [{"itemId": record["itemId"], "versionId": "head"} for record in chunk],
            })
            for record, one in zip(chunk, answer["answerList"]):
                version = (one.get("data") or {}).get("version") or {}
                text = version.get("text")
                if text is None and version.get("dataUrl"):
                    with urllib.request.urlopen(version["dataUrl"], timeout=120) as response:
                        text = response.read().decode("utf-8")
                result.append((record, yaml.safe_load(text or "") or {}))
        return result

    def group_find(self, name):
        for record in self.record_list:
            if record.get("kind") == "group" and record.get("name") == name:
                return record["key"]
        return ""

    def group_member_add(self, group_key, member_key):
        record = next(one for one in self.record_list if one["key"] == group_key)
        answer = lambda_call(self.ctx, self.ctx.storage_lambda, "POST", "/item/get/list", {
            "space": self.page["space"], "partitionId": self.partition_id, "requestList": [{"itemId": record["itemId"], "versionId": "head"}],
        })["answerList"][0]["data"]
        data = yaml.safe_load(answer["version"].get("text") or "") or {}
        member_list = list(data.get("memberList") or [])
        if member_key in member_list:
            return
        data["memberList"] = member_list + [member_key]
        self.call("/item/update", {"itemId": record["itemId"], "hashBase": answer["version"]["hash"], "text": yaml_text(data)})


def base64_text(data):
    import base64
    return base64.b64encode(data).decode("ascii")


# ----------------------------------------------------------- the old web drive


def legacy_iso_to_text(text):
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return time_text_get(int(moment.timestamp() * 1000), 0)


def legacy_run(ctx, drive):
    legacy_dir = DIR_SELF / "legacy"
    gen = yaml.safe_load((legacy_dir / "config_gen.yaml").read_text())["asset_service"]
    table_user = gen_load("_0_auth_cognito")["user_table"]["table_name"]
    found = ctx.dynamodb.query(
        TableName=table_user, IndexName="gsi_auth_id", KeyConditionExpression="auth_id = :a",
        ExpressionAttributeValues={":a": {"S": f"cognito#{ctx.claims['sub']}"}},
    )["Items"]
    if not found:
        raise DriveWriteError(f"the user table has no user for {ctx.username}")
    user_id = found[0]["user_id"]["S"]
    node_list = []
    args = {"TableName": gen["table_asset_node"], "KeyConditionExpression": "user_id = :u", "ExpressionAttributeValues": {":u": {"S": user_id}}}
    while True:
        page = ctx.dynamodb.query(**args)
        node_list += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    text = lambda item, key: item.get(key, {}).get("S", "")
    nodes = [{
        "nodeId": text(item, "node_id"), "name": text(item, "name"), "parentId": text(item, "parent_id"), "lexorank": text(item, "lexorank"),
        "assetId": text(item, "asset_id"), "assetType": text(item, "asset_type"), "fileName": text(item, "file_name"),
        "contentType": text(item, "content_type"), "state": text(item, "upload_state"), "createdAt": text(item, "created_at"),
    } for item in node_list]
    print(f"the old drive of {ctx.username}: {len(nodes)} nodes")
    # what earlier runs wrote, by the node it came from
    done_by_node = {}
    for record, data in drive.head_data_list(["file", "folder", "group"]):
        origin = data.get("migratedFrom") or {}
        if origin.get("system") == LEGACY_SYSTEM and origin.get("nodeId"):
            done_by_node[origin["nodeId"]] = record["key"]
    bucket = gen["bucket_asset"]
    children_of = {}
    for node in nodes:
        children_of.setdefault(node["parentId"], []).append(node)
    for child_list in children_of.values():
        child_list.sort(key=lambda node: node["lexorank"])

    def object_list(prefix):
        result = []
        for page in ctx.s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            result += page.get("Contents", [])
        return result

    def object_read(key):
        return ctx.s3.get_object(Bucket=bucket, Key=key)["Body"].read()

    def asset_write(node):
        origin = {"system": LEGACY_SYSTEM, "nodeId": node["nodeId"], "assetId": node["assetId"]}
        time_uploaded = legacy_iso_to_text(node["createdAt"]) or time_now_text()
        if node["assetType"] == "file":
            data = object_read(f"{node['assetId']}/{node['fileName']}")
            content_type = node["contentType"] or mimetypes.guess_type(node["fileName"])[0] or "application/octet-stream"
            ext = Path(node["fileName"]).suffix.lstrip(".").lower() or "bin"
            stored = drive.blob_write(data, content_type, ext, node["fileName"])
            descriptor = {"fileName": node["fileName"], "contentType": content_type, "size": len(data), "timeUploaded": time_uploaded, "stored": stored, "migratedFrom": origin}
            return drive.yaml_create("file", node["name"] or node["fileName"], descriptor)
        # a folder asset: kept as it is, a blob per file; an empty folder is an entry of its own
        prefix = f"{node['assetId']}/"
        entry_list = []
        size_total = 0
        for obj in sorted(object_list(prefix), key=lambda one: one["Key"]):
            path = obj["Key"][len(prefix):]
            if path.endswith(FOLDER_MARKER):
                entry_list.append({"path": path[: -len(FOLDER_MARKER)].rstrip("/"), "isDir": True})
                continue
            data = object_read(obj["Key"])
            content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
            stored = drive.blob_write(data, content_type, Path(path).suffix.lstrip(".").lower() or "bin", path)
            entry_list.append({"path": path, "size": len(data), "contentType": content_type, "stored": stored})
            size_total += len(data)
        descriptor = {
            "folderName": node["name"], "mode": "raw", "size": size_total, "entryCount": len(entry_list),
            "timeUploaded": time_uploaded, "entryList": entry_list, "migratedFrom": origin,
        }
        return drive.yaml_create("folder", node["name"], descriptor)

    def node_write(node):
        if node["nodeId"] in done_by_node:
            print(f"  {node['name']}: written before, as {done_by_node[node['nodeId']]}")
            return done_by_node[node["nodeId"]]
        if node["assetId"]:
            if node["state"] != "ready":
                print(f"  {node['name']}: never finished uploading, left out")
                return ""
            print(f"  {node['name']} ({node['assetType']})")
            key = asset_write(node)
        else:
            member_list = [key for key in (node_write(child) for child in children_of.get(node["nodeId"], [])) if key]
            print(f"  {node['name']} (folder -> group of {len(member_list)})")
            key = drive.yaml_create("group", node["name"], {"memberList": member_list, "migratedFrom": {"system": LEGACY_SYSTEM, "nodeId": node["nodeId"]}})
        done_by_node[node["nodeId"]] = key
        return key

    # the top of the tree: its folders become groups at the top of the drive, its assets uploads in no group
    for node in children_of.get("", []):
        node_write(node)
    print(f"done: {len(done_by_node)} nodes are in the drive")


# ------------------------------------------------------------ a prepared upload


def upload_run(ctx, drive, dir_upload, group_name):
    plan = json.loads((dir_upload / "upload.json").read_text())
    key_by_placeholder = {}
    for blob in plan["blobList"]:
        data = (dir_upload / blob["file"]).read_bytes()
        key_by_placeholder[blob["placeholder"]] = drive.item_create("blob", data, content_type=blob["contentType"], file_ext=blob["fileExt"], storage_preference=blob.get("storagePreference", ""))
        print(f"  blob {blob['placeholder']} -> {key_by_placeholder[blob['placeholder']]} ({len(data)} bytes)")

    def placeholder_replace(value):
        if isinstance(value, dict):
            return {key: (key_by_placeholder.get(item, item) if key == "key" else placeholder_replace(item)) for key, item in value.items()}
        if isinstance(value, list):
            return [placeholder_replace(item) for item in value]
        return value

    descriptor = placeholder_replace(plan["descriptor"])
    key = drive.yaml_create(plan["kind"], plan["name"], descriptor)
    print(f"  {plan['kind']} {plan['name']} -> {key}")
    if group_name:
        group_key = drive.group_find(group_name) or drive.yaml_create("group", group_name, {"memberList": []})
        drive.group_member_add(group_key, key)
        print(f"  in the group {group_name} ({group_key})")
    return key


# ------------------------------------------------------------- a temporary page


def share_run(ctx, drive, group_name, title):
    group_key = drive.group_find(group_name)
    if not group_key:
        raise DriveWriteError(f"the drive has no group named {group_name}")
    data_by_key = {record["key"]: data for record, data in drive.head_data_list(["file", "folder", "group"])}
    name_by_key = {record["key"]: record.get("name", "") for record in drive.record_list}
    kind_by_key = {record["key"]: record.get("kind", "") for record in drive.record_list}
    size_by_key = {}
    # the closure of the group: its groups, its uploads
    group_list, entry_list, seen = [], [], set()

    def walk(key):
        if key in seen:
            return
        seen.add(key)
        data = data_by_key.get(key) or {}
        member_list = [member for member in data.get("memberList") or [] if kind_by_key.get(member) in ("file", "folder", "group")]
        group_list.append({"key": key, "name": name_by_key.get(key, key), "description": data.get("description", ""), "memberList": member_list})
        for member in member_list:
            if kind_by_key[member] == "group":
                walk(member)
            elif member not in [one["key"] for one in entry_list]:
                descriptor = {k: v for k, v in (data_by_key.get(member) or {}).items() if k != "migratedFrom"}
                entry_list.append({"key": member, "kind": kind_by_key[member], "name": name_by_key.get(member, member), "descriptor": descriptor})

    walk(group_key)
    blob_key_list, cipher_id_list = [], []
    for entry in entry_list:
        descriptor = entry["descriptor"]
        stored_list = [one.get("stored") or {} for one in descriptor.get("entryList") or []] if descriptor.get("mode") == "raw" else [descriptor.get("stored") or {}]
        for stored in stored_list:
            for blob in stored.get("blobList") or []:
                blob_key_list.append(blob["key"])
                size_by_key[blob["key"]] = blob["size"]
        cipher = descriptor.get("cipher") or {}
        if cipher.get("id") and cipher["id"] not in cipher_id_list:
            cipher_id_list.append(cipher["id"])
    cipher_list = []
    for cipher_id in cipher_id_list:
        file = package_dir_get(config_load(DIR_SELF)) / "comp-mdx" / "cipher" / "source" / f"{cipher_id}.js"
        if not file.exists():
            raise DriveWriteError(f"no source of the cipher {cipher_id} in the package")
        source = file.read_text()
        exported = source[source.find("export const cipher = {"):]
        name_found = re.search(r"\bname: '([^']+)'", exported)
        cipher_list.append({"id": cipher_id, "name": name_found.group(1) if name_found else cipher_id, "path": f"cipher/{cipher_id}.js", "bytes": file.read_bytes()})
    manifest = {
        "version": 1, "title": title, "timeCreated": time_now_text(), "rootList": [group_key], "groupList": group_list, "entryList": entry_list,
        "dataList": [{"key": key, "path": f"data/{key}", "size": size_by_key[key]} for key in blob_key_list],
        "cipherList": [{"id": one["id"], "name": one["name"], "path": one["path"]} for one in cipher_list],
    }
    manifest_bytes = json.dumps(manifest, indent=1, ensure_ascii=False).encode("utf-8")
    file_list = [{"path": "share.json", "size": len(manifest_bytes)}]
    file_list += [{"path": one["path"], "size": len(one["bytes"])} for one in cipher_list]
    file_list += [{"path": f"data/{key}", "size": size_by_key[key]} for key in blob_key_list]
    created = lambda_call(ctx, ctx.share_lambda, "POST", "/share/create", {"title": title, "fileList": file_list, "timeZone": f"{zone_min_local() // 60:+03d}"})
    share_id = created["share"]["shareId"]
    upload_by_path = {one["path"]: one for one in created["uploadList"]}
    item_id_by_key = {record["key"]: record.get("itemId") for record in drive.record_list}

    def blob_bytes(key):
        answer = lambda_call(ctx, ctx.storage_lambda, "POST", "/item/get/list", {
            "space": drive.page["space"], "partitionId": drive.partition_id, "requestList": [{"itemId": item_id_by_key[key], "versionId": "head"}],
        })["answerList"][0]["data"]["version"]
        if version_has := answer.get("dataUrl"):
            with urllib.request.urlopen(version_has, timeout=600) as response:
                return response.read()
        if answer.get("dataBase64") is not None:
            import base64
            return base64.b64decode(answer["dataBase64"])
        return (answer.get("text") or "").encode("utf-8")

    for one in file_list:
        upload = upload_by_path[one["path"]]
        if one["path"] == "share.json":
            data = manifest_bytes
        elif one["path"].startswith("cipher/"):
            data = next(cipher["bytes"] for cipher in cipher_list if cipher["path"] == one["path"])
        else:
            data = blob_bytes(one["path"][len("data/"):])
        bytes_put(upload["url"], upload.get("headerMap") or {}, data)
        print(f"  sent {one['path']} ({len(data)} bytes)")
    published = lambda_call(ctx, ctx.share_lambda, "POST", "/share/publish", {"shareId": share_id, "timeZone": f"{zone_min_local() // 60:+03d}"})["share"]
    record = {
        "shareId": published["shareId"], "title": published["title"], "url": published.get("url") or "", "state": published["state"],
        "distributionId": published.get("distributionId") or "", "groupKeyList": [group_key], "fileCount": published.get("fileCount", 0),
        "size": published.get("size", 0), "timeCreated": published.get("timeCreated") or "",
    }
    drive.yaml_create("share", title, record)
    print(f"published: {published['state']}, recorded in the drive; the console of the page shows its link once deployed")
    return published


# ------------------------------------------------------------------- clearing


def call_or_none(ctx, function_name, method, route, args=None):
    """a call whose refusal is told, not raised: -> (data, None) | (None, why)"""
    try:
        return lambda_call(ctx, function_name, method, route, args), None
    except DriveWriteError as error:
        return None, str(error)


def clear_run(ctx, page, is_confirmed):
    """everything the account keeps in the drive of the page, removed for good"""
    listed, why = call_or_none(ctx, ctx.storage_lambda, "GET", "/partition/list", {"space": page["space"]})
    partition_list = [
        one for one in ((listed or {}).get("partitionList") or [])
        if one.get("ownerRef") == page["ownerRef"] and one.get("partition") == page["partition"]
    ]
    if why:
        print(f"  the space {page['space']} of the account: {why}")
    link_data, link_why = call_or_none(ctx, ctx.share_lambda, "GET", "/link/list", {"space": page["space"], "ownerRef": page["ownerRef"], "partition": page["partition"]})
    link_list = (link_data or {}).get("linkList") or []
    print(f"  partitions of the drive at the storage service: {len(partition_list)}" + "".join(
        f"\n    {one['partitionId']}  revision {one.get('revision')}  {one.get('itemCount', '?')} items  {one.get('size', '?')} bytes{'  (marked deleted)' if one.get('isDeleted') else ''}" for one in partition_list))
    print(f"  public links of its canvases: {len(link_list)}" + (f" (not asked: {link_why})" if link_why else ""))
    if not partition_list and not link_list:
        print("  nothing to clear")
        return
    if not is_confirmed:
        word = input("  this cannot be taken back. type `clear` to remove them for good: ").strip()
        if word != "clear":
            raise DriveWriteError("not confirmed: nothing was removed")
    for link in link_list:
        lambda_call(ctx, ctx.share_lambda, "POST", "/link/remove", {"linkId": link["linkId"]})
        print(f"  removed the link {link['linkId']} ({link.get('state')}, canvas {link.get('canvas')})")
    for partition in partition_list:
        partition_id = partition["partitionId"]
        if not partition.get("isDeleted"):
            uploads, upload_why = call_or_none(ctx, ctx.storage_lambda, "GET", "/data/upload/parted/list", {"space": page["space"], "partitionId": partition_id})
            for upload in (uploads or {}).get("uploadList") or []:
                lambda_call(ctx, ctx.storage_lambda, "POST", "/data/upload/parted/abort", {"space": page["space"], "partitionId": partition_id, "uploadId": upload["uploadId"]})
                print(f"  gave up the upload in parts {upload['uploadId']}")
            if upload_why and "-3" not in upload_why:
                print(f"  its uploads in parts were not listed: {upload_why}")
        # much data is more than one request removes: asked again until the partition is gone
        for round_index in range(200):
            answer = lambda_call(ctx, ctx.storage_lambda, "POST", "/partition/delete", {"space": page["space"], "partitionId": partition_id, "isPurged": True})
            if not answer.get("partition"):
                print(f"  purged the partition {partition_id}" + (f" (in {round_index + 1} requests)" if round_index else ""))
                break
        else:
            raise DriveWriteError(f"the partition {partition_id} is still being purged after 200 requests: run the command again")


def main():
    parser = argparse.ArgumentParser(description="write into the drive of an account, as the owner of the deployment")
    parser.add_argument("command", choices=["legacy", "upload", "share", "clear"])
    parser.add_argument("--yes", action="store_true", help="clear: do not ask for the word (a script asks)")
    parser.add_argument("--username", required=True)
    parser.add_argument("--page", help="a doc page folder (default: the doc page of the deployment, made for the run)")
    parser.add_argument("--dir", help="upload: the folder made by script-page/upload-prepare.mjs of the package")
    parser.add_argument("--group", default="", help="upload: the group to put it in; share: the group to publish")
    parser.add_argument("--title", default="", help="share: the title of the page")
    args = parser.parse_args()
    try:
        if args.page:
            page = page_read(Path(args.page).resolve())
        else:
            with site_page_made() as dir_page:
                page = page_read(dir_page)
        ctx = Context(args.username)
        print(f"the drive {page['name']} ({page['ownerRef']}), partition {page['partition']} of the space {page['space']}, as {args.username} ({' '.join(ctx.group_list)})")
        if args.command == "clear":
            # never the drive of the deployment by default: the page whose drive is cleared is named
            if not args.page:
                raise DriveWriteError("clear needs --page DIR: the doc page whose drive is cleared (script-page/transfer-page.mjs of the package makes the one of the product Transfer)")
            clear_run(ctx, page, args.yes)
            return
        drive = Drive(ctx, page)
        if args.command == "legacy":
            legacy_run(ctx, drive)
        elif args.command == "upload":
            if not args.dir:
                raise DriveWriteError("upload needs --dir")
            upload_run(ctx, drive, Path(args.dir).resolve(), args.group)
        else:
            if not args.group:
                raise DriveWriteError("share needs --group")
            share_run(ctx, drive, args.group, args.title or args.group)
    except DriveWriteError as error:
        print(f"refused: {error}")
        sys.exit(1)


if __name__ == "__main__":
    main()
