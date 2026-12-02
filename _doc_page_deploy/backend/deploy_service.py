# the deployment service: every route of the deployment contract
# (@react-doc/backend_remote/deploy/doc/remote-deploy-contract.md), over a
# table, two stores of objects, the two other services of the backend and an
# edge it is handed. no boto3 here: the same service runs in a lambda, in a
# container and on a desk. the design on aws is
# @react-doc/backend_remote/aws/remote-deploy-aws.md.
#
# START READING HERE: the five resources and how one becomes the next, then
# build_source_run() (a build frozen), maintain_build_take() (a builder given
# it), release_place_run() (a build placed), edge_target_write() (who sees it).
#
#   environment   a choice of libraries of the code service          named
#        │ a deployment names one                                    by id,
#   deployment    one workspace of the vault service under it,       never
#        │ built, each time anew           who sees it, its portals  held
#   build         the workspace at one moment, frozen (source.zip), then built
#        │ placed                          by a builder (bundle.zip)
#   release       one build at one target: its files in the site store
#        │ shown
#   target        an address: it shows one release at a time
#
# versions. a deployment builds what its doc pages hold now (pin "live"), or
# one version of each (pin "version": a version of a doc page is its files
# frozen by the vault service, never changed). a product built of deployments
# that name versions says which version it is at, and is upgraded: every part
# moved to the latest versions, built, and once every part is built, placed
# where it is placed (product_upgrade, product_upgrade_advance).
#
#   product       deployments of the account placed as one application for other
#                 people: its parts (each a deployment at a path), the role an
#                 account holds to be let in, its ways in (the pages a person
#                 signs in or registers at), its entry. a target of the type
#                 "product" shows one: a release of it places every part, and
#                 the way in asks for the role instead of an audience
#                 (@react-doc/backend_remote/product/doc/README.md;
#                 product_answer(), release_part_list_build(), gate_enter())
#
# what belongs to whom. everything is kept per account (the user id of the
# user table): the rows below pk u#{userId}, the objects below {userId}/, each
# kind of resource under a prefix of its own (key_* below; the site store:
# deploy_edge.site_prefix). what every account shares has rows of its own
# (s#domain, s#address) and asks for the role of the system.
#
# what names what. a deployment NAMES its workspace and its environment, and
# an environment its libraries: by id, with the name it had. none of them is
# held: the vault and the code service know nothing of deployments, and what
# is gone is said (a check, a note of a build), not an error. what is frozen
# is a resource of its own: a build keeps its source and what its environment
# was, and needs neither service afterwards.
#
# what holds what, inside this service. a release that is live holds its
# builds and its deployments; a deployment holds its environment; a product
# holds the deployments it names as parts, and is held by its targets.
#
# the other services are asked through peers (peer.call(user_id, method,
# path, args) -> { code, message, data }): the door between subsystems of
# /aws_utils/remote_service_util.py. what a target answers is told to the edge
# (edge.put / edge.delete of entries; deploy_edge.py says what an entry is).

import json
import mimetypes
import os
import re
import zipfile

import deploy_check
import deploy_edge
import deploy_source
from deploy_check import PORTAL_MODE_ALL, PORTAL_MODE_LABEL_DICT, PORTAL_MODE_LIST
from deploy_edge import AUDIENCE_LABEL_DICT, AUDIENCE_LIST, AUDIENCE_MEMBER, AUDIENCE_OWNER, AUDIENCE_PERMISSION, AUDIENCE_PUBLIC
from deploy_source import PIN_MODE_LIST, PIN_MODE_LIVE, PIN_MODE_VERSION, SourceError
from remote_service_util import (
    ACTION_LIST_LIMIT_DEFAULT,
    ACTION_STATUS_FAILED,
    CONTENT_TYPE_JSON,
    CONTENT_TYPE_ZIP,
    LEVEL_SYSTEM,
    NAME_LENGTH_MAX,
    NOTE_LENGTH_MAX,
    SCOPE_ACCOUNT,
    SCOPE_MAINTAIN,
    SCOPE_PUBLIC,
    SCOPE_SIGNED,
    ActionRefusal,
    ApiError,
    RemoteService,
    actor_build,
    bool_arg,
    cache_put,
    file_name_safe,
    json_bytes,
    name_next,
    pk_user,
)
from storage_db import DbConflict

SERVICE_NAME = "react-doc-deploy"
CONTRACT_VERSION = 1

ROUTE_DICT = {
    ("GET", "/status"): ("status_get", SCOPE_PUBLIC),
    ("GET", "/account"): ("account_get", SCOPE_ACCOUNT),
    ("GET", "/overview"): ("overview_get", SCOPE_ACCOUNT),
    ("GET", "/source/list"): ("source_list", SCOPE_ACCOUNT),
    ("GET", "/environment/list"): ("environment_list", SCOPE_ACCOUNT),
    ("GET", "/environment/get"): ("environment_get", SCOPE_ACCOUNT),
    ("POST", "/environment/create"): ("environment_create", SCOPE_ACCOUNT),
    ("POST", "/environment/meta/set"): ("environment_meta_set", SCOPE_ACCOUNT),
    ("POST", "/environment/library/set"): ("environment_library_set", SCOPE_ACCOUNT),
    ("POST", "/environment/offer/set"): ("environment_offer_set", SCOPE_ACCOUNT),
    ("POST", "/environment/delete"): ("environment_delete", SCOPE_ACCOUNT),
    ("GET", "/deployment/list"): ("deployment_list", SCOPE_ACCOUNT),
    ("GET", "/deployment/get"): ("deployment_get", SCOPE_ACCOUNT),
    ("POST", "/deployment/create"): ("deployment_create", SCOPE_ACCOUNT),
    ("POST", "/deployment/meta/set"): ("deployment_meta_set", SCOPE_ACCOUNT),
    ("POST", "/deployment/environment/set"): ("deployment_environment_set", SCOPE_ACCOUNT),
    ("POST", "/deployment/access/set"): ("deployment_access_set", SCOPE_ACCOUNT),
    ("POST", "/deployment/portal/set"): ("deployment_portal_set", SCOPE_ACCOUNT),
    ("POST", "/deployment/version/set"): ("deployment_version_set", SCOPE_ACCOUNT),
    ("GET", "/deployment/check"): ("deployment_check", SCOPE_ACCOUNT),
    ("POST", "/deployment/delete"): ("deployment_delete", SCOPE_ACCOUNT),
    ("GET", "/build/list"): ("build_list", SCOPE_ACCOUNT),
    ("GET", "/build/get"): ("build_get", SCOPE_ACCOUNT),
    ("POST", "/build/create"): ("build_create", SCOPE_ACCOUNT),
    ("POST", "/build/cancel"): ("build_cancel", SCOPE_ACCOUNT),
    ("POST", "/build/delete"): ("build_delete", SCOPE_ACCOUNT),
    ("POST", "/build/url"): ("build_url", SCOPE_ACCOUNT),
    ("GET", "/build/file/list"): ("build_file_list", SCOPE_ACCOUNT),
    ("GET", "/target/list"): ("target_list", SCOPE_ACCOUNT),
    ("GET", "/target/get"): ("target_get", SCOPE_ACCOUNT),
    ("POST", "/target/create"): ("target_create", SCOPE_ACCOUNT),
    ("POST", "/target/meta/set"): ("target_meta_set", SCOPE_ACCOUNT),
    ("POST", "/target/delete"): ("target_delete", SCOPE_ACCOUNT),
    ("GET", "/release/list"): ("release_list", SCOPE_ACCOUNT),
    ("POST", "/release/create"): ("release_create", SCOPE_ACCOUNT),
    ("POST", "/release/withdraw"): ("release_withdraw", SCOPE_ACCOUNT),
    ("GET", "/product/list"): ("product_list", SCOPE_ACCOUNT),
    ("GET", "/product/get"): ("product_get", SCOPE_ACCOUNT),
    ("POST", "/product/create"): ("product_create", SCOPE_ACCOUNT),
    ("POST", "/product/meta/set"): ("product_meta_set", SCOPE_ACCOUNT),
    ("POST", "/product/permission/set"): ("product_permission_set", SCOPE_ACCOUNT),
    ("POST", "/product/part/set"): ("product_part_set", SCOPE_ACCOUNT),
    ("POST", "/product/entry/set"): ("product_entry_set", SCOPE_ACCOUNT),
    ("POST", "/product/gate/set"): ("product_gate_set", SCOPE_ACCOUNT),
    ("GET", "/product/check"): ("product_check", SCOPE_ACCOUNT),
    ("POST", "/product/delete"): ("product_delete", SCOPE_ACCOUNT),
    ("POST", "/product/upgrade"): ("product_upgrade", SCOPE_ACCOUNT),
    ("GET", "/gate/info"): ("gate_info", SCOPE_PUBLIC),
    ("POST", "/gate/enter"): ("gate_enter", SCOPE_SIGNED),
    ("POST", "/domain/attach"): ("domain_attach", SCOPE_ACCOUNT),
    ("POST", "/domain/detach"): ("domain_detach", SCOPE_ACCOUNT),
    ("POST", "/address/create"): ("address_create", SCOPE_ACCOUNT),
    ("POST", "/address/delete"): ("address_delete", SCOPE_ACCOUNT),
    ("GET", "/action/list"): ("action_list", SCOPE_ACCOUNT),
    ("GET", "/action/get"): ("action_get", SCOPE_ACCOUNT),
    ("POST", "/action/clear"): ("action_clear", SCOPE_ACCOUNT),
    ("GET", "/maintain/account/list"): ("maintain_account_list", SCOPE_MAINTAIN),
    ("POST", "/maintain/build/take"): ("maintain_build_take", SCOPE_MAINTAIN),
    ("POST", "/maintain/build/upload"): ("maintain_build_upload", SCOPE_MAINTAIN),
    ("POST", "/maintain/build/done"): ("maintain_build_done", SCOPE_MAINTAIN),
    ("POST", "/maintain/edge/sync"): ("maintain_edge_sync", SCOPE_MAINTAIN),
}

TARGET_TYPE_STATIC_SITE = "static-site"
EDIT_AUDIENCE_NONE = "none"
# a target that shows a product: every part of it at its path, seen by who holds its role
TARGET_TYPE_PRODUCT = "product"
TARGET_TYPE_LIST = [
    {"id": TARGET_TYPE_STATIC_SITE, "label": "Static site", "editAudienceList": [EDIT_AUDIENCE_NONE]},
    {"id": TARGET_TYPE_PRODUCT, "label": "Product", "editAudienceList": [EDIT_AUDIENCE_NONE]},
]

BUILD_STATUS_SOURCING = "sourcing"
BUILD_STATUS_QUEUED = "queued"
BUILD_STATUS_BUILDING = "building"
BUILD_STATUS_BUILT = "built"
BUILD_STATUS_FAILED = "failed"
BUILD_STATUS_CANCELED = "canceled"
BUILD_STATUS_OPEN_LIST = [BUILD_STATUS_SOURCING, BUILD_STATUS_QUEUED, BUILD_STATUS_BUILDING]
# open, and no action of the service is at work on it: a builder is
BUILD_STATUS_WORK_LIST = [BUILD_STATUS_QUEUED, BUILD_STATUS_BUILDING]

RELEASE_STATUS_PLACING = "placing"
RELEASE_STATUS_LIVE = "live"
RELEASE_STATUS_REPLACED = "replaced"
RELEASE_STATUS_WITHDRAWN = "withdrawn"
RELEASE_STATUS_FAILED = "failed"

TARGET_STATUS_READY = "ready"
TARGET_STATUS_REMOVING = "removing"

DOMAIN_STATUS_ATTACHING = "attaching"
DOMAIN_STATUS_READY = "ready"
DOMAIN_STATUS_FAILED = "failed"
DOMAIN_STATUS_DETACHING = "detaching"

ADDRESS_STATUS_PLACING = "placing"
ADDRESS_STATUS_LIVE = "live"
ADDRESS_STATUS_FAILED = "failed"
ADDRESS_STATUS_REMOVING = "removing"
ADDRESS_SCOPE_ACCOUNT = "account"
ADDRESS_SCOPE_SYSTEM = "system"
ENDPOINT_KIND_TARGET = "target"
ENDPOINT_KIND_SYSTEM = "system"

ACTION_KIND_BUILD_SOURCE = "buildSource"
ACTION_KIND_RELEASE_PLACE = "releasePlace"
ACTION_KIND_RELEASE_REMOVE = "releaseRemove"
ACTION_KIND_TARGET_REMOVE = "targetRemove"
ACTION_KIND_DOMAIN_ATTACH = "domainAttach"
ACTION_KIND_DOMAIN_DETACH = "domainDetach"
ACTION_KIND_ADDRESS_PLACE = "addressPlace"
ACTION_KIND_ADDRESS_REMOVE = "addressRemove"
ACTION_RUN_DICT = {
    ACTION_KIND_BUILD_SOURCE: "build_source_run",
    ACTION_KIND_RELEASE_PLACE: "release_place_run",
    ACTION_KIND_RELEASE_REMOVE: "release_remove_run",
    ACTION_KIND_TARGET_REMOVE: "target_remove_run",
    ACTION_KIND_DOMAIN_ATTACH: "domain_attach_run",
    ACTION_KIND_DOMAIN_DETACH: "domain_detach_run",
    ACTION_KIND_ADDRESS_PLACE: "address_place_run",
    ACTION_KIND_ADDRESS_REMOVE: "address_remove_run",
}
TARGET_KIND_BUILD = "build"
TARGET_KIND_TARGET = "target"
TARGET_KIND_DOMAIN = "domain"
TARGET_KIND_ADDRESS = "address"

BUILD_PART_BUNDLE = "bundle"
BUILD_PART_SOURCE = "source"
BUILD_PART_LOG = "log"

REASON_BUSY = "busy"
REASON_CHANGED = "changed"
REASON_HELD = "held"
REASON_EXISTS = "exists"
REASON_NOT_BUILT = "notBuilt"
REASON_NOT_REACHED = "notReached"
REASON_DOMAIN_OFF = "domainOff"
REASON_NOT_IN_AUDIENCE = "notInAudience"
REASON_NOT_PLACEABLE = "notPlaceable"
REASON_NO_VERSION = "noVersion"

# how an upgrade of a product goes (product_upgrade)
UPGRADE_STATUS_BUILDING = "building"
UPGRADE_STATUS_PLACED = "placed"
UPGRADE_STATUS_FAILED = "failed"
REASON_REMOVING = "removing"

HISTORY_MAX = 50
RELEASE_OVERVIEW_REPLACED_MAX = 20
KEY_LENGTH = 12
MEMBER_LENGTH_MAX = 200
HOST_LENGTH_MAX = 253
HOST_REGEX = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
PORTAL_ID_LENGTH_MAX = 300
PORTAL_COUNT_MAX = 200
FILE_LIST_CACHE_MAX = 4
ENVIRONMENT_NAME_DEFAULT = "Default"
OFFER_TEMPLATE_COUNT_MAX = 50
REASON_NOT_SHARED = "notShared"
CONTENT_TYPE_TEXT = "text/plain; charset=utf-8"

# a product: the word of a way in and the path of a part (one word of the address), what a way
# in opens its form with, the name of a sign-up policy, a role
GATE_INTENT_SIGN_IN = "signIn"
GATE_INTENT_SIGN_UP = "signUp"
GATE_INTENT_LIST = [GATE_INTENT_SIGN_IN, GATE_INTENT_SIGN_UP]
WORD_REGEX = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
POLICY_NAME_REGEX = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
ROLE_REGEX = re.compile(r"^[^\s]{1,128}$")
SAYS_LENGTH_MAX = 400
PART_PATH_ENTRY = ""
# the section of the shared config that says the sign-up policies (shared_config_util.SECTION_SIGN_UP)
SECTION_SIGN_UP = "signUp"

# ------------------------------------------------------------------- row keys
#
# the table: remote-deploy-aws.md#the-table

SK_ENVIRONMENT = "env#"
SK_DEPLOYMENT = "dep#"
SK_BUILD = "build#"
SK_TARGET = "target#"
SK_RELEASE = "release#"
SK_ADDRESS = "address#"
SK_PRODUCT = "product#"
SK_ONE = "-"
PK_KEY = "k#"                  # k#{key}: which target a key is of
PK_HOST = "h#"                 # h#{host}: which address a host is of
PK_BUILD_QUEUE = "q#build"     # the builds that wait for a builder, the oldest first
PK_DOMAIN = "s#domain"         # what every account shares
PK_OFFER = "s#offer"           # s#offer / {templateId}: the environment the owner of a template offers to its instances
PK_ADDRESS_SYSTEM = "s#address"
QUEUE_TIME_LENGTH = 15


def sk_queue(time_ms, user_id, build_id):
    return f"{str(int(time_ms)).rjust(QUEUE_TIME_LENGTH, '0')}#{user_id}#{build_id}"


# ---------------------------------------------------------------- object keys
#
# the data store: remote-deploy-aws.md#the-buckets. the user id first, then
# the kind of resource, then its id. the site store: deploy_edge.site_prefix.

PREFIX_BUILD = "build"


def key_build_prefix(user_id, build_id):
    return f"{user_id}/{PREFIX_BUILD}/{build_id}/"


def key_build_source(user_id, build_id):
    return f"{key_build_prefix(user_id, build_id)}source.zip"


def key_build_bundle(user_id, build_id):
    return f"{key_build_prefix(user_id, build_id)}bundle.zip"


def key_build_file_list(user_id, build_id):
    return f"{key_build_prefix(user_id, build_id)}file-list.json"


def key_build_log(user_id, build_id):
    return f"{key_build_prefix(user_id, build_id)}log.txt"


CONTENT_TYPE_BY_EXT = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8", ".json": "application/json",
    ".map": "application/json", ".svg": "image/svg+xml", ".txt": CONTENT_TYPE_TEXT, ".md": "text/markdown; charset=utf-8",
    ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf", ".wasm": "application/wasm",
    ".ico": "image/x-icon", ".webp": "image/webp", ".avif": "image/avif", ".webmanifest": "application/manifest+json",
    ".xml": "application/xml", ".yaml": "text/yaml; charset=utf-8", ".yml": "text/yaml; charset=utf-8",
}


def content_type_of(path):
    """the type a file of a site is answered with, by its name."""
    ext = os.path.splitext(path)[1].lower()
    return CONTENT_TYPE_BY_EXT.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def history_add(history, entry):
    """a history with one more entry, the newest last, the oldest dropped."""
    return (list(history or []) + [entry])[-HISTORY_MAX:]


class PeerNotReached(Exception):
    """a service of the backend did not answer: said, never guessed around."""


class DeployService(RemoteService):
    """db: the table. bucket: the data store (sources, bundles); bucket_site:
    the site store, what the edge reads (deploy_store.py or their stand-ins).
    peer_code, peer_vault: the two other services, asked as an account.
    transfer: get(url) -> the bytes behind an address a service answered.
    edge: what the targets answer (put, delete, sync of entries; url_base;
    secret). domain_host: who attaches domains on the platform, or None.
    endpoint_list: what of the backend itself has a generated address. the
    rest is what the frame is handed (remote_service_util.RemoteService)."""

    SERVICE_NAME = SERVICE_NAME
    SERVICE_KEY = "deploy"
    CONTRACT_VERSION = CONTRACT_VERSION
    ROUTE_DICT = ROUTE_DICT
    ACTION_RUN_DICT = ACTION_RUN_DICT
    ACTION_REFUSAL_CLASS_LIST = (ActionRefusal, SourceError, PeerNotReached)
    WORK_DIR_PREFIX = "deploy-"

    def __init__(
        self, db, bucket, bucket_site, config, role_list_get, user_get, id_make, id_random_make, runner,
        peer_code, peer_vault, transfer, edge, domain_host=None, endpoint_list=(), work_dir_make=None, time_ms_get=None,
        shared_config=None,
    ):
        super().__init__(db, config, role_list_get, user_get, id_make, runner, work_dir_make, time_ms_get, shared_config)
        self.bucket = bucket
        self.bucket_site = bucket_site
        self.id_random_make = id_random_make
        self.peer_code = peer_code
        self.peer_vault = peer_vault
        self.transfer = transfer
        self.edge = edge
        self.domain_host = domain_host
        self.endpoint_list = [dict(one) for one in endpoint_list]
        # kept by this execution environment: the file list of a build (never rewritten)
        self._file_list_cache = {}

    # ============================================== the service, the account

    def status_get(self, args):
        return dict(
            self.status_base(),
            targetTypeList=[dict(one) for one in TARGET_TYPE_LIST],
            audienceList=[{"id": one, "label": AUDIENCE_LABEL_DICT[one]} for one in AUDIENCE_LIST],
            portalModeList=[{"id": one, "label": PORTAL_MODE_LABEL_DICT[one]} for one in PORTAL_MODE_LIST],
            gate={"cookiePrefix": deploy_edge.COOKIE_PREFIX, "tokenExpireSec": int(self.config["gateTokenExpireSec"])},
            isDomainOn=self.domain_host is not None,
        )

    def account_get(self, ctx, args):
        return {"account": self.account_answer(ctx, self.db.query(ctx.pk, ""))}

    def account_answer(self, ctx, row_list):
        build_list = self.rows_of(row_list, SK_BUILD)
        return {
            "userId": ctx.user_id,
            "userName": ctx.user_name,
            "environmentCount": len(self.rows_of(row_list, SK_ENVIRONMENT)),
            "deploymentCount": len(self.rows_of(row_list, SK_DEPLOYMENT)),
            "buildCount": len(build_list),
            "targetCount": len(self.rows_of(row_list, SK_TARGET)),
            "productCount": len(self.rows_of(row_list, SK_PRODUCT)),
            # whether this session may change what every account shares (the level "system" of the access rules)
            "isSystemServed": self.is_access_held(ctx, LEVEL_SYSTEM),
            "size": sum(int((row.get("source") or {}).get("zipSize") or 0) + int((row.get("result") or {}).get("zipSize") or 0) for row in build_list),
        }

    def rows_of(self, row_list, sk_prefix):
        return [row for row in row_list if row["sk"].startswith(sk_prefix)]

    def overview_get(self, ctx, args):
        """everything of the account at once: what a page opens with, and
        asks again while an action or a build is open."""
        # the actions first: one whose worker is gone is ended there, and what it held freed
        action_list = self.action_row_list(ctx)
        # an upgrade whose build ended otherwise than by its builder (its source not read, canceled)
        self.product_upgrade_advance(ctx)
        row_list = [self.build_stale_end(ctx, row) if row["sk"].startswith(SK_BUILD) else row for row in self.db.query(ctx.pk, "")]
        build_list = list(reversed(self.rows_of(row_list, SK_BUILD)))
        build_overview_max = int(self.limit["buildOverviewMax"])
        build_shown_list, count_by_deployment = [], {}
        for row in build_list:
            count_by_deployment[row["deploymentId"]] = count_by_deployment.get(row["deploymentId"], 0) + 1
            if count_by_deployment[row["deploymentId"]] <= build_overview_max or row["status"] in BUILD_STATUS_OPEN_LIST:
                build_shown_list.append(row)
        release_list = list(reversed(self.rows_of(row_list, SK_RELEASE)))
        replaced_list = [row for row in release_list if row["status"] == RELEASE_STATUS_REPLACED][:RELEASE_OVERVIEW_REPLACED_MAX]
        release_shown_list = [row for row in release_list if row["status"] != RELEASE_STATUS_REPLACED or row in replaced_list]
        return dict(
            self.address_overview(ctx, row_list),
            account=self.account_answer(ctx, row_list),
            environmentList=[self.environment_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_ENVIRONMENT)],
            deploymentList=[self.deployment_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_DEPLOYMENT)],
            buildList=[self.build_answer(ctx, row, row_list) for row in build_shown_list],
            targetList=[self.target_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_TARGET)],
            releaseList=[self.release_answer(ctx, row, row_list) for row in release_shown_list],
            productList=[self.product_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_PRODUCT)],
            actionList=[self.action_answer(ctx, row) for row in action_list[:ACTION_LIST_LIMIT_DEFAULT]],
            actionOpenCount=self.action_open_count(action_list),
            workOpenCount=len([row for row in build_list if row["status"] in BUILD_STATUS_WORK_LIST]),
        )

    def row_get(self, ctx, args, key, sk_prefix, word):
        item_id = self.id_arg(args, key)
        row = self.db.get(ctx.pk, f"{sk_prefix}{item_id}")
        if row is None:
            raise ApiError(-3, f"no {word} {item_id}")
        return row

    def name_by_sk(self, row_list, sk):
        return next((row.get("name") or "" for row in row_list if row["sk"] == sk), "")

    def actor_of(self, ctx):
        return actor_build(ctx.user_id, ctx.client_instance_id)

    def system_check(self, ctx):
        """what every account shares is changed by an account the level
        "system" of the access rules serves (the maintenance door: whoever
        runs the backend)."""
        self.access_check(ctx, LEVEL_SYSTEM)

    # ================================================== the other two services

    def peer_ask(self, peer, word, ctx, method, path, args=None, user_id=None):
        """one request of another service of the backend, as the account ->
        its answer. a service that does not answer raises PeerNotReached.
        user_id: asked as another account than the one of the request (the
        owner of an environment offered to it: code_ask)."""
        try:
            answer = peer.call(user_id or ctx.user_id, method, path, args or {})
        except Exception as error:  # the platform between the two, not the answer
            raise PeerNotReached(f"the {word} service was not reached: {type(error).__name__}")
        if not isinstance(answer, dict) or "code" not in answer:
            raise PeerNotReached(f"the {word} service gave no answer")
        return answer

    def peer_data(self, peer, word, ctx, method, path, args=None, code_none_list=(-3,), user_id=None):
        """the data of an answer, None for "no such thing", and an ApiError
        that says which service refused what for anything else."""
        try:
            answer = self.peer_ask(peer, word, ctx, method, path, args, user_id)
        except PeerNotReached as error:
            raise ApiError(-2, str(error), {"reason": REASON_NOT_REACHED, "service": word})
        if answer["code"] == 0:
            return answer.get("data") or {}
        if answer["code"] in code_none_list:
            return None
        raise ApiError(-2, f"the {word} service answered {path} with {answer['code']}: {answer.get('message')}", {"reason": REASON_NOT_REACHED, "service": word})

    def source_list(self, ctx, args):
        """what the account holds at the other two services that a deployment
        is made of. a service that is not reached says so, and the other one
        is still answered."""
        vault = {"isReached": True, "message": "", "workspaceList": [], "templateList": []}
        try:
            answer = self.peer_ask(self.peer_vault, "vault", ctx, "GET", "/overview")
            if answer["code"] != 0:
                raise PeerNotReached(f"the vault service answered {answer['code']}: {answer.get('message')}")
            name_by_vault = {one["vaultId"]: one.get("name") or "" for one in answer["data"].get("vaultList") or []}
            vault["workspaceList"] = [{
                "vaultId": one["vaultId"], "vaultName": name_by_vault.get(one["vaultId"], ""), "workspaceId": one["workspaceId"],
                "name": one.get("name") or "", "revision": one.get("revision") or 0, "mountRevision": one.get("mountRevision") or 0,
                "mountList": one.get("mountList") or [],
                # a workspace made of a template: the template, and the environment its owner offers to it
                "template": self.source_template_get(ctx, one.get("from") or {}),
            } for one in answer["data"].get("workspaceList") or [] if one.get("status") == "ready"]
            # the templates the account holds: what an environment of it is offered to the instances of
            vault["templateList"] = [
                {"templateId": one["templateId"], "name": one.get("name") or "", "kind": one.get("kind") or "", "version": one.get("version") or 0}
                for one in answer["data"].get("templateList") or [] if one.get("isOwn")
            ]
        except PeerNotReached as error:
            vault.update(isReached=False, message=str(error))
        code = {"isReached": True, "message": "", "libraryList": []}
        try:
            answer = self.peer_ask(self.peer_code, "code", ctx, "GET", "/expose/library/list")
            if answer["code"] != 0:
                raise PeerNotReached(f"the code service answered {answer['code']}: {answer.get('message')}")
            code["libraryList"] = [self.library_brief(one) for one in answer["data"].get("libraryList") or []]
        except PeerNotReached as error:
            code.update(isReached=False, message=str(error))
        return {"vault": vault, "code": code}

    def source_template_get(self, ctx, source_from):
        """what a workspace says of the template it was made of, with the
        environment the owner of that template offers to it (None: none)."""
        if not source_from.get("templateId"):
            return None
        row, owner_id = self.environment_offered_get(source_from["templateId"])
        return {
            "templateId": source_from["templateId"], "templateName": source_from.get("templateName") or "",
            "environmentOffered": {
                "environmentId": row["environmentId"], "name": row.get("name") or "",
                "ownerId": owner_id if owner_id != ctx.user_id else "", "ownerName": (source_from.get("ownerName") or "") if owner_id != ctx.user_id else "",
            } if row is not None else None,
        }

    def library_brief(self, library):
        return {
            "libraryId": library["libraryId"], "name": library.get("name") or "", "libraryType": library.get("libraryType") or "",
            "revision": int(library.get("revision") or 0), "entryCount": int(library.get("entryCount") or 0),
        }

    # ========================================================= environments

    def environment_answer(self, ctx, row, row_list):
        return {
            "environmentId": row["environmentId"],
            "name": row.get("name") or "",
            "note": row.get("note") or "",
            "libraryList": [dict(one) for one in row.get("libraryList") or []],
            "revision": int(row.get("revision") or 0),
            # the templates whose instances, in whatever account, are built under it
            "offer": {"templateList": [dict(one) for one in (row.get("offer") or {}).get("templateList") or []]},
            "deploymentCount": len([one for one in self.rows_of(row_list, SK_DEPLOYMENT) if one.get("environmentId") == row["environmentId"]]),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def environment_row_get(self, ctx, args):
        return self.row_get(ctx, args, "environmentId", SK_ENVIRONMENT, "environment")

    def environment_list(self, ctx, args):
        row_list = self.db.query(ctx.pk, "")
        return {"environmentList": [self.environment_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_ENVIRONMENT)]}

    def environment_get(self, ctx, args):
        row = self.environment_row_get(ctx, args)
        row_list = self.db.query(ctx.pk, SK_DEPLOYMENT)
        return {
            "environment": self.environment_answer(ctx, row, row_list),
            "deploymentIdList": [one["deploymentId"] for one in row_list if one.get("environmentId") == row["environmentId"]],
        }

    def environment_row_make(self, ctx, name, note, row_same_list):
        self.limit_check(len(row_same_list), "environmentCountMax", "environments")
        environment_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": f"{SK_ENVIRONMENT}{environment_id}", "environmentId": environment_id,
            "name": name or name_next("Environment", [one.get("name") for one in row_same_list]), "note": note,
            "libraryList": [], "revision": 0, "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        return row

    def environment_create(self, ctx, args):
        """an environment made at once, with no library: the builder's own."""
        row = self.environment_row_make(
            ctx, self.text_arg(args, "name", NAME_LENGTH_MAX), self.text_arg(args, "note", NOTE_LENGTH_MAX), self.db.query(ctx.pk, SK_ENVIRONMENT),
        )
        return {"environment": self.environment_answer(ctx, row, [])}

    def environment_meta_set(self, ctx, args):
        row = self.environment_row_get(ctx, args)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": self.meta_patch_read(ctx, args), "cond": [("exists",)]}])
        return {"environment": self.environment_get(ctx, args)["environment"]}

    def environment_library_set(self, ctx, args):
        """the whole choice of libraries: each one the code service exposes
        to the account, at the revision named or the one it has now; at most
        one of a type. the environment is then at its next revision."""
        row = self.environment_row_get(ctx, args)
        value = args.get("libraryList")
        if not isinstance(value, list) or len(value) > 20:
            raise ApiError(-1, "libraryList is a list of { libraryId, revision? }")
        revision = int(row.get("revision") or 0)
        if args.get("revisionBase") is not None and self.int_arg(args, "revisionBase", 0, 0, 10 ** 9) != revision:
            raise ApiError(-2, "the environment was changed meanwhile: read it again", {"reason": REASON_CHANGED, "revision": revision})
        library_list = []
        for index, one in enumerate(value):
            if not isinstance(one, dict):
                raise ApiError(-1, f"library {index} is not a mapping")
            ask = {"libraryId": self.id_arg(one, "libraryId")}
            if one.get("revision") is not None:
                ask["revision"] = self.int_arg(one, "revision", 0, 0, 10 ** 9)
            data = self.peer_data(self.peer_code, "code", ctx, "GET", "/expose/library/get", ask)
            if data is None:
                raise ApiError(-3, f"the code service exposes no library {ask['libraryId']}" + (f" at revision {ask['revision']}" if "revision" in ask else ""))
            library = data["library"]
            library_list.append({
                "libraryType": library["libraryType"], "libraryId": library["libraryId"], "libraryName": library.get("name") or "",
                "revision": int(data.get("revision", library.get("revision") or 0)), "entryCount": len(data.get("entryList") or []),
                "isShared": bool(library.get("isShared")),
            })
        type_list = [one["libraryType"] for one in library_list]
        if len(set(type_list)) != len(type_list):
            raise ApiError(-1, "an environment takes one library of a type")
        if (row.get("offer") or {}).get("templateList"):
            self.offer_library_check(library_list)
        library_list = [{key: value for key, value in one.items() if key != "isShared"} for one in library_list]
        try:
            self.db.transact([{
                "op": "update", "pk": ctx.pk, "sk": row["sk"],
                "set": {"libraryList": library_list, "timeUpdated": ctx.time_ms}, "add": {"revision": 1},
                "cond": [("exists",), ("eq", "revision", revision)],
            }])
        except DbConflict:
            raise ApiError(-2, "the environment was changed meanwhile: read it again", {"reason": REASON_CHANGED})
        return {"environment": self.environment_get(ctx, args)["environment"]}

    def environment_delete(self, ctx, args):
        """refused while a deployment of the account names the environment.
        one that is offered leaves the offers with it: a deployment of another
        account that named it then finds it gone, and says so."""
        row = self.environment_row_get(ctx, args)
        held_list = [one["deploymentId"] for one in self.db.query(ctx.pk, SK_DEPLOYMENT) if one.get("environmentId") == row["environmentId"] and not one.get("environmentOwnerId")]
        if held_list:
            raise ApiError(-2, f"{len(held_list)} deployment(s) name this environment: give them another one first", {"reason": REASON_HELD, "deploymentIdList": held_list})
        self.db.batch_delete([(ctx.pk, row["sk"])] + [(PK_OFFER, one["templateId"]) for one in (row.get("offer") or {}).get("templateList") or []])
        return {}

    # ------------------------------------------------- an environment offered
    #
    # an instance of a template is a workspace of another account than the
    # one that made the template, and that account has no library of its own
    # to build it with. so the owner of a template OFFERS one of its
    # environments to the instances of the template: a deployment of such an
    # instance is under that environment, read where it is kept, and its
    # libraries are read from the code service as their owner, for the account
    # that builds (which the code service answers for a shared library only).
    # the offer is a row of the one partition that is no account's
    # (s#offer / {templateId}); the environment stays its owner's.

    def offer_library_check(self, library_list):
        """an environment offered to other accounts names shared libraries only."""
        id_list = [one["libraryId"] for one in library_list if not one.get("isShared")]
        if id_list:
            raise ApiError(
                -2, f"{len(id_list)} library(ies) of the environment are not shared with other accounts: share them at the code service first",
                {"reason": REASON_NOT_SHARED, "libraryIdList": id_list},
            )

    def environment_offer_set(self, ctx, args):
        """the templates whose instances are built under an environment: the
        whole list, each a template the account holds at the vault service. it
        changes what other accounts are built with: the level "system". a
        template is offered one environment: naming it here takes it from the
        environment that had it."""
        row = self.environment_row_get(ctx, args)
        value = args.get("templateList")
        if not isinstance(value, list) or len(value) > OFFER_TEMPLATE_COUNT_MAX:
            raise ApiError(-1, "templateList is a list of { templateId }")
        id_list = list(dict.fromkeys(self.id_arg(one if isinstance(one, dict) else {}, "templateId") for one in value))
        before_list = (row.get("offer") or {}).get("templateList") or []
        template_list = []
        if id_list:
            self.access_check(ctx, LEVEL_SYSTEM)
            for template_id in id_list:
                data = self.peer_data(self.peer_vault, "vault", ctx, "GET", "/template/get", {"templateId": template_id})
                if data is None or not data["template"].get("isOwn"):
                    raise ApiError(-3, f"the account holds no template {template_id} at the vault service")
                template_list.append({"templateId": template_id, "name": data["template"].get("name") or "", "kind": data["template"].get("kind") or ""})
            library_list = []
            for one in row.get("libraryList") or []:
                data = self.peer_data(self.peer_code, "code", ctx, "GET", "/expose/library/get", {"libraryId": one["libraryId"], "revision": one["revision"]})
                library_list.append({"libraryId": one["libraryId"], "isShared": bool(data and data["library"].get("isShared"))})
            self.offer_library_check(library_list)
        write_list = [{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": {"offer": {"templateList": template_list}, "timeUpdated": ctx.time_ms}, "cond": [("exists",)]}]
        write_list += [{"op": "delete", "pk": PK_OFFER, "sk": one["templateId"]} for one in before_list if one["templateId"] not in id_list]
        write_list += [{"op": "put", "row": {"pk": PK_OFFER, "sk": template_id, "templateId": template_id, "ownerId": ctx.user_id, "environmentId": row["environmentId"]}} for template_id in id_list]
        # a template is offered one environment: another environment of the account lets go of it
        for other in self.db.query(ctx.pk, SK_ENVIRONMENT):
            other_list = (other.get("offer") or {}).get("templateList") or []
            if other["sk"] != row["sk"] and any(one["templateId"] in id_list for one in other_list):
                write_list.append({
                    "op": "update", "pk": ctx.pk, "sk": other["sk"],
                    "set": {"offer": {"templateList": [one for one in other_list if one["templateId"] not in id_list]}, "timeUpdated": ctx.time_ms}, "cond": [("exists",)],
                })
        try:
            self.db.transact(write_list)
        except DbConflict:
            raise ApiError(-2, "the environment was changed meanwhile: read it again", {"reason": REASON_CHANGED})
        return {"environment": self.environment_get(ctx, args)["environment"]}

    def environment_offered_get(self, template_id):
        """the environment the owner of a template offers to its instances ->
        (its row, the user id of its owner), or (None, "")."""
        pointer = self.db.get(PK_OFFER, template_id) if template_id else None
        if pointer is None:
            return None, ""
        row = self.db.get(pk_user(pointer["ownerId"]), f"{SK_ENVIRONMENT}{pointer['environmentId']}")
        if row is None or template_id not in [one["templateId"] for one in (row.get("offer") or {}).get("templateList") or []]:
            return None, ""
        return row, pointer["ownerId"]

    def environment_of(self, ctx, deployment_row):
        """the environment a deployment is under -> (its row or None, the
        user id of its owner). an environment of another account is found only
        while it is still offered to the template the workspace was made of."""
        owner_id = deployment_row.get("environmentOwnerId") or ""
        if not owner_id or owner_id == ctx.user_id:
            return self.db.get(pk_user(ctx.user_id), f"{SK_ENVIRONMENT}{deployment_row.get('environmentId')}"), ctx.user_id
        row, owner_found = self.environment_offered_get((deployment_row.get("source") or {}).get("templateId") or "")
        if row is None or owner_found != owner_id or row["environmentId"] != deployment_row.get("environmentId"):
            return None, owner_id
        return row, owner_id

    def code_args(self, ctx, owner_id, args):
        """the arguments of a request of the code service about a library of
        owner_id: with the account it is read for, when that is another one."""
        return dict(args, forUserId=ctx.user_id) if owner_id and owner_id != ctx.user_id else args

    # ========================================================== deployments

    def view_answer(self, row):
        view = row.get("view") or {}
        return {"audience": view.get("audience") or AUDIENCE_OWNER, "memberList": list(view.get("memberList") or []), "roleList": list(view.get("roleList") or [])}

    def build_brief(self, ctx, row):
        if row is None:
            return None
        return {"buildId": row["buildId"], "status": row["status"], "timeCreated": ctx.time_text(row.get("timeCreated")), "timeEnded": ctx.time_text(row.get("timeEnded"))}

    def deployment_answer(self, ctx, row, row_list):
        deployment_id = row["deploymentId"]
        build_list = [one for one in reversed(self.rows_of(row_list, SK_BUILD)) if one["deploymentId"] == deployment_id]
        place_list = []
        for target in self.rows_of(row_list, SK_TARGET):
            if not target.get("releaseId"):
                continue
            # where it is shown: as the one deployment of a target, or as a part of a product
            for part in self.target_part_list(target):
                if part["deploymentId"] != deployment_id:
                    continue
                place = {
                    "targetId": target["targetId"], "targetName": target.get("name") or "", "url": self.target_url(target) + (f"{part['path']}/" if part["path"] else ""),
                    "releaseId": target["releaseId"], "buildId": part.get("buildId") or "", "status": RELEASE_STATUS_LIVE,
                    "time": ctx.time_text(target.get("releaseTime")),
                }
                if target.get("productId"):
                    place.update(productId=target["productId"], path=part["path"])
                place_list.append(place)
        portal = row.get("portal") or {}
        return {
            "deploymentId": deployment_id,
            "name": row.get("name") or "",
            "note": row.get("note") or "",
            "source": dict(row.get("source") or {}),
            "environmentId": row.get("environmentId") or "",
            "environmentName": (row.get("environmentName") or "") if row.get("environmentOwnerId") else self.name_by_sk(row_list, f"{SK_ENVIRONMENT}{row.get('environmentId')}"),
            # an environment of another account: the one the owner of the template of the workspace offers
            "environmentOwner": {"userId": row["environmentOwnerId"], "userName": row.get("environmentOwnerName") or ""} if row.get("environmentOwnerId") else None,
            "access": {
                "view": self.view_answer(row),
                "viewHistory": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("viewHistory") or []],
                "edit": {"audience": EDIT_AUDIENCE_NONE},
            },
            "portal": {
                "mode": portal.get("mode") or PORTAL_MODE_ALL, "shownList": list(portal.get("shownList") or []),
                "defaultId": portal.get("defaultId") or "", "isSwitcherOn": portal.get("isSwitcherOn") is not False,
            },
            "pin": self.pin_answer(row),
            "buildLatest": self.build_brief(ctx, build_list[0] if build_list else None),
            "buildReady": self.build_brief(ctx, next((one for one in build_list if one["status"] == BUILD_STATUS_BUILT), None)),
            "placeList": place_list,
            # the products that name it as a part
            "productList": [
                {"productId": product["productId"], "name": product.get("name") or "", "path": part["path"]}
                for product in self.rows_of(row_list, SK_PRODUCT) for part in product.get("partList") or [] if part["deploymentId"] == deployment_id
            ],
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def deployment_row_get(self, ctx, args):
        return self.row_get(ctx, args, "deploymentId", SK_DEPLOYMENT, "deployment")

    def deployment_list(self, ctx, args):
        row_list = self.db.query(ctx.pk, "")
        return {"deploymentList": [self.deployment_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_DEPLOYMENT)]}

    def deployment_get(self, ctx, args):
        row = self.deployment_row_get(ctx, args)
        row_list = [self.build_stale_end(ctx, one) if one["sk"].startswith(SK_BUILD) else one for one in self.db.query(ctx.pk, "")]
        deployment_id = row["deploymentId"]
        return {
            "deployment": self.deployment_answer(ctx, row, row_list),
            "buildList": [self.build_answer(ctx, one, row_list) for one in reversed(self.rows_of(row_list, SK_BUILD)) if one["deploymentId"] == deployment_id],
            "releaseList": [self.release_answer(ctx, one, row_list) for one in reversed(self.rows_of(row_list, SK_RELEASE)) if one["deploymentId"] == deployment_id],
        }

    def deployment_create(self, ctx, args):
        """a deployment of a workspace of the account, under an environment:
        the one named, or the first the account has, made when it has none.
        nothing is built."""
        vault_id = self.id_arg(args, "vaultId")
        workspace_id = self.id_arg(args, "workspaceId")
        data = self.peer_data(self.peer_vault, "vault", ctx, "GET", "/workspace/get", {"vaultId": vault_id, "workspaceId": workspace_id})
        if data is None:
            raise ApiError(-3, f"the vault service knows no workspace {workspace_id} in the vault {vault_id}")
        workspace = data["workspace"]
        source_from = workspace.get("from") or {}
        row_list = self.db.query(ctx.pk, "")
        deployment_list = self.rows_of(row_list, SK_DEPLOYMENT)
        self.limit_check(len(deployment_list), "deploymentCountMax", "deployments")
        environment_list = self.rows_of(row_list, SK_ENVIRONMENT)
        offered_row, offered_owner_id = self.environment_offered_get(source_from.get("templateId") or "")
        owner_id = ""
        if args.get("environmentId"):
            environment_row = self.environment_row_get(ctx, args)
        elif offered_row is not None:
            # a workspace made of a template: under the environment the owner of the template offers
            environment_row, owner_id = offered_row, offered_owner_id if offered_owner_id != ctx.user_id else ""
        elif environment_list:
            environment_row = environment_list[0]
        else:
            environment_row = self.environment_row_make(ctx, ENVIRONMENT_NAME_DEFAULT, "", [])
        deployment_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": f"{SK_DEPLOYMENT}{deployment_id}", "deploymentId": deployment_id,
            "name": self.text_arg(args, "name", NAME_LENGTH_MAX) or name_next(workspace.get("name") or "Deployment", [one.get("name") for one in deployment_list]),
            "note": self.text_arg(args, "note", NOTE_LENGTH_MAX),
            "source": self.source_build(vault_id, workspace),
            "environmentId": environment_row["environmentId"],
            "environmentOwnerId": owner_id, "environmentOwnerName": (source_from.get("ownerName") or "") if owner_id else "",
            "environmentName": environment_row.get("name") or "",
            "view": {"audience": AUDIENCE_OWNER, "memberList": [], "roleList": []},
            "viewHistory": [{"audience": AUDIENCE_OWNER, "time": ctx.time_ms, "actor": self.actor_of(ctx)}],
            "viewEpoch": 1,
            "portal": {"mode": PORTAL_MODE_ALL, "shownList": [], "defaultId": "", "isSwitcherOn": True},
            # what it builds of its doc pages: what they hold now, until it names versions
            "pin": {"mode": PIN_MODE_LIVE, "versionByDocPageId": {}},
            "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        write_list = [{"op": "put", "row": row, "cond": [("absent",)]}]
        if not owner_id:
            # the environment still there (one of another account is named, never written)
            write_list.append({"op": "update", "pk": ctx.pk, "sk": environment_row["sk"], "set": {"timeUpdated": ctx.time_ms}, "cond": [("exists",)]})
        self.db.transact(write_list)
        return {"deployment": self.deployment_answer(ctx, row, row_list + ([] if owner_id else [environment_row]))}

    def source_build(self, vault_id, workspace):
        """what a deployment remembers of its workspace: a name, and the
        template it was made of when it was (what decides which environment
        of another account it may be under)."""
        source_from = workspace.get("from") or {}
        source = {"vaultId": vault_id, "workspaceId": workspace["workspaceId"], "workspaceName": workspace.get("name") or ""}
        if source_from.get("templateId"):
            source.update(templateId=source_from["templateId"], templateName=source_from.get("templateName") or "")
        return source

    def deployment_patch(self, ctx, row, patch, more_list=None):
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": dict(patch, timeUpdated=ctx.time_ms), "cond": [("exists",)]}] + list(more_list or []))
        row.update(patch)
        return {"deployment": self.deployment_answer(ctx, self.db.get(ctx.pk, row["sk"]), self.db.query(ctx.pk, ""))}

    def deployment_meta_set(self, ctx, args):
        return self.deployment_patch(ctx, self.deployment_row_get(ctx, args), self.meta_patch_read(ctx, args))

    def deployment_environment_set(self, ctx, args):
        """the environment of a deployment: one of the account, or (isOffered)
        the one the owner of the template of its workspace offers."""
        row = self.deployment_row_get(ctx, args)
        if bool_arg(args.get("isOffered")):
            source = row.get("source") or {}
            data = self.peer_data(self.peer_vault, "vault", ctx, "GET", "/workspace/get", {"vaultId": source.get("vaultId"), "workspaceId": source.get("workspaceId")})
            if data is None:
                raise ApiError(-3, "the workspace of the deployment is gone")
            source = self.source_build(source["vaultId"], data["workspace"])
            environment_row, owner_id = self.environment_offered_get(source.get("templateId") or "")
            if environment_row is None:
                raise ApiError(-3, "no environment is offered to this workspace: it was made of no template, or the owner of its template offers none")
            is_other = owner_id != ctx.user_id
            return self.deployment_patch(ctx, row, {
                "source": source, "environmentId": environment_row["environmentId"], "environmentName": environment_row.get("name") or "",
                "environmentOwnerId": owner_id if is_other else "",
                "environmentOwnerName": ((data["workspace"].get("from") or {}).get("ownerName") or "") if is_other else "",
            })
        environment_row = self.environment_row_get(ctx, args)
        return self.deployment_patch(ctx, row, {"environmentId": environment_row["environmentId"], "environmentOwnerId": "", "environmentOwnerName": "", "environmentName": environment_row.get("name") or ""}, [
            # the environment still there: a deployment never names one that was removed meanwhile
            {"op": "update", "pk": ctx.pk, "sk": environment_row["sk"], "set": {"timeUpdated": ctx.time_ms}, "cond": [("exists",)]},
        ])

    def text_list_arg(self, value, key, is_lower):
        if value is None:
            return []
        if not isinstance(value, list) or any(not isinstance(one, str) or len(one) > MEMBER_LENGTH_MAX for one in value):
            raise ApiError(-1, f"{key} is a list of texts")
        text_list = [one.strip().lower() if is_lower else one.strip() for one in value]
        return list(dict.fromkeys(one for one in text_list if one))

    def deployment_access_set(self, ctx, args):
        """who sees the deployment. it holds at once at every target it is
        placed at: the entries of the edge are written again, with the next
        epoch, so a cookie given before no longer holds."""
        row = self.deployment_row_get(ctx, args)
        view = args.get("view")
        if not isinstance(view, dict) or view.get("audience") not in AUDIENCE_LIST:
            raise ApiError(-1, f"view.audience is one of {', '.join(AUDIENCE_LIST)}")
        member_list = self.text_list_arg(view.get("memberList"), "view.memberList", True)
        role_list = self.text_list_arg(view.get("roleList"), "view.roleList", False)
        if len(member_list) + len(role_list) > int(self.limit["memberCountMax"]):
            raise ApiError(-10, f"an audience lists at most {self.limit['memberCountMax']} members and roles", {"limit": "memberCountMax"})
        view_next = {"audience": view["audience"], "memberList": member_list, "roleList": role_list}
        if view_next == self.view_answer(row):
            return {"deployment": self.deployment_answer(ctx, row, self.db.query(ctx.pk, ""))}
        patch = {
            "view": view_next, "viewEpoch": int(row.get("viewEpoch") or 1) + 1,
            "viewHistory": history_add(row.get("viewHistory"), {"audience": view["audience"], "time": ctx.time_ms, "actor": self.actor_of(ctx)}),
        }
        answer = self.deployment_patch(ctx, row, patch)
        for target in self.db.query(ctx.pk, SK_TARGET):
            # a target that shows this deployment alone: who sees a product is the product's to say
            if target.get("deploymentId") == row["deploymentId"] and target.get("releaseId") and not target.get("productId"):
                self.edge_target_write(ctx.user_id, target)
        return answer

    def deployment_portal_set(self, ctx, args):
        """which portals the next build shows."""
        row = self.deployment_row_get(ctx, args)
        portal = args.get("portal")
        if not isinstance(portal, dict) or portal.get("mode") not in PORTAL_MODE_LIST:
            raise ApiError(-1, f"portal.mode is one of {', '.join(PORTAL_MODE_LIST)}")
        shown_list = self.text_list_arg(portal.get("shownList"), "portal.shownList", False)
        if len(shown_list) > PORTAL_COUNT_MAX or any(len(one) > PORTAL_ID_LENGTH_MAX for one in shown_list):
            raise ApiError(-1, "portal.shownList is a list of portal ids")
        default_id = self.text_arg(portal, "defaultId", PORTAL_ID_LENGTH_MAX)
        return self.deployment_patch(ctx, row, {"portal": {
            "mode": portal["mode"], "shownList": shown_list, "defaultId": default_id, "isSwitcherOn": portal.get("isSwitcherOn") is not False,
        }})

    # ------------------------------------------------------------- versions

    def pin_answer(self, row):
        pin = row.get("pin") or {}
        mode = pin.get("mode") if pin.get("mode") in PIN_MODE_LIST else PIN_MODE_LIVE
        return {"mode": mode, "versionByDocPageId": {key: int(value) for key, value in (pin.get("versionByDocPageId") or {}).items()} if mode == PIN_MODE_VERSION else {}}

    def mount_version_list_read(self, ctx, deployment_row):
        """the doc pages the workspace of a deployment mounts now, each with
        its versions: [{ alias, docPageId, name, versionLast, versionAt,
        isChanged, versionPinned }]. None: the workspace is gone."""
        source = deployment_row.get("source") or {}
        reader = deploy_source.VaultReader(_PeerOf(self, self.peer_vault, "vault", ctx), ctx.user_id, self.transfer)
        try:
            workspace = reader.workspace_get(source.get("vaultId"), source.get("workspaceId"))
            if workspace is None:
                return None
            pin = self.pin_answer(deployment_row)
            mount_list = []
            for mount in workspace.get("mountList") or []:
                page = reader.doc_page_get(source["vaultId"], mount["docPageId"]) or {}
                version = page.get("version") or {}
                mount_list.append({
                    "alias": mount["alias"], "docPageId": mount["docPageId"], "name": page.get("name") or mount.get("docPageName") or "",
                    "versionLast": int(version.get("last") or 0), "versionAt": int(version.get("at") or 0), "isChanged": bool(version.get("isChanged")),
                    "versionPinned": int(pin["versionByDocPageId"].get(mount["docPageId"]) or 0) if pin["mode"] == PIN_MODE_VERSION else 0,
                })
            return mount_list
        except SourceError as error:
            raise ApiError(-2, str(error), {"reason": REASON_NOT_REACHED, "service": "vault"})

    def pin_latest_build(self, ctx, deployment_row):
        """every doc page the workspace mounts, at its latest version: the
        pin an upgrade sets. a doc page with no version refuses it."""
        mount_list = self.mount_version_list_read(ctx, deployment_row)
        if mount_list is None:
            raise ApiError(-3, f"the workspace of the deployment {deployment_row.get('name')} is gone")
        none_list = [one for one in mount_list if not one["versionLast"]]
        if none_list:
            raise ApiError(-2, f"{', '.join(one['name'] or one['alias'] for one in none_list)} has no version yet: push one, or freeze one in the vault", {
                "reason": REASON_NO_VERSION, "docPageIdList": [one["docPageId"] for one in none_list],
            })
        return {"mode": PIN_MODE_VERSION, "versionByDocPageId": {one["docPageId"]: one["versionLast"] for one in mount_list}}

    def deployment_version_set(self, ctx, args):
        """what the deployment builds of its doc pages: what they hold now
        (live), or one version of each (version: versionByDocPageId, or
        isLatest: each at its latest version). shown by the next build."""
        row = self.deployment_row_get(ctx, args)
        mode = args.get("mode")
        if mode not in PIN_MODE_LIST:
            raise ApiError(-1, f"mode is one of {', '.join(PIN_MODE_LIST)}")
        if mode == PIN_MODE_LIVE:
            return self.deployment_patch(ctx, row, {"pin": {"mode": PIN_MODE_LIVE, "versionByDocPageId": {}}})
        if bool_arg(args.get("isLatest")):
            return self.deployment_patch(ctx, row, {"pin": self.pin_latest_build(ctx, row)})
        value = args.get("versionByDocPageId")
        if not isinstance(value, dict) or any(not isinstance(one, int) or isinstance(one, bool) or one < 1 for one in value.values()):
            raise ApiError(-1, "versionByDocPageId is a mapping { docPageId: version number }, or isLatest: true")
        mount_list = self.mount_version_list_read(ctx, row)
        if mount_list is None:
            raise ApiError(-3, "the workspace of the deployment is gone")
        mount_by_id = {one["docPageId"]: one for one in mount_list}
        unknown_list = [one for one in value if one not in mount_by_id]
        if unknown_list:
            raise ApiError(-1, f"the workspace mounts no doc page {', '.join(unknown_list)}")
        missing_list = [one["name"] or one["alias"] for one in mount_list if one["docPageId"] not in value]
        if missing_list:
            raise ApiError(-1, f"a deployment that names versions names one of every doc page it mounts: {', '.join(missing_list)} has none")
        reader = deploy_source.VaultReader(_PeerOf(self, self.peer_vault, "vault", ctx), ctx.user_id, self.transfer)
        source = row.get("source") or {}
        for doc_page_id, version in value.items():
            try:
                is_there = reader.version_get(source.get("vaultId"), doc_page_id, version) is not None
            except SourceError as error:
                raise ApiError(-2, str(error), {"reason": REASON_NOT_REACHED, "service": "vault"})
            if not is_there:
                raise ApiError(-3, f"{mount_by_id[doc_page_id]['name']} has no version {version}")
        return self.deployment_patch(ctx, row, {"pin": {"mode": PIN_MODE_VERSION, "versionByDocPageId": {key: int(one) for key, one in value.items()}}})

    def deployment_delete(self, ctx, args):
        """refused while a target shows a release of the deployment. its
        builds go with it."""
        row = self.deployment_row_get(ctx, args)
        row_list = self.db.query(ctx.pk, "")
        held_list = [
            one["targetId"] for one in self.rows_of(row_list, SK_TARGET)
            if one.get("releaseId") and any(part["deploymentId"] == row["deploymentId"] for part in self.target_part_list(one))
        ]
        if held_list:
            raise ApiError(-2, f"{len(held_list)} target(s) show this deployment: withdraw it there first", {"reason": REASON_HELD, "targetIdList": held_list})
        product_list = [one["productId"] for one in self.rows_of(row_list, SK_PRODUCT) if any(part["deploymentId"] == row["deploymentId"] for part in one.get("partList") or [])]
        if product_list:
            raise ApiError(-2, f"{len(product_list)} product(s) name this deployment as a part: take it out of them first", {"reason": REASON_HELD, "productIdList": product_list})
        key_list = [(ctx.pk, row["sk"])]
        for build in self.rows_of(row_list, SK_BUILD):
            if build["deploymentId"] == row["deploymentId"]:
                self.build_object_remove(ctx.user_id, build)
                key_list.append((ctx.pk, build["sk"]))
        key_list += [(ctx.pk, one["sk"]) for one in self.rows_of(row_list, SK_RELEASE) if one["deploymentId"] == row["deploymentId"]]
        self.db.batch_delete(key_list)
        return {}

    # ------------------------------------------------------------- the check

    def environment_resolve(self, ctx, environment_row, owner_id=""):
        """the libraries an environment names, as the code service has them
        now: (library list of the answer, { libraryType: { libraryId, isFound,
        entryByName } }). a library that is gone or no longer exposed is not
        found, and nothing else fails for it. owner_id: the account that holds
        the environment, when it is another one: its libraries are read as
        that account, for the account of the request (found only when shared)."""
        library_list, library_by_type = [], {}
        for one in (environment_row or {}).get("libraryList") or []:
            data = self.peer_data(self.peer_code, "code", ctx, "GET", "/expose/library/get", self.code_args(ctx, owner_id, {"libraryId": one["libraryId"], "revision": one["revision"]}), user_id=owner_id or None)
            latest = self.peer_data(self.peer_code, "code", ctx, "GET", "/expose/library/get", self.code_args(ctx, owner_id, {"libraryId": one["libraryId"]}), user_id=owner_id or None) if data is not None else None
            library_list.append(dict(
                one, isFound=data is not None,
                revisionLatest=int((latest or {}).get("revision", one["revision"])) if data is not None else 0,
            ))
            library_by_type[one["libraryType"]] = {
                "libraryId": one["libraryId"], "revision": one["revision"], "isFound": data is not None,
                "entryByName": {entry["name"]: entry for entry in (data or {}).get("entryList") or []},
            }
        return library_list, library_by_type

    def check_build(self, ctx, row):
        """what the workspace of a deployment needs, against what its
        environment provides: read from the two other services as they are now."""
        source = row.get("source") or {}
        reader = deploy_source.VaultReader(_PeerOf(self, self.peer_vault, "vault", ctx), ctx.user_id, self.transfer)
        try:
            workspace = reader.workspace_get(source.get("vaultId"), source.get("workspaceId"))
            mount_list, model_by_alias = [], {}
            pin = self.pin_answer(row)
            version_problem_list = []
            for index, mount in enumerate((workspace or {}).get("mountList") or []):
                page = reader.doc_page_get(source["vaultId"], mount["docPageId"]) or {}
                version = page.get("version") or {}
                pinned = int(pin["versionByDocPageId"].get(mount["docPageId"]) or 0) if pin["mode"] == PIN_MODE_VERSION else 0
                name = page.get("name") or mount.get("docPageName") or ""
                mount_list.append({
                    "alias": mount["alias"], "docPageId": mount["docPageId"], "name": name,
                    "revision": int(page.get("revision") or 0), "state": page.get("state") or "active", "isMain": index == 0,
                    "versionLast": int(version.get("last") or 0), "versionAt": int(version.get("at") or 0), "versionPinned": pinned,
                })
                # a doc page the deployment names a version of is checked as that version holds it
                if pin["mode"] == PIN_MODE_VERSION and not pinned:
                    version_problem_list.append({"kind": "versionNone", "alias": mount["alias"], "message": f"The deployment names no version of {name} (mounted as {mount['alias']}): say its versions again."})
                    model_by_alias[mount["alias"]] = reader.model_get(source["vaultId"], mount["docPageId"])
                elif pinned and reader.version_get(source["vaultId"], mount["docPageId"], pinned) is None:
                    version_problem_list.append({"kind": "versionGone", "alias": mount["alias"], "message": f"{name} has no version {pinned} any more: name another one."})
                    model_by_alias[mount["alias"]] = None
                else:
                    model_by_alias[mount["alias"]] = reader.model_get(source["vaultId"], mount["docPageId"], pinned)
        except SourceError as error:
            raise ApiError(-2, str(error), {"reason": REASON_NOT_REACHED, "service": "vault"})
        environment_row, owner_id = self.environment_of(ctx, row)
        owner_id = owner_id if owner_id != ctx.user_id else ""
        library_list, library_by_type = self.environment_resolve(ctx, environment_row, owner_id)
        for library in library_by_type.values():
            library["ownerId"] = owner_id
        need_list = deploy_check.need_list_build(mount_list, model_by_alias, library_by_type)
        portal_list = deploy_check.portal_list_build(mount_list, model_by_alias, library_by_type)
        problem_list = deploy_check.problem_list_build(workspace, mount_list, model_by_alias, library_list, need_list) + version_problem_list
        if environment_row is None:
            problem_list.append({"kind": "environmentGone", "message": (
                "The environment offered to this workspace is no longer offered: the builder decides everything."
                if owner_id else "The environment of the deployment is gone: the builder decides everything."
            )})
        return {
            "deploymentId": row["deploymentId"],
            "isBuildable": deploy_check.is_buildable(problem_list),
            "source": {
                "vaultId": source.get("vaultId") or "", "workspaceId": source.get("workspaceId") or "",
                "name": (workspace or {}).get("name") or source.get("workspaceName") or "",
                "revision": int((workspace or {}).get("revision") or 0), "mountRevision": int((workspace or {}).get("mountRevision") or 0),
                "mountList": mount_list, "pin": pin,
            },
            "environment": {
                "environmentId": (environment_row or {}).get("environmentId") or "", "name": (environment_row or {}).get("name") or "",
                "revision": int((environment_row or {}).get("revision") or 0), "libraryList": library_list,
                # the account that holds it, when it is offered by another one
                "ownerId": owner_id,
            },
            "needList": need_list,
            "portalList": deploy_check.portal_shown_mark(portal_list, row.get("portal") or {}),
            "problemList": problem_list,
        }, library_by_type, portal_list

    def deployment_check(self, ctx, args):
        return {"check": self.check_build(ctx, self.deployment_row_get(ctx, args))[0]}

    # =============================================================== builds
    #
    # a build is made in two parts, by two hands. the service freezes what
    # goes in (an action of its worker: the source, the environment). a
    # builder, outside the service, makes the bundle of it: it asks for work
    # at the maintenance door (maintain_build_take), puts what it made
    # (maintain_build_upload) and says how it ended (maintain_build_done).

    def build_answer(self, ctx, row, row_list=None):
        result = row.get("result") or None
        source = dict(row.get("source") or {})
        for key in ("zipSize", "workspaceDir", "pageDirByAlias"):
            source.pop(key, None)
        return {
            "buildId": row["buildId"],
            "deploymentId": row["deploymentId"],
            "deploymentName": self.name_by_sk(row_list or [], f"{SK_DEPLOYMENT}{row['deploymentId']}") or row.get("deploymentName") or "",
            "status": row["status"],
            "statusHistory": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("statusHistory") or []],
            "source": source,
            "environment": dict(row.get("environment") or {}),
            "param": dict(row.get("param") or {}),
            "builder": dict(row["builder"]) if row.get("builder") else None,
            "result": {key: int(result.get(key) or 0) for key in ("fileCount", "size", "zipSize")} if result else None,
            "noteList": list(row.get("noteList") or []),
            "message": row.get("message") or "",
            "releaseCount": len([one for one in self.rows_of(row_list or [], SK_RELEASE) if one["buildId"] == row["buildId"]]),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeEnded": ctx.time_text(row.get("timeEnded")),
        }

    def build_row_get(self, ctx, args):
        return self.build_stale_end(ctx, self.row_get(ctx, args, "buildId", SK_BUILD, "build"))

    def build_status_patch(self, row, status, time_ms, actor, more=None):
        """what a row is patched with when its build comes to another status."""
        patch = dict(more or {}, status=status, statusHistory=history_add(row.get("statusHistory"), {"status": status, "time": time_ms, "actor": actor}))
        if status not in BUILD_STATUS_OPEN_LIST:
            patch["timeEnded"] = time_ms
        return patch

    def build_stale_end(self, ctx, row):
        """a build a builder took and did not end in time is failed: the
        builder is gone."""
        if row["status"] != BUILD_STATUS_BUILDING:
            return row
        if self.time_ms_get() - int(row.get("timeTaken") or row["timeCreated"]) <= int(self.config["buildTimeoutSec"]) * 1000:
            return row
        patch = self.build_status_patch(row, BUILD_STATUS_FAILED, self.time_ms_get(), {}, {"message": "the build did not end in time: its builder is gone", "takeId": ""})
        try:
            self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": patch, "cond": [("eq", "takeId", row.get("takeId") or "")]}])
        except DbConflict:
            return self.db.get(row["pk"], row["sk"]) or row
        return dict(row, **patch)

    def build_list(self, ctx, args):
        row_list = [self.build_stale_end(ctx, row) if row["sk"].startswith(SK_BUILD) else row for row in self.db.query(ctx.pk, "")]
        deployment_id = self.id_arg(args, "deploymentId") if args.get("deploymentId") else ""
        return {"buildList": [
            self.build_answer(ctx, row, row_list) for row in reversed(self.rows_of(row_list, SK_BUILD))
            if not deployment_id or row["deploymentId"] == deployment_id
        ]}

    def build_get(self, ctx, args):
        return {"build": self.build_answer(ctx, self.build_row_get(ctx, args), self.db.query(ctx.pk, ""))}

    def build_live_target_list(self, ctx, build_id):
        return [
            one["targetId"] for one in self.db.query(ctx.pk, SK_TARGET)
            if one.get("releaseId") and any(part.get("buildId") == build_id for part in self.target_part_list(one))
        ]

    def build_object_remove(self, user_id, row):
        self.bucket.delete_prefix(key_build_prefix(user_id, row["buildId"]))

    def build_room_make(self, ctx, deployment_id, row_list):
        """before a build is made: refused when as many are open as may be;
        and the oldest ended ones of the deployment that are placed nowhere
        are dropped, so a deployment keeps its latest builds (buildKeepMax)."""
        build_list = self.rows_of(row_list, SK_BUILD)
        open_count = len([row for row in build_list if row["status"] in BUILD_STATUS_OPEN_LIST])
        if open_count >= int(self.limit["buildOpenCountMax"]):
            raise ApiError(-10, f"{open_count} builds are not ended yet: wait for one, or cancel one", {"limit": "buildOpenCountMax"}, 429)
        live_set = {part.get("buildId") for one in self.rows_of(row_list, SK_TARGET) if one.get("releaseId") for part in self.target_part_list(one)}
        ended_list = [
            row for row in reversed(build_list)
            if row["deploymentId"] == deployment_id and row["status"] not in BUILD_STATUS_OPEN_LIST and row["buildId"] not in live_set
        ]
        for row in ended_list[max(0, int(self.limit["buildKeepMax"]) - 1):]:
            self.build_object_remove(ctx.user_id, row)
            self.db.batch_delete([(ctx.pk, row["sk"])])

    def build_create(self, ctx, args):
        """a build of a deployment, begun: its source is frozen by an action,
        then it waits for a builder."""
        deployment_row = self.deployment_row_get(ctx, args)
        self.build_room_make(ctx, deployment_row["deploymentId"], self.db.query(ctx.pk, ""))
        build_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": f"{SK_BUILD}{build_id}", "buildId": build_id, "deploymentId": deployment_row["deploymentId"],
            "deploymentName": deployment_row.get("name") or "", "status": BUILD_STATUS_SOURCING,
            "statusHistory": [{"status": BUILD_STATUS_SOURCING, "time": ctx.time_ms, "actor": self.actor_of(ctx)}],
            "source": dict(deployment_row.get("source") or {}), "environment": {}, "param": {}, "builder": None,
            "takeId": "", "result": None, "noteList": [], "message": "", "actionIdActive": "",
            "timeCreated": ctx.time_ms,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        try:
            action_row = self.action_make(
                ctx, ACTION_KIND_BUILD_SOURCE, {"deploymentId": deployment_row["deploymentId"]}, {"kind": TARGET_KIND_BUILD, "id": build_id},
                deployment_row.get("name") or "", hold_row=row, hold_label="build",
            )
        except ApiError:
            self.db.batch_delete([(ctx.pk, row["sk"])])
            raise
        return {"build": self.build_answer(ctx, self.db.get(ctx.pk, row["sk"]), []), "action": self.action_answer(ctx, action_row)}

    def build_source_run(self, run):
        """the worker: the workspace read from the vault and kept as the
        source of the build, the environment resolved as the code service has
        it now. the build then waits for a builder."""
        ctx = _RunContext(self, run)
        pk = pk_user(run.user_id)
        row = self.db.get(pk, f"{SK_BUILD}{run.target_id}")
        if row is None or row["status"] != BUILD_STATUS_SOURCING:
            raise ActionRefusal("the build is gone, or was canceled")
        deployment_row = self.db.get(pk, f"{SK_DEPLOYMENT}{row['deploymentId']}")
        if deployment_row is None:
            raise ActionRefusal("the deployment of the build is gone")
        try:
            check, library_by_type, portal_list = self.check_build(ctx, deployment_row)
        except ApiError as error:
            raise ActionRefusal(str(error.message))
        note_list = [one["message"] for one in check["problemList"] if one["kind"] in ("libraryGone", "libraryBehind", "needMissing", "environmentGone")]
        param = {"portal": deploy_check.portal_param_build(deployment_row.get("portal") or {}, portal_list)}
        source_ref = deployment_row.get("source") or {}
        reader = deploy_source.VaultReader(_PeerOf(self, self.peer_vault, "vault", ctx), run.user_id, self.transfer)
        dir_source = os.path.join(run.dir_work, "source")
        source = deploy_source.source_read(reader, source_ref.get("vaultId"), source_ref.get("workspaceId"), dir_source, self.limit, param["portal"], run.log, self.pin_answer(deployment_row))
        path_zip = os.path.join(run.dir_work, "source.zip")
        deploy_source.dir_zip_write(dir_source, path_zip)
        source["zipSize"] = os.path.getsize(path_zip)
        self.bucket.file_put(key_build_source(run.user_id, row["buildId"]), path_zip, CONTENT_TYPE_ZIP)
        run.log(f"the source is kept: {source['fileCount']} files, {source['zipSize']} bytes zipped")
        package_library = library_by_type.get(deploy_check.LIBRARY_TYPE_PACKAGE)
        order = {"packageList": [], "expect": {"mainProject": None}}
        if package_library and package_library.get("isFound"):
            for entry in package_library["entryByName"].values():
                data = entry.get("data") or {}
                if data.get("isMain"):
                    order["expect"]["mainProject"] = {"name": entry["name"], "version": data.get("version") or "", "commitSha": entry.get("commitSha") or ""}
                else:
                    order["packageList"].append({
                        "name": entry["name"], "commitId": entry.get("commitId") or "", "commitSha": entry.get("commitSha") or "",
                        "path": entry.get("path") or "", "libraryId": package_library["libraryId"], "revision": package_library["revision"],
                        "ownerId": package_library.get("ownerId") or "",
                    })
        time_now = self.time_ms_get()
        patch = self.build_status_patch(row, BUILD_STATUS_QUEUED, time_now, actor_build(run.user_id, ""), {
            "source": source, "param": param, "noteList": note_list, "order": order, "timeQueued": time_now,
            "environment": {
                "environmentId": check["environment"]["environmentId"], "name": check["environment"]["name"], "revision": check["environment"]["revision"],
                "ownerId": check["environment"]["ownerId"],
                "libraryList": [{key: one[key] for key in ("libraryType", "libraryId", "libraryName", "revision")} for one in check["environment"]["libraryList"]],
            },
        })
        try:
            self.db.transact([
                {"op": "update", "pk": pk, "sk": row["sk"], "set": patch, "cond": [("eq", "status", BUILD_STATUS_SOURCING)]},
                {"op": "put", "row": {"pk": PK_BUILD_QUEUE, "sk": sk_queue(time_now, run.user_id, row["buildId"]), "userId": run.user_id, "buildId": row["buildId"]}},
            ])
        except DbConflict:
            raise ActionRefusal("the build was canceled while its source was read")
        run.log("waiting for a builder")
        return {"buildId": row["buildId"], "fileCount": source["fileCount"], "size": source["size"]}

    def build_cancel(self, ctx, args):
        """a build that is not ended, ended as canceled: a builder that has
        it is told when it says it is done."""
        row = self.build_row_get(ctx, args)
        if row["status"] not in BUILD_STATUS_OPEN_LIST:
            return {"build": self.build_answer(ctx, row, self.db.query(ctx.pk, ""))}
        patch = self.build_status_patch(row, BUILD_STATUS_CANCELED, ctx.time_ms, self.actor_of(ctx), {"takeId": ""})
        try:
            self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": patch, "cond": [("eq", "status", row["status"])]}])
        except DbConflict:
            raise ApiError(-2, "the build came to another state meanwhile: read it again", {"reason": REASON_CHANGED})
        if row.get("timeQueued"):
            self.db.batch_delete([(PK_BUILD_QUEUE, sk_queue(row["timeQueued"], ctx.user_id, row["buildId"]))])
        return {"build": self.build_answer(ctx, dict(row, **patch), self.db.query(ctx.pk, ""))}

    def build_delete(self, ctx, args):
        """refused while a target shows the build."""
        row = self.build_row_get(ctx, args)
        held_list = self.build_live_target_list(ctx, row["buildId"])
        if held_list:
            raise ApiError(-2, f"{len(held_list)} target(s) show this build: place another one there, or withdraw it", {"reason": REASON_HELD, "targetIdList": held_list})
        if row["status"] in BUILD_STATUS_OPEN_LIST:
            raise ApiError(-2, "the build is not ended: cancel it first", {"reason": REASON_BUSY})
        self.build_object_remove(ctx.user_id, row)
        self.db.batch_delete([(ctx.pk, row["sk"])])
        return {}

    def build_url(self, ctx, args):
        """where a part of a build is downloaded from: its bundle, its source, its log."""
        row = self.build_row_get(ctx, args)
        part = args.get("part") or BUILD_PART_BUNDLE
        name = file_name_safe(row.get("deploymentName") or "build")
        key, file_name = {
            BUILD_PART_BUNDLE: (key_build_bundle(ctx.user_id, row["buildId"]), f"{name}-{row['buildId']}.zip"),
            BUILD_PART_SOURCE: (key_build_source(ctx.user_id, row["buildId"]), f"{name}-{row['buildId']}-source.zip"),
            BUILD_PART_LOG: (key_build_log(ctx.user_id, row["buildId"]), f"{name}-{row['buildId']}-log.txt"),
        }.get(part, (None, None))
        if key is None:
            raise ApiError(-1, f"part is {BUILD_PART_BUNDLE}, {BUILD_PART_SOURCE} or {BUILD_PART_LOG}")
        size = self.bucket.head(key)
        if size is None:
            raise ApiError(-3, f"the build has no {part}" + (" yet" if row["status"] in BUILD_STATUS_OPEN_LIST else ""))
        expire_sec = int(self.config["urlExpireSec"])
        return {"url": self.bucket.url_download(key, expire_sec, file_name), "fileName": file_name, "size": size, "expireSec": expire_sec}

    def build_file_list(self, ctx, args):
        """the folders and files of the bundle directly below a path."""
        row = self.build_row_get(ctx, args)
        path = self.text_arg(args, "path", 1000).strip("/")
        cache_key = (ctx.user_id, row["buildId"])
        file_list = self._file_list_cache.get(cache_key)
        if file_list is None:
            data = self.bucket.get(key_build_file_list(ctx.user_id, row["buildId"]))
            if data is None:
                raise ApiError(-3, "the build has no bundle")
            file_list = json.loads(data)
            cache_put(self._file_list_cache, cache_key, file_list, FILE_LIST_CACHE_MAX)
        prefix = f"{path}/" if path else ""
        dir_by_name, item_list = {}, []
        for one in file_list:
            if not one["path"].startswith(prefix):
                continue
            name, sep, _rest = one["path"][len(prefix):].partition("/")
            if sep:
                folder = dir_by_name.setdefault(name, {"name": name, "kind": "dir", "size": 0, "fileCount": 0})
                folder["size"] += int(one["size"])
                folder["fileCount"] += 1
            else:
                item_list.append({"name": name, "kind": "file", "size": int(one["size"])})
        if path and not dir_by_name and not item_list:
            raise ApiError(-3, f"the bundle has no folder {path}")
        return {"buildId": row["buildId"], "path": path, "itemList": sorted(dir_by_name.values(), key=lambda one: one["name"]) + sorted(item_list, key=lambda one: one["name"])}

    # ---------------------------------------------------- the door of a builder

    def maintain_build_take(self, ctx, args):
        """the oldest build that waits, given to the builder that asks: it is
        building from now, and taken (takeId). nothing waits: order null."""
        builder = args.get("builder") if isinstance(args.get("builder"), dict) else {}
        toolchain = builder.get("toolchain") if isinstance(builder.get("toolchain"), dict) else {}
        builder_answer = {
            "name": str(builder.get("name") or "")[:NAME_LENGTH_MAX],
            "toolchain": {key: str(toolchain.get(key) or "")[:NAME_LENGTH_MAX] for key in ("name", "version", "commit")},
        }
        for queue_row in self.db.query(PK_BUILD_QUEUE, ""):
            pk = pk_user(queue_row["userId"])
            row = self.db.get(pk, f"{SK_BUILD}{queue_row['buildId']}")
            if row is None or row["status"] != BUILD_STATUS_QUEUED:
                self.db.batch_delete([(PK_BUILD_QUEUE, queue_row["sk"])])  # canceled or removed meanwhile
                continue
            take_id = self.id_random_make()
            time_now = self.time_ms_get()
            patch = self.build_status_patch(row, BUILD_STATUS_BUILDING, time_now, {}, {"takeId": take_id, "timeTaken": time_now, "builder": builder_answer})
            try:
                self.db.transact([
                    {"op": "delete", "pk": PK_BUILD_QUEUE, "sk": queue_row["sk"], "cond": [("exists",)]},
                    {"op": "update", "pk": pk, "sk": row["sk"], "set": patch, "cond": [("eq", "status", BUILD_STATUS_QUEUED)]},
                ])
            except DbConflict:
                continue  # another builder took it
            return {"order": self.order_build(queue_row["userId"], dict(row, **patch))}
        return {"order": None}

    def order_build(self, user_id, row):
        """what a builder is told of one build: where its source is, and the
        packages its environment names, each with the zip of its commit."""
        expire_sec = int(self.config["uploadExpireSec"])
        order_kept = row.get("order") or {}
        ctx = _DoorContext(self, user_id)
        package_list = []
        for one in order_kept.get("packageList") or []:
            url = ""
            try:
                # a package of a library of another account (an environment offered): asked as its owner, for this account
                answer = self.peer_ask(
                    self.peer_code, "code", ctx, "POST", "/expose/commit/url",
                    self.code_args(ctx, one.get("ownerId") or "", {"libraryId": one["libraryId"], "revision": one["revision"], "commitId": one["commitId"]}),
                    user_id=one.get("ownerId") or None,
                )
                url = (answer.get("data") or {}).get("url") or "" if answer["code"] == 0 else ""
            except PeerNotReached:
                pass
            package_list.append({"name": one["name"], "commitSha": one.get("commitSha") or "", "path": one.get("path") or "", "url": url})
        source = row.get("source") or {}
        return {
            "userId": user_id, "buildId": row["buildId"], "takeId": row["takeId"], "timeoutSec": int(self.config["buildTimeoutSec"]),
            "source": {"url": self.bucket.url_get(key_build_source(user_id, row["buildId"]), expire_sec), "size": int(source.get("zipSize") or 0)},
            "workspaceDir": source.get("workspaceDir") or deploy_source.DIR_WORKSPACE,
            "pageDirByAlias": dict(source.get("pageDirByAlias") or {}),
            "packageList": package_list,
            "expect": dict(order_kept.get("expect") or {"mainProject": None}),
        }

    def build_taken_get(self, ctx, args):
        """the build a builder says it has: still building, and still its own."""
        user_id = ctx.user_id or str(args.get("userId") or "")
        row = self.db.get(pk_user(user_id), f"{SK_BUILD}{self.id_arg(args, 'buildId')}")
        if row is None:
            raise ApiError(-3, "no such build")
        row = self.build_stale_end(ctx, row)
        if row["status"] != BUILD_STATUS_BUILDING or not args.get("takeId") or row.get("takeId") != args.get("takeId"):
            raise ApiError(-2, "the build is no longer this builder's: it was canceled, or failed for taking too long", {"reason": REASON_CHANGED})
        return user_id, row

    def maintain_build_upload(self, ctx, args):
        """where a builder puts a part of what it made."""
        user_id, row = self.build_taken_get(ctx, args)
        part = args.get("part")
        if part not in (BUILD_PART_BUNDLE, BUILD_PART_LOG):
            raise ApiError(-1, f"part is {BUILD_PART_BUNDLE} or {BUILD_PART_LOG}")
        size = self.int_arg(args, "size", None, 0, 10 ** 12)
        if size is None:
            raise ApiError(-1, "size is the number of bytes to send")
        if part == BUILD_PART_BUNDLE and size > int(self.limit["bundleSizeMax"]):
            raise ApiError(-10, f"a bundle is at most {self.limit['bundleSizeMax']} bytes zipped", {"limit": "bundleSizeMax"})
        key, content_type = (key_build_bundle(user_id, row["buildId"]), CONTENT_TYPE_ZIP) if part == BUILD_PART_BUNDLE else (key_build_log(user_id, row["buildId"]), CONTENT_TYPE_TEXT)
        expire_sec = int(self.config["uploadExpireSec"])
        return {"url": self.bucket.url_put(key, expire_sec, size, content_type), "method": "PUT", "headerMap": {"Content-Type": content_type}, "expireSec": expire_sec}

    def maintain_build_done(self, ctx, args):
        """how a builder ended a build: built (its bundle is there), or failed."""
        user_id, row = self.build_taken_get(ctx, args)
        time_now = self.time_ms_get()
        note_list = list(row.get("noteList") or []) + [str(one)[:500] for one in (args.get("noteList") or []) if isinstance(one, str)][:20]
        if args.get("isOk") is True:
            result = args.get("result") if isinstance(args.get("result"), dict) else {}
            file_list = [{"path": str(one["path"]), "size": int(one.get("size") or 0)} for one in result.get("fileList") or [] if isinstance(one, dict) and one.get("path")]
            zip_size = self.bucket.head(key_build_bundle(user_id, row["buildId"]))
            if zip_size is None:
                raise ApiError(-2, "the bundle of the build was not put: put it, then say it is done", {"reason": REASON_NOT_BUILT})
            if len(file_list) > int(self.limit["bundleFileCountMax"]):
                raise ApiError(-10, f"a bundle holds at most {self.limit['bundleFileCountMax']} files", {"limit": "bundleFileCountMax"})
            self.bucket.put(key_build_file_list(user_id, row["buildId"]), json_bytes(file_list), CONTENT_TYPE_JSON)
            patch = self.build_status_patch(row, BUILD_STATUS_BUILT, time_now, {}, {
                "result": {"fileCount": len(file_list), "size": sum(one["size"] for one in file_list), "zipSize": zip_size},
                "noteList": note_list, "takeId": "",
            })
        else:
            patch = self.build_status_patch(row, BUILD_STATUS_FAILED, time_now, {}, {
                "message": str(args.get("message") or "the builder failed")[:600], "noteList": note_list, "takeId": "",
            })
        try:
            self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": patch, "cond": [("eq", "takeId", row["takeId"])]}])
        except DbConflict:
            raise ApiError(-2, "the build is no longer this builder's", {"reason": REASON_CHANGED})
        # an upgrade of a product waiting for this build goes on: placed once all its builds are built
        self.product_upgrade_advance(ctx if ctx.user_id == user_id else _DoorContext(self, user_id), row["buildId"])
        return {"build": self.build_answer(_DoorContext(self, user_id), dict(row, **patch), [])}

    # ============================================================== targets

    def target_url(self, row):
        return f"{self.edge.url_base}/{row['key']}/"

    def target_part_list(self, row):
        """what a target shows, as parts: [{ path, deploymentId, buildId }].
        a target of one deployment shows one part at its address; a product
        target the parts of its product as they were placed."""
        if not row.get("releaseId"):
            return []
        if row.get("productId"):
            return [dict(one) for one in row.get("partList") or []]
        return [{"path": PART_PATH_ENTRY, "deploymentId": row.get("deploymentId") or "", "buildId": row.get("buildId") or ""}]

    def target_answer(self, ctx, row, row_list):
        release = None
        view = None
        product_row = next((one for one in self.rows_of(row_list, SK_PRODUCT) if one["productId"] == row.get("productId")), None) if row.get("productId") else None
        if row.get("releaseId"):
            deployment_row = next((one for one in self.rows_of(row_list, SK_DEPLOYMENT) if one["deploymentId"] == row.get("deploymentId")), None)
            release = {
                "releaseId": row["releaseId"], "deploymentId": row.get("deploymentId") or "", "deploymentName": (deployment_row or {}).get("name") or "",
                "buildId": row.get("buildId") or "", "time": ctx.time_text(row.get("releaseTime")),
            }
            view = {"audience": self.view_answer(deployment_row or {})["audience"]}
        if row.get("productId"):
            # who sees a product is its role, whether it shows something yet or not
            view = {"audience": AUDIENCE_PERMISSION, "role": (product_row or {}).get("role") or ""}
        return {
            "targetId": row["targetId"],
            "name": row.get("name") or "",
            "note": row.get("note") or "",
            "targetType": row.get("targetType") or TARGET_TYPE_STATIC_SITE,
            "key": row["key"],
            "url": self.target_url(row),
            "addressList": [
                {"addressId": one["addressId"], "host": one["host"], "url": f"https://{one['host']}/", "status": one.get("status") or ADDRESS_STATUS_LIVE}
                for one in self.rows_of(row_list, SK_ADDRESS) if (one.get("endpoint") or {}).get("id") == row["targetId"]
            ],
            "product": {"productId": row["productId"], "name": (product_row or {}).get("name") or ""} if row.get("productId") else None,
            "release": release,
            "view": view,
            "status": row.get("status") or TARGET_STATUS_READY,
            "actionIdActive": row.get("actionIdActive") or "",
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def target_row_get(self, ctx, args, is_ready=True):
        row = self.row_get(ctx, args, "targetId", SK_TARGET, "target")
        if is_ready and row.get("status") != TARGET_STATUS_READY:
            raise ApiError(-2, "the target is being removed", {"reason": REASON_REMOVING, "actionId": row.get("actionIdActive") or ""})
        return row

    def target_list(self, ctx, args):
        row_list = self.db.query(ctx.pk, "")
        return {"targetList": [self.target_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_TARGET)]}

    def target_get(self, ctx, args):
        row = self.target_row_get(ctx, args, is_ready=False)
        row_list = self.db.query(ctx.pk, "")
        return {
            "target": self.target_answer(ctx, row, row_list),
            "releaseList": [self.release_answer(ctx, one, row_list) for one in reversed(self.rows_of(row_list, SK_RELEASE)) if one["targetId"] == row["targetId"]],
        }

    def target_create(self, ctx, args):
        """a target made at once, empty, with an address of its own. a target
        of the type product is made for one product, and shows that one only."""
        target_type = args.get("targetType") or TARGET_TYPE_STATIC_SITE
        if target_type not in [one["id"] for one in TARGET_TYPE_LIST]:
            raise ApiError(-1, f"targetType is one of {', '.join(one['id'] for one in TARGET_TYPE_LIST)}")
        product_row = None
        if target_type == TARGET_TYPE_PRODUCT:
            if not args.get("productId"):
                raise ApiError(-1, "a target of the type product is made for a product: name its productId")
            product_row = self.product_row_get(ctx, args)
        elif args.get("productId"):
            raise ApiError(-1, f"a product is shown by a target of the type {TARGET_TYPE_PRODUCT}")
        row_same_list = self.db.query(ctx.pk, SK_TARGET)
        self.limit_check(len(row_same_list), "targetCountMax", "targets")
        target_id = self.id_make()
        name_base = (product_row.get("name") or "Product") if product_row else "Site"
        for _attempt in range(5):
            key = self.id_random_make()[:KEY_LENGTH]
            row = {
                "pk": ctx.pk, "sk": f"{SK_TARGET}{target_id}", "targetId": target_id, "targetType": target_type, "key": key,
                "name": self.text_arg(args, "name", NAME_LENGTH_MAX) or name_next(name_base, [one.get("name") for one in row_same_list]),
                "note": self.text_arg(args, "note", NOTE_LENGTH_MAX), "status": TARGET_STATUS_READY, "actionIdActive": "",
                "releaseId": "", "deploymentId": "", "buildId": "", "releaseTime": 0,
                "productId": product_row["productId"] if product_row else "", "partList": [],
                "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
            }
            write_list = [
                {"op": "put", "row": row, "cond": [("absent",)]},
                # the key is the word of the target at its address: nobody else's
                {"op": "put", "row": {"pk": f"{PK_KEY}{key}", "sk": SK_ONE, "userId": ctx.user_id, "targetId": target_id}, "cond": [("absent",)]},
            ]
            if product_row:
                # the product still there: a target is never made for one that was removed meanwhile
                write_list.append({"op": "update", "pk": ctx.pk, "sk": product_row["sk"], "set": {"timeUpdated": ctx.time_ms}, "cond": [("exists",)]})
            try:
                self.db.transact(write_list)
                return {"target": self.target_answer(ctx, row, [product_row] if product_row else [])}
            except DbConflict:
                if product_row and self.db.get(ctx.pk, product_row["sk"]) is None:
                    raise ApiError(-3, f"no product {product_row['productId']}")
                continue
        raise ApiError(-2, "no free key was found for the target: ask again")

    def target_meta_set(self, ctx, args):
        row = self.target_row_get(ctx, args)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": self.meta_patch_read(ctx, args), "cond": [("exists",)]}])
        return {"target": self.target_get(ctx, args)["target"]}

    def target_delete(self, ctx, args):
        """a target removed by an action, with what it shows and its
        addresses. it answers nothing from now."""
        row = self.target_row_get(ctx, args)
        action_row = self.action_make(
            ctx, ACTION_KIND_TARGET_REMOVE, {"name": row.get("name") or ""}, {"kind": TARGET_KIND_TARGET, "id": row["targetId"]},
            row.get("name") or "", hold_row=row, hold_label="target", hold_set={"status": TARGET_STATUS_REMOVING},
        )
        self.edge.delete(f"{deploy_edge.ENTRY_KEY_TARGET}{row['key']}")
        for address in self.db.query(ctx.pk, SK_ADDRESS):
            if (address.get("endpoint") or {}).get("id") == row["targetId"]:
                self.edge.delete(f"{deploy_edge.ENTRY_KEY_HOST}{address['host']}")
        return {"action": self.action_answer(ctx, action_row)}

    def target_remove_run(self, run):
        pk = pk_user(run.user_id)
        row = self.db.get(pk, f"{SK_TARGET}{run.target_id}")
        if row is None:
            return {}
        self.bucket_site.delete_prefix(deploy_edge.site_target_prefix(run.user_id, row["targetId"]))
        key_list = [(pk, row["sk"]), (f"{PK_KEY}{row['key']}", SK_ONE)]
        for address in self.db.query(pk, SK_ADDRESS):
            if (address.get("endpoint") or {}).get("id") == row["targetId"]:
                key_list += [(pk, address["sk"]), (f"{PK_HOST}{address['host']}", SK_ONE)]
        key_list += [(pk, one["sk"]) for one in self.db.query(pk, SK_RELEASE) if one["targetId"] == row["targetId"]]
        self.db.batch_delete(key_list)
        run.log(f"removed the target {row.get('name')}")
        return {"targetId": row["targetId"]}

    # ---------------------------------------------------------------- the edge

    def edge_target_write(self, user_id, target_row):
        """what a target answers, told to the edge: the release it shows and
        who sees it, or nothing. who sees it is said by the deployment it
        shows, or by its product."""
        name = f"{deploy_edge.ENTRY_KEY_TARGET}{target_row['key']}"
        entry = self.edge_entry_build(user_id, target_row)
        if entry is None:
            self.edge.delete(name)
            return
        self.edge.put(name, deploy_edge.entry_text(entry))

    def edge_entry_build(self, user_id, target_row):
        """the entry of a target, or None when it answers nothing: it shows
        no release, it is being removed, or what says who sees it is gone."""
        if not target_row.get("releaseId") or target_row.get("status") != TARGET_STATUS_READY:
            return None
        pk = pk_user(user_id)
        prefix = deploy_edge.site_prefix(user_id, target_row["targetId"], target_row["releaseId"])
        if target_row.get("productId"):
            product_row = self.db.get(pk, f"{SK_PRODUCT}{target_row['productId']}")
            if product_row is None:
                return None
            return deploy_edge.entry_build(
                prefix, AUDIENCE_PERMISSION, int(product_row.get("epoch") or 1),
                deploy_edge.entry_query_build(product_row.get("entryPortalId") or ""), [one["key"] for one in product_row.get("gateList") or []],
            )
        deployment_row = self.db.get(pk, f"{SK_DEPLOYMENT}{target_row.get('deploymentId')}")
        if deployment_row is None:
            return None
        return deploy_edge.entry_build(prefix, self.view_answer(deployment_row)["audience"], int(deployment_row.get("viewEpoch") or 1))

    def maintain_edge_sync(self, ctx, args):
        """what every target answers, written again from the rows: every
        entry of a target that shows something, every host of an address, the
        secret of the way in. what the edge holds beyond that is removed."""
        entry_by_name = {deploy_edge.ENTRY_KEY_SECRET: self.edge.secret.decode("ascii")}
        for pk, sk in list(self.db.key_scan()):
            if pk.startswith(PK_KEY):
                key_row = self.db.get(pk, sk)
                target_row = self.db.get(pk_user(key_row["userId"]), f"{SK_TARGET}{key_row['targetId']}")
                entry = self.edge_entry_build(key_row["userId"], target_row) if target_row is not None else None
                if entry is not None:
                    entry_by_name[f"{deploy_edge.ENTRY_KEY_TARGET}{target_row['key']}"] = deploy_edge.entry_text(entry)
            elif pk.startswith(PK_HOST):
                host_row = self.db.get(pk, sk)
                if host_row.get("key"):
                    entry_by_name[f"{deploy_edge.ENTRY_KEY_HOST}{pk[len(PK_HOST):]}"] = host_row["key"]
        self.edge.sync(entry_by_name)
        return {"entryCount": len(entry_by_name)}

    # ============================================================= releases

    def release_answer(self, ctx, row, row_list):
        return {
            "releaseId": row["releaseId"],
            "targetId": row["targetId"],
            "targetName": self.name_by_sk(row_list, f"{SK_TARGET}{row['targetId']}") or row.get("targetName") or "",
            "deploymentId": row["deploymentId"],
            "deploymentName": self.name_by_sk(row_list, f"{SK_DEPLOYMENT}{row['deploymentId']}") or row.get("deploymentName") or "",
            "buildId": row["buildId"],
            # at a product target: the product, and its parts as they were placed
            **({
                "productId": row["productId"],
                "productName": self.name_by_sk(row_list, f"{SK_PRODUCT}{row['productId']}") or row.get("productName") or "",
                "partList": [dict(one) for one in row.get("partList") or []],
            } if row.get("productId") else {}),
            "status": row["status"],
            "statusHistory": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("statusHistory") or []],
            "fileCount": int(row.get("fileCount") or 0),
            "size": int(row.get("size") or 0),
            "message": row.get("message") or "",
            "timeCreated": ctx.time_text(row.get("timeCreated")),
        }

    def release_list(self, ctx, args):
        row_list = self.db.query(ctx.pk, "")
        deployment_id = self.id_arg(args, "deploymentId") if args.get("deploymentId") else ""
        target_id = self.id_arg(args, "targetId") if args.get("targetId") else ""
        return {"releaseList": [
            self.release_answer(ctx, row, row_list) for row in reversed(self.rows_of(row_list, SK_RELEASE))
            if (not deployment_id or row["deploymentId"] == deployment_id) and (not target_id or row["targetId"] == target_id)
        ]}

    def release_status_patch(self, row, status, time_ms, actor, more=None):
        return dict(more or {}, status=status, statusHistory=history_add(row.get("statusHistory"), {"status": status, "time": time_ms, "actor": actor}))

    def release_part_list_build(self, ctx, product_row, row_list):
        """the parts of a product as a release places them: each at the
        latest build of its deployment that was built. refused when the
        product has no entry part, or a part has nothing to place."""
        part_list = []
        build_list = list(reversed(self.rows_of(row_list, SK_BUILD)))
        for part in product_row.get("partList") or []:
            deployment_row = next((one for one in self.rows_of(row_list, SK_DEPLOYMENT) if one["deploymentId"] == part["deploymentId"]), None)
            where = f"the part at /{part['path']}"
            if deployment_row is None:
                raise ApiError(-2, f"{where} names a deployment that is gone", {"reason": REASON_NOT_PLACEABLE, "path": part["path"]})
            build_row = next((one for one in build_list if one["deploymentId"] == part["deploymentId"] and one["status"] == BUILD_STATUS_BUILT), None)
            if build_row is None:
                raise ApiError(-2, f"{where} ({deployment_row.get('name')}) has no build that was built: build it first", {"reason": REASON_NOT_BUILT, "path": part["path"], "deploymentId": part["deploymentId"]})
            part_list.append({
                "path": part["path"], "deploymentId": part["deploymentId"], "deploymentName": deployment_row.get("name") or "", "buildId": build_row["buildId"],
                # the versions its build was read at: what the product is at, once placed
                "versionByDocPageId": {one["docPageId"]: int(one.get("version") or 0) for one in (build_row.get("source") or {}).get("mountList") or []},
            })
        if not any(one["path"] == PART_PATH_ENTRY for one in part_list):
            raise ApiError(-2, "the product has no entry part (a part at /): nothing would open at its address", {"reason": REASON_NOT_PLACEABLE})
        # the entry part first: its files are placed before the parts below it
        return sorted(part_list, key=lambda one: one["path"])

    def release_product_create(self, ctx, args, target_row):
        """a product placed at its target, by an action: every part of it,
        as one release."""
        if args.get("deploymentId") or args.get("buildId"):
            raise ApiError(-1, "a target of a product is asked for by itself: what is placed is said by its product")
        row_list = self.db.query(ctx.pk, "")
        product_row = next((one for one in self.rows_of(row_list, SK_PRODUCT) if one["productId"] == target_row["productId"]), None)
        if product_row is None:
            raise ApiError(-3, "the product of the target is gone")
        part_list = self.release_part_list_build(ctx, product_row, row_list)
        part_entry = part_list[0]
        release_id = self.id_make()
        release_row = {
            "pk": ctx.pk, "sk": f"{SK_RELEASE}{release_id}", "releaseId": release_id, "targetId": target_row["targetId"],
            "targetName": target_row.get("name") or "", "deploymentId": part_entry["deploymentId"], "deploymentName": part_entry["deploymentName"],
            "buildId": part_entry["buildId"], "productId": product_row["productId"], "productName": product_row.get("name") or "", "partList": part_list,
            "status": RELEASE_STATUS_PLACING, "statusHistory": [{"status": RELEASE_STATUS_PLACING, "time": ctx.time_ms, "actor": self.actor_of(ctx)}],
            "fileCount": 0, "size": 0, "message": "", "timeCreated": ctx.time_ms,
        }
        action_row = self.action_make(
            ctx, ACTION_KIND_RELEASE_PLACE, {"releaseId": release_id, "productId": product_row["productId"], "deploymentId": part_entry["deploymentId"], "buildId": part_entry["buildId"]},
            {"kind": TARGET_KIND_TARGET, "id": target_row["targetId"]}, f"{product_row.get('name')} at {target_row.get('name')}",
            hold_row=target_row, hold_label="target", hold_cond=[("eq", "status", TARGET_STATUS_READY)],
            write_list=[{"op": "put", "row": release_row, "cond": [("absent",)]}],
        )
        return {"release": self.release_answer(ctx, release_row, row_list), "action": self.action_answer(ctx, action_row)}

    def release_create(self, ctx, args):
        """a build of a deployment placed at a target, by an action: the
        latest one that was built, or the one named. a target of a product
        takes its product instead (release_product_create)."""
        target_row = self.target_row_get(ctx, args)
        if target_row.get("productId"):
            return self.release_product_create(ctx, args, target_row)
        deployment_row = self.deployment_row_get(ctx, args)
        build_list = [one for one in reversed(self.db.query(ctx.pk, SK_BUILD)) if one["deploymentId"] == deployment_row["deploymentId"]]
        if args.get("buildId"):
            build_row = next((one for one in build_list if one["buildId"] == self.id_arg(args, "buildId")), None)
            if build_row is None:
                raise ApiError(-3, f"the deployment has no build {args['buildId']}")
        else:
            build_row = next((one for one in build_list if one["status"] == BUILD_STATUS_BUILT), None)
        if build_row is None or build_row["status"] != BUILD_STATUS_BUILT:
            raise ApiError(-2, "the deployment has no build that was built: build it first" if build_row is None else "that build was not built", {"reason": REASON_NOT_BUILT})
        release_id = self.id_make()
        release_row = {
            "pk": ctx.pk, "sk": f"{SK_RELEASE}{release_id}", "releaseId": release_id, "targetId": target_row["targetId"],
            "targetName": target_row.get("name") or "", "deploymentId": deployment_row["deploymentId"],
            "deploymentName": deployment_row.get("name") or "", "buildId": build_row["buildId"], "status": RELEASE_STATUS_PLACING,
            "statusHistory": [{"status": RELEASE_STATUS_PLACING, "time": ctx.time_ms, "actor": self.actor_of(ctx)}],
            "fileCount": 0, "size": 0, "message": "", "timeCreated": ctx.time_ms,
        }
        action_row = self.action_make(
            ctx, ACTION_KIND_RELEASE_PLACE, {"releaseId": release_id, "deploymentId": deployment_row["deploymentId"], "buildId": build_row["buildId"]},
            {"kind": TARGET_KIND_TARGET, "id": target_row["targetId"]}, f"{deployment_row.get('name')} at {target_row.get('name')}",
            hold_row=target_row, hold_label="target", hold_cond=[("eq", "status", TARGET_STATUS_READY)],
            write_list=[{"op": "put", "row": release_row, "cond": [("absent",)]}],
        )
        return {"release": self.release_answer(ctx, release_row, self.db.query(ctx.pk, "")), "action": self.action_answer(ctx, action_row)}

    def release_place_run(self, run):
        """the worker: the files of a bundle put into the site store beside
        what the target shows; once all are there the target turns to them
        (one write of its row, then one entry of the edge), and what it
        showed before is removed."""
        pk = pk_user(run.user_id)
        actor = actor_build(run.user_id, "")
        release_row = self.db.get(pk, f"{SK_RELEASE}{run.param['releaseId']}")
        target_row = self.db.get(pk, f"{SK_TARGET}{run.target_id}")
        if release_row is None or target_row is None:
            raise ActionRefusal("the release or its target is gone")
        try:
            return self.release_place(run, pk, actor, release_row, target_row)
        except Exception as error:
            message = str(error) if isinstance(error, self.ACTION_REFUSAL_CLASS_LIST) else f"the release failed: {type(error).__name__}"
            self.bucket_site.delete_prefix(f"{deploy_edge.site_prefix(run.user_id, target_row['targetId'], release_row['releaseId'])}/")
            self.db.transact([{
                "op": "update", "pk": pk, "sk": release_row["sk"],
                "set": self.release_status_patch(release_row, RELEASE_STATUS_FAILED, self.time_ms_get(), actor, {"message": message[:600]}), "cond": [("exists",)],
            }])
            raise

    def release_part_place(self, run, pk, prefix, part, top_name_set):
        """the files of one part put below the prefix of a release, at the
        path of the part -> (file count, size). top_name_set: the first
        words of the paths placed so far, so a part never lies over files of
        another one."""
        build_row = self.db.get(pk, f"{SK_BUILD}{part['buildId']}")
        if build_row is None or build_row["status"] != BUILD_STATUS_BUILT or self.db.get(pk, f"{SK_DEPLOYMENT}{part['deploymentId']}") is None:
            raise ActionRefusal("the build or the deployment of the release is gone")
        if part["path"] and part["path"] in top_name_set:
            raise ActionRefusal(f"the part at /{part['path']} would lie over files of the entry part: give it another path")
        path_zip = os.path.join(run.dir_work, "bundle.zip")
        self.bucket.file_get(key_build_bundle(run.user_id, build_row["buildId"]), path_zip)
        dir_bundle = os.path.join(run.dir_work, "bundle")
        prefix_part = f"{prefix}/{part['path']}" if part["path"] else prefix
        file_count, size = 0, 0
        with zipfile.ZipFile(path_zip) as zip_file:
            info_list = [info for info in zip_file.infolist() if not info.is_dir()]
            if len(info_list) > int(self.limit["bundleFileCountMax"]):
                raise ActionRefusal(f"the bundle holds more files than a target takes ({len(info_list)})")
            if not any(info.filename == deploy_edge.INDEX_NAME for info in info_list):
                raise ActionRefusal(f"the bundle has no {deploy_edge.INDEX_NAME} at its top: nothing would open at the address")
            for info in info_list:
                path = info.filename
                if path.startswith("/") or ".." in path.split("/") or "\\" in path:
                    raise ActionRefusal(f"a file of the bundle has no place in a site: {path}")
                path_file = zip_file.extract(info, dir_bundle)
                self.bucket_site.file_put(f"{prefix_part}/{path}", path_file, content_type_of(path))
                os.remove(path_file)
                file_count += 1
                size += info.file_size
                top_name_set.add(path.split("/")[0] if not part["path"] else part["path"])
        os.remove(path_zip)
        return file_count, size

    def release_place(self, run, pk, actor, release_row, target_row):
        # a release of one deployment is one part at the address; a release of a product its parts
        part_list = [dict(one) for one in release_row.get("partList") or []] if release_row.get("productId") else [
            {"path": PART_PATH_ENTRY, "deploymentId": release_row["deploymentId"], "buildId": release_row["buildId"]},
        ]
        prefix = deploy_edge.site_prefix(run.user_id, target_row["targetId"], release_row["releaseId"])
        file_count, size, top_name_set = 0, 0, set()
        for part in part_list:
            part_count, part_size = self.release_part_place(run, pk, prefix, part, top_name_set)
            file_count += part_count
            size += part_size
            if len(part_list) > 1:
                run.log(f"/{part['path']}: {part_count} files")
        run.log(f"{file_count} files are in place")
        time_now = self.time_ms_get()
        release_before_id = target_row.get("releaseId") or ""
        part_kept_list = [
            {"path": one["path"], "deploymentId": one["deploymentId"], "buildId": one["buildId"], "versionByDocPageId": dict(one.get("versionByDocPageId") or {})}
            for one in part_list
        ] if release_row.get("productId") else []
        write_list = [
            {"op": "update", "pk": pk, "sk": target_row["sk"], "cond": [("exists",), ("eq", "actionIdActive", run.action_row["actionId"])], "set": {
                "releaseId": release_row["releaseId"], "deploymentId": release_row["deploymentId"], "buildId": release_row["buildId"],
                "partList": part_kept_list, "releaseTime": time_now, "timeUpdated": time_now,
            }},
            {"op": "update", "pk": pk, "sk": release_row["sk"], "cond": [("exists",)],
             "set": self.release_status_patch(release_row, RELEASE_STATUS_LIVE, time_now, actor, {"fileCount": file_count, "size": size})},
        ]
        release_before_row = self.db.get(pk, f"{SK_RELEASE}{release_before_id}") if release_before_id else None
        if release_before_row is not None:
            write_list.append({
                "op": "update", "pk": pk, "sk": release_before_row["sk"], "cond": [("exists",)],
                "set": self.release_status_patch(release_before_row, RELEASE_STATUS_REPLACED, time_now, actor),
            })
        try:
            self.db.transact(write_list)
        except DbConflict:
            raise ActionRefusal("the target was changed while the files were placed")
        target_row.update(releaseId=release_row["releaseId"], deploymentId=release_row["deploymentId"], buildId=release_row["buildId"], partList=part_kept_list)
        self.edge_target_write(run.user_id, target_row)
        run.log("the target shows the release")
        if release_before_id:
            self.bucket_site.delete_prefix(f"{deploy_edge.site_prefix(run.user_id, target_row['targetId'], release_before_id)}/")
        return {"releaseId": release_row["releaseId"], "targetId": target_row["targetId"], "fileCount": file_count, "size": size, "url": self.target_url(target_row)}

    def release_withdraw(self, ctx, args):
        """what a target shows, taken off it: it answers nothing at once, and
        the files are removed by an action. the build stays."""
        target_row = self.target_row_get(ctx, args)
        release_id = target_row.get("releaseId") or ""
        if not release_id:
            raise ApiError(-3, "the target shows nothing")
        release_row = self.db.get(ctx.pk, f"{SK_RELEASE}{release_id}")
        write_list = []
        if release_row is not None:
            write_list.append({
                "op": "update", "pk": ctx.pk, "sk": release_row["sk"], "cond": [("exists",)],
                "set": self.release_status_patch(release_row, RELEASE_STATUS_WITHDRAWN, ctx.time_ms, self.actor_of(ctx)),
            })
        action_row = self.action_make(
            ctx, ACTION_KIND_RELEASE_REMOVE, {"releaseId": release_id}, {"kind": TARGET_KIND_TARGET, "id": target_row["targetId"]},
            target_row.get("name") or "", hold_row=target_row, hold_label="target",
            hold_set={"releaseId": "", "deploymentId": "", "buildId": "", "partList": [], "releaseTime": 0},
            hold_cond=[("eq", "status", TARGET_STATUS_READY), ("eq", "releaseId", release_id)], write_list=write_list,
        )
        self.edge.delete(f"{deploy_edge.ENTRY_KEY_TARGET}{target_row['key']}")
        return {"target": self.target_answer(ctx, self.db.get(ctx.pk, target_row["sk"]), self.db.query(ctx.pk, "")), "action": self.action_answer(ctx, action_row)}

    def release_remove_run(self, run):
        self.bucket_site.delete_prefix(f"{deploy_edge.site_prefix(run.user_id, run.target_id, run.param['releaseId'])}/")
        run.log("the files of the release are removed")
        return {"releaseId": run.param["releaseId"]}

    # ============================================================= the gate
    #
    # the way in of a target that not everybody sees: a visitor signed in
    # asks for a token of that target, and carries it as a cookie of it.

    def key_arg(self, args):
        key = args.get("key")
        if not isinstance(key, str) or not re.match(r"^[0-9a-z]{4,32}$", key):
            raise ApiError(-1, "key is the key of a target")
        return key

    def gate_place_get(self, args):
        """(owner user id, target row, deployment row, product row) of the
        target a way in is of, when it shows something: named by its key, or
        by a host that is an address of it (a way in opened without a key in
        its address). a target of one deployment has no product row, a
        product target no deployment row."""
        if args.get("key") is None and args.get("host") is not None:
            host_row = self.db.get(f"{PK_HOST}{self.host_arg(args, 'host')}", SK_ONE)
            if host_row is None or not host_row.get("key"):
                raise ApiError(-3, "nothing is at that address")
            key = host_row["key"]
        else:
            key = self.key_arg(args)
        key_row = self.db.get(f"{PK_KEY}{key}", SK_ONE)
        target_row = self.db.get(pk_user(key_row["userId"]), f"{SK_TARGET}{key_row['targetId']}") if key_row else None
        deployment_row, product_row = None, None
        if target_row is not None and target_row.get("releaseId") and target_row.get("status") == TARGET_STATUS_READY:
            if target_row.get("productId"):
                product_row = self.db.get(target_row["pk"], f"{SK_PRODUCT}{target_row['productId']}")
            else:
                deployment_row = self.db.get(target_row["pk"], f"{SK_DEPLOYMENT}{target_row.get('deploymentId')}")
        if deployment_row is None and product_row is None:
            raise ApiError(-3, "nothing is at that address")
        return key_row["userId"], target_row, deployment_row, product_row

    def gate_of(self, product_row, args):
        """the way in of a product a visitor asked for by its word, else its
        default one; None for a product that has none of its own."""
        gate_list = product_row.get("gateList") or []
        word = args.get("gate") if isinstance(args.get("gate"), str) else ""
        return next((one for one in gate_list if one["key"] == word), None) or next((one for one in gate_list if one.get("isDefault")), None)

    def gate_info(self, args):
        """what a visitor is told before signing in: what is there, and for
        whom; for a product, its way in."""
        _owner_id, target_row, deployment_row, product_row = self.gate_place_get(args)
        answer = {"key": target_row["key"], "auth": self.config.get("auth") or {}, "product": None, "gate": None, "gateList": []}
        if product_row is None:
            return dict(answer, name=deployment_row.get("name") or "", audience=self.view_answer(deployment_row)["audience"])
        gate = self.gate_of(product_row, args)
        return dict(
            answer, name=product_row.get("name") or "", audience=AUDIENCE_PERMISSION,
            product={"name": product_row.get("name") or "", "says": product_row.get("says") or ""},
            gate={key: gate[key] for key in ("key", "title", "says", "intent", "policy")} if gate else None,
            gateList=[{"key": one["key"], "title": one["title"], "intent": one["intent"]} for one in product_row.get("gateList") or []],
        )

    def gate_enter(self, ctx, args):
        """the token of a visitor for a target, when the visitor is of its
        audience: the one its deployment says, or, for a product, an account
        that holds the role of the product. this service gives no role: a
        refusal says the sign-up policy of the way in, which the page may ask
        the account service for."""
        owner_id, target_row, deployment_row, product_row = self.gate_place_get(args)
        if product_row is not None:
            audience, epoch = AUDIENCE_PERMISSION, int(product_row.get("epoch") or 1)
            role = product_row.get("role") or ""
            if ctx.user_id != owner_id and not (role and role in ctx.role_list):
                gate = self.gate_of(product_row, args)
                raise ApiError(-8, "this account does not hold the permission of this product", {
                    "reason": REASON_NOT_IN_AUDIENCE, "audience": audience, "role": role, "policy": (gate or {}).get("policy") or "",
                })
        else:
            view = self.view_answer(deployment_row)
            audience, epoch = view["audience"], int(deployment_row.get("viewEpoch") or 1)
            is_in = ctx.user_id == owner_id or audience in (AUDIENCE_PUBLIC, deploy_edge.AUDIENCE_ACCOUNT)
            if not is_in and audience == AUDIENCE_MEMBER:
                name_set = {str(ctx.user.get(key) or "").strip().lower() for key in ("username", "email")} | {ctx.user_id}
                name_set.discard("")
                is_in = bool(name_set & set(view["memberList"])) or bool(set(ctx.role_list) & set(view["roleList"]))
            if not is_in:
                raise ApiError(-8, "this site is not for this account", {"reason": REASON_NOT_IN_AUDIENCE, "audience": audience})
        expire_sec = int(self.config["gateTokenExpireSec"])
        token = deploy_edge.token_sign(self.edge.secret, target_row["key"], ctx.user_id, ctx.time_ms // 1000 + expire_sec, epoch)
        return {"token": token, "cookieName": deploy_edge.cookie_name(target_row["key"]), "maxAgeSec": expire_sec, "audience": audience}

    # ============================================================= products
    #
    # deployments of the account placed as one application for other people
    # (@react-doc/backend_remote/product/doc/README.md). a product is a row;
    # what it names is named, never copied: its parts are deployments of the
    # account (held: not removed while it names them), its role and the
    # sign-up policies of its ways in are names of things the accounts and
    # the shared config keep. this service gives no role and registers nobody.
    #
    # every change asks for the level system: a product lets other accounts in.

    def product_row_get(self, ctx, args):
        return self.row_get(ctx, args, "productId", SK_PRODUCT, "product")

    def product_answer(self, ctx, row, row_list):
        product_id = row["productId"]
        build_list = list(reversed(self.rows_of(row_list, SK_BUILD)))
        part_list = []
        for part in row.get("partList") or []:
            deployment_row = next((one for one in self.rows_of(row_list, SK_DEPLOYMENT) if one["deploymentId"] == part["deploymentId"]), None)
            part_list.append({
                "path": part["path"], "deploymentId": part["deploymentId"],
                "deploymentName": (deployment_row or {}).get("name") or "", "isEntry": part["path"] == PART_PATH_ENTRY,
                "buildReady": self.build_brief(ctx, next((one for one in build_list if one["deploymentId"] == part["deploymentId"] and one["status"] == BUILD_STATUS_BUILT), None)),
                # what its deployment builds of its doc pages: what they hold now, or versions
                "pin": self.pin_answer(deployment_row or {}),
            })
        target_list = [one for one in self.rows_of(row_list, SK_TARGET) if one.get("productId") == product_id]
        return {
            "productId": product_id,
            "name": row.get("name") or "",
            "says": row.get("says") or "",
            "note": row.get("note") or "",
            "permission": {"role": row.get("role") or ""},
            "partList": part_list,
            "entry": {"portalId": row.get("entryPortalId") or ""},
            "gateList": [dict(one) for one in row.get("gateList") or []],
            "placeList": [
                {
                    "targetId": one["targetId"], "targetName": one.get("name") or "", "url": self.target_url(one), "releaseId": one["releaseId"], "time": ctx.time_text(one.get("releaseTime")),
                    # the versions of the doc pages it shows there: the version the product is at
                    "partList": [{"path": part["path"], "versionByDocPageId": dict(part.get("versionByDocPageId") or {})} for part in one.get("partList") or []],
                }
                for one in target_list if one.get("releaseId")
            ],
            "targetCount": len(target_list),
            "upgrade": self.upgrade_answer(ctx, row.get("upgrade")),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def upgrade_answer(self, ctx, upgrade):
        if not upgrade:
            return None
        return {
            "status": upgrade.get("status") or "", "message": upgrade.get("message") or "",
            "buildIdList": list(upgrade.get("buildIdList") or []), "targetIdList": list(upgrade.get("targetIdList") or []),
            "versionByDocPageId": dict(upgrade.get("versionByDocPageId") or {}), "actor": upgrade.get("actor") or {},
            "time": ctx.time_text(upgrade.get("time")), "timeEnded": ctx.time_text(upgrade.get("timeEnded")),
        }

    def product_upgrade(self, ctx, args):
        """the product brought to the latest versions of its doc pages: the
        deployment of every part that names versions moved to the latest ones,
        every part built, and once every build is built, the product placed at
        every target that shows it (product_upgrade_advance). a part that
        follows what its doc pages hold is built again too."""
        self.system_check(ctx)
        row = self.product_row_get(ctx, args)
        if (row.get("upgrade") or {}).get("status") == UPGRADE_STATUS_BUILDING:
            raise ApiError(-2, "an upgrade of the product is being built", {"reason": REASON_BUSY, "buildIdList": list(row["upgrade"].get("buildIdList") or [])})
        row_list = self.db.query(ctx.pk, "")
        if not row.get("partList"):
            raise ApiError(-2, "the product has no part to upgrade", {"reason": REASON_NOT_PLACEABLE})
        # first every pin, so nothing is built when one doc page has no version
        pin_by_deployment = {}
        for part in row["partList"]:
            deployment_row = next((one for one in self.rows_of(row_list, SK_DEPLOYMENT) if one["deploymentId"] == part["deploymentId"]), None)
            if deployment_row is None:
                raise ApiError(-2, f"the part at /{part['path']} names a deployment that is gone", {"reason": REASON_NOT_PLACEABLE, "path": part["path"]})
            if self.pin_answer(deployment_row)["mode"] == PIN_MODE_VERSION:
                pin_by_deployment[deployment_row["deploymentId"]] = self.pin_latest_build(ctx, deployment_row)
        version_by_page = {}
        for deployment_id, pin in pin_by_deployment.items():
            deployment_row = next(one for one in self.rows_of(row_list, SK_DEPLOYMENT) if one["deploymentId"] == deployment_id)
            self.db.transact([{"op": "update", "pk": ctx.pk, "sk": deployment_row["sk"], "set": {"pin": pin, "timeUpdated": ctx.time_ms}, "cond": [("exists",)]}])
            version_by_page.update(pin["versionByDocPageId"])
        build_id_list = []
        for deployment_id in dict.fromkeys(part["deploymentId"] for part in row["partList"]):
            build_id_list.append(self.build_create(ctx, {"deploymentId": deployment_id})["build"]["buildId"])
        target_id_list = [one["targetId"] for one in self.rows_of(row_list, SK_TARGET) if one.get("productId") == row["productId"] and one.get("releaseId")]
        upgrade = {
            "status": UPGRADE_STATUS_BUILDING, "message": "", "buildIdList": build_id_list, "targetIdList": target_id_list,
            "versionByDocPageId": version_by_page, "actor": self.actor_of(ctx), "time": ctx.time_ms, "timeEnded": 0,
        }
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": {"upgrade": upgrade, "timeUpdated": ctx.time_ms}, "cond": [("exists",)]}])
        return {"product": self.product_answer(ctx, self.db.get(ctx.pk, row["sk"]), self.db.query(ctx.pk, ""))}

    def product_upgrade_advance(self, ctx, build_id=""):
        """an upgrade carried on, when one of its builds ended (build_id), or
        whenever the products of the account are read: every build built, the
        product placed at its targets; one failed or canceled, the upgrade
        failed, nothing placed."""
        for row in self.db.query(ctx.pk, SK_PRODUCT):
            upgrade = row.get("upgrade") or {}
            if upgrade.get("status") != UPGRADE_STATUS_BUILDING or (build_id and build_id not in (upgrade.get("buildIdList") or [])):
                continue
            build_row_list = [self.db.get(ctx.pk, f"{SK_BUILD}{one}") for one in upgrade.get("buildIdList") or []]
            ended_bad = [one for one in build_row_list if one is None or one["status"] in (BUILD_STATUS_FAILED, BUILD_STATUS_CANCELED)]
            time_now = self.time_ms_get()
            if ended_bad:
                message = "a build of the upgrade did not come out: " + "; ".join((one or {}).get("message") or (one or {}).get("status") or "it is gone" for one in ended_bad)
                patch = dict(upgrade, status=UPGRADE_STATUS_FAILED, message=message[:600], timeEnded=time_now)
            elif all(one["status"] == BUILD_STATUS_BUILT for one in build_row_list):
                placed_list, message_list = [], []
                for target_id in upgrade.get("targetIdList") or []:
                    target_row = self.db.get(ctx.pk, f"{SK_TARGET}{target_id}")
                    if target_row is None or target_row.get("productId") != row["productId"] or target_row.get("status") != TARGET_STATUS_READY:
                        continue
                    try:
                        self.release_product_create(ctx, {}, target_row)
                        placed_list.append(target_id)
                    except ApiError as error:
                        message_list.append(f"{target_row.get('name')}: {error.message}")
                patch = dict(upgrade, status=UPGRADE_STATUS_PLACED if not message_list else UPGRADE_STATUS_FAILED, message="; ".join(message_list)[:600], timeEnded=time_now)
            else:
                continue
            try:
                self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": {"upgrade": patch}, "cond": [("exists",)]}])
            except DbConflict:
                pass

    def product_list(self, ctx, args):
        row_list = self.db.query(ctx.pk, "")
        return {"productList": [self.product_answer(ctx, row, row_list) for row in self.rows_of(row_list, SK_PRODUCT)]}

    def product_get(self, ctx, args):
        row = self.product_row_get(ctx, args)
        row_list = self.db.query(ctx.pk, "")
        return {
            "product": self.product_answer(ctx, row, row_list),
            "targetList": [self.target_answer(ctx, one, row_list) for one in self.rows_of(row_list, SK_TARGET) if one.get("productId") == row["productId"]],
        }

    def product_create(self, ctx, args):
        """a product made at once: no part, no role, no way in of its own."""
        self.system_check(ctx)
        row_same_list = self.db.query(ctx.pk, SK_PRODUCT)
        self.limit_check(len(row_same_list), "productCountMax", "products")
        product_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": f"{SK_PRODUCT}{product_id}", "productId": product_id,
            "name": self.text_arg(args, "name", NAME_LENGTH_MAX) or name_next("Product", [one.get("name") for one in row_same_list]),
            "says": self.text_arg(args, "says", SAYS_LENGTH_MAX), "note": self.text_arg(args, "note", NOTE_LENGTH_MAX),
            "role": "", "partList": [], "entryPortalId": "", "gateList": [], "epoch": 1,
            "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        return {"product": self.product_answer(ctx, row, [])}

    def product_patch(self, ctx, row, patch, more_list=None, is_edge=False):
        """a product changed -> its answer. is_edge: the change is one the
        targets of the product answer by (who is let in, its ways in, its
        entry): their entries of the edge are written again."""
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": dict(patch, timeUpdated=ctx.time_ms), "cond": [("exists",)]}] + list(more_list or []))
        row_list = self.db.query(ctx.pk, "")
        if is_edge:
            for target in self.rows_of(row_list, SK_TARGET):
                if target.get("productId") == row["productId"] and target.get("releaseId"):
                    self.edge_target_write(ctx.user_id, target)
        return {"product": self.product_answer(ctx, self.db.get(ctx.pk, row["sk"]), row_list)}

    def product_meta_set(self, ctx, args):
        self.system_check(ctx)
        row = self.product_row_get(ctx, args)
        patch = self.meta_patch_read(ctx, args)
        if args.get("says") is not None:
            patch["says"] = self.text_arg(args, "says", SAYS_LENGTH_MAX)
        return self.product_patch(ctx, row, patch)

    def product_permission_set(self, ctx, args):
        """the role an account holds to be let in. a change turns every
        cookie given before it away."""
        self.system_check(ctx)
        row = self.product_row_get(ctx, args)
        permission = args.get("permission")
        role = permission.get("role") if isinstance(permission, dict) else None
        if not isinstance(role, str) or (role and not ROLE_REGEX.match(role)):
            raise ApiError(-1, "permission.role is the name of a role: one word, or '' for nobody but the owner")
        if role == (row.get("role") or ""):
            return {"product": self.product_answer(ctx, row, self.db.query(ctx.pk, ""))}
        return self.product_patch(ctx, row, {"role": role, "epoch": int(row.get("epoch") or 1) + 1}, is_edge=True)

    def word_check(self, word, label):
        if not isinstance(word, str) or not WORD_REGEX.match(word) or word == deploy_edge.GATE_DIR:
            raise ApiError(-1, f"{label} is one word of an address: lower case letters, digits and '-', starting with a letter")
        return word

    def product_part_set(self, ctx, args):
        """the parts of a product, whole: each a deployment of the account
        at a path of the product's address ('' : the entry part). shown with
        the next release."""
        self.system_check(ctx)
        row = self.product_row_get(ctx, args)
        value_list = args.get("partList")
        if not isinstance(value_list, list) or any(not isinstance(one, dict) for one in value_list):
            raise ApiError(-1, "partList is a list of { path, deploymentId }")
        self.limit_check(len(value_list) - 1, "productPartCountMax", "parts of a product")
        gate_key_set = {one["key"] for one in row.get("gateList") or []}
        part_list, more_list = [], []
        for value in value_list:
            path = value.get("path") or PART_PATH_ENTRY
            if path != PART_PATH_ENTRY:
                self.word_check(path, "the path of a part")
            if path in [one["path"] for one in part_list]:
                raise ApiError(-1, f"two parts at /{path}")
            if path in gate_key_set:
                raise ApiError(-1, f"/{path} is a way in of the product: a part takes another path")
            deployment_row = self.row_get(ctx, value, "deploymentId", SK_DEPLOYMENT, "deployment")
            part_list.append({"path": path, "deploymentId": deployment_row["deploymentId"]})
            # the deployment still there: a product never names one that was removed meanwhile
            if deployment_row["sk"] not in [one["sk"] for one in more_list]:
                more_list.append({"op": "update", "pk": ctx.pk, "sk": deployment_row["sk"], "set": {"timeUpdated": ctx.time_ms}, "cond": [("exists",)]})
        return self.product_patch(ctx, row, {"partList": sorted(part_list, key=lambda one: one["path"])}, more_list)

    def product_entry_set(self, ctx, args):
        """the portal of the entry part the bare address of a target leads
        to, at once and without a build."""
        self.system_check(ctx)
        row = self.product_row_get(ctx, args)
        entry = args.get("entry")
        if not isinstance(entry, dict):
            raise ApiError(-1, "entry is a mapping { portalId }")
        return self.product_patch(ctx, row, {"entryPortalId": self.text_arg(entry, "portalId", PORTAL_ID_LENGTH_MAX)}, is_edge=True)

    def product_gate_set(self, ctx, args):
        """the ways in of a product, whole: each a word of the address,
        what the page says there, what its form opens with, and the sign-up
        policy a person registers under there (a name: applied where accounts
        are made, never here)."""
        self.system_check(ctx)
        row = self.product_row_get(ctx, args)
        value_list = args.get("gateList")
        if not isinstance(value_list, list) or any(not isinstance(one, dict) for one in value_list):
            raise ApiError(-1, "gateList is a list of { key, title, says, intent, policy, isDefault }")
        self.limit_check(len(value_list) - 1, "productGateCountMax", "ways in of a product")
        part_path_set = {one["path"] for one in row.get("partList") or []}
        gate_list = []
        for value in value_list:
            key = self.word_check(value.get("key"), "the key of a way in")
            if key in [one["key"] for one in gate_list]:
                raise ApiError(-1, f"two ways in with the word {key}")
            if key in part_path_set:
                raise ApiError(-1, f"/{key} is a part of the product: a way in takes another word")
            intent = value.get("intent") or GATE_INTENT_SIGN_IN
            if intent not in GATE_INTENT_LIST:
                raise ApiError(-1, f"the intent of a way in is one of {', '.join(GATE_INTENT_LIST)}")
            policy = value.get("policy") or ""
            if not isinstance(policy, str) or (policy and not POLICY_NAME_REGEX.match(policy)):
                raise ApiError(-1, "the policy of a way in is the name of a sign-up policy: lower case letters, digits and '-'")
            gate_list.append({
                "key": key, "title": self.text_arg(value, "title", NAME_LENGTH_MAX), "says": self.text_arg(value, "says", SAYS_LENGTH_MAX),
                "intent": intent, "policy": policy, "isDefault": bool_arg(value.get("isDefault")),
            })
        default_list = [one for one in gate_list if one["isDefault"]]
        if len(default_list) > 1:
            raise ApiError(-1, "one way in is the default one")
        if gate_list and not default_list:
            gate_list[0]["isDefault"] = True
        entry = deploy_edge.entry_build("x" * 80, AUDIENCE_PERMISSION, 10 ** 9, deploy_edge.entry_query_build(row.get("entryPortalId") or ""), [one["key"] for one in gate_list])
        if len(deploy_edge.entry_text(entry)) > deploy_edge.ENTRY_TEXT_LENGTH_MAX:
            raise ApiError(-10, "the words of the ways in are longer together than a target is told: use shorter ones, or fewer", {"limit": "productGateCountMax"})
        return self.product_patch(ctx, row, {"gateList": gate_list}, is_edge=True)

    def policy_named_list(self):
        """the named sign-up policies of the backend, as its shared config
        says them: [{ name, mode, wayList, roleList }]. none where the
        deployment has no shared config, or its section does not read: said
        as none, since nothing here depends on it."""
        try:
            section = self.shared_config.section_get(SECTION_SIGN_UP) or {}
        except Exception:
            return []
        named = section.get("policyByName") if isinstance(section, dict) else None
        policy_list = []
        for name in sorted(named or {}):
            value = named[name] if isinstance(named[name], dict) else {}
            policy_list.append({
                "name": name, "mode": str(value.get("mode") or "closed"),
                "wayList": [str(one) for one in value.get("wayList") or []], "roleList": [str(one) for one in value.get("roleList") or []],
            })
        return policy_list

    def product_check(self, ctx, args):
        """whether a release of the product would have something to open,
        and what of it does not agree: its parts against the deployments and
        their builds, its entry against the portals of the entry part, its
        role and the policies of its ways in against the sign-up policies of
        the backend."""
        row = self.product_row_get(ctx, args)
        row_list = self.db.query(ctx.pk, "")
        product = self.product_answer(ctx, row, row_list)
        problem_list = []
        part_list = []
        for part in product["partList"]:
            is_found = any(one["deploymentId"] == part["deploymentId"] for one in self.rows_of(row_list, SK_DEPLOYMENT))
            part_list.append(dict(part, isFound=is_found))
            where = f"the part at /{part['path']}"
            if not is_found:
                problem_list.append({"kind": "partGone", "message": f"{where} names a deployment that is gone", "path": part["path"]})
            elif part["buildReady"] is None:
                problem_list.append({"kind": "partNotBuilt", "message": f"{where} ({part['deploymentName']}) has no build that was built", "path": part["path"]})
        part_entry = next((one for one in part_list if one["isEntry"]), None)
        if not part_list:
            problem_list.append({"kind": "noPart", "message": "the product has no part: nothing to show"})
        elif part_entry is None:
            problem_list.append({"kind": "noEntry", "message": "no part is at /: nothing would open at the address of the product"})
        is_placeable = not problem_list
        # the portals of the entry part: what the entry is picked among
        portal_list = []
        entry_portal_id = product["entry"]["portalId"]
        if part_entry is not None and part_entry["isFound"]:
            try:
                check = self.check_build(ctx, self.db.get(ctx.pk, f"{SK_DEPLOYMENT}{part_entry['deploymentId']}"))[0]
                portal_list = [
                    {"portalId": one["portalId"], "label": one.get("label") or "", "kind": one.get("kind") or "", "alias": one.get("alias") or "",
                     "objectName": one.get("objectName") or "", "isEntry": one["portalId"] == entry_portal_id}
                    for one in check["portalList"]
                ]
                # a portal of an object is known only where a type library of the environment says what the
                # type of the object declares: without one, an entry that is not listed is not known to be wrong
                is_type_known = any(one.get("libraryType") == "type" and one.get("isFound") for one in check["environment"]["libraryList"])
                if entry_portal_id and not any(one["isEntry"] for one in portal_list) and (is_type_known or not entry_portal_id.startswith("frontend:")):
                    problem_list.append({"kind": "entryUnknown", "message": "the entry names a portal the entry part does not list: the page opens what its build opens"})
            except ApiError as error:
                problem_list.append({"kind": "entryNotChecked", "message": f"the portals of the entry part were not read: {error.message}"})
        role = product["permission"]["role"]
        if not role:
            problem_list.append({"kind": "noRole", "message": "the product names no role: nobody but its owner is let in"})
        policy_list = [dict(one, isRoleGiven=bool(role) and role in one["roleList"]) for one in self.policy_named_list()]
        policy_by_name = {one["name"]: one for one in policy_list}
        for gate in product["gateList"]:
            if not gate["policy"]:
                continue
            policy = policy_by_name.get(gate["policy"])
            if policy is None:
                problem_list.append({"kind": "policyUnknown", "message": f"the way in {gate['key']} names the sign-up policy {gate['policy']}, which the backend has not: nobody registers there", "gateKey": gate["key"]})
            elif role and not policy["isRoleGiven"]:
                problem_list.append({"kind": "policyRoleNotGiven", "message": f"the sign-up policy {gate['policy']} of the way in {gate['key']} does not give the role {role}: a person registers there and is not let in", "gateKey": gate["key"]})
        return {"check": {
            "productId": row["productId"], "isPlaceable": is_placeable, "partList": part_list, "portalList": portal_list,
            "policyList": policy_list, "roleList": sorted({role for one in policy_list for role in one["roleList"]}), "problemList": problem_list,
        }}

    def product_delete(self, ctx, args):
        """refused while a target is made for the product."""
        self.system_check(ctx)
        row = self.product_row_get(ctx, args)
        held_list = [one["targetId"] for one in self.db.query(ctx.pk, SK_TARGET) if one.get("productId") == row["productId"]]
        if held_list:
            raise ApiError(-2, f"{len(held_list)} target(s) are made for this product: remove them first", {"reason": REASON_HELD, "targetIdList": held_list})
        self.db.batch_delete([(ctx.pk, row["sk"])])
        return {}

    # ================================================= addresses and domains
    #
    # a domain is shared by every account (rows s#domain); an address of a
    # target is the account's own (rows u#{userId} address#, and h#{host} so a
    # host is one address); an address of an endpoint of the backend itself
    # is shared again (rows s#address).

    def domain_answer(self, ctx, row, address_count):
        return {
            "domainId": row["domainId"], "name": row["name"], "status": row["status"],
            "statusHistory": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("statusHistory") or []],
            "message": row.get("message") or "", "addressCount": address_count, "timeCreated": ctx.time_text(row.get("timeCreated")),
        }

    def address_answer(self, ctx, row, label=""):
        endpoint = row.get("endpoint") or {}
        return {
            "addressId": row["addressId"], "host": row["host"], "url": f"https://{row['host']}/", "domainId": row.get("domainId") or "",
            "endpoint": {"kind": endpoint.get("kind") or "", "id": endpoint.get("id") or "", "label": label or endpoint.get("label") or ""},
            "scope": row.get("scope") or ADDRESS_SCOPE_ACCOUNT, "status": row.get("status") or ADDRESS_STATUS_LIVE,
            "message": row.get("message") or "", "timeCreated": ctx.time_text(row.get("timeCreated")),
        }

    def address_overview(self, ctx, row_list):
        """the domains, the endpoints of the backend with their addresses, and
        the addresses of the account."""
        domain_row_list = self.db.query(PK_DOMAIN, "")
        system_row_list = self.db.query(PK_ADDRESS_SYSTEM, "")
        account_row_list = self.rows_of(row_list, SK_ADDRESS)
        target_name_by_id = {one["targetId"]: one.get("name") or "" for one in self.rows_of(row_list, SK_TARGET)}
        label_by_endpoint = {one["endpointId"]: one.get("label") or "" for one in self.endpoint_list}
        account_list = [self.address_answer(ctx, row, target_name_by_id.get((row.get("endpoint") or {}).get("id"), "")) for row in account_row_list]
        system_list = [self.address_answer(ctx, row, label_by_endpoint.get((row.get("endpoint") or {}).get("id"), "")) for row in system_row_list]
        return {
            "domainList": [
                self.domain_answer(ctx, row, len([one for one in account_row_list + system_row_list if one.get("domainId") == row["domainId"]]))
                for row in domain_row_list
            ],
            "endpointList": [{
                "endpointId": one["endpointId"], "kind": one.get("kind") or "", "label": one.get("label") or "", "group": one.get("group") or "",
                "url": one.get("url") or "", "addressList": [each for each in system_list if each["endpoint"]["id"] == one["endpointId"]],
            } for one in self.endpoint_list],
            "addressList": account_list + system_list,
        }

    def domain_on_check(self):
        if self.domain_host is None:
            raise ApiError(-2, "this backend attaches no domains: nothing lets it", {"reason": REASON_DOMAIN_OFF})

    def host_arg(self, args, key):
        host = str(args.get(key) or "").strip().lower().rstrip(".")
        if not HOST_REGEX.match(host):
            raise ApiError(-1, f"{key} is a name like docs.example.dev")
        return host

    def domain_attach(self, ctx, args):
        """a domain the platform knows, made usable: every name below it can
        then be an address. asked again, it is ensured again."""
        self.system_check(ctx)
        self.domain_on_check()
        name = self.host_arg(args, "name")
        row = next((one for one in self.db.query(PK_DOMAIN, "") if one["name"] == name), None)
        if row is None:
            zone = self.domain_host.zone_find(name)
            if zone is None:
                raise ApiError(-3, f"the platform knows no domain {name}: it is registered or delegated there first")
            domain_id = self.id_make()
            row = {
                "pk": PK_DOMAIN, "sk": domain_id, "domainId": domain_id, "name": name, "zoneRef": zone["zoneRef"], "certRef": "",
                "status": DOMAIN_STATUS_ATTACHING, "statusHistory": [{"status": DOMAIN_STATUS_ATTACHING, "time": ctx.time_ms, "actor": self.actor_of(ctx)}],
                "message": "", "actionIdActive": "", "timeCreated": ctx.time_ms,
            }
            self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        action_row = self.action_make(
            ctx, ACTION_KIND_DOMAIN_ATTACH, {"name": name}, {"kind": TARGET_KIND_DOMAIN, "id": row["domainId"]}, name, hold_row=row, hold_label="domain",
            hold_set={"status": DOMAIN_STATUS_ATTACHING, "message": "", "statusHistory": history_add(row.get("statusHistory"), {"status": DOMAIN_STATUS_ATTACHING, "time": ctx.time_ms, "actor": self.actor_of(ctx)}) if row["status"] != DOMAIN_STATUS_ATTACHING else row.get("statusHistory")},
        )
        return {"domain": self.domain_answer(ctx, self.db.get(PK_DOMAIN, row["sk"]), 0), "action": self.action_answer(ctx, action_row)}

    def domain_status_set(self, row, status, message=""):
        patch = {"status": status, "message": message[:600], "statusHistory": history_add(row.get("statusHistory"), {"status": status, "time": self.time_ms_get(), "actor": {}})}
        self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": patch, "cond": [("exists",)]}])

    def domain_attach_run(self, run):
        row = self.db.get(PK_DOMAIN, run.target_id)
        if row is None:
            raise ActionRefusal("the domain is gone")
        name_list = [one["name"] for one in self.db.query(PK_DOMAIN, "") if one["status"] in (DOMAIN_STATUS_READY, DOMAIN_STATUS_ATTACHING)]
        try:
            cert_ref = self.domain_host.domain_attach(row["name"], row["zoneRef"], name_list, run.log)
        except Exception as error:
            self.domain_status_set(row, DOMAIN_STATUS_FAILED, str(error))
            raise ActionRefusal(str(error))
        self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"certRef": cert_ref}, "cond": [("exists",)]}])
        self.domain_status_set(row, DOMAIN_STATUS_READY)
        return {"domainId": row["domainId"], "name": row["name"]}

    def domain_detach(self, ctx, args):
        """refused while an address is below the domain."""
        self.system_check(ctx)
        self.domain_on_check()
        row = self.db.get(PK_DOMAIN, self.id_arg(args, "domainId"))
        if row is None:
            raise ApiError(-3, "no such domain")
        held_list = [pk for pk, _sk in self.db.key_scan() if pk.startswith(PK_HOST) and (pk[len(PK_HOST):] == row["name"] or pk.endswith(f".{row['name']}"))]
        if held_list:
            raise ApiError(-2, f"{len(held_list)} address(es) are below this domain: remove them first", {"reason": REASON_HELD, "hostList": [pk[len(PK_HOST):] for pk in held_list]})
        action_row = self.action_make(
            ctx, ACTION_KIND_DOMAIN_DETACH, {"name": row["name"]}, {"kind": TARGET_KIND_DOMAIN, "id": row["domainId"]}, row["name"], hold_row=row,
            hold_label="domain", hold_set={"status": DOMAIN_STATUS_DETACHING},
        )
        return {"action": self.action_answer(ctx, action_row)}

    def domain_detach_run(self, run):
        row = self.db.get(PK_DOMAIN, run.target_id)
        if row is None:
            return {}
        name_list = [one["name"] for one in self.db.query(PK_DOMAIN, "") if one["status"] == DOMAIN_STATUS_READY and one["domainId"] != row["domainId"]]
        try:
            self.domain_host.domain_detach(row["name"], row["zoneRef"], name_list, run.log)
        except Exception as error:
            self.domain_status_set(row, DOMAIN_STATUS_FAILED, str(error))
            raise ActionRefusal(str(error))
        self.db.batch_delete([(row["pk"], row["sk"])])
        return {"name": row["name"]}

    def domain_of_host(self, host):
        """the attached domain a host is below: the longest one."""
        domain_list = [one for one in self.db.query(PK_DOMAIN, "") if one["status"] == DOMAIN_STATUS_READY and (host == one["name"] or host.endswith(f".{one['name']}"))]
        if not domain_list:
            raise ApiError(-3, f"no attached domain is above {host}")
        return max(domain_list, key=lambda one: len(one["name"]))

    def address_create(self, ctx, args):
        """a name of an attached domain given to a target of the account (at
        once), or to an endpoint of the backend itself (by an action, and by
        an account that holds the role of the system)."""
        self.domain_on_check()
        host = self.host_arg(args, "host")
        endpoint = args.get("endpoint") if isinstance(args.get("endpoint"), dict) else {}
        domain_row = self.domain_of_host(host)
        address_id = self.id_make()
        row = {
            "addressId": address_id, "host": host, "domainId": domain_row["domainId"], "message": "", "timeCreated": ctx.time_ms,
        }
        if endpoint.get("kind") == ENDPOINT_KIND_TARGET:
            target_row = self.target_row_get(ctx, {"targetId": endpoint.get("targetId")})
            self.limit_check(len(self.db.query(ctx.pk, SK_ADDRESS)), "addressCountMax", "addresses")
            row.update(pk=ctx.pk, sk=f"{SK_ADDRESS}{address_id}", scope=ADDRESS_SCOPE_ACCOUNT, status=ADDRESS_STATUS_LIVE,
                       endpoint={"kind": ENDPOINT_KIND_TARGET, "id": target_row["targetId"]})
            host_row = {"pk": f"{PK_HOST}{host}", "sk": SK_ONE, "userId": ctx.user_id, "addressId": address_id, "key": target_row["key"]}
            try:
                self.db.transact([
                    {"op": "put", "row": row, "cond": [("absent",)]},
                    {"op": "put", "row": host_row, "cond": [("absent",)]},
                    {"op": "update", "pk": ctx.pk, "sk": target_row["sk"], "set": {"timeUpdated": ctx.time_ms}, "cond": [("exists",), ("eq", "status", TARGET_STATUS_READY)]},
                ])
            except DbConflict:
                raise ApiError(-2, f"{host} is an address already, or the target is being removed", {"reason": REASON_EXISTS})
            self.edge.put(f"{deploy_edge.ENTRY_KEY_HOST}{host}", target_row["key"])
            return {"address": self.address_answer(ctx, row, target_row.get("name") or "")}
        if endpoint.get("kind") == ENDPOINT_KIND_SYSTEM:
            self.system_check(ctx)
            one = next((each for each in self.endpoint_list if each["endpointId"] == endpoint.get("endpointId")), None)
            if one is None:
                raise ApiError(-3, "the backend has no such endpoint")
            row.update(pk=PK_ADDRESS_SYSTEM, sk=address_id, scope=ADDRESS_SCOPE_SYSTEM, status=ADDRESS_STATUS_PLACING, actionIdActive="",
                       endpoint={"kind": ENDPOINT_KIND_SYSTEM, "id": one["endpointId"], "label": one.get("label") or ""})
            try:
                self.db.transact([
                    {"op": "put", "row": row, "cond": [("absent",)]},
                    {"op": "put", "row": {"pk": f"{PK_HOST}{host}", "sk": SK_ONE, "userId": "", "addressId": address_id, "key": ""}, "cond": [("absent",)]},
                ])
            except DbConflict:
                raise ApiError(-2, f"{host} is an address already", {"reason": REASON_EXISTS})
            action_row = self.action_make(
                ctx, ACTION_KIND_ADDRESS_PLACE, {"host": host, "endpointId": one["endpointId"]}, {"kind": TARGET_KIND_ADDRESS, "id": address_id},
                host, hold_row=row, hold_label="address",
            )
            return {"address": self.address_answer(ctx, row, one.get("label") or ""), "action": self.action_answer(ctx, action_row)}
        raise ApiError(-1, "endpoint is { kind: target, targetId } or { kind: system, endpointId }")

    def address_row_find(self, ctx, address_id):
        row = self.db.get(ctx.pk, f"{SK_ADDRESS}{address_id}")
        return row if row is not None else self.db.get(PK_ADDRESS_SYSTEM, address_id)

    def address_delete(self, ctx, args):
        row = self.address_row_find(ctx, self.id_arg(args, "addressId"))
        if row is None:
            raise ApiError(-3, "no such address")
        if row.get("scope") != ADDRESS_SCOPE_SYSTEM:
            self.edge.delete(f"{deploy_edge.ENTRY_KEY_HOST}{row['host']}")
            self.db.batch_delete([(row["pk"], row["sk"]), (f"{PK_HOST}{row['host']}", SK_ONE)])
            return {}
        self.system_check(ctx)
        self.domain_on_check()
        action_row = self.action_make(
            ctx, ACTION_KIND_ADDRESS_REMOVE, {"host": row["host"]}, {"kind": TARGET_KIND_ADDRESS, "id": row["addressId"]}, row["host"],
            hold_row=row, hold_label="address", hold_set={"status": ADDRESS_STATUS_REMOVING},
        )
        return {"action": self.action_answer(ctx, action_row)}

    def address_system_parts(self, run):
        row = self.db.get(PK_ADDRESS_SYSTEM, run.target_id)
        if row is None:
            raise ActionRefusal("the address is gone")
        endpoint = next((one for one in self.endpoint_list if one["endpointId"] == (row.get("endpoint") or {}).get("id")), None)
        domain_row = self.db.get(PK_DOMAIN, row.get("domainId") or "")
        if endpoint is None or domain_row is None:
            raise ActionRefusal("the endpoint or the domain of the address is gone")
        return row, endpoint, domain_row

    def address_place_run(self, run):
        row, endpoint, domain_row = self.address_system_parts(run)
        try:
            self.domain_host.endpoint_address_place(endpoint, row["host"], domain_row["zoneRef"], domain_row.get("certRef") or "", run.log)
        except Exception as error:
            self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"status": ADDRESS_STATUS_FAILED, "message": str(error)[:600]}, "cond": [("exists",)]}])
            raise ActionRefusal(str(error))
        self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"status": ADDRESS_STATUS_LIVE, "message": ""}, "cond": [("exists",)]}])
        return {"host": row["host"], "endpointId": endpoint["endpointId"]}

    def address_remove_run(self, run):
        row, endpoint, domain_row = self.address_system_parts(run)
        try:
            self.domain_host.endpoint_address_remove(endpoint, row["host"], domain_row["zoneRef"], run.log)
        except Exception as error:
            self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": {"status": ADDRESS_STATUS_FAILED, "message": str(error)[:600]}, "cond": [("exists",)]}])
            raise ActionRefusal(str(error))
        self.db.batch_delete([(row["pk"], row["sk"]), (f"{PK_HOST}{row['host']}", SK_ONE)])
        return {"host": row["host"]}

    # ============================================================== actions

    def action_hold_key(self, user_id, action_row):
        target = action_row.get("target") or {}
        if not target.get("id"):
            return None
        return {
            TARGET_KIND_BUILD: (pk_user(user_id), f"{SK_BUILD}{target['id']}"),
            TARGET_KIND_TARGET: (pk_user(user_id), f"{SK_TARGET}{target['id']}"),
            TARGET_KIND_DOMAIN: (PK_DOMAIN, target["id"]),
            TARGET_KIND_ADDRESS: (PK_ADDRESS_SYSTEM, target["id"]),
        }.get(target.get("kind"))

    def action_hold_patch(self, user_id, action_row, status, message):
        """a build whose source could not be frozen is failed with why."""
        if action_row["kind"] != ACTION_KIND_BUILD_SOURCE or status != ACTION_STATUS_FAILED:
            return {}
        row = self.db.get(pk_user(user_id), f"{SK_BUILD}{(action_row.get('target') or {}).get('id')}")
        if row is None or row["status"] != BUILD_STATUS_SOURCING:
            return {}
        return self.build_status_patch(row, BUILD_STATUS_FAILED, self.time_ms_get(), {}, {"message": message})

    # ================================================== the maintenance door

    def maintain_account_list(self, ctx, args):
        """every account that holds something, with how much."""
        count_by_user = {}
        for pk, sk in self.db.key_scan():
            if not pk.startswith("u#"):
                continue
            count = count_by_user.setdefault(pk[2:], {"userId": pk[2:], "deploymentCount": 0, "targetCount": 0})
            if sk.startswith(SK_DEPLOYMENT):
                count["deploymentCount"] += 1
            elif sk.startswith(SK_TARGET):
                count["targetCount"] += 1
        return {"accountList": sorted(count_by_user.values(), key=lambda one: one["userId"])}


class _DoorContext:
    """the account a request of a builder is about, as far as an answer and
    a peer need it."""

    def __init__(self, service, user_id):
        self.user_id = user_id
        self.zone_min = 0
        self.time_ms = service.time_ms_get()

    def time_text(self, time_ms):
        from time_text_util import time_text_get
        return time_text_get(time_ms, self.zone_min) if time_ms else ""


class _RunContext(_DoorContext):
    """the account of an action while a worker carries it out."""

    def __init__(self, service, run):
        super().__init__(service, run.user_id)
        self.pk = pk_user(run.user_id)


class _PeerOf:
    """a peer as deploy_source.VaultReader asks it, through peer_ask of the
    service (a service that is not reached is one error everywhere)."""

    def __init__(self, service, peer, word, ctx):
        self.service = service
        self.peer = peer
        self.word = word
        self.ctx = ctx

    def call(self, user_id, method, path, args):
        try:
            return self.service.peer_ask(self.peer, self.word, self.ctx, method, path, args)
        except PeerNotReached as error:
            raise SourceError(str(error))
