# the code service on this machine, without aws: service_local_make() puts
# the service (backend/code_service.py) on a table and a bucket in memory.
# used by the local test (test.py local) and by the local server
# (local_serve.py); it is also the proof that code_service.py needs nothing
# of aws.
#
# the stand-ins themselves (the table, the bucket, the two ways of starting an
# action, the local user) are those every service of the remote backend is run
# on: /aws_utils/remote_local_util.py. they are re-exported here for the
# scripts of this sub-project.

import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from config_gen import DIR_BACKEND, service_config_build  # noqa: E402

from aws_utils.remote_local_util import (  # noqa: E402,F401
    USER_ID_LOCAL,
    LocalBucket,
    LocalDb,
    QueueRunner,
    ThreadRunner,
    backend_path_add,
    dir_remove,
    id_local_make,
    role_list_local_get,
    user_local_build,
)
from aws_utils.remote_local_util import claims_local_build as _claims_local_build  # noqa: E402

backend_path_add(DIR_BACKEND)

ROLE_LOCAL = "doc-page-manage"


def claims_local_build(user_id=USER_ID_LOCAL, role_list=None, auth_time_sec=10 ** 9):
    """the claims of a token of the local user: in the role of the service unless said otherwise."""
    return _claims_local_build(user_id, [ROLE_LOCAL] if role_list is None else role_list, auth_time_sec)


def service_local_make(config, runner, source_by_url=None, url_base="", user_get=None, role_list_get=None, limit_patch=None, shared_config=None):
    """the service over a table and a bucket in memory. source_by_url: the
    folders of this machine that stand for urls ({ url: folder }), so a test
    fetches without the network. returns (service, db, bucket)."""
    from code_service import CodeService
    from id_util import id_generate

    service_config = service_config_build(config)
    service_config["git"]["sourceByUrl"] = dict(source_by_url or {})
    service_config["limit"].update(limit_patch or {})
    db = LocalDb()
    bucket = LocalBucket(url_base)
    service = CodeService(
        db,
        bucket,
        service_config,
        role_list_get=role_list_get or role_list_local_get,
        user_get=user_get or (lambda claims: user_local_build(claims.get("userId") or USER_ID_LOCAL)),
        id_make=id_local_make,
        id_random_make=id_generate,
        runner=runner,
        shared_config=shared_config,
    )
    runner.service = service
    return service, db, bucket
