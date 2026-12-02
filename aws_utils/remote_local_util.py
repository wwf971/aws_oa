# a service of react-doc's remote backend on this machine, without aws: the
# stand-ins every such service is run on in its local test (test.py) and its
# local server (local_serve.py), written once. it is also the proof that a
# service needs nothing of aws: the same class runs here as in a lambda.
#
#   LocalDb, LocalBucket       the table and a bucket in memory, with the calls
#                              of the adapters on aws
#   QueueRunner, ThreadRunner  two ways of starting an action: by hand (a test
#                              decides when the worker works), or a thread each
#                              (as the worker function does it)
#   user_local_build,          the one local user, and the claims of its token
#   claims_local_build         as the stand-ins read them
#   id_local_make              ms_48 ids, never the same twice in a run
#   local_serve                the service answered over http on the loopback
#                              address, with the objects of its buckets (what a
#                              signed url reads and writes on aws);
#                              local_server_make: the same, not yet serving
#   sub_module_load            a module of another sub-project, with that
#                              sub-project's own config_gen (a service that
#                              stands on other services runs them beside itself)
#
# for scripts only, and not exported by the package: it puts the standalone
# modules of this folder and the stand-ins of /_doc_page_storage on the path (at
# its end, so nothing of a sub-project is shadowed), which a script that only
# deploys has no use for.
#
#   from aws_utils.remote_local_util import LocalDb, LocalBucket, ...

import importlib
import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

DIR_UTIL = Path(__file__).resolve().parent
DIR_DOC_PAGE_STORAGE = DIR_UTIL.parent / "_doc_page_storage"

# the standalone modules as a lambda has them (top level), and the table and
# bucket of the doc storage service with their stand-ins
for _dir in (DIR_UTIL, DIR_DOC_PAGE_STORAGE / "backend", DIR_DOC_PAGE_STORAGE):
    if str(_dir) not in sys.path:
        sys.path.append(str(_dir))

from id_util import id_ms48_generate  # noqa: E402
from remote_service_util import KEY_DOOR_PREFIX  # noqa: E402  the frame: the paths of the key door
from test_memory import MemoryBucket, MemoryDb  # noqa: E402  /_doc_page_storage/test_memory.py

USER_ID_LOCAL = "local0000000user"
HOST_LOCAL = "127.0.0.1"
OBJECT_ROUTE = "/__object/"
CORS_HEADER_DICT = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS",
    "Access-Control-Allow-Headers": "authorization, content-type, x-client-instance-id",
    "Access-Control-Max-Age": "3600",
}


def backend_path_add(dir_backend):
    """the backend of a sub-project importable by its module names, as its
    lambdas have it."""
    if str(dir_backend) not in sys.path:
        sys.path.insert(0, str(dir_backend))


class LocalDb(MemoryDb):
    """the table in memory. it refuses what dynamodb refuses and the memory
    table of the doc storage service lets pass: two writes of one row in one
    transaction."""

    def transact(self, action_list):
        key_list = [self._key_of(action) for action in action_list]
        if len(set(key_list)) != len(key_list):
            raise ValueError(f"a transaction writes a row once: {sorted(key for key in set(key_list) if key_list.count(key) > 1)}")
        super().transact(action_list)

    def key_scan(self):
        with self.lock:
            return sorted(self.row_by_key)


class LocalBucket(MemoryBucket):
    """a bucket in memory, with what the buckets of the remote backend add on
    aws. name: its name in an address of local_serve. url_base: where
    local_serve answers ('' in a test: a url is then only a name)."""

    def __init__(self, url_base="", name="data"):
        super().__init__()
        self.url_base = url_base
        self.name = name

    def file_put(self, key, path, content_type):
        with open(path, "rb") as f:
            self.put(key, f.read(), content_type)

    def file_get(self, key, path):
        data = self.get(key)
        if data is None:
            raise FileNotFoundError(key)
        with open(path, "wb") as f:
            f.write(data)

    def take(self, bucket_from, key_from, key_to, content_type):
        data = bucket_from.get(key_from)
        if data is None:
            raise FileNotFoundError(key_from)
        self.put(key_to, data, content_type)

    def key_list(self):
        with self.lock:
            return sorted(self.object_by_key)

    def key_size_list(self, prefix):
        with self.lock:
            return sorted((key, len(one["data"])) for key, one in self.object_by_key.items() if key.startswith(prefix))

    def url_object(self, key):
        return f"{self.url_base}{OBJECT_ROUTE}{self.name}/{key}"

    def url_get(self, key, expire_sec, content_type=None):
        return self.url_object(key) if self.url_base else super().url_get(key, expire_sec, content_type)

    def url_put(self, key, expire_sec, size, content_type):
        url = super().url_put(key, expire_sec, size, content_type)
        return self.url_object(key) if self.url_base else url

    def url_download(self, key, expire_sec, file_name):
        return f"{self.url_object(key)}?name={file_name}"

    def put_signed(self, key, data, content_type):
        """a PUT to the address url_put answered -> http status: 403 for a
        body of another size or type than the address was made for, as s3 does."""
        signed = self.put_by_key.get(key)
        if signed is None or signed["size"] != len(data) or signed["contentType"] != content_type:
            return 403
        self.put(key, data, content_type)
        return 200


class QueueRunner:
    """actions started by hand: start() only notes the action, run_all()
    carries out what was noted. a test decides when the worker works."""

    def __init__(self):
        self.service = None
        self.queue = []

    def start(self, user_id, action_id):
        self.queue.append((user_id, action_id))

    def run_all(self):
        row_list = []
        while self.queue:
            user_id, action_id = self.queue.pop(0)
            row_list.append(self.service.action_run(user_id, action_id))
        return row_list


class ThreadRunner:
    """actions carried out by a thread each, as the worker function does it
    on aws: the request that started one answers at once."""

    def __init__(self):
        self.service = None

    def start(self, user_id, action_id):
        threading.Thread(target=self.service.action_run, args=(user_id, action_id), daemon=True).start()


def user_local_build(user_id=USER_ID_LOCAL, **patch):
    """a profile as user_identity_util.user_resolve answers it: an active
    account whose authenticator app has been on since long ago."""
    user = {
        "user_id": user_id, "name": "Local user", "username": "local", "email": "", "status": "active",
        "mfa_required": False, "mfa_required_time": 0, "mfa_enabled_time": 1,
    }
    user.update(patch)
    return user


def claims_local_build(user_id=USER_ID_LOCAL, role_list=(), auth_time_sec=10 ** 9):
    """the claims of a token as the stand-ins read them (role_list_local_get, user_get of a test)."""
    return {"sub": f"sub-{user_id}", "userId": user_id, "roleList": list(role_list), "auth_time": str(auth_time_sec)}


def role_list_local_get(claims):
    return list(claims.get("roleList") or [])


def key_door_local_set(service, role_list=()):
    """the key door of a service on this machine: every key is of a local
    account, which holds the roles named (a service of this machine serves any
    account anyway)."""
    service.key_door_set(lambda user_id: user_local_build(user_id), lambda user: list(role_list))


_id_used_set = set()
_id_lock = threading.Lock()


def _id_is_used(id_text):
    with _id_lock:
        if id_text in _id_used_set:
            return True
        _id_used_set.add(id_text)
        return False


def id_local_make():
    """an ms_48 id. two made in one millisecond can meet (1 in 65536): a run
    on this machine makes many at once, so each is checked against those made
    before."""
    return id_ms48_generate(is_used=_id_is_used)


def dir_remove(path):
    shutil.rmtree(path, ignore_errors=True)


def sub_module_load(dir_sub, name):
    """a module of another sub-project (its {name}_store_local.py), imported
    with that sub-project's own config_gen: every sub-project has a module of
    that name, and a script imports the one of its own folder. the one in
    sys.modules is put aside while the module of dir_sub is imported (which
    binds what it takes from its config_gen), then put back."""
    kept = sys.modules.pop("config_gen", None)
    sys.path.insert(0, str(dir_sub))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(dir_sub))
        sys.modules.pop("config_gen", None)
        if kept is not None:
            sys.modules["config_gen"] = kept


def local_serve(service, claims, port, bucket_list, title, log_skip_text="/overview", download_type="application/zip", route_extra=None):
    """the service answered over http on the loopback address, until
    interrupted (local_server_make says what is answered)."""
    server = local_server_make(service, claims, port, bucket_list, log_skip_text, download_type, route_extra)
    print(f"{title}: http://{HOST_LOCAL}:{port} (GET /status); in memory, gone when this stops")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()


def local_server_make(service, claims, port, bucket_list, log_skip_text="/overview", download_type="application/zip", route_extra=None):
    """the http server of a service on the loopback address, not yet serving
    (serve_forever() of what is returned). claims: who every request is
    (nobody signs in here). bucket_list: the buckets whose objects are
    answered at {OBJECT_ROUTE}{bucket name}/{key}, GET as a signed url of s3
    answers it, PUT as one takes an upload. a page of another origin (the
    development server of react-doc) may call it: cors as a deployed api
    answers it. route_extra(url, header_dict) -> (status, body, content type,
    header dict) for a GET that is no route of the service (what a deployed
    service answers elsewhere: the edge of the deployment service), or None."""
    bucket_by_name = {bucket.name: bucket for bucket in bucket_list}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format_text, *args):
            if log_skip_text not in (args[0] if args else ""):
                sys.stderr.write(f"  {format_text % args}\n")

        def answer(self, status, body, content_type="application/json; charset=utf-8", header_dict=None):
            self.send_response(status)
            for key, value in dict(CORS_HEADER_DICT, **(header_dict or {})).items():
                self.send_header(key, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def answer_json(self, status, value):
            self.answer(status, json.dumps(value, ensure_ascii=False).encode("utf-8"))

        def body_read(self):
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length else b""

        def object_place_read(self, url):
            """the bucket and the key an address of an object names, or (None, '')."""
            name, _sep, key = unquote(url.path[len(OBJECT_ROUTE):]).partition("/")
            return bucket_by_name.get(name), key

        def do_OPTIONS(self):
            self.answer(204, b"")

        def do_GET(self):
            url = urlsplit(self.path)
            extra = route_extra(url, {key.lower(): value for key, value in self.headers.items()}) if route_extra is not None else None
            if extra is not None:
                self.answer(*extra)
                return
            if not url.path.startswith(OBJECT_ROUTE):
                self.request_answer("GET", url, {})
                return
            bucket, key = self.object_place_read(url)
            one = bucket.object_by_key.get(key) if bucket is not None else None
            if one is None:
                self.answer_json(404, {"code": -3, "message": "no such object"})
                return
            name = dict(parse_qsl(url.query)).get("name")
            header_dict = {"Content-Disposition": f'attachment; filename="{name}"'} if name else {}
            self.answer(200, one["data"], download_type if name else one.get("contentType") or "application/octet-stream", header_dict)

        def do_PUT(self):
            url = urlsplit(self.path)
            bucket, key = self.object_place_read(url) if url.path.startswith(OBJECT_ROUTE) else (None, "")
            if bucket is None:
                self.answer_json(404, {"code": -3, "message": "no such address"})
                return
            self.answer(bucket.put_signed(key, self.body_read(), self.headers.get("Content-Type") or ""), b"")

        def do_POST(self):
            raw = self.body_read()
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                self.answer_json(400, {"code": -1, "message": "the body must be json"})
                return
            self.request_answer("POST", urlsplit(self.path), body)

        def request_answer(self, method, url, body):
            header_dict = {key.lower(): value for key, value in self.headers.items()}
            if url.path.startswith(f"{KEY_DOOR_PREFIX}/"):
                # the key door: the key is read by the service, the claims of this machine are not used
                status, answer = service.request_key(method, url.path[len(KEY_DOOR_PREFIX):], dict(parse_qsl(url.query)), body, header_dict)
            else:
                status, answer = service.request(method, url.path, dict(parse_qsl(url.query)), body, claims, header_dict)
            self.answer_json(status, answer)

    return ThreadingHTTPServer((HOST_LOCAL, port), Handler)
