# sample services, written as a provider writes one: a class of the service
# layer of react-doc (service_define.py: Service, @api) behind the frame of a
# provider (/aws_utils/service_provider_util.py). the local test (test.py) and
# the local server (local_serve.py --seed) register them at a subsystem of this
# machine. they keep what they hold in memory (context.resource), under the
# account and the instance, as a provider on aws keeps it in a table.
#
#   Store        an infra service: a store of items for other services, reached by the infra
#                name "store". what it keeps is keyed by the instance that calls it
#                (context.caller.service_id): the store of a desk (sqlite) does the same
#   TodoList     an app service that keeps nothing itself: its todos are items of the store
#                (self.context.infra("store")), as an app service of a desk keeps them in sqlite
#   TodoStrict   the same, refusing every call while the store is unavailable (onUnavailable: reject)
#   Profile      an app service an account has ONE of (expose.instance.mode: single)
#   Relay        an app service that calls other instances: what the door between subsystems checks
#   Probe        an app service that keeps nothing and depends on nothing: what check_deploy.py
#                deploys as a throwaway provider function, to walk the deployed subsystem with
#
# import this module after service_store_local.py (which makes service_define importable).

import time

from service_define import Service, ServiceError, api, param, returns

from service_provider_util import ServiceProvider

STORE_NAME = "store"


def sample_resource_make():
    """what the sample scripts are handed: where they keep things, what they
    were asked (a test reads it), and which hooks refuse (a test sets it)."""
    return {"data": {}, "hookList": [], "refuseByHook": {}, "callCount": {}}


class SampleBase(Service):
    """what the samples share: where an instance keeps its things, and its hooks noted."""

    def box_get(self):
        key = (self.context.owner["userId"], self.context.service_id)
        return self.context.resource["data"].setdefault(key, {})

    def hook_note(self, hook):
        self.context.resource["hookList"].append((self.context.service_id, hook))
        says = self.context.resource["refuseByHook"].get(hook)
        if says:
            raise ServiceError(-2, says, {"reason": "sampleRefusal"})

    def on_create(self):
        self.hook_note("onCreate")
        self.box_get()

    def start(self):
        self.hook_note("onStart")

    def stop(self):
        self.hook_note("onStop")

    def on_destroy(self):
        self.hook_note("onDestroy")
        self.context.resource["data"].pop((self.context.owner["userId"], self.context.service_id), None)


class Store(SampleBase):
    expose = {
        "meta": {"label": "Store", "description": "Items kept for other services: every consumer instance has items of its own.", "version": "1.0.0", "tagList": ["storage", "sample"]},
        "infra": {"name": STORE_NAME},
        "configDefineList": [
            {"key": "itemCountMax", "type": "integer", "default": 100, "description": "how many items one consumer keeps"},
        ],
    }

    def consumer_box_get(self):
        return self.box_get().setdefault(self.context.caller.service_id, {})

    @api(kind="command", description="an item of the calling instance written", callerKindList=["service"],
         params=[param("key", "string", "its key"), param("value", "any", "what it holds")])
    def itemPut(self, key, value):
        box = self.consumer_box_get()
        if key not in box and len(box) >= self.context.config["itemCountMax"]:
            raise ServiceError(-10, f"the store keeps {self.context.config['itemCountMax']} items of one consumer", {"limit": "itemCountMax"})
        box[key] = value
        return {"count": len(box)}

    @api(kind="query", description="the items of the calling instance", callerKindList=["service"], result=returns("object", "{ itemList }"))
    def itemList(self):
        return {"itemList": [{"key": key, "value": value} for key, value in sorted(self.consumer_box_get().items())]}

    @api(kind="command", description="an item of the calling instance removed", callerKindList=["service"], params=[param("key", "string", "its key")])
    def itemRemove(self, key):
        self.consumer_box_get().pop(key, None)
        return {}

    @api(kind="query", description="the instances that keep items here, with how many", callerKindList=["page", "kernel"], result=returns("object", "{ consumerList }"))
    def consumerList(self):
        return {"consumerList": [{"serviceId": service_id, "itemCount": len(box)} for service_id, box in sorted(self.box_get().items())]}


class TodoList(SampleBase):
    expose = {
        "meta": {"label": "Todo list", "description": "Todos of the account, kept in the store infra service.", "version": "1.0.0", "tagList": ["productivity", "sample"]},
        "dependencyList": [{"name": STORE_NAME, "isRequired": True, "onUnavailable": "report"}],
        "configDefineList": [
            {"key": "titleLengthMax", "type": "integer", "default": 60, "description": "the longest title a todo may have"},
            {"key": "isDoneShown", "type": "boolean", "default": True, "description": "whether todos that are done are listed"},
        ],
    }

    def todo_list_read(self):
        return [one["value"] for one in self.context.infra(STORE_NAME).itemList()["itemList"]]

    @api(kind="command", description="a todo added", params=[param("title", "string", "what is to do")], result=returns("object", "{ todo }"))
    def todoAdd(self, title):
        if not title.strip() or len(title) > self.context.config["titleLengthMax"]:
            raise ServiceError(-1, f"a title has 1 to {self.context.config['titleLengthMax']} characters")
        todo = {"todoId": self.context.id_make(), "title": title.strip(), "isDone": False, "time": self.context.time_text(self.context.time_ms), "by": self.context.caller.user["userId"]}
        self.context.infra(STORE_NAME).itemPut(key=todo["todoId"], value=todo)
        return {"todo": todo}

    @api(kind="query", description="the todos, the oldest first", result=returns("object", "{ todoList, openCount }"))
    def todoList(self):
        todo_list = self.todo_list_read()
        return {
            "todoList": [todo for todo in todo_list if self.context.config["isDoneShown"] or not todo["isDone"]],
            "openCount": len([todo for todo in todo_list if not todo["isDone"]]),
        }

    @api(kind="command", description="a todo marked done", params=[param("todoId", "string", "which one")])
    def todoDone(self, todoId):
        todo = next((one for one in self.todo_list_read() if one["todoId"] == todoId), None)
        if todo is None:
            raise ServiceError(-3, f"no todo {todoId}")
        self.context.infra(STORE_NAME).itemPut(key=todoId, value=dict(todo, isDone=True))
        return {}

    @api(kind="query", description="who the service sees: the caller of this call, the holder of the instance",
         params=[param("note", "string", "anything", default="")], result=returns("object", "{ caller, owner, name, kind, config, template }"))
    def whoAmI(self, note=""):
        caller = self.context.caller
        count = self.context.resource["callCount"]
        count["whoAmI"] = count.get("whoAmI", 0) + 1
        return {
            "caller": {"kind": caller.kind, "user": caller.user, "serviceId": caller.service_id, "clientInstanceId": caller.client_instance_id, "chain": list(caller.chain)},
            "owner": self.context.owner, "name": self.context.name, "kind": self.context.kind, "config": self.context.config,
            "template": self.context.template, "time": self.context.time_text(self.context.time_ms), "note": note,
        }

    @api(kind="query", description="how many todos are open: answered to anybody who knows the instance", callerKindList=["public", "page"],
         params=[param("word", "string", "what a caller without an account proves itself with", default="")], result=returns("object", "{ openCount, caller }"))
    def todoCountPublic(self, word=""):
        # an api answered to anybody checks what it is handed itself
        if self.context.caller.kind == "public" and word != "open sesame":
            raise ServiceError(-8, "the word is another one", {"reason": "wordWrong"})
        open_count = len([todo for todo in self.todo_list_read() if not todo["isDone"]])
        return {"openCount": open_count, "callerKind": self.context.caller.kind, "hasUser": self.context.caller.user is not None, "ownerId": self.context.owner["userId"]}

    @api(kind="query", description="how many todos there are: for other services only", callerKindList=["service"], result=returns("integer", "the count"))
    def todoCount(self):
        return len(self.todo_list_read())

    @api(kind="query", execution="async", description="the todos as one text: a job", params=[param("isFailing", "boolean", "refuse, to see a job that ends refused", default=False)],
         result=returns("object", "{ text }"))
    def todoExport(self, isFailing=False):
        if isFailing:
            raise ServiceError(-2, "the export was refused", {"reason": "sampleRefusal"})
        return {"text": "\n".join(f"[{'x' if todo['isDone'] else ' '}] {todo['title']}" for todo in self.todo_list_read()), "jobId": self.context.job_current.job_id}

    @api(kind="command", description="fails as a script fails that nobody foresaw")
    def crash(self):
        raise RuntimeError("a failure nobody foresaw")

    def health(self):
        """what the instance holds, and how it is."""
        count = len(self.todo_list_read())
        return {
            "health": "healthy", "message": "",
            "resourceList": [{"kind": "todo", "label": f"{count} todo(s)", "state": "kept", "timeSince": "", "note": "items of the store"}],
        }


class TodoStrict(TodoList):
    expose = dict(TodoList.expose, **{
        "meta": dict(TodoList.expose["meta"], label="Todo list (strict)"),
        "dependencyList": [{"name": STORE_NAME, "isRequired": True, "onUnavailable": "reject"}],
    })


class Profile(SampleBase):
    config_initial = {"language": "en"}
    expose = {
        "meta": {"label": "Profile", "description": "The settings of the account: one per account.", "version": "1.0.0", "tagList": ["sample"]},
        "instance": {"mode": "single"},
        "configDefineList": [
            {"key": "language", "type": "string", "default": "", "description": "the language of the account"},
            {"key": "fontScale", "type": "number", "default": 1.0, "description": "how large texts are drawn"},
        ],
    }

    @api(kind="query", description="the settings", result=returns("object", "{ language, fontScale }"))
    def settingGet(self):
        return {"language": self.context.config["language"], "fontScale": self.context.config["fontScale"]}


class Relay(SampleBase):
    expose = {
        "meta": {"label": "Relay", "description": "Calls other instances of the account: what the door between subsystems checks.", "version": "1.0.0", "tagList": ["sample"]},
    }

    @api(kind="query", description="asks the instance named to answer, which may ask on", callerKindList=["page", "service"],
         params=[param("serviceIdList", "array", "the instances to pass through, in order", default=None)], result=returns("object", "{ pathList }"))
    def relay(self, serviceIdList=None):
        id_list = list(serviceIdList or [])
        if not id_list:
            return {"pathList": [self.context.service_id], "userId": (self.context.caller.user or {}).get("userId", "")}
        answer = self.context.service_call({"serviceId": id_list[0]}, "relay", {"serviceIdList": id_list[1:]})
        return {"pathList": [self.context.service_id] + answer["pathList"], "userId": answer["userId"]}

    @api(kind="query", description="asks an infra service it never said it uses")
    def storeTry(self):
        return self.context.service_call({"infra": STORE_NAME}, "itemList", {})

    @api(kind="query", description="asks an api of another instance that is answered to services",
         params=[param("serviceId", "string", "an instance of the todo list")], result=returns("integer", "its count"))
    def todoCountOf(self, serviceId):
        return self.context.service_call({"serviceId": serviceId}, "todoCount", {})


class Probe(SampleBase):
    expose = {
        "meta": {"label": "Probe", "description": "Says what it sees: a throwaway service the check of a deployed subsystem walks its doors with.", "version": "1.0.0", "tagList": ["sample"]},
        "configDefineList": [{"key": "word", "type": "string", "default": "open sesame", "description": "what a caller without an account proves itself with"}],
    }

    def seen_get(self):
        caller = self.context.caller
        return {
            "caller": {"kind": caller.kind, "user": caller.user, "serviceId": caller.service_id, "chain": list(caller.chain)},
            "owner": self.context.owner, "serviceId": self.context.service_id, "name": self.context.name, "config": self.context.config,
            "time": self.context.time_text(self.context.time_ms),
        }

    @api(kind="query", description="who the service sees", callerKindList=["page", "service"], result=returns("object", "{ caller, owner, serviceId, name, config, time }"))
    def whoAmI(self):
        return self.seen_get()

    @api(kind="query", description="the same, answered to anybody who knows the word of the instance", callerKindList=["public"],
         params=[param("word", "string", "the word of the instance (its config)", default="")], result=returns("object", "what whoAmI answers"))
    def wordPublic(self, word=""):
        if word != self.context.config["word"]:
            raise ServiceError(-8, "the word is another one", {"reason": "wordWrong"})
        return self.seen_get()

    @api(kind="query", execution="async", description="a job that takes a while", params=[param("second", "integer", "how long", default=1)], result=returns("object", "{ second, jobId }"))
    def slowJob(self, second=1):
        time.sleep(max(0, min(int(second), 60)))
        return {"second": second, "jobId": self.context.job_current.job_id}

    @api(kind="query", description="asks another instance of the account who it sees: the door between subsystems",
         params=[param("serviceId", "string", "the other instance")], result=returns("object", "what its whoAmI answers"))
    def peerAsk(self, serviceId):
        return self.context.service_call({"serviceId": serviceId}, "whoAmI", {})

    def health(self):
        return {"health": "healthy", "message": "", "resourceList": [{"kind": "probe", "label": "nothing that costs", "state": "idle", "timeSince": "", "note": ""}]}


SAMPLE_CLASS_BY_NAME = {"store": Store, "todo-list": TodoList, "todo-strict": TodoStrict, "profile": Profile, "relay": Relay, "probe": Probe}


def sample_provider_make(name, resource, subsystem_call=None, time_ms_get=None):
    """the provider of one sample: its script behind the frame, sharing the resource of the others."""
    return ServiceProvider(SAMPLE_CLASS_BY_NAME[name], lambda: resource, subsystem_call, time_ms_get)
