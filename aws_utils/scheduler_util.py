# eventbridge scheduler: the group of the schedules of a sub-project and the
# role its schedules invoke their target with, ensure/delete, shared by all
# sub-projects. a schedule itself is made at run time by the service that
# needs it (one-time, at a moment, deleted by the scheduler after it ran):
# only where they live and what they may do is ensured here.
#
# a schedule group has no fee, nor has a schedule; an invocation is billed
# per million.

import json

TRUST_SERVICE_SCHEDULER = "scheduler.amazonaws.com"


def schedule_group_ensure(scheduler, group_name, tag_dict=None):
    """the group of that name; returns its arn."""
    try:
        group = scheduler.get_schedule_group(Name=group_name)
        print(f"schedule group already exists: {group_name}")
        return group["Arn"]
    except scheduler.exceptions.ResourceNotFoundException:
        pass
    arn = scheduler.create_schedule_group(
        Name=group_name, Tags=[{"Key": key, "Value": value} for key, value in (tag_dict or {}).items()],
    )["ScheduleGroupArn"]
    print(f"schedule group created: {group_name}")
    return arn


def schedule_group_delete(scheduler, group_name):
    """the group with every schedule in it (the scheduler removes them)."""
    try:
        scheduler.delete_schedule_group(Name=group_name)
        print(f"schedule group deletion started: {group_name} (its schedules go with it)")
    except scheduler.exceptions.ResourceNotFoundException:
        print(f"schedule group does not exist: {group_name}")


def schedule_name_list(scheduler, group_name):
    """the names of the schedules of a group ([] when the group is not there)."""
    name_list = []
    params = {"GroupName": group_name}
    try:
        while True:
            answer = scheduler.list_schedules(**params)
            name_list.extend(one["Name"] for one in answer.get("Schedules", []))
            if not answer.get("NextToken"):
                return name_list
            params["NextToken"] = answer["NextToken"]
    except scheduler.exceptions.ResourceNotFoundException:
        return []


def scheduler_role_ensure(iam, role_name, account_id, function_arn_list):
    """the role the scheduler assumes to invoke the functions listed (the
    targets of the schedules): trusted by the scheduler for schedules of this
    account only, with one inline policy named {role_name}-policy. returns the
    role arn. removed with lambda_role_delete (the same form of role)."""
    trust_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": TRUST_SERVICE_SCHEDULER},
                "Action": "sts:AssumeRole",
                "Condition": {"StringEquals": {"aws:SourceAccount": account_id}},
            }
        ],
    }
    try:
        role_arn = iam.get_role(RoleName=role_name)["Role"]["Arn"]
        print(f"role already exists: {role_name}")
    except iam.exceptions.NoSuchEntityException:
        role_arn = iam.create_role(RoleName=role_name, AssumeRolePolicyDocument=json.dumps(trust_policy))["Role"]["Arn"]
        print(f"role created: {role_name}")
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName=f"{role_name}-policy",
        PolicyDocument=json.dumps({
            "Version": "2012-10-17",
            "Statement": [{"Sid": "InvokeTargets", "Effect": "Allow", "Action": "lambda:InvokeFunction", "Resource": list(function_arn_list)}],
        }),
    )
    print("  role inline policy: ok")
    return role_arn
