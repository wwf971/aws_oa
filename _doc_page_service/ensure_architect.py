# ensure all aws resource instances of the backend service subsystem, in dependency order:
#   the roles its access rules name in the user pool (groups)
#   -> data table
#   -> worker role -> worker function (one job each, tried once)
#   -> api role (it may start the worker) -> api function
#   -> http api (cors, jwt authorizer, routes, the route answered to anybody, throttle)
#
# 'ensure' means: create if missing, update if config differs, never recreate.
# what was made is saved to config_gen.yaml (the api endpoint, the names, the
# arns of the two roles: what a provider registers with).
# the design of every resource is in
# @react-doc/backend_remote/aws/remote-service-aws.md; what the scripts are and
# the iam policy they need: doc_page_service_impl.md.
#
# the steps every service of the remote backend is made of are
# /aws_utils/service_architect_util.py; this script composes them and holds
# what is specific to the subsystem: no bucket, the route answered to anybody,
# the policies of its two roles, the lambda env. both functions run the same
# zip: backend/*.py and the standalone modules they share with other services
# (config_gen.module_shared_list_get), service_define.py of react-doc among
# them: the subsystem reads a declaration with the code a desk reads a script with.
#
# NO PROVIDER IS NAMED HERE. the subsystem invokes the function of a provider,
# and what lets it is a permission on that function, made by the sub-project
# of the provider when it registers its template
# (/aws_utils/service_register_util.py). so a new provider changes nothing of
# this script, and the roles of the subsystem reach no function that did not let
# them in.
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

from aws_utils import api_stage_throttle_ensure, denied_report, lambda_role_ensure, lambda_zip_build, step_try
from config_gen import (
    CONFIG_KEY,
    DIR_BACKEND,
    SERVICE_KEY,
    aws_client_make,
    client_id_list_get,
    cognito_gen_load,
    config_gen_load,
    config_gen_save,
    config_load,
    module_shared_list_get,
    names_build,
    service_config_build,
)

from aws_utils.service_architect_util import (
    access_group_list_ensure,
    access_role_list_of,
    access_text,
    architecture_delete,
    data_table_ensure,
    ensure_args_parse,
    function_ensure,
    http_api_service_ensure,
    policy_build,
    shared_access_get,
    shared_config_env_build,
    statement_data_table,
    statement_logs,
    statement_shared_config,
    statement_user_table,
    statement_worker_start,
    worker_ensure,
)

GROUP_DESCRIPTION = "A role the backend service subsystem of the remote backend of react-doc asks for (its access rules say at which level, with or without MFA)"
# answered to anybody: an api of a service that says so (remote-service-contract.md#routes-answered-to-anybody)
ROUTE_KEY_PUBLIC = "POST /public/{proxy+}"


# -------------------------------------------------------------- roles/lambdas


def data_statement_list(names, region, account_id):
    """what both functions do with the data of the subsystem: the rows of its table."""
    return [statement_logs(), statement_data_table(names["table_data"], region, account_id)] + statement_shared_config(region, account_id)


def worker_role_policy_build(names, region, account_id):
    """the worker: the rows of the subsystem, nothing else. the provider of a
    job lets it in itself."""
    return policy_build(data_statement_list(names, region, account_id))


def api_role_policy_build(names, region, account_id):
    """the api function: the rows of the subsystem; the user table of
    _0_auth_cognito, to find the user of a token and to add a person it does
    not know yet; starting the worker function."""
    return policy_build(data_statement_list(names, region, account_id) + [
        statement_user_table(names["table_user"], region, account_id),
        statement_worker_start(names["worker_function"], region, account_id),
    ])


def lambda_env_build(names, service_config):
    return dict({
        "TABLE_DATA": names["table_data"],
        "TABLE_USER": names["table_user"],
        "FUNCTION_WORKER": names["worker_function"],
        "SERVICE_CONFIG": json.dumps(service_config, separators=(",", ":"), sort_keys=True),
    }, **shared_config_env_build())


# ----------------------------------------------------------------------- main


def architecture_ensure(config, names):
    region = config["aws"]["region_name"]
    service = config[CONFIG_KEY]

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
    sts = aws_client_make(config, "sts")
    account_id = sts.get_caller_identity()["Account"]

    # the rules that hold: those of the shared config when the deployment has one, else those of this config
    access = shared_access_get(config, SERVICE_KEY) or service_config["access"]
    access_group_list_ensure(cognito, pool_id, access_role_list_of(access), GROUP_DESCRIPTION)
    step_try(f"the data table {names['table_data']}", data_table_ensure, dynamodb, names["table_data"])

    zip_bytes = lambda_zip_build(DIR_BACKEND, module_shared_list_get(config))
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
        service["throttle"], route_key_public_list=[ROUTE_KEY_PUBLIC],
    )
    if api_id and lambda_arn:
        step_try(
            "the request rate limit of the route answered to anybody",
            api_stage_throttle_ensure, apigw, api_id, None, {ROUTE_KEY_PUBLIC: service["throttle_public"]},
        )

    config_gen = config_gen_load()
    config_gen[CONFIG_KEY] = {
        "api_endpoint": api_endpoint,
        "api_id": api_id,
        "api_function": names["api_function"],
        "api_function_arn": lambda_arn,
        "api_role": names["api_role"],
        # the two roles a provider lets in (a permission on its own function: service_register_util.py)
        "api_role_arn": api_role_arn,
        "worker_function": names["worker_function"],
        "worker_function_arn": worker_arn,
        "worker_role": names["worker_role"],
        "worker_role_arn": worker_role_arn,
        "table_data": names["table_data"],
        "table_user": names["table_user"],
        "access": access,
        "cognito_issuer": issuer,
        "cognito_client_id_list": client_id_list,
    }
    # what a site and a page script recorded before stays (site, site_page)
    config_gen_save(config_gen)
    print(f"saved to config_gen.yaml: api endpoint {api_endpoint}")
    print(f"accepted app clients ({len(client_id_list)}): {', '.join(client_id_list)}")
    print(f"who is served ({'the shared config' if shared_access_get(config, SERVICE_KEY) else 'the config of this sub-project'}): {access_text(access)}")


def main():
    args = ensure_args_parse("ensure or delete the backend service subsystem architecture")
    config = config_load()
    if args.assume_prefix is not None:
        config["name_prefix"] = args.assume_prefix
    names = names_build(config)

    if args.delete == "all":
        architecture_delete(
            config, names,
            f"All backend service subsystem AWS resources with prefix {config['name_prefix']!r} will be deleted, with every "
            "registered template and every instance row of every account. What the providers keep for those "
            "instances is NOT released: remove the instances first (the maintenance route /maintain/account/remove), "
            "or run the removal of each provider. The site of its portal is removed by ensure_frontend.py --delete; "
            "the groups of the user pool stay.",
            bucket_key_list=(),
        )
    else:
        architecture_ensure(config, names)
    if denied_report():
        raise SystemExit(2)


if __name__ == "__main__":
    main()
