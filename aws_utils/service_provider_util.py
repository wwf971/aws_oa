# the frame of a provider of the backend service subsystem
# (@react-doc/backend_remote/service/doc/remote-service-contract.md#the-provider-contract):
# what turns one event of the subsystem into a call of a service script, and the
# script's answer into { code, message, data }. written once for every
# provider; the lambda_function.py of a provider sub-project only says which
# script it is and what the script is handed:
#
#   from service_provider_util import provider_build
#   from livestream_service import Livestream          # class Livestream(Service): expose + @api methods
#   def resource_make(): return {"db": ..., ...}        # the adapters of the platform, made once
#   lambda_handler = provider_build(Livestream, resource_make)
#
# A SCRIPT IS A SCRIPT OF THE SERVICE LAYER OF REACT-DOC: the class a desk
# loads from the folder of a template (service_define.py of react-doc:
# Service, @api, param, returns, ServiceError), declared the same way. what it
# is handed on a cloud is its context with a little more (ProviderContext):
# the account that holds the instance, the account behind the call, the
# resources of the platform. one object of the class is made per event and
# keeps nothing between events: what an instance holds is kept by the script
# in what resource_make() gave it, under (owner user id, service id).
#
# START READING HERE: ServiceProvider.handle(), what one event goes through.
#
#   { kind: "service", op: "expose" }                    -> { expose, config }
#   { kind: "service", op: "hook", hook, instance, caller, timeZone }
#       -> on_create / start / stop / on_destroy of the script, as that instance
#   { kind: "service", op: "api", api, params, instance, caller, timeZone, jobId? }
#       -> the method of that name, with the parameters as keywords; its
#          return value is the data of the answer
#   { kind: "service", op: "health", instance, caller, timeZone }
#       -> health() of the script when it has one: { health, message, resourceList }
#
# every answer is one json object { code, message, data }. a script refuses
# with ServiceError(code, message, data); anything else it raises is -1 with
# its type (the traceback is printed). handle() never raises.
#
# the subsystem has checked who calls and what is sent (the caller kinds of the
# api, its parameters against the declaration): a provider is reached by the
# subsystem alone (on aws: only its roles may invoke the function), and trusts
# the instance and the caller of an event.
#
# standalone: the standard library, the standalone modules of this folder
# (id_util.py, time_text_util.py) and service_define.py of react-doc, all
# imported by their top level names, as a lambda has them. the ensure script
# of a provider zips them in beside its backend. on this machine a script makes
# them importable first: aws_utils.remote_local_util puts this folder on the
# path, service_register_util.service_define_load loads react-doc's file as
# the module "service_define" (/_doc_page_service/service_store_local.py does both).

import inspect
import json
import os
import time
import traceback
from pathlib import Path

from id_util import id_generate, id_ms48_generate
from service_define import (
    HOOK_METHOD_BY_NAME,
    ServiceCaller,
    ServiceContext,
    ServiceError,
    api_param_dict_build,
    expose_build,
    value_type_is,
)
from time_text_util import time_text_get, time_zone_parse

PATH_SERVICE_PROVIDER_UTIL = Path(__file__).resolve()

EVENT_KIND_SERVICE = "service"
OP_EXPOSE = "expose"
OP_HOOK = "hook"
OP_API = "api"
OP_HEALTH = "health"

# the hooks the subsystem sends (run of a resident service has no place on a cloud: nothing runs between events)
HOOK_NAME_LIST = ["onCreate", "onStart", "onStop", "onDestroy"]
HEALTH_LIST = ["healthy", "degraded", "unhealthy"]

# the api function of the subsystem a provider asks at the door between subsystems (subsystem_call_lambda_make)
ENV_FUNCTION_SUBSYSTEM = "FUNCTION_SUBSYSTEM"
PATH_API_CALL = "/api/call"

CODE_FAILURE = -1
CODE_NOT_FOUND = -3
CODE_NOT_READY = -4


class ProviderContext(ServiceContext):
    """what a script is handed on a cloud: the context of the service layer
    (service_id, name, kind, template, config, dependency_list, caller,
    infra(), service_call(), log(), health_set()), and:

    owner            { userId, userName }: the account that holds the instance
    resource         what resource_make() of the provider answered, {} when none
    time_ms          the time of the event (unix ms)
    zone_min         the zone of the reader of the answer, in minutes (0 when
                     the event names none)
    time_text(ms)    a time as an answer carries it: "20261207_10300000+09"
    id_make()        an ms_48 id; id_random_make(): 16 random characters
    caller           the ServiceCaller of the event: kind (page, service,
                     subsystem, public), user ({ userId, userName, roleList }, None
                     for public and subsystem), service_id (the calling instance,
                     for kind service), client_instance_id

    config is the config of the instance as the subsystem sent it, with the
    defaults of configDefineList for the keys the event lacks. a script reads
    the account of a call from caller.user, never from its parameters."""

    def __init__(self, provider, instance, time_ms, zone_min, expose):
        owner = instance.get("owner") or {}
        super().__init__(
            str(instance.get("serviceId") or ""),
            str(instance.get("name") or ""),
            provider.dir_path,
            dict(instance.get("template") or {}),
            config_fill(instance.get("config"), expose),
            runtime=ProviderRuntime(provider, self),
            kind=str(instance.get("kind") or ("infra" if expose.get("infra") else "app")),
            dependency_list=instance.get("dependencyList") if isinstance(instance.get("dependencyList"), list) else expose["dependencyList"],
            is_dependency_dynamic_allowed=False,
            origin={"kind": "provider", "alias": "", "dir": ""},
        )
        self.owner = {"userId": str(owner.get("userId") or ""), "userName": str(owner.get("userName") or "")}
        self.resource = provider.resource_get()
        self.is_enabled = instance.get("isEnabled", True) is not False
        self.time_ms = int(time_ms)
        self.zone_min = int(zone_min)
        self._provider = provider

    def time_text(self, time_ms):
        return time_text_get(int(time_ms), self.zone_min) if time_ms else ""

    def id_make(self):
        return id_ms48_generate()

    def id_random_make(self):
        return id_generate()


class ProviderRuntime:
    """what the context of the service layer asks its runtime for, on a
    cloud: the calls of other instances go to the subsystem at the door between
    subsystems (subsystem_call), as the instance of the event, for the account
    the call began with; a log record goes to the output of the function."""

    def __init__(self, provider, context):
        self.provider = provider
        self.context = context
        self.kernel_log = self

    # ServiceContext.log
    def write(self, level, feature, message, data, principal):
        print(json.dumps({"level": level, "feature": feature, "message": message, "data": data, "principal": principal}, ensure_ascii=False, default=str))

    def instance_dependency_added(self, service_id, item):
        """a dependency is never added while a provider runs: the list of an instance is the subsystem's."""

    def subsystem_ask(self, args, path=PATH_API_CALL, method="POST"):
        if self.provider.subsystem_call is None:
            return {"code": CODE_NOT_READY, "message": "this provider was given no way to the subsystem: it cannot call other services", "data": {"reason": "subsystemUnreachable"}}
        answer = self.provider.subsystem_call(self.context.owner["userId"], args, path, method)
        if not isinstance(answer, dict) or not isinstance(answer.get("code"), int):
            return {"code": CODE_NOT_READY, "message": "the subsystem did not answer", "data": {"reason": "subsystemUnreachable"}}
        return answer

    # ServiceContext.service_call, through an InfraClient too
    def api_call(self, target, api, params, caller):
        caller_event = self.context.caller
        return self.subsystem_ask({
            "target": target, "api": api, "params": params or {},
            # the instance that calls, the instances the call passed through, and the account it began with
            "caller": {"serviceId": caller.service_id, "chain": list(caller.chain), "user": caller_event.user if caller_event is not None else None},
        })

    # ServiceContext.service_job_get
    def job_get(self, service_id, job_id):
        answer = self.subsystem_ask({"serviceId": service_id, "jobId": job_id}, "/job/get", "GET")
        if answer["code"] != 0:
            raise ServiceError(answer["code"], answer.get("message", ""), answer.get("data"))
        return answer["data"]["job"]

    # ServiceContext.service_resolve
    def target_resolve(self, target, caller):
        answer = self.subsystem_ask(dict(target), "/instance/resolve", "GET")
        if answer["code"] != 0:
            raise ServiceError(answer["code"], answer.get("message", ""), answer.get("data"))
        return InstanceResolved(answer["data"]["instance"])


class InstanceResolved:
    """the instance a target resolves to, as the subsystem lists it."""

    def __init__(self, info):
        self.info = info

    def info_get(self):
        return dict(self.info)


class JobCurrent:
    """the job of an async api while it runs: its progress is the script's to
    set (context.job_progress_set), and is not reported before the job ends."""

    def __init__(self, job_id):
        self.job_id = job_id
        self.progress = 0.0
        self.progress_message = ""


class ServiceProvider:
    """one script behind the provider contract.

    service_class    the class of the script (a Service of service_define.py)
    resource_make()  -> what every script object is handed as context.resource
                     (the adapters of the platform); called once, kept
    subsystem_call(user_id, args, path="/api/call", method="POST") -> answer
                     how the script reaches the subsystem at the door between
                     subsystems, as an instance of the account user_id; None
                     for a provider that calls no other service
    time_ms_get()    the clock (a test sets its own)"""

    def __init__(self, service_class, resource_make=None, subsystem_call=None, time_ms_get=None):
        self.service_class = service_class
        self.resource_make = resource_make
        self.subsystem_call = subsystem_call
        self.time_ms_get = time_ms_get or (lambda: int(time.time() * 1000))
        try:
            self.dir_path = os.path.dirname(os.path.abspath(inspect.getfile(service_class)))
        except (TypeError, OSError):
            self.dir_path = ""
        self._expose = None
        self._resource = None
        self._is_resource_made = False

    def expose_get(self):
        """the declaration of the script, normalized as on a desk
        (service_define.expose_build) and plain json; raises for one that
        does not read."""
        if self._expose is None:
            expose = expose_build(self.service_class, f"service {self.service_class.__name__}", self.dir_path)
            self._expose = json.loads(json.dumps(expose))
        return self._expose

    def config_initial_get(self):
        """the config a new instance starts with: the defaults of
        configDefineList, with config_initial of the class over them when it
        has one."""
        config = config_fill(getattr(self.service_class, "config_initial", None), self.expose_get())
        return json.loads(json.dumps(config))

    def resource_get(self):
        if not self._is_resource_made:
            self._resource = (self.resource_make() if self.resource_make is not None else None) or {}
            self._is_resource_made = True
        return self._resource

    # ============================================================== an event

    def handle(self, event):
        """one event of the provider contract -> { code, message?, data? }."""
        try:
            return {"code": 0, "data": self.event_run(event)}
        except ServiceError as error:
            answer = {"code": int(error.code), "message": str(error.message)}
            if getattr(error, "data", None) is not None:
                answer["data"] = error.data
            return answer
        except Exception as error:  # a failure of the script or of the frame, not of the request
            traceback.print_exc()
            return {"code": CODE_FAILURE, "message": f"the service failed: {type(error).__name__}"}

    def event_run(self, event):
        if not isinstance(event, dict) or event.get("kind") != EVENT_KIND_SERVICE:
            raise ServiceError(CODE_FAILURE, 'an event of the subsystem is { kind: "service", op, ... }')
        op = event.get("op")
        if op == OP_EXPOSE:
            return {"expose": self.expose_get(), "config": self.config_initial_get()}
        if op not in (OP_HOOK, OP_API, OP_HEALTH):
            raise ServiceError(CODE_FAILURE, f"no such op: {op}")
        instance = event.get("instance")
        if not isinstance(instance, dict) or not instance.get("serviceId"):
            raise ServiceError(CODE_FAILURE, "the event names no instance")
        job = JobCurrent(str(event["jobId"])) if event.get("jobId") else None
        service = self.service_make(instance, caller_read(event.get("caller")), event.get("timeZone"), job=job)
        if op == OP_HOOK:
            return self.hook_run(service, event.get("hook"))
        if op == OP_HEALTH:
            return self.health_run(service)
        return self.api_run(service, event.get("api"), event.get("params"))

    def service_make(self, instance, caller=None, time_zone=None, job=None):
        """the script object of an instance. instance: as an event carries it,
        or as little as { serviceId, owner: { userId } } (a schedule of the
        provider itself, which knows only what it kept): the rest has its
        defaults. caller: a ServiceCaller, the subsystem when absent."""
        zone_min = time_zone_parse(time_zone) if isinstance(time_zone, str) else None
        context = ProviderContext(self, instance, self.time_ms_get(), zone_min or 0, self.expose_get())
        context.call_enter(caller if caller is not None else ServiceCaller("kernel"), job)
        return self.service_class(context)

    def hook_run(self, service, hook):
        if hook not in HOOK_NAME_LIST:
            raise ServiceError(CODE_FAILURE, f"no such hook: {hook}")
        getattr(service, HOOK_METHOD_BY_NAME[hook])()
        return {}

    def api_run(self, service, api_name, params):
        api_define = next((one for one in self.expose_get()["apiList"] if one["name"] == api_name), None)
        if api_define is None:
            raise ServiceError(CODE_NOT_FOUND, f"the service has no api {api_name}")
        data = getattr(service, api_name)(**api_param_dict_build(api_define, params))
        # an answer a page cannot read is a failure of the api
        json.dumps(data)
        return data

    def health_run(self, service):
        """what the instance says of itself: health() of the script when it
        has one ({ health, message, resourceList }), else healthy. what the
        script set through context.health_set stands where health() says
        nothing."""
        method = getattr(service, "health", None)
        value = method() if callable(method) and getattr(method, "__service_api__", None) is None else {}
        value = value if isinstance(value, dict) else {}
        context = service.context
        health = value.get("health") or context.health_reported or "healthy"
        if health not in HEALTH_LIST:
            raise ServiceError(CODE_FAILURE, f"health is one of {', '.join(HEALTH_LIST)}")
        resource_list = value.get("resourceList") or []
        json.dumps(resource_list)
        return {"health": health, "message": str(value.get("message") or context.health_reported_message or ""), "resourceList": resource_list}


# -------------------------------------------------------------------- lambda


def subsystem_call_lambda_make(function_name=None, lambda_client=None):
    """how a provider in lambda asks the subsystem: its api function invoked at
    the door between subsystems (lambda_door_util.peer_invoke), named by the
    environment FUNCTION_SUBSYSTEM. None when no function is named: a provider
    that calls no other service needs none."""
    function_name = function_name or os.environ.get(ENV_FUNCTION_SUBSYSTEM)
    if not function_name:
        return None
    import boto3
    from lambda_door_util import peer_invoke

    client = lambda_client or boto3.client("lambda")
    return lambda user_id, args, path=PATH_API_CALL, method="POST": peer_invoke(client, function_name, user_id, method, path, args)


def provider_build(service_class, resource_make=None, event_other=None, subsystem_call_make=None):
    """-> the handler of a lambda over one script. the provider is made on
    the first event of an execution environment and kept; made then and not
    when the module is loaded, so a failure of it is answered in the response
    format like any other.
    event_other(event, provider) -> answer | None: events that are not the
    subsystem's (a schedule of the provider itself); None: not mine.
    subsystem_call_make() -> subsystem_call | None; when absent the one of lambda
    (subsystem_call_lambda_make)."""
    state = {"provider": None}

    def provider_get():
        if state["provider"] is None:
            subsystem_call = (subsystem_call_make or subsystem_call_lambda_make)()
            state["provider"] = ServiceProvider(service_class, resource_make, subsystem_call)
        return state["provider"]

    def lambda_handler(event, context):
        try:
            provider = provider_get()
            if event_other is not None and not (isinstance(event, dict) and event.get("kind") == EVENT_KIND_SERVICE):
                answer = event_other(event, provider)
                if answer is not None:
                    return answer
            return provider.handle(event)
        except Exception as error:  # the provider could not be made, or an event of its own failed
            traceback.print_exc()
            return {"code": CODE_FAILURE, "message": f"the provider failed: {type(error).__name__}"}

    return lambda_handler


# -------------------------------------------------------------------- pieces


def caller_read(value):
    """the caller of an event as the script reads it."""
    if not isinstance(value, dict):
        return ServiceCaller("kernel")
    return ServiceCaller(
        str(value.get("kind") or "kernel"),
        service_id=str(value.get("serviceId") or ""),
        chain=[str(one) for one in value.get("chain") or []],
        user=value.get("user") if isinstance(value.get("user"), dict) else None,
        client_instance_id=str(value.get("clientInstanceId") or ""),
    )


def config_fill(config, expose):
    """a config with the defaults of configDefineList for the keys it lacks;
    keys the script does not declare are kept. a key of another type than
    declared raises ServiceError -1."""
    result = dict(config) if isinstance(config, dict) else {}
    for define in expose["configDefineList"]:
        key = define["key"]
        if key not in result or result[key] is None:
            result[key] = define["default"]
        elif not value_type_is(result[key], define["type"]):
            raise ServiceError(CODE_FAILURE, f"config.{key} must be of type {define['type']}")
    return result
