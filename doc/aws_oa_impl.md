# aws_oa implementation

Project-level implementation document. Requirements and cross-cutting rules (naming, config layers, ensure/test design) are in `./aws_oa.md`; this file covers how those rules are implemented across sub-projects: the shared utility package, and the iam permissions common to running the test scripts.

Each sub-project documents itself with a pair of files in its own folder: `{name}_req[_min].md` (requirement) and `{name}_impl.md` (implementation design, including the iam policy its own scripts need).

## Shared Utilities (aws_utils)

Common logic used by the ensure/test scripts of different sub-projects lives in `/aws_utils/`. **Do not re-implement this logic inside a sub-project**: when writing or extending a sub-project, first check whether `/aws_utils/` already covers the operation; and when the same logic appears in a second sub-project, extract it into `/aws_utils/` instead of copying it.

Import from the package top level only (internal module layout may change):

```python
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aws_utils import table_ensure, lambda_delete, delete_confirm
```

What is inside (by topic, one module each):

| topic | functions | note |
|---|---|---|
| layered config | `config_load(dir_sub)`, `config_gen_load(dir_sub)`, `config_gen_save(dir_sub, ...)`, `dict_update_deep`, `aws_client_make` | sub-projects wrap these in their own `config_gen.py`, binding `dir_sub` to their folder |
| dynamodb | `table_ensure` (create if missing, add missing gsi), `table_ttl_ensure` (time to live on an attribute), `table_delete` | |
| id issuing | `id_generate(length=16)` (random 0-9a-z id per `id-format.md`), `id_ms48_generate`, `id_ms48_is`, `id_ms48_time_get` (the `ms_48` id of `id-format.md`: 48 bits of unix milliseconds and a 16-bit random offset, in base 36), `ID_LENGTH`, `ID_CHARS`, `PATH_ID_UTIL` | the one place ids are issued; see below for lambda backends. two `ms_48` ids made in the same millisecond can be the same (1 in 65536): pass `is_used`, or write on the condition that the id is free |
| lambda | `lambda_zip_build` (the backend, standalone modules beside it, and with `dir_list_extra` the packages a backend needs beyond the runtime; the same content gives the same zip), `lambda_role_ensure` (trust policy fixed, `TRUST_POLICY_LAMBDA`; caller passes the permission policy), `lambda_function_ensure` (optional `ephemeral_storage_mb` of its config: the size of `/tmp`), `lambda_async_retry_ensure` (how often a function invoked without waiting is tried again: 0 for work that must run once), `lambda_invoke_permission_ensure` (a statement id per api: a function behind an http api and a websocket api has two; one of another api is replaced), `lambda_invoke_permission_remove`, `lambda_delete`, `lambda_log_group_delete` (the log group a deleted lambda leaves behind), `lambda_role_delete` | |
| http api | `http_api_ensure/find/delete`, `jwt_authorizer_ensure`, `lambda_integration_ensure`, `api_route_ensure`, `api_stage_ensure`, `api_stage_throttle_ensure` | api gateway http api with cognito jwt authorizer. optional: an own cors configuration, several accepted app clients, a route without an authorizer, request rate limits |
| websocket api | `websocket_api_ensure` (routed by `$request.body.action`), `websocket_lambda_integration_ensure` (the invocation uri of the lambda), `websocket_route_ensure` (two-way with a route response `$default`), `websocket_stage_ensure` (a named stage with its rate limit, deployed when a route changed), `websocket_endpoint_build` (the wss url and the https endpoint to post at); found and deleted by name with `http_api_find/delete` | what a notification channel is made of; `_5_doc_storage` is the first user |
| client instance | `client_instance_id_read` (the header `X-Client-Instance-Id` of a request: '', the id, or ValueError for one out of `[0-9a-z]{8,64}`), `client_instance_id_is`, `actor_build`, `CLIENT_INSTANCE_HEADER`, `CLIENT_INSTANCE_CORS_HEADER`, `PATH_CLIENT_INSTANCE_UTIL` | which running page sent a request (`@react-doc/main/doc_page_impl_client_instance.md`): a service that reports changes writes it into their actor, allows the header in its cors and says so in its status; standalone, zipped into lambdas like `id_util.py` |
| notification channel | `NotifyChannel` (tickets, `$connect` / `$disconnect` / frames through `handle(event)`, `publish(key, …)`; the service brings `topic_resolve`), `NotifyTableDynamo` / `ConnectionPoster` on aws, `NotifyTableMemory` / `PosterMemory` in a local test, `PATH_NOTIFY_CHANNEL_UTIL` | the channel of `@react-doc/package/aws-utils/doc/notify-contract.md`, generic; a service decides in its config whether it has one. standalone, zipped into lambdas |
| s3 | `bucket_ensure` (private, versioning off), `bucket_objects_delete`, `bucket_delete`, `bucket_policy_ensure` | |
| cloudfront | `oac_ensure/find/delete` (an origin access control for s3, sign always, sigv4, `OAC_CONFIG_S3`), `distribution_ensure` (found by its comment `{prefix}--{name}`, created with tags, the managed fields updated), `distribution_managed_get`, `distribution_config_merge`, `distribution_find`, `distribution_list_by_comment`, `distribution_disable`, `distribution_list_delete` (disable, wait until deployed, delete), `distribution_tag_ensure`, `invalidation_create` | for scripts only; a distribution takes minutes to deploy, which `distribution_list_delete` waits for. `_1_asset_service` is the first user |
| time text | `time_text_get` (`20261020_18495741+09` of a unix time in ms and a zone), `time_zone_parse` (`"+09"` -> minutes), `PATH_TIME_TEXT_UTIL` | standalone, zipped into lambdas like `id_util.py` (`_1_asset_service`); `_5_doc_storage/backend/time_text.py` is the same logic from before it |
| user identity | `user_resolve` (token claims -> the user of the user table, its profile read for every request), `mfa_refusal_get` (the MFA rule every service applies after the disabled check: nothing, or the code and reason to answer; `is_required_by_service=True` for a service used with MFA only, whatever the account: `_6_remote_code`), `mfa_access_get`, `claims_auth_time_ms`, `user_ensure`, `user_id_find`, `profile_get`, `profile_parse`, `auth_id_build`, `user_cache_clear`, `AUTH_SYSTEM_COGNITO`, `STATUS_ACTIVE`, `STATUS_DISABLED`, `MFA_ACCESS_*`, `PATH_USER_IDENTITY_UTIL` | the rows of the user table of `_0_auth_cognito` (`auth_cognito_impl.md#user-table`); standalone, zipped into lambdas like `id_util.py` |
| cognito as a person | `pool_user_make` (a throwaway user: temporary password, no message sent), `pool_user_get`, `session_start` (signs in; the first sign-in replaces the password), `mfa_turn_on`, `session_start_mfa`, `session_refresh`, `totp_code_build`, `totp_code_fresh`, `token_claims_get`, `cognito_public_call`, `CognitoRefusal`, `user_rows_delete` | the public api of a user pool called as a browser page calls it (no aws credentials), for test and check scripts that need real sessions. `_0_auth_cognito/test.py` and `_6_remote_code/check_deploy.py` use them |
| script helpers | `delete_confirm` (typed confirm-YYYYMMDD), `timestamp_make`, `timestamp_resource_make` (`p`/`m` timezone sign for aws resource names), `step`, `check`, `check_count`, `TestFail` | |
| denied aws calls | `step_try` (run a step; a denied call is recorded instead of ending the script), `denied_record`, `denied_report` (the list, with the iam policy that allows it), `denied_list`, `denied_policy_build`, `denied_parse` | see [Denied AWS Calls](#denied-aws-calls) |

What stays inside a sub-project: everything carrying its own semantics — table schemas, role permission policies, lambda env, resource names — written as small wrappers calling the shared functions (see `_1a_asset_timeline/ensure_architect.py` as the reference shape).

Lambda backends can not import the `aws_utils` package (the deployment zip only contains the backend folder), but they still must not duplicate shared logic that has a standalone module: the ensure script zips that module's file into the deployment zip at the top level (`lambda_zip_build(dir_backend, [PATH_ID_UTIL, ...])`), and the backend imports it as a top level module (`from id_util import id_generate`). This is how every lambda that issues random ids shares the id logic of `id_util.py`.

A backend that needs a package the runtime of lambda has not (git in python, a yaml reader) installs it for the platform of lambda into a folder and zips that folder in (`lambda_zip_build(..., dir_list_extra=[...])`; `_6_remote_code/dep_build.py` is the reference). A module another sub-project's backend already has is zipped in from where it is rather than copied: `_6_remote_code` runs on the table and bucket adapters of `_5_doc_storage` (`storage_db.py`, `storage_s3.py`).

Two deliberate exceptions: `_2_local_es/config.py` does not delegate to `/aws_utils/`, because `deploy_to_raspi.sh` copies that single file to the home server where the package does not exist; and `_2_local_es/es_client.py` keeps its own tiny `id_random`, so the library stays usable by consumers that do not zip `id_util.py` in. Leave both self-contained.

## Denied AWS Calls

The deploying iam user is allowed a limited set of actions, and a new sub-project or a new resource type usually needs some it does not have yet. An ensure or test script therefore does not stop at the first `AccessDenied`, and never reaches the same effect another way:

```text
step_try("what is not done without it", func, ...)
  -> func runs
       -> an aws call in it is denied: the action and the resource are recorded, (False, None) is returned
          -> the script leaves out the steps that depend on it and goes on with the rest
       -> any other error is raised as usual
at the end of the script: denied_report()
  -> prints every denied action with its resource and what was left undone,
     and an iam policy document allowing exactly those
  -> the script exits with the code 2
```

Running the script again after the policy is attached does the rest, because every step is an ensure. `_0_auth_cognito` (`ensure_architect.py`, `test.py`) is the reference use.

### Giving the Deploy User a Permission

**The deploy user** is the IAM user whose access key the scripts use: `aws.access_key_id` of `/config/config.0.yaml`. Documents and scripts never write its name, which may change; a script that was denied prints its arn (`the deploying iam user is: arn:aws:iam::…:user/…`), read from the denial itself.

It cannot give itself a permission, and no script tries to. A person does it, signed in to the AWS console as someone who may edit IAM (an administrator of the account):

```text
the script ends with
  == N aws call(s) were denied to the deploying iam user
  iam policy to attach to the deploying iam user        <- a json document: copy it whole
  the deploying iam user is: arn:aws:iam::…:user/{name}  <- which user

AWS console -> IAM -> Users -> {name} -> Permissions
  -> Add permissions -> Create inline policy -> JSON
  -> paste the document -> Next -> a policy name saying what it is for -> Create policy

run the same script again                               <- it does what was left undone
```

- **One policy per need.** An inline policy is named for what it allows (`auth-cognito-mfa`), so it can be found and removed later. The whole policy a sub-project needs when set up from nothing is in its own implementation document (`{name}_impl.md`, "IAM policy of the deploy user"); the printed one is the part that is missing.
- **A new permission takes a moment to hold.** A script run right after attaching can still be denied once: run it again ([IAM Propagation](#iam-propagation)).
- **The printed policy names the resource it was denied on.** A test makes temporary resources of other names (`{prefix}-temp-…`), so the policy for a test is wider than the one for the deployment; the implementation document of the sub-project has both.

| what was denied | what is left undone until it is allowed |
| --- | --- |
| `cognito-idp:GetUserPoolMfaConfig`, `cognito-idp:SetUserPoolMfaConfig` on the user pool (`_0_auth_cognito`) | the pool takes no authenticator apps, so no account can turn MFA on, and the account console opens for nobody |
| `cognito-idp:DeleteUserPool`, `logs:DeleteLogGroup` on temporary resources | `test.py --clean` and `--delete all` leave the temporary pools and log groups of earlier tests behind |

## Running the Scripts

The scripts are plain Python and run on Python 3.8 or later. What they import beyond the standard library is in `/requirements.txt`:

```sh
python3 -m pip install -r requirements.txt     # once, into the environment the scripts are run with
cd _0_auth_cognito && python3 ensure_architect.py
```

**`No module named 'boto3'` although it is installed** means `python3` is not the interpreter of the environment the prompt shows. A terminal can show the name of an environment while its `PATH` still finds another Python first (a terminal opened by an editor that restores an environment, then a shell profile that puts another one in front). Check, and name the interpreter when in doubt:

```sh
which python3                                   # must lie inside the environment meant
python3 -c "import boto3; print(boto3.__version__)"
conda run -n {env} python3 ensure_architect.py  # runs with that environment whatever PATH says
```

## IAM Propagation

The rule in `./aws_oa.md#test-design` (stable reused execution roles; deny by role switch) comes from debugging `_1a_asset_timeline/test.py` on 2026-09-04 (us-east-1). Measured behavior:

- A freshly created role, with a trust policy byte-identical to a working role's, was rejected by `lambda:CreateFunction` ("The role defined for the function cannot be assumed by Lambda") for 274 seconds in one probe and for more than 6 minutes in another, while creating a function with a role made days earlier succeeded instantly. The commonly documented "retry for a few seconds" does not hold.
- Rewriting the inline policy of an IN-USE role to REVOKE an action (`dynamodb:DeleteItem`) was still not effective after 2.5 minutes of polling. Newly GRANTED actions in the same kind of rewrite (each test run points the policies at freshly created tables) are effective within seconds. Propagation is asymmetric: allow is fast, revoke is slow.
- Switching a lambda's execution role (`update_function_configuration` + the `function_updated_v2` waiter) takes effect immediately: configuration changes create new execution environments, which fetch the new role's credentials, so no stale authorization lingers.
- A call made too early sticks. `_0_auth_cognito/test.py` (2026-11-14) rewrites the policy of its reused role for the tables of the run and creates a fresh lambda with it. When the lambda's first DynamoDB call came about 10 seconds or more after the rewrite, it was allowed at once (two runs). When it came right after the lambda became active, it was denied (`no identity-based policy allows dynamodb:GetItem`, while CloudWatch Logs of the same rewritten policy already worked), and every retry of the same lambda stayed denied: for more than 95 seconds in one run, for 310 seconds in another, after which it was allowed. So after a policy rewrite: wait a moment before the first call, then retry patiently (minutes).

How to tell "wrong trust policy" apart from "slow propagation" when `cannot be assumed` appears (a wrong trust policy never heals, so retrying would be pointless):

1. Compare the stored trust policy (`iam.get_role`) with that of a role known to work.
2. Create a throwaway function with the OLD working role: success means account, permissions and trust policy are all fine.
3. Create a throwaway role and retry `create_function` in a loop, logging elapsed time until it succeeds; this measures the actual propagation delay.

Where this is implemented: `lambda_function_ensure` in `/aws_utils/lambda_util.py` retries the assume error for up to 2 minutes (enough when the role already exists, not necessarily for its first-ever run); `_1a_asset_timeline/test.py` keeps three persistent roles: the timeline and asset execution roles plus a denied role for the rollback check (see `../_1a_asset_timeline/asset_timeline_impl.md`).

## Test Script Permissions

Per `./aws_oa.md#test-design`, test scripts create temporary resource instances named `{prefix}-temp-{timestamp}` (aws resource names) or `{prefix}_temp_{timestamp}` (data-level names such as es indices), operate on them, and remove them; `--clean` locates residue of failed runs by listing resources and matching names.

Beyond each sub-project's own deploy policy (documented in its `{name}_impl.md`), the deploying iam user therefore needs the following account-level permissions, shared by the test scripts of the sub-projects. Replace `<account-id>` with the 12-digit aws account id.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "TestUserDiscovery",
      "Effect": "Allow",
      "Action": [
        "cognito-idp:ListUsers",
        "cognito-idp:AdminListGroupsForUser"
      ],
      "Resource": "*"
    },
    {
      "Sid": "TestResidueDiscovery",
      "Effect": "Allow",
      "Action": [
        "lambda:ListFunctions",
        "iam:ListRoles",
        "dynamodb:ListTables"
      ],
      "Resource": "*"
    },
    {
      "Sid": "TestTempResources",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable", "dynamodb:CreateTable",
        "dynamodb:UpdateTable", "dynamodb:DeleteTable",
        "lambda:GetFunction", "lambda:CreateFunction", "lambda:DeleteFunction",
        "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration",
        "lambda:InvokeFunction",
        "iam:GetRole", "iam:CreateRole", "iam:DeleteRole",
        "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:PassRole"
      ],
      "Resource": [
        "arn:aws:dynamodb:*:<account-id>:table/*-temp-*",
        "arn:aws:lambda:*:<account-id>:function:*-temp-*",
        "arn:aws:iam::<account-id>:role/*-temp-*"
      ]
    }
  ]
}
```

Why each block exists:

- **TestUserDiscovery**: tests fabricate authorizer claims of a real cognito user; they find an admin user by listing pool users and their groups.
- **TestResidueDiscovery**: `--clean` finds leftover temp resources by name matching, which requires the account-level list operations.
- **TestTempResources**: create/operate/delete of the temp stack itself. The `*-temp-*` arns keep this away from the deployed (non-temp) resources; permissions on deployed resources belong to the sub-project's own deploy policy.

Sub-project specifics on top of this: `_0_auth_cognito/test.py` creates a temporary user pool (cognito permissions in `../_0_auth_cognito/auth_cognito_impl.md`); `_1_asset_service/test.py` invokes the DEPLOYED lambda, so it needs `lambda:InvokeFunction` on that function (in `../_1_asset_service/asset_service_impl.md`); `_2_local_es/test.py` needs the raspi worker running and sqs access (in `../_2_local_es/local_es_impl.md`).
