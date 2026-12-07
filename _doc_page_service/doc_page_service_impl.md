# Backend service subsystem: implementation

What is asked: `doc_page_service_req.md`. What the subsystem answers is the contract in react-doc (`@react-doc/backend_remote/service/doc/remote-service-contract.md`), and its design on AWS is there too (`@react-doc/backend_remote/aws/remote-service-aws.md`: the resources, the rows of the table, who may invoke whom). This document says how the sub-project is built and run.

```text
a page ──https──► API Gateway ──► the api function ──────► the function of a provider (another sub-project)
                                    │   service_subsystem.ServiceSubsystem      a script behind service_provider_util
                                    │   over the table, through the gate
                                    └─ starts ─► the worker function ───► the same provider, for a job
```

## The parts and their edges

| part | file | knows of AWS |
| --- | --- | --- |
| the subsystem: every route, templates, instances, infra names, calls, jobs | `backend/service_subsystem.py` (`ServiceSubsystem`, a class below `RemoteService` of `/aws_utils/remote_service_util.py`) | nothing |
| how a provider is asked: the kinds of bindings | `backend/service_gate.py` (`ProviderGate`: `lambda`, `local`) | the invocation of a function |
| the subsystem in lambda | `backend/lambda_function.py` | boto3 clients, the environment |
| the subsystem on this machine | `service_store_local.py` (`subsystem_local_make`) | nothing |
| the frame of a provider | `/aws_utils/service_provider_util.py` (`ServiceProvider`, `provider_build`) | only how a provider in lambda reaches the subsystem |
| how a provider registers | `/aws_utils/service_register_util.py` (`template_register`) | the permissions of functions |

**Start reading at `ServiceSubsystem.api_call`** (one call carried to a provider), then `instance_make` (an instance made) and `maintain_template_register` (a template registered).

- **The subsystem is handed its table and a gate**, as every service of the remote backend is handed its table and its bucket. On AWS the gate invokes functions; on a desk it calls providers registered under a name (`{ kind: "local", name }`).
- **A declaration is read with the code a desk reads a script with.** `service_define.py` of react-doc is zipped into the functions (found through `frontend.react_doc_dir`): the subsystem checks the parameters of a call with its `api_param_dict_build` and writes OpenRPC with its `openrpc_document_build`. A provider normalizes its declaration with its `expose_build`.
- **What one request reads of the table** is gathered by `Lookup`, each thing once and only when asked for: a call of an instance by its id reads the instance and its template; a listing reads the partition of the account and the templates.
- **A declaration and a config are kept as json text** (`exposeText`, `configText`): a table keeps no fraction as it is.

## The rows

`@react-doc/backend_remote/aws/remote-service-aws.md#the-table` lists them. In short: templates in `r#template` (with a name row in `r#name`), the instances and explicit routes of an account in `u#{userId}`, a pointer `p#instance / {serviceId}` saying whose an instance is, the jobs as actions in `a#{userId}`. Nothing is kept as a counter: how many instances an account holds is counted from its rows.

## A provider, and how it is registered

A provider is a sub-project of its own (`/livestream`). Its function runs a script of the service layer of react-doc behind the frame:

```python
# backend/lambda_function.py of a provider
from service_provider_util import provider_build
from livestream_service import Livestream      # class Livestream(Service): expose + @api methods

def resource_make():                            # called once: what every script object is handed
    return {"db": ..., "config": ...}           # as context.resource

lambda_handler = provider_build(Livestream, resource_make)
```

What a script reads on a cloud, beside what it reads on a desk:

| | |
| --- | --- |
| `self.context.owner["userId"]` | the account that holds the instance. Everything the service keeps is kept under it and `self.context.service_id` |
| `self.context.caller` | who calls: `kind` (`page`, `service`, `kernel`, `public`), `user` (`{ userId, userName, roleList }`: the account signed in; `None` for `public` and `kernel`), `service_id` (the instance that calls, for `service`) |
| `self.context.config` | the config of the instance as the subsystem holds it now |
| `self.context.resource` | what `resource_make()` answered |
| `self.context.time_text(ms)`, `time_ms`, `id_make()`, `id_random_make()` | a time in the zone of the reader, the time of the event, ids |
| `raise ServiceError(code, message, data)` | a refusal, which reaches the page unchanged |
| `def health(self)` | optional: `{ health, message, resourceList }`, asked when a page asks how the instance is |

Registering is one script of the provider's sub-project, run after its function is deployed:

```python
from aws_utils.service_register_util import template_register
template_register(config, subsystem_gen, provider_function_name, provider_role_arn_or_none,
                  {"name": "livestream", "description": "...", "note": "..."},
                  {"audience": "member", "roleList": ["product-livestream"], "instanceCountMax": 3})
```

```text
template_register
  -> a permission on the PROVIDER's function for the two roles of the subsystem (service-subsystem-api,
     service-subsystem-worker): the subsystem has no statement naming a provider
  -> when the provider calls the subsystem (its role is given): a permission on the api function
     of the subsystem for that role
  -> POST /maintain/template/register at the maintenance door: the subsystem asks the function
     what it exposes. a declaration that differs from the one kept is a new version
```

`use` is what a NEW template starts with; registering again never changes who may use it (`template_use_set`, or `POST /template/use/set` of a page of the level `system`). `subsystem_gen` is what `ensure_architect.py` recorded under `doc_page_service` of `config_gen.yaml`: `api_function`, `api_role_arn`, `worker_role_arn`, `api_endpoint`.

## Config

`config.yaml` (example layer) and `config.0.yaml` (authentic, git-ignored: the name prefix). The key of the sub-project is `doc_page_service`.

- **`access`**: who the subsystem serves when the shared config of the deployment does not name it (`/_doc_page_config`, `access.serviceByName.service`): any account at the level `use` (the audience of a template decides the rest), `doc-page-manage` with MFA at the level `system`.
- **`limit`**: answered by `GET /status`.
- **`provider.timeout_sec`**: how long a call or a hook waits for a provider.
- **`throttle`, `throttle_public`**: the rate limits of the API, the second for the route answered to anybody.
- **`frontend.react_doc_dir`**: the checkout of react-doc: the portal is made with it, and `service_define.py` is zipped from it.

Environment of both functions: `TABLE_DATA`, `TABLE_USER`, `SERVICE_CONFIG` (json: `config_gen.service_config_build`), `FUNCTION_WORKER`, and `TABLE_CONFIG` when the deployment has a shared config.

## Scripts

| script | what it does |
| --- | --- |
| `ensure_architect.py` | the table, the two roles and functions, the HTTP API with the route answered to anybody; writes `config_gen.yaml`. `--delete all` removes them |
| `test.py` | the subsystem in memory, with sample services behind the frame of a provider: 228 checks, no AWS. `python3 test.py infra` runs one group |
| `local_serve.py [--seed]` | the subsystem on `http://127.0.0.1:45207`, in memory (`launch-dev doc-page-service-local`); `--seed`: the sample templates and a few instances |
| `check_deploy.py` | the deployed subsystem: `https` (reads only), `flow` (a throwaway account and a throwaway provider function walk it: registration, audience, instances, a call with a real session, a call without a token, a job, the door between subsystems; everything removed after), `account`, `orphan`, `provider-remove` |
| `ensure_frontend.py` | the site of the portal Services (`launch-dev aws-doc-page-service` serves the same page on this machine) |
| `service_sample.py` | the sample services: `store` (infra), `todo-list`, `todo-strict`, `profile` (single), `relay`, `probe` |
| `check_provider/lambda_function.py` | the throwaway provider of `check_deploy.py flow`: the sample `probe` as a function |

Order of a first deployment: `_doc_page_config` (when the deployment has one), `_0_auth_cognito`, then this sub-project, then each provider (its `ensure_architect.py`, its `service_register.py`).

**For the test of a provider**: `service_store_local.py` is loaded by the sub-project of the provider (`aws_utils.remote_local_util.sub_module_load`), which registers its own provider at a subsystem in memory and walks it as a page does:

```python
store = sub_module_load(DIR_SUBSYSTEM, "service_store_local")
subsystem, db = store.subsystem_local_make()
provider = ServiceProvider(Livestream, resource_make, store.subsystem_call_local_make(subsystem))
store.template_register_local(subsystem, "livestream", provider.handle, use={"audience": "account"})
status, answer = subsystem.request("POST", "/api/call", {}, {...}, store.claims_local_build(), {})
```

## The portal

The portal Services is the package `remote-service` of react-doc (`@react-doc/backend_remote/service`): its type `remote-service.service` names the subsystem in its metadata (`remoteService: { url, authProvider }`). `script-page/page-create.mjs` makes the doc page of the deployment with the helper every service shares (`/script-page/remote-portal-page.mjs`), `ensure_frontend.py` builds and places it (`/aws_utils/site_util.py`).

## The shared config

The subsystem reads the section `access` like every service. Until the deployment names it there, the rules of this sub-project's config hold. To move them to the shared config, whoever runs the backend adds to `/_doc_page_config/config.0.yaml` and runs its `ensure_architect.py`:

```yaml
doc_page_config:
  section:
    access:
      serviceByName:
        service:
          use:
            - { role: "" }
          system:
            - { role: doc-page-manage, isMfaRequired: true }
```

## IAM policy of the deploy user

What the scripts need when the sub-project is set up from nothing (`/doc/aws_oa_impl.md#giving-the-deploy-user-a-permission`). Replace `<account-id>`, `<region>`, `<prefix>` (the name prefix), `<user-pool-id>`.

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
      "Resource": [
        "arn:aws:lambda:<region>:<account-id>:function:<prefix>--*",
        "arn:aws:lambda:<region>:<account-id>:function:<prefix>-temp-*"
      ]
    },
    {
      "Sid": "LogGroup",
      "Effect": "Allow",
      "Action": ["logs:DeleteLogGroup"],
      "Resource": "arn:aws:logs:<region>:<account-id>:log-group:/aws/lambda/<prefix>-*"
    },
    {
      "Sid": "HttpApi",
      "Effect": "Allow",
      "Action": ["apigateway:GET", "apigateway:POST", "apigateway:PATCH", "apigateway:PUT", "apigateway:DELETE"],
      "Resource": ["arn:aws:apigateway:<region>::/apis", "arn:aws:apigateway:<region>::/apis/*"]
    }
  ]
}
```

- `lambda:InvokeFunction` on the api function is the maintenance door: `check_deploy.py`, and the `service_register.py` of every provider.
- `<prefix>-temp-*` is the throwaway provider of `check_deploy.py flow` (`{prefix}-temp-check--provider`), run with the worker role of the subsystem.
- The site of the portal (`ensure_frontend.py`) needs the statements `Bucket` and `Site` of `/_doc_page_code/doc_page_code_impl.md#iam-policy-of-the-deploy-user`, with this prefix.
- `check_deploy.py` needs, on the user pool and the user table, what the check of every service needs for its throwaway account (the same document), and `dynamodb:Scan` on the table of the subsystem for `orphan`.
- **The sub-project of a provider** needs, to register: `lambda:GetPolicy`, `lambda:AddPermission`, `lambda:RemovePermission` on its own function and on the api function of the subsystem, and `lambda:InvokeFunction` on the api function of the subsystem.
