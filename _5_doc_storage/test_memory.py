# in-memory stand-ins of the table and the bucket of the storage service,
# with the same calls as backend/storage_db.Db and backend/storage_s3.Bucket.
# the local test (test.py local) runs the whole service on them, so the
# routes, the transactions and their conditions are exercised without aws.

import copy
import threading

from storage_db import TRANSACT_ACTION_MAX, DbConflict

URL_PREFIX = "memory://"


class MemoryDb:
    def __init__(self):
        self.row_by_key = {}
        self.lock = threading.Lock()

    def get(self, pk, sk):
        with self.lock:
            return copy.deepcopy(self.row_by_key.get((pk, sk)))

    def batch_get(self, key_list):
        with self.lock:
            return {
                key: copy.deepcopy(self.row_by_key[key]) for key in dict.fromkeys(key_list) if key in self.row_by_key
            }

    def query(self, pk, sk_prefix):
        with self.lock:
            key_list = sorted(key for key in self.row_by_key if key[0] == pk and key[1].startswith(sk_prefix))
            return [copy.deepcopy(self.row_by_key[key]) for key in key_list]

    def query_page(self, pk, sk_prefix, limit=None, cursor=None):
        row_list = [row for row in self.query(pk, sk_prefix) if cursor is None or row["sk"] > cursor]
        if limit and len(row_list) > limit:
            return row_list[:limit], row_list[limit - 1]["sk"]
        return row_list, None

    def query_key_page(self, pk, limit=None, cursor=None):
        row_list, cursor_next = self.query_page(pk, "", limit, cursor)
        return [(row["pk"], row["sk"]) for row in row_list], cursor_next

    def batch_put(self, row_list):
        with self.lock:
            for row in row_list:
                self.row_by_key[(row["pk"], row["sk"])] = copy.deepcopy(row)

    def batch_delete(self, key_list):
        with self.lock:
            for key in key_list:
                self.row_by_key.pop(tuple(key), None)

    def transact(self, action_list):
        if len(action_list) > TRANSACT_ACTION_MAX:
            raise ValueError(f"a transaction holds at most {TRANSACT_ACTION_MAX} actions, got {len(action_list)}")
        with self.lock:
            index_refused_list = [
                index for index, action in enumerate(action_list) if not self._cond_holds(action)
            ]
            if index_refused_list:
                raise DbConflict(index_refused_list)
            for action in action_list:
                self._action_apply(action)

    def _key_of(self, action):
        if action["op"] == "put":
            return (action["row"]["pk"], action["row"]["sk"])
        return (action["pk"], action["sk"])

    def _cond_holds(self, action):
        row = self.row_by_key.get(self._key_of(action))
        for cond in action.get("cond") or []:
            kind = cond[0]
            if kind == "absent":
                is_ok = row is None
            elif kind == "exists":
                is_ok = row is not None
            elif kind == "eq":
                is_ok = row is not None and cond[1] in row and row[cond[1]] == cond[2]
            elif kind == "le":
                is_ok = row is not None and cond[1] in row and row[cond[1]] <= cond[2]
            elif kind == "absent_or_lt":
                is_ok = row is None or cond[1] not in row or row[cond[1]] < cond[2]
            else:
                raise ValueError(f"unknown condition: {kind}")
            if not is_ok:
                return False
        return True

    def _action_apply(self, action):
        key = self._key_of(action)
        if action["op"] == "put":
            self.row_by_key[key] = copy.deepcopy(action["row"])
        elif action["op"] == "delete":
            self.row_by_key.pop(key, None)
        else:
            row = self.row_by_key.setdefault(key, {"pk": key[0], "sk": key[1]})
            for name, value in (action.get("set") or {}).items():
                row[name] = copy.deepcopy(value)
            for name, value in (action.get("add") or {}).items():
                row[name] = row.get(name, 0) + value
            for name in action.get("remove") or []:
                row.pop(name, None)


class MemoryBucket:
    """urls are memory://get/{key} and memory://put/{key}; url_put_send and
    url_get_read below stand for the browser using them."""

    def __init__(self):
        self.object_by_key = {}
        self.put_by_key = {}
        self.lock = threading.Lock()

    def head(self, key):
        with self.lock:
            one = self.object_by_key.get(key)
            return len(one["data"]) if one else None

    def chunk_iter(self, key):
        data = self.object_by_key[key]["data"]
        for index in range(0, max(len(data), 1), 1000):
            yield data[index:index + 1000]

    def get(self, key):
        with self.lock:
            one = self.object_by_key.get(key)
            return one["data"] if one else None

    def put(self, key, data, content_type):
        with self.lock:
            self.object_by_key[key] = {"data": bytes(data), "contentType": content_type}

    def copy(self, key_from, key_to):
        with self.lock:
            self.object_by_key[key_to] = dict(self.object_by_key[key_from])

    def delete(self, key_list):
        with self.lock:
            for key in key_list:
                self.object_by_key.pop(key, None)

    def delete_prefix(self, prefix, is_time_left=None):
        with self.lock:
            for key in [key for key in self.object_by_key if key.startswith(prefix)]:
                del self.object_by_key[key]
        return True

    def url_get(self, key, expire_sec, content_type=None):
        return f"{URL_PREFIX}get/{key}"

    def url_put(self, key, expire_sec, size, content_type):
        with self.lock:
            self.put_by_key[key] = {"size": size, "contentType": content_type}
        return f"{URL_PREFIX}put/{key}"

    # --------------------------------------------- the browser using the urls

    def url_put_send(self, url, header_map, data):
        """a PUT to a signed url -> http status: 403 for a body of another
        size or type than the url was signed for, as s3 answers."""
        key = url[len(URL_PREFIX) + len("put/"):]
        signed = self.put_by_key.get(key)
        if signed is None or signed["size"] != len(data) or signed["contentType"] != header_map.get("Content-Type"):
            return 403
        self.put(key, data, signed["contentType"])
        return 200

    def url_get_read(self, url):
        """a GET of a signed url -> (http status, bytes)."""
        one = self.object_by_key.get(url[len(URL_PREFIX) + len("get/"):])
        return (200, one["data"]) if one else (404, b"")
