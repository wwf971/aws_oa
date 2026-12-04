# sub-project binding of the shared config utilities in /aws_utils/: the
# functions here fix dir_sub to THIS sub-project folder, so scripts call
# config_load() etc. without arguments. also holds the resource instance
# names, the reader of the generated cognito config, and the config the
# lambda is given (service_config_build).
#
# the old web drive of this sub-project (legacy/) has a config_gen.py of its
# own; nothing here reads or writes its config.

import sys
from pathlib import Path

import yaml

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

import aws_utils
from aws_utils import aws_client_make  # noqa: F401  re-exported for scripts

PATH_COGNITO_CONFIG_GEN = DIR_SELF.parent / "_0_auth_cognito" / "config_gen.yaml"
PATH_STORAGE_CONFIG_GEN = DIR_SELF.parent / "_doc_page_storage" / "config_gen.yaml"

# the top key of config_gen.yaml this sub-project writes
CONFIG_GEN_KEY = "share"
# the top key holding the ids of the objects of the link page (the page every public link
# opens: doc/link-contract.md), made once and kept: link_page_ids_ensure()
CONFIG_GEN_KEY_LINK_PAGE = "link_page"
# the storage service's own top key in its config_gen.yaml
STORAGE_GEN_KEY = "doc_page_storage"
# the partition of the drive of the link page, as the visitor door names it
LINK_PAGE_PARTITION = "cloud"


def config_load():
    return aws_utils.config_load(DIR_SELF)


def config_gen_load():
    return aws_utils.config_gen_load(DIR_SELF)


def config_gen_save(config_gen):
    aws_utils.config_gen_save(DIR_SELF, config_gen)


def share_gen_load():
    """what ensure_architect.py saved: the api endpoint, the names, the ids."""
    share_gen = config_gen_load().get(CONFIG_GEN_KEY)
    if not share_gen:
        raise SystemExit(f"{CONFIG_GEN_KEY} not found in config_gen.yaml: run ensure_architect.py first")
    return share_gen


def cognito_gen_load():
    """generated config of _0_auth_cognito: the user pool id, the app client
    ids, and the user table name. the user table belongs to _0_auth_cognito
    and uses that sub-project's own name prefix, so its name is read from
    there instead of being built from this service's prefix."""
    if not PATH_COGNITO_CONFIG_GEN.exists():
        raise SystemExit(
            f"{PATH_COGNITO_CONFIG_GEN} not found, run the ensure scripts of "
            "_0_auth_cognito first"
        )
    with open(PATH_COGNITO_CONFIG_GEN) as f:
        cognito_gen = yaml.safe_load(f) or {}
    if "user_table" not in cognito_gen or "cognito" not in cognito_gen:
        raise SystemExit(
            "cognito / user_table not found in _0_auth_cognito/config_gen.yaml, "
            "run the ensure scripts of _0_auth_cognito first"
        )
    return cognito_gen


def storage_gen_load():
    """generated config of _doc_page_storage: the function behind its peer
    door, which the visitor door of the public links asks as the owner of a
    link (/_doc_page_storage/doc_page_storage_impl.md#the-peer-door)."""
    storage_gen = {}
    if PATH_STORAGE_CONFIG_GEN.exists():
        with open(PATH_STORAGE_CONFIG_GEN) as f:
            storage_gen = (yaml.safe_load(f) or {}).get(STORAGE_GEN_KEY) or {}
    if not storage_gen.get("lambda_function") or not storage_gen.get("lambda_arn"):
        raise SystemExit(
            f"the function of the storage service is not in {PATH_STORAGE_CONFIG_GEN}: "
            "run ensure_architect.py of _doc_page_storage first"
        )
    return storage_gen


def link_page_ids_ensure():
    """the ids of the two objects of the link page (its auth provider and its
    drive): made once, kept in config_gen.yaml under link_page, and the same
    in every later run. the visitor door answers the partition of a link
    under the reference of that drive (service config linkPage.ownerRef), and
    script-page/link-page.mjs makes the page with these ids, so the two agree.
    -> { account_object_id, drive_object_id }"""
    from aws_utils import id_ms48_generate

    config_gen = config_gen_load()
    link_page = dict(config_gen.get(CONFIG_GEN_KEY_LINK_PAGE) or {})
    is_changed = False
    for name in ("account_object_id", "drive_object_id"):
        if not link_page.get(name):
            link_page[name] = id_ms48_generate(lambda value: value in link_page.values())
            is_changed = True
    if is_changed:
        config_gen[CONFIG_GEN_KEY_LINK_PAGE] = link_page
        config_gen_save(config_gen)
        print(f"link page: the ids of its objects made and saved to config_gen.yaml under {CONFIG_GEN_KEY_LINK_PAGE}")
    return link_page


def link_deploy_gen_load():
    """what the deployment of the public links is made of, as ensure_architect.py
    saved it (the value of its link_deploy_build): for a script reading the
    deployment back. None when the deployment has no links yet."""
    config_gen = config_gen_load()
    share_gen = config_gen.get(CONFIG_GEN_KEY) or {}
    link_page = config_gen.get(CONFIG_GEN_KEY_LINK_PAGE) or {}
    if not share_gen.get("table_link") or not share_gen.get("scheduler_role_arn") or not link_page.get("drive_object_id"):
        return None
    return {
        "storage_function": share_gen["storage_function"],
        "scheduler_role_arn": share_gen["scheduler_role_arn"],
        "function_arn": share_gen["lambda_arn"],
        "page_url": share_gen.get("link_url") or "",
        "page_owner_ref": f"frontend:{link_page['drive_object_id']}",
        "is_scheduled": bool(share_gen.get("is_link_scheduled")),
    }


def client_id_list_get(cognito_gen):
    """every app client of the user pool: a token of any of them is accepted
    (the audience list of the jwt authorizer, clientIdList of GET /status).
    sorted, so the list does not change with the order of the file."""
    return sorted(cognito_gen["cognito"]["app_client_ids"].values())


def names_build(config):
    """names of the aws resource instances of the share service:
    {prefix}--{resource-name} (/doc/aws_oa.md#sub-project-namespace). an s3
    bucket name holds no '_', which the time stamp of a test prefix has
    ({prefix}-temp-20261116_16390000p09), so a bucket name writes it as '-'.
    a distribution has no name: it is found by its comment."""
    prefix = config["name_prefix"]
    return {
        "bucket_share": f"{prefix}--share".replace("_", "-"),
        "bucket_site": f"{prefix}--site".replace("_", "-"),
        "oac": f"{prefix}--oac",
        "site_comment": f"{prefix}--site",
        "share_comment_prefix": f"{prefix}--share-",
        "lambda_role": f"{prefix}--api-role",
        "lambda_function": f"{prefix}--api",
        "http_api": f"{prefix}--api",
        # the public links (doc/link-contract.md#on-aws): their table, the group and the
        # role of their schedules (a schedule: {prefix}--link-{linkId}), the distribution
        # of the link page (found by its comment)
        "table_link": f"{prefix}--link",
        "scheduler_group": f"{prefix}--link-expire",
        "scheduler_role": f"{prefix}--scheduler-role",
        "schedule_prefix": f"{prefix}--link-",
        "link_comment": f"{prefix}--link",
    }


def origin_domain_get(bucket_name, region):
    """the regional domain of a bucket, as the origin of a distribution."""
    return f"{bucket_name}.s3.{region}.amazonaws.com"


def react_doc_dir_get(config):
    """the react-doc repository whose cli builds the pages (ensure_frontend.py)."""
    return (DIR_SELF / config["share"]["frontend"]["react_doc_dir"]).resolve()


def package_dir_get(config):
    """the package file-transfer (@react-doc-apps/file-transfer): the share page,
    the scripts making the pages of the deployment, the ciphers. the package
    names no backend: this sub-project finds it, by the config."""
    dir_package = (DIR_SELF / config["share"]["frontend"]["package_dir"]).resolve()
    if not (dir_package / "doc-package.yaml").is_file():
        raise SystemExit(f"no package at {dir_package} (config share.frontend.package_dir)")
    return dir_package


def link_config_build(config, names, link_deploy):
    """the part of the service config the public links read (link_service.py).
    link_deploy: what the deployment of the links is made of, known once its
    resources are: { storage_function, scheduler_role_arn, function_arn,
    page_url, page_owner_ref, is_scheduled }. is_scheduled false: the
    schedule group is not made (yet), and the function is told of no
    scheduler: a link expires by the clock alone."""
    link = config["share"]["link"]
    scheduler = {
        "scheduler": {
            "group": names["scheduler_group"],
            "namePrefix": names["schedule_prefix"],
            "roleArn": link_deploy["scheduler_role_arn"],
            "targetArn": link_deploy["function_arn"],
        },
    } if link_deploy.get("is_scheduled", True) else {}
    return dict(scheduler, **{
        "link": {
            "groupAccessList": [str(group) for group in link["cognito"]["group_access_list"] or []],
            "countMax": int(link["limit"]["link_count_max"]),
            "durationSecMin": int(link["duration_sec_min"]),
            "durationSecMax": int(link["duration_sec_max"]),
            "madeTtlSec": int(link["made_ttl_sec"]),
            "uploadTtlSec": int(link["upload_ttl_sec"]),
        },
        "linkPage": {
            "ownerRef": link_deploy["page_owner_ref"],
            "partition": LINK_PAGE_PARTITION,
            "url": link_deploy["page_url"] or "",
        },
        "tableLink": names["table_link"],
        "storage": {"functionName": link_deploy["storage_function"]},
    })


def service_config_build(config, cognito_gen, names, oac_id, link_deploy=None):
    """what the lambda needs to know of the deployment, as one json value
    (env SERVICE_CONFIG): the limits GET /status answers, the user pool it
    trusts, the group it asks for, the expiry of a signed url, and the form of
    the distribution of a share (the bucket as its origin, the origin access
    control, the price class, the prefix its comment starts with). with
    link_deploy, what the public links need (link_config_build); without it
    the deployment has none, and their routes answer -3. keys are in the
    camelCase of the contract."""
    share = config["share"]
    limit = share["limit"]
    return dict(link_config_build(config, names, link_deploy) if link_deploy else {}, **{
        "groupAccess": share["cognito"]["group_access"] or "",
        "auth": {
            "kind": "cognito",
            "region": config["aws"]["region_name"],
            "userPoolId": cognito_gen["cognito"]["user_pool_id"],
            "clientIdList": client_id_list_get(cognito_gen),
        },
        "limit": {
            "fileCountMax": int(limit["file_count_max"]),
            "fileSizeMax": int(limit["file_size_max"]),
            "shareSizeMax": int(limit["share_size_max"]),
            "shareCountMax": int(limit["share_count_max"]),
        },
        "urlPutExpireSec": int(share["upload"]["url_put_expire_sec"]),
        "namePrefix": config["name_prefix"],
        "distribution": {
            "originDomain": origin_domain_get(names["bucket_share"], config["aws"]["region_name"]),
            "oacId": oac_id,
            "priceClass": share["cloudfront"]["price_class"],
        },
    })
