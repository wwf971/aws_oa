# the vault service: every route of the vault contract
# (@react-doc/backend_remote/vault/doc/remote-vault-contract.md), over a table
# and two buckets it is handed (vault_store.py on aws, their stand-ins in the
# local test and the local server). no boto3 here: the same service runs in a
# lambda, in a container and on a desk. the design on aws is
# @react-doc/backend_remote/aws/remote-vault-aws.md.
#
# START READING HERE: the three layers, then VaultService.file_change() (how
# every write of a root is one transaction) and tree_fill() (what the worker
# does with a zip).
#
#   the frame        /aws_utils/remote_service_util.py (RemoteService): how a
#                    request finds its route and its account (the role, MFA),
#                    the one place an answer is made, the maintenance door,
#                    and the actions. shared with the code service.
#   the resources    this file: a vault holds roots (the folder of a doc page,
#                    the folder of a workspace) and snapshots; a workspace
#                    mounts doc pages of its vault.
#   the files        vault_tree.py says what a path, a folder and a change are;
#                    here they are put on rows (a file is a row whose sort key
#                    is its path) and objects (its bytes, under an id).
#   the model        vault_model.py reads what a root holds by the folder
#                    convention of react-doc. nothing else here knows react-doc.
#
# what belongs to whom. everything is kept per account (the user id of the
# user table): the rows below pk u#{userId}, the files of a root in a
# partition of their own, the objects below {userId}/vault/{vaultId}/, each
# kind of resource under a prefix of its own (key_* below). nothing of another
# account is ever read: no route of the page door takes a user id.
#
# what holds what. a workspace holds the doc pages it mounts (a mounted doc
# page is not removed); a vault holds its roots and snapshots (a vault that
# holds something is not removed). a snapshot is taken out of a root and then
# stands alone: it remembers its root and needs it no more.
#
# where a doc page is filed. a doc page is active, archived (kept and read,
# its files not changed) or trashed (not mounted either, until it is restored
# or removed for good). its state is kept as its history, the latest entry
# being what it is now (root_state_set). a doc page may be mounted by any
# number of workspaces of its vault: a mount is counted once per workspace.
#
# versions. a version of a doc page is its files frozen as one zip, numbered
# 1, 2, 3 by the doc page, never rewritten: what a deployment builds when it
# names a version, and what a person pushes from a desk (version/push: the zip
# sent replaces the files, then the next version is frozen of them). the doc
# page remembers its latest version and the revision it was frozen at
# (versionLast, versionRevision), so "the doc page holds what no version
# holds" is one comparison, and a push does not overwrite it unless forced.
# a version belongs to its doc page: removed with it.
#
# keys. a program pushes with a KEY of the account (the frame,
# remote_service_util.py; KEY_PERMISSION_DICT below): version.push opens the
# routes of the versions of one doc page (or of every doc page of a vault),
# and nothing else of the account.
#
# templates. a template is a root frozen so that accounts make their own of
# it: a workspace with the doc pages it mounts, or one doc page, each as one
# zip (the form of a snapshot), in versions. it is its owner's; whom it is
# offered to is its audience, and a pointer in the one partition every
# account reads (the catalogue). an instance is nothing but roots: a workspace
# and its doc pages made in a vault of whoever asked, which say where they
# came from (from) and are tied to the template by nothing. where the items
# of an instance are kept is read and rewritten by vault_model.py alone: a
# partition of files is copied, a remote storage point gets a space of its own.
#
# one write at a time per root. every change of the files of a root is one
# transaction that raises the revision of the root, on the condition that the
# revision is still the one the change was planned on. so a change sees the
# root whole, and two changes never interleave. an action that works on a
# root (an import, a snapshot, a restore, a removal) holds it meanwhile.

import base64
import hashlib
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor

import vault_model
import vault_tree
from access_rule_util import LEVEL_SYSTEM
from client_instance_util import actor_build
from remote_service_util import (
    ACTION_LIST_LIMIT_DEFAULT,
    ACTION_STATUS_OPEN_LIST,
    CONTENT_TYPE_JSON,
    CONTENT_TYPE_ZIP,
    NAME_LENGTH_MAX,
    NOTE_LENGTH_MAX,
    SCOPE_ACCOUNT,
    SCOPE_MAINTAIN,
    SCOPE_PUBLIC,
    ActionRefusal,
    ApiError,
    Context,
    RemoteService,
    bool_arg,
    cache_put,
    file_name_safe,
    json_bytes,
    name_next,
    pk_action,
    pk_user,
    size_text,
)
from storage_db import DbConflict
from vault_model import KIND_DOC_PAGE, KIND_LABEL_DICT, KIND_WORKSPACE
from vault_tree import OP_DELETE, OP_WRITE, PathError

SERVICE_NAME = "react-doc-vault"
CONTRACT_VERSION = 1

ROUTE_DICT = {
    ("GET", "/status"): ("status_get", SCOPE_PUBLIC),
    ("GET", "/account"): ("account_get", SCOPE_ACCOUNT),
    ("GET", "/overview"): ("overview_get", SCOPE_ACCOUNT),
    ("GET", "/vault/list"): ("vault_list", SCOPE_ACCOUNT),
    ("GET", "/vault/get"): ("vault_get", SCOPE_ACCOUNT),
    ("POST", "/vault/create"): ("vault_create", SCOPE_ACCOUNT),
    ("POST", "/vault/meta/set"): ("vault_meta_set", SCOPE_ACCOUNT),
    ("POST", "/vault/delete"): ("vault_delete", SCOPE_ACCOUNT),
    ("GET", "/doc-page/list"): ("doc_page_list", SCOPE_ACCOUNT),
    ("GET", "/doc-page/get"): ("doc_page_get", SCOPE_ACCOUNT),
    ("POST", "/doc-page/create"): ("doc_page_create", SCOPE_ACCOUNT),
    ("POST", "/doc-page/meta/set"): ("doc_page_meta_set", SCOPE_ACCOUNT),
    ("POST", "/doc-page/state/set"): ("doc_page_state_set", SCOPE_ACCOUNT),
    ("POST", "/doc-page/delete"): ("doc_page_delete", SCOPE_ACCOUNT),
    ("GET", "/workspace/list"): ("workspace_list", SCOPE_ACCOUNT),
    ("GET", "/workspace/get"): ("workspace_get", SCOPE_ACCOUNT),
    ("POST", "/workspace/create"): ("workspace_create", SCOPE_ACCOUNT),
    ("POST", "/workspace/meta/set"): ("workspace_meta_set", SCOPE_ACCOUNT),
    ("POST", "/workspace/mount/set"): ("workspace_mount_set", SCOPE_ACCOUNT),
    ("POST", "/workspace/delete"): ("workspace_delete", SCOPE_ACCOUNT),
    ("GET", "/file/list"): ("file_list", SCOPE_ACCOUNT),
    ("GET", "/file/get"): ("file_get", SCOPE_ACCOUNT),
    ("POST", "/file/read"): ("file_read", SCOPE_ACCOUNT),
    ("POST", "/file/url"): ("file_url", SCOPE_ACCOUNT),
    ("POST", "/file/change"): ("file_change", SCOPE_ACCOUNT),
    ("POST", "/file/import"): ("file_import", SCOPE_ACCOUNT),
    ("POST", "/upload/begin"): ("upload_begin", SCOPE_ACCOUNT),
    ("GET", "/model/get"): ("model_get", SCOPE_ACCOUNT),
    ("GET", "/model/item/list"): ("model_item_list", SCOPE_ACCOUNT),
    ("GET", "/snapshot/list"): ("snapshot_list", SCOPE_ACCOUNT),
    ("GET", "/snapshot/get"): ("snapshot_get", SCOPE_ACCOUNT),
    ("POST", "/snapshot/create"): ("snapshot_create", SCOPE_ACCOUNT),
    ("POST", "/snapshot/restore"): ("snapshot_restore", SCOPE_ACCOUNT),
    ("POST", "/snapshot/meta/set"): ("snapshot_meta_set", SCOPE_ACCOUNT),
    ("POST", "/snapshot/delete"): ("snapshot_delete", SCOPE_ACCOUNT),
    ("POST", "/snapshot/url"): ("snapshot_url", SCOPE_ACCOUNT),
    ("GET", "/snapshot/file/list"): ("snapshot_file_list", SCOPE_ACCOUNT),
    ("GET", "/version/list"): ("version_list", SCOPE_ACCOUNT),
    ("GET", "/version/get"): ("version_get", SCOPE_ACCOUNT),
    ("POST", "/version/create"): ("version_create", SCOPE_ACCOUNT),
    ("POST", "/version/push"): ("version_push", SCOPE_ACCOUNT),
    ("POST", "/version/meta/set"): ("version_meta_set", SCOPE_ACCOUNT),
    ("POST", "/version/delete"): ("version_delete", SCOPE_ACCOUNT),
    ("POST", "/version/url"): ("version_url", SCOPE_ACCOUNT),
    ("GET", "/version/file/list"): ("version_file_list", SCOPE_ACCOUNT),
    ("GET", "/template/list"): ("template_list", SCOPE_ACCOUNT),
    ("GET", "/template/get"): ("template_get", SCOPE_ACCOUNT),
    ("GET", "/template/check"): ("template_check", SCOPE_ACCOUNT),
    ("POST", "/template/create"): ("template_create", SCOPE_ACCOUNT),
    ("POST", "/template/version/create"): ("template_version_create", SCOPE_ACCOUNT),
    ("POST", "/template/meta/set"): ("template_meta_set", SCOPE_ACCOUNT),
    ("POST", "/template/access/set"): ("template_access_set", SCOPE_ACCOUNT),
    ("POST", "/template/delete"): ("template_delete", SCOPE_ACCOUNT),
    ("POST", "/template/instantiate"): ("template_instantiate", SCOPE_ACCOUNT),
    ("GET", "/instance/list"): ("instance_list", SCOPE_ACCOUNT),
    ("GET", "/action/list"): ("action_list", SCOPE_ACCOUNT),
    ("GET", "/action/get"): ("action_get", SCOPE_ACCOUNT),
    ("POST", "/action/clear"): ("action_clear", SCOPE_ACCOUNT),
    ("GET", "/maintain/account/list"): ("maintain_account_list", SCOPE_MAINTAIN),
    ("POST", "/maintain/account/remove"): ("maintain_account_remove", SCOPE_MAINTAIN),
    ("GET", "/maintain/root/check"): ("maintain_root_check", SCOPE_MAINTAIN),
    ("POST", "/maintain/root/repair"): ("maintain_root_repair", SCOPE_MAINTAIN),
}

ROOT_STATUS_READY = "ready"
ROOT_STATUS_REMOVING = "removing"

# where a root is filed (its status says another thing: whether it is being removed)
ROOT_STATE_ACTIVE = "active"
ROOT_STATE_ARCHIVED = "archived"
ROOT_STATE_TRASHED = "trashed"
ROOT_STATE_LIST = [ROOT_STATE_ACTIVE, ROOT_STATE_ARCHIVED, ROOT_STATE_TRASHED]
ROOT_STATE_LABEL_DICT = {ROOT_STATE_ACTIVE: "Active", ROOT_STATE_ARCHIVED: "Archived", ROOT_STATE_TRASHED: "Trashed"}
# how many entries of the history of its state a root keeps: the latest ones
STATE_HISTORY_MAX = 50

ACTION_KIND_FILE_IMPORT = "fileImport"
ACTION_KIND_SNAPSHOT_CREATE = "snapshotCreate"
ACTION_KIND_SNAPSHOT_RESTORE = "snapshotRestore"
ACTION_KIND_ROOT_REMOVE = "rootRemove"
ACTION_KIND_TEMPLATE_FREEZE = "templateFreeze"
ACTION_KIND_VERSION_FREEZE = "versionFreeze"
ACTION_KIND_VERSION_PUSH = "versionPush"
ACTION_KIND_TEMPLATE_INSTANTIATE = "templateInstantiate"
ACTION_RUN_DICT = {
    ACTION_KIND_FILE_IMPORT: "file_import_run",
    ACTION_KIND_SNAPSHOT_CREATE: "snapshot_create_run",
    ACTION_KIND_SNAPSHOT_RESTORE: "snapshot_restore_run",
    ACTION_KIND_ROOT_REMOVE: "root_remove_run",
    ACTION_KIND_TEMPLATE_FREEZE: "template_freeze_run",
    ACTION_KIND_TEMPLATE_INSTANTIATE: "template_instantiate_run",
    ACTION_KIND_VERSION_FREEZE: "version_freeze_run",
    ACTION_KIND_VERSION_PUSH: "version_push_run",
}
TARGET_KIND_ROOT = "root"

# what a key of the vault service may be given (the frame: remote_service_util.py, remote_key_util.py)
KEY_PERMISSION_VERSION_PUSH = "version.push"
KEY_PERMISSION_DICT = {
    KEY_PERMISSION_VERSION_PUSH: {
        "label": "Push versions of a doc page",
        "says": "Send the files of a doc page as its next version, and read its versions. Nothing else of the account is read or changed.",
        # one doc page, or every doc page of a vault
        "scopeList": [{"key": "vaultId", "isRequired": True}, {"key": "docPageId", "isRequired": False}],
        "routeList": [("POST", "/version/push"), ("GET", "/version/list"), ("GET", "/version/get"), ("GET", "/doc-page/get")],
        # what a push takes beside: an address to send the zip to, and the action it started
        "routeFreeList": [("POST", "/upload/begin"), ("GET", "/action/get")],
    },
}

# where a version came from, as a pusher says it: kept, shown, never decided by
VERSION_ORIGIN_KIND_LIST = ["cli", "console", "maintain"]
VERSION_ORIGIN_TEXT_MAX = 200
REASON_UNVERSIONED = "unversioned"
REASON_UNCHANGED = "unchanged"
REASON_LATEST = "latest"
TARGET_KIND_TEMPLATE = "template"

# who may make an instance of a template (its audience)
AUDIENCE_OWNER = "owner"        # the account that holds it
AUDIENCE_ACCOUNT = "account"    # every account the service serves
AUDIENCE_MEMBER = "member"      # an account that is listed, or holds a role that is
AUDIENCE_LIST = [AUDIENCE_OWNER, AUDIENCE_ACCOUNT, AUDIENCE_MEMBER]
AUDIENCE_LABEL_DICT = {AUDIENCE_OWNER: "Only me", AUDIENCE_ACCOUNT: "Every account", AUDIENCE_MEMBER: "Listed accounts"}
MEMBER_LENGTH_MAX = 200
USE_HISTORY_MAX = 50
SAYS_LENGTH_MAX = 600
# the allowance of an account that is about templates: "template/{templateId}"
# for one, "template/*" for every one (the user table of the identity provider:
# what an account admin gave this account beside what a template offers)
ALLOWANCE_TEMPLATE_PREFIX = "template/"
ALLOWANCE_TEMPLATE_ANY = "template/*"
REASON_NOT_IN_AUDIENCE = "notInAudience"
REASON_NOT_ALLOWED = "notAllowed"
REASON_NOT_FROZEN = "notFrozen"
# a root is read at one revision to be frozen: read again so often when it
# changed meanwhile, then the freeze says so
FREEZE_TRY_MAX = 3

IMPORT_MODE_REPLACE = "replace"
IMPORT_MODE_MERGE = "merge"
IMPORT_MODE_LIST = [IMPORT_MODE_REPLACE, IMPORT_MODE_MERGE]
CONTENT_INLINE = "inline"
CONTENT_URL = "url"
CONTENT_NONE = "none"
CONTENT_LIST = [CONTENT_INLINE, CONTENT_URL, CONTENT_NONE]
SCAFFOLD_PAGE = "page"
SCAFFOLD_EMPTY = "empty"

REASON_BUSY = "busy"
REASON_CHANGED = "changed"
REASON_EXISTS = "exists"
REASON_REMOVING = "removing"
REASON_HELD = "held"
REASON_DEFAULT = "default"
# what the default vault of an account is called when the deployment says nothing (a person renames it)
VAULT_DEFAULT_NAME = "My vault"
REASON_ARCHIVED = "archived"
REASON_TRASHED = "trashed"
# why the files of a root that is not active are not changed
REASON_BY_STATE = {ROOT_STATE_ARCHIVED: REASON_ARCHIVED, ROOT_STATE_TRASHED: REASON_TRASHED}

# a change is planned on the root as read, and planned again when another
# change was written meanwhile: so often, then it is told
CHANGE_TRY_MAX = 5
# a table takes 100 writes in a transaction: the rows of the files a change
# touches (two for a file moved), and the row of the root
TRANSACT_ROW_MAX = 99
# a file up to this size is held in memory by the worker; a larger one goes
# through a file of its work folder
WORKER_MEMORY_FILE_MAX = 8 * 1024 * 1024
WORKER_WINDOW = 64
CHUNK_SIZE = 1024 * 1024
MODEL_CACHE_MAX = 8
FILE_LIST_CACHE_MAX = 4

# ------------------------------------------------------------------- row keys
#
# the table: remote-vault-aws.md#the-table

SK_VAULT = "vault#"
SK_ROOT = "root#"
SK_SNAPSHOT = "snapshot#"
SK_TEMPLATE = "template#"
SK_VERSION = "version#"
# what the service keeps of the account itself: which vault is its default one
SK_ACCOUNT = "account"
# the one partition that is no account's: a pointer to every template that is
# offered to other accounts than its owner (sk: the template id). the template
# itself stays a row of its owner
PK_CATALOGUE = "t#catalogue"


def sk_vault(vault_id):
    return f"{SK_VAULT}{vault_id}"


def sk_root(vault_id, root_id):
    return f"{SK_ROOT}{vault_id}#{root_id}"


def sk_snapshot(vault_id, snapshot_id):
    return f"{SK_SNAPSHOT}{vault_id}#{snapshot_id}"


# a version by its number, padded: the versions of a doc page sort by number
VERSION_SK_LENGTH = 6


def sk_version_prefix(vault_id, doc_page_id):
    return f"{SK_VERSION}{vault_id}#{doc_page_id}#"


def sk_version(vault_id, doc_page_id, version):
    return f"{sk_version_prefix(vault_id, doc_page_id)}{int(version):0{VERSION_SK_LENGTH}d}"


def sk_template(template_id):
    return f"{SK_TEMPLATE}{template_id}"


def pk_file(user_id, vault_id, root_id):
    """the partition of the files of one root: the sort key of a file is its path."""
    return f"f#{user_id}#{vault_id}#{root_id}"


# ---------------------------------------------------------------- object keys
#
# the buckets: remote-vault-aws.md#the-buckets. the user id first, then the
# vault, then the kind of resource, then its id: a kind never shares a prefix
# with another one, and no key holds a name or a path.

PREFIX_VAULT = "vault"
PREFIX_BY_KIND = {KIND_DOC_PAGE: "doc-page", KIND_WORKSPACE: "workspace"}
PREFIX_FILE = "file"
PREFIX_SNAPSHOT = "snapshot"
PREFIX_UPLOAD = "upload"
PREFIX_TEMPLATE = "template"
PREFIX_VERSION = "version"
PREFIX_ROOT = "root"


def key_vault_prefix(user_id, vault_id):
    return f"{user_id}/{PREFIX_VAULT}/{vault_id}/"


def key_root_prefix(user_id, vault_id, kind, root_id):
    return f"{key_vault_prefix(user_id, vault_id)}{PREFIX_BY_KIND[kind]}/{root_id}/"


def key_file_prefix(user_id, vault_id, kind, root_id):
    return f"{key_root_prefix(user_id, vault_id, kind, root_id)}{PREFIX_FILE}/"


def key_file(user_id, vault_id, kind, root_id, data_id):
    return f"{key_file_prefix(user_id, vault_id, kind, root_id)}{data_id}"


def key_snapshot_prefix(user_id, vault_id, snapshot_id):
    return f"{key_vault_prefix(user_id, vault_id)}{PREFIX_SNAPSHOT}/{snapshot_id}/"


def key_snapshot_zip(user_id, vault_id, snapshot_id):
    return f"{key_snapshot_prefix(user_id, vault_id, snapshot_id)}tree.zip"


def key_snapshot_file_list(user_id, vault_id, snapshot_id):
    return f"{key_snapshot_prefix(user_id, vault_id, snapshot_id)}file-list.json"


def key_version_prefix(user_id, vault_id, doc_page_id, version):
    """the objects of one version of a doc page: below the doc page, so they go with it."""
    return f"{key_root_prefix(user_id, vault_id, KIND_DOC_PAGE, doc_page_id)}{PREFIX_VERSION}/{int(version)}/"


def key_version_zip(user_id, vault_id, doc_page_id, version):
    return f"{key_version_prefix(user_id, vault_id, doc_page_id, version)}tree.zip"


def key_version_file_list(user_id, vault_id, doc_page_id, version):
    return f"{key_version_prefix(user_id, vault_id, doc_page_id, version)}file-list.json"


def key_template_prefix(user_id, template_id):
    """a template stands beside the vaults of its owner: the vault its source
    lay in may go, and the template stays."""
    return f"{user_id}/{PREFIX_TEMPLATE}/{template_id}/"


def key_template_version_prefix(user_id, template_id, version):
    return f"{key_template_prefix(user_id, template_id)}{PREFIX_VERSION}/{version}/"


def key_template_zip(user_id, template_id, version, root_index):
    """one root of one version of a template, as one zip of its files: the
    roots by their place in the version (0: the main one), never by a name."""
    return f"{key_template_version_prefix(user_id, template_id, version)}{PREFIX_ROOT}/{root_index}/tree.zip"


def key_upload(user_id, upload_id):
    """the transfer bucket: what a page sends before the service takes it in."""
    return f"{user_id}/{PREFIX_UPLOAD}/{upload_id}"


class RootReader:
    """the files of one root as vault_model.py reads them."""

    def __init__(self, service, user_id, root_row, file_row_list):
        self.service = service
        self.user_id = user_id
        self.root_row = root_row
        self.row_by_path = {row["path"]: row for row in file_row_list}

    def path_list(self):
        return list(self.row_by_path)

    def read(self, path):
        return self.read_many([path])[path]

    def read_many(self, path_list):
        row_list = [self.row_by_path[path] for path in path_list if path in self.row_by_path]
        data_list = self.service.data_read_many(self.user_id, self.root_row, row_list)
        return {row["path"]: data for row, data in zip(row_list, data_list) if data is not None}


class VaultService(RemoteService):
    """db: the table. bucket: the data bucket; bucket_transfer: where a page
    puts what it sends (vault_store.py or their stand-ins). config: what the
    deployment says (config_gen.service_config_build). id_make: an id carrying
    its time (ms_48); id_random_make: a random one. the rest is what the frame
    is handed (remote_service_util.RemoteService)."""

    SERVICE_NAME = SERVICE_NAME
    SERVICE_KEY = "vault"
    CONTRACT_VERSION = CONTRACT_VERSION
    ROUTE_DICT = ROUTE_DICT
    ACTION_RUN_DICT = ACTION_RUN_DICT
    KEY_PERMISSION_DICT = KEY_PERMISSION_DICT
    ACTION_REFUSAL_CLASS_LIST = (ActionRefusal, PathError)
    WORK_DIR_PREFIX = "vault-"

    def __init__(
        self, db, bucket, bucket_transfer, config, role_list_get, user_get, id_make, id_random_make, runner,
        work_dir_make=None, time_ms_get=None, pool_size=16, shared_config=None,
    ):
        super().__init__(db, config, role_list_get, user_get, id_make, runner, work_dir_make, time_ms_get, shared_config)
        self.bucket = bucket
        self.bucket_transfer = bucket_transfer
        self.id_random_make = id_random_make
        self.pool = ThreadPoolExecutor(max_workers=pool_size)
        # kept by this execution environment: a model by the revision it read,
        # the file list of a snapshot (never rewritten)
        self._model_cache = {}
        self._file_list_cache = {}

    # ============================================== the service, the account

    def status_get(self, args):
        return dict(
            self.status_base(),
            modelVersion=vault_model.MODEL_VERSION,
            rootKindList=[{"id": kind, "label": KIND_LABEL_DICT[kind]} for kind in vault_model.KIND_LIST],
            docPageStateList=[{"id": state, "label": ROOT_STATE_LABEL_DICT[state]} for state in ROOT_STATE_LIST],
            importModeList=list(IMPORT_MODE_LIST),
            templateAudienceList=[{"id": audience, "label": AUDIENCE_LABEL_DICT[audience]} for audience in AUDIENCE_LIST],
        )

    def account_get(self, ctx, args):
        return {"account": self.account_answer(ctx, self.db.query(ctx.pk, ""))}

    def account_answer(self, ctx, row_list):
        root_list = [row for row in row_list if row["sk"].startswith(SK_ROOT)]
        snapshot_list = [row for row in row_list if row["sk"].startswith(SK_SNAPSHOT)]
        return {
            "userId": ctx.user_id,
            "userName": ctx.user_name,
            "vaultIdDefault": next((row.get("vaultIdDefault") or "" for row in row_list if row["sk"] == SK_ACCOUNT), ""),
            "vaultCount": len([row for row in row_list if row["sk"].startswith(SK_VAULT)]),
            "docPageCount": len([row for row in root_list if row["kind"] == KIND_DOC_PAGE]),
            "workspaceCount": len([row for row in root_list if row["kind"] == KIND_WORKSPACE]),
            "snapshotCount": len(snapshot_list),
            # the templates the account holds, and the roots it made of templates (its own or another's)
            "templateCount": len([row for row in row_list if row["sk"].startswith(SK_TEMPLATE)]),
            "instanceCount": len([row for row in root_list if self.is_instance_main(row)]),
            "fileCount": sum(int(row.get("fileCount") or 0) for row in root_list),
            "size": sum(int(row.get("size") or 0) for row in root_list) + sum(int(row.get("zipSize") or 0) for row in snapshot_list),
        }

    def overview_get(self, ctx, args):
        """everything of the account at once, but its files: what a page
        opens with, and asks again while an action is open."""
        # the actions first: one whose worker is gone is ended there, and its root freed
        action_list = self.action_row_list(ctx)
        row_list = self.db.query(ctx.pk, "")
        return dict(
            self.resource_answer(ctx, row_list),
            account=self.account_answer(ctx, row_list),
            templateList=self.template_answer_list(ctx, row_list),
            actionList=[self.action_answer(ctx, row) for row in action_list[:ACTION_LIST_LIMIT_DEFAULT]],
            actionOpenCount=self.action_open_count(action_list),
        )

    def resource_answer(self, ctx, row_list, vault_id=""):
        """the rows of an account (or of one vault of it) as the lists of the contract."""
        root_list = [row for row in row_list if row["sk"].startswith(SK_ROOT) and (not vault_id or row["vaultId"] == vault_id)]
        root_by_id = {(row["vaultId"], row["rootId"]): row for row in root_list}
        return {
            "vaultList": [self.vault_answer(ctx, row, row_list) for row in row_list if row["sk"].startswith(SK_VAULT) and (not vault_id or row["vaultId"] == vault_id)],
            "docPageList": [self.root_answer(ctx, row, root_by_id) for row in root_list if row["kind"] == KIND_DOC_PAGE],
            "workspaceList": [self.root_answer(ctx, row, root_by_id) for row in root_list if row["kind"] == KIND_WORKSPACE],
            "snapshotList": [
                self.snapshot_answer(ctx, row, root_by_id) for row in reversed(row_list)
                if row["sk"].startswith(SK_SNAPSHOT) and (not vault_id or row["vaultId"] == vault_id)
            ],
        }

    # =============================================================== vaults

    def vault_answer(self, ctx, row, row_list):
        vault_id = row["vaultId"]
        root_list = [one for one in row_list if one["sk"].startswith(f"{SK_ROOT}{vault_id}#")]
        snapshot_list = [one for one in row_list if one["sk"].startswith(f"{SK_SNAPSHOT}{vault_id}#")]
        doc_page_state_list = [self.root_state_get(one) for one in root_list if one["kind"] == KIND_DOC_PAGE]
        return {
            "vaultId": vault_id,
            "name": row.get("name") or "",
            "note": row.get("note") or "",
            # the vault the account has from its start, which is never removed
            "isDefault": bool(row.get("isDefault")),
            # every doc page it holds, whatever its state; then those that are filed away
            "docPageCount": len(doc_page_state_list),
            "docPageArchivedCount": doc_page_state_list.count(ROOT_STATE_ARCHIVED),
            "docPageTrashedCount": doc_page_state_list.count(ROOT_STATE_TRASHED),
            "workspaceCount": len([one for one in root_list if one["kind"] == KIND_WORKSPACE]),
            "snapshotCount": len(snapshot_list),
            "fileCount": sum(int(one.get("fileCount") or 0) for one in root_list),
            "size": sum(int(one.get("size") or 0) for one in root_list) + sum(int(one.get("zipSize") or 0) for one in snapshot_list),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def account_ready(self, ctx):
        """every account has a default vault from the first time it is served."""
        self.vault_default_ensure(ctx)

    def vault_default_ensure(self, ctx):
        """the default vault of the account -> its id. made when the account
        has none: the oldest vault it holds already (an account from before
        default vaults), else a new one. which vault it is, is kept in the row
        of the account, written on the condition that there is none yet, in
        one transaction with the vault: two first requests at once make one."""
        account_row = self.db.get(ctx.pk, SK_ACCOUNT)
        if account_row is not None and account_row.get("vaultIdDefault"):
            return account_row["vaultIdDefault"]
        vault_row_list = sorted(self.db.query(ctx.pk, SK_VAULT), key=lambda row: (int(row.get("timeCreated") or 0), row["sk"]))
        time_ms = ctx.time_ms
        if vault_row_list:
            vault_id = vault_row_list[0]["vaultId"]
            vault_write = {"op": "update", "pk": ctx.pk, "sk": vault_row_list[0]["sk"], "set": {"isDefault": True}, "cond": [("exists",)]}
        else:
            vault_id = self.id_make()
            vault_write = {"op": "put", "cond": [("absent",)], "row": {
                "pk": ctx.pk, "sk": sk_vault(vault_id), "vaultId": vault_id, "name": self.config.get("vaultDefaultName") or VAULT_DEFAULT_NAME,
                "note": "", "isDefault": True, "timeCreated": time_ms, "timeUpdated": time_ms,
            }}
        try:
            self.db.transact([
                {"op": "put", "cond": [("absent",)], "row": {"pk": ctx.pk, "sk": SK_ACCOUNT, "vaultIdDefault": vault_id, "timeCreated": time_ms}},
                vault_write,
            ])
        except DbConflict:
            # another request of the account made it meanwhile
            account_row = self.db.get(ctx.pk, SK_ACCOUNT)
            if account_row is None or not account_row.get("vaultIdDefault"):
                raise
            return account_row["vaultIdDefault"]
        return vault_id

    def vault_id_arg(self, ctx, args):
        """the vault a request is about: the one it names, or, naming none,
        the default vault of the account."""
        if args.get("vaultId") in (None, ""):
            return self.vault_default_ensure(ctx)
        return self.id_arg(args, "vaultId")

    def vault_row_get(self, ctx, args):
        vault_id = self.vault_id_arg(ctx, args)
        row = self.db.get(ctx.pk, sk_vault(vault_id))
        if row is None:
            raise ApiError(-3, f"no vault {vault_id}")
        return row

    def vault_row_list_of(self, ctx, vault_id):
        """the rows of what a vault holds: its roots, its snapshots."""
        return self.db.query(ctx.pk, f"{SK_ROOT}{vault_id}#") + self.db.query(ctx.pk, f"{SK_SNAPSHOT}{vault_id}#")

    def vault_list(self, ctx, args):
        row_list = self.db.query(ctx.pk, "")
        return {"vaultList": self.resource_answer(ctx, row_list)["vaultList"]}

    def vault_get(self, ctx, args):
        row = self.vault_row_get(ctx, args)
        answer = self.resource_answer(ctx, [row] + self.vault_row_list_of(ctx, row["vaultId"]), row["vaultId"])
        vault = answer.pop("vaultList")[0]
        return dict(answer, vault=vault)

    def vault_create(self, ctx, args):
        """a vault made at once, empty: its name is the next free one unless given."""
        row_list = self.db.query(ctx.pk, SK_VAULT)
        self.limit_check(len(row_list), "vaultCountMax", "vaults")
        vault_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": sk_vault(vault_id), "vaultId": vault_id,
            "name": self.text_arg(args, "name", NAME_LENGTH_MAX) or name_next("Vault", [one.get("name") for one in row_list]),
            "note": self.text_arg(args, "note", NOTE_LENGTH_MAX), "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        return {"vault": self.vault_answer(ctx, row, [row])}

    def vault_meta_set(self, ctx, args):
        row = self.vault_row_get(ctx, args)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": self.meta_patch_read(ctx, args), "cond": [("exists",)]}])
        return {"vault": self.vault_get(ctx, args)["vault"]}

    def vault_delete(self, ctx, args):
        """refused while the vault holds a doc page, a workspace or a snapshot:
        what it holds goes first."""
        row = self.vault_row_get(ctx, args)
        if row.get("isDefault"):
            raise ApiError(-2, "the default vault of an account is kept: it is never removed", {"reason": REASON_DEFAULT})
        held_list = self.vault_row_list_of(ctx, row["vaultId"])
        if held_list:
            root_list = [one for one in held_list if one["sk"].startswith(SK_ROOT)]
            raise ApiError(-2, "the vault holds doc pages, workspaces or snapshots: remove them first", {
                "reason": REASON_HELD,
                "docPageCount": len([one for one in root_list if one["kind"] == KIND_DOC_PAGE]),
                "workspaceCount": len([one for one in root_list if one["kind"] == KIND_WORKSPACE]),
                "snapshotCount": len(held_list) - len(root_list),
            })
        self.bucket.delete_prefix(key_vault_prefix(ctx.user_id, row["vaultId"]))
        self.db.batch_delete([(ctx.pk, row["sk"])])
        return {}

    # ================================================================ roots
    #
    # a root is the folder of a doc page or of a workspace: one row, and the
    # partition of its files. the two kinds share an id space within a vault,
    # so a file route names its root by one id.

    def root_answer(self, ctx, row, root_by_id=None):
        answer = {
            "vaultId": row["vaultId"],
            "name": row.get("name") or "",
            "note": row.get("note") or "",
            "status": row.get("status") or ROOT_STATUS_READY,
            "revision": int(row.get("revision") or 0),
            "fileCount": int(row.get("fileCount") or 0),
            "size": int(row.get("size") or 0),
            "actionIdActive": row.get("actionIdActive") or "",
            # the template it was made of, when it was: said, never read again
            "from": self.from_answer(ctx, row),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }
        if row["kind"] == KIND_DOC_PAGE:
            return dict(
                answer, docPageId=row["rootId"], mountCount=int(row.get("mountCount") or 0), version=self.root_version_answer(row),
                **self.root_state_answer(ctx, row),
            )
        mount_list = []
        for index, one in enumerate(row.get("mountList") or []):
            page = (root_by_id or {}).get((row["vaultId"], one["docPageId"]))
            mount_list.append({
                "alias": one["alias"], "docPageId": one["docPageId"], "docPageName": (page or {}).get("name") or "",
                "isMain": index == 0,
            })
        return dict(answer, workspaceId=row["rootId"], mountList=mount_list, mountRevision=int(row.get("mountRevision") or 0))

    def root_row_get(self, ctx, args, kind=None, key="rootId", is_ready=True):
        """the row of a root of the account. kind: the kind the route is
        about. is_ready: a root that is being removed is refused."""
        vault_id = self.vault_id_arg(ctx, args)
        root_id = self.id_arg(args, key)
        row = self.db.get(ctx.pk, sk_root(vault_id, root_id))
        if row is None or (kind is not None and row["kind"] != kind):
            word = KIND_LABEL_DICT[kind].lower() if kind else "doc page or workspace"
            raise ApiError(-3, f"no {word} {root_id} in the vault {vault_id}")
        if is_ready and row.get("status") != ROOT_STATUS_READY:
            raise ApiError(-2, f"the {KIND_LABEL_DICT[row['kind']].lower()} is being removed", {"reason": REASON_REMOVING, "actionId": row.get("actionIdActive") or ""})
        return row

    def root_by_id_get(self, ctx, vault_id):
        return {(row["vaultId"], row["rootId"]): row for row in self.db.query(ctx.pk, f"{SK_ROOT}{vault_id}#")}

    def root_list(self, ctx, args, kind):
        vault_row = self.vault_row_get(ctx, args)
        root_by_id = self.root_by_id_get(ctx, vault_row["vaultId"])
        return [self.root_answer(ctx, row, root_by_id) for row in root_by_id.values() if row["kind"] == kind]

    def root_get(self, ctx, args, kind, key):
        row = self.root_row_get(ctx, args, kind, key, is_ready=False)
        return self.root_answer(ctx, row, self.root_by_id_get(ctx, row["vaultId"]) if kind == KIND_WORKSPACE else None)

    def root_create(self, ctx, args, kind, limit_key):
        """a root made at once: with the files a doc page or a workspace
        starts with, or empty (scaffold "empty": for an import to fill)."""
        vault_row = self.vault_row_get(ctx, args)
        vault_id = vault_row["vaultId"]
        row_same_list = [row for row in self.db.query(ctx.pk, f"{SK_ROOT}{vault_id}#") if row["kind"] == kind]
        self.limit_check(len(row_same_list), limit_key, f"{KIND_LABEL_DICT[kind].lower()}s in one vault")
        name = self.text_arg(args, "name", NAME_LENGTH_MAX) or name_next(KIND_LABEL_DICT[kind], [row.get("name") for row in row_same_list])
        scaffold = args.get("scaffold") or SCAFFOLD_PAGE
        if scaffold not in (SCAFFOLD_PAGE, SCAFFOLD_EMPTY):
            raise ApiError(-1, f"scaffold is {SCAFFOLD_PAGE} or {SCAFFOLD_EMPTY}")
        try:
            alias = vault_model.alias_read(args["alias"]) if args.get("alias") else vault_model.alias_build(name, "workspace" if kind == KIND_WORKSPACE else "page")
        except ValueError as error:
            raise ApiError(-1, str(error))
        row = self.root_row_build(ctx, vault_id, kind, name, self.text_arg(args, "note", NOTE_LENGTH_MAX))
        self.db.transact([
            {"op": "put", "row": row, "cond": [("absent",)]},
            # the vault still there: a root never stands without its vault
            {"op": "update", "pk": ctx.pk, "sk": vault_row["sk"], "set": {"timeUpdated": ctx.time_ms}, "cond": [("exists",)]},
        ])
        if scaffold == SCAFFOLD_PAGE:
            change_list = [{"op": OP_WRITE, "path": path, "text": text} for path, text in vault_model.scaffold_build(kind, name, alias).items()]
            self.change_run(ctx, row, change_list, None)
            row = self.db.get(ctx.pk, row["sk"])
            if kind == KIND_DOC_PAGE:
                # what a doc page starts with is no work of anybody: a first push may replace it unforced
                self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": {"versionRevision": int(row.get("revision") or 0)}, "cond": [("exists",)]}])
                row = self.db.get(ctx.pk, row["sk"])
        return self.root_answer(ctx, row, {})

    def root_row_build(self, ctx, vault_id, kind, name, note=""):
        """the row of a new root, empty: not written yet."""
        root_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": sk_root(vault_id, root_id), "rootId": root_id, "vaultId": vault_id, "kind": kind,
            "name": name, "note": note, "status": ROOT_STATUS_READY,
            "revision": 0, "fileCount": 0, "size": 0, "actionIdActive": "",
            "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        if kind == KIND_DOC_PAGE:
            # a new doc page is active: the first entry of the history of its state. it has no version
            # yet, and holds nothing a version would miss
            row.update(self.root_state_patch(ctx, row, ROOT_STATE_ACTIVE), mountCount=0, stateRevision=0, versionLast=0, versionRevision=0)
        else:
            row.update({"mountList": [], "mountRevision": 0})
        return row

    def root_meta_set(self, ctx, args, kind, key):
        row = self.root_row_get(ctx, args, kind, key)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": self.meta_patch_read(ctx, args), "cond": [("exists",)]}])
        return self.root_get(ctx, args, kind, key)

    def root_delete(self, ctx, row):
        """a root removed by an action: its files, then itself. the row says
        "removing" at once, and what it mounted is free at once."""
        hold_set = {"status": ROOT_STATUS_REMOVING}
        hold_cond = []
        write_list = []
        if row["kind"] == KIND_DOC_PAGE:
            hold_cond.append(("eq", "mountCount", 0))
        else:
            hold_set["mountList"] = []
            write_list = [self.mount_count_write(ctx, row["vaultId"], one["docPageId"], -1) for one in row.get("mountList") or []]
        action_row = self.action_make(
            ctx, ACTION_KIND_ROOT_REMOVE, {"kind": row["kind"], "name": row.get("name") or ""}, self.target_build(row),
            row.get("name") or "", hold_row=row, hold_label=KIND_LABEL_DICT[row["kind"]].lower(), hold_set=hold_set,
            hold_cond=hold_cond, write_list=write_list,
        )
        return {"action": self.action_answer(ctx, action_row)}

    # ---------------------------------------------------- the state of a root
    #
    # where a root is filed: active, archived (kept and read, its files not
    # changed), trashed (not mounted either, until it is restored or removed
    # for good). a status kept as its history: every change with its time and
    # who made it, the latest entry being what the root is now. only doc pages
    # have a state (doc_page_state_set); what follows takes any root row.

    def root_state_get(self, row):
        return row.get("state") or ROOT_STATE_ACTIVE

    def root_state_answer(self, ctx, row):
        return {
            "state": self.root_state_get(row),
            "stateHistory": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("stateHistory") or []],
        }

    def root_state_patch(self, ctx, row, state):
        """what a row is set to when its state changes: the state, the flag a
        mount is conditional on (a table has no "is not" condition), and its
        history with one more entry, the latest STATE_HISTORY_MAX kept."""
        entry = {"state": state, "time": ctx.time_ms, "actor": actor_build(ctx.user_id, ctx.client_instance_id)}
        return {
            "state": state, "isTrashed": state == ROOT_STATE_TRASHED,
            "stateHistory": (list(row.get("stateHistory") or []) + [entry])[-STATE_HISTORY_MAX:],
        }

    def root_state_set(self, ctx, row, state):
        """the state of a root set -> its row as it is then. the state it has
        already changes nothing. refused while an action works on the root,
        and for the trash while a workspace mounts it; written on those
        conditions and on the history being the one read (stateRevision), so
        none of it comes true meanwhile and no entry is lost."""
        if self.root_state_get(row) == state:
            return row
        label = KIND_LABEL_DICT[row["kind"]].lower()
        self.action_hold_free_check(ctx, row, label)
        cond = [
            ("exists",), ("eq", "status", ROOT_STATUS_READY), ("eq", "actionIdActive", ""),
            ("eq", "stateRevision", int(row.get("stateRevision") or 0)),
        ]
        if state == ROOT_STATE_TRASHED and row["kind"] == KIND_DOC_PAGE:
            self.doc_page_held_check(ctx, row)
            cond.append(("eq", "mountCount", 0))
        try:
            self.db.transact([{
                "op": "update", "pk": ctx.pk, "sk": row["sk"],
                "set": dict(self.root_state_patch(ctx, row, state), timeUpdated=ctx.time_ms), "add": {"stateRevision": 1}, "cond": cond,
            }])
        except DbConflict:
            raise ApiError(-2, f"the {label} was changed meanwhile: read it again", {"reason": REASON_CHANGED})
        return self.db.get(ctx.pk, row["sk"])

    def root_file_open_check(self, row):
        """refuses a change of the files of a root that is archived or trashed."""
        state = self.root_state_get(row)
        if state == ROOT_STATE_ACTIVE:
            return
        label = KIND_LABEL_DICT[row["kind"]].lower()
        where, advice = ("is archived", "unarchive it first") if state == ROOT_STATE_ARCHIVED else ("is in the trash", "restore it first")
        raise ApiError(-2, f"the {label} {where}, so its files are not changed: {advice}", {"reason": REASON_BY_STATE[state]})

    def root_file_cond_list(self, row):
        """what a write of the files of a root asks of its row beside what
        every write asks: a root that has a state is still active."""
        return [("eq", "state", ROOT_STATE_ACTIVE)] if row.get("state") else []

    def target_build(self, root_row):
        return {"kind": TARGET_KIND_ROOT, "id": root_row["rootId"], "vaultId": root_row["vaultId"], "rootKind": root_row["kind"]}

    def action_hold_key(self, user_id, action_row):
        target = action_row.get("target") or {}
        if target.get("kind") == TARGET_KIND_ROOT and target.get("id"):
            return pk_user(user_id), sk_root(target["vaultId"], target["id"])
        if target.get("kind") == TARGET_KIND_TEMPLATE and target.get("id"):
            return pk_user(user_id), sk_template(target["id"])
        return None

    # ------------------------------------------------------------- doc pages

    def doc_page_list(self, ctx, args):
        return {"docPageList": self.root_list(ctx, args, KIND_DOC_PAGE)}

    def doc_page_get(self, ctx, args):
        return {"docPage": self.root_get(ctx, args, KIND_DOC_PAGE, "docPageId")}

    def doc_page_create(self, ctx, args):
        return {"docPage": self.root_create(ctx, args, KIND_DOC_PAGE, "docPageCountMax")}

    def doc_page_meta_set(self, ctx, args):
        return {"docPage": self.root_meta_set(ctx, args, KIND_DOC_PAGE, "docPageId")}

    def doc_page_state_set(self, ctx, args):
        """where a doc page is filed: active, archived, trashed. restored by
        setting it active or archived again."""
        row = self.root_row_get(ctx, args, KIND_DOC_PAGE, "docPageId")
        state = args.get("state")
        if state not in ROOT_STATE_LIST:
            raise ApiError(-1, f"state is one of {', '.join(ROOT_STATE_LIST)}")
        return {"docPage": self.root_answer(ctx, self.root_state_set(ctx, row, state))}

    def doc_page_held_check(self, ctx, row):
        """refuses what is not done to a doc page while a workspace mounts it:
        its removal, its move to the trash."""
        if int(row.get("mountCount") or 0) <= 0:
            return
        workspace_id_list = [
            one["rootId"] for one in self.db.query(ctx.pk, f"{SK_ROOT}{row['vaultId']}#")
            if one["kind"] == KIND_WORKSPACE and any(mount["docPageId"] == row["rootId"] for mount in one.get("mountList") or [])
        ]
        raise ApiError(
            -2, f"{len(workspace_id_list)} workspace(s) mount this doc page: take it out of them first",
            {"reason": REASON_HELD, "workspaceIdList": workspace_id_list},
        )

    def doc_page_delete(self, ctx, args):
        """a doc page removed for good, whatever its state. refused while a
        workspace mounts it."""
        row = self.root_row_get(ctx, args, KIND_DOC_PAGE, "docPageId", is_ready=False)
        self.doc_page_held_check(ctx, row)
        return self.root_delete(ctx, row)

    # ------------------------------------------------------------ workspaces

    def workspace_list(self, ctx, args):
        return {"workspaceList": self.root_list(ctx, args, KIND_WORKSPACE)}

    def workspace_get(self, ctx, args):
        return {"workspace": self.root_get(ctx, args, KIND_WORKSPACE, "workspaceId")}

    def workspace_create(self, ctx, args):
        return {"workspace": self.root_create(ctx, args, KIND_WORKSPACE, "workspaceCountMax")}

    def workspace_meta_set(self, ctx, args):
        return {"workspace": self.root_meta_set(ctx, args, KIND_WORKSPACE, "workspaceId")}

    def workspace_delete(self, ctx, args):
        return self.root_delete(ctx, self.root_row_get(ctx, args, KIND_WORKSPACE, "workspaceId", is_ready=False))

    def mount_count_write(self, ctx, vault_id, doc_page_id, delta):
        """the write that says a workspace more or less mounts a doc page: the
        doc page must be there and a doc page; to be mounted, not being
        removed and not in the trash."""
        cond = [("exists",), ("eq", "kind", KIND_DOC_PAGE)] + ([("eq", "status", ROOT_STATUS_READY), ("eq", "isTrashed", False)] if delta > 0 else [])
        return {"op": "update", "pk": ctx.pk, "sk": sk_root(vault_id, doc_page_id), "add": {"mountCount": delta}, "cond": cond}

    def workspace_mount_set(self, ctx, args):
        """the doc pages a workspace mounts, in their order, each under an
        alias unique in the workspace; the first is its main doc page. written
        with the count of every doc page that is mounted or no longer, in one
        transaction: a mounted doc page is never removed or moved to the trash
        meanwhile. a doc page may be mounted by other workspaces too: each
        workspace has its own mount of it."""
        row = self.root_row_get(ctx, args, KIND_WORKSPACE, "workspaceId")
        mount_list = self.mount_list_read(args.get("mountList"))
        revision = int(row.get("mountRevision") or 0)
        if args.get("revisionBase") is not None and self.int_arg(args, "revisionBase", 0, 0, 10 ** 9) != revision:
            raise ApiError(-2, "the mounts were changed meanwhile: read the workspace again", {"reason": REASON_CHANGED, "mountRevision": revision})
        id_before_list = [one["docPageId"] for one in row.get("mountList") or []]
        id_after_list = [one["docPageId"] for one in mount_list]
        if row["rootId"] in id_after_list:
            raise ApiError(-3, "a workspace mounts doc pages: it is none itself")
        write_list = [{
            "op": "update", "pk": ctx.pk, "sk": row["sk"],
            "set": {"mountList": mount_list, "timeUpdated": ctx.time_ms}, "add": {"mountRevision": 1},
            "cond": [("exists",), ("eq", "mountRevision", revision), ("eq", "status", ROOT_STATUS_READY)],
        }]
        id_come_list = [one for one in id_after_list if one not in id_before_list]
        write_list += [self.mount_count_write(ctx, row["vaultId"], one, 1) for one in id_come_list]
        write_list += [self.mount_count_write(ctx, row["vaultId"], one, -1) for one in id_before_list if one not in id_after_list]
        try:
            self.db.transact(write_list)
        except DbConflict as error:
            if 0 in error.index_list or not error.index_list:
                raise ApiError(-2, "the mounts were changed meanwhile: read the workspace again", {"reason": REASON_CHANGED})
            # the doc pages that come and were refused: one in the trash says so
            id_refused_list = [one for index, one in enumerate(id_come_list, 1) if index in error.index_list]
            id_trashed_list = [one for one in id_refused_list if (self.db.get(ctx.pk, sk_root(row["vaultId"], one)) or {}).get("isTrashed")]
            if id_trashed_list:
                raise ApiError(
                    -2, f"{len(id_trashed_list)} doc page(s) to mount are in the trash: restore them first",
                    {"reason": REASON_TRASHED, "docPageIdList": id_trashed_list},
                )
            raise ApiError(-3, "a doc page to mount is not in the vault, or is being removed")
        return self.workspace_get(ctx, args)

    def mount_list_read(self, value):
        if not isinstance(value, list):
            raise ApiError(-1, "mountList is a list of { alias, docPageId }")
        if len(value) > int(self.limit["mountCountMax"]):
            raise ApiError(-10, f"a workspace mounts at most {self.limit['mountCountMax']} doc pages", {"limit": "mountCountMax"})
        mount_list = []
        for index, one in enumerate(value):
            if not isinstance(one, dict):
                raise ApiError(-1, f"mount {index} is not a mapping")
            try:
                alias = vault_model.alias_read(one.get("alias"))
            except ValueError as error:
                raise ApiError(-1, f"mount {index}: {error}")
            mount_list.append({"alias": alias, "docPageId": self.id_arg(one, "docPageId")})
        if len({one["alias"] for one in mount_list}) != len(mount_list):
            raise ApiError(-1, "two mounts of a workspace have one alias")
        if len({one["docPageId"] for one in mount_list}) != len(mount_list):
            raise ApiError(-1, "a doc page is mounted once in a workspace")
        return mount_list

    # ================================================================ files

    def file_answer(self, ctx, row):
        return {
            "path": row["path"],
            "size": int(row.get("size") or 0),
            "hash": row.get("hash") or "",
            "contentType": row.get("contentType") or "",
            "revision": int(row.get("revision") or 0),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def file_row_list(self, user_id, root_row, dir_path=""):
        """the rows of the files below a folder of a root ('' : all of them), by path."""
        return self.db.query(pk_file(user_id, root_row["vaultId"], root_row["rootId"]), f"{dir_path}/" if dir_path else "")

    def file_key(self, user_id, root_row, data_id):
        return key_file(user_id, root_row["vaultId"], root_row["kind"], root_row["rootId"], data_id)

    def path_arg(self, args, key="path", is_empty_ok=False):
        try:
            return vault_tree.path_read(args.get(key) if args.get(key) is not None else ("" if is_empty_ok else None), key, is_empty_ok)
        except PathError as error:
            raise ApiError(-1, str(error))

    def data_read_many(self, user_id, root_row, row_list):
        """the bytes of several files, read at once: [bytes | None]."""
        return list(self.pool.map(lambda row: self.bucket.get(self.file_key(user_id, root_row, row["dataId"])), row_list))

    def file_list(self, ctx, args):
        """the files of a root: the folders and files directly below path, or
        with isDeep every file below it (what a sync and a server read)."""
        root_row = self.root_row_get(ctx, args)
        path = self.path_arg(args, is_empty_ok=True)
        row_list = self.file_row_list(ctx.user_id, root_row, path)
        if path and not row_list:
            raise ApiError(-3, f"no folder {path}")
        answer = {"rootId": root_row["rootId"], "path": path, "revision": int(root_row.get("revision") or 0)}
        file_list = [self.file_answer(ctx, row) for row in row_list]
        if bool_arg(args.get("isDeep")):
            return dict(answer, fileList=file_list)
        return dict(answer, itemList=vault_tree.dir_item_list(file_list, path))

    def file_content_answer(self, ctx, root_row, row, content, data=None):
        """a file with what it holds: text when its bytes are text, dataBase64
        otherwise, or a url to read it from when it is larger than travels inline."""
        answer = self.file_answer(ctx, row)
        if content == CONTENT_NONE:
            return answer
        if content == CONTENT_URL or data is None:
            key = self.file_key(ctx.user_id, root_row, row["dataId"])
            return dict(answer, url=self.bucket.url_get(key, int(self.config["urlExpireSec"]), row.get("contentType") or None))
        text = vault_tree.text_of(data)
        return dict(answer, text=text) if text is not None else dict(answer, dataBase64=base64.b64encode(data).decode("ascii"))

    def content_arg(self, args):
        content = args.get("content") or CONTENT_INLINE
        if content not in CONTENT_LIST:
            raise ApiError(-1, f"content is one of {', '.join(CONTENT_LIST)}")
        return content

    def file_read_answer(self, ctx, root_row, row_list, content):
        """files with what they hold: inline up to what one answer carries
        (limit readInlineMax), a file larger than travels inline as a url."""
        inline_list = []
        budget = int(self.limit["readInlineMax"])
        for row in row_list:
            size = int(row.get("size") or 0)
            if content == CONTENT_INLINE and size <= int(self.limit["fileInlineMax"]) and size <= budget:
                budget -= size
                inline_list.append(row)
        data_by_path = dict(zip([row["path"] for row in inline_list], self.data_read_many(ctx.user_id, root_row, inline_list)))
        return [self.file_content_answer(ctx, root_row, row, content, data_by_path.get(row["path"])) for row in row_list]

    def file_get(self, ctx, args):
        root_row = self.root_row_get(ctx, args)
        path = self.path_arg(args)
        row = self.db.get(pk_file(ctx.user_id, root_row["vaultId"], root_row["rootId"]), path)
        if row is None:
            raise ApiError(-3, f"no file {path}")
        return {"file": self.file_read_answer(ctx, root_row, [row], self.content_arg(args))[0], "revision": int(root_row.get("revision") or 0)}

    def file_read(self, ctx, args):
        """several files at once, in the order asked; one that is not there says so."""
        root_row = self.root_row_get(ctx, args)
        path_list = self.path_list_arg(args, "pathList", "readFileCountMax")
        pk = pk_file(ctx.user_id, root_row["vaultId"], root_row["rootId"])
        row_by_key = self.db.batch_get([(pk, path) for path in path_list])
        row_list = [row_by_key[(pk, path)] for path in path_list if (pk, path) in row_by_key]
        answer_by_path = {one["path"]: one for one in self.file_read_answer(ctx, root_row, row_list, self.content_arg(args))}
        return {
            "rootId": root_row["rootId"], "revision": int(root_row.get("revision") or 0),
            "fileList": [answer_by_path.get(path) or {"path": path, "isMissing": True} for path in path_list],
        }

    def path_list_arg(self, args, key, limit_key):
        value = args.get(key)
        if not isinstance(value, list) or not value:
            raise ApiError(-1, f"{key} is a list of paths")
        if len(value) > int(self.limit[limit_key]):
            raise ApiError(-10, f"{key} holds more paths than one request may ({self.limit[limit_key]})", {"limit": limit_key})
        try:
            return list(dict.fromkeys(vault_tree.path_read(one, f"{key}[{index}]") for index, one in enumerate(value)))
        except PathError as error:
            raise ApiError(-1, str(error))

    def file_url(self, ctx, args):
        root_row = self.root_row_get(ctx, args)
        path = self.path_arg(args)
        row = self.db.get(pk_file(ctx.user_id, root_row["vaultId"], root_row["rootId"]), path)
        if row is None:
            raise ApiError(-3, f"no file {path}")
        return self.url_answer(self.bucket, self.file_key(ctx.user_id, root_row, row["dataId"]), vault_tree.path_name(path), row.get("size"))

    def url_answer(self, bucket, key, file_name, size):
        expire_sec = int(self.config["urlExpireSec"])
        return {"url": bucket.url_download(key, expire_sec, file_name_safe(file_name)), "fileName": file_name_safe(file_name), "size": int(size or 0), "expireSec": expire_sec}

    # -------------------------------------------------------------- a change

    def file_change(self, ctx, args):
        """the one write of the files of a root: a list of changes (a file
        written, a file or a folder removed or moved), applied whole or not
        at all, as one transaction that raises the revision of the root."""
        root_row = self.root_row_get(ctx, args)
        self.root_file_open_check(root_row)
        try:
            change_list = vault_tree.change_list_read(args.get("changeList"))
        except PathError as error:
            raise ApiError(-1, str(error))
        revision_base = self.int_arg(args, "revisionBase", None, 0, 10 ** 12)
        return self.change_run(ctx, root_row, change_list, revision_base)

    def change_run(self, ctx, root_row, change_list, revision_base):
        """a change list applied to a root:
          -> what its writes bring, put into the bucket under new ids (nothing names them yet)
          -> the root read, the change planned on it, the plan written with the
             revision of the root as its condition; planned again when another
             change was written meanwhile
          -> the bytes no row names any more removed"""
        staged_list = []
        is_applied = False
        try:
            # what the writes bring is put into the bucket once, before any transaction: nothing names it yet
            for change in change_list:
                if change["op"] == OP_WRITE:
                    change["staged"] = self.write_stage(ctx, root_row, change)
                    staged_list.append(change["staged"])
            for _attempt in range(CHANGE_TRY_MAX):
                root_row = self.root_fresh_get(ctx, root_row)
                self.root_file_open_check(root_row)
                revision = int(root_row.get("revision") or 0)
                if revision_base is not None and revision != revision_base:
                    raise ApiError(-2, "the root was changed meanwhile: read it again", {"reason": REASON_CHANGED, "revision": revision})
                plan = self.change_plan(ctx, root_row, change_list)
                try:
                    answer = self.change_apply(ctx, root_row, plan)
                except DbConflict:
                    continue
                is_applied = True
                # what no row names any more: the bytes replaced or removed, the staged bytes not used
                key_used_set = {row["dataId"] for row in plan["putList"]}
                self.bucket.delete(
                    [self.file_key(ctx.user_id, root_row, data_id) for data_id in plan["dataIdGoneList"]]
                    + [self.file_key(ctx.user_id, root_row, one["dataId"]) for one in staged_list if one["dataId"] not in key_used_set]
                )
                self.bucket_transfer.delete([key_upload(ctx.user_id, one["uploadId"]) for one in staged_list if one.get("uploadId")])
                return answer
            raise ApiError(-2, "the root is being changed by others: try again", {"reason": REASON_CHANGED})
        except Exception:
            # refused, or failed before it was written: the staged bytes are taken back.
            # once written, rows name them, and they stay whatever fails after
            if not is_applied:
                self.bucket.delete([self.file_key(ctx.user_id, root_row, one["dataId"]) for one in staged_list])
            raise

    def root_fresh_get(self, ctx, root_row):
        """the root as it is now; refused while it is removed or an action works on it."""
        row = self.db.get(ctx.pk, root_row["sk"])
        if row is None:
            raise ApiError(-3, f"no doc page or workspace {root_row['rootId']}")
        if row.get("status") != ROOT_STATUS_READY:
            raise ApiError(-2, "it is being removed", {"reason": REASON_REMOVING, "actionId": row.get("actionIdActive") or ""})
        self.action_hold_free_check(ctx, row, KIND_LABEL_DICT[row["kind"]].lower())
        return row

    def write_stage(self, ctx, root_row, change):
        """the bytes of one write, put into the data bucket under a new id:
        { dataId, size, hash, contentType, uploadId? }. said inline (text,
        dataBase64) up to fileInlineMax, or sent before (uploadId)."""
        given_list = [key for key in ("text", "dataBase64", "uploadId") if change.get(key) is not None]
        if len(given_list) != 1:
            raise ApiError(-1, f"a write of {change['path']} brings one of text, dataBase64, uploadId")
        content_type = change.get("contentType") if isinstance(change.get("contentType"), str) and change.get("contentType") else vault_tree.content_type_guess(change["path"])
        data_id = self.id_random_make()
        key = self.file_key(ctx.user_id, root_row, data_id)
        if given_list[0] == "uploadId":
            upload_id = self.id_arg(change, "uploadId")
            key_from = key_upload(ctx.user_id, upload_id)
            size = self.bucket_transfer.head(key_from)
            if size is None:
                raise ApiError(-3, f"no upload {upload_id}: it was not sent, or it is older than an upload is kept")
            self.size_check(size, "fileSizeMax", f"the file {change['path']}")
            digest = hashlib.sha256()
            for chunk in self.bucket_transfer.chunk_iter(key_from):
                digest.update(chunk)
            self.bucket.take(self.bucket_transfer, key_from, key, content_type)
            return {"dataId": data_id, "size": size, "hash": digest.hexdigest(), "contentType": content_type, "uploadId": upload_id}
        if given_list[0] == "text":
            if not isinstance(change["text"], str):
                raise ApiError(-1, f"text of {change['path']} is a text")
            data = change["text"].encode("utf-8")
        else:
            try:
                data = base64.b64decode(change["dataBase64"], validate=True)
            except (ValueError, TypeError):
                raise ApiError(-1, f"dataBase64 of {change['path']} is not base64")
        self.size_check(len(data), "fileInlineMax", f"what a request says of the file {change['path']}", "send it as an upload")
        self.bucket.put(key, data, content_type)
        return {"dataId": data_id, "size": len(data), "hash": vault_tree.hash_of(data), "contentType": content_type}

    def size_check(self, size, limit_key, label, advice=""):
        if int(size) > int(self.limit[limit_key]):
            raise ApiError(
                -10, f"{label} is {size_text(size)}, more than it may be ({size_text(self.limit[limit_key])})" + (f": {advice}" if advice else ""),
                {"limit": limit_key},
            )

    def change_plan(self, ctx, root_row, change_list):
        """what a change list does to the rows of a root as it is now:
        { putList, deleteList, dataIdGoneList, fileCountDelta, sizeDelta,
        removedCount }. refuses what the contract refuses: a file that is not
        there, a hashBase that no longer holds, a path that would be a file and
        a folder, a limit."""
        pk = pk_file(ctx.user_id, root_row["vaultId"], root_row["rootId"])
        revision_next = int(root_row.get("revision") or 0) + 1
        put_by_path = {}
        delete_by_path = {}
        data_id_gone_list = []
        removed_count = 0
        # how many files the list touches: one for a file written, removed or moved
        file_touch_count = 0

        def touch(path):
            if path in put_by_path or path in delete_by_path:
                raise ApiError(-1, f"two changes of one list touch {path}")

        def below_list(path):
            return self.db.query(pk, f"{path}/")

        def is_folder(path):
            row_list, _cursor = self.db.query_page(pk, f"{path}/", limit=1)
            return bool(row_list)

        def target_free_check(path, what):
            """a file may be written at path: no file above it, no folder at it."""
            ancestor_list = vault_tree.path_ancestor_list(path)
            row_by_key = self.db.batch_get([(pk, one) for one in ancestor_list]) if ancestor_list else {}
            for one in ancestor_list:
                if (pk, one) in row_by_key and one not in delete_by_path:
                    raise ApiError(-2, f"{what}: {one} is a file, so nothing lies below it", {"reason": REASON_EXISTS, "path": one})
            if is_folder(path) and not any(vault_tree.is_below(one, path) for one in delete_by_path):
                raise ApiError(-2, f"{what}: {path} is a folder", {"reason": REASON_EXISTS, "path": path})

        def hash_base_check(change, row):
            hash_base = change.get("hashBase")
            if hash_base is None:
                return
            hash_now = (row or {}).get("hash") or ""
            if hash_base == "" and row is not None:
                raise ApiError(-2, f"{change['path']} is there already", {"reason": REASON_EXISTS, "path": change["path"], "hash": hash_now})
            if hash_base != "" and hash_base != hash_now:
                raise ApiError(-2, f"{change['path']} was changed meanwhile: read it again", {"reason": REASON_CHANGED, "path": change["path"], "hash": hash_now})

        for change in change_list:
            if change["op"] == OP_WRITE:
                path = change["path"]
                touch(path)
                row = self.db.get(pk, path)
                hash_base_check(change, row)
                staged = change["staged"]
                if row is not None and row.get("hash") == staged["hash"] and row.get("contentType") == staged["contentType"]:
                    continue  # the same bytes: nothing to write
                file_touch_count += 1
                if row is None:
                    target_free_check(path, f"{path} cannot be written")
                else:
                    data_id_gone_list.append(row["dataId"])
                    delete_by_path[path] = row  # counted out below; the put takes its place
                put_by_path[path] = {
                    "pk": pk, "sk": path, "path": path, "size": staged["size"], "hash": staged["hash"],
                    "dataId": staged["dataId"], "contentType": staged["contentType"], "revision": revision_next,
                    "timeUpdated": ctx.time_ms,
                }
            elif change["op"] == OP_DELETE:
                path = change["path"]
                row = self.db.get(pk, path)
                hash_base_check(change, row)
                row_list = [row] if row is not None else below_list(path)
                if not row_list:
                    raise ApiError(-3, f"no file or folder {path}")
                for one in row_list:
                    touch(one["path"])
                    delete_by_path[one["path"]] = one
                    data_id_gone_list.append(one["dataId"])
                removed_count += len(row_list)
                file_touch_count += len(row_list)
            else:
                path_from, path_to = change["from"], change["to"]
                row = self.db.get(pk, path_from)
                row_list = [row] if row is not None else below_list(path_from)
                if not row_list:
                    raise ApiError(-3, f"no file or folder {path_from}")
                if self.db.get(pk, path_to) is not None:
                    raise ApiError(-2, f"{path_to} is there already", {"reason": REASON_EXISTS, "path": path_to})
                target_free_check(path_to, f"{path_from} cannot be moved to {path_to}")
                for one in row_list:
                    path_new = path_to + one["path"][len(path_from):]
                    try:
                        vault_tree.path_read(path_new)
                    except PathError as error:
                        raise ApiError(-1, str(error))
                    touch(one["path"])
                    touch(path_new)
                    delete_by_path[one["path"]] = one
                    put_by_path[path_new] = dict(one, sk=path_new, path=path_new, revision=revision_next, timeUpdated=ctx.time_ms)
                file_touch_count += len(row_list)

        conflict = vault_tree.tree_conflict_find(list(put_by_path))
        if conflict is not None:
            raise ApiError(-1, f"{conflict[0]} would be a file and a folder at once (with {conflict[1]})")
        # a file written over itself is one row write, not a delete and a put
        delete_list = [row for path, row in delete_by_path.items() if path not in put_by_path]
        put_list = list(put_by_path.values())
        if file_touch_count > int(self.limit["changeFileCountMax"]) or len(put_list) + len(delete_list) > TRANSACT_ROW_MAX:
            raise ApiError(
                -10, f"one change list touches at most {self.limit['changeFileCountMax']} files: send it in parts",
                {"limit": "changeFileCountMax"},
            )
        file_count_delta = len(put_by_path) - len(delete_by_path)
        size_delta = sum(row["size"] for row in put_list) - sum(int(row.get("size") or 0) for row in delete_by_path.values())
        if file_count_delta > 0 and int(root_row.get("fileCount") or 0) + file_count_delta > int(self.limit["rootFileCountMax"]):
            raise ApiError(-10, f"a doc page or a workspace holds at most {self.limit['rootFileCountMax']} files", {"limit": "rootFileCountMax"})
        if size_delta > 0 and int(root_row.get("size") or 0) + size_delta > int(self.limit["rootSizeMax"]):
            raise ApiError(-10, f"a doc page or a workspace holds at most {size_text(self.limit['rootSizeMax'])}", {"limit": "rootSizeMax"})
        data_id_kept_set = {row["dataId"] for row in put_list}
        return {
            "putList": put_list, "deleteList": delete_list, "fileCountDelta": file_count_delta, "sizeDelta": size_delta,
            # the bytes of a file moved are kept: only what was replaced or removed goes
            "dataIdGoneList": [data_id for data_id in data_id_gone_list if data_id not in data_id_kept_set],
            "removedCount": removed_count,
        }

    def change_apply(self, ctx, root_row, plan):
        """the rows of a plan written with the row of the root, in one
        transaction, on the condition that the root is as the plan read it.
        raises DbConflict when it is not: the change is planned again."""
        revision = int(root_row.get("revision") or 0)
        if not plan["putList"] and not plan["deleteList"]:
            return {"rootId": root_row["rootId"], "revision": revision, "fileList": [], "removedCount": 0}
        write_list = [{"op": "put", "row": row} for row in plan["putList"]]
        write_list += [{"op": "delete", "pk": row["pk"], "sk": row["sk"]} for row in plan["deleteList"]]
        write_list.append({
            "op": "update", "pk": ctx.pk, "sk": root_row["sk"], "set": {"timeUpdated": ctx.time_ms},
            "add": {"revision": 1, "fileCount": plan["fileCountDelta"], "size": plan["sizeDelta"]},
            "cond": [("exists",), ("eq", "revision", revision), ("eq", "actionIdActive", ""), ("eq", "status", ROOT_STATUS_READY)] + self.root_file_cond_list(root_row),
        })
        self.db.transact(write_list)
        return {
            "rootId": root_row["rootId"], "revision": revision + 1,
            "fileList": [self.file_answer(ctx, row) for row in plan["putList"]], "removedCount": plan["removedCount"],
        }

    # ------------------------------------------------------ uploads, imports

    def upload_begin(self, ctx, args):
        """where a page sends bytes larger than a request carries: a file of a
        root (then written by file/change with its uploadId), or the zip of an
        import. the address takes exactly that size and that type, for a while;
        what is sent and not used is removed by the store after a day."""
        size = self.int_arg(args, "size", None, 0, 10 ** 13)
        if size is None:
            raise ApiError(-1, "size is the number of bytes to send")
        self.size_check(size, "uploadSizeMax", "the upload")
        content_type = self.text_arg(args, "contentType", 200) or vault_tree.CONTENT_TYPE_DEFAULT
        upload_id = self.id_random_make()
        expire_sec = int(self.config["uploadExpireSec"])
        return {
            "uploadId": upload_id, "method": "PUT", "headerMap": {"Content-Type": content_type}, "size": size, "expireSec": expire_sec,
            "url": self.bucket_transfer.url_put(key_upload(ctx.user_id, upload_id), expire_sec, size, content_type),
        }

    def file_import(self, ctx, args):
        """the files of a zip written into a root: by an action. mode replace:
        the root then holds what the zip holds; merge: the files of the zip
        over what it has."""
        root_row = self.root_row_get(ctx, args)
        self.root_file_open_check(root_row)
        upload_id = self.id_arg(args, "uploadId")
        mode = args.get("mode") or IMPORT_MODE_REPLACE
        if mode not in IMPORT_MODE_LIST:
            raise ApiError(-1, f"mode is one of {', '.join(IMPORT_MODE_LIST)}")
        size = self.bucket_transfer.head(key_upload(ctx.user_id, upload_id))
        if size is None:
            raise ApiError(-3, f"no upload {upload_id}: it was not sent, or it is older than an upload is kept")
        action_row = self.action_make(
            ctx, ACTION_KIND_FILE_IMPORT, {"uploadId": upload_id, "mode": mode, "size": size}, self.target_build(root_row),
            root_row.get("name") or "", hold_row=root_row, hold_label=KIND_LABEL_DICT[root_row["kind"]].lower(),
            hold_cond=[("eq", "status", ROOT_STATUS_READY)] + self.root_file_cond_list(root_row),
        )
        return {"action": self.action_answer(ctx, action_row)}

    # ================================================================ model

    def reader_get(self, ctx, root_row):
        return RootReader(self, ctx.user_id, root_row, self.file_row_list(ctx.user_id, root_row))

    def model_get(self, ctx, args):
        """what a root holds, read by the folder convention of react-doc:
        kept by the revision it was read at, so asking again costs a row.
        version: what a version of a doc page holds, read from its zip (a
        deployment that names a version checks what it will build)."""
        root_row = self.root_row_get(ctx, args)
        if args.get("version") not in (None, ""):
            if root_row["kind"] != KIND_DOC_PAGE:
                raise ApiError(-1, "a version is one of a doc page")
            _root_row, version_row = self.version_row_get(ctx, {"vaultId": root_row["vaultId"], "docPageId": root_row["rootId"], "version": args["version"]})
            key = (root_row["pk"], root_row["sk"], "version", int(version_row["version"]))
            if key not in self._model_cache:
                with self.work_dir_make() as dir_work:
                    path_zip = os.path.join(dir_work, "version.zip")
                    self.bucket.file_get(key_version_zip(ctx.user_id, root_row["vaultId"], root_row["rootId"], version_row["version"]), path_zip)
                    reader = vault_model.ZipReader(path_zip)
                    try:
                        cache_put(self._model_cache, key, vault_model.model_read(KIND_DOC_PAGE, reader), MODEL_CACHE_MAX)
                    finally:
                        reader.close()
            return {"rootId": root_row["rootId"], "kind": root_row["kind"], "revision": int(version_row.get("revision") or 0), "version": int(version_row["version"]), "model": self._model_cache[key]}
        key = (root_row["pk"], root_row["sk"], int(root_row.get("revision") or 0))
        if key not in self._model_cache:
            cache_put(self._model_cache, key, vault_model.model_read(root_row["kind"], self.reader_get(ctx, root_row)), MODEL_CACHE_MAX)
        return {"rootId": root_row["rootId"], "kind": root_row["kind"], "revision": key[2], "model": self._model_cache[key]}

    def model_item_list(self, ctx, args):
        """the asset items of a doc page, one by one, each with the files a
        maintenance run reads and rewrites (its item.yaml, its head version)."""
        root_row = self.root_row_get(ctx, args, KIND_DOC_PAGE)
        object_id = self.id_arg(args, "objectId") if args.get("objectId") else ""
        path_prefix = self.path_arg(args, "pathPrefix", is_empty_ok=True)
        reader = self.reader_get(ctx, root_row)
        meta_count = len([path for path in reader.path_list() if path.endswith(f"/{vault_model.ITEM_META_FILE}") and path.startswith(path_prefix)])
        if meta_count > int(self.limit["itemListCountMax"]):
            raise ApiError(
                -10, f"{meta_count} items lie there, more than one answer lists ({self.limit['itemListCountMax']}): name a pathPrefix or an objectId",
                {"limit": "itemListCountMax"},
            )
        item_list, problem_list = vault_model.item_list_read(reader, object_id, path_prefix)
        for item in item_list:
            head = reader.row_by_path.get(item["headPath"]) if item["headPath"] else None
            meta = reader.row_by_path.get(item["metaPath"])
            item["metaHash"] = (meta or {}).get("hash") or ""
            item["headHash"] = (head or {}).get("hash") or ""
            item["headSize"] = int((head or {}).get("size") or 0)
        return {"rootId": root_row["rootId"], "revision": int(root_row.get("revision") or 0), "itemList": item_list, "problemList": problem_list}

    # ============================================================ snapshots

    def snapshot_answer(self, ctx, row, root_by_id=None):
        source = row.get("source") or {}
        answer = {
            "snapshotId": row["snapshotId"],
            "vaultId": row["vaultId"],
            "note": row.get("note") or "",
            "source": source,
            "fileCount": int(row.get("fileCount") or 0),
            "size": int(row.get("size") or 0),
            "zipSize": int(row.get("zipSize") or 0),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
        }
        if root_by_id is not None:
            answer["isSourceThere"] = (row["vaultId"], source.get("rootId")) in root_by_id
        return answer

    def snapshot_row_get(self, ctx, args):
        vault_id = self.vault_id_arg(ctx, args)
        snapshot_id = self.id_arg(args, "snapshotId")
        row = self.db.get(ctx.pk, sk_snapshot(vault_id, snapshot_id))
        if row is None:
            raise ApiError(-3, f"no snapshot {snapshot_id} in the vault {vault_id}")
        return row

    def snapshot_list(self, ctx, args):
        vault_row = self.vault_row_get(ctx, args)
        root_id = self.id_arg(args, "rootId") if args.get("rootId") else ""
        root_by_id = self.root_by_id_get(ctx, vault_row["vaultId"])
        row_list = [
            row for row in self.db.query(ctx.pk, f"{SK_SNAPSHOT}{vault_row['vaultId']}#")
            if not root_id or (row.get("source") or {}).get("rootId") == root_id
        ]
        return {"snapshotList": [self.snapshot_answer(ctx, row, root_by_id) for row in reversed(row_list)]}

    def snapshot_get(self, ctx, args):
        row = self.snapshot_row_get(ctx, args)
        return {"snapshot": self.snapshot_answer(ctx, row, self.root_by_id_get(ctx, row["vaultId"]))}

    def snapshot_create(self, ctx, args):
        """the files of a root as they are now, kept as one zip: by an action.
        the root is held meanwhile, so the snapshot is one moment of it."""
        root_row = self.root_row_get(ctx, args)
        self.limit_check(len(self.db.query(ctx.pk, f"{SK_SNAPSHOT}{root_row['vaultId']}#")), "snapshotCountMax", "snapshots in one vault")
        action_row = self.action_make(
            ctx, ACTION_KIND_SNAPSHOT_CREATE, {"note": self.text_arg(args, "note", NOTE_LENGTH_MAX)}, self.target_build(root_row),
            root_row.get("name") or "", hold_row=root_row, hold_label=KIND_LABEL_DICT[root_row["kind"]].lower(),
            hold_cond=[("eq", "status", ROOT_STATUS_READY)],
        )
        return {"action": self.action_answer(ctx, action_row)}

    def snapshot_restore(self, ctx, args):
        """a root made to hold what a snapshot holds: by an action. rootId:
        the root to fill, of the kind the snapshot is of; without it, the root
        the snapshot was taken of."""
        snapshot_row = self.snapshot_row_get(ctx, args)
        source = snapshot_row.get("source") or {}
        root_args = {"vaultId": snapshot_row["vaultId"], "rootId": args.get("rootId") or source.get("rootId")}
        try:
            root_row = self.root_row_get(ctx, root_args)
        except ApiError as error:
            if error.code == -3 and not args.get("rootId"):
                raise ApiError(-3, "the doc page or workspace this snapshot was taken of is gone: name the one to fill (rootId)")
            raise
        if root_row["kind"] != source.get("kind"):
            word = KIND_LABEL_DICT.get(source.get("kind"), "root").lower()
            raise ApiError(-1, f"a snapshot of a {word} fills a {word}, not a {KIND_LABEL_DICT[root_row['kind']].lower()}")
        self.root_file_open_check(root_row)
        action_row = self.action_make(
            ctx, ACTION_KIND_SNAPSHOT_RESTORE, {"snapshotId": snapshot_row["snapshotId"]}, self.target_build(root_row),
            root_row.get("name") or "", hold_row=root_row, hold_label=KIND_LABEL_DICT[root_row["kind"]].lower(),
            hold_cond=[("eq", "status", ROOT_STATUS_READY)] + self.root_file_cond_list(root_row),
        )
        return {"action": self.action_answer(ctx, action_row)}

    def snapshot_meta_set(self, ctx, args):
        row = self.snapshot_row_get(ctx, args)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": self.meta_patch_read(ctx, args, is_name=False), "cond": [("exists",)]}])
        return self.snapshot_get(ctx, args)

    def snapshot_delete(self, ctx, args):
        """refused while an action restores from the snapshot."""
        row = self.snapshot_row_get(ctx, args)
        for action_row in self.action_row_list(ctx):
            if action_row["status"] in ACTION_STATUS_OPEN_LIST and (action_row.get("param") or {}).get("snapshotId") == row["snapshotId"]:
                raise ApiError(-2, "an action is restoring from this snapshot", {"reason": REASON_BUSY, "actionId": action_row["actionId"]})
        self.bucket.delete_prefix(key_snapshot_prefix(ctx.user_id, row["vaultId"], row["snapshotId"]))
        self.db.batch_delete([(ctx.pk, row["sk"])])
        return {}

    def snapshot_url(self, ctx, args):
        row = self.snapshot_row_get(ctx, args)
        source = row.get("source") or {}
        file_name = f"{source.get('name') or 'snapshot'}-{row['snapshotId']}.zip"
        return self.url_answer(self.bucket, key_snapshot_zip(ctx.user_id, row["vaultId"], row["snapshotId"]), file_name, row.get("zipSize"))

    def snapshot_file_list(self, ctx, args):
        """the files of a snapshot, one folder at a time."""
        row = self.snapshot_row_get(ctx, args)
        path = self.path_arg(args, is_empty_ok=True)
        key = key_snapshot_file_list(ctx.user_id, row["vaultId"], row["snapshotId"])
        if key not in self._file_list_cache:
            data = self.bucket.get(key)
            if data is None:
                raise ApiError(-3, "the list of the files of the snapshot is gone")
            cache_put(self._file_list_cache, key, json.loads(data.decode("utf-8")), FILE_LIST_CACHE_MAX)
        item_list = vault_tree.dir_item_list(self._file_list_cache[key], path)
        if path and not item_list:
            raise ApiError(-3, f"the snapshot has no folder {path}")
        return {"snapshotId": row["snapshotId"], "path": path, "itemList": item_list}

    # ============================================================= versions
    #
    # a version of a doc page: its files frozen as one zip, numbered by the doc
    # page, never rewritten. version/create freezes what the doc page holds;
    # version/push takes a zip a desk sent, makes the doc page hold it, then
    # freezes it (both actions hold the doc page). the doc page row says its
    # latest version and the revision it was frozen at, so what the doc page
    # holds beyond its latest version (changed in the vault since) is known,
    # and a push does not overwrite it unless forced.

    def root_version_answer(self, row):
        """what a doc page says of its versions: { last, at, isChanged }. at:
        the version it holds now (0 when it holds what no version holds)."""
        last = int(row.get("versionLast") or 0)
        revision_frozen = row.get("versionRevision")
        is_changed = revision_frozen is None or int(revision_frozen) != int(row.get("revision") or 0)
        # a doc page from before versions, that holds files: what it holds is no version, and is kept
        if revision_frozen is None and not int(row.get("fileCount") or 0):
            is_changed = False
        return {"last": last, "at": 0 if is_changed else last, "isChanged": is_changed}

    def doc_page_version_answer(self, ctx, row, version_last):
        return {
            "vaultId": row["vaultId"], "docPageId": row["docPageId"], "version": int(row["version"]),
            "note": row.get("note") or "", "origin": row.get("origin") or {}, "actor": row.get("actor") or {},
            "revision": int(row.get("revision") or 0), "fileCount": int(row.get("fileCount") or 0), "size": int(row.get("size") or 0),
            "zipSize": int(row.get("zipSize") or 0), "hash": row.get("hash") or "", "isLatest": int(row["version"]) == int(version_last),
            "timeCreated": ctx.time_text(row.get("timeCreated")),
        }

    def version_root_get(self, ctx, args, is_ready=True):
        return self.root_row_get(ctx, args, KIND_DOC_PAGE, "docPageId", is_ready=is_ready)

    def version_row_get(self, ctx, args):
        root_row = self.version_root_get(ctx, args, is_ready=False)
        version = self.int_arg(args, "version", None, 1, 10 ** 6)
        if version is None:
            raise ApiError(-1, "version is the number of a version")
        row = self.db.get(ctx.pk, sk_version(root_row["vaultId"], root_row["rootId"], version))
        if row is None:
            raise ApiError(-3, f"the doc page {root_row.get('name') or root_row['rootId']} has no version {version}")
        return root_row, row

    def version_list(self, ctx, args):
        root_row = self.version_root_get(ctx, args, is_ready=False)
        version_last = int(root_row.get("versionLast") or 0)
        row_list = self.db.query(ctx.pk, sk_version_prefix(root_row["vaultId"], root_row["rootId"]))
        return {
            "docPage": self.root_answer(ctx, root_row),
            "versionList": [self.doc_page_version_answer(ctx, row, version_last) for row in reversed(row_list)],
        }

    def version_get(self, ctx, args):
        root_row, row = self.version_row_get(ctx, args)
        return {"version": self.doc_page_version_answer(ctx, row, int(root_row.get("versionLast") or 0))}

    def origin_read(self, ctx, value):
        """where a version came from, as the request says it: a few short
        texts, kept as said. the door it came through decides the kind."""
        value = value if isinstance(value, dict) else {}

        def text(one):
            return str(one)[:VERSION_ORIGIN_TEXT_MAX] if isinstance(one, (str, int, float)) else ""

        tool = value.get("tool") if isinstance(value.get("tool"), dict) else {}
        git = value.get("git") if isinstance(value.get("git"), dict) else {}
        origin = {"kind": "cli" if ctx.door == "key" else ("maintain" if ctx.is_maintain else (value.get("kind") if value.get("kind") in VERSION_ORIGIN_KIND_LIST else "console"))}
        if tool:
            origin["tool"] = {"name": text(tool.get("name")), "version": text(tool.get("version"))}
        if git:
            origin["git"] = {"commit": text(git.get("commit"))[:64], "branch": text(git.get("branch")), "isDirty": bool(git.get("isDirty"))}
        return origin

    def version_room_check(self, ctx, root_row):
        count = len(self.db.query(ctx.pk, sk_version_prefix(root_row["vaultId"], root_row["rootId"])))
        self.limit_check(count, "versionCountMax", "versions of one doc page (remove an old one)")

    def version_create(self, ctx, args):
        """the next version, frozen of what the doc page holds now: by an
        action. refused when it holds its latest version already."""
        root_row = self.version_root_get(ctx, args)
        if self.root_state_get(root_row) == ROOT_STATE_TRASHED:
            raise ApiError(-2, "the doc page is in the trash: restore it first", {"reason": REASON_TRASHED})
        version = self.root_version_answer(root_row)
        if version["last"] and not version["isChanged"]:
            raise ApiError(-2, f"the doc page holds its version {version['last']} as it is: nothing to freeze", {"reason": REASON_UNCHANGED, "version": version["last"]})
        self.version_room_check(ctx, root_row)
        action_row = self.action_make(
            ctx, ACTION_KIND_VERSION_FREEZE, {"note": self.text_arg(args, "note", NOTE_LENGTH_MAX), "origin": self.origin_read(ctx, args.get("origin"))},
            self.target_build(root_row), root_row.get("name") or "", hold_row=root_row, hold_label="doc page",
            hold_cond=[("eq", "status", ROOT_STATUS_READY)],
        )
        return {"action": self.action_answer(ctx, action_row)}

    def version_push(self, ctx, args):
        """a zip a desk sent made the next version: by an action, the doc page
        then holds what the zip holds, and that is frozen. refused while the
        doc page holds what no version holds (it was changed in the vault
        since its latest version), unless isForced; and when versionBase is
        not its latest version (somebody pushed meanwhile)."""
        root_row = self.version_root_get(ctx, args)
        self.root_file_open_check(root_row)
        upload_id = self.id_arg(args, "uploadId")
        version = self.root_version_answer(root_row)
        if args.get("versionBase") is not None:
            version_base = self.int_arg(args, "versionBase", 0, 0, 10 ** 6)
            if version_base != version["last"]:
                raise ApiError(-2, f"the latest version is {version['last']}, not {version_base}: somebody pushed meanwhile", {"reason": REASON_CHANGED, "version": version["last"]})
        if version["isChanged"] and not bool_arg(args.get("isForced")):
            raise ApiError(
                -2, "the doc page was changed in the vault since its latest version, and a push would replace what it holds: freeze a version of it first, or push with force",
                {"reason": REASON_UNVERSIONED, "version": version["last"], "revision": int(root_row.get("revision") or 0)},
            )
        self.version_room_check(ctx, root_row)
        size = self.bucket_transfer.head(key_upload(ctx.user_id, upload_id))
        if size is None:
            raise ApiError(-3, f"no upload {upload_id}: it was not sent, or it is older than an upload is kept")
        action_row = self.action_make(
            ctx, ACTION_KIND_VERSION_PUSH,
            {"uploadId": upload_id, "size": size, "note": self.text_arg(args, "note", NOTE_LENGTH_MAX), "origin": self.origin_read(ctx, args.get("origin"))},
            self.target_build(root_row), root_row.get("name") or "", hold_row=root_row, hold_label="doc page",
            hold_cond=[("eq", "status", ROOT_STATUS_READY)] + self.root_file_cond_list(root_row),
        )
        return {"action": self.action_answer(ctx, action_row)}

    def version_meta_set(self, ctx, args):
        root_row, row = self.version_row_get(ctx, args)
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": {"note": self.text_arg(args, "note", NOTE_LENGTH_MAX)}, "cond": [("exists",)]}])
        return {"version": self.doc_page_version_answer(ctx, self.db.get(ctx.pk, row["sk"]), int(root_row.get("versionLast") or 0))}

    def version_delete(self, ctx, args):
        """a version removed: refused for the latest one, which is what the
        doc page is at. a deployment naming it says so at its next check."""
        root_row, row = self.version_row_get(ctx, args)
        if int(row["version"]) == int(root_row.get("versionLast") or 0):
            raise ApiError(-2, "the latest version is not removed: it is what the doc page is at", {"reason": REASON_LATEST})
        self.bucket.delete_prefix(key_version_prefix(ctx.user_id, root_row["vaultId"], root_row["rootId"], row["version"]))
        self.db.batch_delete([(ctx.pk, row["sk"])])
        return {}

    def version_url(self, ctx, args):
        root_row, row = self.version_row_get(ctx, args)
        file_name = f"{root_row.get('name') or 'doc-page'}-v{row['version']}.zip"
        return self.url_answer(self.bucket, key_version_zip(ctx.user_id, root_row["vaultId"], root_row["rootId"], row["version"]), file_name, row.get("zipSize"))

    def version_file_list(self, ctx, args):
        """the files of a version, one folder at a time."""
        root_row, row = self.version_row_get(ctx, args)
        path = self.path_arg(args, is_empty_ok=True)
        key = key_version_file_list(ctx.user_id, root_row["vaultId"], root_row["rootId"], row["version"])
        if key not in self._file_list_cache:
            data = self.bucket.get(key)
            if data is None:
                raise ApiError(-3, "the list of the files of the version is gone")
            cache_put(self._file_list_cache, key, json.loads(data.decode("utf-8")), FILE_LIST_CACHE_MAX)
        item_list = vault_tree.dir_item_list(self._file_list_cache[key], path)
        if path and not item_list:
            raise ApiError(-3, f"the version has no folder {path}")
        return {"docPageId": root_row["rootId"], "version": int(row["version"]), "path": path, "itemList": item_list}

    def key_grant_check(self, ctx, grant):
        """a grant of a new key names a vault of the account, and a doc page of it when it names one."""
        if grant.get("permission") == KEY_PERMISSION_VERSION_PUSH:
            self.vault_row_get(ctx, {"vaultId": grant["vaultId"]})
            if grant.get("docPageId"):
                self.version_root_get(ctx, {"vaultId": grant["vaultId"], "docPageId": grant["docPageId"]}, is_ready=False)

    def version_freeze(self, run, root_row):
        """the files of a doc page the action holds, frozen as its next
        version -> the result of the action."""
        user_id = run.user_id
        vault_id = root_row["vaultId"]
        row_list = self.file_row_list(user_id, root_row)
        version = int(root_row.get("versionLast") or 0) + 1
        path_zip = os.path.join(run.dir_work, "version.zip")
        self.root_zip_write(user_id, root_row, row_list, path_zip)
        zip_size = os.path.getsize(path_zip)
        digest = hashlib.sha256()
        with open(path_zip, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK_SIZE), b""):
                digest.update(chunk)
        file_list = [{"path": row["path"], "size": int(row.get("size") or 0), "hash": row.get("hash") or "", "kind": vault_tree.KIND_FILE} for row in row_list]
        self.bucket.file_put(key_version_zip(user_id, vault_id, root_row["rootId"], version), path_zip, CONTENT_TYPE_ZIP)
        self.bucket.put(key_version_file_list(user_id, vault_id, root_row["rootId"], version), json_bytes(file_list), CONTENT_TYPE_JSON)
        time_now = self.time_ms_get()
        revision = int(root_row.get("revision") or 0)
        size = sum(one["size"] for one in file_list)
        version_row = {
            "pk": pk_user(user_id), "sk": sk_version(vault_id, root_row["rootId"], version), "vaultId": vault_id, "docPageId": root_row["rootId"],
            "version": version, "note": run.param.get("note") or "", "origin": run.param.get("origin") or {}, "actor": run.action_row.get("actor") or {},
            "revision": revision, "fileCount": len(file_list), "size": size, "zipSize": zip_size, "hash": digest.hexdigest(), "timeCreated": time_now,
        }
        try:
            self.db.transact([
                {"op": "put", "row": version_row, "cond": [("absent",)]},
                # the doc page as it was frozen: held by this action, at that revision
                {"op": "update", "pk": root_row["pk"], "sk": root_row["sk"], "set": {"versionLast": version, "versionRevision": revision, "timeUpdated": time_now},
                 "cond": [("exists",), ("eq", "revision", revision), ("eq", "actionIdActive", run.action_row["actionId"])]},
            ])
        except DbConflict:
            self.bucket.delete_prefix(key_version_prefix(user_id, vault_id, root_row["rootId"], version))
            raise ActionRefusal("the doc page was changed or taken meanwhile")
        run.log(f"version {version} is kept: {len(file_list)} file(s), {size_text(size)}, {size_text(zip_size)} zipped, of revision {revision}")
        return {"docPageId": root_row["rootId"], "version": version, "isSame": False, "fileCount": len(file_list), "size": size, "zipSize": zip_size, "revision": revision}

    def version_freeze_run(self, run):
        """versionFreeze: the doc page as it is now, its next version."""
        return self.version_freeze(run, self.run_root_get(run))

    def version_push_run(self, run):
        """versionPush: the zip a desk sent written into the doc page in the
        place of what it holds, then frozen as its next version. a zip that
        holds what the latest version holds, file by file, makes no version:
        the doc page is at that version again."""
        root_row = self.run_root_get(run)
        key = key_upload(run.user_id, run.param["uploadId"])
        path_zip = os.path.join(run.dir_work, "push.zip")
        if self.bucket_transfer.head(key) is None:
            raise ActionRefusal("the upload is gone: it is older than an upload is kept")
        self.bucket_transfer.file_get(key, path_zip)
        self.tree_fill(run, root_row, path_zip, IMPORT_MODE_REPLACE, is_top_folder_stripped=True)
        self.bucket_transfer.delete([key])
        root_row = self.db.get(root_row["pk"], root_row["sk"])
        version_last = int(root_row.get("versionLast") or 0)
        if version_last:
            data = self.bucket.get(key_version_file_list(run.user_id, root_row["vaultId"], root_row["rootId"], version_last))
            frozen = {(one["path"], one["hash"]) for one in json.loads(data.decode("utf-8"))} if data else None
            now = {(row["path"], row.get("hash") or "") for row in self.file_row_list(run.user_id, root_row)}
            if frozen == now:
                revision = int(root_row.get("revision") or 0)
                self.db.transact([{
                    "op": "update", "pk": root_row["pk"], "sk": root_row["sk"], "set": {"versionRevision": revision},
                    "cond": [("exists",), ("eq", "revision", revision), ("eq", "actionIdActive", run.action_row["actionId"])],
                }])
                run.log(f"what was sent is what version {version_last} holds: no new version")
                return {"docPageId": root_row["rootId"], "version": version_last, "isSame": True, "revision": revision}
        return self.version_freeze(run, root_row)

    # ============================================================ the worker
    #
    # an action works on one root, which it holds: no change of a page is
    # written meanwhile, so its rows are written without conditions.

    def run_root_get(self, run):
        """the root an action holds; gone, or held by another one since: the action ends."""
        root_row = self.db.get(pk_user(run.user_id), sk_root(run.target["vaultId"], run.target_id))
        if root_row is None or root_row.get("actionIdActive") != run.action_row["actionId"]:
            raise ActionRefusal("the doc page or workspace was removed, or taken by another action, meanwhile")
        return root_row

    def file_import_run(self, run):
        """fileImport: the zip a page sent, written into the root."""
        root_row = self.run_root_get(run)
        key = key_upload(run.user_id, run.param["uploadId"])
        path_zip = os.path.join(run.dir_work, "import.zip")
        if self.bucket_transfer.head(key) is None:
            raise ActionRefusal("the upload is gone: it is older than an upload is kept")
        self.bucket_transfer.file_get(key, path_zip)
        result = self.tree_fill(run, root_row, path_zip, run.param.get("mode") or IMPORT_MODE_REPLACE, is_top_folder_stripped=True)
        self.bucket_transfer.delete([key])
        return result

    def snapshot_restore_run(self, run):
        """snapshotRestore: the zip of a snapshot, written into the root in the place of what it holds."""
        root_row = self.run_root_get(run)
        snapshot_id = run.param["snapshotId"]
        if self.db.get(pk_user(run.user_id), sk_snapshot(root_row["vaultId"], snapshot_id)) is None:
            raise ActionRefusal("the snapshot was removed meanwhile")
        path_zip = os.path.join(run.dir_work, "snapshot.zip")
        self.bucket.file_get(key_snapshot_zip(run.user_id, root_row["vaultId"], snapshot_id), path_zip)
        return dict(self.tree_fill(run, root_row, path_zip, IMPORT_MODE_REPLACE, is_top_folder_stripped=False), snapshotId=snapshot_id)

    def tree_fill(self, run, root_row, path_zip, mode, is_top_folder_stripped, data_by_path=None):
        """the files of a zip written into a root. data_by_path: the bytes of
        some of its files, written in the place of what the zip holds of them.
          -> the names of the zip read as paths (a top folder all files share is
             left out), checked against the limits before anything is written
          -> every file put into the bucket under a new id (several at once)
          -> the rows of the files written; replace: the rows the zip has not, removed
          -> the bytes no row names any more removed; the root at its next revision"""
        user_id = run.user_id
        pk = pk_file(user_id, root_row["vaultId"], root_row["rootId"])
        try:
            zip_file = zipfile.ZipFile(path_zip)
        except zipfile.BadZipFile:
            raise ActionRefusal("what was sent is not a zip")
        with zip_file:
            info_by_name = {info.filename: info for info in zip_file.infolist() if not info.is_dir()}
            pair_list, skipped_count = vault_tree.zip_name_list_read(list(info_by_name), is_top_folder_stripped)
            data_given_by_name = {name: (data_by_path or {})[path] for name, path in pair_list if path in (data_by_path or {})}
            row_before_list = self.file_row_list(user_id, root_row)
            row_before_by_path = {row["path"]: row for row in row_before_list}
            path_kept_list = [] if mode == IMPORT_MODE_REPLACE else [path for path in row_before_by_path if path not in {path_new for _name, path_new in pair_list}]
            conflict = vault_tree.tree_conflict_find([path for _name, path in pair_list], path_kept_list)
            if conflict is not None:
                raise ActionRefusal(f"{conflict[0]} would be a file and a folder at once (with {conflict[1]})")
            size_total = sum(info_by_name[name].file_size for name, _path in pair_list) + sum(int(row_before_by_path[path].get("size") or 0) for path in path_kept_list)
            file_count = len(pair_list) + len(path_kept_list)
            if file_count > int(self.limit["rootFileCountMax"]):
                raise ActionRefusal(f"it would hold {file_count} files, more than a doc page or a workspace may ({self.limit['rootFileCountMax']})")
            if size_total > int(self.limit["rootSizeMax"]):
                raise ActionRefusal(f"it would hold {size_text(size_total)}, more than a doc page or a workspace may ({size_text(self.limit['rootSizeMax'])})")
            for name, path in pair_list:
                if info_by_name[name].file_size > int(self.limit["fileSizeMax"]):
                    raise ActionRefusal(f"{path} is {size_text(info_by_name[name].file_size)}, more than a file may be ({size_text(self.limit['fileSizeMax'])})")
            run.log(f"the zip holds {len(pair_list)} file(s), {size_text(sum(info_by_name[name].file_size for name, _path in pair_list))}" + (f"; {skipped_count} left out (what a desk adds beside the files)" if skipped_count else ""))
            revision_next = int(root_row.get("revision") or 0) + 1
            time_now = self.time_ms_get()

            def row_build(path, data_id, size, hash_text, content_type):
                return {
                    "pk": pk, "sk": path, "path": path, "size": size, "hash": hash_text, "dataId": data_id,
                    "contentType": content_type, "revision": revision_next, "timeUpdated": time_now,
                }

            # a zip is read by one reader at a time: the entries are read in this thread, a window
            # of them at once, and the puts of a window go out together
            row_new_list = []
            for index in range(0, len(pair_list), WORKER_WINDOW):
                window = pair_list[index:index + WORKER_WINDOW]
                small_list = [pair for pair in window if info_by_name[pair[0]].file_size <= WORKER_MEMORY_FILE_MAX or pair[0] in data_given_by_name]
                data_by_name = {name: data_given_by_name[name] if name in data_given_by_name else zip_file.read(name) for name, _path in small_list}

                def small_put(pair):
                    name, path = pair
                    data = data_by_name[name]
                    data_id = self.id_random_make()
                    content_type = vault_tree.content_type_guess(path)
                    self.bucket.put(self.file_key(user_id, root_row, data_id), data, content_type)
                    return row_build(path, data_id, len(data), vault_tree.hash_of(data), content_type)

                row_new_list.extend(self.pool.map(small_put, small_list))
                for name, path in window:
                    if info_by_name[name].file_size > WORKER_MEMORY_FILE_MAX and name not in data_given_by_name:
                        data_id = self.id_random_make()
                        content_type = vault_tree.content_type_guess(path)
                        size, hash_text = self.zip_entry_put(
                            zip_file, name, self.file_key(user_id, root_row, data_id), content_type, os.path.join(run.dir_work, f"entry-{data_id}")
                        )
                        row_new_list.append(row_build(path, data_id, size, hash_text, content_type))
        size_read = sum(row["size"] for row in row_new_list)
        if size_read + sum(int(row_before_by_path[path].get("size") or 0) for path in path_kept_list) > int(self.limit["rootSizeMax"]):
            # a zip that says less than it holds: what was put is taken back
            self.bucket.delete([self.file_key(user_id, root_row, row["dataId"]) for row in row_new_list])
            raise ActionRefusal("the zip holds more than it says, and more than a doc page or a workspace may")
        path_new_set = {row["path"] for row in row_new_list}
        row_gone_list = [row for path, row in row_before_by_path.items() if path in path_new_set or mode == IMPORT_MODE_REPLACE]
        self.db.batch_put(row_new_list)
        self.db.batch_delete([(row["pk"], row["sk"]) for row in row_gone_list if row["path"] not in path_new_set])
        self.bucket.delete([self.file_key(user_id, root_row, row["dataId"]) for row in row_gone_list])
        size_after = size_read + sum(int(row_before_by_path[path].get("size") or 0) for path in path_kept_list)
        self.db.transact([{
            "op": "update", "pk": root_row["pk"], "sk": root_row["sk"],
            "set": {"revision": revision_next, "fileCount": file_count, "size": size_after, "timeUpdated": time_now}, "cond": [("exists",)],
        }])
        run.log(f"written: {len(row_new_list)} file(s); the {KIND_LABEL_DICT[root_row['kind']].lower()} holds {file_count} file(s), {size_text(size_after)}, at revision {revision_next}")
        return {"rootId": root_row["rootId"], "revision": revision_next, "fileCount": file_count, "size": size_after, "writtenCount": len(row_new_list), "skippedCount": skipped_count}

    def zip_entry_put(self, zip_file, name, key, content_type, path_temp):
        """a large file of a zip, through a file of the work folder -> (size, hash)."""
        digest = hashlib.sha256()
        size = 0
        with zip_file.open(name) as source, open(path_temp, "wb") as target:
            while True:
                chunk = source.read(CHUNK_SIZE)
                if not chunk:
                    break
                size += len(chunk)
                if size > int(self.limit["fileSizeMax"]):
                    raise ActionRefusal(f"{name} holds more than it says, and more than a file may be")
                digest.update(chunk)
                target.write(chunk)
        self.bucket.file_put(key, path_temp, content_type)
        os.remove(path_temp)
        return size, digest.hexdigest()

    def snapshot_create_run(self, run):
        """snapshotCreate: every file of the root written into one zip, each
        at its path, with their list beside it: the form of a commit of the
        code service. the small files are read several at once."""
        root_row = self.run_root_get(run)
        user_id = run.user_id
        vault_id = root_row["vaultId"]
        row_list = self.file_row_list(user_id, root_row)
        path_zip = os.path.join(run.dir_work, "tree.zip")
        self.root_zip_write(user_id, root_row, row_list, path_zip)
        zip_size = os.path.getsize(path_zip)
        snapshot_id = self.id_make()
        file_list = [{"path": row["path"], "size": int(row.get("size") or 0), "hash": row.get("hash") or "", "kind": vault_tree.KIND_FILE} for row in row_list]
        self.bucket.file_put(key_snapshot_zip(user_id, vault_id, snapshot_id), path_zip, CONTENT_TYPE_ZIP)
        self.bucket.put(key_snapshot_file_list(user_id, vault_id, snapshot_id), json_bytes(file_list), CONTENT_TYPE_JSON)
        size = sum(one["size"] for one in file_list)
        snapshot_row = {
            "pk": pk_user(user_id), "sk": sk_snapshot(vault_id, snapshot_id), "snapshotId": snapshot_id, "vaultId": vault_id,
            "note": run.param.get("note") or "", "fileCount": len(file_list), "size": size, "zipSize": zip_size,
            "timeCreated": self.time_ms_get(),
            # where it came from: remembered, not depended on
            "source": {"rootId": root_row["rootId"], "kind": root_row["kind"], "name": root_row.get("name") or "", "revision": int(root_row.get("revision") or 0)},
        }
        if root_row["kind"] == KIND_WORKSPACE:
            snapshot_row["source"]["mountList"] = root_row.get("mountList") or []
        try:
            self.db.transact([
                {"op": "put", "row": snapshot_row, "cond": [("absent",)]},
                # the vault still there: a snapshot never stands without its vault
                {"op": "update", "pk": pk_user(user_id), "sk": sk_vault(vault_id), "set": {"timeUpdated": snapshot_row["timeCreated"]}, "cond": [("exists",)]},
            ])
        except DbConflict:
            self.bucket.delete_prefix(key_snapshot_prefix(user_id, vault_id, snapshot_id))
            raise ActionRefusal("the vault was removed meanwhile")
        run.log(f"the snapshot is kept: {len(file_list)} file(s), {size_text(size)}, {size_text(zip_size)} zipped, of revision {snapshot_row['source']['revision']}")
        return {"snapshotId": snapshot_id, "rootId": root_row["rootId"], "fileCount": len(file_list), "size": size, "zipSize": zip_size}

    def root_zip_write(self, user_id, root_row, row_list, path_zip):
        """the files of a root (their rows) written into one zip, each at its
        path: what a snapshot is, and one root of a template. the small files
        are read several at once."""
        with zipfile.ZipFile(path_zip, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zip_file:
            for index in range(0, len(row_list), WORKER_WINDOW):
                window = row_list[index:index + WORKER_WINDOW]
                small_list = [row for row in window if int(row.get("size") or 0) <= WORKER_MEMORY_FILE_MAX]
                data_by_path = dict(zip([row["path"] for row in small_list], self.data_read_many(user_id, root_row, small_list)))
                for row in window:
                    info = zipfile.ZipInfo(row["path"], (2020, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o644 << 16
                    if row["path"] in data_by_path:
                        if data_by_path[row["path"]] is None:
                            raise ActionRefusal(f"the bytes of {row['path']} are gone: check the root (maintain/root/check)")
                        zip_file.writestr(info, data_by_path[row["path"]])
                    else:
                        with zip_file.open(info, "w", force_zip64=True) as target:
                            for chunk in self.bucket.chunk_iter(self.file_key(user_id, root_row, row["dataId"])):
                                target.write(chunk)

    def root_purge(self, user_id, root_row):
        """a root removed whole: the rows of its files, their bytes, its row
        -> how many files it held."""
        pk = pk_file(user_id, root_row["vaultId"], root_row["rootId"])
        removed_count = 0
        while True:
            key_list, cursor = self.db.query_key_page(pk, limit=500)
            if not key_list:
                break
            self.db.batch_delete(key_list)
            removed_count += len(key_list)
            if cursor is None:
                break
        self.bucket.delete_prefix(key_root_prefix(user_id, root_row["vaultId"], root_row["kind"], root_row["rootId"]))
        self.db.batch_delete([(root_row["pk"], root_row["sk"])])
        return removed_count

    def root_remove_run(self, run):
        """rootRemove: the rows of the files, their bytes, then the row of the root."""
        root_row = self.run_root_get(run)
        if root_row["kind"] == KIND_DOC_PAGE:
            # its versions: their objects lie below the doc page and go with root_purge
            self.db.batch_delete([(one["pk"], one["sk"]) for one in self.db.query(root_row["pk"], sk_version_prefix(root_row["vaultId"], root_row["rootId"]))])
        removed_count = self.root_purge(run.user_id, root_row)
        run.log(f"removed: {removed_count} file(s) and the {KIND_LABEL_DICT[root_row['kind']].lower()} itself", is_write=True)
        return {"rootId": root_row["rootId"], "removedCount": removed_count}

    # ============================================================ templates
    #
    # a template is a root frozen so that accounts make their own of it: a
    # workspace with the doc pages it mounts, or one doc page. its row is its
    # owner's; each version of it is one zip per root, below a prefix of its
    # own. who may make an instance of it is its audience, and a template
    # offered to other accounts has a pointer in the catalogue, the one
    # partition every account reads.
    #
    # an instance is nothing but roots: a workspace and its doc pages (or one
    # doc page) made in a vault of whoever asked. each says where it came from
    # ("from": the template, its version, when), and nothing follows that back:
    # a template is changed or removed, and what was made of it stays as it is.
    # how many instances an account holds is counted from its roots.

    def is_instance_main(self, row):
        """a root that is an instance of a template: the root an instantiation
        was asked for (the doc pages made with a workspace say its id)."""
        source = row.get("from") or {}
        return bool(source.get("templateId")) and source.get("instanceId") == row["rootId"]

    def from_answer(self, ctx, row):
        source = row.get("from")
        return dict(source, time=ctx.time_text(source.get("time"))) if source else None

    def use_answer(self, row):
        use = row.get("use") or {}
        return {
            "audience": use.get("audience") or AUDIENCE_OWNER,
            "memberList": list(use.get("memberList") or []), "roleList": list(use.get("roleList") or []),
            "instanceCountMax": int(use.get("instanceCountMax") or self.limit["templateInstanceCountMaxDefault"]),
        }

    def allowance_get(self, ctx, template_id):
        """what an account admin gave this account about a template, beside
        what the template offers: { isAllowed?, instanceCountMax? }. read from
        the profile of the account (its allowances: the user table of the
        identity provider), the one of this template before the one of every
        template. the doors without a session know none."""
        allowance = (ctx.user or {}).get("allowance")
        if not isinstance(allowance, dict):
            return {}
        for name in (f"{ALLOWANCE_TEMPLATE_PREFIX}{template_id}", ALLOWANCE_TEMPLATE_ANY):
            if isinstance(allowance.get(name), dict):
                return allowance[name]
        return {}

    def use_decide(self, ctx, row):
        """whether the account of a request may make an instance of a
        template, and how many it may hold -> { isAllowed, reason,
        instanceCountMax }.
          its owner                                   allowed
          an allowance of the account says no         notAllowed
          the audience holds the account, or an
          allowance of the account says yes           allowed
          else                                        notInAudience"""
        use = self.use_answer(row)
        allowance = self.allowance_get(ctx, row["templateId"])
        count_max = use["instanceCountMax"]
        if isinstance(allowance.get("instanceCountMax"), int) and not isinstance(allowance.get("instanceCountMax"), bool):
            count_max = max(0, allowance["instanceCountMax"])
        if row["pk"] == ctx.pk:
            return {"isAllowed": True, "reason": "", "instanceCountMax": count_max}
        if allowance.get("isAllowed") is False:
            return {"isAllowed": False, "reason": REASON_NOT_ALLOWED, "instanceCountMax": count_max}
        user = ctx.user or {}
        name_set = {text.lower() for text in (ctx.user_id, ctx.user_name, user.get("email"), user.get("username")) if text}
        is_held = use["audience"] == AUDIENCE_ACCOUNT or (
            use["audience"] == AUDIENCE_MEMBER
            and (bool(name_set & set(use["memberList"])) or bool(set(ctx.role_list) & set(use["roleList"])))
        )
        if is_held or (allowance.get("isAllowed") is True and use["audience"] != AUDIENCE_OWNER):
            return {"isAllowed": True, "reason": "", "instanceCountMax": count_max}
        return {"isAllowed": False, "reason": REASON_NOT_IN_AUDIENCE, "instanceCountMax": count_max}

    def instance_count(self, row, root_row_list):
        """how many instances of a template an account holds: its roots of
        the kind of the template that say they were made of it."""
        return len([
            one for one in root_row_list
            if one["kind"] == row["kind"] and (one.get("from") or {}).get("templateId") == row["templateId"] and self.is_instance_main(one)
        ])

    def version_answer(self, ctx, version):
        return dict(version, time=ctx.time_text(version.get("time")))

    def template_answer(self, ctx, row, root_row_list, decide=None):
        """a template as the account of the request sees it. its owner sees
        everything of it; another account what it needs to make an instance:
        no version but the head, no list of who else may."""
        is_own = row["pk"] == ctx.pk
        use = self.use_answer(row)
        decide = decide or self.use_decide(ctx, row)
        version_head = int(row.get("versionHead") or 0)
        version_list = [self.version_answer(ctx, one) for one in row.get("versionList") or [] if is_own or one["version"] == version_head]
        count = self.instance_count(row, root_row_list)
        return {
            "templateId": row["templateId"],
            "name": row.get("name") or "",
            "says": row.get("says") or "",
            "note": (row.get("note") or "") if is_own else "",
            "kind": row["kind"],
            "owner": {"userId": row["pk"][2:], "userName": row.get("ownerName") or ""},
            "isOwn": is_own,
            # the root it was frozen of last: a memory, its owner's alone
            "source": dict(row.get("source") or {}) if is_own else None,
            # 0: not frozen yet (its first freeze is at work, or failed)
            "version": version_head,
            "versionList": version_list,
            "actionIdActive": (row.get("actionIdActive") or "") if is_own else "",
            "access": {
                "use": use if is_own else dict(use, memberList=[], roleList=[]),
                "useHistory": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("useHistory") or []] if is_own else [],
            },
            # what the account that asks may do with it, and what it holds of it
            "usage": {
                "isAllowed": decide["isAllowed"], "reason": decide["reason"],
                "instanceCount": count, "instanceCountMax": decide["instanceCountMax"],
            },
            "timeCreated": ctx.time_text(row.get("timeCreated")),
            "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }

    def template_offered_row_list(self, ctx):
        """the templates of other accounts that are in the catalogue: their
        rows, read where they are kept."""
        key_list = [(pk_user(one["ownerId"]), sk_template(one["templateId"])) for one in self.db.query(PK_CATALOGUE, "") if one["ownerId"] != ctx.user_id]
        if not key_list:
            return []
        row_by_key = self.db.batch_get(key_list)
        return [row_by_key[key] for key in key_list if key in row_by_key]

    def template_answer_list(self, ctx, row_list=None):
        """the templates of the account, then those offered to it: one it may
        not use is not listed (nothing says it is there)."""
        row_list = row_list if row_list is not None else self.db.query(ctx.pk, "")
        root_row_list = [row for row in row_list if row["sk"].startswith(SK_ROOT)]
        answer_list = [self.template_answer(ctx, row, root_row_list) for row in row_list if row["sk"].startswith(SK_TEMPLATE)]
        for row in self.template_offered_row_list(ctx):
            decide = self.use_decide(ctx, row)
            if decide["isAllowed"] and int(row.get("versionHead") or 0) > 0:
                answer_list.append(self.template_answer(ctx, row, root_row_list, decide))
        return answer_list

    def template_row_get(self, ctx, args, is_own=False):
        """the row of a template the account may read: its own, or one of the
        catalogue that is offered to it. is_own: its own only (a write)."""
        template_id = self.id_arg(args, "templateId")
        row = self.db.get(ctx.pk, sk_template(template_id))
        if row is not None:
            return row
        if not is_own:
            pointer = self.db.get(PK_CATALOGUE, template_id)
            row = self.db.get(pk_user(pointer["ownerId"]), sk_template(template_id)) if pointer is not None else None
            if row is not None and self.use_decide(ctx, row)["isAllowed"] and int(row.get("versionHead") or 0) > 0:
                return row
        raise ApiError(-3, f"no template {template_id}")

    def template_list(self, ctx, args):
        return {"templateList": self.template_answer_list(ctx)}

    def template_get(self, ctx, args):
        row = self.template_row_get(ctx, args)
        root_row_list = self.db.query(ctx.pk, SK_ROOT)
        return {
            "template": self.template_answer(ctx, row, root_row_list),
            "instanceList": [one for one in self.instance_answer_list(ctx, root_row_list) if one["from"]["templateId"] == row["templateId"]],
        }

    def template_root_list(self, ctx, root_row):
        """the roots a template of root_row is made of, the main one first: a
        workspace and the doc pages it mounts, or one doc page. each
        (root row, alias)."""
        if root_row["kind"] != KIND_WORKSPACE:
            return [(root_row, "")]
        pair_list = [(root_row, "")]
        for mount in root_row.get("mountList") or []:
            page_row = self.db.get(pk_user(ctx.user_id), sk_root(root_row["vaultId"], mount["docPageId"]))
            if page_row is None:
                raise ActionRefusal(f"the doc page mounted as {mount['alias']} is gone")
            pair_list.append((page_row, mount["alias"]))
        return pair_list

    def template_check(self, ctx, args):
        """what a template of a root would hold, and what becomes of it in an
        instance: read from its files as they are now, before anything is frozen."""
        root_row = self.root_row_get(ctx, args)
        try:
            pair_list = self.template_root_list(ctx, root_row)
        except ActionRefusal as error:
            raise ApiError(-2, str(error), {"reason": REASON_CHANGED})
        root_list = []
        for index, (row, alias) in enumerate(pair_list):
            entry = self.template_root_entry(index, row, alias)
            entry["storage"] = vault_model.storage_read(row["kind"], self.reader_get(ctx, row))
            root_list.append(entry)
        check = vault_model.template_check_build(root_list)
        return {"check": dict(check, rootList=[{key: value for key, value in one.items() if key != "storage"} for one in root_list])}

    def template_root_entry(self, index, row, alias):
        return {
            "index": index, "key": "workspace" if row["kind"] == KIND_WORKSPACE else (alias or "page"),
            "kind": row["kind"], "name": row.get("name") or "", "alias": alias,
            "revision": int(row.get("revision") or 0), "fileCount": int(row.get("fileCount") or 0), "size": int(row.get("size") or 0),
            # the version of a doc page it was frozen at: 0 when it held what no version holds
            "docPageVersion": self.root_version_answer(row)["at"] if row["kind"] == KIND_DOC_PAGE else 0,
        }

    def template_create(self, ctx, args):
        """a template made of a root of the account: a workspace (with the
        doc pages it mounts) or a doc page. its row is made at once, and its
        first version frozen by an action. it is its owner's alone until its
        audience is set."""
        root_row = self.root_row_get(ctx, args)
        row_list = self.db.query(ctx.pk, SK_TEMPLATE)
        self.limit_check(len(row_list), "templateCountMax", "templates")
        template_id = self.id_make()
        row = {
            "pk": ctx.pk, "sk": sk_template(template_id), "templateId": template_id, "kind": root_row["kind"],
            "name": self.text_arg(args, "name", NAME_LENGTH_MAX) or name_next(root_row.get("name") or "Template", [one.get("name") for one in row_list]),
            "says": self.text_arg(args, "says", SAYS_LENGTH_MAX), "note": self.text_arg(args, "note", NOTE_LENGTH_MAX),
            "ownerName": ctx.user_name,
            "source": self.template_source_build(root_row),
            "versionHead": 0, "versionNext": 1, "versionList": [],
            "use": {"audience": AUDIENCE_OWNER, "memberList": [], "roleList": [], "instanceCountMax": int(self.limit["templateInstanceCountMaxDefault"])},
            "useHistory": [{"audience": AUDIENCE_OWNER, "time": ctx.time_ms, "actor": actor_build(ctx.user_id, ctx.client_instance_id)}],
            "actionIdActive": "", "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        self.db.transact([{"op": "put", "row": row, "cond": [("absent",)]}])
        try:
            action_row = self.template_freeze_start(ctx, row, root_row, self.text_arg(args, "versionNote", NOTE_LENGTH_MAX))
        except ApiError:
            self.db.batch_delete([(ctx.pk, row["sk"])])
            raise
        return {"template": self.template_answer(ctx, row, []), "action": self.action_answer(ctx, action_row)}

    def template_source_build(self, root_row):
        return {"vaultId": root_row["vaultId"], "rootId": root_row["rootId"], "kind": root_row["kind"], "name": root_row.get("name") or ""}

    def template_freeze_start(self, ctx, row, root_row, note):
        return self.action_make(
            ctx, ACTION_KIND_TEMPLATE_FREEZE, {"vaultId": root_row["vaultId"], "rootId": root_row["rootId"], "note": note},
            {"kind": TARGET_KIND_TEMPLATE, "id": row["templateId"]}, row.get("name") or "", hold_row=row, hold_label="template",
        )

    def template_version_create(self, ctx, args):
        """a new version of a template, frozen of a root: the one named, else
        the one it was frozen of last. the root is of the kind of the template."""
        row = self.template_row_get(ctx, args, is_own=True)
        source = row.get("source") or {}
        root_args = {"vaultId": args.get("vaultId") or source.get("vaultId"), "rootId": args.get("rootId") or source.get("rootId")}
        try:
            root_row = self.root_row_get(ctx, root_args, row["kind"])
        except ApiError as error:
            if error.code == -3 and not args.get("rootId"):
                raise ApiError(-3, "what this template was frozen of is gone: name the root to freeze (vaultId, rootId)")
            raise
        action_row = self.template_freeze_start(ctx, row, root_row, self.text_arg(args, "note", NOTE_LENGTH_MAX))
        return {"template": self.template_answer(ctx, row, self.db.query(ctx.pk, SK_ROOT)), "action": self.action_answer(ctx, action_row)}

    def template_meta_set(self, ctx, args):
        row = self.template_row_get(ctx, args, is_own=True)
        patch = self.meta_patch_read(ctx, args)
        if args.get("says") is not None:
            patch["says"] = self.text_arg(args, "says", SAYS_LENGTH_MAX)
        if ctx.user_name:
            # who offers it, as other accounts read it: the name the account has now
            patch["ownerName"] = ctx.user_name
        self.db.transact([{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": patch, "cond": [("exists",)]}])
        return {"template": self.template_get(ctx, args)["template"]}

    def template_access_set(self, ctx, args):
        """who may make an instance of a template, and how many one account
        may hold. an audience beyond its owner changes what other accounts
        find: it asks for the level "system" of the access rules, and puts the
        template into the catalogue (taken out again with the audience owner)."""
        row = self.template_row_get(ctx, args, is_own=True)
        use = args.get("use")
        if not isinstance(use, dict) or use.get("audience") not in AUDIENCE_LIST:
            raise ApiError(-1, f"use.audience is one of {', '.join(AUDIENCE_LIST)}")
        use_before = self.use_answer(row)
        use_next = {
            "audience": use["audience"],
            "memberList": self.text_list_arg(use.get("memberList"), "use.memberList", True) if use.get("memberList") is not None else use_before["memberList"],
            "roleList": self.text_list_arg(use.get("roleList"), "use.roleList", False) if use.get("roleList") is not None else use_before["roleList"],
            "instanceCountMax": self.int_arg(use, "instanceCountMax", use_before["instanceCountMax"], 0, int(self.limit["templateInstanceCountMax"])),
        }
        if len(use_next["memberList"]) + len(use_next["roleList"]) > int(self.limit["templateMemberCountMax"]):
            raise ApiError(-10, f"an audience lists at most {self.limit['templateMemberCountMax']} accounts and roles", {"limit": "templateMemberCountMax"})
        if use_next == use_before:
            return {"template": self.template_get(ctx, args)["template"]}
        if use_next["audience"] != AUDIENCE_OWNER:
            self.access_check(ctx, LEVEL_SYSTEM)
        patch = {"use": use_next, "timeUpdated": ctx.time_ms}
        if use_next["audience"] != use_before["audience"]:
            entry = {"audience": use_next["audience"], "time": ctx.time_ms, "actor": actor_build(ctx.user_id, ctx.client_instance_id)}
            patch["useHistory"] = (list(row.get("useHistory") or []) + [entry])[-USE_HISTORY_MAX:]
        write_list = [{"op": "update", "pk": ctx.pk, "sk": row["sk"], "set": patch, "cond": [("exists",)]}]
        if use_next["audience"] == AUDIENCE_OWNER:
            write_list.append({"op": "delete", "pk": PK_CATALOGUE, "sk": row["templateId"]})
        else:
            write_list.append({"op": "put", "row": {"pk": PK_CATALOGUE, "sk": row["templateId"], "templateId": row["templateId"], "ownerId": ctx.user_id}})
        try:
            self.db.transact(write_list)
        except DbConflict:
            raise ApiError(-3, f"no template {row['templateId']}")
        return {"template": self.template_get(ctx, args)["template"]}

    def text_list_arg(self, value, key, is_lower):
        if not isinstance(value, list) or any(not isinstance(one, str) or len(one) > MEMBER_LENGTH_MAX for one in value):
            raise ApiError(-1, f"{key} is a list of texts")
        text_list = [one.strip().lower() if is_lower else one.strip() for one in value]
        return list(dict.fromkeys(one for one in text_list if one))

    def template_delete(self, ctx, args):
        """a template removed with its versions, and taken out of the
        catalogue. what was made of it stays: an instance is tied to its
        template by nothing."""
        row = self.template_row_get(ctx, args, is_own=True)
        self.action_hold_free_check(ctx, row, "template")
        self.db.batch_delete([(PK_CATALOGUE, row["templateId"]), (ctx.pk, row["sk"])])
        self.bucket.delete_prefix(key_template_prefix(ctx.user_id, row["templateId"]))
        return {}

    # ---------------------------------------------------------------- instances

    def instance_answer_list(self, ctx, root_row_list):
        """the instances of the account: its roots that say they were made of
        a template, each with the doc pages made with it."""
        answer_list = []
        for row in root_row_list:
            if not self.is_instance_main(row):
                continue
            page_list = [
                {"docPageId": one["rootId"], "name": one.get("name") or "", "alias": (one.get("from") or {}).get("alias") or ""}
                for one in root_row_list
                if one["rootId"] != row["rootId"] and one["vaultId"] == row["vaultId"] and (one.get("from") or {}).get("instanceId") == row["rootId"]
            ]
            answer_list.append({
                "instanceId": row["rootId"], "vaultId": row["vaultId"], "kind": row["kind"], "rootId": row["rootId"],
                "name": row.get("name") or "", "status": row.get("status") or ROOT_STATUS_READY,
                "actionIdActive": row.get("actionIdActive") or "", "from": self.from_answer(ctx, row),
                "docPageList": page_list, "timeCreated": ctx.time_text(row.get("timeCreated")),
            })
        return answer_list

    def instance_list(self, ctx, args):
        template_id = self.id_arg(args, "templateId") if args.get("templateId") else ""
        instance_list = self.instance_answer_list(ctx, self.db.query(ctx.pk, SK_ROOT))
        return {"instanceList": [one for one in instance_list if not template_id or one["from"]["templateId"] == template_id]}

    def template_instantiate(self, ctx, args):
        """an instance of a template made in a vault of the account: a
        workspace with its doc pages, or a doc page. its main root is made at
        once, held by the action that fills it.
          -> the template: its own, or one offered to the account     else -3
          -> the account holds fewer instances of it than it may      else -10 instanceCountMax
          -> the vault has room for the roots                         else -10"""
        row = self.template_row_get(ctx, args)
        decide = self.use_decide(ctx, row)
        if not decide["isAllowed"]:
            raise ApiError(-8, "this template is not offered to the account", {"reason": decide["reason"]})
        version_head = int(row.get("versionHead") or 0)
        version = self.int_arg(args, "version", version_head, 1, 10 ** 9)
        entry = next((one for one in row.get("versionList") or [] if one["version"] == version), None)
        if entry is None or (version != version_head and row["pk"] != ctx.pk):
            raise ApiError(-2 if not version_head else -3, "the template has no version to make an instance of yet" if not version_head else f"the template has no version {version}", {"reason": REASON_NOT_FROZEN})
        vault_row = self.vault_row_get(ctx, args)
        vault_id = vault_row["vaultId"]
        root_row_list = self.db.query(ctx.pk, SK_ROOT)
        count = self.instance_count(row, root_row_list)
        if count >= decide["instanceCountMax"]:
            raise ApiError(
                -10, f"the account holds {count} instance(s) of this template, as many as it may ({decide['instanceCountMax']})",
                {"limit": "instanceCountMax", "instanceCount": count, "instanceCountMax": decide["instanceCountMax"]},
            )
        vault_root_list = [one for one in root_row_list if one["vaultId"] == vault_id]
        for kind, limit_key in ((KIND_WORKSPACE, "workspaceCountMax"), (KIND_DOC_PAGE, "docPageCountMax")):
            count_new = len([one for one in entry["rootList"] if one["kind"] == kind])
            count_now = len([one for one in vault_root_list if one["kind"] == kind])
            if count_new and count_now + count_new > int(self.limit[limit_key]):
                raise ApiError(-10, f"the vault has no room for {count_new} more {KIND_LABEL_DICT[kind].lower()}(s)", {"limit": limit_key})
        name = self.text_arg(args, "name", NAME_LENGTH_MAX) or name_next(
            row.get("name") or KIND_LABEL_DICT[row["kind"]], [one.get("name") for one in vault_root_list if one["kind"] == row["kind"]],
        )
        root_row = self.root_row_build(ctx, vault_id, row["kind"], name, self.text_arg(args, "note", NOTE_LENGTH_MAX))
        root_row["from"] = self.from_build(ctx, row, version, root_row["rootId"], entry["rootList"][0])
        self.db.transact([
            {"op": "put", "row": root_row, "cond": [("absent",)]},
            {"op": "update", "pk": ctx.pk, "sk": vault_row["sk"], "set": {"timeUpdated": ctx.time_ms}, "cond": [("exists",)]},
        ])
        try:
            action_row = self.action_make(
                ctx, ACTION_KIND_TEMPLATE_INSTANTIATE,
                {"templateId": row["templateId"], "ownerId": row["pk"][2:], "templateName": row.get("name") or "", "version": version},
                self.target_build(root_row), name, hold_row=root_row, hold_label=KIND_LABEL_DICT[row["kind"]].lower(),
            )
        except ApiError:
            self.db.batch_delete([(ctx.pk, root_row["sk"])])
            raise
        return {
            "instance": self.instance_answer_list(ctx, [root_row])[0],
            ("workspace" if row["kind"] == KIND_WORKSPACE else "docPage"): self.root_answer(ctx, root_row, {}),
            "action": self.action_answer(ctx, action_row),
        }

    def from_build(self, ctx, template_row, version, instance_id, root_entry):
        """what a root made of a template says of where it came from."""
        return {
            "templateId": template_row["templateId"], "templateName": template_row.get("name") or "",
            "ownerId": template_row["pk"][2:], "ownerName": template_row.get("ownerName") or "",
            "version": version, "instanceId": instance_id, "rootIndex": root_entry["index"], "alias": root_entry.get("alias") or "",
            "time": ctx.time_ms,
        }

    # ------------------------------------------------- the worker, of templates

    def run_template_get(self, run):
        row = self.db.get(pk_user(run.user_id), sk_template(run.target_id))
        if row is None or row.get("actionIdActive") != run.action_row["actionId"]:
            raise ActionRefusal("the template was removed, or taken by another action, meanwhile")
        return row

    def run_context(self, run):
        """the account of an action, for what a run writes as a request does."""
        actor = run.action_row.get("actor") or {}
        return Context(run.user_id, "", self.time_ms_get(), 0, actor.get("clientInstanceId") or "")

    def template_freeze_run(self, run):
        """templateFreeze: a version of a template made of a root.
          -> the root, and for a workspace the doc pages it mounts, each
             written into one zip of its files, at one revision (read again
             when it changed meanwhile)
          -> what the version holds read from those zips: where the items of
             each doc page are kept, what becomes of them in an instance
          -> the version kept, the head of the template; the oldest versions
             beyond those a template keeps, removed"""
        row = self.run_template_get(run)
        ctx = self.run_context(run)
        source_row = self.db.get(ctx.pk, sk_root(run.param["vaultId"], run.param["rootId"]))
        if source_row is None or source_row.get("status") != ROOT_STATUS_READY or source_row["kind"] != row["kind"]:
            raise ActionRefusal("the root to freeze is gone")
        version = int(row.get("versionNext") or 1)
        root_list = []
        for index, (root_row, alias) in enumerate(self.template_root_list(ctx, source_row)):
            path_zip = os.path.join(run.dir_work, f"root-{index}.zip")
            root_row = self.template_root_zip(ctx, root_row, path_zip)
            entry = self.template_root_entry(index, root_row, alias)
            entry["zipSize"] = os.path.getsize(path_zip)
            reader = vault_model.ZipReader(path_zip)
            try:
                entry["storage"] = vault_model.storage_read(root_row["kind"], reader)
            finally:
                reader.close()
            self.bucket.file_put(key_template_zip(run.user_id, row["templateId"], version, index), path_zip, CONTENT_TYPE_ZIP)
            os.remove(path_zip)
            root_list.append(entry)
            run.log(f"frozen: {KIND_LABEL_DICT[root_row['kind']].lower()} {entry['name']}" + (f" (mounted as {alias})" if alias else "") + f", {entry['fileCount']} file(s), {size_text(entry['size'])}, at revision {entry['revision']}")
        check = vault_model.template_check_build(root_list)
        entry_version = {
            "version": version, "note": run.param.get("note") or "", "time": self.time_ms_get(),
            "rootList": [{key: value for key, value in one.items() if key != "storage"} for one in root_list],
            "fileCount": sum(one["fileCount"] for one in root_list), "size": sum(one["size"] for one in root_list),
            "zipSize": sum(one["zipSize"] for one in root_list), "check": check,
        }
        version_list = list(row.get("versionList") or []) + [entry_version]
        keep_max = int(self.limit["templateVersionKeepMax"])
        gone_list, version_list = version_list[:-keep_max], version_list[-keep_max:]
        try:
            self.db.transact([{
                "op": "update", "pk": row["pk"], "sk": row["sk"],
                "set": {
                    "versionHead": version, "versionNext": version + 1, "versionList": version_list,
                    "source": self.template_source_build(source_row), "timeUpdated": entry_version["time"],
                },
                "cond": [("exists",), ("eq", "actionIdActive", run.action_row["actionId"])],
            }])
        except DbConflict:
            self.bucket.delete_prefix(key_template_version_prefix(run.user_id, row["templateId"], version))
            raise ActionRefusal("the template was removed meanwhile")
        for one in gone_list:
            self.bucket.delete_prefix(key_template_version_prefix(run.user_id, row["templateId"], one["version"]))
        for problem in check["problemList"]:
            run.log(f"to look at: {problem['message']}")
        run.log(f"version {version} is kept: {len(root_list)} root(s), {entry_version['fileCount']} file(s), {size_text(entry_version['size'])}; {check['copiedItemCount']} item(s) are copied into every instance, {check['ownSpaceCount']} storage point(s) get a space per instance")
        return {"templateId": row["templateId"], "version": version, "rootCount": len(root_list), "fileCount": entry_version["fileCount"], "size": entry_version["size"], "zipSize": entry_version["zipSize"]}

    def template_root_zip(self, ctx, root_row, path_zip):
        """one root written into a zip at one revision -> its row as it was
        then. a root that changed while it was read is read again."""
        for _attempt in range(FREEZE_TRY_MAX):
            row_before = self.db.get(ctx.pk, root_row["sk"])
            if row_before is None or row_before.get("status") != ROOT_STATUS_READY:
                raise ActionRefusal(f"the {KIND_LABEL_DICT[root_row['kind']].lower()} {root_row.get('name') or root_row['rootId']} is gone, or being removed")
            self.root_zip_write(ctx.user_id, row_before, self.file_row_list(ctx.user_id, row_before), path_zip)
            row_after = self.db.get(ctx.pk, root_row["sk"])
            if row_after is not None and int(row_after.get("revision") or 0) == int(row_before.get("revision") or 0):
                return row_before
        raise ActionRefusal(f"the {KIND_LABEL_DICT[root_row['kind']].lower()} {root_row.get('name') or root_row['rootId']} kept changing while it was read: freeze it when nobody writes it")

    def template_instantiate_run(self, run):
        """templateInstantiate: the roots of one version of a template made
        in the vault, as roots of the account.
          -> the main root is there already, held by this action; every other
             root of the version (the doc pages of a workspace) is made, held too
          -> each is filled from its zip. the file that declares its storage
             points is written with every remote point at a space of this
             instance: what the template kept at a point is its owner's, an
             instance starts empty at its own
          -> a workspace mounts its doc pages, under the aliases of the template
        an instance that cannot be made leaves nothing: what was made is removed."""
        root_row = self.run_root_get(run)
        ctx = self.run_context(run)
        param = run.param
        template_row = self.db.get(pk_user(param["ownerId"]), sk_template(param["templateId"]))
        entry = next((one for one in (template_row or {}).get("versionList") or [] if one["version"] == param["version"]), None)
        made_list = []
        try:
            if entry is None:
                raise ActionRefusal("the template, or this version of it, was removed meanwhile")
            instance_id = root_row["rootId"]
            page_name_list = [one.get("name") for one in self.db.query(ctx.pk, f"{SK_ROOT}{root_row['vaultId']}#") if one["kind"] == KIND_DOC_PAGE]
            storage_list, mount_list = [], []
            for root_entry in entry["rootList"]:
                if root_entry["index"] == 0:
                    target_row = root_row
                else:
                    name = name_next(root_entry["name"] or "Doc page", page_name_list)
                    page_name_list.append(name)
                    target_row = self.root_row_build(ctx, root_row["vaultId"], root_entry["kind"], name)
                    target_row.update({"from": self.from_build(ctx, template_row, param["version"], instance_id, root_entry), "actionIdActive": run.action_row["actionId"]})
                    self.db.transact([{"op": "put", "row": target_row, "cond": [("absent",)]}])
                    made_list.append(target_row)
                    mount_list.append({"alias": root_entry["alias"], "docPageId": target_row["rootId"]})
                path_zip = os.path.join(run.dir_work, f"root-{root_entry['index']}.zip")
                self.bucket.file_get(key_template_zip(param["ownerId"], param["templateId"], param["version"], root_entry["index"]), path_zip)
                data_by_path, space_list = self.instance_storage_build(path_zip, root_entry["kind"], instance_id)
                storage_list += [dict(one, rootId=target_row["rootId"]) for one in space_list]
                self.tree_fill(run, target_row, path_zip, IMPORT_MODE_REPLACE, is_top_folder_stripped=False, data_by_path=data_by_path)
                os.remove(path_zip)
            # the mounts, the doc pages free again, and what the instance was given, in one write
            source = dict(root_row["from"], storageList=storage_list)
            write_list = [{
                "op": "update", "pk": root_row["pk"], "sk": root_row["sk"],
                "set": dict({"from": source, "timeUpdated": self.time_ms_get()}, **({"mountList": mount_list} if root_row["kind"] == KIND_WORKSPACE else {})),
                "add": {"mountRevision": 1} if root_row["kind"] == KIND_WORKSPACE else {},
                "cond": [("exists",)],
            }]
            write_list += [{
                "op": "update", "pk": one["pk"], "sk": one["sk"], "set": {"actionIdActive": ""}, "add": {"mountCount": 1}, "cond": [("exists",)],
            } for one in made_list]
            self.db.transact(write_list)
        except Exception:
            for one in made_list + [root_row]:
                self.root_purge(run.user_id, one)
            raise
        for one in storage_list:
            run.log(f"the storage point {one['pointId']} is given the space {one['space']}: what this instance keeps there is its own")
        run.log(f"made of {param.get('templateName') or param['templateId']}, version {param['version']}: {len(entry['rootList'])} root(s)")
        return {
            "instanceId": instance_id, "rootId": instance_id, "kind": root_row["kind"], "templateId": param["templateId"], "version": param["version"],
            "docPageIdList": [one["rootId"] for one in made_list], "storageList": storage_list,
        }

    def instance_storage_build(self, path_zip, kind, instance_id):
        """what an instance writes in the place of what the template holds:
        the file of the storage points of a root, with every remote point at
        a space of this instance -> ({ path: bytes }, [{ path, pointId,
        typeId, space, spaceTemplate }])."""
        reader = vault_model.ZipReader(path_zip)
        try:
            point_list = [one for one in vault_model.storage_read(kind, reader)["pointList"] if one["place"] == vault_model.STORAGE_PLACE_REMOTE]
            data_by_path, space_list = {}, []
            for path in sorted({one["path"] for one in point_list}):
                space_by_id = {one["id"]: vault_model.storage_space_build(one["space"], instance_id) for one in point_list if one["path"] == path}
                data = vault_model.storage_space_set(reader.read(path), space_by_id)
                if data is not None:
                    data_by_path[path] = data
                space_list += [
                    {"path": path, "pointId": one["id"], "typeId": one["type"], "space": space_by_id[one["id"]], "spaceTemplate": one["space"]}
                    for one in point_list if one["path"] == path
                ]
            return data_by_path, space_list
        finally:
            reader.close()

    # ========================================================== maintenance
    #
    # the routes of the maintenance door only (SCOPE_MAINTAIN): what whoever
    # runs the backend asks, beside every route above asked as an account.

    def maintain_account_list(self, ctx, args):
        """every account that holds something at the service, with how much."""
        count_by_user = {}
        for pk, sk in self.db.key_scan():
            if not pk.startswith("u#"):
                continue
            count = count_by_user.setdefault(pk[2:], {"vaultCount": 0, "rootCount": 0, "snapshotCount": 0})
            for prefix, key in ((SK_VAULT, "vaultCount"), (SK_ROOT, "rootCount"), (SK_SNAPSHOT, "snapshotCount")):
                if sk.startswith(prefix):
                    count[key] += 1
        return {"accountList": [dict(count_by_user[user_id], userId=user_id) for user_id in sorted(count_by_user)]}

    def maintain_account_remove(self, ctx, args):
        """everything the service holds of one account, removed: its vaults
        (the default one too), their roots with their files, its snapshots,
        its uploads, its actions. for an account that is gone: a page removes
        what it holds piece by piece, and never its default vault."""
        self.maintain_account_check(ctx)
        row_list = self.db.query(ctx.pk, "")
        key_list = [(row["pk"], row["sk"]) for row in row_list]
        for row in row_list:
            if row["sk"].startswith(SK_ROOT):
                key_list += [(one["pk"], one["sk"]) for one in self.file_row_list(ctx.user_id, row)]
        key_list += [(row["pk"], row["sk"]) for row in self.db.query(pk_action(ctx.user_id), "")]
        # its templates leave the catalogue with it; what others made of them stays theirs
        key_list += [(PK_CATALOGUE, row["templateId"]) for row in row_list if row["sk"].startswith(SK_TEMPLATE)]
        for bucket in (self.bucket, self.bucket_transfer):
            bucket.delete_prefix(f"{ctx.user_id}/")
        self.db.batch_delete(key_list)
        return {"removedRowCount": len(key_list)}

    def root_check(self, ctx, root_row):
        """the rows of the files of a root against the objects of its prefix."""
        row_list = self.file_row_list(ctx.user_id, root_row)
        prefix = key_file_prefix(ctx.user_id, root_row["vaultId"], root_row["kind"], root_row["rootId"])
        size_by_key = dict(self.bucket.key_size_list(prefix))
        key_named_set = {f"{prefix}{row['dataId']}" for row in row_list}
        orphan_list = [key for key in size_by_key if key not in key_named_set]
        size = sum(int(row.get("size") or 0) for row in row_list)
        return {
            "rootId": root_row["rootId"], "kind": root_row["kind"], "revision": int(root_row.get("revision") or 0),
            "fileCount": len(row_list), "size": size,
            "counter": {"fileCount": int(root_row.get("fileCount") or 0), "size": int(root_row.get("size") or 0)},
            "isCounterRight": int(root_row.get("fileCount") or 0) == len(row_list) and int(root_row.get("size") or 0) == size,
            "objectCount": len(size_by_key), "orphanCount": len(orphan_list), "orphanSize": sum(size_by_key[key] for key in orphan_list),
            "missingList": [row["path"] for row in row_list if f"{prefix}{row['dataId']}" not in size_by_key],
            "orphanKeyList": orphan_list,
        }

    def maintain_account_check(self, ctx):
        if not ctx.user_id:
            raise ApiError(-1, "this route is about one account: name its user id")

    def maintain_root_check(self, ctx, args):
        """whether a root is whole: every row has its bytes, no bytes without
        a row (what a write that died halfway leaves), the counters right."""
        self.maintain_account_check(ctx)
        check = self.root_check(ctx, self.root_row_get(ctx, args, is_ready=False))
        check.pop("orphanKeyList")
        return {"check": check}

    def maintain_root_repair(self, ctx, args):
        """the bytes no row names removed, the counters set to what the rows
        say. a row without its bytes is told, not repaired: its content is gone."""
        self.maintain_account_check(ctx)
        root_row = self.root_fresh_get(ctx, self.root_row_get(ctx, args))
        check = self.root_check(ctx, root_row)
        self.bucket.delete(check.pop("orphanKeyList"))
        try:
            self.db.transact([{
                "op": "update", "pk": root_row["pk"], "sk": root_row["sk"],
                "set": {"fileCount": check["fileCount"], "size": check["size"], "timeUpdated": ctx.time_ms},
                "cond": [("exists",), ("eq", "revision", check["revision"]), ("eq", "actionIdActive", "")],
            }])
        except DbConflict:
            raise ApiError(-2, "the root was changed meanwhile: check it again", {"reason": REASON_CHANGED})
        return {"check": dict(check, isCounterRight=True, counter={"fileCount": check["fileCount"], "size": check["size"]}), "removedCount": check["orphanCount"]}
