# how the share service asks the storage service a route as an account: its
# peer door (/_doc_page_storage/doc_page_storage_impl.md#the-peer-door), the
# function of the storage service invoked with an event { kind: "peer", ... }.
# the role of this function may invoke that one (ensure_architect.py).
# ../test_memory.py MemoryStoragePeer has the same call, over a storage
# service in memory.
#
#   call(user_id, method, path, args, time_zone=None, client_instance_id="")
#     -> the answer of the storage service itself, { code, message?, data? }

import json

EVENT_KIND_PEER = "peer"
CODE_FAILURE = -1


class StoragePeer:
    def __init__(self, lambda_client, function_name):
        self.lambda_client = lambda_client
        self.function_name = function_name

    def call(self, user_id, method, path, args=None, time_zone=None, client_instance_id=""):
        event = {"kind": EVENT_KIND_PEER, "userId": user_id or "", "method": method, "path": path, "args": args or {}}
        if time_zone is not None:
            event["timeZone"] = time_zone
        if client_instance_id:
            event["clientInstanceId"] = client_instance_id
        answer = self.lambda_client.invoke(
            FunctionName=self.function_name, InvocationType="RequestResponse", Payload=json.dumps(event).encode("utf-8"),
        )
        payload = json.loads(answer["Payload"].read() or b"null")
        if answer.get("FunctionError") or not isinstance(payload, dict) or not isinstance(payload.get("code"), int):
            # the function threw, timed out, or answered more than an invocation carries
            return {"code": CODE_FAILURE, "message": "the service failed: the storage service did not answer"}
        return payload
