# in-memory stand-ins of the bucket and of cloudfront of the share service,
# with the same calls as backend/share_s3.Bucket and
# backend/share_cloudfront.CloudFront. the local test (test.py local) runs
# the whole service on them, so every route and every state is exercised
# without aws, cloudfront's minutes included (deploy_finish stands for them).

import copy
import json
import secrets
import string
import threading

from share_cloudfront import CODE_NO_SUCH_DISTRIBUTION, STATUS_DEPLOYED, CloudFrontError

URL_PREFIX = "memory://"


class MemoryBucket:
    """a signed url is memory://put/{key}?{n}; url_put_send below stands for
    the browser using it."""

    def __init__(self):
        self.object_by_key = {}
        self.signed_by_url = {}
        self.lock = threading.Lock()

    def head(self, key):
        with self.lock:
            one = self.object_by_key.get(key)
            return len(one["data"]) if one else None

    def size_by_key(self, prefix):
        with self.lock:
            return {key: len(one["data"]) for key, one in self.object_by_key.items() if key.startswith(prefix)}

    def key_list(self, prefix):
        return sorted(self.size_by_key(prefix))

    def json_get(self, key):
        with self.lock:
            one = self.object_by_key.get(key)
            return json.loads(one["data"].decode("utf-8")) if one else None

    def json_put(self, key, value):
        self.put(key, json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), "application/json")

    def put(self, key, data, content_type, cache_control=None):
        with self.lock:
            self.object_by_key[key] = {"data": bytes(data), "contentType": content_type, "cacheControl": cache_control}

    def copy(self, key_from, key_to):
        with self.lock:
            if key_from not in self.object_by_key:
                raise KeyError(key_from)
            self.object_by_key[key_to] = dict(self.object_by_key[key_from])

    def delete(self, key_list):
        with self.lock:
            for key in key_list:
                self.object_by_key.pop(key, None)

    def delete_prefix(self, prefix):
        with self.lock:
            for key in [key for key in self.object_by_key if key.startswith(prefix)]:
                del self.object_by_key[key]

    def url_put(self, key, expire_sec, size, content_type):
        with self.lock:
            url = f"{URL_PREFIX}put/{key}?{len(self.signed_by_url)}"
            self.signed_by_url[url] = {"key": key, "size": size, "contentType": content_type}
        return url

    # ---------------------------------------------- the browser using the urls

    def url_put_send(self, url, header_map, data):
        """a PUT to a signed url -> http status: 403 for a body of another
        size or type than the url was signed for, as s3 answers."""
        signed = self.signed_by_url.get(url)
        if signed is None or signed["size"] != len(data) or signed["contentType"] != header_map.get("Content-Type"):
            return 403
        self.put(signed["key"], data, signed["contentType"])
        return 200


def id_distribution_make():
    return "E" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(13))


class MemoryCloudFront:
    """a distribution is InProgress after each change until deploy_finish()
    says cloudfront is done; fail_by_call makes a call fail with an aws code."""

    def __init__(self):
        self.distribution_by_id = {}
        self.invalidation_list = []
        self.fail_by_call = {}
        self.lock = threading.Lock()

    def fail_check(self, call):
        code = self.fail_by_call.get(call)
        if code:
            raise CloudFrontError(code, f"{call} made to fail by the test")

    def distribution_need(self, distribution_id):
        distribution = self.distribution_by_id.get(distribution_id)
        if distribution is None:
            raise CloudFrontError(CODE_NO_SUCH_DISTRIBUTION, "The specified distribution does not exist.")
        return distribution

    def create(self, distribution_config, tag_dict):
        self.fail_check("create")
        with self.lock:
            for distribution in self.distribution_by_id.values():
                if distribution["config"]["CallerReference"] == distribution_config["CallerReference"]:
                    if distribution["config"] != distribution_config:
                        raise CloudFrontError("DistributionAlreadyExists", "another config with this CallerReference")
                    return self.made_get(distribution)
            distribution_id = id_distribution_make()
            distribution = {
                "id": distribution_id,
                "domain": f"d{distribution_id.lower()}.cloudfront.net",
                "arn": f"arn:aws:cloudfront::000000000000:distribution/{distribution_id}",
                "config": copy.deepcopy(distribution_config),
                "tagDict": dict(tag_dict),
                "status": "InProgress",
                "etagCount": 1,
            }
            self.distribution_by_id[distribution_id] = distribution
            return self.made_get(distribution)

    def made_get(self, distribution):
        return {"distributionId": distribution["id"], "domain": distribution["domain"], "arn": distribution["arn"]}

    def get(self, distribution_id):
        self.fail_check("get")
        with self.lock:
            distribution = self.distribution_need(distribution_id)
            return {
                "status": distribution["status"],
                "isEnabled": distribution["config"]["Enabled"],
                "etag": f"E{distribution['etagCount']}",
            }

    def disable(self, distribution_id):
        self.fail_check("disable")
        with self.lock:
            distribution = self.distribution_need(distribution_id)
            if distribution["config"]["Enabled"]:
                distribution["config"]["Enabled"] = False
                distribution["status"] = "InProgress"
                distribution["etagCount"] += 1

    def delete(self, distribution_id, etag):
        self.fail_check("delete")
        with self.lock:
            distribution = self.distribution_need(distribution_id)
            if etag != f"E{distribution['etagCount']}":
                raise CloudFrontError("PreconditionFailed", "the etag is not the current one")
            if distribution["config"]["Enabled"] or distribution["status"] != STATUS_DEPLOYED:
                raise CloudFrontError("DistributionNotDisabled", "disable it and wait until it is deployed")
            del self.distribution_by_id[distribution_id]

    def invalidate(self, distribution_id, path_list, caller_reference):
        self.fail_check("invalidate")
        with self.lock:
            self.distribution_need(distribution_id)
            self.invalidation_list.append({"distributionId": distribution_id, "pathList": list(path_list), "callerReference": caller_reference})

    # ----------------------------------------------- what the test controls

    def deploy_finish(self, distribution_id=None):
        """cloudfront has deployed every change (of one distribution, or of all)."""
        with self.lock:
            for one_id, distribution in self.distribution_by_id.items():
                if distribution_id is None or one_id == distribution_id:
                    distribution["status"] = STATUS_DEPLOYED

    def change_outside(self, distribution_id):
        """someone changed the distribution outside the service: its etag moves."""
        with self.lock:
            self.distribution_by_id[distribution_id]["etagCount"] += 1


# ------------------------------------------------------------ the public links
#
# the stand-ins of what link_service.LinkService is handed: the link table
# (backend/link_db.LinkDb), the scheduler (backend/link_scheduler.Scheduler)
# and the peer door of the storage service (backend/link_peer.StoragePeer).


class MemoryLinkDb:
    """the link table in memory: rows by (pk, sk), the index user read from
    the rows that have both of its keys."""

    def __init__(self):
        self.row_by_key = {}
        self.lock = threading.Lock()

    def get(self, pk, sk):
        with self.lock:
            return copy.deepcopy(self.row_by_key.get((pk, sk)))

    def put(self, row, cond=None):
        from link_db import LinkDbConflict

        key = (row["pk"], row["sk"])
        with self.lock:
            existing = self.row_by_key.get(key)
            if cond is not None:
                if cond[0] == "absent":
                    is_ok = existing is None
                elif cond[0] == "eq":
                    is_ok = existing is not None and existing.get(cond[1]) == cond[2]
                else:
                    raise ValueError(f"unknown condition: {cond[0]}")
                if not is_ok:
                    raise LinkDbConflict()
            self.row_by_key[key] = copy.deepcopy(row)

    def delete(self, pk, sk):
        with self.lock:
            self.row_by_key.pop((pk, sk), None)

    def query(self, pk, sk_prefix=""):
        with self.lock:
            return [copy.deepcopy(self.row_by_key[key]) for key in sorted(self.row_by_key) if key[0] == pk and key[1].startswith(sk_prefix)]

    def user_key_list(self, user_id):
        with self.lock:
            row_list = [row for row in self.row_by_key.values() if row.get("userId") == user_id and "timeCreatedMs" in row]
            row_list.sort(key=lambda row: row["timeCreatedMs"], reverse=True)
            return [(row["pk"], row["sk"]) for row in row_list]


class MemoryScheduler:
    """the schedules of the links in memory: { link id: time_expire_ms }.
    fire(link_id) answers the event the scheduler would hand the function
    at that time, and deletes the schedule, as the scheduler does after it ran."""

    def __init__(self):
        self.time_by_link_id = {}
        self.call_list = []

    def set(self, link_id, time_expire_ms):
        self.call_list.append(("set", link_id, time_expire_ms))
        self.time_by_link_id[link_id] = time_expire_ms

    def delete(self, link_id):
        self.call_list.append(("delete", link_id))
        self.time_by_link_id.pop(link_id, None)

    def fire(self, link_id):
        return {"kind": "linkExpire", "linkId": link_id, "timeExpireMs": self.time_by_link_id.pop(link_id)}


class MemoryStoragePeer:
    """the peer door of a storage service in memory (the real StorageService
    of /_doc_page_storage on its own in-memory table and bucket): a request
    and its answer pass through json, as through an invocation."""

    def __init__(self, storage_service):
        self.storage_service = storage_service
        self.call_list = []

    def call(self, user_id, method, path, args=None, time_zone=None, client_instance_id=""):
        self.call_list.append((method, path))
        _status, answer = self.storage_service.request_peer(
            user_id, method, path, json.loads(json.dumps(args or {})), time_zone, client_instance_id,
        )
        return json.loads(json.dumps(answer))
