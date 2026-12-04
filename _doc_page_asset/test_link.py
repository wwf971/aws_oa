# the link contract (doc/link-contract.md) exercised route by route, on this
# machine: the link service (backend/link_service.py) on in-memory stand-ins
# of its table and its scheduler (test_memory.py), and, as the storage service
# it asks, the REAL StorageService of /_doc_page_storage on its own in-memory
# table and bucket, reached through its peer door. so the scope of a link is
# read from the items a drive really keeps, and what a visitor writes is
# checked by the rules of both services. test.py local runs it.
#
#   env.call(method, path, args, user)     an owner's route (/link/..., GET /status)
#         user: "a", "b" (accounts in the group asset-service), "product" (one in the
#         group product-transfer alone), "nogroup", "disabled", "mfa", None (no token)
#   env.visit(method, path, args, token)   the visitor door (path below /v)
#   env.owner(method, path, args, user)    the storage service as an account, at its
#                                          peer door: what the page of the owner does
#   env.clock_move(sec)                    the clock of both services moved
#
# every answer of the link service goes through call() / visit(), which hold
# it against the one response format { code, message, data }.

import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import sys
import time
from pathlib import Path

import yaml

from aws_utils import TestFail, check, id_generate, id_ms48_generate, step

from test_flow import AUTH_TIME_MS, AUTH_TIME_SEC, ENVELOPE_COUNT, MINUTE_MS, envelope_problem_get

DIR_SELF = Path(__file__).resolve().parent
DIR_STORAGE = DIR_SELF.parent / "_doc_page_storage"

SPACE = "cloud"
OWNER_REF = "frontend:w6ownerdrive"
OWNER_TYPE_ID = "asset-site.drive"
PARTITION = "cloud"
LINK_PAGE_OWNER_REF = "frontend:w6linkpage00"
LINK_PAGE_URL = "https://dlinkpage.cloudfront.net/"
GROUP_ACCESS_LIST = ["asset-service", "product-transfer"]
LINK_COUNT_MAX_TEST = 5
INSTANCE_VISITOR = "visitor0instance"

USER_NAME_LIST = ["a", "b", "product", "nogroup", "disabled", "mfa"]
GROUP_BY_USER = {"product": "[product-transfer]", "nogroup": "[other]"}

STORAGE_LIMIT = {
    "dataInlineMax": 2000, "dataRowAutoMax": 1500, "dataSizeMax": 60000, "requestListMax": 100,
    "spaceCountMax": 3, "spaceSizeMax": 400000, "itemMetaSizeMax": 40000,
}
STORAGE_UPLOAD_PARTED = {"isEnabled": True, "partSizeMin": 1000, "partSizeDefault": 2000, "partSizeMax": 30000, "partCountMax": 40, "expireDay": 2}

# what a browser kept in a tunnel: ciphertext, handed on as it is kept
BYTES_SEALED = b"\xff\x00ciphertext of a tunnel"

LINK_KEY_LIST = [
    "linkId", "token", "url", "space", "ownerRef", "partition", "canvas", "permission", "state", "stateHistory",
    "timeExpire", "timeCreated", "timeChanged",
]


def storage_module_load():
    """the modules of the storage service: its backend on the path AFTER
    this sub-project's own (both have a lambda_function.py and a
    test_memory.py), its stand-ins loaded under a name of their own."""
    dir_backend = str(DIR_STORAGE / "backend")
    if dir_backend not in sys.path:
        sys.path.append(dir_backend)
    import storage_service

    spec = importlib.util.spec_from_file_location("storage_test_memory", str(DIR_STORAGE / "test_memory.py"))
    memory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(memory)
    return storage_service, memory


class LinkEnvLocal:
    def __init__(self, is_scheduled=True):
        from link_service import LinkService
        from share_service import ShareService
        from test_memory import MemoryBucket, MemoryCloudFront, MemoryLinkDb, MemoryScheduler, MemoryStoragePeer

        storage_service, storage_memory = storage_module_load()
        self.clock_offset_ms = 0
        time_ms_get = lambda: int(time.time() * 1000) + self.clock_offset_ms  # noqa: E731
        self.claims_by_user = {
            name: {
                "sub": f"sub-{name}", "username": f"test-{name}", "token_use": "access", "auth_time": str(AUTH_TIME_SEC),
                "cognito:groups": GROUP_BY_USER.get(name, "[asset-service other]"),
            }
            for name in USER_NAME_LIST
        }
        self.user_by_sub = user_by_sub = {
            f"sub-{name}": {
                "user_id": f"user{index}000000000000", "name": f"Test {name}", "username": f"test-{name}",
                "status": "disabled" if name == "disabled" else "active",
            }
            for index, name in enumerate(USER_NAME_LIST)
        }
        group_list_get = lambda claims: claims.get("cognito:groups", "").strip("[]").split()  # noqa: E731
        user_get = lambda claims: user_by_sub[claims["sub"]]  # noqa: E731

        self.storage_bucket = storage_memory.MemoryBucket()
        self.storage = storage_service.StorageService(
            storage_memory.MemoryDb(), self.storage_bucket,
            {
                "groupAccess": "doc-storage",
                "auth": {"kind": "cognito", "region": "local", "userPoolId": "local_pool", "clientIdList": ["local-client"]},
                "limit": dict(STORAGE_LIMIT), "answerInlineMax": 3000, "urlGetExpireSec": 300, "urlPutExpireSec": 900,
                "uploadParted": dict(STORAGE_UPLOAD_PARTED),
            },
            group_list_get=group_list_get, user_get=user_get, id_make=id_ms48_generate, id_random_make=id_generate,
            time_ms_get=time_ms_get,
            user_by_id_get=lambda user_id: next((dict(one) for one in user_by_sub.values() if one["user_id"] == user_id), None),
        )
        self.service_config = {
            "groupAccess": "asset-service",
            "auth": {"kind": "cognito", "region": "local", "userPoolId": "local_pool", "clientIdList": ["local-client"]},
            "limit": {"fileCountMax": 5, "fileSizeMax": 1000, "shareSizeMax": 2500, "shareCountMax": 3},
            "urlPutExpireSec": 900,
            "namePrefix": "local-2026-asset-service",
            "distribution": {"originDomain": "local.s3.local.amazonaws.com", "oacId": "E2LOCALOAC0000", "priceClass": "PriceClass_200"},
            "link": {
                "groupAccessList": list(GROUP_ACCESS_LIST), "countMax": LINK_COUNT_MAX_TEST, "durationSecMin": 60,
                "durationSecMax": 31622400, "madeTtlSec": 604800, "uploadTtlSec": 259200,
            },
            "linkPage": {"ownerRef": LINK_PAGE_OWNER_REF, "partition": "cloud", "url": LINK_PAGE_URL},
        }
        self.db = MemoryLinkDb()
        self.scheduler = MemoryScheduler()
        self.peer = MemoryStoragePeer(self.storage)
        self.links = LinkService(
            self.db, self.peer, self.scheduler if is_scheduled else None, self.service_config, group_list_get=group_list_get, user_get=user_get,
            id_make=lambda is_used: id_ms48_generate(is_used), id_random_make=id_generate, time_ms_get=time_ms_get,
            url_read=self.url_read,
        )
        self.share = ShareService(
            MemoryBucket(), MemoryCloudFront(), self.service_config, group_list_get=group_list_get, user_get=user_get,
            id_make=lambda is_used: id_ms48_generate(is_used),
        )

    def url_read(self, url):
        status, data = self.storage_bucket.url_get_read(url)
        if status != 200:
            raise OSError(f"http {status}")
        return data

    def clock_move(self, sec):
        self.clock_offset_ms += int(sec * 1000)

    def user_id_of(self, user):
        return self.user_by_sub[self.claims_by_user[user]["sub"]]["user_id"]

    def profile_set(self, user, field_dict):
        self.user_by_sub[self.claims_by_user[user]["sub"]].update(field_dict)

    def call(self, method, path, args=None, user="a"):
        args = json.loads(json.dumps(args if args is not None else {}))
        query = {key: str(value) for key, value in args.items()} if method == "GET" else {}
        service = self.links if path.startswith("/link/") else self.share
        status, answer = service.request(method, path, query, args if method != "GET" else {}, self.claims_by_user.get(user))
        return self.answer_check(f"{method} {path} {args} (user {user})", status, answer)

    def visit(self, method, path, args=None, token=None, instance=INSTANCE_VISITOR, is_quiet=False):
        args = json.loads(json.dumps(args if args is not None else {}))
        query = {key: str(value) for key, value in args.items()} if method == "GET" else {}
        header_dict = {}
        if token is not None:
            header_dict["authorization"] = f"Bearer {token}"
        if instance:
            header_dict["x-client-instance-id"] = instance
        with contextlib.redirect_stderr(io.StringIO() if is_quiet else sys.stderr):
            status, answer = self.links.request_visit(method, path, query, args if method != "GET" else {}, header_dict)
        return self.answer_check(f"{method} /v{path} {args}", status, answer)

    def answer_check(self, text, status, answer):
        answer = json.loads(json.dumps(answer))
        problem = envelope_problem_get(status, answer)
        if problem:
            raise TestFail(f"{text} is not answered as {{ code, message, data }}: {problem}: {answer}")
        ENVELOPE_COUNT[0] += 1
        return status, answer

    def owner(self, method, path, args=None, user="a"):
        """the storage service as an account, done or the test fails: its data."""
        _status, answer = self.storage.request_peer(self.user_id_of(user), method, path, json.loads(json.dumps(args or {})), "+09", "")
        if answer.get("code") != 0:
            raise TestFail(f"the storage service refused {method} {path} {args}: {answer}")
        return answer.get("data") or {}


# ----------------------------------------------------------------- helpers


def ok(run, text=""):
    status, answer = run
    if status != 200 or answer.get("code") != 0:
        raise TestFail(f"not done{': ' + text if text else ''}: http {status} {answer}")
    return answer["data"]


def refused(run, code, http_status, text, **data_expected):
    status, answer = run
    is_ok = status == http_status and answer.get("code") == code
    for key, value in data_expected.items():
        is_ok = is_ok and (answer.get("data") or {}).get(key) == value
    expected = f"{code} / http {http_status}" + "".join(f" / {key} {value}" for key, value in data_expected.items())
    check(is_ok, f"{text}: {expected}" if is_ok else f"{text}: expected {expected}, got http {status} {answer}")
    return answer


def link_shape_check(link, text):
    check(list(link) == LINK_KEY_LIST, f"{text}: a link has the keys of the contract" if list(link) == LINK_KEY_LIST else f"{text}: keys {list(link)}")


class Drive:
    """a drive made at the storage service as its owner, the way the page
    keeps one: a record and a yaml item per thing, a bytes item per blob."""

    def __init__(self, env, user="a", space=SPACE):
        self.env = env
        self.user = user
        self.space = space
        made = env.owner("POST", "/partition/create", {"space": space, "ownerRef": OWNER_REF, "ownerTypeId": OWNER_TYPE_ID, "partition": PARTITION}, user)
        self.partition_id = made["partition"]["partitionId"]
        self.item_id_by_key = {}

    def args(self, **more):
        return dict({"space": self.space, "partitionId": self.partition_id}, **more)

    def thing(self, kind, key, data, name=None):
        record = {"key": key, "kind": kind}
        if name:
            record["name"] = name
        made = self.env.owner("POST", "/item/create", self.args(
            lang="yaml", text=yaml.safe_dump(data, sort_keys=False), groupPath=kind, owner={"ref": OWNER_REF}, record=record,
        ), self.user)
        self.item_id_by_key[key] = made["item"]["itemId"]
        return made

    def blob(self, key, data=b"\xff\x00bytes"):
        made = self.env.owner("POST", "/item/create", self.args(
            lang="", dataBase64=base64.b64encode(data).decode(), contentType="application/octet-stream", groupPath="blob",
            owner={"ref": OWNER_REF}, record={"key": key, "kind": "blob"},
        ), self.user)
        self.item_id_by_key[key] = made["item"]["itemId"]
        return made

    def file(self, key, name, blob_data=b"\xff\x00bytes", preview=False, **place):
        self.blob(f"{key}-b", blob_data)
        data = {"fileName": name, "contentType": "text/plain", "size": len(blob_data), "stored": {"size": len(blob_data), "blobList": [{"key": f"{key}-b", "size": len(blob_data)}]}}
        if preview:
            self.blob(f"{key}-p", b"\xff\x00preview")
            data["preview"] = {"blobKey": f"{key}-p", "contentType": "image/jpeg", "width": 4, "height": 3}
        data.update(place)
        return self.thing("file", key, data, name)

    def index(self):
        return self.env.owner("GET", "/partition/get", self.args(), self.user)

    def key_list(self):
        return sorted(record["key"] for record in self.index()["recordList"])

    def text_of(self, key):
        return self.text_of_item(self.item_id_by_key[key])

    def text_of_item(self, item_id):
        answer = self.env.owner("POST", "/item/get/list", self.args(requestList=[{"itemId": item_id, "versionId": ""}]), self.user)
        return answer["answerList"][0]["data"]["version"]["text"]


def drive_make(env):
    """two canvases with everything a canvas may hold, and what never
    belongs to one:
      c1   holder h1 (box), holder t1 (tunnel: seals what is put into it), card k1 free, card k2 in h1
           uploads: f-free (free, with a preview), f-box (in h1), f-card (in k1),
           f-dangling (names a holder that is gone), a folder kept as it is (d-raw: a blob per file),
           and the sealed ones, ciphertext to the service: f-tunnel (in t1, sealed by it),
           f-cipher (free, encrypted with a cipher), f-otp (sealed by a one-time password)
      c2   holder h2, card k9, upload f-other
      no canvas: f-orphan; a group, a cipher"""
    drive = Drive(env)
    drive.thing("canvas", "c1", {"rank": "a"}, "Main")
    drive.thing("canvas", "c2", {"rank": "b"}, "Other")
    drive.thing("canvas-folder", "cf1", {"rank": "c"}, "Folder")
    drive.thing("holder", "h1", {"kind": "box", "canvas": "c1", "place": {"x": 0, "y": 0}}, "Box")
    drive.thing("holder", "t1", {"kind": "tunnel", "canvas": "c1", "check": "abc"}, "Tunnel")
    drive.thing("holder", "h2", {"kind": "box", "canvas": "c2"}, "Box of the other")
    drive.thing("card", "k1", {"canvas": "c1", "place": {"x": 10, "y": 10}, "comp": "ImageGrid", "lang": "yaml", "raw": "images:\n  - src: drive:f-card\n"})
    drive.thing("card", "k2", {"canvas": "c1", "holder": "h1", "comp": "FileGrid", "lang": "yaml", "raw": "files: []\n"})
    drive.thing("card", "k9", {"canvas": "c2", "comp": "ImageGrid", "lang": "yaml", "raw": "images: []\n"})
    drive.file("f-free", "free.txt", preview=True, canvas="c1", place={"x": 1, "y": 2})
    drive.file("f-box", "box.txt", canvas="c1", holder="h1")
    drive.file("f-card", "card.jpg", canvas="c1", card="k1")
    drive.file("f-dangling", "dangling.txt", canvas="c1", holder="gone")
    drive.file("f-tunnel", "tunnel.txt", blob_data=BYTES_SEALED, canvas="c1", holder="t1", tunnel="t1")
    drive.file("f-cipher", "cipher.txt", canvas="c1", cipher={"id": "aes-gcm-password", "name": "AES"})
    drive.file("f-otp", "otp.txt", canvas="c1", otp={"holder": "t1", "bookId": "b1", "index": 1})
    drive.file("f-other", "other.txt", canvas="c2")
    drive.file("f-orphan", "orphan.txt")
    drive.blob("d-raw-b1")
    drive.blob("d-raw-b2")
    drive.thing("folder", "d-raw", {
        "folderName": "raw", "mode": "raw", "size": 10, "canvas": "c1",
        "entryList": [
            {"path": "a.txt", "size": 5, "stored": {"size": 5, "blobList": ["d-raw-b1"]}},
            {"path": "sub", "isDir": True},
            {"path": "sub/b.txt", "size": 5, "stored": {"size": 5, "blobList": [{"key": "d-raw-b2", "size": 5}]}},
        ],
    }, "raw")
    drive.thing("group", "g1", {"description": "", "memberList": ["f-free", "f-other"]}, "Group")
    drive.thing("cipher", "aes-gcm-password", {"note": "stands for the js of a cipher"})
    return drive


SCOPE_C1_KEY_LIST = sorted([
    "c1", "h1", "t1", "k1", "k2", "f-free", "f-free-b", "f-free-p", "f-box", "f-box-b", "f-card", "f-card-b",
    "f-dangling", "f-dangling-b", "d-raw", "d-raw-b1", "d-raw-b2",
    "f-tunnel", "f-tunnel-b", "f-cipher", "f-cipher-b", "f-otp", "f-otp-b",
])
# the sealed things of the canvas: shown and written as any other
SCOPE_C1_SEALED_KEY_LIST = ["t1", "f-tunnel", "f-tunnel-b", "f-cipher", "f-cipher-b", "f-otp", "f-otp-b"]


def link_create(env, drive, canvas="c1", permission="read", expire=None, user="a", **more):
    return ok(env.call("POST", "/link/create", dict({
        "space": drive.space, "ownerRef": OWNER_REF, "partition": PARTITION, "canvas": canvas, "permission": permission, "expire": expire, "timeZone": "+09",
    }, **more), user), "link/create")["link"]


# -------------------------------------------------------------------- flows


def flow_owner(env, drive):
    step("links: who may issue one (the groups of the config, the account, the MFA rule)")
    status = ok(env.call("GET", "/status", user=None))
    check(status["link"] == {"groupRequiredList": GROUP_ACCESS_LIST, "limit": {"linkCountMax": LINK_COUNT_MAX_TEST}, "durationSec": {"min": 60, "max": 31622400}},
          f"GET /status says the groups, the limit and the durations of the links: {status['link']}")
    check(status["groupRequired"] == "asset-service", "beside the group of the share routes, as before")
    args = {"space": SPACE, "ownerRef": OWNER_REF, "partition": PARTITION, "canvas": "c1", "permission": "read", "expire": None}
    refused(env.call("POST", "/link/create", args, None), -7, 401, "no token")
    refused(env.call("GET", "/link/list", {}, "nogroup"), -8, 403, "an account in none of the groups", reason="groupRequired", groupRequiredList=GROUP_ACCESS_LIST)
    refused(env.call("GET", "/link/list", {}, "disabled"), -8, 403, "a disabled account", reason="accountDisabled")
    check(ok(env.call("GET", "/link/list", {}, "product")) == {"linkList": []}, "an account holding the second group alone (product-transfer): served")
    check(ok(env.call("GET", "/link/list", {}, "mfa")) == {"linkList": []}, "an account MFA is not required of: served")
    env.profile_set("mfa", {"mfa_required": True, "mfa_required_time": AUTH_TIME_MS - MINUTE_MS, "mfa_enabled_time": 0})
    refused(env.call("GET", "/link/list", {}, "mfa"), -8, 403, "required, no authenticator app on", reason="mfaSetupRequired")
    env.profile_set("mfa", {"mfa_required_time": AUTH_TIME_MS + MINUTE_MS, "mfa_enabled_time": AUTH_TIME_MS - 2 * MINUTE_MS})
    refused(env.call("POST", "/link/create", args, "mfa"), -7, 401, "required after its session signed in", reason="mfaSignInRequired")
    env.profile_set("mfa", {"mfa_required": False, "mfa_required_time": 0})
    refused(env.call("GET", "/link/nothing", {}), -3, 404, "no such route")
    refused(env.call("POST", "/link/list", {}), -3, 404, "a route asked with the other method")

    step("links: issuing one")
    for change, text in (
        ({"space": "NOT A KEY"}, "a space that is no key"), ({"ownerRef": "no-reference"}, "an ownerRef that is no reference"),
        ({"canvas": ""}, "no canvas"), ({"permission": "admin"}, "a permission that is none"), ({"permission": None}, "no permission"),
        ({"expire": {"durationSec": 59}}, "a duration under a minute"), ({"expire": {"durationSec": 31622401}}, "a duration over 366 days"),
        ({"expire": {"durationSec": "3600"}}, "a duration that is no number"), ({"expire": 3600}, "an expire that is no mapping"),
        ({"timeZone": "+9"}, "a time zone out of its grammar"),
    ):
        refused(env.call("POST", "/link/create", dict(args, **change)), -1, 400, text)
    refused(env.call("POST", "/link/create", dict(args, partition="nothing")), -3, 404, "a partition the space does not have")
    refused(env.call("POST", "/link/create", dict(args, space="elsewhere")), -3, 404, "a space the account does not have")
    refused(env.call("POST", "/link/create", dict(args, canvas="h1")), -3, 404, "a key that is not a canvas")
    refused(env.call("POST", "/link/create", dict(args, canvas="c9")), -3, 404, "a canvas that is not there")
    refused(env.call("POST", "/link/create", args, "b"), -3, 404, "the drive of another account")
    check(env.db.row_by_key == {} and env.scheduler.call_list == [], "the refused requests made no row and no schedule")

    link = link_create(env, drive)
    link_shape_check(link, "link/create")
    check(len(link["token"]) == 24 and all(char in "0123456789abcdefghijklmnopqrstuvwxyz" for char in link["token"]), "its token: 24 characters of 0-9 a-z")
    check(link["url"] == f"{LINK_PAGE_URL}?link={link['token']}", f"its url is the link page with the token: {link['url']}")
    check(link["state"] == "active" and link["permission"] == "read" and link["timeExpire"] is None and link["canvas"] == "c1",
          "active, read, without end, of the canvas asked")
    check([(one["state"], one["why"]) for one in link["stateHistory"]] == [("active", "issued")] and link["stateHistory"][0]["time"].endswith("+09"),
          f"its history starts with its issuing, in the zone asked: {link['stateHistory']}")
    check(env.scheduler.time_by_link_id == {}, "a link without end has no schedule")
    check(ok(env.call("GET", "/link/get", {"linkId": link["linkId"]}))["link"] == link, "link/get answers it")
    refused(env.call("GET", "/link/get", {"linkId": link["linkId"]}, "b"), -3, 404, "another account does not see it")
    refused(env.call("GET", "/link/get", {"linkId": "NOT-AN-ID"}), -1, 400, "a linkId that is no id")
    check(ok(env.call("GET", "/link/list", {}, "b")) == {"linkList": []}, "nor lists it")
    return link


def flow_visit_read(env, drive, link):
    token = link["token"]
    step("links: the visitor door, reading")
    status = ok(env.visit("GET", "/status"))
    check(status["apiSetList"] == ["item", "partition", "upload"] and status["auth"] == {"kind": "link"} and status["clientInstanceHeader"] == "X-Client-Instance-Id",
          f"/v/status without a token: the api sets item, partition, upload; never notify, no user pool: {status['apiSetList']}")
    check(status["limit"] == STORAGE_LIMIT and status["upload"]["partSizeMin"] == 1000, "with the limits and the bounds of uploads of the storage service")
    refused(env.visit("GET", "/link"), -7, 401, "a route of the door without a token")
    refused(env.visit("GET", "/link", token="x" * 24), -8, 403, "a token no link has", reason="linkUnknown")
    refused(env.visit("GET", "/link", token="not a token"), -8, 403, "a text that is no token", reason="linkUnknown")
    refused(env.visit("GET", "/nothing", token=token), -3, 404, "no such route of the door")
    refused(env.visit("POST", "/partition/create", {}, token=token), -3, 404, "a route of the storage contract the door does not have")
    refused(env.visit("GET", "/partition/get", {"timeZone": "+9"}, token=token), -1, 400, "a time zone out of its grammar")
    check(ok(env.visit("GET", "/link", token=token)) == {"link": {"canvas": "c1", "permission": "read", "state": "active", "timeExpire": None}},
          "/v/link: what the page shows of the link")
    check(ok(env.visit("GET", "/account", token=token)) == {"userId": "", "name": "", "groupList": []}, "/v/account: nobody")

    listed = ok(env.visit("GET", "/partition/list", token=token))["partitionList"]
    check(len(listed) == 1 and listed[0]["ownerRef"] == LINK_PAGE_OWNER_REF and listed[0]["partition"] == "cloud" and listed[0]["partitionId"] == drive.partition_id,
          "one partition, named as the link page names it (its own drive, cloud), with its real id")
    index = ok(env.visit("GET", "/partition/get", {"partitionId": "whatever", "space": "elsewhere"}, token=token))
    key_list = sorted(record["key"] for record in index["recordList"])
    check(key_list == SCOPE_C1_KEY_LIST, f"the index holds what lies on the canvas: {key_list}" if key_list == SCOPE_C1_KEY_LIST
          else f"the index: expected {SCOPE_C1_KEY_LIST}, got {key_list}")
    for key in SCOPE_C1_SEALED_KEY_LIST:
        check(key in key_list, f"with what is sealed on it, as any other: {key}")
    for key in ("c2", "h2", "k9", "f-other", "f-other-b", "f-orphan", "f-orphan-b", "g1", "aes-gcm-password", "cf1"):
        check(key not in key_list, f"not {key}")
    check(index["isSame"] is False and len(index["itemList"]) == len(key_list) and index["partition"]["itemCount"] == len(key_list),
          "an item per record, counted in the partition")
    check(all("eventList" not in item for item in index["itemList"]), "no item says its events (they name accounts)")
    check(all(item.get("owner", {}).get("ref") == LINK_PAGE_OWNER_REF for item in index["itemList"]), "every item is owned by the drive of the link page")
    check(index["partition"]["revision"] == drive.index()["partition"]["revision"], "the revision is the one of the partition")
    same = ok(env.visit("GET", "/partition/get", {"revisionKnown": index["partition"]["revision"]}, token=token))
    check(same == {"partition": index["partition"], "isSame": True}, "with the revision known: isSame, nothing else")
    count_before = len(env.peer.call_list)
    ok(env.visit("GET", "/partition/get", {"revisionKnown": index["partition"]["revision"]}, token=token))
    check(env.peer.call_list[count_before:] == [("GET", "/partition/get")], "which costs one small request to the storage service (a page asking every few seconds)")

    item_id = drive.item_id_by_key
    answer = ok(env.visit("POST", "/item/get/list", {"requestList": [
        {"itemId": item_id["f-free"], "versionId": ""}, {"itemId": item_id["f-other"], "versionId": ""},
        {"itemId": item_id["f-tunnel"], "versionId": ""}, {"itemId": item_id["f-free-b"], "versionId": "head"},
        {"itemId": item_id["g1"], "versionId": ""}, {"itemId": item_id["f-free"], "versionId": "w000000000a"},
        {"itemId": "nothing"}, "text", {"itemId": item_id["f-tunnel-b"], "versionId": ""}, {"itemId": item_id["t1"], "versionId": ""},
    ]}, token=token))["answerList"]
    check([one["code"] for one in answer] == [0, -3, 0, 0, -3, -3, -3, -3, 0, 0],
          f"item/get/list: a thing of the canvas and its bytes, a sealed one too; -3 for another canvas, a group, a version that is not the head: {[one['code'] for one in answer]}")
    check(yaml.safe_load(answer[2]["data"]["version"]["text"])["tunnel"] == "t1" and base64.b64decode(answer[8]["data"]["version"]["dataBase64"]) == BYTES_SEALED
          and yaml.safe_load(answer[9]["data"]["version"]["text"]) == {"kind": "tunnel", "canvas": "c1", "check": "abc"},
          "a sealed upload: its yaml, its bytes as they are kept (ciphertext: the key is nowhere in the service), the tunnel it lies in")
    check(yaml.safe_load(answer[0]["data"]["version"]["text"])["fileName"] == "free.txt" and "eventList" not in answer[0]["data"]["item"]
          and answer[0]["data"]["item"]["owner"]["ref"] == LINK_PAGE_OWNER_REF, "the yaml of the upload, its item without events, owned by the link page's drive")
    check(base64.b64decode(answer[3]["data"]["version"]["dataBase64"]) == b"\xff\x00bytes", "the bytes of its blob")

    step("links: a link of permission read changes nothing")
    for method, path, args in (
        ("POST", "/item/create", {"lang": "", "dataBase64": "eA==", "record": {"key": "x", "kind": "blob"}}),
        ("POST", "/item/update", {"itemId": item_id["f-free"], "hashBase": "x", "text": "a: 1"}),
        ("POST", "/item/delete", {"itemId": item_id["f-free"], "isRecordRemoved": True}),
        ("POST", "/record/set", {"key": "f-free", "name": "renamed"}),
        ("POST", "/data/upload/begin", {"size": 10}),
        ("POST", "/data/upload/parted/begin", {"size": 3000}),
        ("GET", "/data/upload/parted/list", {}),
    ):
        refused(env.visit(method, path, args, token=token), -8, 403, f"{method} /v{path}", reason="readOnly")
    check(drive.index()["partition"]["revision"] == index["partition"]["revision"], "the drive is as it was")


def visit_file_make(env, token, name, data=b"visitor bytes", **place):
    """a file put on the canvas by a visitor, as the page does: its blob, then its yaml."""
    made_blob = ok(env.visit("POST", "/item/create", {
        "lang": "", "dataBase64": base64.b64encode(data).decode(), "contentType": "application/octet-stream", "groupPath": "blob",
        "owner": {"ref": LINK_PAGE_OWNER_REF}, "record": {"key": "blob-1", "kind": "blob"},
    }, token=token), "a blob through the door")
    blob_key = made_blob["record"]["key"]
    descriptor = dict({"fileName": name, "contentType": "text/plain", "size": len(data), "stored": {"size": len(data), "blobList": [{"key": blob_key, "size": len(data)}]}}, **place)
    made = ok(env.visit("POST", "/item/create", {
        "lang": "yaml", "text": yaml.safe_dump(descriptor), "groupPath": "entry", "owner": {"ref": LINK_PAGE_OWNER_REF},
        "record": {"key": "file-1", "kind": "file", "name": name}, "timeZone": "+09",
    }, token=token), "an upload through the door")
    return made_blob, made, descriptor


def flow_visit_write(env, drive):
    step("links: a link of permission write: things put on the canvas")
    link = link_create(env, drive, permission="write")
    token = link["token"]
    item_id = drive.item_id_by_key
    made_blob, made, descriptor = visit_file_make(env, token, "visitor.txt", canvas="c1", place={"x": 5, "y": 6})
    blob_key, file_key = made_blob["record"]["key"], made["record"]["key"]
    check(blob_key != "blob-1" and file_key != "file-1" and len(blob_key) == 16 and len(file_key) == 16,
          f"the keys of the records are the door's, not those asked: {blob_key}, {file_key}")
    check(made["record"] == {"key": file_key, "kind": "file", "itemId": made["item"]["itemId"], "name": "visitor.txt"} and made["item"]["owner"]["ref"] == LINK_PAGE_OWNER_REF
          and "eventList" not in made["item"] and made["item"]["timeCreated"].endswith("+09"),
          "the answer: the record as made, the item owned by the link page's drive, without events, its time in the zone asked")
    check(file_key in drive.key_list() and blob_key in drive.key_list(), "the owner's drive holds both at once")
    owner_item = next(item for item in drive.index()["itemList"] if item["itemId"] == made["item"]["itemId"])
    check(owner_item["owner"]["ref"] == OWNER_REF and owner_item["eventList"][-1]["userId"] == env.user_id_of("a"),
          "there it is owned by the owner's drive, and written by the owner's account")
    key_list = sorted(record["key"] for record in ok(env.visit("GET", "/partition/get", token=token))["recordList"])
    check(key_list == sorted(SCOPE_C1_KEY_LIST + [blob_key, file_key]), "and the visitor's index holds them")

    made_holder = ok(env.visit("POST", "/item/create", {
        "lang": "yaml", "text": yaml.safe_dump({"kind": "box", "canvas": "c1", "place": {"x": 300, "y": 0}}), "record": {"key": "holder-1", "kind": "holder", "name": "Visitor's box"},
    }, token=token))
    holder_key = made_holder["record"]["key"]
    made_card = ok(env.visit("POST", "/item/create", {
        "lang": "yaml", "text": yaml.safe_dump({"canvas": "c1", "holder": holder_key, "comp": "ImageGrid", "lang": "yaml", "raw": "images: []\n"}), "record": {"key": "card-1", "kind": "card"},
    }, token=token))
    card_key = made_card["record"]["key"]
    _blob2, made2, _descriptor2 = visit_file_make(env, token, "in-card.jpg", card=card_key, canvas="c1")
    check({holder_key, card_key, made2["record"]["key"]} <= set(drive.key_list()), "a holder, a card in it, an upload in the card: made")

    step("links: sealed things are made through the link as any other (ciphertext to the service)")

    def create_done(kind, data, text):
        made_one = ok(env.visit("POST", "/item/create", {"lang": "yaml", "text": yaml.safe_dump(data), "record": {"key": "x", "kind": kind}}, token=token), text)
        listed = {record["key"]: record for record in ok(env.visit("GET", "/partition/get", token=token))["recordList"]}
        is_made = (listed.get(made_one["record"]["key"]) or {}).get("kind") == kind and yaml.safe_load(drive.text_of_item(made_one["item"]["itemId"])) == data
        check(is_made, f"{text}: made as it was said, and in the index of the link" if is_made else f"{text}: not in the index, or not as it was said: {made_one['record']}")
        return made_one

    file_base = {"fileName": "x.txt", "size": 1, "stored": {"size": 1, "blobList": [{"key": blob_key, "size": 1}]}}
    create_done("file", dict(file_base, canvas="c1", holder="t1"), "an upload in a holder that seals")
    create_done("file", dict(file_base, canvas="c1", holder="t1", tunnel="t1"), "an upload sealed by a tunnel")
    create_done("file", dict(file_base, canvas="c1", cipher={"id": "aes-gcm-password"}), "an upload encrypted with a cipher")
    create_done("folder", {"folderName": "d", "mode": "zip", "size": 1, "canvas": "c1", "cipher": {"id": "aes-gcm-password"}, "stored": {"size": 1, "blobList": [blob_key]}},
                "a folder encrypted with a cipher")
    create_done("file", dict(file_base, canvas="c1", stored={"size": 1, "blobList": ["f-tunnel-b"]}, tunnel="t1"), "an upload naming sealed bytes of the canvas")
    made_tunnel = create_done("holder", {"kind": "tunnel", "canvas": "c1", "check": "x"}, "a holder that seals (tunnel)")
    made_otp = create_done("holder", {"kind": "otp", "canvas": "c1"}, "a holder that seals (otp)")
    tunnel_key, otp_key = made_tunnel["record"]["key"], made_otp["record"]["key"]
    create_done("file", dict(file_base, canvas="c1", holder=tunnel_key, tunnel=tunnel_key), "an upload sealed by the tunnel the visitor made")
    create_done("file", dict(file_base, canvas="c1", otp={"holder": otp_key, "bookId": "b", "index": 1}), "an upload sealed by a one-time password")
    create_done("card", {"canvas": "c1", "holder": "t1", "comp": "Image"}, "a card in a holder that seals (the page refuses it; the service lets a card lie where its holder lies)")

    step("links: lines drawn through the link, between things of the canvas")
    made_line = create_done("line", {"canvas": "c1", "from": {"key": holder_key, "handle": "right"}, "to": {"key": card_key, "handle": "left"}, "label": {"text": "to the card"}},
                            "a line from the visitor's box to its card, with a label")
    create_done("line", {"canvas": "c1", "from": {"key": "h1", "handle": "bottom"}, "to": {"place": {"x": 400, "y": 20}}, "drawn": {"style": {"strokeDasharray": "4 4"}}},
                "a line from a holder of the owner to a free end, drawn dashed")
    create_done("line", {"canvas": "c1", "from": {"key": made2["record"]["key"], "handle": "top"}, "to": {"key": "t1", "handle": "left"}}, "a line from an upload in a card to a holder that seals")
    line_hash = made_line["version"]["hash"]
    line_data = {"canvas": "c1", "from": {"key": holder_key, "handle": "right"}, "to": {"key": card_key, "handle": "left"}, "label": {"text": "the card", "position": 0.3, "isPositionSet": True}}
    ok(env.visit("POST", "/item/update", {"itemId": made_line["item"]["itemId"], "hashBase": line_hash, "text": yaml.safe_dump(line_data)}, token=token), "its label changed and set along the line")
    check(yaml.safe_load(drive.text_of_item(made_line["item"]["itemId"])) == line_data, "the line as changed, in the owner's drive")

    step("links: a write that would leave the canvas, or reach what the link does not show")

    def create_refused(kind, data, text, code=-8, http=403, **more):
        args = dict({"lang": "yaml", "text": yaml.safe_dump(data) if not isinstance(data, str) else data, "record": {"key": "x", "kind": kind}}, **more)
        extra = {"reason": "outsideLink"} if code == -8 else {}
        refused(env.visit("POST", "/item/create", args, token=token), code, http, text, **extra)

    create_refused("file", dict(file_base, canvas="c2"), "an upload on another canvas")
    create_refused("file", dict(file_base), "an upload on no canvas")
    create_refused("file", dict(file_base, canvas="c1", holder="h2"), "an upload in a holder of another canvas")
    create_refused("file", dict(file_base, canvas="c1", card="k9"), "an upload in a card of another canvas")
    create_refused("file", dict(file_base, canvas="c1", holder="f-free"), "an upload naming as its holder a key that is none")
    create_refused("file", dict(file_base, canvas="c2", tunnel="t1"), "a sealed upload on another canvas")
    create_refused("file", dict(file_base, tunnel="t1"), "a sealed upload on no canvas")
    create_refused("file", dict(file_base, canvas="c1", stored={"size": 1, "blobList": ["f-other-b"]}), "an upload naming the bytes of another canvas")
    create_refused("file", dict(file_base, canvas="c1", tunnel="t1", stored={"size": 1, "blobList": ["f-other-b"]}), "a sealed upload naming the bytes of another canvas")
    create_refused("file", dict(file_base, canvas="c1", preview={"blobKey": "f-other-b"}), "an upload whose preview is the bytes of another canvas")
    create_refused("folder", {"folderName": "d", "mode": "raw", "canvas": "c1", "entryList": [{"path": "a", "stored": {"blobList": ["f-other-b"]}}]},
                   "a folder kept as it is naming the bytes of another canvas")
    create_refused("holder", {"kind": "tunnel", "canvas": "c2", "check": "x"}, "a holder that seals on another canvas")
    create_refused("holder", {"kind": "otp"}, "a holder that seals on no canvas")
    create_refused("holder", {"kind": "vault", "canvas": "c1"}, "a holder of a kind that is none")
    create_refused("holder", {"kind": "box", "canvas": "c2"}, "a holder on another canvas")
    create_refused("holder", {"kind": "box"}, "a holder on no canvas")
    create_refused("card", {"canvas": "c2", "comp": "Image"}, "a card on another canvas")
    create_refused("card", {"canvas": "c1", "holder": "h2", "comp": "Image"}, "a card in a holder of another canvas")
    create_refused("card", {"canvas": "c1", "comp": "Image", "tunnel": "t1"}, "a card sealed by a tunnel (a card is never sealed)")
    create_refused("card", {"canvas": "c1", "comp": "Image", "cipher": {"id": "aes-gcm-password"}}, "a card encrypted with a cipher")
    create_refused("card", {"canvas": "c1", "holder": "t1", "comp": "Image", "otp": {"holder": "t1", "bookId": "b", "index": 1}}, "a card sealed by a one-time password")
    create_refused("line", {"canvas": "c2", "from": {"place": {"x": 0, "y": 0}}, "to": {"place": {"x": 9, "y": 0}}}, "a line on another canvas")
    create_refused("line", {"from": {"place": {"x": 0, "y": 0}}, "to": {"place": {"x": 9, "y": 0}}}, "a line on no canvas")
    create_refused("line", {"canvas": "c1", "from": {"key": "h2", "handle": "left"}, "to": {"key": "h1", "handle": "left"}}, "a line ending at a holder of another canvas")
    create_refused("line", {"canvas": "c1", "from": {"key": "f-other", "handle": "left"}, "to": {"place": {"x": 0, "y": 0}}}, "a line ending at an upload of another canvas")
    create_refused("line", {"canvas": "c1", "from": {"key": "c1"}, "to": {"place": {"x": 0, "y": 0}}}, "a line ending at the canvas itself")
    create_refused("line", {"canvas": "c1", "from": {"key": "h1"}, "to": {"place": {"x": 0, "y": 0}}, "tunnel": "t1"}, "a line sealed (a line is never sealed)")
    create_refused("line", {"canvas": "c1", "from": {"key": "h1"}}, "a line with one end", code=-1, http=400)
    create_refused("canvas", {"rank": "z"}, "a canvas")
    create_refused("group", {"memberList": []}, "a group")
    create_refused("cipher", {"note": "x"}, "a cipher")
    create_refused("share", {"shareId": "x"}, "a temporary page")
    create_refused("file", "- a\n- b\n", "a yaml that is no mapping", code=-1, http=400)
    create_refused("file", "a: [1", "a text that is no yaml", code=-1, http=400)
    create_refused("file", dict(file_base, canvas="c1"), "the yaml of an upload in another lang", code=-1, http=400, lang="md")
    refused(env.visit("POST", "/item/create", {"lang": "yaml", "dataBase64": base64.b64encode(b"canvas: c1").decode(), "record": {"key": "x", "kind": "file"}}, token=token),
            -1, 400, "the yaml of an upload said as bytes")
    refused(env.visit("POST", "/item/create", {"lang": "yaml", "uploadId": "0123456789abcdef", "record": {"key": "x", "kind": "holder"}}, token=token),
            -1, 400, "the yaml of a holder said by an upload")
    refused(env.visit("POST", "/item/create", {"lang": "", "dataBase64": "eA=="}, token=token), -1, 400, "no record")
    refused(env.visit("POST", "/item/create", {"dataBase64": "eA==", "record": {"key": "x", "kind": "blob"}}, token=token), -1, 400, "no lang")
    check(sorted(drive.key_list()) == sorted(set(drive.key_list())) and "x" not in drive.key_list(), "the refused writes made nothing")

    step("links: things of the canvas moved, put into a holder, renamed")
    file_item_id = made["item"]["itemId"]
    hash_now = made["version"]["hash"]

    def update(data, item=file_item_id, hash_base=None):
        return env.visit("POST", "/item/update", {"itemId": item, "hashBase": hash_base or hash_now, "text": yaml.safe_dump(data)}, token=token)

    moved = ok(update(dict(descriptor, place={"x": 50, "y": 60})), "an upload moved")
    hash_now = moved["version"]["hash"]
    check(yaml.safe_load(drive.text_of_item(file_item_id))["place"] == {"x": 50, "y": 60}, "an upload moved: its place written in the owner's drive")
    hash_now = ok(update(dict(descriptor, holder="h1")), "into a holder of the canvas")["version"]["hash"]
    refused(update(dict(descriptor, place={"x": 1, "y": 1}), hash_base="0" * 40), -2, 409, "a write from a head that is not the head any more (the storage service's own refusal)")
    refused(update(dict(descriptor, canvas="c2")), -8, 403, "moved onto another canvas", reason="outsideLink")
    hash_now = ok(update(dict(descriptor, holder="t1")), "moved into a holder that seals")["version"]["hash"]
    hash_now = ok(update(dict(descriptor, holder="t1", tunnel="t1")), "sealed")["version"]["hash"]
    check(yaml.safe_load(drive.text_of_item(file_item_id)) == dict(descriptor, holder="t1", tunnel="t1")
          and file_key in {record["key"] for record in ok(env.visit("GET", "/partition/get", token=token))["recordList"]},
          "moved into a holder that seals, then sealed: written in the owner's drive, and still in the index of the link")
    refused(update(dict(descriptor, holder="t1", tunnel="t1", canvas="c2")), -8, 403, "a sealed upload moved onto another canvas", reason="outsideLink")
    refused(update(dict(descriptor, stored={"size": 1, "blobList": ["f-other-b"]})), -8, 403, "made to name the bytes of another canvas", reason="outsideLink")
    refused(update({"fileName": "x", "canvas": "c1"}, item=item_id["f-other"]), -3, 404, "an upload of another canvas rewritten")
    sealed_data = yaml.safe_load(drive.text_of("f-tunnel"))
    sealed_hash = hashlib.sha1(drive.text_of("f-tunnel").encode()).hexdigest()
    ok(update(dict(sealed_data, place={"x": 7, "y": 8}), item=item_id["f-tunnel"], hash_base=sealed_hash), "a sealed upload of the owner moved")
    check(yaml.safe_load(drive.text_of("f-tunnel")) == dict(sealed_data, place={"x": 7, "y": 8}), "a sealed upload of the owner moved: its place written, what seals it kept")
    tunnel_hash = hashlib.sha1(drive.text_of("t1").encode()).hexdigest()
    refused(update({"kind": "box", "canvas": "c1"}, item=item_id["t1"], hash_base=tunnel_hash), -8, 403, "a holder that seals taken to a kind that does not", reason="outsideLink")
    refused(update({"kind": "tunnel", "canvas": "c2", "check": "abc"}, item=item_id["t1"], hash_base=tunnel_hash), -8, 403, "a holder that seals moved onto another canvas", reason="outsideLink")
    ok(update({"kind": "tunnel", "canvas": "c1", "check": "abc", "place": {"x": 40, "y": 40}}, item=item_id["t1"], hash_base=tunnel_hash), "a holder that seals moved")
    refused(update({"rank": "zz"}, item=item_id["c1"]), -8, 403, "the canvas itself rewritten", reason="outsideLink")
    refused(update({"x": 1}, item=item_id["f-free-b"]), -8, 403, "bytes rewritten as yaml", reason="outsideLink")
    refused(update({"kind": "single", "canvas": "c1"}, item=item_id["h1"]), -8, 403, "a holder taken to another kind", reason="outsideLink")
    refused(update({"kind": "box", "canvas": "c2"}, item=item_id["h1"]), -8, 403, "a holder moved onto another canvas", reason="outsideLink")
    holder_text = drive.text_of("h1")
    holder_hash = hashlib.sha1(holder_text.encode()).hexdigest()
    ok(update({"kind": "box", "canvas": "c1", "place": {"x": 9, "y": 9}, "size": {"width": 400, "height": 300}}, item=item_id["h1"], hash_base=holder_hash), "a holder moved and resized")
    card_hash = hashlib.sha1(drive.text_of("k1").encode()).hexdigest()
    ok(update({"canvas": "c1", "place": {"x": 70, "y": 70}, "comp": "ImageGrid", "lang": "yaml", "raw": "images:\n  - src: drive:f-card\n  - src: drive:anything\n"},
              item=item_id["k1"], hash_base=card_hash), "a card rewritten: its place, its raw (never read by the service)")
    card_hash = hashlib.sha1(drive.text_of("k1").encode()).hexdigest()
    refused(update({"canvas": "c1", "comp": "ImageGrid", "lang": "yaml", "raw": "images: []\n", "tunnel": "t1"}, item=item_id["k1"], hash_base=card_hash),
            -8, 403, "a card rewritten as a sealed one", reason="outsideLink")
    refused(env.visit("POST", "/item/update", {"itemId": file_item_id, "hashBase": hash_now, "dataBase64": "eA=="}, token=token), -1, 400, "the yaml of an upload rewritten as bytes")

    renamed = ok(env.visit("POST", "/record/set", {"key": file_key, "name": "renamed.txt"}, token=token))
    check(renamed["record"]["name"] == "renamed.txt" and renamed["record"]["key"] == file_key, "an upload renamed")
    ok(env.visit("POST", "/record/set", {"key": "h1", "name": None}, token=token), "the name of a holder removed")
    refused(env.visit("POST", "/record/set", {"key": "c1", "name": "Mine now"}, token=token), -8, 403, "the canvas renamed", reason="outsideLink")
    refused(env.visit("POST", "/record/set", {"key": "f-free-b", "name": "x"}, token=token), -8, 403, "bytes named", reason="outsideLink")
    refused(env.visit("POST", "/record/set", {"key": "f-other", "name": "x"}, token=token), -3, 404, "a thing of another canvas renamed")
    refused(env.visit("POST", "/record/set", {"key": "f-free", "name": "x", "kind": "group"}, token=token), -8, 403, "the kind of a record changed", reason="outsideLink")
    refused(env.visit("POST", "/record/set", {"key": "f-free", "name": "x", "itemId": item_id["f-other"]}, token=token), -8, 403, "a record pointed at another item", reason="outsideLink")
    refused(env.visit("POST", "/record/set", {"key": "f-free"}, token=token), -1, 400, "no name")

    step("links: things of the canvas removed")
    refused(env.visit("POST", "/item/delete", {"itemId": item_id["c1"], "isRecordRemoved": True}, token=token), -8, 403, "the canvas itself", reason="outsideLink")
    refused(env.visit("POST", "/item/delete", {"itemId": item_id["f-other"], "isRecordRemoved": True}, token=token), -3, 404, "a thing of another canvas")
    refused(env.visit("POST", "/item/delete", {"itemId": item_id["f-other-b"], "isRecordRemoved": True}, token=token), -3, 404, "the bytes of another canvas")
    refused(env.visit("POST", "/item/delete", {"itemId": item_id["f-free"]}, token=token), -1, 400, "a deletion that would leave the record")
    ok(env.visit("POST", "/item/delete", {"itemId": item_id["f-free"], "isRecordRemoved": True}, token=token), "an upload of the canvas")
    key_list = sorted(record["key"] for record in ok(env.visit("GET", "/partition/get", token=token))["recordList"])
    check("f-free" not in key_list and "f-free-b" in key_list and "f-free-p" in key_list, "its bytes left the canvas with it, and the link may still reach them")
    ok(env.visit("POST", "/item/delete", {"itemId": item_id["f-free-b"], "isRecordRemoved": True}, token=token), "its bytes removed after it")
    ok(env.visit("POST", "/item/delete", {"itemId": item_id["f-free-p"], "isRecordRemoved": True}, token=token), "and its preview")
    check(not {"f-free", "f-free-b", "f-free-p"} & set(drive.key_list()), "all three are gone from the owner's drive")
    refused(env.visit("POST", "/item/delete", {"itemId": item_id["f-free-b"], "isRecordRemoved": True}, token=token), -3, 404, "removed twice")
    ok(env.visit("POST", "/item/delete", {"itemId": item_id["f-otp"], "isRecordRemoved": True}, token=token), "a sealed upload of the canvas")
    ok(env.visit("POST", "/item/delete", {"itemId": item_id["f-otp-b"], "isRecordRemoved": True}, token=token), "its bytes after it")
    ok(env.visit("POST", "/item/delete", {"itemId": made_otp["item"]["itemId"], "isRecordRemoved": True}, token=token), "a holder that seals")
    check(not {"f-otp", "f-otp-b", otp_key} & set(drive.key_list()), "all three are gone from the owner's drive")
    lone = ok(env.visit("POST", "/item/create", {"lang": "", "dataBase64": "eA==", "record": {"key": "b", "kind": "blob"}}, token=token))
    ok(env.visit("POST", "/item/delete", {"itemId": lone["item"]["itemId"], "isRecordRemoved": True}, token=token), "a blob the link made and no upload named (a sending given up)")

    step("links: the bytes of an upload replaced (a text edited in place)")
    box_text = drive.text_of("f-box")
    box_data = yaml.safe_load(box_text)
    fresh = ok(env.visit("POST", "/item/create", {"lang": "", "dataBase64": base64.b64encode(b"new words").decode(), "record": {"key": "b", "kind": "blob"}}, token=token))
    fresh_key = fresh["record"]["key"]
    ok(env.visit("POST", "/item/update", {"itemId": item_id["f-box"], "hashBase": hashlib.sha1(box_text.encode()).hexdigest(),
                                          "text": yaml.safe_dump(dict(box_data, size=9, stored={"size": 9, "blobList": [{"key": fresh_key, "size": 9}]}))}, token=token),
       "an upload taken to new bytes the link made")
    check(yaml.safe_load(drive.text_of("f-box"))["stored"]["blobList"] == [{"key": fresh_key, "size": 9}], "the upload names its new bytes in the owner's drive")
    ok(env.visit("POST", "/item/delete", {"itemId": item_id["f-box-b"], "isRecordRemoved": True}, token=token), "the bytes it named before, which left the canvas with the write, removed")
    check("f-box-b" not in drive.key_list() and fresh_key in drive.key_list(), "the bytes of before are gone from the owner's drive, the new ones kept")
    return link


def flow_visit_upload(env, drive, link):
    token = link["token"]
    step("links: bytes sent through the visitor door by a signed url, and in parts")
    data = bytes(range(256)) * 12
    begun = ok(env.visit("POST", "/data/upload/begin", {"size": len(data), "contentType": "application/octet-stream"}, token=token))
    check(env.storage_bucket.url_put_send(begun["url"], begun["headerMap"], data) == 200, "the bytes PUT to the signed url")
    made = ok(env.visit("POST", "/item/create", {"lang": "", "uploadId": begun["uploadId"], "contentType": "application/octet-stream", "record": {"key": "b", "kind": "blob"}}, token=token))
    check(made["version"]["size"] == len(data) and made["version"]["hash"] == hashlib.sha1(data).hexdigest(), "a blob made of them")
    read = ok(env.visit("POST", "/item/get/list", {"requestList": [{"itemId": made["item"]["itemId"], "versionId": ""}]}, token=token))["answerList"][0]
    check(read["code"] == 0 and env.url_read(read["data"]["version"]["dataUrl"]) == data, "read back through the door: a signed url of the storage service")

    parted = ok(env.visit("POST", "/data/upload/parted/begin", {"size": len(data), "contentType": "application/octet-stream", "partSize": 2000, "meta": {"name": "big.bin"}}, token=token))
    upload_id = parted["uploadId"]
    part_list = [data[index:index + parted["partSize"]] for index in range(0, len(data), parted["partSize"])]
    sha1_list = [base64.b64encode(hashlib.sha1(part).digest()).decode() for part in part_list]
    target = ok(env.visit("POST", "/data/upload/parted/target", {"uploadId": upload_id, "partList": [{"partNumber": number + 1, "sha1": sha1} for number, sha1 in enumerate(sha1_list)]}, token=token))
    for one, part in zip(target["partList"], part_list):
        check(env.storage_bucket.url_put_send(one["url"], one["headerMap"], part) == 200, f"part {one['partNumber']} PUT")
    held = ok(env.visit("GET", "/data/upload/parted/get", {"uploadId": upload_id}, token=token))
    check(len(held["partList"]) == len(part_list) and held["upload"]["meta"] == {"name": "big.bin"}, "the parts held, with what the page kept beside them")
    check([one["uploadId"] for one in ok(env.visit("GET", "/data/upload/parted/list", token=token))["uploadList"]] == [upload_id], "listed as the link's")

    other = link_create(env, drive, permission="write")
    refused(env.visit("POST", "/data/upload/parted/target", {"uploadId": upload_id, "partList": []}, token=other["token"]), -3, 404, "another link: the upload is not its own (target)")
    refused(env.visit("GET", "/data/upload/parted/get", {"uploadId": upload_id}, token=other["token"]), -3, 404, "(get)")
    refused(env.visit("POST", "/data/upload/parted/complete", {"uploadId": upload_id, "hash": "x"}, token=other["token"]), -3, 404, "(complete)")
    refused(env.visit("POST", "/data/upload/parted/abort", {"uploadId": upload_id}, token=other["token"]), -3, 404, "(abort)")
    check(ok(env.visit("GET", "/data/upload/parted/list", token=other["token"])) == {"uploadList": []}, "and it lists none")
    refused(env.visit("POST", "/data/upload/parted/target", {"uploadId": "NOT AN ID", "partList": []}, token=token), -1, 400, "an uploadId that is none")
    owner_begun = env.owner("POST", "/data/upload/parted/begin", drive.args(size=3000))
    refused(env.visit("GET", "/data/upload/parted/get", {"uploadId": owner_begun["uploadId"]}, token=token), -3, 404, "an upload the owner began is not the link's")
    env.owner("POST", "/data/upload/parted/abort", {"space": drive.space, "uploadId": owner_begun["uploadId"]})

    done = ok(env.visit("POST", "/data/upload/parted/complete", {"uploadId": upload_id, "hash": hashlib.sha1(data).hexdigest()}, token=token))
    made = ok(env.visit("POST", "/item/create", {"lang": "", "uploadId": done["uploadId"], "contentType": "application/octet-stream", "record": {"key": "b", "kind": "blob"}}, token=token))
    check(made["version"]["size"] == len(data), "completed, and named by a blob")
    check(ok(env.visit("GET", "/data/upload/parted/list", token=token)) == {"uploadList": []}, "an upload named by a write is listed no more")
    begun2 = ok(env.visit("POST", "/data/upload/parted/begin", {"size": 3000}, token=token))
    ok(env.visit("POST", "/data/upload/parted/abort", {"uploadId": begun2["uploadId"]}, token=token), "an upload given up")
    refused(env.visit("GET", "/data/upload/parted/get", {"uploadId": begun2["uploadId"]}, token=token), -3, 404, "is gone")
    ok(env.call("POST", "/link/remove", {"linkId": other["linkId"]}))


def flow_expiry(env, drive):
    step("links: a validity: judged at every request, written by the schedule, changed, taken away")
    link = link_create(env, drive, expire={"durationSec": 60})
    token, link_id = link["token"], link["linkId"]
    check(link["timeExpire"] is not None and link["timeExpire"].endswith("+09") and link["state"] == "active", f"issued for 60 seconds: until {link['timeExpire']}")
    check(list(env.scheduler.time_by_link_id) == [link_id], "one schedule, at the time it ends")
    time_expire_ms = env.scheduler.time_by_link_id[link_id]
    ok(env.visit("GET", "/partition/get", token=token), "served while its time lasts")
    env.clock_move(59)
    ok(env.visit("GET", "/link", token=token), "a second before its end: served")
    env.clock_move(2)
    refused(env.visit("GET", "/partition/get", token=token), -8, 403, "its time passed: refused, whatever was written", reason="linkExpired", timeExpire=link["timeExpire"])
    refused(env.visit("GET", "/link", token=token), -8, 403, "/v/link too", reason="linkExpired")
    got = ok(env.call("GET", "/link/get", {"linkId": link_id}))["link"]
    check(got["state"] == "expired" and [one["state"] for one in got["stateHistory"]] == ["active"], "the owner reads it expired by the clock; the history does not say it yet")
    listed = ok(env.call("GET", "/link/list", {"canvas": "c1"}))["linkList"]
    check(next(one for one in listed if one["linkId"] == link_id)["state"] == "expired", "link/list too")

    answer = env.links.expire_event({"kind": "linkExpire", "linkId": link_id, "timeExpireMs": time_expire_ms - 1})
    check(answer == {"code": 0, "data": {"isWritten": False}}, "the event of a schedule for another time than the link ends at writes nothing")
    answer = env.links.expire_event(env.scheduler.fire(link_id))
    check(answer == {"code": 0, "data": {"isWritten": True}}, "the schedule fires: expired is written")
    got = ok(env.call("GET", "/link/get", {"linkId": link_id}))["link"]
    check([(one["state"], one["why"]) for one in got["stateHistory"]] == [("active", "issued"), ("expired", "timePassed")]
          and got["stateHistory"][-1]["time"] == link["timeExpire"], f"into its history, at the time it ended: {got['stateHistory']}")
    check(env.links.expire_event({"kind": "linkExpire", "linkId": link_id, "timeExpireMs": time_expire_ms}) == {"code": 0, "data": {"isWritten": False}}, "delivered twice: written once")
    check(env.links.expire_event({"kind": "linkExpire", "linkId": "nothing0", "timeExpireMs": 1}) == {"code": 0, "data": {"isWritten": False}}, "of a link that is gone: nothing")

    kept = ok(env.call("POST", "/link/set", {"linkId": link_id, "permission": "write"}))["link"]
    check(kept["state"] == "expired" and kept["permission"] == "write", "its permission changed while expired: still expired")
    refused(env.visit("GET", "/link", token=token), -8, 403, "and still refused", reason="linkExpired")
    restored = ok(env.call("POST", "/link/set", {"linkId": link_id, "expire": {"durationSec": 3600}, "timeZone": "+09"}))["link"]
    check(restored["state"] == "active" and [(one["state"], one["why"]) for one in restored["stateHistory"]][-1] == ("active", "restored") and restored["timeExpire"] != link["timeExpire"],
          f"a new validity restores it: {restored['stateHistory'][-1]}")
    check(env.scheduler.time_by_link_id.get(link_id, 0) > time_expire_ms, "with a schedule at its new end")
    check(ok(env.visit("GET", "/link", token=token))["link"]["permission"] == "write", "served again, with the permission set meanwhile")
    permanent = ok(env.call("POST", "/link/set", {"linkId": link_id, "expire": None}))["link"]
    check(permanent["timeExpire"] is None and permanent["state"] == "active" and link_id not in env.scheduler.time_by_link_id, "expire: null makes it permanent: no end, no schedule")
    env.clock_move(4000)
    ok(env.visit("GET", "/link", token=token), "served long after")
    same = ok(env.call("POST", "/link/set", {"linkId": link_id, "permission": "write"}))["link"]
    check(same["timeChanged"] == permanent["timeChanged"], "a set that changes nothing writes nothing")
    refused(env.call("POST", "/link/set", {"linkId": link_id, "expire": {"durationSec": 10}}), -1, 400, "a validity out of its bounds")
    refused(env.call("POST", "/link/set", {"linkId": link_id, "permission": "all"}), -1, 400, "a permission that is none")

    step("links: a link whose time passed before anything wrote it: a new validity writes both")
    late = link_create(env, drive, expire={"durationSec": 60})
    env.clock_move(120)
    restored = ok(env.call("POST", "/link/set", {"linkId": late["linkId"], "expire": None}))["link"]
    check([(one["state"], one["why"]) for one in restored["stateHistory"]] == [("active", "issued"), ("expired", "timePassed"), ("active", "restored")]
          and restored["stateHistory"][1]["time"] == late["timeExpire"], "expired at the time it passed, then restored")
    ok(env.call("POST", "/link/remove", {"linkId": late["linkId"]}))
    return link_id


def flow_revoke(env, drive, link_read, link_write, link_id_kept):
    step("links: revoking, removing, the count")
    token = link_read["token"]
    revoked = ok(env.call("POST", "/link/revoke", {"linkId": link_read["linkId"], "timeZone": "+09"}))["link"]
    check(revoked["state"] == "revoked" and [(one["state"], one["why"]) for one in revoked["stateHistory"]][-1] == ("revoked", "revoked"), "revoked, said in its history")
    refused(env.visit("GET", "/link", token=token), -8, 403, "the next request of a visitor", reason="linkRevoked")
    refused(env.visit("GET", "/partition/get", token=token), -8, 403, "every route", reason="linkRevoked")
    check(ok(env.call("POST", "/link/revoke", {"linkId": link_read["linkId"]}))["link"] == revoked, "revoked again: answered as it is")
    refused(env.call("POST", "/link/set", {"linkId": link_read["linkId"], "expire": None}), -1, 400, "a revoked link is not restored")

    held_list = [one for one in ok(env.call("GET", "/link/list"))["linkList"] if one["state"] != "revoked"]
    made_list = [link_create(env, drive) for _index in range(LINK_COUNT_MAX_TEST - len(held_list))]
    refused(env.call("POST", "/link/create", {"space": SPACE, "ownerRef": OWNER_REF, "partition": PARTITION, "canvas": "c1", "permission": "read", "expire": None}),
            -10, 413, f"more than {LINK_COUNT_MAX_TEST} links that are not revoked", limit="linkCountMax")
    listed = ok(env.call("GET", "/link/list"))["linkList"]
    check([one["linkId"] for one in listed][:len(made_list)] == [one["linkId"] for one in reversed(made_list)], "link/list is newest first")
    check(ok(env.call("GET", "/link/list", {"canvas": "c2"})) == {"linkList": []} and len(ok(env.call("GET", "/link/list", {"canvas": "c1", "space": SPACE, "ownerRef": OWNER_REF, "partition": PARTITION}))["linkList"]) == len(listed),
          "narrowed by the canvas, the space, the drive")
    for one in made_list:
        check(ok(env.call("POST", "/link/remove", {"linkId": one["linkId"]})) == {}, "an active link removed: revoked first, then forgotten")
    refused(env.visit("GET", "/link", token=made_list[0]["token"]), -8, 403, "its token is no link's any more", reason="linkUnknown")
    refused(env.call("GET", "/link/get", {"linkId": made_list[0]["linkId"]}), -3, 404, "nor is it read")
    ok(env.call("POST", "/link/remove", {"linkId": link_read["linkId"]}), "a revoked link removed")
    remaining = sorted(one["linkId"] for one in ok(env.call("GET", "/link/list"))["linkList"])
    check(remaining == sorted([link_write["linkId"], link_id_kept]), "the others stay")
    row_left_list = [key for key in env.db.row_by_key if link_read["linkId"] in key[0] or any(one["linkId"] in key[0] for one in made_list)]
    check(row_left_list == [], "nothing of a removed link is left in the table")


def flow_unavailable(env, drive, link_write):
    token = link_write["token"]
    step("links: what a link shows is gone, or its owner is not served")
    env.profile_set("a", {"status": "disabled"})
    refused(env.visit("GET", "/partition/get", token=token), -8, 403, "the owner's account disabled", reason="linkUnavailable")
    env.profile_set("a", {"status": "active"})
    ok(env.visit("GET", "/partition/get", token=token), "served again once it is active")

    canvas2 = link_create(env, drive, canvas="c2")
    env.owner("POST", "/item/delete", drive.args(itemId=drive.item_id_by_key["c2"], isRecordRemoved=True))
    refused(env.visit("GET", "/partition/get", token=canvas2["token"]), -8, 403, "its canvas removed by the owner", reason="linkUnavailable")
    check(ok(env.visit("GET", "/link", token=canvas2["token"]))["link"]["state"] == "active", "the link itself is still read")
    env.owner("POST", "/partition/delete", drive.args())
    refused(env.visit("GET", "/partition/get", token=token), -8, 403, "its drive marked deleted", reason="linkUnavailable")
    env.owner("POST", "/partition/restore", drive.args())
    ok(env.visit("GET", "/partition/get", token=token), "restored: served")
    while env.owner("POST", "/partition/delete", drive.args(isPurged=True)):
        pass
    refused(env.visit("GET", "/partition/get", token=token), -8, 403, "its drive removed for good", reason="linkUnavailable")
    refused(env.visit("POST", "/item/create", {"lang": "", "dataBase64": "eA==", "record": {"key": "b", "kind": "blob"}}, token=token), -8, 403, "a write too", reason="linkUnavailable")
    for one in ok(env.call("GET", "/link/list"))["linkList"]:
        ok(env.call("POST", "/link/remove", {"linkId": one["linkId"]}))
    check(env.db.row_by_key == {} and env.scheduler.time_by_link_id == {}, "every link removed: the table and the scheduler hold nothing")


def flow_door(env, drive):
    """the handler of the lambda over the services of the flow: the paths
    /link/... and /v/..., and the event of a schedule."""
    step("links: the lambda handler: /link/..., /v/..., the event of a schedule")
    import lambda_function

    held = lambda_function._service, lambda_function._links
    lambda_function._service, lambda_function._links = env.share, env.links
    try:
        def handler(event):
            response = lambda_function.lambda_handler(event, None)
            answer = json.loads(response["body"])
            problem = envelope_problem_get(response["statusCode"], answer)
            if problem:
                raise TestFail(f"the event {event} is not answered as {{ code, message, data }}: {problem}: {answer}")
            return response["statusCode"], answer

        def event_build(method, path, body=None, claims=None, header_dict=None, query=None):
            event = {"requestContext": {"http": {"method": method}}, "rawPath": path, "headers": header_dict or {}}
            if claims is not None:
                event["requestContext"]["authorizer"] = {"jwt": {"claims": claims}}
            if body is not None:
                event["body"] = json.dumps(body)
            if query is not None:
                event["queryStringParameters"] = query
            return event

        claims = env.claims_by_user["a"]
        status, answer = handler(event_build("POST", "/link/create", {"space": drive.space, "ownerRef": OWNER_REF, "partition": PARTITION, "canvas": "c1", "permission": "read", "expire": {"durationSec": 60}}, claims))
        check(status == 200 and answer["data"]["link"]["state"] == "active", "POST /link/create with the claims of the authorizer")
        link = answer["data"]["link"]
        status, answer = handler(event_build("GET", "/v/status"))
        check(status == 200 and answer["data"]["auth"] == {"kind": "link"}, "GET /v/status without a token")
        status, answer = handler(event_build("GET", "/v/link", header_dict={"Authorization": f"Bearer {link['token']}"}))
        check(status == 200 and answer["data"]["link"]["canvas"] == "c1", "GET /v/link with the token of the link in the Authorization header")
        status, answer = handler(event_build("GET", "/v/partition/get", header_dict={"authorization": f"Bearer {link['token']}", "X-Client-Instance-Id": INSTANCE_VISITOR}, query={"revisionKnown": "0"}))
        check(status == 200 and answer["data"]["isSame"] is False, "GET /v/partition/get, the client instance handed on")
        status, answer = handler(event_build("GET", "/v/link"))
        check(status == 401 and answer["code"] == -7, "the door without a token: -7 / http 401, in the response format")
        status, answer = handler(event_build("POST", "/v/item/create", header_dict={"authorization": f"Bearer {link['token']}"}))
        check(status == 403 and answer["data"]["reason"] == "readOnly", "a write through a link of permission read")
        status, answer = handler({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/v/item/create", "body": "{not json"})
        check(status == 400 and answer["code"] == -1, "a body that is not json: -1 / http 400")
        status, answer = handler(event_build("GET", "/share/list", claims=claims))
        check(status == 200 and answer["data"] == {"shareList": []}, "the share routes are answered as before")
        env.clock_move(61)
        answer = lambda_function.lambda_handler(env.scheduler.fire(link["linkId"]), None)
        check(answer == {"code": 0, "data": {"isWritten": True}}, "the event of a schedule is answered with the answer itself")
        status, answer = handler(event_build("POST", "/link/remove", {"linkId": link["linkId"]}, claims))
        check(status == 200, "POST /link/remove")
        lambda_function._links = None
        status, answer = handler(event_build("GET", "/v/status"))
        check(status == 404 and answer["code"] == -3, "a deployment without the links: their routes are -3")
        check(lambda_function.lambda_handler({"kind": "linkExpire", "linkId": "x", "timeExpireMs": 1}, None)["code"] == -3, "and the event of a schedule too")
    finally:
        lambda_function._service, lambda_function._links = held


def flow_scope_pure():
    """the rules of the scope on their own (backend/link_scope.py)."""
    step("links: the scope, pure")
    import link_scope

    record_list = [
        {"key": "c1", "kind": "canvas", "itemId": "i1"}, {"key": "h1", "kind": "holder", "itemId": "i2"},
        {"key": "f1", "kind": "file", "itemId": "i3"}, {"key": "b1", "kind": "blob", "itemId": "i4"},
    ]
    data_by_key = {"h1": {"kind": "box", "canvas": "c1"}, "f1": {"holder": "h1", "stored": {"blobList": ["b1", "b-missing"]}}}
    scope = link_scope.scope_build(record_list, data_by_key, "c1")
    check(scope.key_set == {"c1", "h1", "f1", "b1"}, "an upload in a holder lies where the holder lies; a blob that is not there is not counted")
    check(link_scope.scope_build(record_list, data_by_key, "h1") is None and link_scope.scope_build(record_list, data_by_key, "c9") is None,
          "no scope for a key that is no canvas")
    check(link_scope.yaml_read("- a") == {} and link_scope.yaml_read("a: [") == {} and link_scope.yaml_read(None) == {} and link_scope.yaml_read("a: 1") == {"a": 1},
          "a yaml that is none reads as nothing")
    check(link_scope.upload_blob_key_list("folder", {"mode": "zip", "stored": {"blobList": [{"key": "z"}]}, "entryList": [{"stored": {"blobList": ["no"]}}]}) == ["z"],
          "a zipped folder names the blobs of its stored, not of an entry list")

    record_list = record_list + [
        {"key": "t1", "kind": "holder", "itemId": "i5"}, {"key": "o1", "kind": "holder", "itemId": "i6"}, {"key": "f2", "kind": "file", "itemId": "i7"},
        {"key": "b2", "kind": "blob", "itemId": "i8"}, {"key": "f3", "kind": "file", "itemId": "i9"}, {"key": "b3", "kind": "blob", "itemId": "i10"},
        {"key": "c2", "kind": "canvas", "itemId": "i11"}, {"key": "t2", "kind": "holder", "itemId": "i12"}, {"key": "f4", "kind": "file", "itemId": "i13"},
        {"key": "b4", "kind": "blob", "itemId": "i14"},
    ]
    data_by_key = dict(data_by_key, **{
        "t1": {"kind": "tunnel", "canvas": "c1"}, "o1": {"kind": "otp", "canvas": "c1"},
        "f2": {"holder": "t1", "tunnel": "t1", "stored": {"blobList": ["b2"]}, "preview": {"blobKey": "b3"}},
        "f3": {"canvas": "c1", "cipher": {"id": "x"}, "stored": {"blobList": ["b3"]}},
        "t2": {"kind": "tunnel", "canvas": "c2"}, "f4": {"canvas": "c1", "holder": "t2", "tunnel": "t2", "stored": {"blobList": ["b4"]}},
    })
    scope = link_scope.scope_build(record_list, data_by_key, "c1")
    check(scope.key_set == {"c1", "h1", "f1", "b1", "t1", "o1", "f2", "b2", "f3", "b3"},
          "the holders that seal and the sealed uploads of a canvas are of its scope with their bytes; those of another canvas are not")
    for kind in link_scope.HOLDER_KIND_LIST:
        link_scope.create_check(scope, "holder", {"kind": kind, "canvas": "c1"}, set())
    check(link_scope.HOLDER_KIND_LIST == ("box", "single", "type", "tunnel", "otp"), "a holder of each of the five kinds may be made on the canvas")
    for name in link_scope.SEAL_KEY_LIST:
        link_scope.create_check(scope, "file", {"canvas": "c1", name: "t1", "stored": {"blobList": ["b2"]}}, set())
        try:
            link_scope.create_check(scope, "card", {"canvas": "c1", name: "t1"}, set())
            is_refused = False
        except link_scope.ScopeError as error:
            is_refused = error.code == -8
        check(is_refused, f"an upload may have {name}, a card never")
    try:
        link_scope.create_check(scope, "file", {"canvas": "c1", "tunnel": "t1", "stored": {"blobList": ["b4"]}}, set())
        is_refused = False
    except link_scope.ScopeError as error:
        is_refused = error.code == -8
    check(is_refused, "a sealed upload names the bytes of the scope only, as any other")

    # lines: those of the canvas are of its scope; a line ends at a thing of it, a thing gone a moment
    # ago, or a free place
    record_list = record_list + [{"key": "l1", "kind": "line", "itemId": "i15"}, {"key": "l2", "kind": "line", "itemId": "i16"}]
    data_by_key = dict(data_by_key, l1={"canvas": "c1", "from": {"key": "h1"}, "to": {"key": "f1"}}, l2={"canvas": "c2", "from": {"key": "t2"}, "to": {"place": {"x": 0, "y": 0}}})
    scope = link_scope.scope_build(record_list, data_by_key, "c1")
    check("l1" in scope.key_set and "l2" not in scope.key_set, "a line of the canvas is of its scope, one of another canvas is not")
    link_scope.create_check(scope, "line", {"canvas": "c1", "from": {"key": "f2", "handle": "top"}, "to": {"key": "gone-a-moment-ago"}}, set())
    for data, text in [
        ({"canvas": "c1", "from": {"key": "t2"}, "to": {"key": "h1"}}, "an end at a holder of another canvas"),
        ({"canvas": "c1", "from": {"key": "b1"}, "to": {"key": "h1"}}, "an end at bytes"),
        ({"canvas": "c2", "from": {"key": "t2"}, "to": {"place": {"x": 1, "y": 1}}}, "a line of another canvas"),
    ]:
        try:
            link_scope.create_check(scope, "line", data, set())
            is_refused = False
        except link_scope.ScopeError as error:
            is_refused = error.code == -8
        check(is_refused, f"a line refused: {text}")
    try:
        link_scope.update_check(scope, {"key": "l2", "kind": "line", "itemId": "i16"}, {"canvas": "c1", "from": {"key": "h1"}, "to": {"key": "f1"}}, {}, set())
        is_refused = False
    except link_scope.ScopeError as error:
        is_refused = error.code == -8
    check(is_refused, "a line of another canvas is not rewritten through the link, not even onto its canvas")


def flow_unscheduled():
    """a deployment whose schedule group is not made: nothing is scheduled,
    and a link expires by the clock all the same."""
    step("links: a deployment without the schedule group")
    env = LinkEnvLocal(is_scheduled=False)
    drive = Drive(env)
    drive.thing("canvas", "c1", {"rank": "a"}, "Main")
    link = link_create(env, drive, expire={"durationSec": 60})
    check(env.scheduler.call_list == [] and link["timeExpire"] is not None, "a link with an end is issued, and no schedule is made")
    ok(env.visit("GET", "/partition/get", token=link["token"]), "served while its time lasts")
    env.clock_move(61)
    refused(env.visit("GET", "/partition/get", token=link["token"]), -8, 403, "its time passed: refused", reason="linkExpired")
    restored = ok(env.call("POST", "/link/set", {"linkId": link["linkId"], "expire": {"durationSec": 3600}}))["link"]
    check([(one["state"], one["why"]) for one in restored["stateHistory"]] == [("active", "issued"), ("expired", "timePassed"), ("active", "restored")],
          "a new validity writes the expiry into its history, then restores it")
    ok(env.call("POST", "/link/remove", {"linkId": link["linkId"]}))
    check(env.scheduler.call_list == [], "revoking and removing ask no scheduler either")


def flow_link_local():
    flow_scope_pure()
    env = LinkEnvLocal()
    drive = drive_make(env)
    link_read = flow_owner(env, drive)
    flow_visit_read(env, drive, link_read)
    link_write = flow_visit_write(env, drive)
    flow_visit_upload(env, drive, link_write)
    link_id_kept = flow_expiry(env, drive)
    flow_revoke(env, drive, link_read, link_write, link_id_kept)
    flow_door(env, drive)
    flow_unavailable(env, drive, link_write)
    flow_unscheduled()


# ------------------------------------------------------- the deployed service
#
# test.py link: the public links of the DEPLOYED service over https, as a page
# and a visitor reach them, with a throwaway account of the user pool (made
# and removed here, with everything it made: its links, its space at the
# storage service, its rows of the user table). what takes a while on aws is
# waited for: a link issued for a minute expires by the clock, and where the
# deployment has its schedule group, the schedule writes it into the history
# and deletes itself.

GROUP_LIVE_LIST = ["doc-storage", "asset-service"]
EXPIRE_WAIT_SEC = 150


def http_json(method, url, args=None, header_dict=None):
    """one request -> (http status, the body as json, or the text when it is none)."""
    from urllib.error import HTTPError
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    header_dict = dict(header_dict or {})
    data = None
    if method == "GET":
        query = urlencode({key: value for key, value in (args or {}).items() if value is not None})
        url = f"{url}?{query}" if query else url
    else:
        data = json.dumps(args or {}).encode("utf-8")
        header_dict["Content-Type"] = "application/json"
    request = Request(url, data=data, method=method, headers=header_dict)
    try:
        with urlopen(request, timeout=40) as response:
            status, body = response.status, response.read()
    except HTTPError as error:
        status, body = error.code, error.read()
    try:
        return status, json.loads(body)
    except ValueError:
        return status, body.decode("utf-8", "replace")


def flow_link_live(config):
    import yaml as yaml_module
    from aws_utils import aws_client_make, timestamp_resource_make
    from aws_utils.cognito_person_util import cognito_public_call, pool_user_make, session_start, user_rows_delete

    dir_project = DIR_SELF.parent
    cognito_gen = yaml_module.safe_load((dir_project / "_0_auth_cognito" / "config_gen.yaml").read_text())
    cognito_config = aws_utils_config_load(dir_project / "_0_auth_cognito")
    storage_gen = yaml_module.safe_load((dir_project / "_doc_page_storage" / "config_gen.yaml").read_text())["doc_page_storage"]
    share_gen = yaml_module.safe_load((DIR_SELF / "config_gen.yaml").read_text())
    link_page = share_gen["link_page"]
    share_gen = share_gen["share"]
    url_storage, url_share = storage_gen["api_endpoint"], share_gen["api_endpoint"]
    provider = cognito_gen["auth_provider"]
    ctx = {
        "region": provider["region"], "client_id": provider["clientId"], "pool_id": provider["userPoolId"],
        "cognito": aws_client_make(config, "cognito-idp"),
    }
    dynamodb = aws_client_make(config, "dynamodb")
    table_user = cognito_gen["user_table"]["table_name"]
    space = "link-live"
    owner_ref = "frontend:w6linklive00"

    step("link (deployed): a throwaway account, in the groups doc-storage and asset-service")
    username = f"{cognito_config['name_prefix']}-temp-{timestamp_resource_make()}"
    user = pool_user_make(ctx, username, GROUP_LIVE_LIST)
    link_id_list = []
    state = {"token": None}

    def bearer():
        return {"Authorization": f"Bearer {state['token']}"}

    def storage(method, path, args=None):
        status, answer = http_json(method, f"{url_storage}{path}", dict(args or {}, space=space) if path != "/status" else args, bearer())
        if status != 200 or not isinstance(answer, dict) or answer.get("code") != 0:
            raise TestFail(f"the storage service refused {method} {path}: http {status} {answer}")
        return answer.get("data") or {}

    def share(method, path, args=None, token=True):
        status, answer = http_json(method, f"{url_share}{path}", args, bearer() if token else {})
        problem = envelope_problem_get(status, answer)
        if problem:
            raise TestFail(f"{method} {path} is not answered as {{ code, message, data }}: {problem}: {answer}")
        return status, answer

    def visit(method, path, args=None, token=None):
        header_dict = {"X-Client-Instance-Id": INSTANCE_VISITOR}
        if token:
            header_dict["Authorization"] = f"Bearer {token}"
        status, answer = http_json(method, f"{url_share}/v{path}", args, header_dict)
        problem = envelope_problem_get(status, answer)
        if problem:
            raise TestFail(f"{method} /v{path} is not answered as {{ code, message, data }}: {problem}: {answer}")
        return status, answer

    try:
        answer = session_start(ctx, user)
        check("AuthenticationResult" in answer, f"it signs in: {username}")
        state["token"] = user["token"]["AccessToken"]

        step("link (deployed): a drive at the storage service: a canvas with an upload and a sealed one in a tunnel, another canvas")
        partition_id = storage("POST", "/partition/create", {"ownerRef": owner_ref, "ownerTypeId": OWNER_TYPE_ID, "partition": PARTITION})["partition"]["partitionId"]

        def thing(kind, key, data, name=None):
            record = dict({"key": key, "kind": kind}, **({"name": name} if name else {}))
            return storage("POST", "/item/create", {"partitionId": partition_id, "lang": "yaml", "text": yaml.safe_dump(data), "groupPath": kind, "owner": {"ref": owner_ref}, "record": record})

        def blob(key, data):
            return storage("POST", "/item/create", {"partitionId": partition_id, "lang": "", "dataBase64": base64.b64encode(data).decode(), "contentType": "application/octet-stream",
                                                    "groupPath": "blob", "owner": {"ref": owner_ref}, "record": {"key": key, "kind": "blob"}})

        thing("canvas", "c1", {"rank": "a"}, "Main")
        thing("canvas", "c2", {"rank": "b"}, "Other")
        thing("holder", "t1", {"kind": "tunnel", "canvas": "c1", "check": "x"}, "Tunnel")
        blob("f1-b", b"\xff\x00live bytes")
        thing("file", "f1", {"fileName": "live.bin", "size": 12, "canvas": "c1", "place": {"x": 1, "y": 2}, "stored": {"size": 12, "blobList": [{"key": "f1-b", "size": 12}]}}, "live.bin")
        blob("f2-b", b"\xff\x00sealed")
        thing("file", "f2", {"fileName": "sealed.bin", "size": 8, "canvas": "c1", "holder": "t1", "tunnel": "t1", "stored": {"size": 8, "blobList": [{"key": "f2-b", "size": 8}]}}, "sealed.bin")
        blob("f3-b", b"\xff\x00other")
        made_other = thing("file", "f3", {"fileName": "other.bin", "size": 7, "canvas": "c2", "stored": {"size": 7, "blobList": [{"key": "f3-b", "size": 7}]}}, "other.bin")
        check(len(storage("GET", "/partition/get", {"partitionId": partition_id})["recordList"]) == 9, "9 records in the owner's partition")

        step("link (deployed): the owner's routes")
        status, answer = share("GET", "/status", token=False)
        check(status == 200 and "link" in answer["data"] and answer["data"]["link"]["limit"]["linkCountMax"] > 0, f"GET /status says the links: {answer['data'].get('link')}")
        create_args = {"space": space, "ownerRef": owner_ref, "partition": PARTITION, "canvas": "c1", "permission": "write", "expire": None, "timeZone": "+09"}
        status, answer = http_json("POST", f"{url_share}/link/create", create_args)
        check(status == 401, f"no token: http 401, by the authorizer of api gateway: {answer}")
        status, answer = share("POST", "/link/create", dict(create_args, canvas="c9"))
        check(status == 404 and answer["code"] == -3, "a canvas that is not there: -3")
        time_start = time.time()
        status, answer = share("POST", "/link/create", create_args)
        check(status == 200 and answer["data"]["link"]["state"] == "active", f"a link issued in {time.time() - time_start:.1f} sec: no aws resource is made for it")
        link = answer["data"]["link"]
        link_id_list.append(link["linkId"])
        check(link["url"] == f"{share_gen['link_url']}?link={link['token']}", f"its url is the link page of the deployment: {share_gen['link_url']}?link=…")
        status, answer = share("GET", "/link/list", {"canvas": "c1"})
        check(status == 200 and [one["linkId"] for one in answer["data"]["linkList"]] == [link["linkId"]], "link/list of the canvas")

        step("link (deployed): the visitor door, over https, without an account")
        token = link["token"]
        status, answer = visit("GET", "/status")
        check(status == 200 and answer["data"]["auth"] == {"kind": "link"} and "upload" in answer["data"]["apiSetList"], f"/v/status: {answer['data']['apiSetList']}")
        status, answer = visit("GET", "/link")
        check(status == 401 and answer["code"] == -7, "no token: -7 / 401, in the response format")
        status, answer = visit("GET", "/link", token=token)
        check(status == 200 and answer["data"]["link"] == {"canvas": "c1", "permission": "write", "state": "active", "timeExpire": None}, "/v/link")
        status, answer = visit("GET", "/partition/list", token=token)
        check(status == 200 and answer["data"]["partitionList"][0]["ownerRef"] == f"frontend:{link_page['drive_object_id']}" and answer["data"]["partitionList"][0]["partition"] == "cloud",
              "the partition named as the link page names it (the drive of config_gen.yaml link_page)")
        status, answer = visit("GET", "/partition/get", token=token)
        index = answer["data"]
        key_list = sorted(record["key"] for record in index["recordList"])
        check(status == 200 and key_list == ["c1", "f1", "f1-b", "f2", "f2-b", "t1"], f"the index holds the canvas and what lies on it, the tunnel and what is sealed in it too: {key_list}")
        check(all("eventList" not in item for item in index["itemList"]), "no item says its events")
        time_start = time.time()
        status, answer = visit("GET", "/partition/get", {"revisionKnown": index["partition"]["revision"]}, token=token)
        check(status == 200 and answer["data"]["isSame"] is True, f"with the revision known: isSame, in {time.time() - time_start:.2f} sec")
        item_by_key = {record["key"]: record["itemId"] for record in index["recordList"]}
        status, answer = visit("POST", "/item/get/list", {"requestList": [
            {"itemId": item_by_key["f1-b"], "versionId": ""}, {"itemId": made_other["item"]["itemId"], "versionId": ""}, {"itemId": item_by_key["f2-b"], "versionId": ""},
        ]}, token=token)
        check(status == 200 and [one["code"] for one in answer["data"]["answerList"]] == [0, -3, 0]
              and base64.b64decode(answer["data"]["answerList"][0]["data"]["version"]["dataBase64"]) == b"\xff\x00live bytes", "its bytes read; a thing of another canvas: -3")
        check(base64.b64decode(answer["data"]["answerList"][2]["data"]["version"]["dataBase64"]) == b"\xff\x00sealed", "the bytes of the sealed upload read as they are kept (ciphertext)")

        made_blob, made_file, _descriptor = None, None, None
        status, answer = visit("POST", "/item/create", {"lang": "", "dataBase64": base64.b64encode(b"\xff\x00visitor").decode(), "contentType": "application/octet-stream", "groupPath": "blob", "record": {"key": "blob-1", "kind": "blob"}}, token=token)
        check(status == 200 and answer["data"]["record"]["key"] != "blob-1", f"a blob made through the door, its key the door's: {answer.get('data', {}).get('record', {}).get('key')}")
        made_blob = answer["data"]
        descriptor = {"fileName": "visitor.bin", "size": 9, "canvas": "c1", "place": {"x": 10, "y": 20}, "stored": {"size": 9, "blobList": [{"key": made_blob["record"]["key"], "size": 9}]}}
        status, answer = visit("POST", "/item/create", {"lang": "yaml", "text": yaml.safe_dump(descriptor), "groupPath": "entry", "record": {"key": "file-1", "kind": "file", "name": "visitor.bin"}, "timeZone": "+09"}, token=token)
        check(status == 200 and answer["data"]["item"]["timeCreated"].endswith("+09"), "an upload naming it")
        made_file = answer["data"]
        status, answer = visit("POST", "/item/update", {"itemId": made_file["item"]["itemId"], "hashBase": made_file["version"]["hash"], "text": yaml.safe_dump(dict(descriptor, place={"x": 99, "y": 98}))}, token=token)
        check(status == 200, "moved")
        status, answer = visit("POST", "/item/update", {"itemId": made_file["item"]["itemId"], "hashBase": answer["data"]["version"]["hash"], "text": yaml.safe_dump(dict(descriptor, canvas="c2"))}, token=token)
        check(status == 403 and answer["data"]["reason"] == "outsideLink", "onto another canvas: -8 outsideLink")
        status, answer = visit("POST", "/item/create", {"lang": "yaml", "text": yaml.safe_dump(dict(descriptor, holder="t1", tunnel="t1")), "record": {"key": "x", "kind": "file"}}, token=token)
        check(status == 200 and answer["data"]["record"]["kind"] == "file", "a sealed upload, in the tunnel: made")
        made_sealed = answer["data"]
        status, answer = visit("POST", "/item/create", {"lang": "yaml", "text": yaml.safe_dump({"kind": "otp", "canvas": "c1"}), "record": {"key": "x", "kind": "holder"}}, token=token)
        check(status == 200 and answer["data"]["record"]["kind"] == "holder", "a holder that seals (otp): made")
        made_holder = answer["data"]
        status, answer = visit("POST", "/item/create", {"lang": "yaml", "text": yaml.safe_dump(dict(descriptor, canvas="c2", tunnel="t1")), "record": {"key": "x", "kind": "file"}}, token=token)
        check(status == 403 and answer["data"]["reason"] == "outsideLink", "a sealed upload on another canvas: -8 outsideLink")
        status, answer = visit("GET", "/partition/get", token=token)
        check(status == 200 and {made_sealed["record"]["key"], made_holder["record"]["key"]} <= {record["key"] for record in answer["data"]["recordList"]},
              "both are in the index of the link")
        status, answer = visit("POST", "/record/set", {"key": made_file["record"]["key"], "name": "renamed.bin"}, token=token)
        check(status == 200 and answer["data"]["record"]["name"] == "renamed.bin", "renamed")
        owner_index = storage("GET", "/partition/get", {"partitionId": partition_id})
        owner_item = next(item for item in owner_index["itemList"] if item["itemId"] == made_file["item"]["itemId"])
        check(owner_item["owner"]["ref"] == owner_ref and len(owner_index["recordList"]) == 13, "the owner's drive holds what the visitor put, owned by the owner's drive")

        data = bytes(range(256)) * 24
        status, answer = visit("POST", "/data/upload/begin", {"size": len(data), "contentType": "application/octet-stream"}, token=token)
        check(status == 200, "a signed url to PUT larger bytes to")
        from urllib.request import Request, urlopen
        with urlopen(Request(answer["data"]["url"], data=data, method="PUT", headers=answer["data"]["headerMap"]), timeout=40) as response:
            check(response.status == 200, "the bytes PUT to s3")
        status, answer2 = visit("POST", "/item/create", {"lang": "", "uploadId": answer["data"]["uploadId"], "contentType": "application/octet-stream", "record": {"key": "b", "kind": "blob"}}, token=token)
        check(status == 200 and answer2["data"]["version"]["size"] == len(data), "a blob made of them")
        status, answer = visit("POST", "/item/delete", {"itemId": answer2["data"]["item"]["itemId"], "isRecordRemoved": True}, token=token)
        check(status == 200, "and removed again")
        status, answer = visit("POST", "/item/delete", {"itemId": made_file["item"]["itemId"], "isRecordRemoved": True}, token=token)
        check(status == 200, "the upload removed")
        status, answer = visit("POST", "/item/delete", {"itemId": made_sealed["item"]["itemId"], "isRecordRemoved": True}, token=token)
        check(status == 200, "the sealed upload removed")
        status, answer = visit("POST", "/item/delete", {"itemId": made_holder["item"]["itemId"], "isRecordRemoved": True}, token=token)
        check(status == 200, "the holder that seals removed")
        status, answer = visit("POST", "/item/delete", {"itemId": made_blob["item"]["itemId"], "isRecordRemoved": True}, token=token)
        check(status == 200, "then its bytes")

        step("link (deployed): permission and validity")
        status, answer = share("POST", "/link/set", {"linkId": link["linkId"], "permission": "read"})
        check(status == 200 and answer["data"]["link"]["permission"] == "read", "set to read")
        status, answer = visit("POST", "/record/set", {"key": "f1", "name": "x"}, token=token)
        check(status == 403 and answer["data"]["reason"] == "readOnly", "the next write of a visitor: -8 readOnly")
        status, answer = share("POST", "/link/set", {"linkId": link["linkId"], "expire": {"durationSec": 60}, "timeZone": "+09"})
        time_expire = answer["data"]["link"]["timeExpire"]
        check(status == 200 and time_expire and time_expire.endswith("+09"), f"a validity of a minute: until {time_expire}")
        time_set = time.time()
        status, answer = visit("GET", "/link", token=token)
        check(status == 200, "served while it lasts")
        print("  waiting for the minute to pass...")
        time.sleep(max(0, 62 - (time.time() - time_set)))
        status, answer = visit("GET", "/partition/get", token=token)
        check(status == 403 and answer["data"]["reason"] == "linkExpired" and answer["data"]["timeExpire"] == time_expire, "its time passed: -8 linkExpired, at once")
        status, answer = share("GET", "/link/get", {"linkId": link["linkId"]})
        check(status == 200 and answer["data"]["link"]["state"] == "expired", "the owner reads it expired")
        if share_gen.get("is_link_scheduled"):
            is_written = False
            while time.time() - time_set < EXPIRE_WAIT_SEC and not is_written:
                status, answer = share("GET", "/link/get", {"linkId": link["linkId"]})
                is_written = [(one["state"], one["why"]) for one in answer["data"]["link"]["stateHistory"]][-1] == ("expired", "timePassed")
                if not is_written:
                    time.sleep(5)
            check(is_written, f"the schedule wrote expired into its history ({time.time() - time_set:.0f} sec after the validity was set)")
        else:
            print("  (this deployment has no schedule group yet: the history is written when the link is next set)")
        status, answer = share("POST", "/link/set", {"linkId": link["linkId"], "expire": None})
        history = [(one["state"], one["why"]) for one in answer["data"]["link"]["stateHistory"]]
        check(status == 200 and answer["data"]["link"]["state"] == "active" and history[-2:] == [("expired", "timePassed"), ("active", "restored")], f"made permanent: restored, its history: {history}")
        status, answer = visit("GET", "/link", token=token)
        check(status == 200 and answer["data"]["link"]["timeExpire"] is None, "served again")

        step("link (deployed): revoked")
        time_start = time.time()
        status, answer = share("POST", "/link/revoke", {"linkId": link["linkId"]})
        check(status == 200 and answer["data"]["link"]["state"] == "revoked", f"revoked in {time.time() - time_start:.1f} sec")
        status, answer = visit("GET", "/partition/get", token=token)
        check(status == 403 and answer["data"]["reason"] == "linkRevoked", "the next request of a visitor: -8 linkRevoked")
        status, answer = share("POST", "/link/remove", {"linkId": link["linkId"]})
        check(status == 200, "and forgotten")
        link_id_list.remove(link["linkId"])
        status, answer = visit("GET", "/link", token=token)
        check(status == 403 and answer["data"]["reason"] == "linkUnknown", "its token is no link's any more")
    finally:
        step("link (deployed): everything the account made is removed")
        if state["token"]:
            for link_id in link_id_list:
                http_json("POST", f"{url_share}/link/remove", {"linkId": link_id}, bearer())
            for _attempt in range(20):
                status, answer = http_json("POST", f"{url_storage}/space/delete", {"space": space, "isPurged": True}, bearer())
                if status != 200 or not (answer.get("data") or {}).get("space"):
                    break
            print(f"  the space {space} purged: http {status}")
            status, answer = http_json("GET", f"{url_share}/link/list", None, bearer())
            print(f"  links left: {len((answer.get('data') or {}).get('linkList') or []) if isinstance(answer, dict) else answer}")
            try:
                cognito_public_call(ctx["region"], "DeleteUser", {"AccessToken": state["token"]})
                print(f"  the account removed itself: {username}")
            except Exception as error:  # the deploying iam user removes it instead
                print(f"  the account could not remove itself ({error}): deleted by the deploying iam user")
                ctx["cognito"].admin_delete_user(UserPoolId=ctx["pool_id"], Username=username)
        else:
            ctx["cognito"].admin_delete_user(UserPoolId=ctx["pool_id"], Username=username)
        user_rows_delete(dynamodb, table_user, user["sub"])


def aws_utils_config_load(dir_sub):
    import aws_utils

    return aws_utils.config_load(dir_sub)
