# Vault service: implementation

How the sub-project `_doc_page_vault` is built, deployed and tested. What the service is: `doc_page_vault_req.md` and the documents of react-doc it names. The design of its resources on AWS (the table, the two buckets, the two functions, how a change of files is one transaction) is **not repeated here**: `@react-doc/backend_remote/aws/remote-vault-aws.md`.

```text
_doc_page_vault/
  backend/                 what both lambdas run (one zip)
    lambda_function.py       how the service is made of what aws gives it
    vault_service.py         START HERE: every route of the contract; what the worker does
    vault_tree.py            what a path, a folder, a change list and a zip of files are
    vault_model.py           what a root holds by the folder convention of react-doc
    vault_store.py           the table and the buckets on aws
  config.yaml              the config, example layer (config.0.yaml: authentic, git-ignored)
  config_gen.py            names of the resources, the config the service is given
  ensure_architect.py      every resource of the service, ensured; --delete all
  ensure_frontend.py       the site of the portal: ensured, the page built and placed; --delete
  check_deploy.py          the deployed service checked, with a throwaway account
  vault_maintain.py        the maintenance door of the deployed service, from this machine
  test.py                  the service tested on this machine, without aws
  vault_store_local.py     the service over a table and two buckets in memory
  test_sample.py           a small doc page folder made on this machine
  local_serve.py           the service on this machine, over http (for working on the portal)
  script-page/             page-create.mjs (makes the page of the deployment), site-dev.mjs (serves it)
  generated/               what scripts make (git-ignored): the packages of the lambdas, pages
```

## The parts and their edges

The service is written once and run in three places. What differs is only what it is handed:

```text
                    the table     the buckets     an action is started by       the maintenance door
aws                 DynamoDB      S3 (two)        invoking the worker function  the api function invoked
test.py local       in memory     in memory       the test, when it says so     request_as() called
local_serve.py      in memory     in memory       a thread                      (none)
```

- **`vault_service.py` imports no boto3.** It stands on the frame every service of the remote backend stands on, `/aws_utils/remote_service_util.py` (`RemoteService`): how a request finds its route and its account (the role, MFA), the one place an answer is made, the maintenance door (`request_as`), and the actions (their rows, how one is made holding its target, taken by a worker, ended, and ended when its worker is gone). The code service (`_doc_page_code`) is the other class below it. `vault_service.py` adds the routes, the resources and what the worker does.
- **The door in lambda is shared too**: `/aws_utils/lambda_door_util.py` (`door_build`) turns an event of API Gateway, an action event and a maintenance event into a call of the service, and its answer into a response. `backend/lambda_function.py` only makes the service.
- **Three modules, three concerns.** `vault_tree.py` is plain values (paths, folders listed from rows, change lists, the names of a zip): no table, no react-doc. `vault_model.py` is the one place that knows the folder convention of react-doc: no table, no bucket. `vault_service.py` puts both on rows and objects.
- **Templates are in the same three modules, split the same way** (`@react-doc/backend_remote/template/doc/README.md`). `vault_service.py` has the rows (a template of its owner, the pointers of the catalogue), the two actions (`template_freeze_run`: every root one zip at one revision; `template_instantiate_run`: the roots of a version made, filled and mounted, or all removed again) and who may use one (`use_decide`: the audience, then an allowance of the account). `vault_model.py` alone knows where a root says its storage points and its binds: `storage_read` (the points, the partitions with the point each is bound to), `template_check_build` (what is copied, what gets a space of its own, what is in the way) and `storage_space_set` (the storage file of an instance, with every remote point at `{space}-{instanceId}`). A zip is read by the model through `ZipReader`, as a root of the table is through `RootReader`: the check of a version is read from exactly what was frozen.
- **Versions** (`@react-doc/backend_remote/version/doc/README.md`) are in `vault_service.py` beside snapshots: a row per version (`version#{vaultId}#{docPageId}#{n}`), its zip and file list below the doc page, `versionLast` and `versionRevision` on the doc page row (`root_version_answer`: the version it holds now, whether it changed since). `version_freeze` writes a version of what an action holds; `version_push_run` fills the doc page from the zip a desk sent (`tree_fill`, replace) and freezes it, unless the files are those of the latest version (then no version: `isSame`). `model/get` with a `version` reads the model from its zip through `ZipReader`.
- **Keys** are the frame's (`/aws_utils/remote_service_util.py`: `key_create`, `request_key`; `/aws_utils/remote_key_util.py`: the token, the hash, the grants). The vault service only declares what its keys may be given (`KEY_PERMISSION_DICT`: `version.push`) and checks what a grant names (`key_grant_check`). `backend/lambda_function.py` opens the key door (`key_door_set`): the account of a key is its profile row of the user table, its roles its groups in the user pool now (`user_identity_util.user_role_list_from_pool`). On this machine `remote_local_util.key_door_local_set` does it with the local account.
- **The table and bucket adapters are those of `_doc_page_storage`**, used as they are (`storage_db.py`, `storage_s3.py`, zipped into the lambdas beside the backend; `vault_store.py` adds a scan of keys, a copy between buckets, a listing of a prefix, a file moved to and from an object). Their stand-ins in memory are shared with the code service (`/aws_utils/remote_local_util.py`): `LocalDb` also refuses what DynamoDB refuses and a plain memory table lets pass (two writes of one row in one transaction).
- **The standalone modules of `/aws_utils/`** the backend imports are zipped in (`config_gen.PATH_MODULE_SHARED_LIST`): the frame and its keys (`remote_key_util`), the door, `id_util`, `user_identity_util`, `client_instance_util`, `time_text_util`.
- **The package beyond the runtime** (PyYAML, for the model) is installed for the platform of lambda into `generated/lambda-dep/` (`/aws_utils/lambda_dep_util.py`) and zipped into both functions.

## Config

`config.yaml` says what every key is. The ones that decide the most:

| key | what it decides |
| --- | --- |
| `name_prefix` | the prefix of every resource: `{prefix}--{name}` |
| `doc_page_vault.access.use` | the access rules of the service, `[{ role, is_mfa_required }]`: a group of the user pool, with or without MFA. `doc-page-user` as it is, `doc-page-manage` with MFA |
| `doc_page_vault.vault.default_name` | what the default vault of an account is called when it is made |
| `doc_page_vault.limit.template_*` | how many templates an account holds and how many versions one keeps; how many instances of a template one account holds when the template says nothing, and the most a template may say |
| `doc_page_vault.limit.*` | the limits of an account, a vault, a root, a request (they protect the bill) |
| `doc_page_vault.data.transfer_expire_day` | after how long what lies in the transfer bucket is removed |
| `doc_page_vault.lambda.worker` | how long an action may run (`timeout_sec`), and its work folder (`ephemeral_storage_mb`) |

**Who is served is a set of rules, and the deployment's to say.** `access` of this config is what the service holds when the deployment has no shared config; with one (`/_doc_page_config`, the section `access.serviceByName.vault`), the rules there hold, are read by the function while it runs, and are changed there without deploying this sub-project again (`/_doc_page_config/doc_page_config_impl.md#who-reads-it`). `ensure_architect.py` says at its end which rules hold and where they are from; `check_deploy.py` compares what the deployed service says with them. A rule is a role (a group of the user pool) with or without MFA, and an account is served when it satisfies one (`@react-doc/backend_remote/config/doc/README.md#access`).

**Who holds a role**: as for the code service (`/_doc_page_code/doc_page_code_impl.md#config`); an account that registered is given the roles the sign-up policy names. The groups of the rules are made by whichever sub-project is ensured first.

**Who may offer a template to other accounts is the level `system`** of the same rules (`access.serviceByName.vault.system` of the shared config: `doc-page-manage` with MFA). Left out, it falls back to the rules of `use`, and every account could publish for every other one: the shared config of a deployment says it. Making a template of one's own workspace, and an instance of a template one is offered, are of the level `use`.

**An allowance of an account** (what an account admin gave it for one template, or for every one: `/_0_auth_cognito/auth_cognito_impl.md#allowances`) reaches the service with the profile row it reads for every request: `ctx.user["allowance"]`. The two doors without a session (maintenance, between subsystems) know none, and apply what the template says.

**The default vault** (`backend/vault_service.py` `vault_default_ensure`, called by the hook `account_ready` of the frame for every route of an account): the row `account` of the account names it; it is written once, with the vault, in one transaction. `maintain/account/remove` (the maintenance door) removes everything of an account, the default vault too: what `check_deploy.py` does with its throwaway accounts, since a page never removes a default vault.

## Scripts

```sh
python3 ensure_architect.py            # the group, table, two buckets, both lambdas with their roles, the http api
python3 check_deploy.py                # the deployed service: https, then the flow with a throwaway account
python3 ensure_frontend.py             # the site of the portal: bucket, distribution, the page built and placed
python3 vault_maintain.py account      # the maintenance door: the accounts that hold something
node {react-doc}/main/frontend/cli/doc-cli.js remote push DIR   # a doc page folder of a desk pushed as the next version, with a key
python3 test.py                        # the service on this machine, without aws
python3 local_serve.py --seed          # the service on this machine at http://127.0.0.1:45198
node script-page/site-dev.mjs          # the page of the deployment served on this machine (port 45188)
```

- **`ensure_architect.py`** composes the steps every service of the remote backend is made of (`/aws_utils/service_architect_util.py`) and follows the rules of the project (`/doc/aws_oa.md#arthitecture-ensurement`): create if missing, update if the config differs, never recreate; a denied call is recorded and listed with the policy to attach. Both functions get the same zip; the worker is set to no retry.
- **`check_deploy.py https`** only reads. **`flow`** makes a throwaway account of the user pool, walks the access rule with real sessions, then works the service as a page does: a vault, a doc page, files written and moved, an upload sent to its signed address, the zip of a folder imported by the worker, its model, a workspace mounting it, a snapshot taken, downloaded and restored, a doc page filed in the archive and in the trash (what a mount and the trash ask of each other on the real table); then the maintenance door for that account; then everything is removed, and the account. **`account`**, **`account-remove`**, **`orphan`**: as for the code service. What the two checks share is `/aws_utils/service_check_util.py`.
- **`test.py`** runs the whole service on this machine: every route, the access rule, the files and their change lists, uploads, imports, the model, mounts (one doc page in several workspaces), the state of a doc page (archive, trash) with its history, snapshots, the actions, the maintenance door, the door in lambda, the keys of the buckets, the limits; then (**`test.py template`**, part of the default run) templates: a workspace with its doc pages frozen, the check of a version, the audience and the catalogue, instances in two accounts with a space each, how many an account may hold, an allowance, versions, an instance that fails, a template removed; then (**`test.py version`**, part of the default run) versions: frozen, pushed (refused over a change no version holds, unless forced; the same files make no version), read, removed; a template saying the version of each doc page; and keys at the key door: made, the routes their grant opens and no other, the account's roles and MFA, expiry, revocation. **`test.py large`** takes the worker through a root that is not small: some hundreds of files and one larger than it holds in memory, imported, kept as a snapshot, restored, every file compared by its hash.
- **`local_serve.py`** is the service for working on the portal: in memory, on the loopback address only, nobody signed in (its status says `auth.kind: "none"`). Its key door is open: a key made with `POST /key/create` pushes with `react-doc remote push`, as against the deployed service. `--seed` puts a vault with sample doc pages (one mounted by two workspaces, one archived, one in the trash), two workspaces and a snapshot in it, and a template of a workspace (one partition of files, one bound to a remote point) with an instance of it; `--page DIR` puts a doc page folder of this machine into it. An address it answers for an upload or a download is one of itself.

## The maintenance door

`vault_maintain.py` is the door from this machine: it invokes the api function with a maintenance event (`/aws_utils/lambda_door_util.py`: `maintain_invoke`), as the account `--user-id` names. Nobody signs in; whoever may invoke the function may ask.

```sh
python3 vault_maintain.py account                                   # who holds something
python3 vault_maintain.py call GET /overview --user-id U            # any route of the contract, as that account
python3 vault_maintain.py check --user-id U [--repair]              # every root: its files against its objects
python3 vault_maintain.py push DIR --user-id U --vault-id V --name "My doc"   # a doc page of this machine, into a vault
python3 vault_maintain.py pull DIR --user-id U --vault-id V --root-id R       # a root, into a folder of this machine
```

**For an agent that rewrites what the vault keeps** (the format of an item changed with a version of react-doc): walk `@react-doc/backend_remote/vault/doc/README.md#a-maintenance-run` with `call`. It never touches the buckets: a snapshot first, then `model/item/list` for the files of every item, `file/read`, and `file/change` with the hash read as `hashBase`.

## The portal

The portal is the package `remote-vault` of react-doc (`@react-doc/backend_remote/vault`). This sub-project makes the doc page of **its** deployment and hosts it, as the code service does, with the same scripts:

```text
script-page/page-create.mjs      which service this is; how such a page is made: /script-page/remote-portal-page.mjs
  -> a doc page under generated/ (git-ignored), importing the packages remote-vault and aws-utils
  -> an auth provider object: the user pool and the app client of _0_auth_cognito (its config_gen.yaml)
  -> a vault service object: the api endpoint of this sub-project (config_gen.yaml), that auth provider
  -> PortalDefault: the address of the page opens the portal Vault
ensure_frontend.py               which sub-project this is; how a site is made: /aws_utils/site_util.py
  -> the page built as one html file (react-doc build), kept gzipped as index.html of the site bucket
  -> a cloudfront distribution reading that bucket only
```

**A first use**: the account needs a role of the access rules, and an authenticator app where its rule asks MFA, as for the code service (`/_doc_page_code/doc_page_code_impl.md#the-portal`). An account that registered at the management center has both from its first sign-in.

## IAM policy of the deploy user

What the scripts need when the sub-project is set up from nothing (`/doc/aws_oa_impl.md#giving-the-deploy-user-a-permission`). It is the policy of the code service (`/_doc_page_code/doc_page_code_impl.md#iam-policy-of-the-deploy-user`) with the prefix of this sub-project, and three things more: the CORS of a bucket, a scan of the data table for `orphan`, and invoking the api function as the maintenance door. Replace `<account-id>`, `<region>`, `<prefix>` (the name prefix), `<user-pool-id>`.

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
      "Action": ["dynamodb:DescribeTable", "dynamodb:CreateTable", "dynamodb:UpdateTable", "dynamodb:DeleteTable", "dynamodb:Scan", "dynamodb:DeleteItem"],
      "Resource": "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>--*"
    },
    {
      "Sid": "Bucket",
      "Effect": "Allow",
      "Action": [
        "s3:CreateBucket", "s3:DeleteBucket", "s3:ListBucket", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads",
        "s3:GetBucketVersioning", "s3:PutBucketVersioning", "s3:PutBucketPublicAccessBlock",
        "s3:PutLifecycleConfiguration", "s3:PutBucketCORS", "s3:PutBucketTagging", "s3:GetBucketPolicy", "s3:PutBucketPolicy",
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
        "lambda:GetFunctionEventInvokeConfig", "lambda:PutFunctionEventInvokeConfig", "lambda:InvokeFunction"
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

`check_deploy.py` needs more, on the user pool and the user table, for its throwaway account (`flow`, `account`) and for `orphan`: the two statements `ThrowawayAccount` and `ThrowawayAccountRows` of the code service's document, unchanged.

- **`lambda:InvokeFunction` is the key of the maintenance door.** Whoever holds it on the api function acts as any account of the service. It is given to the deploy user only.

The execution roles of the two functions (what the service itself may do) are built by `ensure_architect.py` (`api_role_policy_build`, `worker_role_policy_build`): the rows of the data table and the objects of both buckets for both; a scan of the data table (the maintenance route that lists the accounts), the user table and starting the worker for the api function only.
