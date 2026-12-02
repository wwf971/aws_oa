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

# the size of /tmp of a function whose config names none
EPHEMERAL_STORAGE_MB_DEFAULT = 512

# the date of every entry of a deployment zip: the zip then depends on its content only
ZIP_ENTRY_TIME = (2020, 1, 1, 0, 0, 0)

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


def lambda_zip_build(dir_backend, path_list_extra=None, dir_list_extra=None):
    """deployment zip of all *.py directly under dir_backend (boto3 comes
    with the lambda runtime). path_list_extra: additional files zipped in at
    the top level, e.g. a library file exposed by another sub-project.
    dir_list_extra: folders whose content is zipped in at the top level, each
    file at its path below its folder: the packages a backend needs beyond the
    runtime, installed into a folder for the platform of lambda (a
    sub-project doing so: /_doc_page_code/dep_build.py). what an installer
    leaves beside the code (__pycache__, the records of pip) is left out.
    files are written in a fixed order with a fixed date, so the same content
    gives the same zip, and lambda_function_ensure sees that nothing changed."""
    path_list = sorted(Path(dir_backend).glob("*.py"))
    for path_extra in path_list_extra or []:
        path_list.append(Path(path_extra))
    entry_list = [(path, path.name) for path in path_list]
    for dir_extra in dir_list_extra or []:
        dir_extra = Path(dir_extra)
        for path in sorted(dir_extra.rglob("*")):
            name = path.relative_to(dir_extra).as_posix()
            part_list = name.split("/")
            if not path.is_file() or "__pycache__" in part_list or part_list[0].endswith(".dist-info") or part_list[0] == "bin":
                continue
            entry_list.append((path, name))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for path, name in entry_list:
            info = zipfile.ZipInfo(name, ZIP_ENTRY_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zip_file.writestr(info, path.read_bytes())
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
    config, and optionally ephemeral_storage_mb: the size of /tmp (512 when
    absent, the least lambda gives). handler is fixed to
    lambda_function.lambda_handler.
    assume_wait_sec: how long the creation is retried while lambda can not
    assume the role yet; a script that has just created the role passes
    several minutes."""
    storage_mb = int(lambda_config.get("ephemeral_storage_mb") or EPHEMERAL_STORAGE_MB_DEFAULT)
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
                    EphemeralStorage={"Size": storage_mb},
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
    if int((function_conf.get("EphemeralStorage") or {}).get("Size") or EPHEMERAL_STORAGE_MB_DEFAULT) != storage_mb:
        diff_keys.append("EphemeralStorage")
    if diff_keys:
        lambda_client.update_function_configuration(
            FunctionName=function_name, Environment={"Variables": env}, EphemeralStorage={"Size": storage_mb},
            **conf_desired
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


def lambda_async_retry_ensure(lambda_client, function_name, retry_attempt_max=0, event_age_max_sec=300):
    """how lambda treats an invocation of the function that does not wait for
    it (InvocationType Event): how often a failed one is tried again (lambda
    tries twice more when nothing is said), and how long an event may wait to
    be delivered. a function that must run a piece of work once says 0."""
    desired = {"MaximumRetryAttempts": int(retry_attempt_max), "MaximumEventAgeInSeconds": int(event_age_max_sec)}
    try:
        current = lambda_client.get_function_event_invoke_config(FunctionName=function_name)
    except lambda_client.exceptions.ResourceNotFoundException:
        current = {}
    if all(current.get(key) == value for key, value in desired.items()):
        print("  async invocation (retries, event age): ok")
        return
    lambda_client.put_function_event_invoke_config(FunctionName=function_name, **desired)
    print(f"  async invocation: {retry_attempt_max} retries, events kept {event_age_max_sec} sec")


def lambda_permission_ensure(lambda_client, function_name, statement_id, principal, source_arn, label):
    """a service of aws (principal, e.g. apigateway.amazonaws.com) may invoke
    the function, for one resource of it (source_arn). statement_id names the
    permission. one of that id for another resource is replaced."""

    def add():
        lambda_client.add_permission(
            FunctionName=function_name,
            StatementId=statement_id,
            Action="lambda:InvokeFunction",
            Principal=principal,
            SourceArn=source_arn,
        )

    try:
        add()
        print(f"lambda invoke permission added for {label} ({statement_id})")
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
    print(f"lambda invoke permission replaced: it was for another resource ({statement_id})")


def lambda_invoke_permission_ensure(lambda_client, function_name, region, account_id, api_id, statement_id="apigateway-invoke"):
    """api gateway (the api api_id) may invoke the function. statement_id
    names the permission: a function behind two apis (an http api and the
    websocket api of its notification channel) has one of each. a permission
    of that id for another api (one made again) is replaced."""
    lambda_permission_ensure(
        lambda_client, function_name, statement_id, "apigateway.amazonaws.com",
        f"arn:aws:execute-api:{region}:{account_id}:{api_id}/*", "api gateway",
    )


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
