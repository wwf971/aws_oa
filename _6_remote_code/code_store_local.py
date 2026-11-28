# the code service on this machine, without aws: stand-ins of its table and
# its bucket with the same calls as backend/code_store.py, two ways of
# starting an action, and service_local_make(), which puts them together.
# used by the local test (test.py local) and by the local server
# (local_serve.py); it is also the proof that code_service.py needs nothing
# of aws.
#
# the table and the bucket are those the doc storage service is tested on
# (/_5_doc_storage/test_memory.py), as the adapters on aws are its adapters.

import shutil
import sys
import threading
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF))

from config_gen import DIR_BACKEND, DIR_DOC_STORAGE_BACKEND, PATH_MODULE_SHARED_LIST, service_config_build

# the backend and the standalone modules it imports, as the lambdas have
# them side by side in their zip
for _dir in [DIR_BACKEND, DIR_DOC_STORAGE_BACKEND.parent] + [path.parent for path in PATH_MODULE_SHARED_LIST]:
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from test_memory import MemoryBucket, MemoryDb  # noqa: E402  /_5_doc_storage/test_memory.py

USER_ID_LOCAL = "local0000000user"
ROLE_LOCAL = "remote-code"


class LocalBucket(MemoryBucket):
    """the bucket in memory, with what backend/code_store.CodeBucket adds.
    url_base: where local_serve.py answers an object ('' in a test: the url
    is then only a name)."""

    def __init__(self, url_base=""):
        super().__init__()
        self.url_base = url_base

    def file_put(self, key, path, content_type):
        with open(path, "rb") as f:
            self.put(key, f.read(), content_type)

    def file_get(self, key, path):
        data = self.get(key)
        if data is None:
            raise FileNotFoundError(key)
        with open(path, "wb") as f:
            f.write(data)

    def url_download(self, key, expire_sec, file_name):
        return f"{self.url_base}/__object/{key}?name={file_name}"

    def key_list(self):
        with self.lock:
            return sorted(self.object_by_key)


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


def service_local_make(config, runner, source_by_url=None, url_base="", user_get=None, role_list_get=None, limit_patch=None):
    """the service over a table and a bucket in memory. source_by_url: the
    folders of this machine that stand for urls ({ url: folder }), so a test
    fetches without the network. returns (service, db, bucket)."""
    from code_service import CodeService
    from id_util import id_generate, id_ms48_generate

    service_config = service_config_build(config)
    service_config["git"]["sourceByUrl"] = dict(source_by_url or {})
    service_config["limit"].update(limit_patch or {})
    db = MemoryDb()
    bucket = LocalBucket(url_base)
    service = CodeService(
        db,
        bucket,
        service_config,
        role_list_get=role_list_get or (lambda claims: list(claims.get("roleList") or [])),
        user_get=user_get or (lambda claims: user_local_build(claims.get("userId") or USER_ID_LOCAL)),
        id_make=lambda: id_ms48_generate(is_used=_IdUsed().is_used),
        id_random_make=id_generate,
        runner=runner,
    )
    runner.service = service
    return service, db, bucket


class _IdUsed:
    """ms_48 ids made in one millisecond can meet (1 in 65536): a run on this
    machine makes many at once, so each is checked against those made before."""

    id_set = set()

    def is_used(self, id_text):
        if id_text in self.id_set:
            return True
        self.id_set.add(id_text)
        return False


def claims_local_build(user_id=USER_ID_LOCAL, role_list=None, auth_time_sec=10 ** 9):
    """the claims of a token as the stand-ins above read them."""
    return {
        "sub": f"sub-{user_id}", "userId": user_id, "roleList": [ROLE_LOCAL] if role_list is None else role_list,
        "auth_time": str(auth_time_sec),
    }


def dir_remove(path):
    shutil.rmtree(path, ignore_errors=True)
