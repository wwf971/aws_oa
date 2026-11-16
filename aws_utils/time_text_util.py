# the time text of the project (time-format.md): 20261020_18495741+09, the
# local time to 10 ms followed by the zone in whole hours. pure: no clock.
#
# this module must stay standalone (stdlib only, no imports from the rest of
# aws_utils), because lambda backends do not have the aws_utils package: the
# ensure scripts zip THIS FILE into the deployment zip at the top level
# (lambda_zip_build(..., [PATH_TIME_TEXT_UTIL])), and the backend imports it
# as a top level module:
#
#   from time_text_util import time_text_get, time_zone_parse
#
# a request names its zone as "+09" (timeZone of a write); a service keeps a
# time as the unix time in milliseconds, or as this text itself.

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

# for lambda_zip_build path_list_extra of sub-projects whose backend writes times
PATH_TIME_TEXT_UTIL = Path(__file__).resolve()

ZONE_REGEX = re.compile(r"^([+-])(\d{2})$")
ZONE_HOUR_MIN = -12
ZONE_HOUR_MAX = 14


def time_zone_parse(text):
    """'+09' -> 540: the zone a write names (timeZone), in minutes. None for
    a text that is not a zone."""
    match = ZONE_REGEX.match(text) if isinstance(text, str) else None
    if match is None:
        return None
    hour = int(match.group(2)) * (-1 if match.group(1) == "-" else 1)
    if hour < ZONE_HOUR_MIN or hour > ZONE_HOUR_MAX:
        return None
    return hour * 60


def time_text_get(time_ms, zone_min=0):
    """20261020_18495741+09 of a unix time in milliseconds, in a zone given in minutes."""
    zone_hour = int(zone_min) // 60 if zone_min >= 0 else -(int(-zone_min) // 60)
    time_local = datetime.fromtimestamp(int(time_ms) // 1000, timezone.utc) + timedelta(hours=zone_hour)
    centisecond = (int(time_ms) % 1000) // 10
    return (
        f"{time_local.strftime('%Y%m%d_%H%M%S')}{centisecond:02d}"
        f"{'-' if zone_hour < 0 else '+'}{abs(zone_hour):02d}"
    )
