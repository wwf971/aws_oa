# the test of the backend service subsystem on this machine, without aws.
#
#   python3 test.py            the default item: local (everything below)
#   python3 test.py local      the whole subsystem (backend/service_subsystem.py) over a table in
#                              memory (service_store_local.py), with sample services written as
#                              a provider writes one (service_sample.py: scripts of the service
#                              layer of react-doc behind the frame of a provider):
#                                access       who is served, the doors
#                                register     a template registered, a new version, what does not read
#                                use          the audience of a template, allowances, how many, single
#                                instance     made, changed, disabled, removed; the hooks of its provider
#                                call         targets, who may call, parameters, what a script sees
#                                public       an api answered to anybody
#                                job          an async api
#                                infra        an infra service by its name: provisioned, routed, what a
#                                             service keeps there; the door between subsystems
#                                gone         a template removed: its instances stay
#                                maintain     the listings of the maintenance door, an account removed
#                                frame        the frame of a provider alone
#   python3 test.py infra      one group (any name of the list)
#   python3 test.py --clean    nothing to clean: this test makes nothing on aws
#
# the deployed subsystem is checked by check_deploy.py: over https, with a
# throwaway account of the user pool and a throwaway provider function.

import argparse
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))
sys.path.insert(0, str(DIR_SELF))

from aws_utils import TestFail, check, check_count, step
from service_store_local import (
    USER_ID_LOCAL,
    QueueRunner,
    claims_local_build,
    subsystem_call_local_make,
    subsystem_local_make,
    user_local_build,
)

from service_sample import SAMPLE_CLASS_BY_NAME, TodoList, sample_provider_make, sample_resource_make  # noqa: E402  after the store: it imports service_define

from service_define import Service, api  # noqa: E402
from service_provider_util import ServiceProvider  # noqa: E402

USER_ID_OTHER = "local0000other00"
ROLE_SYSTEM = "doc-page-manage"
ROLE_PRODUCT = "product-sample"
TIME_NOW_MS = 1796607000000  # 2026-12-07 10:30:00 +09


class Client:
    """requests of one account, as a page sends them."""

    def __init__(self, subsystem, claims):
        self.subsystem = subsystem
        self.claims = claims

    def call(self, method, path, args=None, header_dict=None):
        args = args or {}
        _http_status, answer = self.subsystem.request(method, path, args if method == "GET" else {}, args if method == "POST" else {}, self.claims, header_dict or {})
        if set(answer) - {"code", "message", "data"}:
            raise TestFail(f"an answer has another key than code, message, data: {sorted(answer)}")
        return answer

    def get(self, path, args=None):
        return self.call("GET", path, args)

    def post(self, path, args=None):
        return self.call("POST", path, args)

    def data(self, method, path, args=None):
        answer = self.call(method, path, args)
        if answer["code"] != 0:
            raise TestFail(f"{method} {path} answered {answer['code']}: {answer.get('message')}")
        return answer["data"]

    def api(self, target, api_name, params=None):
        """POST /api/call -> the answer of the route."""
        return self.post("/api/call", {"target": target, "api": api_name, "params": params or {}})

    def api_data(self, target, api_name, params=None):
        return self.data("POST", "/api/call", {"target": target, "api": api_name, "params": params or {}})


class Bench:
    """what one group of the test stands on: a subsystem in memory, the sample
    providers registered at it, two accounts."""

    def __init__(self, sample_name_list=(), use=None):
        self.user_by_id = {
            USER_ID_LOCAL: user_local_build(email="ada@example.com", username="ada"),
            USER_ID_OTHER: user_local_build(USER_ID_OTHER, email="bob@example.com", username="bob"),
        }
        self.runner = QueueRunner()
        # the clock of the subsystem and of the providers: it stands still until a test moves it
        # (tick), so what is made one after the other has a time of its own where the order matters
        self.time_ms = TIME_NOW_MS
        self.subsystem, self.db = subsystem_local_make(
            runner=self.runner, user_get=lambda claims: dict(self.user_by_id[claims["userId"]]), time_ms_get=lambda: self.time_ms,
        )
        self.resource = sample_resource_make()
        self.client = Client(self.subsystem, claims_local_build())
        self.other = Client(self.subsystem, claims_local_build(USER_ID_OTHER))
        self.template_by_name = {}
        for name in sample_name_list:
            self.register(name, use=use if use is not None else {"audience": "account"})

    def tick(self, second=1):
        self.time_ms += second * 1000

    def maintain(self, method, path, args=None, user_id=""):
        _status, answer = self.subsystem.request_as(user_id, method, path, args or {})
        if set(answer) - {"code", "message", "data"}:
            raise TestFail(f"an answer of the maintenance door has another key: {sorted(answer)}")
        return answer

    def maintain_data(self, method, path, args=None, user_id=""):
        answer = self.maintain(method, path, args, user_id)
        if answer["code"] != 0:
            raise TestFail(f"maintain {method} {path} answered {answer['code']}: {answer.get('message')}")
        return answer["data"]

    def provider_make(self, name, service_class=None):
        if service_class is None:
            return sample_provider_make(name, self.resource, subsystem_call_local_make(self.subsystem), lambda: self.time_ms)
        return ServiceProvider(service_class, lambda: self.resource, subsystem_call_local_make(self.subsystem), lambda: self.time_ms)

    def register(self, name, use=None, template=None, service_class=None):
        """a sample registered under its name -> the answer of the registration."""
        self.subsystem.provider_gate.local_register(name, self.provider_make(name, service_class).handle)
        args = {"template": dict({"name": name}, **(template or {})), "provider": {"kind": "local", "name": name}}
        if use is not None:
            args["use"] = use
        made = self.maintain_data("POST", "/maintain/template/register", args)
        self.template_by_name[name] = made["template"]
        self.tick()
        return made

    def hook_list(self, service_id):
        return [hook for one, hook in self.resource["hookList"] if one == service_id]


# ------------------------------------------------------------------- access


def test_access():
    step("access: who the subsystem serves, and its doors")
    bench = Bench()
    subsystem, client = bench.subsystem, bench.client
    status = client.get("/status")
    check(status["code"] == 0 and status["data"]["service"] == "react-doc-service", "GET /status is answered without a token")
    check(status["data"]["access"]["use"] == [{"role": "", "isMfaRequired": False}], "it says its rules: any account signed in is served (the audience of a template decides the rest)")
    check(status["data"]["access"]["system"] == [{"role": ROLE_SYSTEM, "isMfaRequired": True}], "and who changes what other accounts find: one role, with MFA")
    check(status["data"]["subsystem"] == {"templateCount": 0, "providerKindList": ["local"]}, "and what it is: how many templates, which kinds of providers it can ask")
    http_status, answer = subsystem.request("GET", "/registry", {}, {}, None, {})
    check(http_status == 401 and answer["code"] == -7, "no token: -7")
    registry = client.data("GET", "/registry")
    check(registry["templateList"] == [] and registry["instanceList"] == [] and registry["infraList"] == [], "an account without any role is served, and starts with nothing")
    check(registry["account"] == {"userId": USER_ID_LOCAL, "userName": "Local user", "instanceCount": 0, "instanceCountByTemplate": {}}, "the registry says the account")
    bench.user_by_id[USER_ID_LOCAL]["status"] = "disabled"
    answer = client.get("/registry")
    check(answer["code"] == -8 and answer["data"]["reason"] == "accountDisabled", "a disabled account: -8 accountDisabled")
    bench.user_by_id[USER_ID_LOCAL]["status"] = "active"
    check(client.get("/nowhere")["code"] == -3, "an unknown route: -3")
    answer = client.post("/maintain/template/register", {})
    check(answer["code"] == -8 and answer["data"]["reason"] == "maintainDoorOnly", "a route of the maintenance door asked by a page: -8 maintainDoorOnly")
    http_status, answer = subsystem.request_peer(USER_ID_LOCAL, "POST", "/maintain/template/remove", {"templateName": "x"})
    check(answer["code"] == -8 and answer["data"]["reason"] == "maintainDoorOnly", "and at the door between subsystems: the same")
    http_status, answer = subsystem.request("POST", "/public/api/call", {}, {"serviceId": "w000000000a", "api": "anything"}, None, {})
    check(http_status == 404 and answer["code"] == -3, "the route answered to anybody needs no token (an instance that is none: -3)")


# ----------------------------------------------------------------- register


def test_register():
    step("register: a provider registers its template at the maintenance door")
    bench = Bench()
    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "todo-list"}, "provider": {"kind": "local", "name": "todo-list"}})
    check(answer["code"] == -4 and answer["data"]["reason"] == "providerUnreachable", "a provider that is not there: -4 providerUnreachable")
    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "todo-list"}, "provider": {"kind": "lambda", "functionName": "f"}})
    check(answer["code"] == -1, "a binding of a kind this subsystem cannot ask (lambda, on a desk): -1")
    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "Todo List"}, "provider": {"kind": "local", "name": "todo-list"}})
    check(answer["code"] == -1, "a name that is none (lower case letters, digits, - and _): -1")

    made = bench.register("todo-list", template={"description": "the todos", "note": "the first"})
    template = made["template"]
    check(made["isNew"] and made["isVersionNew"], "a new template: isNew, its first version")
    check(template["kind"] == "app" and template["infraName"] == "" and len(template["versionList"]) == 1 and template["versionList"][0]["note"] == "the first", "it is an app template, with one version and its note")
    check(template["use"] == {"audience": "none", "nameList": [], "roleList": [], "instanceCountMax": 3}, "nobody may use it yet: the audience of a new template is none")
    check(template["provider"] == {"kind": "local", "name": "todo-list"}, "the maintenance door says where it is asked")
    expose = template["expose"]
    check(expose["meta"]["label"] == "Todo list" and expose["instance"] == {"mode": "multiple"}, "its declaration is the provider's own word: the label, the mode")
    api_by_name = {one["name"]: one for one in expose["apiList"]}
    check(api_by_name["todoAdd"]["paramList"] == [{"name": "title", "description": "what is to do", "isRequired": True, "schema": {"type": "string"}}], "every api with its parameters, as a desk normalizes them")
    check(api_by_name["todoCountPublic"]["callerKindList"] == ["public", "page"] and api_by_name["todoExport"]["execution"] == "async", "who may call an api, and whether it is a job")
    check(api_by_name["todoList"]["callerKindList"] == ["page", "service", "kernel"], "an api that does not say is answered to a page, a service and the subsystem: never to anybody")
    check(template["config"] == {"titleLengthMax": 60, "isDoneShown": True}, "the initial config of an instance: the defaults of the keys it declares")
    check(expose["hookList"] == ["onCreate", "onStart", "onStop", "onDestroy"] and expose["dependencyList"] == [{"name": "store", "isRequired": True, "onUnavailable": "report"}], "its hooks and what it depends on")
    check(template["timeCreated"].endswith("+00") and len(template["timeCreated"]) == 20, f"a time is a text with its zone ({template['timeCreated']})")

    again = bench.register("todo-list", use={"audience": "account"}, template={"note": "again"})
    check(not again["isNew"] and not again["isVersionNew"] and again["template"]["versionId"] == template["versionId"], "registered again with the same declaration: no new version")
    check(again["template"]["use"]["audience"] == "none", "and who may use it is not overwritten by a registration")

    class TodoListNext(TodoList):
        expose = dict(TodoList.expose, meta=dict(TodoList.expose["meta"], version="1.1.0"))

        @api(kind="query", description="an api the first version had not")
        def todoStat(self):
            return {}

    changed = bench.register("todo-list", template={"note": "one more api", "config": {"titleLengthMax": 80}}, service_class=TodoListNext)
    check(changed["isVersionNew"] and not changed["isNew"] and changed["template"]["versionId"] != template["versionId"], "a declaration that differs is a new version")
    check([one["note"] for one in changed["template"]["versionList"]] == ["the first", "one more api"], "appended to its versions, with the note")
    check(changed["template"]["config"]["titleLengthMax"] == 80 and changed["template"]["templateId"] == template["templateId"], "the initial config as registered now; the template is the same one")

    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "todo-list", "kind": "infra"}, "provider": {"kind": "local", "name": "todo-list"}})
    check(answer["code"] == -1, "a kind the declaration contradicts (infra, for a script that provides no infra name): -1")
    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "todo-list", "provision": "auto"}, "provider": {"kind": "local", "name": "todo-list"}})
    check(answer["code"] == -1, "provision auto for an app template: -1")
    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "todo-list", "config": {"titleLengthMax": "long"}}, "provider": {"kind": "local", "name": "todo-list"}})
    check(answer["code"] == -1, "an initial config of another type than declared: -1")

    store = bench.register("store", template={"provision": "auto"})["template"]
    check(store["kind"] == "infra" and store["infraName"] == "store" and store["provision"] == "auto", "a script that provides an infra name is an infra template, here provisioned by the subsystem")

    bench.subsystem.provider_gate.local_register("broken", lambda event: {"code": 0, "data": {"expose": {"meta": {}}}})
    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "broken"}, "provider": {"kind": "local", "name": "broken"}})
    check(answer["code"] == -1 and "does not read" in answer["message"], "a declaration that does not read: -1, and nothing is kept")
    bench.subsystem.provider_gate.local_register("silent", lambda event: "not an answer")
    answer = bench.maintain("POST", "/maintain/template/register", {"template": {"name": "silent"}, "provider": {"kind": "local", "name": "silent"}})
    check(answer["code"] == -4 and answer["data"]["reason"] == "providerUnreachable", "a provider that does not answer in the response format: -4 providerUnreachable")

    listed = bench.maintain_data("GET", "/maintain/template/list")["templateList"]
    check([one["name"] for one in listed] == ["todo-list", "store"] and all(one["instanceCount"] == 0 for one in listed), "the maintenance door lists every template, with how many instances every account holds")
    got = bench.maintain_data("GET", "/maintain/template/get", {"templateName": "store"})["template"]
    check(got["templateId"] == store["templateId"] and bench.maintain("GET", "/maintain/template/get", {"templateName": "none"})["code"] == -3, "and one by its name (-3 for none)")
    check(bench.client.get("/status")["data"]["subsystem"]["templateCount"] == 2, "/status counts them")


# ---------------------------------------------------------------------- use


def test_use():
    step("use: who may make an instance of a template, and how many")
    bench = Bench(["relay", "profile"], use={"audience": "none"})
    client, other = bench.client, bench.other
    relay_id = bench.template_by_name["relay"]["templateId"]

    def use_set(name, use):
        return bench.maintain_data("POST", "/maintain/template/use/set", {"templateName": name, "use": use})["template"]

    check(client.data("GET", "/registry")["templateList"] == [], "audience none: the template is not shown to an account")
    check(client.get("/template/get", {"templateName": "relay"})["code"] == -3 and client.get("/template/openrpc", {"templateId": relay_id})["code"] == -3, "nor answered by its name or its id: -3")
    answer = client.post("/instance/create", {"templateName": "relay"})
    check(answer["code"] == -8 and answer["data"]["reason"] == "audience", "making an instance of it: -8 audience")

    bench.user_by_id[USER_ID_LOCAL]["allowance"] = {"service/relay": {"isAllowed": True}}
    listed = client.data("GET", "/template/list")["templateList"]
    check([one["name"] for one in listed] == ["relay"] and listed[0]["usage"] == {"isAllowed": True, "instanceCount": 0, "instanceCountMax": 3}, "an allowance of the account lets it in: the template is shown, with its usage")
    check(other.data("GET", "/template/list")["templateList"] == [], "another account, without the allowance, sees nothing")
    bench.user_by_id[USER_ID_LOCAL]["allowance"] = {}

    use_set("relay", {"audience": "account"})
    check([one["name"] for one in other.data("GET", "/template/list")["templateList"]] == ["relay"], "audience account: every account the subsystem serves")
    bench.user_by_id[USER_ID_OTHER]["allowance"] = {"service/*": {"isAllowed": False}}
    check(other.data("GET", "/template/list")["templateList"] == [] and other.post("/instance/create", {"templateName": "relay"})["code"] == -8, "an allowance that says no comes over the audience")
    bench.user_by_id[USER_ID_OTHER]["allowance"] = {}

    template = use_set("relay", {"audience": "member", "roleList": [ROLE_PRODUCT], "nameList": ["Bob@Example.com"], "instanceCountMax": 2})
    check(template["use"] == {"audience": "member", "nameList": ["bob@example.com"], "roleList": [ROLE_PRODUCT], "instanceCountMax": 2}, "audience member: the accounts listed (kept in lower case) and the roles listed")
    check(client.data("GET", "/template/list")["templateList"] == [], "an account that is not listed and holds no listed role: not shown")
    check(len(other.data("GET", "/template/list")["templateList"]) == 1, "an account listed by its email is")
    member = Client(bench.subsystem, claims_local_build(role_list=[ROLE_PRODUCT]))
    shown = member.data("GET", "/template/get", {"templateName": "relay"})["template"]
    check(shown["usage"]["isAllowed"] and shown["usage"]["instanceCountMax"] == 2, "an account holding a listed role is (the role a sign-up policy of a product gives)")
    check(shown["use"]["nameList"] == [] and shown["use"]["roleList"] == [] and "provider" not in shown, "who else is listed, and where the template is asked, is not answered to it")

    first = member.data("POST", "/instance/create", {"templateName": "relay"})["instance"]
    bench.tick()
    second = member.data("POST", "/instance/create", {"templateId": relay_id})["instance"]
    check([first["name"], second["name"]] == ["Relay", "Relay 2"], "instances made at once, each with a name of its own")
    answer = member.post("/instance/create", {"templateName": "relay"})
    check(answer["code"] == -10 and answer["data"]["limit"] == "instanceCountMax", "a third, where the template says two: -10 instanceCountMax")
    bench.user_by_id[USER_ID_LOCAL]["allowance"] = {"service/*": {"instanceCountMax": 1}, "service/relay": {"instanceCountMax": 3}}
    check(member.post("/instance/create", {"templateName": "relay"})["code"] == 0, "an allowance of the account says its own number (the one of this template before the one of every template)")
    check(member.data("GET", "/template/get", {"templateName": "relay"})["template"]["usage"] == {"isAllowed": True, "instanceCount": 3, "instanceCountMax": 3}, "the usage is counted from what the account holds")
    bench.user_by_id[USER_ID_LOCAL]["allowance"] = {}
    check([one["name"] for one in client.data("GET", "/template/list")["templateList"]] == ["relay"], "an account that holds instances still sees their template, without the role")
    check(client.post("/instance/create", {"templateName": "relay"})["code"] == -8, "and makes no further one")
    check(client.data("GET", "/account")["account"]["instanceCountByTemplate"] == {"relay": 3}, "GET /account counts by template")

    use_set("profile", {"audience": "account", "instanceCountMax": 5})
    profile = client.data("POST", "/instance/create", {"templateName": "profile"})["instance"]
    check(client.data("GET", "/template/get", {"templateName": "profile"})["template"]["usage"]["instanceCountMax"] == 1, "a template whose script says single: one per account, whatever its use says")
    answer = client.post("/instance/create", {"templateName": "profile", "name": "A second profile"})
    check(answer["code"] == -10 and answer["data"]["limit"] == "single", "a second one: -10 single")
    check(other.post("/instance/create", {"templateName": "profile"})["code"] == 0, "another account has its own")
    check(client.data("POST", "/instance/delete", {"serviceId": profile["serviceId"]}) == {"serviceId": profile["serviceId"]} and client.post("/instance/create", {"templateName": "profile"})["code"] == 0, "removed, the account may make its one again")

    answer = client.post("/template/use/set", {"templateName": "relay", "use": {"audience": "account"}})
    check(answer["code"] == -8 and answer["data"]["reason"] == "roleRequired" and answer["data"]["level"] == "system", "the audience set from a page: the level system (-8 roleRequired without its role)")
    manager = Client(bench.subsystem, claims_local_build(role_list=[ROLE_SYSTEM]))
    changed = manager.data("POST", "/template/use/set", {"templateName": "relay", "use": {"audience": "account"}})["template"]
    check(changed["use"]["audience"] == "account" and changed["use"]["roleList"] == [ROLE_PRODUCT] and changed["provider"]["kind"] == "local", "an account of the level system sets it, and reads the whole of a template")
    check(manager.post("/template/use/set", {"templateName": "relay", "use": {"audience": "everybody"}})["code"] == -1 and manager.post("/template/use/set", {"templateName": "relay", "use": {"instanceCountMax": 0}})["code"] == -1, "an audience that is none, a number that is none: -1")

    bench.subsystem.limit["accountInstanceCountMax"] = 4
    answer = member.post("/instance/create", {"templateName": "relay"})
    check(answer["code"] == -10 and answer["data"]["limit"] in ("instanceCountMax", "accountInstanceCountMax"), "an account holds as many instances, of every template together, as the subsystem lets it")


# ----------------------------------------------------------------- instance


def test_instance():
    step("instance: made, changed, disabled, removed; the hooks of its provider")
    bench = Bench(["relay", "profile"])
    client, other, resource = bench.client, bench.other, bench.resource
    made = client.data("POST", "/instance/create", {"templateName": "relay", "name": "  My relay  ", "description": "the first"})["instance"]
    service_id = made["serviceId"]
    check(made["name"] == "My relay" and made["description"] == "the first" and made["kind"] == "app" and made["status"] == "ready" and made["isEnabled"], "an instance: its name trimmed, ready")
    template = bench.template_by_name["relay"]
    check(made["template"] == {"templateId": template["templateId"], "name": "relay", "versionId": template["versionId"]} and made["templateState"] == "current", "it records the template it was made of, and its version")
    check(made["actor"]["userId"] == USER_ID_LOCAL and made["timeCreated"] == "20261207_01300200+00", "who made it, and when")
    check(bench.hook_list(service_id) == ["onCreate", "onStart"], "its provider was asked onCreate, then onStart")
    check((USER_ID_LOCAL, service_id) in resource["data"], "and keeps what it made under the account and the instance")
    check(bench.db.get("p#instance", service_id)["userId"] == USER_ID_LOCAL, "a pointer says whose the instance is")
    check(client.post("/instance/create", {"templateName": "relay", "name": "My relay"})["code"] == -2, "a name another instance of the account has: -2")
    check(other.post("/instance/create", {"templateName": "relay", "name": "My relay"})["code"] == 0, "another account may use the same name")
    check(client.post("/instance/create", {"templateName": "none"})["code"] == -3 and client.post("/instance/create", {"templateName": "relay", "name": "x" * 81})["code"] == -1, "a template that is none: -3; a name too long: -1")
    profile = client.data("POST", "/instance/create", {"templateName": "profile", "config": {"fontScale": 1.25, "theme": "dark"}})["instance"]
    check(profile["config"] == {"language": "en", "fontScale": 1.25, "theme": "dark"}, "its config: the template's, the given one over it, a key the script does not declare kept")
    check(client.post("/instance/create", {"templateName": "relay", "config": []})["code"] == -1, "a config that is no mapping: -1")
    client.data("POST", "/instance/delete", {"serviceId": profile["serviceId"]})
    check(client.post("/instance/create", {"templateName": "profile", "config": {"fontScale": "big"}})["code"] == -1, "a config key of another type than declared: -1")

    count_before = len(client.data("GET", "/instance/list")["instanceList"])
    resource["refuseByHook"] = {"onCreate": "no room today"}
    answer = client.post("/instance/create", {"templateName": "relay", "name": "Refused"})
    check(answer["code"] == -2 and answer["message"] == "no room today" and answer["data"] == {"reason": "sampleRefusal"}, "a provider that refuses onCreate: its refusal is the answer, unchanged")
    check(len(client.data("GET", "/instance/list")["instanceList"]) == count_before, "and nothing is kept")
    resource["refuseByHook"] = {"onStart": "cannot start"}
    del resource["hookList"][:]
    answer = client.post("/instance/create", {"templateName": "relay", "name": "Refused"})
    hook_list = [hook for _one, hook in resource["hookList"]]
    check(answer["code"] == -2 and hook_list == ["onCreate", "onStart", "onDestroy"], "a provider that refuses onStart: the instance is given back (onDestroy), and nothing is kept")
    resource["refuseByHook"] = {}

    updated = client.data("POST", "/instance/update", {"serviceId": service_id, "name": "Relay A", "description": ""})["instance"]
    check(updated["name"] == "Relay A" and updated["description"] == "", "renamed, its description emptied")
    check(client.post("/instance/update", {"serviceId": service_id, "name": " "})["code"] == -1, "an empty name: -1")
    second = client.data("POST", "/instance/create", {"templateName": "relay"})["instance"]
    check(client.post("/instance/update", {"serviceId": second["serviceId"], "name": "Relay A"})["code"] == -2, "renamed to the name of another instance: -2")
    profile = client.data("POST", "/instance/create", {"templateName": "profile"})["instance"]
    changed = client.data("POST", "/instance/update", {"serviceId": profile["serviceId"], "config": {"language": "ja"}})["instance"]
    check(changed["config"] == {"language": "ja", "fontScale": 1.0}, "a config is given whole: a key left out has its default again")
    check(client.api_data({"serviceId": profile["serviceId"]}, "settingGet") == {"language": "ja", "fontScale": 1.0}, "the next call hands the provider the config as it is then")
    check(client.post("/instance/update", {"serviceId": profile["serviceId"], "config": {"language": 5}})["code"] == -1, "a config that does not read: -1")
    check(other.post("/instance/update", {"serviceId": service_id, "name": "Mine"})["code"] == -3 and other.get("/instance/get", {"serviceId": service_id})["code"] == -3, "an instance of another account is none: -3")

    del resource["hookList"][:]
    disabled = client.data("POST", "/instance/enable", {"serviceId": service_id, "isEnabled": False})["instance"]
    check(disabled["status"] == "disabled" and not disabled["isEnabled"] and bench.hook_list(service_id) == ["onStop"], "disabled: the provider is asked onStop")
    answer = client.api({"serviceId": service_id}, "relay")
    check(answer["code"] == -4 and answer["data"]["reason"] == "disabled", "a call of a disabled instance: -4 disabled")
    check(client.data("POST", "/instance/enable", {"serviceId": service_id, "isEnabled": False})["instance"]["status"] == "disabled" and bench.hook_list(service_id) == ["onStop"], "disabled again: nothing is asked twice")
    health = client.data("GET", "/instance/get", {"serviceId": service_id, "isHealthAsked": "true"})["instance"]
    check(health["health"] == "unhealthy" and "disabled" in health["healthMessage"], "its health, asked: unhealthy, it is disabled (the provider is not asked)")
    enabled = client.data("POST", "/instance/enable", {"serviceId": service_id, "isEnabled": True})["instance"]
    check(enabled["status"] == "ready" and bench.hook_list(service_id) == ["onStop", "onStart"], "enabled: onStart")
    check(client.post("/instance/enable", {"serviceId": service_id, "isEnabled": "yes"})["code"] == -1, "isEnabled is true or false: -1 otherwise")
    health = client.data("GET", "/instance/get", {"serviceId": service_id, "isHealthAsked": "true"})["instance"]
    check(health["health"] == "healthy" and health["resourceList"] == [], "its health, asked: a script that says nothing is healthy")
    check(client.data("GET", "/instance/get", {"serviceId": service_id})["instance"]["health"] == "", "not asked: the subsystem assumes nothing")

    resource["refuseByHook"] = {"onDestroy": "something still runs"}
    answer = client.post("/instance/delete", {"serviceId": service_id})
    kept = client.data("GET", "/instance/get", {"serviceId": service_id})["instance"]
    check(answer["code"] == -2 and answer["message"] == "something still runs" and kept["status"] == "error" and "did not let it go: something still runs" in kept["message"], "a provider that does not let go: its refusal is the answer, and the instance stays, in error with the reason")
    check(client.api({"serviceId": service_id}, "relay")["data"]["reason"] == "error", "an instance in error takes no call: -4 error")
    answer = client.post("/instance/delete", {"serviceId": service_id, "isForced": True})
    check(answer["code"] == -2, "isForced from a page changes nothing")
    resource["refuseByHook"] = {}
    del resource["hookList"][:]
    check(client.data("POST", "/instance/delete", {"serviceId": service_id})["serviceId"] == service_id and bench.hook_list(service_id) == ["onStop", "onDestroy"], "removed: onStop, then onDestroy")
    check(bench.db.get("p#instance", service_id) is None and (USER_ID_LOCAL, service_id) not in resource["data"] and client.get("/instance/get", {"serviceId": service_id})["code"] == -3, "its row, its pointer and what its provider kept are gone")
    resource["refuseByHook"] = {"onStop": "stuck"}
    check(client.post("/instance/delete", {"serviceId": second["serviceId"]})["code"] == -2, "another one whose provider is stuck stays")
    answer = bench.maintain("POST", "/instance/delete", {"serviceId": second["serviceId"], "isForced": True}, USER_ID_LOCAL)
    check(answer["code"] == 0 and client.get("/instance/get", {"serviceId": second["serviceId"]})["code"] == -3, "whoever runs the backend removes it whatever its provider says (isForced, the maintenance door)")
    resource["refuseByHook"] = {}

    document = client.data("GET", "/instance/openrpc", {"serviceId": profile["serviceId"]})
    check(document["openrpc"] == "1.3.2" and [one["name"] for one in document["methods"]] == ["settingGet"] and document["info"]["x-serviceId"] == profile["serviceId"] and document["info"]["x-templateName"] == "profile", "GET /instance/openrpc: its apis as an OpenRPC document, as a desk writes it")
    document = client.data("GET", "/template/openrpc", {"templateName": "relay"})
    check(document["methods"][0]["x-callerKindList"] == ["page", "service"] and document["info"]["title"] == "Relay", "GET /template/openrpc: the same of a template")


# --------------------------------------------------------------------- call


def test_call():
    step("call: a call carried to the provider")
    bench = Bench(["store", "todo-list", "relay"])
    bench.maintain_data("POST", "/maintain/template/register", {"template": {"name": "store", "provision": "auto"}, "provider": {"kind": "local", "name": "store"}})
    client, other = bench.client, bench.other
    todo = client.data("POST", "/instance/create", {"templateName": "todo-list", "name": "Home"})["instance"]
    service_id = todo["serviceId"]
    template = bench.template_by_name["todo-list"]

    seen = client.api_data({"serviceId": service_id}, "whoAmI")
    check(seen["caller"] == {"kind": "page", "user": {"userId": USER_ID_LOCAL, "userName": "Local user", "roleList": []}, "serviceId": "", "clientInstanceId": "", "chain": []}, "the script sees who calls: a page, the account signed in, its roles")
    check(seen["owner"] == {"userId": USER_ID_LOCAL, "userName": "Local user"} and seen["name"] == "Home" and seen["kind"] == "app", "the holder of the instance, its name, its kind")
    check(seen["template"] == todo["template"] and seen["config"] == {"titleLengthMax": 60, "isDoneShown": True}, "the template it was made of, its config")
    answer = client.call("POST", "/api/call", {"serviceId": service_id, "api": "whoAmI", "params": {"note": "short"}, "timeZone": "+09"}, {"x-client-instance-id": "abcd1234efgh"})
    check(answer["code"] == 0 and answer["data"]["note"] == "short" and answer["data"]["time"] == "20261207_10300300+09" and answer["data"]["caller"]["clientInstanceId"] == "abcd1234efgh", "the short form { serviceId, api, params }; the zone of the reader and the client instance reach the script")
    roled = Client(bench.subsystem, claims_local_build(role_list=["product-sample", "doc-storage"]))
    check(roled.api_data({"serviceId": service_id}, "whoAmI")["caller"]["user"]["roleList"] == ["product-sample", "doc-storage"], "the roles of the token")

    check(client.api_data({"templateName": "todo-list"}, "whoAmI")["name"] == "Home" and client.api_data({"templateId": template["templateId"]}, "whoAmI")["name"] == "Home", "a target by the name of its template, and by its id")
    check(client.api_data({"templateId": template["templateId"], "versionId": template["versionId"]}, "whoAmI")["name"] == "Home" and client.api({"templateId": template["templateId"], "versionId": "w0000000000"}, "whoAmI")["code"] == -3, "at a version (-3 when the account has none made at it)")
    bench.tick()
    second = client.data("POST", "/instance/create", {"templateName": "todo-list", "name": "Work"})["instance"]
    check(client.api_data({"templateName": "todo-list"}, "whoAmI")["name"] == "Home", "of several, the oldest ready one: the same instance answers while nothing changes")
    client.data("POST", "/instance/enable", {"serviceId": service_id, "isEnabled": False})
    check(client.api_data({"templateName": "todo-list"}, "whoAmI")["name"] == "Work" and client.data("GET", "/instance/resolve", {"templateName": "todo-list"})["instance"]["serviceId"] == second["serviceId"], "a ready one before one that is not (GET /instance/resolve says which)")
    client.data("POST", "/instance/enable", {"serviceId": service_id, "isEnabled": True})
    check(client.api({"serviceId": "w0000000000"}, "whoAmI")["code"] == -3 and other.api({"serviceId": service_id}, "whoAmI")["code"] == -3, "an instance that is none, or another account's: -3")
    check(other.api({"templateName": "todo-list"}, "whoAmI")["code"] == -3, "an account that holds no instance of the template: -3")
    for target in [{}, {"serviceId": service_id, "infra": "store"}, {"versionId": "w1"}, {"serviceId": 5}, "text"]:
        check(client.api(target, "whoAmI")["code"] == -1, f"a target that is none: -1 ({target})")

    check(client.api({"serviceId": service_id}, "nothing")["code"] == -3, "an api the service has not: -3")
    answer = client.api({"serviceId": service_id}, "todoCount")
    check(answer["code"] == -8 and answer["data"]["reason"] == "callerNotAllowed", "an api answered to services only, asked by a page: -8 callerNotAllowed")
    check(client.api({"serviceId": service_id}, "todoAdd", {"title": "milk", "extra": 1})["code"] == -1, "a parameter the api has not: -1")
    check(client.api({"serviceId": service_id}, "todoAdd")["code"] == -1 and client.api({"serviceId": service_id}, "todoAdd", {"title": 5})["code"] == -1, "a parameter missing, a parameter of another type: -1")
    check(client.post("/api/call", {"target": {"serviceId": service_id}, "api": "todo-add"})["code"] == -1, "an api name that is none: -1")
    answer = client.api({"serviceId": service_id}, "todoAdd", {"title": "x" * 61})
    check(answer["code"] == -1 and "1 to 60" in answer["message"], "a refusal of the script (ServiceError) is the answer")
    answer = client.api({"serviceId": service_id}, "todoDone", {"todoId": "none"})
    check(answer["code"] == -3 and answer["message"] == "no todo none", "with its code and its message")
    answer = client.api({"serviceId": service_id}, "crash")
    check(answer["code"] == -1 and answer["message"] == "the service failed: RuntimeError", "a failure nobody foresaw: -1 with its type, never the error of a runtime")
    answer = client.post("/api/call", {"target": {"serviceId": service_id}, "api": "whoAmI", "caller": {"serviceId": second["serviceId"]}})
    check(answer["code"] == -1, "a request that names its caller: -1 (who calls is set by the subsystem)")
    bench.subsystem.limit["paramSizeMax"] = 100
    answer = client.api({"serviceId": service_id}, "whoAmI", {"note": "n" * 200})
    check(answer["code"] == -10 and answer["data"]["limit"] == "paramSizeMax", "parameters larger than a call takes: -10")
    bench.subsystem.limit["paramSizeMax"] = 200000

    added = client.api_data({"serviceId": service_id}, "todoAdd", {"title": "milk"})["todo"]
    check(added["by"] == USER_ID_LOCAL and added["title"] == "milk", "a command: a todo added by the account of the call")
    http_status, answer = bench.subsystem.request_as(USER_ID_LOCAL, "POST", "/api/call", {"target": {"serviceId": service_id}, "api": "whoAmI", "params": {}})
    check(answer["code"] == 0 and answer["data"]["caller"]["kind"] == "page" and answer["data"]["caller"]["user"]["userId"] == USER_ID_LOCAL, "a script at the maintenance door calls as the page of the account it names")


# ------------------------------------------------------------------- public


def test_public():
    step("public: an api answered to anybody")
    bench = Bench(["store", "todo-list"])
    bench.maintain_data("POST", "/maintain/template/register", {"template": {"name": "store", "provision": "auto"}, "provider": {"kind": "local", "name": "store"}})
    client = bench.client
    service_id = client.data("POST", "/instance/create", {"templateName": "todo-list"})["instance"]["serviceId"]
    client.api_data({"serviceId": service_id}, "todoAdd", {"title": "milk"})

    def public(args):
        http_status, answer = bench.subsystem.request("POST", "/public/api/call", {}, args, None, {})
        if set(answer) - {"code", "message", "data"}:
            raise TestFail(f"an answer has another key: {sorted(answer)}")
        return answer

    answer = public({"serviceId": service_id, "api": "todoCountPublic", "params": {"word": "open sesame"}})
    check(answer["code"] == 0 and answer["data"] == {"openCount": 1, "callerKind": "public", "hasUser": False, "ownerId": USER_ID_LOCAL}, "asked without an account: the script sees the caller public, no user, and still whose the instance is")
    answer = public({"serviceId": service_id, "api": "todoCountPublic", "params": {"word": "let me in"}})
    check(answer["code"] == -8 and answer["data"] == {"reason": "wordWrong"}, "the api decides whom it answers, from what it is handed")
    check(client.api_data({"serviceId": service_id}, "todoCountPublic")["callerKind"] == "page", "the same api asked by a page of the account")
    answer = public({"serviceId": service_id, "api": "todoList"})
    check(answer["code"] == -8 and answer["data"]["reason"] == "callerNotAllowed", "an api that is not answered to anybody: -8 callerNotAllowed")
    answer_none = public({"serviceId": service_id, "api": "nothingAtAll"})
    check(answer_none["code"] == -8 and answer_none["data"] == answer["data"], "an api that is none: the same answer, nothing tells the two apart")
    check(public({"serviceId": service_id, "api": "todoExport"})["code"] == -8, "a job is never started by a caller without an account")
    check(public({"serviceId": "w0000000000", "api": "todoCountPublic"})["code"] == -3 and public({"api": "todoCountPublic"})["code"] == -1, "an instance that is none: -3; no instance named: -1")
    client.data("POST", "/instance/enable", {"serviceId": service_id, "isEnabled": False})
    answer = public({"serviceId": service_id, "api": "todoCountPublic", "params": {"word": "open sesame"}})
    check(answer["code"] == -4 and answer["data"]["reason"] == "disabled", "a disabled instance answers nobody: -4")


# ---------------------------------------------------------------------- job


def test_job():
    step("job: an api declared async")
    bench = Bench(["store", "todo-list"])
    bench.maintain_data("POST", "/maintain/template/register", {"template": {"name": "store", "provision": "auto"}, "provider": {"kind": "local", "name": "store"}})
    client, other, runner = bench.client, bench.other, bench.runner
    service_id = client.data("POST", "/instance/create", {"templateName": "todo-list"})["instance"]["serviceId"]
    client.api_data({"serviceId": service_id}, "todoAdd", {"title": "milk"})
    job = client.api_data({"serviceId": service_id}, "todoExport")["job"]
    check(job["status"] == "queued" and job["api"] == "todoExport" and job["serviceId"] == service_id and job["result"] is None and job["progress"] == 0, "an async api answers its job at once: queued")
    check(client.data("GET", "/job/get", {"serviceId": service_id, "jobId": job["jobId"]})["job"]["status"] == "queued", "GET /job/get says how it goes")
    overview = client.data("GET", "/overview")
    check(overview["actionOpenCount"] == 1 and overview["actionList"][0]["kind"] == "apiCall" and overview["actionList"][0]["label"] == "todoExport of Todo list", "GET /overview counts it among the open actions of the account")
    check(other.get("/job/get", {"serviceId": service_id, "jobId": job["jobId"]})["code"] == -3, "a job of another account is none: -3")
    row = runner.run_all()[0]
    done = client.data("GET", "/job/get", {"serviceId": service_id, "jobId": job["jobId"]})["job"]
    check(row["status"] == "done" and done["status"] == "done" and done["progress"] == 1, "the worker carried it out: done")
    check(done["result"] == {"code": 0, "data": {"text": "[ ] milk", "jobId": job["jobId"]}}, "its result is the api's own answer; the script knew the job it ran as")
    check(done["timeQueued"] and done["timeDone"], "with its times")
    refused = client.api_data({"serviceId": service_id}, "todoExport", {"isFailing": True})["job"]
    runner.run_all()
    done = client.data("GET", "/job/get", {"serviceId": service_id, "jobId": refused["jobId"]})["job"]
    check(done["status"] == "done" and done["result"] == {"code": -2, "message": "the export was refused", "data": {"reason": "sampleRefusal"}}, "a job whose api refused is done too: its result is the refusal")
    gone = client.api_data({"serviceId": service_id}, "todoExport")["job"]
    client.data("POST", "/instance/delete", {"serviceId": service_id})
    runner.run_all()
    done = client.data("GET", "/job/get", {"serviceId": service_id, "jobId": gone["jobId"]})["job"]
    check(done["status"] == "done" and done["result"]["code"] == -1 and "gone" in done["result"]["message"], "a job whose instance was removed meanwhile ends, and says so")
    check(client.get("/job/get", {"serviceId": "w0000000000", "jobId": gone["jobId"]})["code"] == -3, "a job asked for under another instance: -3")
    check(client.data("POST", "/action/clear")["removedCount"] == 3 and client.data("GET", "/overview")["actionCount"] == 0, "the ended actions are cleared like those of every service")


# -------------------------------------------------------------------- infra


def test_infra():
    step("infra: an infra service reached by its name, as an instance of the account")
    bench = Bench(["relay"])
    client, other, resource = bench.client, bench.other, bench.resource
    bench.register("store", use={"audience": "none"}, template={"provision": "auto"})
    bench.register("todo-list", use={"audience": "account"})
    bench.register("todo-strict", use={"audience": "account"})
    answer = client.post("/instance/create", {"templateName": "todo-list"})
    check(answer["code"] == -4 and answer["data"] == {"reason": "infraUnavailable", "infra": "store"}, "an app that requires an infra name nobody provides, and no template the account may use provides it: -4 infraUnavailable")
    check(client.data("GET", "/instance/list")["instanceList"] == [], "and nothing is kept")
    bench.maintain_data("POST", "/maintain/template/use/set", {"templateName": "store", "use": {"audience": "account"}})

    home = client.data("POST", "/instance/create", {"templateName": "todo-list", "name": "Home"})["instance"]
    instance_list = client.data("GET", "/instance/list")["instanceList"]
    store = next(one for one in instance_list if one["kind"] == "infra")
    check(store["name"] == "Store (auto)" and store["infraName"] == "store" and store["provision"]["mode"] == "auto" and store["provision"]["requiredBy"] == f"Home ({home['serviceId']})", "the subsystem provisioned an infra instance for the account, and says for whom")
    check(home["dependencyStatusList"] == [{"name": "store", "status": "available", "serviceId": store["serviceId"]}], "the app says what it depends on, and where the name goes")
    check(bench.hook_list(store["serviceId"]) == ["onCreate", "onStart"], "the infra instance was made like any other: its provider asked")
    infra = client.data("GET", "/infra/list")["infraList"]
    check(len(infra) == 1 and infra[0]["name"] == "store" and infra[0]["status"] == "available" and infra[0]["serviceId"] == store["serviceId"] and not infra[0]["isRouteExplicit"], "GET /infra/list: the name, available, routed by default")
    check(infra[0]["providerList"] == [{"serviceId": store["serviceId"], "name": "Store (auto)", "status": "ready", "isProvisioned": True}] and infra[0]["consumerList"] == [{"serviceId": home["serviceId"], "name": "Home", "isRequired": True}] and [one["name"] for one in infra[0]["templateList"]] == ["store"], "its providers, its consumers, the templates that provide it")

    client.api_data({"serviceId": home["serviceId"]}, "todoAdd", {"title": "milk"})
    bench.tick()
    work = client.data("POST", "/instance/create", {"templateName": "todo-list", "name": "Work"})["instance"]
    client.api_data({"serviceId": work["serviceId"]}, "todoAdd", {"title": "report"})
    client.api_data({"serviceId": work["serviceId"]}, "todoAdd", {"title": "review"})
    check(len([one for one in client.data("GET", "/instance/list")["instanceList"] if one["kind"] == "infra"]) == 1, "a second app instance uses the store that is there: none is provisioned again")
    check([one["title"] for one in client.api_data({"serviceId": home["serviceId"]}, "todoList")["todoList"]] == ["milk"] and client.api_data({"serviceId": work["serviceId"]}, "todoList")["openCount"] == 2, "each app instance keeps its own items in it: the store keys them by the instance that calls")
    box = resource["data"][(USER_ID_LOCAL, store["serviceId"])]
    check(sorted(box) == sorted([home["serviceId"], work["serviceId"]]) and len(box[work["serviceId"]]) == 2, "the app keeps nothing itself: its todos are items of the store")
    consumer_list = client.api_data({"infra": "store"}, "consumerList")["consumerList"]
    check(consumer_list == sorted([{"serviceId": home["serviceId"], "itemCount": 1}, {"serviceId": work["serviceId"], "itemCount": 2}], key=lambda one: one["serviceId"]), "a page calls an infra service by its name too, where the api is answered to pages")
    check(client.api({"infra": "store"}, "itemList")["data"]["reason"] == "callerNotAllowed", "an api of the store for services only stays closed to a page")
    check(client.api({"infra": "nowhere"}, "anything")["data"] == {"reason": "infraUnavailable", "infra": "nowhere"}, "a name nobody provides: -4 infraUnavailable")
    other.data("POST", "/instance/create", {"templateName": "todo-list"})
    store_other = next(one for one in other.data("GET", "/instance/list")["instanceList"] if one["kind"] == "infra")
    check(other.api_data({"templateName": "todo-list"}, "todoList")["todoList"] == [] and store_other["serviceId"] != store["serviceId"], "another account has a store of its own, provisioned for it: nothing is shared between accounts")

    bench.tick()
    second = client.data("POST", "/instance/create", {"templateName": "store", "name": "Second store"})["instance"]
    check(client.data("GET", "/infra/list")["infraList"][0]["serviceId"] == second["serviceId"], "a second provider, made by a person: the default route prefers it to the one the subsystem provisioned")
    check(client.api_data({"serviceId": home["serviceId"]}, "todoList")["todoList"] == [], "the app now reads the other store, which is empty: a route moves the name, not the data")
    routed = client.data("POST", "/infra/route", {"name": "store", "serviceId": store["serviceId"]})["infra"]
    check(routed["serviceId"] == store["serviceId"] and routed["isRouteExplicit"] and len(routed["providerList"]) == 2, "an explicit route: the name goes to the instance named")
    check([one["title"] for one in client.api_data({"serviceId": home["serviceId"]}, "todoList")["todoList"]] == ["milk"], "routed back by hand, the todos are there")
    check(client.post("/infra/route", {"name": "store", "serviceId": home["serviceId"]})["code"] == -1 and client.post("/infra/route", {"name": "Store!", "serviceId": ""})["code"] == -1, "a route to an instance that does not provide the name, a name that is none: -1")
    back = client.data("POST", "/infra/route", {"name": "store", "serviceId": ""})["infra"]
    check(not back["isRouteExplicit"] and back["serviceId"] == second["serviceId"], "the route taken away: the default one again")
    client.data("POST", "/infra/route", {"name": "store", "serviceId": store["serviceId"]})

    bench.tick()
    strict = client.data("POST", "/instance/create", {"templateName": "todo-strict", "name": "Strict"})["instance"]
    client.data("POST", "/instance/delete", {"serviceId": second["serviceId"]})
    check(client.data("GET", "/infra/list")["infraList"][0]["isRouteExplicit"], "the explicit route to the first store holds")
    check(client.api({"serviceId": strict["serviceId"]}, "whoAmI")["code"] == 0, "an instance whose policy is reject answers while the store is there")
    client.data("POST", "/instance/enable", {"serviceId": store["serviceId"], "isEnabled": False})
    infra = client.data("GET", "/infra/list")["infraList"][0]
    check(infra["status"] == "unavailable" and infra["serviceId"] == store["serviceId"], "the store disabled: the name is unavailable (it has a provider, which is not ready)")
    answer = client.api({"serviceId": home["serviceId"]}, "todoList")
    check(answer["code"] == -4 and "unavailable" in answer["message"], "the app asks the store and is refused there: the failure reaches the page as the script let it (-4)")
    check(client.api({"serviceId": home["serviceId"]}, "whoAmI")["code"] == 0, "what does not need the store still answers (onUnavailable: report)")
    count_before = dict(resource["callCount"])
    answer = client.api({"serviceId": strict["serviceId"]}, "whoAmI")
    check(answer["code"] == -4 and answer["data"] == {"reason": "infraUnavailable", "infra": "store"} and resource["callCount"] == count_before and count_before.get("whoAmI", 0) > 0, "an instance whose policy is reject takes no call meanwhile: the subsystem refuses before its provider is asked")
    health = client.data("GET", "/instance/get", {"serviceId": home["serviceId"], "isHealthAsked": "true"})["instance"]
    check(health["dependencyStatusList"][0]["status"] == "unavailable" and health["health"] == "unhealthy", "its health: unhealthy, a required dependency is unavailable")
    answer = client.post("/instance/create", {"templateName": "todo-list", "name": "Late"})
    check(answer["code"] == -4 and "is disabled" in answer["message"], "a new app meanwhile: -4, the provider there is is disabled (no second, empty store is made to hide it)")
    client.data("POST", "/instance/enable", {"serviceId": store["serviceId"], "isEnabled": True})
    health = client.data("GET", "/instance/get", {"serviceId": home["serviceId"], "isHealthAsked": "true"})["instance"]
    check(health["health"] == "healthy" and health["resourceList"][0]["label"] == "1 todo(s)", "the store enabled again: healthy, and the script says what the instance holds")

    step("infra: the door between subsystems")
    relay_a = client.data("POST", "/instance/create", {"templateName": "relay", "name": "A"})["instance"]["serviceId"]
    relay_b = client.data("POST", "/instance/create", {"templateName": "relay", "name": "B"})["instance"]["serviceId"]
    answer = client.api_data({"serviceId": relay_a}, "relay", {"serviceIdList": [relay_b]})
    check(answer == {"pathList": [relay_a, relay_b], "userId": USER_ID_LOCAL}, "an instance calls another one of the account through the subsystem; the account the chain began with reaches the last")
    answer = client.api({"serviceId": relay_a}, "relay", {"serviceIdList": [relay_b, relay_a]})
    check(answer["code"] == -1 and "come back" in answer["message"], "a call that would come back to an instance already in its chain: -1")
    check(client.api_data({"serviceId": relay_a}, "todoCountOf", {"serviceId": home["serviceId"]}) == 1, "an api answered to services only is answered to an instance")
    answer = client.api({"serviceId": relay_a}, "storeTry")
    check(answer["code"] == -8 and "does not say that it uses" in answer["message"], "an instance that names an infra service outside its dependency list: -8 dependencyNotDeclared")
    other_relay = other.data("POST", "/instance/create", {"templateName": "relay"})["instance"]["serviceId"]
    check(client.api({"serviceId": relay_a}, "relay", {"serviceIdList": [other_relay]})["code"] == -3, "an instance of another account is none, through the subsystem too")

    def peer(args, path="/api/call", method="POST"):
        return bench.subsystem.request_peer(USER_ID_LOCAL, method, path, args)[1]

    check(peer({"target": {"serviceId": relay_b}, "api": "relay", "params": {}})["code"] == -1, "at that door a call says which instance makes it: -1 without")
    answer = peer({"target": {"serviceId": relay_b}, "api": "relay", "params": {}, "caller": {"serviceId": other_relay, "chain": []}})
    check(answer["code"] == -8 and answer["data"]["reason"] == "callerNotAllowed", "an instance of another account cannot be the caller: -8")
    answer = peer({"templateName": "relay"}, "/instance/create")
    check(answer["code"] == -8 and answer["data"]["reason"] == "callerNotAllowed", "a provider makes no instance there: it reads and calls")
    check(peer({"serviceId": relay_b}, "/instance/resolve", "GET")["data"]["instance"]["name"] == "B", "it resolves a target")

    client.data("POST", "/instance/delete", {"serviceId": store["serviceId"]})
    infra = client.data("GET", "/infra/list")["infraList"][0]
    check(infra["status"] == "notProvided" and not infra["isRouteExplicit"] and len(infra["consumerList"]) == 3, "the store removed: the name is not provided, its explicit route went with it, its consumers still say they need it")
    check(client.data("GET", "/instance/get", {"serviceId": home["serviceId"]})["instance"]["dependencyStatusList"] == [{"name": "store", "status": "notProvided", "serviceId": ""}], "and so the app says")


# --------------------------------------------------------------------- gone


def test_gone():
    step("gone: a template removed from the registry")
    bench = Bench(["relay"])
    client, resource = bench.client, bench.resource
    service_id = client.data("POST", "/instance/create", {"templateName": "relay"})["instance"]["serviceId"]
    removed = bench.maintain_data("POST", "/maintain/template/remove", {"templateName": "relay"})
    check(removed == {"templateId": bench.template_by_name["relay"]["templateId"], "instanceCount": 1}, "removed: the answer says how many instances are left of it")
    registry = client.data("GET", "/registry")
    check(registry["templateList"] == [] and [one["serviceId"] for one in registry["instanceList"]] == [service_id] and registry["instanceList"][0]["templateState"] == "gone", "the instance stays listed, and says its template is gone")
    answer = client.api({"serviceId": service_id}, "relay")
    check(answer["code"] == -4 and answer["data"]["reason"] == "templateGone", "its calls: -4 templateGone")
    check(client.post("/instance/update", {"serviceId": service_id, "config": {}})["data"]["reason"] == "templateGone" and client.get("/instance/openrpc", {"serviceId": service_id})["code"] == -4, "its config is read by nothing, its apis are no more")
    check(client.data("POST", "/instance/update", {"serviceId": service_id, "name": "Kept"})["instance"]["name"] == "Kept", "it is still renamed")
    check(client.api({"templateName": "relay"}, "relay")["data"]["reason"] == "templateGone", "a target by the name it recorded still finds it")
    check(client.post("/instance/create", {"templateName": "relay"})["code"] == -3, "no further instance is made")
    again = bench.register("relay", use={"audience": "account"})
    check(again["isNew"] and client.data("GET", "/instance/get", {"serviceId": service_id})["instance"]["templateState"] == "gone", "registered anew under the name, it is another template: the instance is none of it")
    del resource["hookList"][:]
    check(client.data("POST", "/instance/delete", {"serviceId": service_id})["serviceId"] == service_id and resource["hookList"] == [], "an instance whose template is gone is removed without asking anybody")
    check(bench.maintain("POST", "/maintain/template/remove", {"templateName": "none"})["code"] == -3, "a template that is none: -3")


# ----------------------------------------------------------------- maintain


def test_maintain():
    step("maintain: the listings of whoever runs the backend, an account removed")
    bench = Bench(["relay", "profile"])
    client, other, resource = bench.client, bench.other, bench.resource
    bench.register("store", use={"audience": "account"}, template={"provision": "auto"})
    bench.register("todo-list", use={"audience": "account"})
    todo = client.data("POST", "/instance/create", {"templateName": "todo-list"})["instance"]
    client.data("POST", "/instance/create", {"templateName": "relay"})
    other.data("POST", "/instance/create", {"templateName": "relay"})
    client.api_data({"serviceId": todo["serviceId"]}, "todoExport")
    store_id = client.data("GET", "/infra/list")["infraList"][0]["serviceId"]
    client.data("POST", "/infra/route", {"name": "store", "serviceId": store_id})
    listed = bench.maintain_data("GET", "/maintain/instance/list")["instanceList"]
    check(sorted((one["userId"], one["template"]["name"]) for one in listed) == sorted([(USER_ID_LOCAL, "todo-list"), (USER_ID_LOCAL, "store"), (USER_ID_LOCAL, "relay"), (USER_ID_OTHER, "relay")]), "the instances of every account, each with the user id that holds it")
    listed = bench.maintain_data("GET", "/maintain/instance/list", {"templateName": "relay"})["instanceList"]
    check(sorted(one["userId"] for one in listed) == sorted([USER_ID_LOCAL, USER_ID_OTHER]), "of one template")
    count = {one["name"]: one["instanceCount"] for one in bench.maintain_data("GET", "/maintain/template/list")["templateList"]}
    check(count == {"relay": 2, "profile": 0, "store": 1, "todo-list": 1}, "every template with how many instances there are of it")
    made = bench.maintain_data("POST", "/instance/create", {"templateName": "profile"}, USER_ID_OTHER)["instance"]
    check(made["actor"]["userId"] == USER_ID_OTHER and other.data("GET", "/instance/get", {"serviceId": made["serviceId"]})["instance"]["name"] == "Profile", "the routes of an account, asked as that account: an instance made for it")

    resource["refuseByHook"] = {"onDestroy": "busy"}
    answer = bench.maintain_data("POST", "/maintain/account/remove", {"userId": USER_ID_LOCAL})
    check(answer["removedCount"] == 0 and len(answer["refusedList"]) == 3 and answer["refusedList"][0]["message"] == "busy", "an account removed while its providers do not let go: nothing is removed, each refusal is listed")
    resource["refuseByHook"] = {}
    del resource["hookList"][:]
    answer = bench.maintain_data("POST", "/maintain/account/remove", {"userId": USER_ID_LOCAL})
    check(answer == {"removedCount": 3, "refusedList": []}, "removed: every instance let go by its provider")
    check([hook for _one, hook in resource["hookList"]].count("onDestroy") == 3 and resource["hookList"][-1] == (store_id, "onDestroy"), "the app instances before the infra instance they use")
    key_list = [key for key in bench.db.key_scan() if USER_ID_LOCAL in key[0] or (key[0] == "p#instance" and bench.db.get(*key)["userId"] == USER_ID_LOCAL)]
    check(key_list == [], "nothing of the account is left: its instances, its pointers, its route, its actions")
    check(len(other.data("GET", "/instance/list")["instanceList"]) == 2, "the other account is untouched")
    check(bench.maintain("POST", "/maintain/account/remove", {"userId": "not an id"})["code"] == -1, "a user id that is none: -1")


# -------------------------------------------------------------------- frame


def test_frame():
    step("frame: the frame of a provider alone")
    resource = sample_resource_make()
    provider = sample_provider_make("todo-list", resource, None, lambda: TIME_NOW_MS)
    answer = provider.handle({"kind": "service", "op": "expose"})
    check(answer["code"] == 0 and answer["data"]["config"] == {"titleLengthMax": 60, "isDoneShown": True} and answer["data"]["expose"]["meta"]["label"] == "Todo list", "expose: the declaration of the script and the initial config of an instance")
    check(provider.handle({"kind": "other"})["code"] == -1 and provider.handle({"kind": "service", "op": "dance"})["code"] == -1 and provider.handle("text")["code"] == -1, "what is no event of the subsystem: -1")
    check(provider.handle({"kind": "service", "op": "api", "api": "whoAmI"})["code"] == -1, "an event that names no instance: -1")
    instance = {"serviceId": "w0000000001", "owner": {"userId": USER_ID_LOCAL}}
    answer = provider.handle({"kind": "service", "op": "api", "api": "whoAmI", "params": {}, "instance": instance, "timeZone": "+09"})
    check(answer["code"] == 0 and answer["data"]["config"] == {"titleLengthMax": 60, "isDoneShown": True} and answer["data"]["caller"]["kind"] == "kernel" and answer["data"]["name"] == "", "an event that hands a partial instance: the config has its defaults, the caller is the subsystem")
    check(answer["data"]["owner"] == {"userId": USER_ID_LOCAL, "userName": ""} and answer["data"]["time"] == "20261207_10300000+09", "the holder as given, the time in the zone of the event")
    service = provider.service_make(instance)
    check(service.context.caller.kind == "kernel" and service.context.service_id == "w0000000001" and service.context.resource is resource and len(service.context.id_make()) == 11 and len(service.context.id_random_make()) == 16, "service_make: the script object of an instance outside a call of the subsystem (a schedule of the provider), with the resources and the ids")
    answer = provider.handle({"kind": "service", "op": "api", "api": "todoList", "params": {}, "instance": instance})
    check(answer["code"] == -4 and "no way to the subsystem" in answer["message"], "a script that asks an infra service, in a provider given no way to the subsystem: -4")
    check(provider.handle({"kind": "service", "op": "hook", "hook": "onCreate", "instance": instance}) == {"code": 0, "data": {}} and resource["hookList"] == [("w0000000001", "onCreate")], "a hook: the method of the script")
    check(provider.handle({"kind": "service", "op": "hook", "hook": "run", "instance": instance})["code"] == -1, "a hook the subsystem never sends: -1")
    answer = sample_provider_make("relay", resource).handle({"kind": "service", "op": "health", "instance": instance})
    check(answer == {"code": 0, "data": {"health": "healthy", "message": "", "resourceList": []}}, "health: a script without health() is healthy")

    class Odd(Service):
        expose = {"meta": {"label": "Odd"}, "configDefineList": [{"key": "size", "type": "integer", "default": 1}]}

        @api(kind="query")
        def setGet(self):
            return {1, 2}

        def health(self):
            self.context.health_set("degraded", "half of it works")
            return {"resourceList": [{"kind": "machine", "label": "one", "state": "running", "timeSince": "", "note": ""}]}

    odd = ServiceProvider(Odd)
    check(odd.handle({"kind": "service", "op": "api", "api": "setGet", "instance": instance})["code"] == -1, "an answer a page cannot read (no json): -1")
    answer = odd.handle({"kind": "service", "op": "health", "instance": instance})
    check(answer["data"]["health"] == "degraded" and answer["data"]["message"] == "half of it works" and answer["data"]["resourceList"][0]["kind"] == "machine", "health(): what the script says, and what it set through health_set")
    check(odd.handle({"kind": "service", "op": "api", "api": "setGet", "instance": dict(instance, config={"size": "big"})})["code"] == -1, "a config of another type than declared: -1")

    class Broken(Service):
        expose = {"meta": {}}

    check(ServiceProvider(Broken).handle({"kind": "service", "op": "expose"})["code"] == -1, "a script whose declaration does not read: -1, in the response format")
    check(sorted(SAMPLE_CLASS_BY_NAME) == ["probe", "profile", "relay", "store", "todo-list", "todo-strict"], "the samples")


GROUP_DICT = {
    "access": test_access,
    "register": test_register,
    "use": test_use,
    "instance": test_instance,
    "call": test_call,
    "public": test_public,
    "job": test_job,
    "infra": test_infra,
    "gone": test_gone,
    "maintain": test_maintain,
    "frame": test_frame,
}


def main():
    parser = argparse.ArgumentParser(description="the test of the backend service subsystem on this machine, without aws")
    parser.add_argument("item", nargs="?", default="local", choices=["local"] + list(GROUP_DICT))
    parser.add_argument("--clean", action="store_true", help="nothing to clean: this test makes nothing on aws")
    args = parser.parse_args()
    if args.clean:
        print("nothing to clean: the local test keeps everything in memory and makes nothing on aws")
        return 0
    try:
        for name, run in GROUP_DICT.items():
            if args.item in ("local", name):
                run()
    except TestFail as error:
        print(f"\nFAILED after {check_count()} checks: {error}")
        return 1
    print(f"\nall {check_count()} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
