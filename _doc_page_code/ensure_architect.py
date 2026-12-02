# ensure all aws resource instances of the code service, in dependency order:
#   the role of the service in the user pool (a group)
#   -> data table -> data bucket
#   -> worker role -> worker function (one action each, tried once)
#   -> api role (it may start the worker) -> api function
#   -> http api (cors, jwt authorizer, routes, throttle)
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# what was made is saved to config_gen.yaml (the api endpoint, the names).
# the design of every resource is in
# @react-doc/backend_remote/aws/remote-code-aws.md; what the scripts are and
# the iam policy they need: doc_page_code_impl.md.
#
# the steps every service of the remote backend is made of (the group, the
# table, a bucket with its rules, the statements of a role, the worker, the
# http api, the removal) are /aws_utils/service_architect_util.py; this script
# composes them and holds what is specific to this service: which bucket, the
# policies of its two roles, the lambda env, what config_gen.yaml keeps. both
# functions run the same zip: backend/*.py, the standalone modules they share
# with other services (config_gen.PATH_MODULE_SHARED_LIST), and the packages
# of dep_build.py.
#
# the user pool, its app clients and the user table come from
# ../_0_auth_cognito/config_gen.yaml (run its ensure scripts first). EVERY
# app client listed there is accepted by the api.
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

from aws_utils import denied_report, lambda_role_ensure, lambda_zip_build, step_try
from config_gen import (
    DIR_BACKEND,
    PATH_MODULE_SHARED_LIST,
    SERVICE_KEY,
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_gen_load,
    config_gen_save,
    config_load,
    names_build,
    service_config_build,
)
from dep_build import dep_dir_ensure

from aws_utils.service_architect_util import (
    access_group_list_ensure,
    access_role_list_of,
    access_text,
    shared_access_get,
    shared_config_env_build,
    statement_shared_config,
    architecture_delete,
    data_bucket_ensure,
    data_table_ensure,
    ensure_args_parse,
    function_ensure,
    http_api_service_ensure,
    policy_build,
    statement_bucket_list,
    statement_data_table,
    statement_logs,
    statement_user_table,
    statement_worker_start,
    worker_ensure,
)

GROUP_DESCRIPTION = "A role the code service of the remote backend of react-doc serves (its access rules say with or without MFA)"


# -------------------------------------------------------------- roles/lambdas


def data_statement_list(names, region, account_id):
    """what both functions do with the data of the service: the rows of the
    data table, the objects of the data bucket."""
    return (
        [statement_logs(), statement_data_table(names["table_data"], region, account_id)]
        + statement_shared_config(region, account_id)
        + statement_bucket_list(names["bucket_data"], "DataBucket")
    )


def worker_role_policy_build(names, region, account_id):
    """the worker: the data of the service, nothing else. it reaches the
    hosts of repositories over the internet, which needs no permission."""
    return policy_build(data_statement_list(names, region, account_id))


def api_role_policy_build(names, region, account_id):
    """the api function: the data of the service; the user table of
    _0_auth_cognito, to find the user of a token and to add a person it does
    not know yet; starting the worker function."""
    return policy_build(data_statement_list(names, region, account_id) + [
        statement_user_table(names["table_user"], region, account_id),
        statement_worker_start(names["worker_function"], region, account_id),
    ])


def lambda_env_build(names, service_config):
    return dict({
        "TABLE_DATA": names["table_data"],
        "BUCKET_DATA": names["bucket_data"],
        "TABLE_USER": names["table_user"],
        "FUNCTION_WORKER": names["worker_function"],
        "SERVICE_CONFIG": json.dumps(service_config, separators=(",", ":"), sort_keys=True),
    }, **shared_config_env_build())


def service_zip_build(config):
    """the one zip both functions run: the backend, the standalone modules
    it shares with other services, and its packages (dep_build.py)."""
    dir_dep = dep_dir_ensure(config["doc_page_code"]["lambda"]["worker"]["runtime"])
    return lambda_zip_build(DIR_BACKEND, PATH_MODULE_SHARED_LIST, [dir_dep])


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]
    service = config["doc_page_code"]

    cognito_gen = cognito_gen_load()
    pool_id = cognito_gen["cognito"]["user_pool_id"]
    client_id_list = client_id_list_get(cognito_gen)
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    # the user table belongs to _0_auth_cognito (own name prefix), so its
    # actual name is read from that sub-project's generated config
    names["table_user"] = cognito_gen["user_table"]["table_name"]
    service_config = service_config_build(config, cognito_gen)

    cognito = aws_client_make(config, "cognito-idp")
    dynamodb = aws_client_make(config, "dynamodb")
    iam = aws_client_make(config, "iam")
    lambda_client = aws_client_make(config, "lambda")
    apigw = aws_client_make(config, "apigatewayv2")
    s3 = aws_client_make(config, "s3")
    sts = aws_client_make(config, "sts")
    account_id = sts.get_caller_identity()["Account"]

    # the rules that hold: those of the shared config when the deployment has one, else those of this config
    access = shared_access_get(config, SERVICE_KEY) or service_config["access"]
    access_group_list_ensure(cognito, pool_id, access_role_list_of(access), GROUP_DESCRIPTION)
    step_try(f"the data table {names['table_data']}", data_table_ensure, dynamodb, names["table_data"])
    # the private bucket of the zips and results (remote-code-aws.md#the-bucket). a zip is
    # downloaded by a signed url a browser opens, which needs no cors
    step_try(
        f"the data bucket {names['bucket_data']} with its lifecycle",
        data_bucket_ensure, s3, names["bucket_data"], region, config["name_prefix"],
    )

    zip_bytes = service_zip_build(config)
    print(f"deployment zip of both functions: {len(zip_bytes)} bytes")
    env = lambda_env_build(names, service_config)

    is_worker_role_ok, worker_role_arn = step_try(
        f"the worker role {names['worker_role']}",
        lambda_role_ensure, iam, names["worker_role"], worker_role_policy_build(names, region, account_id),
    )
    worker_arn = None
    if is_worker_role_ok:
        _is_ok, worker_arn = step_try(
            f"the worker lambda {names['worker_function']}",
            worker_ensure, lambda_client, names["worker_function"], service["lambda"]["worker"], worker_role_arn, env, zip_bytes,
        )
    is_api_role_ok, api_role_arn = step_try(
        f"the api role {names['api_role']}",
        lambda_role_ensure, iam, names["api_role"], api_role_policy_build(names, region, account_id),
    )
    lambda_arn = None
    if is_api_role_ok:
        _is_ok, lambda_arn = step_try(
            f"the api lambda {names['api_function']}",
            function_ensure, lambda_client, names["api_function"], service["lambda"]["api"], api_role_arn, env, zip_bytes,
        )

    api_id, api_endpoint = http_api_service_ensure(
        apigw, lambda_client, names["http_api"], names["api_function"], lambda_arn, region, account_id, issuer, client_id_list,
        service["throttle"],
    )

    config_gen = config_gen_load()
    config_gen["doc_page_code"] = {
        "api_endpoint": api_endpoint,
        "api_id": api_id,
        "api_function": names["api_function"],
        "api_function_arn": lambda_arn,
        "api_role": names["api_role"],
        "worker_function": names["worker_function"],
        "worker_function_arn": worker_arn,
        "worker_role": names["worker_role"],
        "table_data": names["table_data"],
        "bucket_data": names["bucket_data"],
        "table_user": names["table_user"],
        "access": access,
        "cognito_issuer": issuer,
        "cognito_client_id_list": client_id_list,
    }
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: api endpoint {api_endpoint}")
    print(f"accepted app clients ({len(client_id_list)}): {', '.join(client_id_list)}")
    print(f"who is served ({'the shared config' if shared_access_get(config, SERVICE_KEY) else 'the config of this sub-project'}): {access_text(access)}")


def main():
    args = ensure_args_parse("ensure or delete the code service architecture")
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)

    if args.delete == "all":
        architecture_delete(
            config, names,
            f"All code service AWS resources with prefix {config['name_prefix']!r} will be deleted, with every "
            "repository, commit, parse and library the service holds. The site of its portal is removed by "
            "ensure_frontend.py --delete; the group of the user pool stays.",
        )
    else:
        architecture_ensure(config, names)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
