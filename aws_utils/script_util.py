# helpers for the ensure/test scripts themselves, shared by all sub-projects:
# the typed delete confirmation, the preferred timestamp formats
# (time-format.md), the step/check test reporting, and the record of aws
# calls denied to the deploying iam user.

import json
import re
from datetime import datetime

from botocore.exceptions import ClientError


def delete_confirm(text_warning):
    """print the warning and demand the confirm-YYYYMMDD string of today."""
    text_expected = f"confirm-{datetime.now().strftime('%Y%m%d')}"
    print(text_warning)
    text_actual = input(f"Type {text_expected} to confirm: ").strip()
    if text_actual != text_expected:
        raise SystemExit("delete cancelled: confirmation did not match")


def timestamp_make():
    """preferred display format, e.g. 20260830_04390000+09 (time-format.md)."""
    time_now = datetime.now().astimezone()
    offset_sec = int(time_now.utcoffset().total_seconds())
    offset_sign = "+" if offset_sec >= 0 else "-"
    offset_hour = abs(offset_sec) // 3600
    centisecond = time_now.microsecond // 10000
    return (
        f"{time_now.strftime('%Y%m%d_%H%M%S')}{centisecond:02d}"
        f"{offset_sign}{offset_hour:02d}"
    )


def timestamp_resource_make():
    """timestamp for aws resource names. lambda/table/role names only allow
    letters, digits, '-' and '_', so the timezone sign of the preferred time
    format is written as p (+) / m (-): e.g. 20260830_04390000p09."""
    time_now = datetime.now().astimezone()
    offset_sec = int(time_now.utcoffset().total_seconds())
    offset_sign = "p" if offset_sec >= 0 else "m"
    offset_hour = abs(offset_sec) // 3600
    centisecond = time_now.microsecond // 10000
    return (
        f"{time_now.strftime('%Y%m%d_%H%M%S')}{centisecond:02d}"
        f"{offset_sign}{offset_hour:02d}"
    )


# ------------------------------------------------------------- test reporting

CHECK_COUNT = 0


class TestFail(Exception):
    pass


def step(text):
    print(f"\n== {text}")


def check(is_ok, text):
    global CHECK_COUNT
    CHECK_COUNT += 1
    print(f"  [{'pass' if is_ok else 'FAIL'}] {text}")
    if not is_ok:
        raise TestFail(text)


def check_count():
    return CHECK_COUNT


# --------------------------------------------------------- denied aws calls
#
# the deploying iam user is allowed a limited set of actions. an ensure / test
# script does not stop at the first denied call, and never reaches the same
# effect another way: it records what was denied, goes on with the steps that
# do not depend on it, and prints the list (with the iam statements to attach)
# at its end. re-running the script after the permission is added does the rest.

DENIED_CODE_LIST = ("AccessDenied", "AccessDeniedException")
DENIED_PATTERN = re.compile(
    r"not authorized to perform: (\S+) on resource: (.+?)"
    r"(?: because | with an explicit deny|$)"
)

# who the denial was said to: "User: arn:aws:iam::123456789012:user/deploy is not authorized ..."
DENIED_PRINCIPAL_PATTERN = re.compile(r"User: (\S+) is not authorized")

DENIED_LIST = []


def denied_parse(error):
    """(action, resource) of an aws error that is an access denial, e.g.
    ("cognito-idp:SetUserPoolMfaConfig", "arn:aws:cognito-idp:...:userpool/..."),
    or None when the error is something else."""
    if not isinstance(error, ClientError):
        return None
    error_info = error.response.get("Error", {})
    if error_info.get("Code") not in DENIED_CODE_LIST:
        return None
    match = DENIED_PATTERN.search(error_info.get("Message", ""))
    if match is None:
        return error.operation_name, "(resource not named by aws)"
    return match.group(1), match.group(2).strip()


def denied_record(error, text_need, action_also_list=None):
    """remember a denied aws call; text_need says what could not be done
    because of it. action_also_list: further actions the same step calls on
    the same resource after the denied one (not tried yet, so not known to be
    denied); the printed iam policy allows them too, so one round of adding
    permissions is enough. returns False when the error is not an access
    denial, so the caller raises it again."""
    denied = denied_parse(error)
    if denied is None:
        return False
    action, resource = denied
    action_also_list = [name for name in action_also_list or [] if name != action]
    principal_match = DENIED_PRINCIPAL_PATTERN.search(error.response.get("Error", {}).get("Message", ""))
    DENIED_LIST.append(
        {
            "action": action, "resource": resource, "need": text_need, "action_also_list": action_also_list,
            "principal": principal_match.group(1) if principal_match else "",
        }
    )
    print(f"  DENIED {action} on {resource}")
    print(f"         not done: {text_need}")
    return True


def step_try(text_need, func, *args, action_also_list=None, **kwargs):
    """run one step of a script. returns (True, value of func); when an aws
    call inside the step is denied, the denial is recorded and (False, None)
    is returned. any other error is raised. action_also_list: see
    denied_record."""
    try:
        return True, func(*args, **kwargs)
    except ClientError as error:
        if not denied_record(error, text_need, action_also_list):
            raise
        return False, None


def denied_list():
    return list(DENIED_LIST)


def denied_policy_build():
    """iam policy document allowing every recorded denied action, one
    statement per resource."""
    action_list_by_resource = {}
    for denied in DENIED_LIST:
        action_list = action_list_by_resource.setdefault(denied["resource"], [])
        for action in [denied["action"]] + denied["action_also_list"]:
            if action not in action_list:
                action_list.append(action)
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": action_list, "Resource": resource}
            for resource, action_list in action_list_by_resource.items()
        ],
    }


def denied_report():
    """print the recorded denied calls and the iam policy that allows them.
    returns how many there are."""
    if not DENIED_LIST:
        return 0
    print(f"\n== {len(DENIED_LIST)} aws call(s) were denied to the deploying iam user")
    for denied in DENIED_LIST:
        print(f"  {denied['action']}")
        print(f"    on       {denied['resource']}")
        print(f"    not done {denied['need']}")
        if denied["action_also_list"]:
            print(f"    the same step then calls {', '.join(denied['action_also_list'])} (not tried yet)")
    principal_list = sorted({denied["principal"] for denied in DENIED_LIST if denied.get("principal")})
    print("\niam policy to attach to the deploying iam user (then run this script again):")
    print(json.dumps(denied_policy_build(), indent=2))
    # the deploy user is whoever owns the access key of /config/config.0.yaml: aws says its arn
    # in the denial, so nobody has to remember which user that is
    for principal in principal_list:
        print(f"the deploying iam user is: {principal}")
    print("how to attach it: /doc/aws_oa_impl.md#giving-the-deploy-user-a-permission")
    return len(DENIED_LIST)
