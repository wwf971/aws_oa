# Code service: implementation

How the sub-project `_6_remote_code` is built, deployed and tested. What the service is: `remote_code_req.md` and the documents of react-doc it names. The design of its resources on AWS (the table, the bucket, the two functions, who is served) is **not repeated here**: `@react-doc/backend_remote/aws/remote-code-aws.md`.

```text
_6_remote_code/
  backend/                 what both lambdas run (one zip)
    lambda_function.py       the door: a request of api gateway, or one action for the worker
    code_service.py          START HERE: every route of the contract; what the worker does
    code_git.py              git by dulwich: clone, zip, refs, the tree of a commit
    code_parse.py            the parser: a commit -> its entries
    code_store.py            the table and the bucket on aws
  config.yaml              the config, example layer (config.0.yaml: authentic, git-ignored)
  config_gen.py            names of the resources, the config the service is given
  dep_build.py             the packages of the lambdas (dulwich, PyYAML), for the platform of lambda
  ensure_architect.py      every resource of the service, ensured; --delete all
  ensure_frontend.py       the site of the portal: ensured, the page built and placed; --delete
  check_deploy.py          the deployed service checked, with a throwaway account
  test.py                  the service tested on this machine, without aws
  code_store_local.py      the table and the bucket in memory, for test.py and local_serve.py
  test_sample.py           a small git repository made on this machine
  local_serve.py           the service on this machine, over http (for working on the portal)
  site_page.py             the doc page of the deployment, made for a build
  script-page/             page-create.mjs (makes that page), site-dev.mjs (serves it)
  generated/               what scripts make (git-ignored): the packages of the lambdas, pages
```

## The parts and their edges

The service is written once and run in three places. What differs is only what it is handed:

```text
                    the table          the bucket         an action is started by
aws                 DynamoDB           S3                 invoking the worker function
test.py local       in memory          in memory          the test, when it says so
local_serve.py      in memory          in memory          a thread
```

- **`code_service.py` imports no boto3.** It gets a table (`get`, `query`, `transact`, `batch_delete`), a bucket (`get`, `put`, `file_get`, `file_put`, `delete_prefix`, `url_download`), a runner (`start(user_id, action_id)`), and functions that read a token (`role_list_get`, `user_get`).
- **The table and bucket adapters are those of `_5_doc_storage`**, used as they are (`storage_db.py`, `storage_s3.py`, zipped into the lambdas beside the backend; `code_store.py` adds what a service of zips needs: an object moved to and from a file, a download url with a file name). Their stand-ins in memory are that sub-project's too (`test_memory.py`).
- **The standalone modules of `/aws_utils/`** the backend imports are zipped in the same way: `id_util`, `user_identity_util`, `client_instance_util`, `time_text_util` (`config_gen.PATH_MODULE_SHARED_LIST`).
- **The packages beyond the runtime** (dulwich, PyYAML) are installed by `dep_build.py` into `generated/lambda-dep/` for the platform of lambda (linux x86_64, the python of the runtime), whatever machine runs the script, and zipped into both functions. They are installed again only when their list or the runtime changes. The scripts of this machine import the same versions from their own environment (`/requirements.txt`).

## Config

`config.yaml` says what every key is. The ones that decide the most:

| key | what it decides |
| --- | --- |
| `name_prefix` | the prefix of every resource: `{prefix}--{name}` |
| `remote_code.access.role` | the group of the user pool an account must be in. `ensure_architect.py` makes the group when the pool has none |
| `remote_code.access.is_mfa_required` | the service is used with MFA only |
| `remote_code.git.host_allow_list` | the hosts a repository is fetched from |
| `remote_code.limit.*` | the limits of an account (they protect the bill) |
| `remote_code.lambda.worker` | how long an action may run (`timeout_sec`), and its work folder (`ephemeral_storage_mb`) |

**Who holds the role.** The group is made by this sub-project; who is in it is decided where accounts are: an account admin gives it in the account console, and the accounts the config of `_0_auth_cognito` names get the groups that config lists (its ensure script sets their groups to exactly those, so a role given to such an account in the console must be written there too).

## Scripts

```sh
python3 ensure_architect.py            # the group, table, bucket, both lambdas with their roles, the http api
python3 check_deploy.py                # the deployed service: https, then the flow with a throwaway account
python3 ensure_frontend.py             # the site of the portal: bucket, distribution, the page built and placed
python3 test.py                        # the service on this machine, without aws
python3 local_serve.py --seed          # the service on this machine at http://127.0.0.1:45199
node script-page/site-dev.mjs          # the page of the deployment served on this machine (port 45189)
```

- **`ensure_architect.py`** follows the rules of the project (`/doc/aws_oa.md#arthitecture-ensurement`): create if missing, update if the config differs, never recreate; a denied call is recorded and listed with the policy to attach. Both functions get the same zip; the worker is set to no retry.
- **`check_deploy.py https`** only reads. **`flow`** makes a throwaway account of the user pool (named `{prefix of _0_auth_cognito}-temp-{time}`, no message sent), walks the access rule with real sessions (no role, a role given later, no authenticator app, a session older than the app, a session that passed MFA), has the worker fetch a small public repository, takes a commit out, parses it, makes a library, downloads the zips, then removes everything and the account. **`account`** makes such an account ready for a look at the portal by hand and prints its password and the key of its app; **`account-remove`** removes it. **`orphan`** lists what the service still holds of user ids the user table no longer knows (`--remove` removes it).
- **`test.py`** runs the whole service on this machine: every route, the access rule, the actions, what holds what, the keys of the bucket, the limits.
- **`local_serve.py`** is the service for working on the portal: in memory, on the loopback address only, nobody signed in (its status says `auth.kind: "none"`). `--seed` puts a sample repository in it; `--source URL=DIR` fetches a url from a checkout of this machine.

## The portal

The portal is the package `remote-code` of react-doc (`@react-doc/backend_remote/code`). This sub-project makes the doc page of **its** deployment and hosts it:

```text
script-page/page-create.mjs
  -> a doc page under generated/ (git-ignored), importing the packages remote-code and aws-utils
  -> an auth provider object: the user pool and the app client of _0_auth_cognito (its config_gen.yaml)
  -> a code service object: the api endpoint of this sub-project (config_gen.yaml), that auth provider
  -> PortalDefault: the address of the page opens the portal Code
  -> two documents: the console, and the account (its session, its authenticator app, the account console)
ensure_frontend.py
  -> the page built as one html file (react-doc build), kept gzipped as index.html of the site bucket
  -> a cloudfront distribution reading that bucket only
```

- **The page is made when needed and removed after**; nothing of it is kept but the ids of its two objects (`site_page` of `config_gen.yaml`), so the address of the portal (`?portal=frontend:{id}/manage`) stays the same.
- **Tracked files hold no id of a deployment**: the page lives under `generated/`.
- **A first use**: the account needs the role (above) and an authenticator app. On the page, **Documents › Account** shows the session of the account, where the app is turned on; then sign in again with its code.

## IAM policy of the deploy user

What the scripts need when the sub-project is set up from nothing (`/doc/aws_oa_impl.md#giving-the-deploy-user-a-permission`). Replace `<account-id>`, `<region>`, `<prefix>` (the name prefix), `<user-pool-id>`, and `<user-table>` (the user table of `_0_auth_cognito`).

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Group",
      "Effect": "Allow",
      "Action": ["cognito-idp:GetGroup", "cognito-idp:CreateGroup"],
      "Resource": "arn:aws:cognito-idp:<region>:<account-id>:userpool/<user-pool-id>"
    },
    {
      "Sid": "Table",
      "Effect": "Allow",
      "Action": ["dynamodb:DescribeTable", "dynamodb:CreateTable", "dynamodb:UpdateTable", "dynamodb:DeleteTable"],
      "Resource": "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>--*"
    },
    {
      "Sid": "Bucket",
      "Effect": "Allow",
      "Action": [
        "s3:CreateBucket", "s3:DeleteBucket", "s3:ListBucket", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads",
        "s3:GetBucketVersioning", "s3:PutBucketVersioning", "s3:PutBucketPublicAccessBlock",
        "s3:PutLifecycleConfiguration", "s3:PutBucketTagging", "s3:GetBucketPolicy", "s3:PutBucketPolicy",
        "s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:AbortMultipartUpload"
      ],
      "Resource": ["arn:aws:s3:::<prefix>--*", "arn:aws:s3:::<prefix>--*/*"]
    },
    {
      "Sid": "Role",
      "Effect": "Allow",
      "Action": ["iam:GetRole", "iam:CreateRole", "iam:DeleteRole", "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:PassRole"],
      "Resource": "arn:aws:iam::<account-id>:role/<prefix>--*"
    },
    {
      "Sid": "Lambda",
      "Effect": "Allow",
      "Action": [
        "lambda:GetFunction", "lambda:CreateFunction", "lambda:DeleteFunction", "lambda:UpdateFunctionCode",
        "lambda:UpdateFunctionConfiguration", "lambda:GetPolicy", "lambda:AddPermission", "lambda:RemovePermission",
        "lambda:GetFunctionEventInvokeConfig", "lambda:PutFunctionEventInvokeConfig"
      ],
      "Resource": "arn:aws:lambda:<region>:<account-id>:function:<prefix>--*"
    },
    {
      "Sid": "LogGroup",
      "Effect": "Allow",
      "Action": ["logs:DeleteLogGroup"],
      "Resource": "arn:aws:logs:<region>:<account-id>:log-group:/aws/lambda/<prefix>--*"
    },
    {
      "Sid": "HttpApi",
      "Effect": "Allow",
      "Action": ["apigateway:GET", "apigateway:POST", "apigateway:PATCH", "apigateway:PUT", "apigateway:DELETE"],
      "Resource": ["arn:aws:apigateway:<region>::/apis", "arn:aws:apigateway:<region>::/apis/*"]
    },
    {
      "Sid": "Site",
      "Effect": "Allow",
      "Action": [
        "cloudfront:ListDistributions", "cloudfront:GetDistribution", "cloudfront:GetDistributionConfig",
        "cloudfront:CreateDistribution", "cloudfront:UpdateDistribution", "cloudfront:DeleteDistribution",
        "cloudfront:TagResource", "cloudfront:ListTagsForResource", "cloudfront:CreateInvalidation",
        "cloudfront:ListOriginAccessControls", "cloudfront:GetOriginAccessControl",
        "cloudfront:CreateOriginAccessControl", "cloudfront:DeleteOriginAccessControl"
      ],
      "Resource": "*"
    }
  ]
}
```

`check_deploy.py` needs more, on the user pool and the user table, for its throwaway account (`flow`, `account`) and for `orphan`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ThrowawayAccount",
      "Effect": "Allow",
      "Action": ["cognito-idp:AdminCreateUser", "cognito-idp:AdminGetUser", "cognito-idp:AdminAddUserToGroup", "cognito-idp:AdminDeleteUser"],
      "Resource": "arn:aws:cognito-idp:<region>:<account-id>:userpool/<user-pool-id>"
    },
    {
      "Sid": "ThrowawayAccountRows",
      "Effect": "Allow",
      "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:DeleteItem"],
      "Resource": ["arn:aws:dynamodb:<region>:<account-id>:table/<user-table>", "arn:aws:dynamodb:<region>:<account-id>:table/<user-table>/index/*"]
    },
    {
      "Sid": "Orphan",
      "Effect": "Allow",
      "Action": ["dynamodb:Scan", "dynamodb:DeleteItem"],
      "Resource": "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>--data"
    }
  ]
}
```

The execution roles of the two functions (what the service itself may do) are built by `ensure_architect.py` (`api_role_policy_build`, `worker_role_policy_build`): the rows of the data table and the objects of the data bucket for both; the user table and starting the worker for the api function only. The worker reaches the hosts of repositories over the internet, which needs no permission.
