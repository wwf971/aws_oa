# Deployment service: implementation

How the sub-project `_doc_page_deploy` is built, deployed and tested. What the service is: `doc_page_deploy_req.md` and the documents of react-doc it names. The design of its resources on AWS (the table, the two buckets, the edge, how a build, a release and a visitor run, how a domain is attached) is **not repeated here**: `@react-doc/backend_remote/aws/remote-deploy-aws.md`.

```text
_doc_page_deploy/
  backend/                 what both lambdas run (one zip)
    lambda_function.py       how the service is made of what aws gives it
    deploy_service.py        START HERE: every route of the contract; what the worker does
    deploy_source.py         the source of a build: a vault workspace laid out as a desk has it
    deploy_check.py          what a workspace needs against what an environment provides
    deploy_edge.py           what the edge is told, the tokens of the way in, the decision of a request
    deploy_store.py          on aws: the peers, the key value store, route 53, the certificate manager
  edge/
    edge-function.js         the cloudfront function of the edge (mirrors deploy_edge.py)
    edge-run.mjs             runs it in node, for the test
    gate-local.html          the way in on this machine
  builder/builder_core.py  a builder: takes a build that waits, builds it, puts the bundle
  builder_run.py           a builder of this machine, for the deployed service
  config.yaml              the config, example layer (config.0.yaml: authentic, git-ignored)
  config_gen.py            names of the resources, the config the service is given
  ensure_architect.py      every resource of the service, ensured; --delete all
  ensure_frontend.py       the site of the portal and the page of the way in; --delete
  check_deploy.py          the deployed service checked, with a throwaway account
  deploy_maintain.py       the maintenance door of the deployed service, from this machine
  demo_make.py             something to look at, made for one account through the maintenance doors
  template_cv_make.py      a template start to end: a CV workspace made a template, an instance built and placed
  product_cv_make.py       a product start to end: the CV workspace placed as an application with ways in of its own
  product_zene_make.py     zene with versions: pushed by react-doc remote push with a key, a template, a product
  product_transfer_make.py the board Transfer of file-transfer, as zene: its page made here, pushed, a template, a product
  product_livestream_make.py  the console of /livestream, the same way: its page names the backend service subsystem and what it relies on
  product_page_util.py     what the two share: a product whose page is made here, pushed with a key, built and placed
                           at a version, upgraded
  test.py                  the service tested on this machine, without aws
  deploy_store_local.py    the service over stand-ins, with the code and vault services beside it
  local_serve.py           the three services on this machine, over http
  script-page/             page-create.mjs (the portal), gate-create.mjs (the way in), site-dev.mjs,
                           template-cv-page.mjs (the doc page a CV workspace template is made of)
  generated/               what scripts make (git-ignored)
```

## The parts and their edges

The service is written once and run in three places. What differs is only what it is handed:

```text
                  the table,     the other two        the edge         a domain          an action is
                  the stores     services                                                started by
aws               DynamoDB, S3   their api functions  the key value    route 53, the     invoking the
                                 invoked (peer)       store            certificate       worker function
                                                                       manager
test.py           in memory      in this process      a mapping        what was asked,   the test
local_serve.py    in memory      in this process,     a mapping, and   kept              a thread
                                 each served too      /__site/ served
```

- **`deploy_service.py` imports no boto3.** It is a class below the frame every service of the remote backend stands on (`/aws_utils/remote_service_util.py`). The frame got three things with this service, used by all: the door between subsystems (`request_peer`, the event kind `peer` of `/aws_utils/lambda_door_util.py`), a scope for a route any account signed in is answered (`SCOPE_SIGNED`), and the roles of a request on its context.
- **Five modules, five concerns.** `deploy_edge.py` and `deploy_check.py` are plain values. `deploy_source.py` is the one place that knows the folder convention of react-doc (a workspace file, its doc pages, its config). `deploy_service.py` puts them on rows and objects. `deploy_store.py` is everything of AWS.
- **The table and the stores are those of the vault service**, used as they are (`/_doc_page_vault/backend/vault_store.py`, itself on the adapters of `_doc_page_storage`), zipped into the lambdas from where they are.
- **The edge is decided twice, and compared.** `edge/edge-function.js` runs at CloudFront; `deploy_edge.request_resolve` answers a target on a desk. `test.py edge` runs both on the same requests. The runtime of a CloudFront function is not the one of node (no `for…of`, no destructuring), so `ensure_architect.py` also runs the published function at CloudFront on three requests and fails when it does not run.
- **The packages beyond the runtime**: PyYAML (the workspace file of a source) and awscrt (the api of the key value store takes requests signed with SigV4A only, which boto3 signs with it). Installed for the platform of lambda (`/aws_utils/lambda_dep_util.py`) and zipped into both functions. No script of this machine needs awscrt: the edge is written by the functions only.

## Config

`config.yaml` says what every key is. The ones that decide the most:

| key | what it decides |
| --- | --- |
| `name_prefix` | the prefix of every resource: `{prefix}--{name}` |
| `doc_page_deploy.access.use` | who uses the portal: the access rules `[{ role, is_mfa_required }]`. `doc-page-user` as it is, `doc-page-manage` with MFA |
| `doc_page_deploy.access.system` | who attaches a domain and gives an address to the backend itself: the rules of the level `system` (left out: those of `use`). `doc-page-manage` with MFA. With a shared config (`/_doc_page_config`) the rules there hold, as for the other services (`/_doc_page_code/doc_page_code_impl.md#config`) |
| `doc_page_deploy.limit.*` | the limits of an account, a deployment, a build, a product (they protect the bill; the ways in of a product are told to the edge in one entry of a kilobyte) |
| `doc_page_deploy.build.timeout_sec` | how long a builder may take with one build |
| `doc_page_deploy.gate.token_expire_sec` | how long a visitor let in stays in |
| `doc_page_deploy.domain.is_on` | whether the service attaches domains: its roles are given route 53, the certificate manager and the distributions of the backend only then |
| `doc_page_deploy.builder.*` | a builder of this machine: its name, the checkout it builds with |

## Scripts

```sh
python3 ensure_architect.py            # the table, both buckets, the edge, both lambdas with their roles, the http api
python3 check_deploy.py                # the deployed service: https, then the flow with a throwaway account
python3 ensure_frontend.py             # the site of the portal, and the page of the way in
python3 builder_run.py --watch         # a builder of this machine: makes the builds that wait
python3 deploy_maintain.py account     # the maintenance door: the accounts that hold something
python3 demo_make.py --user-id U       # a demo for one account: a vault, two workspaces, both built and placed
python3 template_cv_make.py owner --user-id U --cv DIR      # a CV workspace made a template of the account U
python3 template_cv_make.py instance --user-id U --cv DIR   # an instance of it for the account U: built, placed
python3 product_cv_make.py make --user-id U --cv DIR        # the CV workspace of U placed as the product CV
python3 product_zene_make.py push --user-id U --zene DIR     # the folder of the package zene pushed as its next version
python3 product_zene_make.py make --user-id U                # its workspace, template, deployment, product: placed
python3 product_zene_make.py upgrade --user-id U             # the product brought to the latest version
python3 product_transfer_make.py push --user-id U            # the page Transfer made here and pushed as its next version
python3 product_transfer_make.py make --user-id U            # its workspace, template, deployment, product: placed (upgrade, remove)
python3 product_livestream_make.py push --user-id U          # the console of the livestream, the same commands (make, upgrade, remove, prune)
python3 test.py                        # the service on this machine, without aws (local, edge; `build`: a real build)
python3 local_serve.py --seed          # the three services on this machine (45203, 45198, 45199)
node script-page/site-dev.mjs          # the page of the deployment served on this machine (port 45204)
```

Run the ensure scripts of `_doc_page_code` and `_doc_page_vault` first: their api functions are the door this service asks them at, and `ensure_architect.py` reads their names from their `config_gen.yaml`.

- **`ensure_architect.py`** composes the steps every service of the remote backend is made of (`/aws_utils/service_architect_util.py`) and adds the edge. It also gathers the endpoints of the backend (the site of every portal, the api of every service, from the `config_gen.yaml` of the sub-projects) into `_system/endpoint-list.json` of the data bucket, and has the edge written again from the rows (`/maintain/edge/sync`). Run it again after another sub-project got a site, so the service lists it.
- **The secret of the way in** is made once and kept in the environment of the functions; a later run reads it from there, so a cookie given before still holds.
- **`check_deploy.py flow`** makes a throwaway account, walks the access rule with real sessions, makes a workspace at the vault service, a deployment of it here, has it built by a builder of this machine and placed, then asks the target over https as a visitor: sent to the way in, let in with the cookie, open to anybody once public, gone once withdrawn. Everything is removed at both services, and the account.
- **`test.py`** runs the whole service on this machine with the code service and the vault service beside it: every route, who is served, the check, a build through both hands, releases, who sees a target, portals, addresses and domains, the limits, what is removed. Its builds are sample builds (no node); `test.py build` makes one with `react-doc build`.
- **`demo_make.py`** makes, for one account and through the maintenance doors of the vault service and of this one, a vault with two doc pages and two workspaces (one doc page in both), a deployment of each, built on this machine and placed: one seen by anybody, one by anybody signed in (its address leads to the way in). `--remove` takes it away by its names; the account also finds and removes it in its portals.
- **`template_cv_make.py`** is a template of the vault service start to end, through the maintenance doors (`@react-doc/backend_remote/template/doc/README.md#a-walk-through-a-cv-workspace`). `owner`: `script-page/template-cv-page.mjs` makes a doc page for the package `cv` on this machine (its Profile and Documents objects copied from the package with their example partition ONLY, their partition `real` bound to the storage service of `_doc_page_storage`, the auth provider of `_0_auth_cognito`); it is put into the default vault of the account, mounted by a workspace, frozen as the template **CV workspace** and offered to every account. `instance`: another account makes an instance, a deployment of it is built by a builder of this machine and placed at a target of its own. `remove --side owner|instance` takes either away. The package `cv` lies outside the checkout of react-doc: its parent folder is handed to the builder as one of its own folders of packages.
- **`product_cv_make.py`** is a product start to end, through the maintenance doors (`@react-doc/backend_remote/product/doc/README.md#a-walk-through-a-cv-application`): the CV workspace of the account (the one a CV template is frozen of; made when there is none), a deployment of it built by a builder of this machine, the product **CV** (that deployment at `/`, the role `product-cv`, the Desk as its entry, the ways in `join` and `signin` under the sign-up policy `cv`), a target of the product, placed. It prints the addresses, and what the check of the product says. `remove` takes the target, the product and the deployment away.
- **`local_serve.py`** is the whole remote backend for working on the portals, in memory, with a builder thread and the targets answered below `/__site/`. Its seed has a product placed at a target of its own, and the service is told two sign-up policies (a section `signUp` of this machine), so the check of a product has something to say.

## An environment offered to the instances of a template

What it is for and what it promises: `@react-doc/backend_remote/deploy/doc/README.md#an-environment-offered`. In `backend/deploy_service.py`:

```text
environment_offer_set     the list of templates in the environment row, and a pointer per template
                          (s#offer / {templateId} -> ownerId, environmentId), in one transaction;
                          level system; each template the account's own (asked at the vault service);
                          every library of the environment shared (asked at the code service)
environment_offered_get   the pointer of a template -> the environment row of its owner, while that
                          row still lists the template
deployment_create         a workspace that says a template (workspace/get of the vault service: from)
                          is put under the offered environment unasked: environmentOwnerId on its row
environment_of            the environment of a deployment at every check and build: its own, or the
                          offered one read where it is kept (none once the offer is withdrawn)
environment_resolve,      the libraries of an offered environment read from the code service AS THEIR
order_build               OWNER, with forUserId: the account that builds
```

- **Nothing of another account is written**: an offered environment is read, never touched; a deployment keeps who owns the environment it names.
- **Offering environments is the level `system`** of the access rules of this service (`access.serviceByName.deploy.system` of the shared config).
- **Local test**: `test.py` (`test_template`) walks it with two accounts: an offer refused while a library is not shared, the instance of another account deployed, checked and built under the offered environment, a library unshared and an offer withdrawn.

## Products

What a product is and what is whose: `@react-doc/backend_remote/product/doc/README.md`; its routes: the contract, `#products`. In `backend/deploy_service.py`:

```text
product_*                 the row of a product (product#{id}): its parts (path, deployment id), its role,
                          its entry portal, its ways in, its epoch. every change asks for the level
                          system; a part is written on the condition that its deployment is there
product_check             the parts against the deployments and their builds; the entry against the
                          portals of the entry part (check_build); the role and the policies of the ways
                          in against signUp.policyByName of the shared config (policy_named_list)
target_create             targetType product: made for one product (productId on the row)
target_part_list          what a target shows, as parts: one for a target of one deployment, the parts
                          of the product as they were placed for a product target. the holds of a build
                          and of a deployment, and placeList of a deployment, read it
release_product_create,   a release of a product: every part at the latest build of its deployment that
release_part_list_build   was built (notBuilt with its path; notPlaceable without an entry part)
release_place,            the files of each part put below the prefix of the release, at its path; the
release_part_place        target row keeps the parts as placed
edge_entry_build          the entry of a target: who sees it from its deployment, or from its product
                          (always the way in; the epoch of the product; w: its ways in; n: its entry)
gate_info, gate_enter     a target named by its key or by a host; a product: its way in (the one asked
                          for, or the default), let in when the account holds the role. a refusal says
                          the sign-up policy of the way in: the page asks the account service for it
```

- **The service gives no role.** Who holds the role of a product is said by the token of a visitor (`ctx.role_list`); the policy a way in names is applied by the account service (`/_0_auth_cognito/auth_cognito_impl.md#named-policies`). The two meet in the page of the way in (`@react-doc/backend_remote/deploy/comp-mdx/gate/DeployGate.jsx`): refused with a policy, it asks the auth layer to take it, once, and enters again.
- **What a deployment needs beside this sub-project** for a product whose people register: a group of the user pool for the role, a named policy of the shared config that gives it (and `doc-storage` when its pages keep data at the storage service), and a pattern of the account service over the ways in of the edge (`account_service.signup.return_url_pattern_list`: `{edge_url}/*/__gate/`), so the link of a confirmation email leads back to the way in.
- **The edge function has two more branches** (the word of a way in, the bare address of a product): `test.py edge` runs them in node and in python on the same requests. `ensure_architect.py` publishes the function; its three requests at CloudFront do not reach those branches, so the first product placed is asked once over https (`{target}/join` answers 302 to the way in).
- **Local test**: `test.py` (`test_product`) walks a product of two parts: made, checked, placed, entered with and without the role, its entry and role changed, taken away.

## Versions: pins, builds of versions, upgrades

What they are: `@react-doc/backend_remote/version/doc/README.md`. In `backend/deploy_service.py`: `pin_answer` (a deployment builds `live`, or `version` with a version of each mounted doc page), `deployment_version_set` (`isLatest`: `pin_latest_build`, read from the vault at the door between subsystems), `check_build` (each mount with its versions; the model of a pinned version, `model/get` with `version`; `versionNone`, `versionGone` stop a build); in `backend/deploy_source.py`, `source_read` with a pin reads a pinned doc page from the zip of its version (`version_read`). A release of a product keeps the versions its builds read (`release_part_list_build`), so the product says the version it is at where it is placed. `product_upgrade` pins every part to the latest versions, makes the builds and keeps them on the product; `product_upgrade_advance` places the product once all are built (called by `maintain_build_done` and by a read of the overview).

- **Local test**: `test.py version` (part of the default run): pins set and refused, a build that reads version 1 whatever was written since, a mount the pin does not name, a product at a version, an upgrade carried to its placement, an upgrade whose build is canceled.
- **`product_zene_make.py`** walks it on the deployed backend (`@react-doc/backend_remote/version/doc/README.md#a-walk-through-zene`): `push` makes a key that pushes the doc page Zene only (one day), hands it to `react-doc remote push` in its environment (the key door of the deployed vault service, through API Gateway) and revokes it; `make` and `upgrade` as above, with a builder of this machine.
- **`product_transfer_make.py`** does the same for the board Transfer of the package file-transfer (`@react-doc-apps/file-transfer/doc/README.md#the-product-transfer`), with two differences: the page is MADE on this machine by the package's `script-page/transfer-page.mjs` in a folder of the system's temporary place (outside any git work tree: the command line pushes what git would track, and `generated/` is ignored), and the builder finds the package by its name in `generated/package-link/`, a link named `asset-service` to the package folder `react-doc-apps/file-transfer`, as the config of `/_doc_page_asset` names it (`share.frontend.package_dir`; the folder of a package is looked for under its name). The page is made with the backend `/_doc_page_asset/page_backend.py` writes, and the ids of its objects are kept in `page-id.yaml` of the package (`transferPage`). Role `product-transfer`, sign-up policy `transfer`, entry the portal `frontend:{drive}/transfer`.
- **`product_page_util.py`** is what a product of that kind is made with, written once: a script says what its product is (`ProductPage`: the names of its doc page, workspace, template, deployment and product, its role, its sign-up policy and ways in, the packages the builder finds by links, how its page is made, where the id of its portal is kept) and calls `main`. `product_transfer_make.py` and `product_livestream_make.py` are such scripts. A product is rebuilt with `upgrade` also when its doc page has no new version: what changed may be a package the builder brings.
- **`product_livestream_make.py`** places the console of the livestream (`/livestream/livestream_impl.md`). Its page holds no address of the livestream: `.doc-page/service.yaml` names the backend service subsystem of the deployment and the template the page relies on (`@react-doc/backend_remote/service/doc/README.md#how-a-doc-page-relies-on-a-service`). Its packages lie outside react-doc's `package/` folder, so the builder is handed a folder of links (`generated/package-link-livestream/`): `livestream` and `remote-service` (the kit of the consoles comes with `remote-service`, which names the folder beside it).

## The builder

A build is made outside the service (why: `@react-doc/backend_remote/deploy/doc/README.md#a-build-in-two-hands`). `builder_run.py` is a builder of this machine:

```text
python3 builder_run.py --watch
  -> POST /maintain/build/take     the api function invoked (the maintenance door)
  -> the source read from its signed url, unzipped
  -> node {react-doc}/main/frontend/cli/doc-cli.js build {source}/workspace --out … --kind workspace
  -> the bundle zipped and put to the signed url the service answered
  -> POST /maintain/build/done
```

- **Until a builder runs, a build waits** (`queued`), and the portal says so. Run one with `--watch` on a machine that has a checkout of react-doc with its dependencies.
- **It builds with the checkout the config names** (`builder.react_doc_dir`), and says which in every build (`builder.toolchain`: name, version, commit, `+changes` when files differ from the commit). A package the environment names that the checkout has not is taken from the zip of its commit.
- **A doc page that names npm packages itself** (a package of react-doc kept as a doc page: zene, with the libraries of its piano) has them installed in its folder of the source before the build (`page_package_install`): `npm ci` from its lockfile, `--ignore-scripts`, since what is built is what an account pushed.
- **A builder brings packages of its own beside its checkout**: `builder.package_dir_list` of the config (folders relative to this one) and `--package-dir DIR` of `builder_run.py` name folders that hold packages (`{dir}/{name}/doc-package.yaml`). A package a doc page names is found there as in `package/` of the checkout, and built from the folder as it is, whatever an environment says of it. This is how a workspace that needs a package kept outside react-doc (the package `cv` of a CV workspace) is built by a desk builder without a library of the code service.
- **`lambda:InvokeFunction` on the api function** is what makes a machine a builder (the deploy user has it).

## The portal and the way in

Both are doc pages of react-doc made for the deployment, from the package `remote-deploy` (`@react-doc/backend_remote/deploy`):

```text
script-page/page-create.mjs   the portal: the portal Deploy and the account of the person
                              -> one html file, the site bucket, a distribution of its own
script-page/gate-create.mjs   the way in: a page whose address opens the portal Way in
                              -> a folder, below _system/gate/ of the edge bucket: the edge
                                 answers it at {target}/__gate/ of every target
```

The way in signs a visitor in with the user pool, asks `POST /gate/enter`, keeps the token as a cookie of the target, and goes back to where the visitor wanted to go. **A first use of the portal**: the account needs a role of the access rules, and an authenticator app where its rule asks MFA, as for the code service (`/_doc_page_code/doc_page_code_impl.md#the-portal`). The three portals are also brought together in the management center (`/_doc_page_center`).

## Domains

`domain.is_on` gives the two functions what attaching a domain takes. The portal then has a panel for it (**Addresses**): attach a domain, give a name to a target, to the site of a portal, to the api of a service.

- **A domain is attached only when its hosted zone is in Route 53 of the account.** With none there, the panel lists every generated address and says that no domain is known.
- **This part has not been run against a real domain.** The account has no hosted zone yet, and the deploy user may not read Route 53, so `deploy_store.AwsDomainHost` is written and unverified; everything around it (the rows, the actions, the entries of the edge, the panel) is tested on a stand-in. The first attachment of a real domain should be watched: `python3 deploy_maintain.py call GET /overview --user-id U` shows the state of the domain and the message of a failure.
- **An address of an api** changes where pages find it: run `ensure_frontend.py` of the sub-projects whose pages name it after `config_gen.yaml` names the new address.

## IAM policy of the deploy user

The policy of the vault service (`/_doc_page_vault/doc_page_vault_impl.md#iam-policy-of-the-deploy-user`) with the prefix of this sub-project, and what the edge takes:

```json
{
  "Sid": "Edge",
  "Effect": "Allow",
  "Action": [
    "cloudfront:CreateKeyValueStore", "cloudfront:DescribeKeyValueStore", "cloudfront:DeleteKeyValueStore",
    "cloudfront:CreateFunction", "cloudfront:DescribeFunction", "cloudfront:GetFunction", "cloudfront:UpdateFunction",
    "cloudfront:PublishFunction", "cloudfront:TestFunction", "cloudfront:DeleteFunction"
  ],
  "Resource": "*"
}
```

It also invokes the api functions of `_doc_page_code` and `_doc_page_vault` in no script: only the two roles of this service do (`statement_peer_invoke`). The execution roles are built by `ensure_architect.py`: the rows of the data table, the objects of both buckets, the entries of the key value store of the edge and the door of the two other services for both functions; a scan of the data table, the user table and starting the worker for the api function; when domains are on, route 53, the certificate manager, the distributions and the custom domains of the backend for the worker, and the list of hosted zones for the api function (it looks a domain up before it starts the action).

- **`lambda:InvokeFunction` on the api function is the key of the maintenance door**, and of being a builder. It is given to the deploy user only.
