# Shared config of the remote backend: implementation

How the sub-project `_doc_page_config` is built and run. What it is for: `doc_page_config_req.md`. What its sections mean: `@react-doc/backend_remote/config/doc/README.md`. Its design on AWS (the table, how it is written and read): `@react-doc/backend_remote/aws/remote-config-aws.md`. This document is what a person running it needs.

```text
_doc_page_config/
  config.yaml              the sections, example layer (config.0.yaml: authentic, git-ignored)
  config_gen.py            the name of its table; what checks each section
  ensure_architect.py      the table, the sections written; --show, --history, --delete all
  test.py                  the rules, the table in memory, a temporary table on aws
  config_gen.yaml          written by the ensure script: the name of the table (git-ignored)
/aws_utils/
  shared_config_util.py    the rows of the table; SharedConfig (a service reading), section_write
  access_rule_util.py      the section access: its rules read and applied; pure
  signup_policy_util.py    the section signUp: the policy read and applied; pure
  dynamo_memory_util.py    a table in memory with the calls those modules make, for tests
```

## The sections

Under `doc_page_config.section` of the config, in the camelCase of the contract (a section is written into the table as it is):

```yaml
doc_page_config:
  section:
    signUp:                       # read by the account service of /_0_auth_cognito
      mode: allowList             # closed | allowList | open
      wayList: [password, google]
      allowList: ["someone@example.com", "@example.org"]
      accountCountMax: 200        # mode open
      roleList: [doc-page-user]   # groups of the user pool
      policyByName:               # named policies: one per application (a product of /_doc_page_deploy)
        cv:
          mode: allowList
          wayList: [password, google]
          allowList: ["@example.org"]
          roleList: [product-cv, doc-storage]   # the role of the product, and what its pages need
    access:                       # read by /_doc_page_code, /_doc_page_vault, /_doc_page_deploy, /_doc_page_service
      serviceByName:
        vault:
          use:
            - { role: doc-page-user }
            - { role: doc-page-manage, isMfaRequired: true }
```

- **A list of the authentic layer replaces the list of the example layer whole** (`dict_update_deep` merges mappings, not lists): the allow list of `config.0.yaml` is the allow list.
- **The authentic layer holds what is a person's**: the addresses of the allow list. It is git-ignored, as every `config.0.yaml`.
- **A named policy is written in the authentic layer only.** A mapping of the example layer is merged into the one of the authentic layer, so an example policy written there would be a policy of every deployment: `config.yaml` shows one in a comment. What a named policy means, and why an account takes it signed in instead of being given its roles at registering: `@react-doc/backend_remote/config/doc/README.md#named-policies`.
- **A role must be a group of the user pool.** This sub-project does not make groups: the config of `_0_auth_cognito` names them (`cognito.user_pool.groups`), and the ensure script of each service makes the ones of its rules. The ensure script of `_0_auth_cognito` says which role of `signUp.roleList` the pool's config does not name.

## Running it

```sh
python3 ensure_architect.py                   # the table, every section written when it differs
python3 ensure_architect.py --show            # the sections as the table holds them, with their revision
python3 ensure_architect.py --history signUp  # the revisions of one section, the newest first
python3 ensure_architect.py --delete all      # the table removed (typed confirmation); --assume-prefix
python3 test.py                               # no aws: the rules, the store in memory
python3 test.py aws                           # a temporary table on aws, removed afterwards
python3 test.py --clean                       # temporary tables earlier runs left
```

**Changing something** (an address on the allow list, a rule): edit `config.0.yaml`, run `python3 ensure_architect.py`. Nothing else is run. The script prints, per section, `written, revision N` or `unchanged`; the services read it within a minute.

```text
ensure_architect.py
  -> the config does not read (a mode that is none, a rule without a role, a service
     or a section that is none)          the script ends, NOTHING is written
  -> the table ensured
  -> each section: written when it differs from the table (a new revision)
  -> a section of the table the config no longer names: its current row removed
     (a service then holds the default of its own config); its revisions stay
  -> config_gen.yaml: the name of the table
```

## Who reads it

A service is told of the table by **its own** ensure script, which reads `config_gen.yaml` of this sub-project when it runs (`/aws_utils/service_architect_util.py`: `shared_config_env_build`, `statement_shared_config`): the environment variable `TABLE_CONFIG` of its function, and `dynamodb:GetItem` on the table for its role. So:

- **The first deployment has an order**: this sub-project, then `_0_auth_cognito`, then the three services. A service ensured before the table existed is ensured once more.
- **A deployment without this sub-project** (no `config_gen.yaml` here) gives its services no table: each holds the rules of its own `config.yaml` (`access`), and the account service the policy of its own (`account_service.signup.policy`).
- **`_0_auth_cognito` reads the section `signUp` only when its config says so** (`account_service.signup.policy_source: shared`): the auth backend serves other things than doc pages, and takes its sign-up policy from here by a choice of its deployment, not by its code.

| reader | section | what it does with it |
| --- | --- | --- |
| `_0_auth_cognito` (the pool trigger of its account service, `GET /status`, `POST /me/policy/take`) | `signUp` | lets an address register or refuses it, under the general policy or a named one; gives a new account its roles, and an account that takes a named policy the roles of that one; says what a page offers |
| `_doc_page_deploy` (the check of a product) | `signUp.policyByName` | says which named policies there are and which roles each gives, so a console picks among them and says when the policy of a way in does not give the role of its product. It applies none |
| `_doc_page_code`, `_doc_page_vault`, `_doc_page_deploy`, `_doc_page_service` (the frame of a service) | `access.serviceByName.{code\|vault\|deploy\|service}` | serves an account or refuses it, at every request; says its rules in `GET /status` |

## Test

`test.py local` (the default, no AWS): the rules of both sections with their refusals (one rule is enough, a level with rules of its own, an allow list with addresses and domains, the cap), the layered config of the sub-project read and its mistakes refused, and the table in memory: a section written, read, written again unchanged, changed, its revisions, a section removed and written again, and a service reading through its cache. `test.py aws` runs the same store flow against a temporary table `{prefix}-temp-{time}--config`.

What a deployed service makes of a section is checked by that service's `check_deploy.py`, which compares the rules its status says with the ones this table holds.

## IAM policy of the deploy user

What the scripts of this sub-project call. `<account-id>` is the 12-digit AWS account id, `<prefix>` the `name_prefix` of `config.0.yaml`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ConfigTable",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable", "dynamodb:CreateTable", "dynamodb:DeleteTable",
        "dynamodb:GetItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:PutItem", "dynamodb:DeleteItem"
      ],
      "Resource": "arn:aws:dynamodb:*:<account-id>:table/<prefix>-*"
    },
    { "Sid": "ResidueDiscovery", "Effect": "Allow", "Action": ["dynamodb:ListTables"], "Resource": "*" }
  ]
}
```

`PutItem` is what a transaction of two puts needs. The pattern `<prefix>-*` covers the table and the temporary tables of the test.
