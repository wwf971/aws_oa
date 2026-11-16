# random id issuing, shared by all sub-projects (id-format.md): an id is a
# plain random 0-9 a-z string with no semantic prefix/suffix.
#
# this module must stay standalone (stdlib only, no imports from the rest of
# aws_utils), because lambda backends do not have the aws_utils package: the
# ensure scripts zip THIS FILE into the deployment zip at the top level
# (lambda_zip_build(..., [PATH_ID_UTIL])), and the backend code imports it as
# a top level module:
#
#   from id_util import id_generate

import secrets
import string
from pathlib import Path

ID_LENGTH = 16
ID_CHARS = string.digits + string.ascii_lowercase

# for lambda_zip_build path_list_extra of sub-projects whose backend uses ids
PATH_ID_UTIL = Path(__file__).resolve()


def id_generate(length=ID_LENGTH):
    return "".join(secrets.choice(ID_CHARS) for _ in range(length))


# ------------------------------------------------------------------ ms_48 ids
#
# the second id format of id-format.md, for ids that carry their creation
# time: a 64-bit number whose high 48 bits are the unix time in milliseconds
# and whose low 16 bits are a random offset, displayed in base 36 (0-9 a-z).
# sorting ids of the same length sorts by creation time.
#
#   high |-------48bit------|---16bit---| low
#   high |---unix_stamp_ms--|---offset--| low

MS48_OFFSET_BIT = 16
# 2^64 - 1 in base 36 has 13 digits
MS48_LENGTH_MAX = 13


def base36_encode(value):
    if value == 0:
        return "0"
    digit_list = []
    while value > 0:
        value, remainder = divmod(value, 36)
        digit_list.append(ID_CHARS[remainder])
    return "".join(reversed(digit_list))


def id_ms48_generate(is_used=None, time_ms=None):
    """a new ms_48 id. is_used(id): true when the id exists already where it
    will be stored; a new offset is drawn until the id is free. time_ms: the
    unix time in milliseconds the id carries, now when absent."""
    import time

    while True:
        time_value = int(time.time() * 1000) if time_ms is None else int(time_ms)
        offset = secrets.randbelow(1 << MS48_OFFSET_BIT)
        id_text = base36_encode((time_value << MS48_OFFSET_BIT) | offset)
        if is_used is None or not is_used(id_text):
            return id_text


def id_ms48_is(value):
    """true for a text that can be an ms_48 id: 1 to 13 characters of 0-9 a-z."""
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MS48_LENGTH_MAX
        and all(character in ID_CHARS for character in value)
    )


def id_ms48_time_get(id_text):
    """the unix time in milliseconds an ms_48 id was created at."""
    return int(id_text, 36) >> MS48_OFFSET_BIT
