# ensure all aws resource instances of the livestream, in dependency order:
#   the roles that may make a channel, in the user pool (groups)
#   -> data table
#   -> the security group of the engines, in every region an engine may run
#   -> the edge (bucket, key value store, function, distribution)     engine_architect.py
#   -> the schedule group -> the provider role -> the provider function
#   -> the role the scheduler invokes the provider with
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# what was made is saved to config_gen.yaml. what every resource is for:
# livestream_impl.md.
#
# NOTHING here costs by the hour: an engine (an ec2 instance) is started by the
# provider when a channel goes on air, and terminated when it goes off.
#
# the service is no service of its own address: it is asked by the service
# subsystem (/_doc_page_service) alone, which is told of it by
# service_register.py (run after this script). the subsystem's api endpoint is
# read from its config_gen.yaml: an engine reports there.
#
# an aws call denied to the deploying iam user does not stop the script: it
# is recorded, the steps that do not depend on it go on, and the list is
# printed at the end with the iam statements to attach (exit code 2); then
# run again.
#
# ensure everything:            python3 ensure_architect.py
# delete everything:            python3 ensure_architect.py --delete all
# delete under an old prefix:   python3 ensure_architect.py --delete all --assume-prefix xxx

import json
import sys
from pathlib import Path

DIR_SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(DIR_SELF.parent))

from aws_utils import (
    delete_confirm,
    denied_report,
    lambda_delete,
    lambda_log_group_delete,
    lambda_role_delete,
    lambda_role_ensure,
    lambda_zip_build,
    schedule_group_delete,
    schedule_group_ensure,
    scheduler_role_ensure,
    step_try,
)
from aws_utils.lambda_dep_util import dep_dir_ensure
from aws_utils.service_architect_util import (
    access_group_list_ensure,
    data_table_delete,
    data_table_ensure,
    ensure_args_parse,
    function_ensure,
    policy_build,
    statement_data_table,
    statement_logs,
)
from config_gen import (
    CONFIG_KEY,
    DIR_BACKEND,
    DIR_GENERATED,
    SUB_NAME_AUTH,
    aws_client_make,
    config_gen_load,
    config_gen_save,
    config_load,
    subsystem_gen_load,
    module_shared_list_get,
    names_build,
    service_config_build,
    sub_gen_load,
)
from engine_architect import LAMBDA_REQUIREMENT_LIST, edge_delete, edge_ensure, security_group_delete, security_group_ensure

GROUP_DESCRIPTION = "A role that may make channels at the livestream service (the audience of its service template), given by the sign-up policy of its product"


# -------------------------------------------------------------- the provider


def provider_role_policy_build(config, names, region, account_id, edge):
    """what the provider does: the rows of its table; the engines (launched
    with the tag of this deployment, and only what carries that tag is
    terminated); the entries of the edge; the schedules of its group, handed
    the role the scheduler invokes it with."""
    prefix = config["name_prefix"]
    arn_scheduler_role = f"arn:aws:iam::{account_id}:role/{names['scheduler_role']}"
    statement_list = [
        statement_logs(),
        statement_data_table(names["table_data"], region, account_id),
        {
            "Sid": "EngineLaunch",
            "Effect": "Allow",
            "Action": ["ec2:RunInstances", "ec2:CreateTags"],
            "Resource": "*",
        },
        {
            "Sid": "EngineRead",
            "Effect": "Allow",
            "Action": ["ec2:DescribeInstances", "ec2:DescribeSecurityGroups", "ec2:DescribeSubnets", "ec2:DescribeVpcs"],
            "Resource": "*",
        },
        {
            "Sid": "EngineEnd",
            "Effect": "Allow",
            "Action": ["ec2:TerminateInstances"],
            "Resource": f"arn:aws:ec2:*:{account_id}:instance/*",
            "Condition": {"StringEquals": {"ec2:ResourceTag/name-prefix": prefix}},
        },
        {
            # the public parameter naming the machine image of an engine, in every region (config: engine.image_parameter)
            "Sid": "EngineImage",
            "Effect": "Allow",
            "Action": ["ssm:GetParameter"],
            "Resource": f"arn:aws:ssm:*::parameter{config[CONFIG_KEY]['engine']['image_parameter']}",
        },
        {
            "Sid": "SessionSchedule",
            "Effect": "Allow",
            "Action": ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule", "scheduler:GetSchedule"],
            "Resource": f"arn:aws:scheduler:{region}:{account_id}:schedule/{names['schedule_group']}/*",
        },
        {
            "Sid": "SessionScheduleRole",
            "Effect": "Allow",
            "Action": ["iam:PassRole"],
            "Resource": arn_scheduler_role,
            "Condition": {"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}},
        },
    ]
    if edge and edge.get("edge_store_arn"):
        statement_list.append({
            "Sid": "EdgeStore",
            "Effect": "Allow",
            "Action": [
                "cloudfront-keyvaluestore:DescribeKeyValueStore", "cloudfront-keyvaluestore:GetKey",
                "cloudfront-keyvaluestore:PutKey", "cloudfront-keyvaluestore:DeleteKey",
            ],
            "Resource": edge["edge_store_arn"],
        })
    return policy_build(statement_list)


def provider_zip_build(config):
    """the zip of the provider: the script and its adapters, the frame of a
    provider and what a service script is declared with, what an engine is
    booted with, and the packages the runtime of lambda has not."""
    dir_dep = dep_dir_ensure(DIR_GENERATED, LAMBDA_REQUIREMENT_LIST, config[CONFIG_KEY]["lambda"]["provider"]["runtime"])
    return lambda_zip_build(DIR_BACKEND, module_shared_list_get(config), [dir_dep])


def provider_env_build(names, service_config):
    return {
        "TABLE_DATA": names["table_data"],
        "SERVICE_CONFIG": json.dumps(service_config, separators=(",", ":"), sort_keys=True),
    }


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]
    service = config[CONFIG_KEY]
    subsystem_gen = subsystem_gen_load()

    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    scheduler = aws_client_make(config, "scheduler")
    account_id = aws_client_make(config, "sts").get_caller_identity()["Account"]

    # who may make a channel is said by roles (config: use.role_list, kept by the subsystem once the
    # template is registered): each must be a group of the user pool, or nobody can be given it
    role_list = list(service["use"].get("role_list") or [])
    if role_list:
        pool_id = sub_gen_load(SUB_NAME_AUTH, "cognito")["user_pool_id"]
        access_group_list_ensure(aws_client_make(config, "cognito-idp"), pool_id, role_list, GROUP_DESCRIPTION)

    step_try(f"the data table {names['table_data']}", data_table_ensure, dynamodb, names["table_data"])

    # where an engine may run: the security group of the engines, of the same name in each region
    security_group_by_region = {}
    for region_engine in service["engine"]["region_list"]:
        is_ok, group_id = step_try(
            f"the security group {names['security_group']} of the engines in {region_engine} (without it no engine starts there)",
            security_group_ensure, config, names, region_engine,
        )
        if is_ok:
            security_group_by_region[region_engine] = group_id

    # the one address everything a browser opens goes through
    _is_ok, edge = step_try("the edge (bucket, key value store, function, distribution)", edge_ensure, config, names)
    edge = edge or {}

    step_try(
        f"the schedule group {names['schedule_group']} (the schedules that end sessions at their end time)",
        schedule_group_ensure, scheduler, names["schedule_group"], {"name-prefix": config["name_prefix"]},
    )
    arn_function = f"arn:aws:lambda:{region}:{account_id}:function:{names['provider_function']}"
    arn_scheduler_role = f"arn:aws:iam::{account_id}:role/{names['scheduler_role']}"
    service_config = service_config_build(
        config, names,
        edge={"domain": edge["edge_domain"], "url": edge["edge_url"], "storeArn": edge["edge_store_arn"]} if edge.get("edge_domain") else None,
        subsystem_url=subsystem_gen["api_endpoint"],
        schedule={"group": names["schedule_group"], "roleArn": arn_scheduler_role, "targetArn": arn_function},
    )

    zip_bytes = provider_zip_build(config)
    print(f"deployment zip of the provider: {len(zip_bytes)} bytes")
    is_role_ok, provider_role_arn = step_try(
        f"the provider role {names['provider_role']}",
        lambda_role_ensure, iam, names["provider_role"], provider_role_policy_build(config, names, region, account_id, edge),
    )
    provider_arn = None
    if is_role_ok:
        _is_ok, provider_arn = step_try(
            f"the provider lambda {names['provider_function']}",
            function_ensure, lambda_client, names["provider_function"], service["lambda"]["provider"], provider_role_arn,
            provider_env_build(names, service_config), zip_bytes,
        )
    # made after the function: the role names the function it may invoke
    step_try(
        f"the role {names['scheduler_role']} the scheduler invokes the provider with",
        scheduler_role_ensure, iam, names["scheduler_role"], account_id, [arn_function],
    )

    config_gen = config_gen_load()
    config_gen[CONFIG_KEY] = dict(config_gen.get(CONFIG_KEY) or {}, **edge, **{
        "table_data": names["table_data"],
        "provider_function": names["provider_function"],
        "provider_function_arn": provider_arn,
        "provider_role": names["provider_role"],
        "provider_role_arn": provider_role_arn if is_role_ok else None,
        "schedule_group": names["schedule_group"],
        "scheduler_role": names["scheduler_role"],
        "security_group_by_region": security_group_by_region,
        "subsystem_api_endpoint": subsystem_gen["api_endpoint"],
    })
    config_gen_save(config_gen)
    print("saved to config_gen.yaml")
    if edge.get("edge_url"):
        print(f"the edge: {edge['edge_url']} (the watch page is placed by ensure_frontend.py)")
    print("next: python3 service_register.py (the template registered at the backend service subsystem)")


def architecture_delete(config, names):
    """everything of the sub-project, removed. an engine still running is
    terminated first: nothing is left that costs."""
    delete_confirm(
        f"All livestream AWS resources with prefix {config['name_prefix']!r} will be deleted: every channel's key, "
        "links and history, the edge, and any engine that is running. The template stays registered at the service "
        "subsystem until service_register.py --remove; its channels there are then answered as gone. The groups of the "
        "user pool stay."
    )
    from livestream_engine import Ec2Launcher  # noqa: E402  backend/ is on the path (engine_architect puts it there)

    launcher = Ec2Launcher(lambda service, region: aws_client_make(config, service, region), config["name_prefix"])
    for region_engine in config[CONFIG_KEY]["engine"]["region_list"]:
        for one in step_try(f"the engines of this deployment in {region_engine}", launcher.list, region_engine)[1] or []:
            if one["state"] in ("pending", "running", "stopping", "stopped"):
                step_try(f"terminate the engine {one['instanceId']}", launcher.terminate, region_engine, one["instanceId"])
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    step_try(f"delete the schedule group {names['schedule_group']}", schedule_group_delete, aws_client_make(config, "scheduler"), names["schedule_group"])
    step_try(f"delete the lambda {names['provider_function']}", lambda_delete, lambda_client, names["provider_function"])
    step_try(
        f"delete the log group of the lambda {names['provider_function']}",
        lambda_log_group_delete, aws_client_make(config, "logs"), names["provider_function"],
    )
    for role_key in ("provider_role", "scheduler_role"):
        step_try(f"delete the role {names[role_key]}", lambda_role_delete, iam, names[role_key])
    step_try("delete the edge", edge_delete, config, names)
    for region_engine in config[CONFIG_KEY]["engine"]["region_list"]:
        step_try(f"delete the security group of the engines in {region_engine}", security_group_delete, config, names, region_engine)
    step_try(f"delete the table {names['table_data']}", data_table_delete, aws_client_make(config, "dynamodb"), names["table_data"])


def main():
    args = ensure_args_parse("ensure or delete the livestream architecture")
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)
    if args.delete == "all":
        architecture_delete(config, names)
    else:
        architecture_ensure(config, names)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
