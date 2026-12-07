# how the sub-project of a provider registers its service template at the
# backend service subsystem of the deployment (/_doc_page_service;
# @react-doc/backend_remote/service/doc/remote-service-contract.md#the-maintenance-door),
# and how its scripts find service_define.py of react-doc, which a service
# script is declared with. for scripts only, and not exported by the package:
#
#   from aws_utils.service_register_util import template_register, template_get, ...
#
#   template_register(config, subsystem_gen, provider_function_name, provider_role_arn_or_none, template, use)
#     three steps, each an ensure:
#       1. the roles of the subsystem (its api function, its worker) may invoke the PROVIDER
#          function: a permission on the provider's own function. the subsystem has no
#          statement naming a provider, so a new provider changes nothing of the subsystem
#       2. when the provider calls the subsystem (an infra service by its name, another
#          instance): its role may invoke the api function of the subsystem, the door
#          between subsystems. left out for provider_role_arn_or_none None
#       3. the template registered at the maintenance door of the subsystem. the subsystem asks
#          the provider what it exposes, so the function must be deployed first
#     template   { name, kind?, description?, config?, provision?, note? }
#     use        { audience, nameList, roleList, instanceCountMax }: who may make an instance.
#                applied ONLY when the template is new: registering again never
#                overwrites who may use it (template_use_set changes it)
#     -> what the subsystem answered: { template, isNew, isVersionNew }. SystemExit with the
#        subsystem's message when it refused
#   template_get(config, subsystem_gen, template_name)        the template as the subsystem holds it
#   template_use_set(config, subsystem_gen, template_name, use)
#   template_remove(config, subsystem_gen, template_name)     its instances stay listed (-4 templateGone)
#
#   subsystem_gen   what the ensure script of /_doc_page_service recorded under the key
#                doc_page_service of its config_gen.yaml: api_function, api_role_arn,
#                worker_role_arn (and api_endpoint, for whoever names the subsystem to a page)
#
#   service_define_path_get(dir_react_doc)   the file, for the zip of a lambda
#   service_define_load(dir_react_doc)       the module importable as "service_define" on this
#                                            machine, as a lambda has it (loaded by its path:
#                                            nothing else of that folder comes onto the path)

import importlib.util
import json
import re
import sys
import time
from pathlib import Path

from aws_utils import aws_client_make, maintain_invoke, step_try

SERVICE_DEFINE_MODULE_NAME = "service_define"
STATEMENT_ID_SUBSYSTEM_API = "service-subsystem-api"
STATEMENT_ID_SUBSYSTEM_WORKER = "service-subsystem-worker"
STATEMENT_ID_PROVIDER_PREFIX = "service-provider-"
# a permission a function was just given holds within seconds: the registration is asked again meanwhile
REGISTER_TRY_SEC = 60
REGISTER_TRY_INTERVAL_SEC = 4
REASON_PROVIDER_UNREACHABLE = "providerUnreachable"


# --------------------------------------------------------- service_define.py


def service_define_path_get(dir_react_doc):
    path = Path(dir_react_doc) / "main" / "service-backend" / "service_define.py"
    if not path.exists():
        raise SystemExit(f"{path} is not there: name the checkout of react-doc")
    return path


def service_define_load(dir_react_doc):
    """service_define.py of react-doc as the module "service_define" of this
    process. loaded once; a second call with another checkout keeps the first."""
    if SERVICE_DEFINE_MODULE_NAME in sys.modules:
        return sys.modules[SERVICE_DEFINE_MODULE_NAME]
    spec = importlib.util.spec_from_file_location(SERVICE_DEFINE_MODULE_NAME, str(service_define_path_get(dir_react_doc)))
    module = importlib.util.module_from_spec(spec)
    sys.modules[SERVICE_DEFINE_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(SERVICE_DEFINE_MODULE_NAME, None)
        raise
    return module


# --------------------------------------------------------------- permissions


def role_invoke_permission_ensure(lambda_client, function_name, statement_id, role_arn, label):
    """a role of this aws account may invoke the function: one statement of
    the function's own policy, named statement_id. one of that id for another
    role (a role made again has another identity) is replaced, and one of
    another id for the same role (a statement named otherwise before) is
    removed: the role is let in once, by this statement."""
    try:
        policy = json.loads(lambda_client.get_policy(FunctionName=function_name)["Policy"])
    except lambda_client.exceptions.ResourceNotFoundException:
        policy = {}
    for other in policy.get("Statement", []):
        principal = other.get("Principal")
        if other.get("Sid") != statement_id and isinstance(principal, dict) and principal.get("AWS") == role_arn and other.get("Action") == "lambda:InvokeFunction":
            lambda_client.remove_permission(FunctionName=function_name, StatementId=other["Sid"])
            print(f"lambda invoke permission {other['Sid']} for the same role removed: {statement_id} lets it in")
    statement = next((one for one in policy.get("Statement", []) if one.get("Sid") == statement_id), None)
    if statement is not None:
        principal = statement.get("Principal")
        if isinstance(principal, dict) and principal.get("AWS") == role_arn and statement.get("Action") == "lambda:InvokeFunction":
            print(f"lambda invoke permission already exists for {label} ({statement_id}), ok")
            return
        lambda_client.remove_permission(FunctionName=function_name, StatementId=statement_id)
    lambda_client.add_permission(FunctionName=function_name, StatementId=statement_id, Action="lambda:InvokeFunction", Principal=role_arn)
    print(f"lambda invoke permission {'replaced' if statement is not None else 'added'} for {label} ({statement_id})")


def role_invoke_permission_remove(lambda_client, function_name, statement_id):
    try:
        lambda_client.remove_permission(FunctionName=function_name, StatementId=statement_id)
        print(f"lambda invoke permission removed ({statement_id})")
    except lambda_client.exceptions.ResourceNotFoundException:
        pass


def provider_statement_id(provider_role_arn):
    """the id of the statement of the subsystem's api function that lets one provider role in."""
    name = re.sub(r"[^A-Za-z0-9_-]", "-", provider_role_arn.rsplit("/", 1)[-1])
    return f"{STATEMENT_ID_PROVIDER_PREFIX}{name}"[:100]


def subsystem_gen_check(subsystem_gen):
    key_missing_list = [key for key in ("api_function", "api_role_arn", "worker_role_arn") if not (subsystem_gen or {}).get(key)]
    if key_missing_list:
        raise SystemExit(f"the config_gen.yaml of /_doc_page_service has no {', '.join(key_missing_list)}: run its ensure_architect.py first")


def provider_permission_ensure(lambda_client, subsystem_gen, provider_function_name, provider_role_arn_or_none):
    """steps 1 and 2 of template_register: who may invoke whom."""
    for statement_id, role_arn, label in (
        (STATEMENT_ID_SUBSYSTEM_API, subsystem_gen["api_role_arn"], "the api function of the backend service subsystem"),
        (STATEMENT_ID_SUBSYSTEM_WORKER, subsystem_gen["worker_role_arn"], "the worker of the backend service subsystem"),
    ):
        step_try(
            f"{label} may invoke the provider {provider_function_name} (without it the subsystem answers -4 providerUnreachable)",
            role_invoke_permission_ensure, lambda_client, provider_function_name, statement_id, role_arn, label,
        )
    if provider_role_arn_or_none:
        step_try(
            f"the provider may invoke the api function of the subsystem {subsystem_gen['api_function']} (the door between subsystems: without it the service calls no other service)",
            role_invoke_permission_ensure, lambda_client, subsystem_gen["api_function"], provider_statement_id(provider_role_arn_or_none), provider_role_arn_or_none, f"the provider {provider_function_name}",
        )


# ---------------------------------------------------------------- templates


def subsystem_maintain(config, subsystem_gen, method, path, args=None, lambda_client=None):
    """one route of the subsystem at its maintenance door -> its answer { code, message, data }."""
    subsystem_gen_check(subsystem_gen)
    return maintain_invoke(lambda_client or aws_client_make(config, "lambda"), subsystem_gen["api_function"], "", method, path, args or {})


def subsystem_maintain_data(config, subsystem_gen, method, path, args=None, lambda_client=None):
    answer = subsystem_maintain(config, subsystem_gen, method, path, args, lambda_client)
    if answer.get("code") != 0:
        raise SystemExit(f"the backend service subsystem refused {method} {path} ({answer.get('code')}): {answer.get('message')}")
    return answer["data"]


def template_register(config, subsystem_gen, provider_function_name, provider_role_arn_or_none, template, use):
    """a provider registered at the subsystem (the top of this file)."""
    subsystem_gen_check(subsystem_gen)
    lambda_client = aws_client_make(config, "lambda")
    provider_permission_ensure(lambda_client, subsystem_gen, provider_function_name, provider_role_arn_or_none)
    args = {"template": dict(template), "provider": {"kind": "lambda", "functionName": provider_function_name}}
    if use is not None:
        args["use"] = dict(use)
    time_end = time.time() + REGISTER_TRY_SEC
    while True:
        answer = subsystem_maintain(config, subsystem_gen, "POST", "/maintain/template/register", args, lambda_client)
        is_unreachable = answer.get("code") == -4 and (answer.get("data") or {}).get("reason") == REASON_PROVIDER_UNREACHABLE
        if not is_unreachable or time.time() > time_end:
            break
        # the permission of a moment ago does not hold yet
        print(f"  the subsystem did not reach the provider yet ({answer.get('message')}): asked again")
        time.sleep(REGISTER_TRY_INTERVAL_SEC)
    if answer.get("code") != 0:
        raise SystemExit(f"the backend service subsystem refused the template {template.get('name')} ({answer.get('code')}): {answer.get('message')}")
    data = answer["data"]
    made = data["template"]
    state = "new" if data["isNew"] else ("a new version" if data["isVersionNew"] else "unchanged")
    use_made = made["use"]
    print(
        f"template {made['name']} ({made['templateId']}) registered: {state}; version {made['versionId']}, "
        f"{len(made['expose']['apiList'])} api(s), mode {made['expose']['instance']['mode']}; "
        f"who may use it: {use_made['audience']}"
        + (f" ({', '.join(use_made['roleList'] + use_made['nameList'])})" if use_made["audience"] == "member" else "")
        + f", {use_made['instanceCountMax']} instance(s) each"
    )
    return data


def template_get(config, subsystem_gen, template_name):
    """the template as the subsystem holds it (with who is listed, where it is
    asked, how many instances every account holds of it); None when it has none of that name."""
    answer = subsystem_maintain(config, subsystem_gen, "GET", "/maintain/template/get", {"templateName": template_name})
    if answer.get("code") == -3:
        return None
    if answer.get("code") != 0:
        raise SystemExit(f"the backend service subsystem refused ({answer.get('code')}): {answer.get('message')}")
    return answer["data"]["template"]


def template_use_set(config, subsystem_gen, template_name, use):
    """who may make an instance of the template, and how many -> the template."""
    return subsystem_maintain_data(config, subsystem_gen, "POST", "/maintain/template/use/set", {"templateName": template_name, "use": dict(use)})["template"]


def template_remove(config, subsystem_gen, template_name, provider_function_name=None, provider_role_arn_or_none=None):
    """the template taken out of the registry -> { templateId, instanceCount },
    None when the subsystem has none of that name. its instances stay listed.
    with the names of the provider, the permissions template_register made are
    taken back too."""
    answer = subsystem_maintain(config, subsystem_gen, "POST", "/maintain/template/remove", {"templateName": template_name})
    if answer.get("code") not in (0, -3):
        raise SystemExit(f"the backend service subsystem refused ({answer.get('code')}): {answer.get('message')}")
    lambda_client = aws_client_make(config, "lambda")
    if provider_function_name:
        for statement_id in (STATEMENT_ID_SUBSYSTEM_API, STATEMENT_ID_SUBSYSTEM_WORKER):
            step_try(f"the permission {statement_id} of the provider {provider_function_name} removed", role_invoke_permission_remove, lambda_client, provider_function_name, statement_id)
    if provider_role_arn_or_none:
        step_try("the permission of the provider at the subsystem removed", role_invoke_permission_remove, lambda_client, subsystem_gen["api_function"], provider_statement_id(provider_role_arn_or_none))
    if answer.get("code") == -3:
        print(f"the subsystem has no template {template_name}")
        return None
    print(f"template {template_name} removed from the registry; {answer['data']['instanceCount']} instance(s) of it stay listed")
    return answer["data"]
