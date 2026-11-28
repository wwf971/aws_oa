# the client instance of a request: which running copy of a frontend (a tab,
# a window of the desktop app, a run of the mobile app, a script) sent it.
# design: @react-doc/main/doc_page_impl_client_instance.md
#
# a client names itself with a temporary random id and sends it in the
# header X-Client-Instance-Id with every request. a service writes it beside
# the user id wherever it reports a change (the actor of a notification), so
# every instance can tell its own changes from those made elsewhere. it is a
# name, not a credential: nothing is ever authorized by it.
#
# a service taking part:
#   - reads it in the door of its lambda:  client_instance_id_read(header_dict)
#   - allows it in the cors of its http api (CLIENT_INSTANCE_CORS_HEADER)
#   - says so in its status route:         clientInstanceHeader: CLIENT_INSTANCE_HEADER
#     (a browser refuses every request carrying a header the cors does not
#     allow, so a client sends it only to a service that says it takes it)
#
# this module must stay standalone (stdlib only), like id_util.py: the ensure
# scripts zip THIS FILE into the deployment zip at the top level
# (lambda_zip_build(..., [PATH_CLIENT_INSTANCE_UTIL])), and the backend
# imports it as a top level module:
#
#   from client_instance_util import client_instance_id_read

import re
from pathlib import Path

CLIENT_INSTANCE_HEADER = "X-Client-Instance-Id"
# how the header is named in a cors configuration and in a header dict whose
# keys were lower cased
CLIENT_INSTANCE_CORS_HEADER = CLIENT_INSTANCE_HEADER.lower()
# react-doc makes 16 characters; a service accepts any id of this grammar
CLIENT_INSTANCE_ID_REGEX = re.compile(r"^[0-9a-z]{8,64}$")

PATH_CLIENT_INSTANCE_UTIL = Path(__file__).resolve()


def client_instance_id_is(text):
    return isinstance(text, str) and CLIENT_INSTANCE_ID_REGEX.match(text) is not None


def client_instance_id_read(header_dict):
    """the client instance id of a request from its headers (any case of the
    header name): '' when the request names none; ValueError with a message
    for the answer when it names one out of the grammar (a service answers
    -1, as for any value out of its grammar)."""
    value = ""
    for key, one in (header_dict or {}).items():
        if isinstance(key, str) and key.lower() == CLIENT_INSTANCE_CORS_HEADER:
            value = one
            break
    if value is None or value == "":
        return ""
    if not client_instance_id_is(value):
        raise ValueError(
            f"{CLIENT_INSTANCE_HEADER} is not a client instance id ([0-9a-z]{{8,64}}): {str(value)[:80]!r}"
        )
    return value


def actor_build(user_id, client_instance_id):
    """who made a change, as a notification says it: the account and the
    instance it came from ('' when the request named none)."""
    return {"userId": user_id or "", "clientInstanceId": client_instance_id or ""}
