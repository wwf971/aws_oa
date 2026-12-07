# the backend service subsystem of react-doc's remote backend
# (@react-doc/backend_remote/service/doc/README.md): the subsystem that keeps
# the backend services a doc page relies on. it runs no service itself. it
# keeps WHO OFFERS which service (templates, registered by providers), WHICH
# ACCOUNT HOLDS which instance, and it CARRIES every call from a page to the
# provider that answers it. every route here is a route of the contract
# (@react-doc/backend_remote/service/doc/remote-service-contract.md).
#
# what every service of the remote backend does the same way (a request found
# its route and its account, who is served, the doors, the actions, the one
# shape of an answer) is the frame this class stands on:
# /aws_utils/remote_service_util.py (RemoteService). here: templates,
# instances, infra names, calls.
#
# it knows no boto3. it is handed its table (db), and a gate to the providers
# (service_gate.ProviderGate: invoke(binding, event) -> answer), so the same
# class runs in a lambda and on a desk (../service_store_local.py).
#
# START READING HERE:
#
#   api_call()          POST /api/call: one call of a page (or, at the door between
#                       subsystems, of an instance) carried to the provider
#     -> the target     { serviceId } | { templateId } | { templateName } | { infra }: one instance
#                       of the account (target_resolve)
#     -> call_run()     the instance is ready, the api is declared and answered to this caller,
#                       the parameters read against the declaration; then the provider is asked
#                       as that instance, and its answer is the answer
#   instance_create()   an instance made of a template: who may (use_decide), how many, its
#                       name and config, what it requires provided or provisioned, the provider
#                       asked onCreate and onStart, then the rows written
#   maintain_template_register()
#                       a template registered: the provider asked what it exposes, a new
#                       version when its declaration changed
#
# rows of the one table (PK pk + SK sk; @react-doc/backend_remote/aws/remote-service-aws.md):
#
#   r#template   {templateId}             a template: its declaration as json, its use, its provider
#   r#name       {name}                   a name is one template's
#   u#{userId}   instance#{serviceId}     an instance of the account
#   u#{userId}   route#{infraName}        the explicit route of an infra name
#   u#{userId}   single#{templateId}      a template of mode single has one instance of the account
#   p#instance   {serviceId}              which account holds the instance (the route answered to anybody)
#   a#{userId}   {actionId}               an action: the job of an async api (the frame)

import hashlib
import json
import re

from access_rule_util import LEVEL_SYSTEM
from remote_service_util import (
    ACTION_STATUS_DONE,
    ACTION_STATUS_FAILED,
    ACTION_STATUS_QUEUED,
    DOOR_MAINTAIN,
    DOOR_PAGE,
    DOOR_PEER,
    ID_REGEX,
    NOTE_LENGTH_MAX,
    ActionRefusal,
    ApiError,
    Context,
    RemoteService,
    cache_put,
    name_next,
    pk_action,
    pk_user,
    sk_action,
)
from service_define import (
    API_EXECUTION_LIST,
    CALLER_KIND_LIST,
    CONFIG_TYPE_LIST,
    INSTANCE_MODE_LIST,
    ServiceDefineError,
    ServiceError,
    api_param_dict_build,
    dependency_list_normalize,
    openrpc_document_build,
    value_type_is,
)
from storage_db import DbConflict

SERVICE_NAME = "react-doc-service"
CONTRACT_VERSION = 1

PK_TEMPLATE = "r#template"
PK_TEMPLATE_NAME = "r#name"
PK_POINTER = "p#instance"
SK_INSTANCE = "instance#"
SK_ROUTE = "route#"
SK_SINGLE = "single#"

KIND_APP = "app"
KIND_INFRA = "infra"
KIND_LIST = [KIND_APP, KIND_INFRA]

AUDIENCE_NONE = "none"
AUDIENCE_ACCOUNT = "account"
AUDIENCE_MEMBER = "member"
AUDIENCE_LIST = [AUDIENCE_NONE, AUDIENCE_ACCOUNT, AUDIENCE_MEMBER]

PROVISION_MANUAL = "manual"
PROVISION_AUTO = "auto"
PROVISION_LIST = [PROVISION_MANUAL, PROVISION_AUTO]

MODE_SINGLE = "single"

STATUS_READY = "ready"
STATUS_DISABLED = "disabled"
STATUS_ERROR = "error"

INFRA_AVAILABLE = "available"
INFRA_UNAVAILABLE = "unavailable"
INFRA_NOT_PROVIDED = "notProvided"

HEALTH_HEALTHY = "healthy"
HEALTH_DEGRADED = "degraded"
HEALTH_UNHEALTHY = "unhealthy"
HEALTH_RANK = {HEALTH_HEALTHY: 0, HEALTH_DEGRADED: 1, HEALTH_UNHEALTHY: 2}

CALLER_PAGE = "page"
CALLER_SERVICE = "service"
# the caller kinds of the service layer (service_define.py of react-doc): "kernel" is how a script
# names the runtime that hosts it, which here is this subsystem (a hook, a health it asks)
CALLER_KERNEL = "kernel"
CALLER_PUBLIC = "public"
DOOR_PUBLIC = "public"

HOOK_CREATE = "onCreate"
HOOK_START = "onStart"
HOOK_STOP = "onStop"
HOOK_DESTROY = "onDestroy"

OP_EXPOSE = "expose"
OP_HOOK = "hook"
OP_API = "api"
OP_HEALTH = "health"
EVENT_KIND_SERVICE = "service"

ACTION_KIND_API_CALL = "apiCall"

# the allowances of an account that are about services (the user table of the
# identity provider; /_0_auth_cognito/auth_cognito_impl.md#allowances):
# "service/{templateName}" before "service/*", each { isAllowed?, instanceCountMax? }
ALLOWANCE_SERVICE_PREFIX = "service/"
ALLOWANCE_SERVICE_ANY = "service/*"

REASON_AUDIENCE = "audience"
REASON_CALLER_NOT_ALLOWED = "callerNotAllowed"
REASON_DEPENDENCY_NOT_DECLARED = "dependencyNotDeclared"
REASON_TEMPLATE_GONE = "templateGone"
REASON_INFRA_UNAVAILABLE = "infraUnavailable"
REASON_PROVIDER_UNREACHABLE = "providerUnreachable"

# the http status of a code (the frame knows the codes every service has; -4 and -6 are the subsystem's)
HTTP_STATUS_BY_CODE = {-1: 400, -2: 409, -3: 404, -4: 409, -6: 504, -7: 401, -8: 403, -10: 413}

# lower case letters, digits, - and _, as on a desk: the middle of a component id there
TEMPLATE_NAME_REGEX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
INFRA_NAME_REGEX = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
API_NAME_REGEX = re.compile(r"^[a-z][a-zA-Z0-9]{0,63}$")
INSTANCE_NAME_LENGTH_MAX = 80
MEMBER_LENGTH_MAX = 200
VERSION_KEEP_MAX = 50
NOTE_VERSION_LENGTH_MAX = 400
EXPOSE_CACHE_COUNT_MAX = 50
TARGET_KEY_LIST = ["serviceId", "templateId", "versionId", "templateName", "infra"]
TARGET_NAMING_KEY_LIST = ["serviceId", "templateId", "templateName", "infra"]


def refusal(code, message, data=None):
    return ApiError(code, message, data, HTTP_STATUS_BY_CODE.get(code, 400))


def sk_instance(service_id):
    return f"{SK_INSTANCE}{service_id}"


def sk_route(name):
    return f"{SK_ROUTE}{name}"


def sk_single(template_id):
    return f"{SK_SINGLE}{template_id}"


def zone_text(zone_min):
    """a zone in minutes as an event names it: "+09"."""
    hour = int(abs(zone_min) // 60)
    return f"{'-' if zone_min < 0 else '+'}{hour:02d}"


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Lookup:
    """what one request reads of the table, each thing once and only when
    asked for: the templates, and the instances and routes of one account. a
    call of an instance by its id reads two rows; a listing reads the rest."""

    def __init__(self, subsystem, user_id):
        self.subsystem = subsystem
        self.db = subsystem.db
        self.user_id = user_id
        self.pk = pk_user(user_id)
        self.template_by_id = {}
        self.is_template_all = False
        self.instance_by_id = {}
        self.route_by_name = {}
        self.is_account = False

    # ------------------------------------------------------------ templates

    def template_get(self, template_id):
        if template_id not in self.template_by_id and not self.is_template_all:
            self.template_by_id[template_id] = self.db.get(PK_TEMPLATE, template_id)
        return self.template_by_id.get(template_id)

    def template_list(self):
        """every template, the oldest first."""
        if not self.is_template_all:
            self.template_by_id = {row["templateId"]: row for row in self.db.query(PK_TEMPLATE, "")}
            self.is_template_all = True
        return sorted((row for row in self.template_by_id.values() if row is not None), key=lambda row: (row.get("timeCreated") or 0, row["templateId"]))

    def template_of_name(self, name):
        if self.is_template_all:
            return next((row for row in self.template_list() if row["name"] == name), None)
        pointer = self.db.get(PK_TEMPLATE_NAME, name)
        return self.template_get(pointer["templateId"]) if pointer else None

    def expose_get(self, template_row):
        return self.subsystem.expose_parse(template_row)

    # ---------------------------------------------------------- the account

    def account_load(self):
        if self.is_account:
            return
        self.instance_by_id = {}
        for row in self.db.query(self.pk, ""):
            if row["sk"].startswith(SK_INSTANCE):
                self.instance_by_id[row["serviceId"]] = row
            elif row["sk"].startswith(SK_ROUTE):
                self.route_by_name[row["name"]] = row
        self.is_account = True

    @property
    def instance_list(self):
        """the instances of the account, the oldest first."""
        self.account_load()
        return sorted((row for row in self.instance_by_id.values() if row is not None), key=lambda row: (row.get("timeCreated") or 0, row["serviceId"]))

    def instance_get(self, service_id):
        if service_id not in self.instance_by_id and not self.is_account:
            self.instance_by_id[service_id] = self.db.get(self.pk, sk_instance(service_id))
        return self.instance_by_id.get(service_id)

    def instance_add(self, row):
        self.instance_by_id[row["serviceId"]] = row

    def instance_drop(self, service_id):
        self.instance_by_id[service_id] = None

    def instance_list_of_template(self, template_id):
        return [row for row in self.instance_list if (row.get("template") or {}).get("templateId") == template_id]


class ServiceSubsystem(RemoteService):
    SERVICE_NAME = SERVICE_NAME
    SERVICE_KEY = "service"
    CONTRACT_VERSION = CONTRACT_VERSION
    WORK_DIR_PREFIX = "service-"
    ROUTE_DICT = {
        ("GET", "/status"): ("status_get", "public"),
        ("GET", "/registry"): ("registry_get", "account"),
        ("GET", "/overview"): ("overview_get", "account"),
        ("GET", "/account"): ("account_get", "account"),
        ("GET", "/template/list"): ("template_list", "account"),
        ("GET", "/template/get"): ("template_get", "account"),
        ("GET", "/template/openrpc"): ("template_openrpc", "account"),
        ("POST", "/template/use/set"): ("template_use_set", "account"),
        ("GET", "/instance/list"): ("instance_list", "account"),
        ("GET", "/instance/get"): ("instance_get", "account"),
        ("GET", "/instance/openrpc"): ("instance_openrpc", "account"),
        ("GET", "/instance/resolve"): ("instance_resolve", "account"),
        ("POST", "/instance/create"): ("instance_create", "account"),
        ("POST", "/instance/update"): ("instance_update", "account"),
        ("POST", "/instance/enable"): ("instance_enable", "account"),
        ("POST", "/instance/delete"): ("instance_delete", "account"),
        ("GET", "/infra/list"): ("infra_list", "account"),
        ("POST", "/infra/route"): ("infra_route", "account"),
        ("POST", "/api/call"): ("api_call", "account"),
        ("GET", "/job/get"): ("job_get", "account"),
        ("GET", "/action/list"): ("action_list", "account"),
        ("GET", "/action/get"): ("action_get", "account"),
        ("POST", "/action/clear"): ("action_clear", "account"),
        # answered to anybody: an api that says so
        ("POST", "/public/api/call"): ("public_api_call", "public"),
        # the maintenance door only: what whoever runs the backend does
        ("POST", "/maintain/template/register"): ("maintain_template_register", "maintain"),
        ("POST", "/maintain/template/use/set"): ("template_use_set", "maintain"),
        ("POST", "/maintain/template/remove"): ("maintain_template_remove", "maintain"),
        ("GET", "/maintain/template/list"): ("maintain_template_list", "maintain"),
        ("GET", "/maintain/template/get"): ("maintain_template_get", "maintain"),
        ("GET", "/maintain/instance/list"): ("maintain_instance_list", "maintain"),
        ("POST", "/maintain/account/remove"): ("maintain_account_remove", "maintain"),
    }
    ACTION_RUN_DICT = {ACTION_KIND_API_CALL: "action_api_call"}

    def __init__(self, db, config, role_list_get, user_get, id_make, runner, provider_gate, work_dir_make=None, time_ms_get=None, shared_config=None):
        super().__init__(db, config, role_list_get, user_get, id_make, runner, work_dir_make, time_ms_get, shared_config)
        self.provider_gate = provider_gate
        # the declarations parsed in this execution environment, by template and version
        self.expose_cache = {}

    def lookup(self, user_id):
        return Lookup(self, user_id)

    # ================================================================= calls

    def api_call(self, ctx, args):
        """POST /api/call { target, api, params }: one call carried to the
        provider. the short form { serviceId, api, params } names its target
        by the id alone."""
        target = self.target_read(args.get("target") if args.get("target") is not None else {"serviceId": args.get("serviceId")})
        api_name = self.api_name_arg(args)
        caller = self.caller_build(ctx, args)
        lookup = self.lookup(ctx.user_id)
        self.caller_check(lookup, caller, target)
        row = self.target_resolve(lookup, target, caller["serviceId"])
        return self.call_run(ctx, lookup, row, target, api_name, args.get("params"), caller)

    def public_api_call(self, args):
        """POST /public/api/call { serviceId, api, params }: an api that says
        it is answered to anybody, asked without an account. the subsystem only
        finds the instance; the api decides whom it answers."""
        service_id = self.id_arg(args, "serviceId")
        api_name = self.api_name_arg(args)
        pointer = self.db.get(PK_POINTER, service_id)
        lookup = self.lookup(pointer["userId"]) if pointer else None
        row = lookup.instance_get(service_id) if lookup else None
        if row is None:
            raise refusal(-3, f"no instance {service_id}")
        ctx = Context(pointer["userId"], row.get("ownerName") or "", self.time_ms_get(), self.zone_read(args), door=DOOR_PUBLIC)
        caller = {"kind": CALLER_PUBLIC, "user": None, "serviceId": "", "clientInstanceId": "", "chain": []}
        return self.call_run(ctx, lookup, row, {"serviceId": service_id}, api_name, args.get("params"), caller)

    def call_run(self, ctx, lookup, row, target, api_name, params, caller):
        """one call of an instance, whoever makes it: what stands between a
        request and the provider. returns what the api answered, or raises
        its refusal unchanged."""
        template_row = self.call_ready_check(lookup, row, target)
        expose = lookup.expose_get(template_row)
        api_define = self.api_define_get(expose, api_name, caller["kind"])
        if row["serviceId"] in caller["chain"]:
            raise refusal(-1, f"the call would come back to the instance {row['name']}, which waits for it")
        param_dict = self.param_check(api_define, params)
        if api_define["execution"] == "async":
            return {"job": self.job_make(ctx, row, api_define, param_dict, caller)}
        event = self.api_event_build(ctx, row, api_name, param_dict, caller)
        return self.answer_pass(self.provider_ask(template_row, event))

    def target_read(self, value):
        """a target as a request names it, checked: one of serviceId,
        templateId (with versionId), templateName, infra."""
        if not isinstance(value, dict):
            raise refusal(-1, "a target is { serviceId }, { templateId, versionId? }, { templateName } or { infra: name }")
        target = {key: value[key] for key in TARGET_KEY_LIST if value.get(key) not in (None, "")}
        if any(not isinstance(one, str) or len(one) > MEMBER_LENGTH_MAX for one in target.values()):
            raise refusal(-1, "the ids and names of a target are texts")
        naming_list = [key for key in TARGET_NAMING_KEY_LIST if key in target]
        if len(naming_list) != 1:
            raise refusal(-1, "a target names one of serviceId, templateId, templateName or infra")
        if "versionId" in target and naming_list[0] != "templateId":
            raise refusal(-1, "versionId goes with templateId")
        return target

    def target_resolve(self, lookup, target, caller_service_id=""):
        """the instance of the account a target names (the contract: a target)."""
        if "serviceId" in target:
            row = lookup.instance_get(target["serviceId"]) if ID_REGEX.match(target["serviceId"]) else None
            if row is None:
                raise refusal(-3, f"no instance {target['serviceId']}")
            return row
        if "infra" in target:
            row, _is_explicit = self.infra_current_get(lookup, target["infra"])
            if row is None:
                raise refusal(-4, f"the infra service {target['infra']} is unavailable: no instance of the account provides it", {"reason": REASON_INFRA_UNAVAILABLE, "infra": target["infra"]})
            return row
        if "templateId" in target:
            row_list = lookup.instance_list_of_template(target["templateId"])
        else:
            # by its name: the template of that name now, and what recorded the name of one that is gone
            template_row = lookup.template_of_name(target["templateName"])
            row_list = [
                row for row in lookup.instance_list
                if (template_row is not None and row["template"]["templateId"] == template_row["templateId"])
                or (template_row is None and row["template"].get("name") == target["templateName"])
            ]
        if "versionId" in target:
            row_list = [row for row in row_list if row["template"].get("versionId") == target["versionId"]]
        # asking for "an instance of the template" is asking for another one than the caller
        row_list = [row for row in row_list if row["serviceId"] != caller_service_id]
        if not row_list:
            raise refusal(-3, f"the account holds no instance of the template {target.get('templateName') or target.get('templateId')}")
        # a ready one first, then the oldest: the same instance answers while nothing changes
        return sorted(row_list, key=lambda row: (0 if self.instance_is_ready(lookup, row) else 1, row.get("timeCreated") or 0, row["serviceId"]))[0]

    def call_ready_check(self, lookup, row, target):
        """the instance takes calls: enabled, not in error, its template
        still registered, and what it must have (a required dependency whose
        policy is reject) available. returns the row of its template."""
        is_infra = "infra" in target
        status = self.instance_status_get(row)
        template_row = lookup.template_get(row["template"]["templateId"])
        if status != STATUS_READY or template_row is None:
            reason = REASON_INFRA_UNAVAILABLE if is_infra else (REASON_TEMPLATE_GONE if status == STATUS_READY else status)
            says = "its template is no longer registered" if status == STATUS_READY else f"it is {status}" + (f": {row['message']}" if row.get("message") else "")
            what = f"the infra service {target['infra']} is unavailable: {row['name']}" if is_infra else f"the instance {row['name']} takes no call"
            raise refusal(-4, f"{what}: {says}", {"reason": reason})
        for one in row.get("dependencyList") or []:
            if not (one["isRequired"] and one["onUnavailable"] == "reject"):
                continue
            current, _is_explicit = self.infra_current_get(lookup, one["name"])
            if current is None or not self.instance_is_ready(lookup, current):
                raise refusal(-4, f"the instance {row['name']} takes no call while the infra service {one['name']} is unavailable", {"reason": REASON_INFRA_UNAVAILABLE, "infra": one["name"]})
        return template_row

    def api_define_get(self, expose, api_name, caller_kind):
        """the declaration of an api, when it is answered to this kind of
        caller. to a caller without an account an api that is not answered to
        anybody and one that is none are one answer."""
        api_define = next((one for one in expose["apiList"] if one["name"] == api_name), None)
        if api_define is None and caller_kind != CALLER_PUBLIC:
            raise refusal(-3, f"the service has no api {api_name}")
        if api_define is None or caller_kind not in api_define["callerKindList"] or (caller_kind == CALLER_PUBLIC and api_define["execution"] != "sync"):
            whom = {CALLER_PAGE: "a page", CALLER_SERVICE: "another service", CALLER_PUBLIC: "a caller without an account", CALLER_KERNEL: "the subsystem"}[caller_kind]
            raise refusal(-8, f"{api_name} is not answered to {whom}", {"reason": REASON_CALLER_NOT_ALLOWED})
        return api_define

    def param_check(self, api_define, params):
        """the parameters of a call read against the declaration of the api,
        as the backend of a desk reads them (service_define)."""
        if params is not None and len(json_text(params)) > int(self.limit["paramSizeMax"]):
            raise refusal(-10, "the parameters are larger than a call takes", {"limit": "paramSizeMax"})
        try:
            return api_param_dict_build(api_define, params)
        except ServiceError as error:
            raise refusal(-1, error.message)

    def answer_pass(self, answer):
        """the answer of a provider as the answer of the route: its data, or
        its refusal unchanged."""
        if answer["code"] == 0:
            return answer.get("data")
        raise refusal(answer["code"], str(answer.get("message") or ""), answer.get("data"))

    # ---------------------------------------------------------- the caller

    def caller_build(self, ctx, args=None):
        """who makes a call, as a provider reads it. set here, never by a
        request: the account signed in (a page; a script at the maintenance
        door acts as the page of the account), or, at the door between
        subsystems, the instance a provider says it is (who reaches that door
        is the platform's to say)."""
        given = (args or {}).get("caller")
        if ctx.door != DOOR_PEER:
            if given is not None:
                raise refusal(-1, "who calls is set by the subsystem: a request names no caller")
            return {
                "kind": CALLER_PAGE, "user": {"userId": ctx.user_id, "userName": ctx.user_name, "roleList": list(ctx.role_list)},
                "serviceId": "", "clientInstanceId": ctx.client_instance_id, "chain": [],
            }
        if not isinstance(given, dict) or not isinstance(given.get("serviceId"), str) or not ID_REGEX.match(given["serviceId"]):
            raise refusal(-1, "a service says which instance calls: caller { serviceId, chain }")
        chain = given.get("chain") or []
        if not isinstance(chain, list) or any(not isinstance(one, str) for one in chain):
            raise refusal(-1, "caller.chain is a list of instance ids")
        user = given.get("user") if isinstance(given.get("user"), dict) else None
        return {
            "kind": CALLER_SERVICE,
            # the account the chain began with, as the first call carried it
            "user": {"userId": str(user.get("userId") or ""), "userName": str(user.get("userName") or ""), "roleList": [str(one) for one in user.get("roleList") or []]} if user else None,
            "serviceId": given["serviceId"], "clientInstanceId": "", "chain": [str(one) for one in chain],
        }

    def caller_check(self, lookup, caller, target):
        """an instance that calls is one of the account, and names an infra
        service only when its dependency list holds the name."""
        if caller["kind"] != CALLER_SERVICE:
            return
        row = lookup.instance_get(caller["serviceId"])
        if row is None:
            raise refusal(-8, "the instance that calls is none of this account", {"reason": REASON_CALLER_NOT_ALLOWED})
        if "infra" in target and target["infra"] not in [one["name"] for one in row.get("dependencyList") or []]:
            raise refusal(-8, f"the instance {row['name']} does not say that it uses the infra service {target['infra']} (its dependency list)", {"reason": REASON_DEPENDENCY_NOT_DECLARED})

    def write_door_check(self, ctx):
        """a provider reads and calls at the door between subsystems: it
        makes, changes and removes no instance."""
        if ctx.door == DOOR_PEER:
            raise refusal(-8, "a service makes, changes and removes no instance: a person does", {"reason": REASON_CALLER_NOT_ALLOWED})

    # -------------------------------------------------------- the provider

    def provider_ask(self, template_row, event, is_job=False):
        """one event of the provider contract sent to the provider of a
        template -> its answer { code, message, data }."""
        return self.provider_gate.invoke(template_row.get("provider"), dict(event, kind=EVENT_KIND_SERVICE), is_job)

    def instance_event_build(self, row):
        """an instance as an event carries it (the contract: instance)."""
        return {
            "serviceId": row["serviceId"], "name": row["name"], "kind": row["kind"], "config": json.loads(row["configText"]),
            "isEnabled": bool(row.get("isEnabled", True)), "template": dict(row["template"]),
            "owner": {"userId": row["pk"][len("u#"):], "userName": row.get("ownerName") or ""},
            "dependencyList": [dict(one) for one in row.get("dependencyList") or []], "timeCreated": int(row.get("timeCreated") or 0),
        }

    def api_event_build(self, ctx, row, api_name, param_dict, caller, job_id=""):
        event = {"op": OP_API, "api": api_name, "params": param_dict, "instance": self.instance_event_build(row), "caller": caller, "timeZone": zone_text(ctx.zone_min)}
        if job_id:
            event["jobId"] = job_id
        return event

    def hook_ask(self, ctx, lookup, template_row, row, hook):
        """a hook of an instance asked of its provider, when its script has
        it. a refusal is raised unchanged: it ends what the subsystem was doing."""
        if hook not in (lookup.expose_get(template_row).get("hookList") or []):
            return
        answer = self.provider_ask(template_row, {
            "op": OP_HOOK, "hook": hook, "instance": self.instance_event_build(row), "caller": self.caller_build(ctx), "timeZone": zone_text(ctx.zone_min),
        })
        if answer["code"] != 0:
            raise refusal(answer["code"], str(answer.get("message") or ""), answer.get("data"))

    # ================================================================== jobs
    #
    # an api declared async is a job: an action of the frame, carried out by
    # the worker, which asks the provider and keeps its answer. the job is
    # done when the provider answered, whatever it answered.

    def job_make(self, ctx, row, api_define, param_dict, caller):
        action_row = self.action_make(
            ctx, ACTION_KIND_API_CALL,
            # the parameters and the caller as one json text: a table keeps no fraction as it is
            {"serviceId": row["serviceId"], "api": api_define["name"], "callText": json_text({"params": param_dict, "caller": caller, "timeZone": zone_text(ctx.zone_min)})},
            {"kind": "instance", "id": row["serviceId"], "name": row["name"]},
            f"{api_define['name']} of {row['name']}",
        )
        return self.job_answer(ctx, action_row)

    def action_api_call(self, run):
        """the worker: one job. the provider is asked with the long wait of
        the worker, and what it answered is the result of the job."""
        call = json.loads(run.param["callText"])
        lookup = self.lookup(run.user_id)
        row = lookup.instance_get(run.param["serviceId"])
        if row is None:
            raise ActionRefusal("the instance is gone")
        template_row = lookup.template_get(row["template"]["templateId"])
        if template_row is None or self.instance_status_get(row) != STATUS_READY:
            raise ActionRefusal("the instance takes no call any more")
        ctx = Context(run.user_id, "", self.time_ms_get(), 0, door=DOOR_MAINTAIN)
        event = self.api_event_build(ctx, row, run.param["api"], call["params"], call["caller"], run.action_row["actionId"])
        event["timeZone"] = call["timeZone"]
        answer = self.provider_ask(template_row, event, is_job=True)
        run.log(f"{run.param['api']} answered {answer['code']}")
        return {"answerText": json_text({key: answer[key] for key in ("code", "message", "data") if key in answer})}

    def job_answer(self, ctx, action_row):
        """an action as the job of the contract."""
        status = action_row["status"]
        is_ended = status in (ACTION_STATUS_DONE, ACTION_STATUS_FAILED)
        result = None
        if status == ACTION_STATUS_DONE:
            result = json.loads((action_row.get("result") or {}).get("answerText") or "null")
        elif status == ACTION_STATUS_FAILED:
            # the job never reached an answer of the provider: what ended it is said as one
            result = {"code": -6 if "in time" in (action_row.get("message") or "") else -1, "message": action_row.get("message") or "the job failed"}
        param = action_row.get("param") or {}
        return {
            "serviceId": param.get("serviceId") or "", "jobId": action_row["actionId"], "api": param.get("api") or "",
            "status": "done" if is_ended else ("queued" if status == ACTION_STATUS_QUEUED else "running"),
            "progress": 1 if is_ended else 0, "progressMessage": "",
            "timeQueued": ctx.time_text(action_row.get("timeCreated")), "timeStarted": ctx.time_text(action_row.get("timeStarted")),
            "timeDone": ctx.time_text(action_row.get("timeEnded")), "result": result,
        }

    def job_get(self, ctx, args):
        service_id = self.id_arg(args, "serviceId")
        job_id = self.id_arg(args, "jobId")
        action_row = self.db.get(pk_action(ctx.user_id), sk_action(job_id))
        if action_row is None or action_row.get("kind") != ACTION_KIND_API_CALL or (action_row.get("param") or {}).get("serviceId") != service_id:
            raise refusal(-3, f"no job {job_id} of the instance {service_id}")
        return {"job": self.job_answer(ctx, self.action_stale_end(ctx, action_row))}

    # ============================================================= templates

    def expose_parse(self, template_row):
        """the declaration of a template (kept as one json text), parsed once
        per version in an execution environment."""
        key = (template_row["templateId"], template_row.get("exposeHash"))
        if key not in self.expose_cache:
            cache_put(self.expose_cache, key, json.loads(template_row["exposeText"]), EXPOSE_CACHE_COUNT_MAX)
        return self.expose_cache[key]

    def use_answer(self, row):
        use = row.get("use") or {}
        return {
            "audience": use.get("audience") or AUDIENCE_NONE,
            "nameList": list(use.get("nameList") or []), "roleList": list(use.get("roleList") or []),
            "instanceCountMax": int(use.get("instanceCountMax") or self.limit["templateInstanceCountMaxDefault"]),
        }

    def allowance_get(self, ctx, template_name):
        """what an account admin gave this account about a template, beside
        what its audience says: { isAllowed?, instanceCountMax? }, the one of
        this template before the one of every template. read from the profile
        of the account; the doors without a session know none."""
        allowance = (ctx.user or {}).get("allowance")
        if not isinstance(allowance, dict):
            return {}
        for name in (f"{ALLOWANCE_SERVICE_PREFIX}{template_name}", ALLOWANCE_SERVICE_ANY):
            if isinstance(allowance.get(name), dict):
                return allowance[name]
        return {}

    def use_decide(self, ctx, row, expose):
        """whether the account of a request may make an instance of a
        template, and how many it may hold -> { isAllowed, instanceCountMax }
        (README: who may use a service).
          an allowance of the account says no          no
          the audience holds the account               yes
          an allowance of the account says yes         yes
          else                                         no
        whoever runs the backend (the maintenance door) makes an instance for
        any account. a template whose script says single has one."""
        use = self.use_answer(row)
        allowance = self.allowance_get(ctx, row["name"])
        count_max = use["instanceCountMax"]
        if isinstance(allowance.get("instanceCountMax"), int) and not isinstance(allowance.get("instanceCountMax"), bool):
            count_max = max(0, allowance["instanceCountMax"])
        if (expose.get("instance") or {}).get("mode") == MODE_SINGLE:
            count_max = min(count_max, 1)
        if ctx.door == DOOR_MAINTAIN:
            return {"isAllowed": True, "instanceCountMax": count_max}
        if allowance.get("isAllowed") is False:
            return {"isAllowed": False, "instanceCountMax": count_max}
        user = ctx.user or {}
        name_set = {text.lower() for text in (ctx.user_id, ctx.user_name, user.get("email"), user.get("username")) if text}
        is_held = use["audience"] == AUDIENCE_ACCOUNT or (
            use["audience"] == AUDIENCE_MEMBER and (bool(name_set & set(use["nameList"])) or bool(set(ctx.role_list) & set(use["roleList"])))
        )
        return {"isAllowed": bool(is_held or allowance.get("isAllowed") is True), "instanceCountMax": count_max}

    def template_answer(self, ctx, lookup, row, is_whole=False):
        """a template as the account of the request sees it. is_whole: with
        who is listed in its audience, where it is asked, and how many
        instances every account holds of it (the level system, the maintenance door)."""
        expose = lookup.expose_get(row)
        decide = self.use_decide(ctx, row, expose)
        use = self.use_answer(row)
        if not is_whole:
            # who else may is no account's to read
            use = dict(use, nameList=[], roleList=[])
        answer = {
            "templateId": row["templateId"], "name": row["name"], "kind": row["kind"], "description": row.get("description") or "",
            "versionId": row["versionId"],
            "versionList": [dict(one, time=ctx.time_text(one.get("time"))) for one in row.get("versionList") or []],
            "config": json.loads(row["configText"]), "expose": expose,
            "infraName": row.get("infraName") or "", "provision": row.get("provision") or PROVISION_MANUAL,
            "use": use,
            "usage": {
                "isAllowed": decide["isAllowed"],
                "instanceCount": len(lookup.instance_list_of_template(row["templateId"])) if ctx.user_id else 0,
                "instanceCountMax": decide["instanceCountMax"],
            },
            "status": row.get("status") or STATUS_READY, "message": row.get("message") or "",
            "timeCreated": ctx.time_text(row.get("timeCreated")), "timeRegistered": ctx.time_text(row.get("timeRegistered")),
        }
        if is_whole:
            answer["provider"] = dict(row.get("provider") or {})
        return answer

    def template_visible_list(self, ctx, lookup):
        """the templates an account sees: those it may use, and those it
        holds an instance of."""
        return [
            row for row in lookup.template_list()
            if self.use_decide(ctx, row, lookup.expose_get(row))["isAllowed"] or lookup.instance_list_of_template(row["templateId"])
        ]

    def template_row_of_args(self, ctx, lookup, args, is_visible_only=True):
        """the template a request names by templateId or templateName; -3
        for none, and for one the account does not see."""
        if args.get("templateId"):
            row = lookup.template_get(self.id_arg(args, "templateId"))
            what = args["templateId"]
        else:
            what = self.template_name_arg(args.get("templateName"), "templateName")
            row = lookup.template_of_name(what)
        if row is not None and is_visible_only and not (
            self.use_decide(ctx, row, lookup.expose_get(row))["isAllowed"] or lookup.instance_list_of_template(row["templateId"])
        ):
            row = None
        if row is None:
            raise refusal(-3, f"no template {what}")
        return row

    def template_name_arg(self, value, key):
        if not isinstance(value, str) or not TEMPLATE_NAME_REGEX.match(value) or "--" in value:
            raise refusal(-1, f"{key} is the name of a template: lower case letters, digits, - and _")
        return value

    def template_list(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        return {"templateList": [self.template_answer(ctx, lookup, row) for row in self.template_visible_list(ctx, lookup)]}

    def template_get(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        row = self.template_row_of_args(ctx, lookup, args)
        return {"template": self.template_answer(ctx, lookup, row, is_whole=self.is_access_held(ctx, LEVEL_SYSTEM))}

    def template_openrpc(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        return self.openrpc_build(lookup, self.template_row_of_args(ctx, lookup, args), {})

    def openrpc_build(self, lookup, template_row, info_extra):
        """the apis of a template as an OpenRPC document, as a desk writes it."""
        return openrpc_document_build(lookup.expose_get(template_row), dict({
            "x-templateId": template_row["templateId"], "x-templateName": template_row["name"], "x-templateVersionId": template_row["versionId"],
        }, **info_extra))

    def template_use_set(self, ctx, args):
        """who may make an instance of a template, and how many one account
        may hold. it changes what other accounts find: the level system, or
        the maintenance door."""
        self.access_check(ctx, LEVEL_SYSTEM)
        lookup = self.lookup(ctx.user_id)
        row = self.template_row_of_args(ctx, lookup, args, is_visible_only=False)
        use = self.use_read(args.get("use"), self.use_answer(row))
        self.db.transact([{"op": "update", "pk": PK_TEMPLATE, "sk": row["templateId"], "set": {"use": use, "timeUpdated": ctx.time_ms}, "cond": [("exists",)]}])
        row["use"] = use
        return {"template": self.template_answer(ctx, lookup, row, is_whole=True)}

    def use_read(self, value, use_before):
        """the use of a template as a request says it, over what it was."""
        if not isinstance(value, dict) or value.get("audience", use_before["audience"]) not in AUDIENCE_LIST:
            raise refusal(-1, f"use is {{ audience, nameList?, roleList?, instanceCountMax? }}, audience one of {', '.join(AUDIENCE_LIST)}")
        use = {
            "audience": value.get("audience", use_before["audience"]),
            "nameList": self.text_list_arg(value.get("nameList"), "use.nameList", True) if value.get("nameList") is not None else use_before["nameList"],
            "roleList": self.text_list_arg(value.get("roleList"), "use.roleList", False) if value.get("roleList") is not None else use_before["roleList"],
            "instanceCountMax": self.int_arg(value, "instanceCountMax", use_before["instanceCountMax"], 1, int(self.limit["templateInstanceCountMax"])),
        }
        if len(use["nameList"]) + len(use["roleList"]) > int(self.limit["templateMemberCountMax"]):
            raise refusal(-10, f"an audience lists at most {self.limit['templateMemberCountMax']} accounts and roles", {"limit": "templateMemberCountMax"})
        return use

    def text_list_arg(self, value, key, is_lower):
        if not isinstance(value, list) or any(not isinstance(one, str) or len(one) > MEMBER_LENGTH_MAX for one in value):
            raise refusal(-1, f"{key} is a list of texts")
        text_list = [one.strip().lower() if is_lower else one.strip() for one in value]
        return list(dict.fromkeys(one for one in text_list if one))

    # ============================================================= instances

    def instance_status_get(self, row):
        return STATUS_DISABLED if not row.get("isEnabled", True) else (row.get("status") or STATUS_READY)

    def instance_is_ready(self, lookup, row):
        return self.instance_status_get(row) == STATUS_READY and lookup.template_get(row["template"]["templateId"]) is not None

    def instance_answer(self, ctx, lookup, row, health=None):
        template_row = lookup.template_get(row["template"]["templateId"])
        provision = row.get("provision")
        answer = {
            "serviceId": row["serviceId"], "name": row["name"], "description": row.get("description") or "", "kind": row["kind"],
            "isEnabled": bool(row.get("isEnabled", True)), "status": self.instance_status_get(row), "message": row.get("message") or "",
            "template": dict(row["template"]),
            "templateState": "gone" if template_row is None else ("current" if template_row["versionId"] == row["template"].get("versionId") else "newer"),
            "config": json.loads(row["configText"]),
            "dependencyList": [dict(one) for one in row.get("dependencyList") or []],
            "dependencyStatusList": self.dependency_status_list(lookup, row),
            "infraName": row.get("infraName") or "",
            "provision": dict(provision, time=ctx.time_text(provision.get("time"))) if provision else None,
            "health": "", "healthMessage": "",
            "actor": row.get("actor") or {},
            "timeCreated": ctx.time_text(row.get("timeCreated")), "timeUpdated": ctx.time_text(row.get("timeUpdated")),
        }
        if health is not None:
            answer.update(health)
        return answer

    def instance_row_get(self, lookup, args):
        service_id = self.id_arg(args, "serviceId")
        row = lookup.instance_get(service_id)
        if row is None:
            raise refusal(-3, f"no instance {service_id}")
        return row

    def instance_list(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        row_list = lookup.instance_list
        if args.get("templateId") or args.get("templateName"):
            target = self.target_read({key: args.get(key) for key in ("templateId", "templateName")})
            template_row = lookup.template_get(target["templateId"]) if "templateId" in target else lookup.template_of_name(target["templateName"])
            row_list = [
                row for row in row_list
                if (template_row is not None and row["template"]["templateId"] == template_row["templateId"])
                or (template_row is None and (row["template"].get("name") == target.get("templateName") or row["template"]["templateId"] == target.get("templateId")))
            ]
        return {"instanceList": [self.instance_answer(ctx, lookup, row) for row in row_list]}

    def instance_get(self, ctx, args):
        """one instance; with isHealthAsked, its provider is asked how it is."""
        lookup = self.lookup(ctx.user_id)
        row = self.instance_row_get(lookup, args)
        health = self.instance_health_get(ctx, lookup, row) if str(args.get("isHealthAsked") or "").lower() in ("true", "1") or args.get("isHealthAsked") is True else None
        return {"instance": self.instance_answer(ctx, lookup, row, health)}

    def instance_health_get(self, ctx, lookup, row):
        """the health of an instance: what the subsystem sees itself (it is not
        ready; an infra service it depends on is unavailable), and what its
        provider says. the worse of the two holds."""
        status = self.instance_status_get(row)
        template_row = lookup.template_get(row["template"]["templateId"])
        if status != STATUS_READY or template_row is None:
            says = f"the instance is {status}" if status != STATUS_READY else "its template is no longer registered"
            return {"health": HEALTH_UNHEALTHY, "healthMessage": says, "resourceList": []}
        health, message = HEALTH_HEALTHY, ""
        for one in self.dependency_status_list(lookup, row):
            if one["status"] != INFRA_AVAILABLE:
                is_required = next(dep["isRequired"] for dep in row["dependencyList"] if dep["name"] == one["name"])
                health_one = HEALTH_UNHEALTHY if is_required else HEALTH_DEGRADED
                if HEALTH_RANK[health_one] > HEALTH_RANK[health]:
                    health, message = health_one, f"the infra service {one['name']} is unavailable"
        answer = self.provider_ask(template_row, {
            "op": OP_HEALTH, "instance": self.instance_event_build(row), "caller": self.caller_build(ctx), "timeZone": zone_text(ctx.zone_min),
        })
        data = answer.get("data") if answer["code"] == 0 and isinstance(answer.get("data"), dict) else {}
        said = data.get("health") if data.get("health") in HEALTH_RANK else (HEALTH_UNHEALTHY if answer["code"] != 0 else HEALTH_HEALTHY)
        said_message = str(data.get("message") or "") if answer["code"] == 0 else str(answer.get("message") or "its service did not say how it is")
        if HEALTH_RANK[said] >= HEALTH_RANK[health] and (said != HEALTH_HEALTHY or not message):
            health, message = said, said_message
        return {"health": health, "healthMessage": message, "resourceList": data.get("resourceList") if isinstance(data.get("resourceList"), list) else []}

    def instance_openrpc(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        row = self.instance_row_get(lookup, args)
        template_row = lookup.template_get(row["template"]["templateId"])
        if template_row is None:
            raise refusal(-4, f"the template of the instance {row['name']} is no longer registered", {"reason": REASON_TEMPLATE_GONE})
        return self.openrpc_build(lookup, template_row, {"x-serviceId": row["serviceId"]})

    def instance_resolve(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        return {"instance": self.instance_answer(ctx, lookup, self.target_resolve(lookup, self.target_read(args)))}

    # ----------------------------------------------------------------- make

    def instance_create(self, ctx, args):
        """POST /instance/create { templateId | templateName, name?,
        description?, config? }: an instance of the account made of a template."""
        self.write_door_check(ctx)
        lookup = self.lookup(ctx.user_id)
        template_row = self.template_row_of_args(ctx, lookup, args, is_visible_only=False)
        row = self.instance_make(ctx, lookup, template_row, args.get("name"), args.get("description"), args.get("config"), None, ())
        return {"instance": self.instance_answer(ctx, lookup, row)}

    def instance_make(self, ctx, lookup, template_row, name, description, config, provision, infra_chain):
        """one instance made (the contract: /instance/create). provision: what
        says that the subsystem makes it for an infra name; infra_chain: the
        names being provisioned above this one."""
        expose = lookup.expose_get(template_row)
        self.instance_room_check(ctx, lookup, template_row, expose)
        row = self.instance_row_build(ctx, lookup, template_row, expose, name, description, config, provision)
        made_list = self.dependency_provide(ctx, lookup, row, infra_chain)
        try:
            self.instance_hook_create(ctx, lookup, template_row, row)
            self.instance_row_write(ctx, row, expose)
        except ApiError:
            # what was provisioned for it alone goes with it
            for made in made_list:
                self.instance_remove_quiet(ctx, lookup, made)
            raise
        lookup.instance_add(row)
        return row

    def instance_room_check(self, ctx, lookup, template_row, expose):
        """the account may use the template, and holds fewer instances than it may."""
        decide = self.use_decide(ctx, template_row, expose)
        if not decide["isAllowed"]:
            raise refusal(-8, f"the account may not use the service {template_row['name']}", {"reason": REASON_AUDIENCE})
        count = len(lookup.instance_list_of_template(template_row["templateId"]))
        if count >= decide["instanceCountMax"]:
            if (expose.get("instance") or {}).get("mode") == MODE_SINGLE and count >= 1:
                raise refusal(-10, f"the service {template_row['name']} is one per account, and the account has one", {"limit": "single"})
            raise refusal(-10, f"the account holds as many instances of {template_row['name']} as it may ({decide['instanceCountMax']})", {"limit": "instanceCountMax"})
        if len(lookup.instance_list) >= int(self.limit["accountInstanceCountMax"]):
            raise refusal(-10, f"the account holds as many instances as it may ({self.limit['accountInstanceCountMax']})", {"limit": "accountInstanceCountMax"})

    def instance_row_build(self, ctx, lookup, template_row, expose, name, description, config, provision):
        name_used_list = [row["name"] for row in lookup.instance_list]
        if name in (None, ""):
            # what the service calls one instance (a channel), else the label of the template
            label = str((expose.get("instance") or {}).get("label") or expose["meta"].get("label") or template_row["name"])[:INSTANCE_NAME_LENGTH_MAX - 16]
            name = name_next(f"{label} (auto)" if provision else label, name_used_list)
        else:
            name = self.instance_name_arg(name)
            if name in name_used_list:
                raise refusal(-2, f"an instance of the account is already named {name}")
        if config is not None and not isinstance(config, dict):
            raise refusal(-1, "config is a mapping")
        config_full = self.config_check(dict(json.loads(template_row["configText"]), **(config or {})), expose)
        service_id = self.id_make()
        return {
            "pk": ctx.pk, "sk": sk_instance(service_id), "serviceId": service_id, "name": name,
            "description": self.text_arg({"description": description}, "description", NOTE_LENGTH_MAX),
            "kind": template_row["kind"], "isEnabled": True, "status": STATUS_READY, "message": "",
            # what it was made of: a record. the provider of that template serves it
            "template": {"templateId": template_row["templateId"], "name": template_row["name"], "versionId": template_row["versionId"]},
            "configText": json_text(config_full),
            "dependencyList": [dict(one) for one in expose["dependencyList"]],
            "infraName": template_row.get("infraName") or "", "provision": provision,
            "ownerName": ctx.user_name, "actor": self.actor_build(ctx), "timeCreated": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }

    def instance_name_arg(self, value):
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > INSTANCE_NAME_LENGTH_MAX:
            raise refusal(-1, f"name is a text of at most {INSTANCE_NAME_LENGTH_MAX} characters, not empty")
        return value.strip()

    def config_check(self, config, expose):
        """a config read against the keys the script declares: a missing key
        has its default, a key of another type is refused, a key the script
        does not declare is kept (as on a desk)."""
        result = dict(config)
        for define in expose["configDefineList"]:
            key = define["key"]
            if key not in result or result[key] is None:
                result[key] = define.get("default")
            elif not value_type_is(result[key], define["type"]):
                raise refusal(-1, f"config.{key} must be of type {define['type']}")
        try:
            text = json_text(result)
        except (TypeError, ValueError):
            raise refusal(-1, "config holds json values only")
        if len(text) > int(self.limit["configSizeMax"]):
            raise refusal(-10, "the config is larger than an instance keeps", {"limit": "configSizeMax"})
        return result

    def dependency_provide(self, ctx, lookup, row, infra_chain):
        """what a new instance requires is provided by an instance of the
        account, or provisioned now: an infra instance made of a template
        that provides the name with provision auto, which the account may
        use. returns the rows made."""
        made_list = []
        try:
            for one in row["dependencyList"]:
                if not one["isRequired"]:
                    continue
                name = one["name"]
                current, _is_explicit = self.infra_current_get(lookup, name)
                if current is not None and self.instance_is_ready(lookup, current):
                    continue
                if current is not None:
                    raise refusal(-4, f"the infra service {name} is unavailable: {current['name']} provides it and is {self.instance_status_get(current)}", {"reason": REASON_INFRA_UNAVAILABLE, "infra": name})
                template_row = self.template_provision_find(ctx, lookup, name) if name not in infra_chain else None
                if template_row is None:
                    raise refusal(-4, f"the infra service {name} is unavailable: no instance of the account provides it, and none can be made for it", {"reason": REASON_INFRA_UNAVAILABLE, "infra": name})
                provision = {"mode": PROVISION_AUTO, "infra": name, "requiredBy": f"{row['name']} ({row['serviceId']})", "time": ctx.time_ms}
                made_list.append(self.instance_make(ctx, lookup, template_row, None, "", None, provision, tuple(infra_chain) + (name,)))
        except ApiError:
            for made in made_list:
                self.instance_remove_quiet(ctx, lookup, made)
            raise
        return made_list

    def template_provision_find(self, ctx, lookup, name):
        """the template an infra name is provisioned from: one that provides
        it with provision auto and that the account may use, the oldest."""
        for template_row in lookup.template_list():
            if template_row["kind"] != KIND_INFRA or template_row.get("infraName") != name or template_row.get("provision") != PROVISION_AUTO:
                continue
            if self.use_decide(ctx, template_row, lookup.expose_get(template_row))["isAllowed"]:
                return template_row
        return None

    def instance_hook_create(self, ctx, lookup, template_row, row):
        """onCreate, then onStart. an instance whose start was refused is
        given back to its provider (onDestroy), so nothing of it is left."""
        self.hook_ask(ctx, lookup, template_row, row, HOOK_CREATE)
        try:
            self.hook_ask(ctx, lookup, template_row, row, HOOK_START)
        except ApiError:
            try:
                self.hook_ask(ctx, lookup, template_row, row, HOOK_DESTROY)
            except ApiError:
                pass
            raise

    def instance_row_write(self, ctx, row, expose):
        """the row of a new instance, the pointer that says whose it is, and,
        for a template of mode single, the row that makes a second one
        impossible: together."""
        write_list = [
            {"op": "put", "row": row, "cond": [("absent",)]},
            {"op": "put", "row": {"pk": PK_POINTER, "sk": row["serviceId"], "serviceId": row["serviceId"], "userId": ctx.user_id, "templateId": row["template"]["templateId"]}, "cond": [("absent",)]},
        ]
        if (expose.get("instance") or {}).get("mode") == MODE_SINGLE:
            write_list.append({"op": "put", "row": {"pk": ctx.pk, "sk": sk_single(row["template"]["templateId"]), "serviceId": row["serviceId"]}, "cond": [("absent",)]})
        try:
            self.db.transact(write_list)
        except DbConflict as error:
            if 2 in error.index_list:
                raise refusal(-10, f"the service {row['template']['name']} is one per account, and the account has one", {"limit": "single"})
            raise refusal(-2, "the instance was not made: another one was made at the same moment; ask again")

    # --------------------------------------------------------------- change

    def instance_update(self, ctx, args):
        """POST /instance/update { serviceId, name?, description?, config? }.
        the provider is told nothing: every call hands it the config as it is then."""
        self.write_door_check(ctx)
        lookup = self.lookup(ctx.user_id)
        row = self.instance_row_get(lookup, args)
        patch = {"timeUpdated": ctx.time_ms}
        if args.get("name") is not None:
            name = self.instance_name_arg(args["name"])
            if name != row["name"] and name in [one["name"] for one in lookup.instance_list]:
                raise refusal(-2, f"an instance of the account is already named {name}")
            patch["name"] = name
        if args.get("description") is not None:
            patch["description"] = self.text_arg(args, "description", NOTE_LENGTH_MAX)
        if args.get("config") is not None:
            template_row = lookup.template_get(row["template"]["templateId"])
            if template_row is None:
                raise refusal(-4, f"the template of the instance {row['name']} is no longer registered: its config is read by nothing", {"reason": REASON_TEMPLATE_GONE})
            if not isinstance(args["config"], dict):
                raise refusal(-1, "config is a mapping: the whole config of the instance")
            patch["configText"] = json_text(self.config_check(args["config"], lookup.expose_get(template_row)))
        self.instance_patch(row, patch)
        return {"instance": self.instance_answer(ctx, lookup, row)}

    def instance_patch(self, row, patch):
        try:
            self.db.transact([{"op": "update", "pk": row["pk"], "sk": row["sk"], "set": patch, "cond": [("exists",)]}])
        except DbConflict:
            raise refusal(-3, f"no instance {row['serviceId']}")
        row.update(patch)

    def instance_enable(self, ctx, args):
        """POST /instance/enable { serviceId, isEnabled }: false asks the
        provider onStop (what the instance runs is stopped), true onStart."""
        self.write_door_check(ctx)
        lookup = self.lookup(ctx.user_id)
        row = self.instance_row_get(lookup, args)
        if not isinstance(args.get("isEnabled"), bool):
            raise refusal(-1, "isEnabled is true or false")
        is_enabled = args["isEnabled"]
        if is_enabled != bool(row.get("isEnabled", True)) or (is_enabled and row.get("status") == STATUS_ERROR):
            template_row = lookup.template_get(row["template"]["templateId"])
            if template_row is None and is_enabled:
                raise refusal(-4, f"the template of the instance {row['name']} is no longer registered", {"reason": REASON_TEMPLATE_GONE})
            if template_row is not None:
                self.hook_ask(ctx, lookup, template_row, row, HOOK_START if is_enabled else HOOK_STOP)
            self.instance_patch(row, {"isEnabled": is_enabled, "status": STATUS_READY, "message": "", "timeUpdated": ctx.time_ms})
        return {"instance": self.instance_answer(ctx, lookup, row)}

    def instance_delete(self, ctx, args):
        """POST /instance/delete { serviceId }: the provider lets go (onStop,
        onDestroy), then the instance is removed. its refusal is the answer,
        and the instance stays, in error with the reason. isForced (the
        maintenance door only): removed whatever the provider says."""
        self.write_door_check(ctx)
        lookup = self.lookup(ctx.user_id)
        row = self.instance_row_get(lookup, args)
        self.instance_remove(ctx, lookup, row, is_forced=ctx.door == DOOR_MAINTAIN and args.get("isForced") is True)
        return {"serviceId": row["serviceId"]}

    def instance_remove(self, ctx, lookup, row, is_forced=False):
        template_row = lookup.template_get(row["template"]["templateId"])
        if template_row is not None:
            try:
                self.hook_ask(ctx, lookup, template_row, row, HOOK_STOP)
                self.hook_ask(ctx, lookup, template_row, row, HOOK_DESTROY)
            except ApiError as error:
                if not is_forced:
                    self.instance_patch(row, {"status": STATUS_ERROR, "message": f"its service did not let it go: {error.message}"[:400], "timeUpdated": ctx.time_ms})
                    raise
        self.instance_row_remove(lookup, row)

    def instance_remove_quiet(self, ctx, lookup, row):
        """an instance made within a request that failed, taken back."""
        try:
            self.instance_remove(ctx, lookup, row, is_forced=True)
        except ApiError:
            pass

    def instance_row_remove(self, lookup, row):
        """the row, its pointer, what kept it single, and the explicit routes that named it."""
        lookup.account_load()
        key_list = [(row["pk"], row["sk"]), (PK_POINTER, row["serviceId"]), (row["pk"], sk_single(row["template"]["templateId"]))]
        key_list += [(row["pk"], sk_route(name)) for name, route in lookup.route_by_name.items() if route.get("serviceId") == row["serviceId"]]
        single = self.db.get(row["pk"], sk_single(row["template"]["templateId"]))
        if single is not None and single.get("serviceId") != row["serviceId"]:
            key_list.remove((row["pk"], sk_single(row["template"]["templateId"])))
        self.db.batch_delete(key_list)
        lookup.instance_drop(row["serviceId"])
        for name in [name for name, route in lookup.route_by_name.items() if route.get("serviceId") == row["serviceId"]]:
            lookup.route_by_name.pop(name)

    # ================================================================= infra

    def infra_current_get(self, lookup, name):
        """the instance an infra name is routed to for the account, and
        whether by an explicit route -> (row | None, is_explicit). the
        explicit route when it names an instance that provides the name; else
        a ready provider, one a person made before one the subsystem
        provisioned, the oldest first."""
        provider_list = [row for row in lookup.instance_list if row["kind"] == KIND_INFRA and row.get("infraName") == name]
        route = lookup.route_by_name.get(name)
        if route is not None:
            row = next((one for one in provider_list if one["serviceId"] == route.get("serviceId")), None)
            if row is not None:
                return row, True
        provider_list.sort(key=lambda row: (0 if self.instance_is_ready(lookup, row) else 1, 1 if row.get("provision") else 0, row.get("timeCreated") or 0, row["serviceId"]))
        return (provider_list[0] if provider_list else None), False

    def infra_status_get(self, lookup, name):
        """-> (available | unavailable | notProvided, the current instance or None, is_explicit)."""
        row, is_explicit = self.infra_current_get(lookup, name)
        if row is None:
            return INFRA_NOT_PROVIDED, None, False
        return (INFRA_AVAILABLE if self.instance_is_ready(lookup, row) else INFRA_UNAVAILABLE), row, is_explicit

    def dependency_status_list(self, lookup, row):
        status_list = []
        for one in row.get("dependencyList") or []:
            status, current, _is_explicit = self.infra_status_get(lookup, one["name"])
            status_list.append({"name": one["name"], "status": status, "serviceId": current["serviceId"] if current else ""})
        return status_list

    def infra_answer(self, ctx, lookup, name):
        status, current, is_explicit = self.infra_status_get(lookup, name)
        return {
            "name": name, "serviceId": current["serviceId"] if current else "", "status": status, "isRouteExplicit": is_explicit,
            "providerList": [
                {"serviceId": row["serviceId"], "name": row["name"], "status": self.instance_status_get(row), "isProvisioned": bool(row.get("provision"))}
                for row in lookup.instance_list if row["kind"] == KIND_INFRA and row.get("infraName") == name
            ],
            "consumerList": [
                {"serviceId": row["serviceId"], "name": row["name"], "isRequired": dep["isRequired"]}
                for row in lookup.instance_list for dep in row.get("dependencyList") or [] if dep["name"] == name
            ],
            "templateList": [
                {"templateId": row["templateId"], "name": row["name"], "provision": row.get("provision") or PROVISION_MANUAL}
                for row in self.template_visible_list(ctx, lookup) if row["kind"] == KIND_INFRA and row.get("infraName") == name
            ],
        }

    def infra_answer_list(self, ctx, lookup):
        """every infra name the account has to do with: required by an
        instance, provided by one, or by a template it may use."""
        name_list = [dep["name"] for row in lookup.instance_list for dep in row.get("dependencyList") or []]
        name_list += [row["infraName"] for row in lookup.instance_list if row["kind"] == KIND_INFRA and row.get("infraName")]
        name_list += [row["infraName"] for row in self.template_visible_list(ctx, lookup) if row["kind"] == KIND_INFRA and row.get("infraName")]
        return [self.infra_answer(ctx, lookup, name) for name in sorted(set(name_list))]

    def infra_list(self, ctx, args):
        return {"infraList": self.infra_answer_list(ctx, self.lookup(ctx.user_id))}

    def infra_route(self, ctx, args):
        """POST /infra/route { name, serviceId | "" }: the name routed to that
        instance of the account; "" goes back to the default route."""
        self.write_door_check(ctx)
        name = args.get("name")
        if not isinstance(name, str) or not INFRA_NAME_REGEX.match(name):
            raise refusal(-1, "name is the name of an infra service")
        lookup = self.lookup(ctx.user_id)
        if args.get("serviceId") in (None, ""):
            self.db.batch_delete([(ctx.pk, sk_route(name))])
            lookup.account_load()
            lookup.route_by_name.pop(name, None)
        else:
            row = self.instance_row_get(lookup, args)
            if row["kind"] != KIND_INFRA or row.get("infraName") != name:
                raise refusal(-1, f"the instance {row['name']} does not provide the infra service {name}")
            route = {"pk": ctx.pk, "sk": sk_route(name), "name": name, "serviceId": row["serviceId"], "actor": self.actor_build(ctx), "timeUpdated": ctx.time_ms}
            self.db.transact([{"op": "put", "row": route}])
            lookup.account_load()
            lookup.route_by_name[name] = route
        return {"infra": self.infra_answer(ctx, lookup, name)}

    # ============================================================== registry

    def status_get(self, args):
        return dict(self.status_base(), subsystem={
            "templateCount": len(self.db.query(PK_TEMPLATE_NAME, "")),
            "providerKindList": list(self.provider_gate.kind_list),
        })

    def account_answer(self, ctx, lookup):
        count_by_template = {}
        for row in lookup.instance_list:
            name = row["template"].get("name") or row["template"]["templateId"]
            count_by_template[name] = count_by_template.get(name, 0) + 1
        return {"userId": ctx.user_id, "userName": ctx.user_name, "instanceCount": len(lookup.instance_list), "instanceCountByTemplate": count_by_template}

    def account_get(self, ctx, args):
        return {"account": self.account_answer(ctx, self.lookup(ctx.user_id))}

    def registry_get(self, ctx, args):
        """GET /registry: everything the account has at the subsystem, in one answer."""
        lookup = self.lookup(ctx.user_id)
        return {
            "account": self.account_answer(ctx, lookup),
            "templateList": [self.template_answer(ctx, lookup, row) for row in self.template_visible_list(ctx, lookup)],
            "instanceList": [self.instance_answer(ctx, lookup, row) for row in lookup.instance_list],
            "infraList": self.infra_answer_list(ctx, lookup),
            "status": self.status_get({}),
        }

    def overview_get(self, ctx, args):
        """GET /overview: the registry, and the actions of the account (its
        jobs): what a console reads, and reads again while one is open."""
        row_list = self.action_row_list(ctx)
        return dict(
            self.registry_get(ctx, args),
            actionList=[self.action_answer(ctx, row) for row in row_list[:30]],
            actionOpenCount=self.action_open_count(row_list), actionCount=len(row_list),
        )

    # ==================================================== the maintenance door

    def maintain_template_register(self, ctx, args):
        """POST /maintain/template/register { template: { name, kind?,
        description?, config?, provision?, note? }, provider: binding, use? }:
        a template registered, or registered again. the provider is asked what
        it exposes: its declaration is its own word. a declaration that
        differs from the one kept is a new version. use is what a NEW
        template starts with; registering again never changes who may use it."""
        template = args.get("template")
        if not isinstance(template, dict):
            raise refusal(-1, "template is { name, kind?, description?, config?, provision?, note? }")
        name = self.template_name_arg(template.get("name"), "template.name")
        try:
            binding = self.provider_gate.binding_read(args.get("provider"))
        except ValueError as error:
            raise refusal(-1, str(error))
        declared = self.provider_gate.invoke(binding, {"kind": EVENT_KIND_SERVICE, "op": OP_EXPOSE})
        if declared["code"] != 0:
            raise refusal(declared["code"], f"the provider did not say what it exposes: {declared.get('message') or ''}", declared.get("data"))
        expose, config_provider = self.expose_read(declared.get("data"))
        kind = self.kind_read(template.get("kind"), expose)
        if template.get("config") is not None and not isinstance(template["config"], dict):
            raise refusal(-1, "template.config is a mapping")
        lookup = self.lookup("")
        row_before = lookup.template_of_name(name)
        provision = template.get("provision") or ((row_before or {}).get("provision") or PROVISION_MANUAL)
        if provision not in PROVISION_LIST or (provision == PROVISION_AUTO and kind != KIND_INFRA):
            raise refusal(-1, f"template.provision is one of {', '.join(PROVISION_LIST)}; auto is for an infra template")
        expose_text = json_text(expose)
        if len(expose_text) > int(self.limit["exposeSizeMax"]):
            raise refusal(-10, "the declaration of the provider is larger than a template keeps", {"limit": "exposeSizeMax"})
        part = {
            "kind": kind,
            "configText": json_text(self.config_check(dict(config_provider, **(template.get("config") or {})), expose)),
            "exposeText": expose_text, "exposeHash": hashlib.sha256(expose_text.encode("utf-8")).hexdigest(),
            "infraName": ((expose.get("infra") or {}).get("name") or name) if kind == KIND_INFRA else "",
            "provision": provision, "provider": binding, "status": STATUS_READY, "message": "",
            "timeRegistered": ctx.time_ms, "timeUpdated": ctx.time_ms,
        }
        note = self.text_arg(template, "note", NOTE_VERSION_LENGTH_MAX)
        if row_before is None:
            row, is_version_new = self.template_row_new(ctx, name, template, part, note, args.get("use")), True
        else:
            row, is_version_new = self.template_row_renew(ctx, row_before, template, part, note)
        lookup = self.lookup("")
        return {"template": self.template_answer(ctx, lookup, row, is_whole=True), "isNew": row_before is None, "isVersionNew": is_version_new}

    def template_row_new(self, ctx, name, template, part, note, use):
        if len(self.db.query(PK_TEMPLATE_NAME, "")) >= int(self.limit["templateCountMax"]):
            raise refusal(-10, f"the subsystem holds as many templates as it may ({self.limit['templateCountMax']})", {"limit": "templateCountMax"})
        template_id = self.id_make()
        version_id = self.id_make()
        row = dict(part, **{
            "pk": PK_TEMPLATE, "sk": template_id, "templateId": template_id, "name": name,
            "description": self.text_arg(template, "description", NOTE_LENGTH_MAX),
            "versionId": version_id, "versionList": [{"versionId": version_id, "time": ctx.time_ms, "note": note}],
            "use": self.use_read(use if use is not None else {}, self.use_answer({})),
            "timeCreated": ctx.time_ms,
        })
        try:
            self.db.transact([
                {"op": "put", "row": row, "cond": [("absent",)]},
                {"op": "put", "row": {"pk": PK_TEMPLATE_NAME, "sk": name, "name": name, "templateId": template_id}, "cond": [("absent",)]},
            ])
        except DbConflict:
            raise refusal(-2, f"a template named {name} was registered at the same moment: register again")
        return row

    def template_row_renew(self, ctx, row, template, part, note):
        """a known template registered again: a new version when its
        declaration differs, its binding and initial config as given now
        -> (the row, whether a version was made)."""
        if part["kind"] != row["kind"]:
            raise refusal(-1, f"the template {row['name']} is {row['kind']}: a template keeps its kind (remove it, and register the other one)")
        patch = dict(part)
        if template.get("description") is not None:
            patch["description"] = self.text_arg(template, "description", NOTE_LENGTH_MAX)
        is_version_new = part["exposeHash"] != row.get("exposeHash")
        if is_version_new:
            version_id = self.id_make()
            patch["versionId"] = version_id
            patch["versionList"] = (list(row.get("versionList") or []) + [{"versionId": version_id, "time": ctx.time_ms, "note": note}])[-VERSION_KEEP_MAX:]
        self.db.transact([{"op": "update", "pk": PK_TEMPLATE, "sk": row["templateId"], "set": patch, "cond": [("exists",)]}])
        return dict(row, **patch), is_version_new

    def expose_read(self, data):
        """what a provider answered to "expose", checked as far as the subsystem
        uses it -> (expose, the initial config). the frame of a provider
        normalized it with the code a desk reads a script with; here: that it
        is that shape."""
        try:
            if not isinstance(data, dict) or not isinstance(data.get("expose"), dict):
                raise ValueError("it answers { expose, config }")
            expose = data["expose"]
            config = data.get("config") if data.get("config") is not None else {}
            if not isinstance(config, dict):
                raise ValueError("config is a mapping")
            meta = expose.get("meta")
            if not isinstance(meta, dict) or not isinstance(meta.get("label"), str) or not meta["label"]:
                raise ValueError("expose.meta.label is a text")
            if not isinstance(expose.get("apiList"), list) or not isinstance(expose.get("configDefineList"), list):
                raise ValueError("expose.apiList and expose.configDefineList are lists")
            name_set = set()
            for one in expose["apiList"]:
                if not isinstance(one, dict) or not isinstance(one.get("name"), str) or not API_NAME_REGEX.match(one["name"]) or one["name"] in name_set:
                    raise ValueError("an api has a name of its own, in camelCase")
                name_set.add(one["name"])
                caller_kind_list = one.get("callerKindList")
                if one.get("execution") not in API_EXECUTION_LIST or not isinstance(caller_kind_list, list) or not caller_kind_list or any(kind not in CALLER_KIND_LIST for kind in caller_kind_list):
                    raise ValueError(f"the api {one['name']} says its execution and who may call it")
                if not isinstance(one.get("paramList"), list) or any(
                    not isinstance(param, dict) or not isinstance(param.get("name"), str) or not isinstance(param.get("isRequired"), bool)
                    or not isinstance(param.get("schema"), dict) or not isinstance(param["schema"].get("type"), str)
                    for param in one["paramList"]
                ):
                    raise ValueError(f"the parameters of the api {one['name']} are {{ name, isRequired, schema: {{ type }} }}")
                if not isinstance(one.get("result"), dict) or not isinstance(one["result"].get("schema"), dict):
                    raise ValueError(f"the api {one['name']} says its result")
            for define in expose["configDefineList"]:
                if not isinstance(define, dict) or not isinstance(define.get("key"), str) or define.get("type") not in CONFIG_TYPE_LIST:
                    raise ValueError("a config key is { key, type, default }")
            expose["dependencyList"] = dependency_list_normalize(expose.get("dependencyList"), "expose.dependencyList")
            instance = expose.get("instance") if expose.get("instance") is not None else {"mode": INSTANCE_MODE_LIST[0]}
            if not isinstance(instance, dict) or instance.get("mode") not in INSTANCE_MODE_LIST:
                raise ValueError(f"expose.instance.mode is one of {', '.join(INSTANCE_MODE_LIST)}")
            expose["instance"] = instance
            if not isinstance(expose.get("hookList") or [], list):
                raise ValueError("expose.hookList is a list")
            expose["hookList"] = [str(one) for one in expose.get("hookList") or []]
            infra = expose.get("infra")
            if infra is not None and (not isinstance(infra, dict) or (infra.get("name") and not INFRA_NAME_REGEX.match(str(infra["name"])))):
                raise ValueError("expose.infra is { name } of an infra service")
            return expose, config
        except (ValueError, ServiceDefineError) as error:
            raise refusal(-1, f"the declaration of the provider does not read: {error}")

    def kind_read(self, kind, expose):
        """the kind of a template: what its declaration says (it provides an
        infra name, or not), which a registration may repeat and never contradict."""
        kind_declared = KIND_INFRA if expose.get("infra") is not None else KIND_APP
        if kind not in (None, "", kind_declared):
            raise refusal(-1, f"template.kind is {kind}, and the declaration of the provider is that of an {kind_declared} service")
        return kind_declared

    def instance_count_by_template(self):
        """how many instances every account holds of each template (the pointers)."""
        count_by_id = {}
        for pointer in self.db.query(PK_POINTER, ""):
            count_by_id[pointer.get("templateId")] = count_by_id.get(pointer.get("templateId"), 0) + 1
        return count_by_id

    def maintain_template_list(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        count_by_id = self.instance_count_by_template()
        return {"templateList": [
            dict(self.template_answer(ctx, lookup, row, is_whole=True), instanceCount=count_by_id.get(row["templateId"], 0))
            for row in lookup.template_list()
        ]}

    def maintain_template_get(self, ctx, args):
        lookup = self.lookup(ctx.user_id)
        row = self.template_row_of_args(ctx, lookup, args, is_visible_only=False)
        return {"template": dict(self.template_answer(ctx, lookup, row, is_whole=True), instanceCount=self.instance_count_by_template().get(row["templateId"], 0))}

    def maintain_template_remove(self, ctx, args):
        """a template removed from the registry. its instances stay listed,
        and their calls answer -4 templateGone: nothing an account holds is
        removed by a deployment going away."""
        lookup = self.lookup(ctx.user_id)
        row = self.template_row_of_args(ctx, lookup, args, is_visible_only=False)
        self.db.batch_delete([(PK_TEMPLATE, row["templateId"]), (PK_TEMPLATE_NAME, row["name"])])
        return {"templateId": row["templateId"], "instanceCount": self.instance_count_by_template().get(row["templateId"], 0)}

    def maintain_instance_list(self, ctx, args):
        """the instances of every account, each with the user id that holds
        it; of one template when it is named."""
        template_id = ""
        if args.get("templateId") or args.get("templateName"):
            template_id = self.template_row_of_args(ctx, self.lookup(""), args, is_visible_only=False)["templateId"]
        user_id_list = sorted({pointer["userId"] for pointer in self.db.query(PK_POINTER, "") if not template_id or pointer.get("templateId") == template_id})
        instance_list = []
        for user_id in user_id_list:
            lookup = self.lookup(user_id)
            instance_list += [
                dict(self.instance_answer(ctx, lookup, row), userId=user_id)
                for row in lookup.instance_list if not template_id or row["template"]["templateId"] == template_id
            ]
        return {"instanceList": instance_list}

    def maintain_account_remove(self, ctx, args):
        """everything an account holds at the subsystem: every instance let go
        by its provider and removed (the app instances before the infra
        instances they use), then its routes and its actions. an instance its
        provider did not let go stays and is listed; isForced removes it
        whatever the provider says."""
        user_id = self.id_arg(args, "userId")
        ctx_account = Context(user_id, "", ctx.time_ms, ctx.zone_min, door=DOOR_MAINTAIN)
        lookup = self.lookup(user_id)
        removed_count = 0
        refused_list = []
        for row in sorted(lookup.instance_list, key=lambda one: 0 if one["kind"] == KIND_APP else 1):
            try:
                self.instance_remove(ctx_account, lookup, row, is_forced=args.get("isForced") is True)
                removed_count += 1
            except ApiError as error:
                refused_list.append({"serviceId": row["serviceId"], "name": row["name"], "message": error.message})
        if not refused_list:
            key_list = [(row["pk"], row["sk"]) for row in self.db.query(pk_user(user_id), "")]
            key_list += [(row["pk"], row["sk"]) for row in self.db.query(pk_action(user_id), "")]
            self.db.batch_delete(key_list)
        return {"removedCount": removed_count, "refusedList": refused_list}

    # ========================================================== small pieces

    def api_name_arg(self, args):
        api_name = args.get("api")
        if not isinstance(api_name, str) or not API_NAME_REGEX.match(api_name):
            raise refusal(-1, "api is the name of an api")
        return api_name
