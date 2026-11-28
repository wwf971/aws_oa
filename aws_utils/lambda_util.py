# lambda function + its execution role: ensure/delete, shared by all
# sub-projects. the role policy differs per sub-project and is passed in
# by the caller; the trust policy (lambda assumes the role) is fixed here.

import hashlib
import io
import json
import time
import zipfile
from base64 import b64encode
from pathlib import Path

TRUST_POLICY_LAMBDA = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Principal": {"Service": "lambda.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }
    ],
}


def lambda_zip_build(dir_backend, path_list_extra=None):
    """deployment zip of all *.py directly under dir_backend (boto3 comes
    with the lambda runtime, no packaging of dependencies). path_list_extra:
    additional files zipped in at the top level, e.g. a library file exposed
    by another sub-project."""
    path_list = sorted(Path(dir_backend).glob("*.py"))
    for path_extra in path_list_extra or []:
        path_list.append(Path(path_extra))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for path in path_list:
            zip_file.write(path, path.name)
    return buffer.getvalue()


def lambda_role_ensure(iam, role_name, policy):
    """execution role with the lambda trust policy and one inline policy
    named {role_name}-policy. returns the role arn."""
    try:
        role_arn = iam.get_role(RoleName=role_name)["Role"]["Arn"]
        print(f"role already exists: {role_name}")
    except iam.exceptions.NoSuchEntityException:
        role_arn = iam.create_role(
            RoleName=role_name, AssumeRolePolicyDocument=json.dumps(TRUST_POLICY_LAMBDA)
        )["Role"]["Arn"]
        print(f"role created: {role_name}")

    # put_role_policy overwrites, so it is idempotent by itself
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName=f"{role_name}-policy",
        PolicyDocument=json.dumps(policy),
    )
    print("  role inline policy: ok")
    return role_arn


def lambda_function_ensure(
    lambda_client, function_name, lambda_config, role_arn, env, zip_bytes, assume_wait_sec=120
):
    """lambda_config: {runtime, memory_mb, timeout_sec} block from sub-project
    config. handler is fixed to lambda_function.lambda_handler.
    assume_wait_sec: how long the creation is retried while lambda can not
    assume the role yet; a script that has just created the role passes
    several minutes."""
    try:
        existing = lambda_client.get_function(FunctionName=function_name)
    except lambda_client.exceptions.ResourceNotFoundException:
        # a freshly created role takes time to become assumable by lambda:
        # measured minutes, not seconds (/doc/aws_oa_impl.md#iam-propagation),
        # which is why test scripts reuse persistent roles instead of
        # recreating them. the retry window here covers the remaining gap
        attempt_max = max(1, int(assume_wait_sec) // 5)  # one attempt per 5 sec
        for attempt in range(attempt_max):
            try:
                function_arn = lambda_client.create_function(
                    FunctionName=function_name,
                    Runtime=lambda_config["runtime"],
                    Role=role_arn,
                    Handler="lambda_function.lambda_handler",
                    Code={"ZipFile": zip_bytes},
                    Timeout=lambda_config["timeout_sec"],
                    MemorySize=lambda_config["memory_mb"],
                    Environment={"Variables": env},
                )["FunctionArn"]
                print(f"lambda created: {function_name}")
                return function_arn
            except lambda_client.exceptions.InvalidParameterValueException as error:
                if "assume" not in str(error).lower() or attempt == attempt_max - 1:
                    raise
                print("  waiting for role to become assumable...")
                time.sleep(5)

    function_conf = existing["Configuration"]
    print(f"lambda already exists: {function_name}")

    conf_desired = {
        "Runtime": lambda_config["runtime"],
        "Timeout": lambda_config["timeout_sec"],
        "MemorySize": lambda_config["memory_mb"],
        "Role": role_arn,
    }
    env_current = function_conf.get("Environment", {}).get("Variables", {})
    diff_keys = [key for key, value in conf_desired.items() if function_conf.get(key) != value]
    if env_current != env:
        diff_keys.append("Environment")
    if diff_keys:
        lambda_client.update_function_configuration(
            FunctionName=function_name, Environment={"Variables": env}, **conf_desired
        )
        lambda_client.get_waiter("function_updated_v2").wait(FunctionName=function_name)
        print(f"  configuration updated: {', '.join(diff_keys)}")
    else:
        print("  configuration ok")

    sha_local = b64encode(hashlib.sha256(zip_bytes).digest()).decode()
    if function_conf["CodeSha256"] == sha_local:
        print("  code ok")
    else:
        lambda_client.update_function_code(FunctionName=function_name, ZipFile=zip_bytes)
        lambda_client.get_waiter("function_updated_v2").wait(FunctionName=function_name)
        print("  code updated")
    return function_conf["FunctionArn"]


def lambda_invoke_permission_ensure(lambda_client, function_name, region, account_id, api_id, statement_id="apigateway-invoke"):
    """api gateway (the api api_id) may invoke the function. statement_id
    names the permission: a function behind two apis (an http api and the
    websocket api of its notification channel) has one of each. a permission
    of that id for another api (one made again) is replaced."""
    source_arn = f"arn:aws:execute-api:{region}:{account_id}:{api_id}/*"

    def add():
        lambda_client.add_permission(
            FunctionName=function_name,
            StatementId=statement_id,
            Action="lambda:InvokeFunction",
            Principal="apigateway.amazonaws.com",
            SourceArn=source_arn,
        )

    try:
        add()
        print(f"lambda invoke permission added for api gateway ({statement_id})")
        return
    except lambda_client.exceptions.ResourceConflictException:
        pass
    try:
        policy = json.loads(lambda_client.get_policy(FunctionName=function_name)["Policy"])
    except Exception as error:  # GetPolicy not allowed: the permission is taken as it is
        print(f"lambda invoke permission already exists ({statement_id}), not compared: {type(error).__name__}")
        return
    for statement in policy.get("Statement", []):
        if statement.get("Sid") != statement_id:
            continue
        if ((statement.get("Condition") or {}).get("ArnLike") or {}).get("AWS:SourceArn") == source_arn:
            print(f"lambda invoke permission already exists ({statement_id}), ok")
            return
    lambda_client.remove_permission(FunctionName=function_name, StatementId=statement_id)
    add()
    print(f"lambda invoke permission replaced: another api had it ({statement_id})")


def lambda_invoke_permission_remove(lambda_client, function_name, statement_id):
    """the permission of that id, when the function has it."""
    try:
        lambda_client.remove_permission(FunctionName=function_name, StatementId=statement_id)
        print(f"lambda invoke permission removed ({statement_id})")
    except lambda_client.exceptions.ResourceNotFoundException:
        print(f"lambda invoke permission does not exist ({statement_id})")


def lambda_delete(lambda_client, function_name):
    try:
        lambda_client.delete_function(FunctionName=function_name)
        print(f"lambda deleted: {function_name}")
    except lambda_client.exceptions.ResourceNotFoundException:
        print(f"lambda does not exist: {function_name}")


def lambda_role_delete(iam, role_name):
    try:
        iam.get_role(RoleName=role_name)
    except iam.exceptions.NoSuchEntityException:
        print(f"lambda role does not exist: {role_name}")
        return
    try:
        iam.delete_role_policy(RoleName=role_name, PolicyName=f"{role_name}-policy")
    except iam.exceptions.NoSuchEntityException:
        pass
    iam.delete_role(RoleName=role_name)
    print(f"lambda role deleted: {role_name}")


LOG_GROUP_PREFIX_LAMBDA = "/aws/lambda/"


def lambda_log_group_delete(logs, function_name):
    """the cloudwatch log group a lambda writes to (/aws/lambda/{function
    name}). lambda makes it on the first log line and never removes it, so
    deleting a function leaves it behind with its stored logs. logs: a boto3
    logs client."""
    log_group_name = f"{LOG_GROUP_PREFIX_LAMBDA}{function_name}"
    try:
        logs.delete_log_group(logGroupName=log_group_name)
        print(f"log group deleted: {log_group_name}")
    except logs.exceptions.ResourceNotFoundException:
        print(f"log group does not exist: {log_group_name}")
