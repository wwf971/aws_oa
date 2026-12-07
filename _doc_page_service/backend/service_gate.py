# how the backend service subsystem asks a provider: one event sent, one answer
# { code, message, data } back, whatever happens on the way. where a provider
# is asked is its BINDING, kept in the row of its template; the kinds of
# bindings are the platform's, and they are here, at the edge of the subsystem
# (service_subsystem.py knows only invoke() and binding_read()).
#
#   { kind: "lambda", functionName }   on aws: the function of a provider sub-project, invoked and
#                                      waited for. who may invoke it is said by the provider itself
#                                      (a permission on its function for the roles of the subsystem)
#   { kind: "local", name }            a subsystem on this machine: a callable registered under a name
#                                      (local_register), for a test and a local server
#
# invoke() never raises. what goes wrong on the way is an answer of the contract:
#   -4 { reason: providerUnreachable }   the provider is not there, may not be asked, or failed as a whole
#   -6                                   it did not answer in time
#
# boto3 is used by the lambda kind only, with clients it is handed.

import json
import traceback

BINDING_KIND_LAMBDA = "lambda"
BINDING_KIND_LOCAL = "local"

CODE_NOT_READY = -4
CODE_TIMEOUT = -6
REASON_PROVIDER_UNREACHABLE = "providerUnreachable"

NAME_LENGTH_MAX = 200


def unreachable_answer(message):
    return {"code": CODE_NOT_READY, "message": message, "data": {"reason": REASON_PROVIDER_UNREACHABLE}}


class ProviderGate:
    """lambda_client: a boto3 client of lambda whose read timeout is a little
    over what a call may take; lambda_client_job: one that waits as long as a
    job may take (the worker function). without them the gate knows local
    providers only."""

    def __init__(self, lambda_client=None, lambda_client_job=None):
        self.lambda_client = lambda_client
        self.lambda_client_job = lambda_client_job or lambda_client
        self.local_by_name = {}

    @property
    def kind_list(self):
        return ([BINDING_KIND_LAMBDA] if self.lambda_client is not None else []) + [BINDING_KIND_LOCAL]

    def local_register(self, name, handle):
        """a provider of this machine: handle(event) -> answer (ServiceProvider.handle)."""
        self.local_by_name[name] = handle

    def binding_read(self, value):
        """the binding of a registration, checked -> what is kept; ValueError
        for one this gate cannot ask."""
        if not isinstance(value, dict) or value.get("kind") not in self.kind_list:
            raise ValueError(f"provider is a binding {{ kind, ... }}; the kinds here are {', '.join(self.kind_list)}")
        key = "functionName" if value["kind"] == BINDING_KIND_LAMBDA else "name"
        name = value.get(key)
        if not isinstance(name, str) or not name.strip() or len(name) > NAME_LENGTH_MAX:
            raise ValueError(f"a provider of kind {value['kind']} names {key}")
        return {"kind": value["kind"], key: name.strip()}

    def invoke(self, binding, event, is_job=False):
        """one event of the provider contract -> its answer. is_job: the long
        wait of a job."""
        try:
            kind = (binding or {}).get("kind")
            if kind == BINDING_KIND_LOCAL:
                answer = self.invoke_local(binding, event)
            elif kind == BINDING_KIND_LAMBDA and self.lambda_client is not None:
                answer = self.invoke_lambda(binding, event, is_job)
            else:
                return unreachable_answer(f"the subsystem has no way to a provider of kind {kind}")
        except Exception as error:  # nothing of the way to a provider leaves as an exception
            traceback.print_exc()
            return unreachable_answer(f"the provider could not be asked: {type(error).__name__}")
        if not isinstance(answer, dict) or not isinstance(answer.get("code"), int) or isinstance(answer.get("code"), bool):
            return unreachable_answer("the provider did not answer in the response format")
        return answer

    def invoke_local(self, binding, event):
        handle = self.local_by_name.get(binding.get("name"))
        if handle is None:
            return unreachable_answer(f"no provider is registered on this machine under the name {binding.get('name')}")
        # a provider sees an event as a function would: plain json, never an object of the subsystem
        return handle(json.loads(json.dumps(event)))

    def invoke_lambda(self, binding, event, is_job):
        client = self.lambda_client_job if is_job else self.lambda_client
        try:
            answer = client.invoke(
                FunctionName=binding["functionName"], InvocationType="RequestResponse",
                Payload=json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            )
        except Exception as error:
            name = type(error).__name__
            if "Timeout" in name:
                return {"code": CODE_TIMEOUT, "message": "the provider did not answer in time"}
            # not found, not allowed, throttled: said by the name of the error, never by its text (it names the function)
            code = ((getattr(error, "response", None) or {}).get("Error") or {}).get("Code") or name
            print(f"provider {binding['functionName']} not asked: {code}: {error}")
            return unreachable_answer(f"the provider could not be asked ({code})")
        payload = json.loads(answer["Payload"].read() or b"null")
        if answer.get("FunctionError"):
            text = json.dumps(payload)[:300]
            print(f"provider {binding['functionName']} failed: {text}")
            if "timed out" in text:
                return {"code": CODE_TIMEOUT, "message": "the provider did not answer in time"}
            return unreachable_answer("the provider failed before it answered")
        return payload
