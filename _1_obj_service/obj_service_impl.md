# obj service implementation

A service for general purpose objects with versioning, on aws. An object is owned by one user, has a type (a plain reference to a type of `../_3_tag_and_type`), and consists of metadata plus versions; each version stores the object's data at one history point as one json object (what shape the data has is the job of the application layer). Objects can have typed relationships with each other, logged historically in version items and queryable efficiently for HEAD via a dedicated table. All data lives in dynamodb, the api runs in lambda behind api gateway, and login reuses the cognito user pool of `../_0_auth_cognito`. No frontend: clients call the http api endpoint directly with a cognito jwt.

```text
client (jwt in Authorization header)
  └─ https://<api-endpoint>/api/obj*?model=dag|timeline
                  │  (api gateway http api, jwt authorizer)
                  ▼
               lambda ──┬────────────────┬────────────────┬──────────────┐
                        ▼                ▼                ▼              ▼
                  dag tables       timeline tables    rel-head       user table
                  (obj-dag,        (obj-timeline,     (current       (of _0_auth_cognito,
                   obj-version-dag) obj-version-      relationships)  sub -> user_id)
                                    timeline)
```

## Core Concepts

- **object**: a general purpose wrapper `(user_id, obj_id, type_id, alias, is_deleted, create/modify times)` plus its versions. `type_id` is given at creation and can not be changed; it is not validated against the tag/type service (same spirit as asset ids in `../_1a_asset_timeline`: a plain reference the owning service can resolve). `alias` is the object's optional easy to understand name (same rules as the version alias below: free text, no uniqueness enforced), given at creation (`obj_alias`) or later (PATCH the object, `alias`).
- **version**: the object's data at one history point, one dynamodb item holding the data as one Map attribute, plus an optional `alias` (an easy to understand name: free text, given at creation or later by PATCH, no uniqueness enforced — naming schemes are the application layer's job), the version's parents (`parent_list`) and its relationship lists (`rel_host_list` / `rel_guest_list`, separate attributes next to the data). Version items and object metadata live in separate tables.
- **in-place updates**: immutability is NOT enforced by this service. A version's data, alias and parent_list can be edited in place (PATCH the version — no new version appears), and relationship writes can skip the automatic versioning per side (below). Whether and when a change deserves a new version is the application layer's decision.
- **history model**: how the versions of one object relate to each other. Two models exist, and every `/api/obj*` request selects one through the mandatory query parameter `?model=dag|timeline` (ONE merged api set, not two). Objects of different models are stored in different table pairs; an object lives in exactly one model, chosen at creation.
  - **obj-version-dag** (`model=dag`): versions form a directed acyclic graph. Parents are described by the version's `parent_list` (format below); the first version is a root (empty list). HEAD is stored in the metadata (`head_version_id`): creating a version moves HEAD to it, and HEAD can be moved freely (PATCH the object). Version ids are random ids.
  - **obj-version-timeline** (`model=timeline`): each version is identified by a unix ms time stamp, which gives a linear history along the timeline. HEAD is always the latest version (nothing stored, not movable). In api paths the version id is the time stamp as a plain integer; two versions can not share one time stamp.
- **parent_list**: every version of BOTH models describes its parents as a list of entries `{parent_id, parent_type, change_log, user_id}`. `parent_type` comes from a standard list: `base` (edited from), `merge` (merged in), `reference` (loose link). `user_id` is normally the owner but is recorded per entry for future extensibility. A version is ALWAYS allowed to have no parents: an empty parent_list is accepted both at creation and by PATCH (so both models allow multiple parentless versions; in the dag graph these are multiple roots). dag: any number of entries; the default for a new version is one `base` entry pointing at HEAD, an explicit empty list makes a new root. timeline: at most ONE entry, semantically the previous version on the timeline; by default it is built automatically on create (pointing at the time-wise previous version), an explicit parent_list in the create body overrides that (empty = no parent), and PATCH can rewrite or clear it. The timeline parent_list is a semantic record: it is not rewritten when versions are later moved or deleted — except when a delete asks for it with `?is_parent_relinked=true`: then every version whose parent points at the deleted version gets the deleted version's parent instead (or no parent, when the deleted version had none), in the same transaction as the delete. This keeps application-layer backup chains connected across deletes (e.g. `_app_prompt`).
- **history manipulation**: history can be edited with only necessary limitations. dag: parent lists can be rewritten as long as the graph stays acyclic; deleting a version removes every entry pointing at it from the parent_list of every child, in the SAME transaction as the delete; the HEAD version can not be deleted (move HEAD first). timeline: a version can be moved to another (free) time point, one transaction of put + delete. Both: the only remaining version can not be deleted, and a version pinned as the guest version of a relationship can not be deleted or moved. Further limits belong to the application layer.
- **deleted status**: recorded in the metadata (`is_deleted`), never as a special version (no s3-style delete marker). A deleted object refuses version and relationship writes until restored; reads still work, and the default object listing hides it. Permanent removal deletes the metadata and every version in ONE atomic `TransactWriteItems` call (at most 100 actions: an object with more versions must have versions deleted first); it is refused while the object still has current relationships (as host or guest).
- **modify time**: every version write joins an update of the metadata's `modify_at` into its transaction, so the metadata always tells when the object was last touched.
- **user separation**: each user's objects are completely separated. The metadata tables are partitioned by `user_id`, and every access resolves the object through the caller's own metadata partition first; version and rel items carry the owner's `user_id`; relationships never cross users.

Time points are unix millisecond numbers, each with a companion timezone attribute in signed **minutes** (e.g. +09:00 -> 540), per `time-format.md`. Write apis accept an optional `time_zone` (defaults to 0).

## Relationships Between Objects

A relationship is `(host obj+version, type_id, guest obj+version, params)`: the host points at the guest. `type_id` is a plain reference to `../_3_tag_and_type`; `params` is a json object owned by the application layer. Relationships work across history models (e.g. a dag object hosting a timeline guest) but never across users.

- **guest version**: `guest_version_id` is either the special value `HEAD` (floating: always means the guest's current HEAD) or an explicit version id (pinned: that guest version can not be deleted or moved while the relationship exists).
- **historical logging**: every version item carries `rel_host_list` (entries `{rel_id, type_id, guest_model, guest_obj_id, guest_version_id, params, user_id, create/modify times}`) and `rel_guest_list` (entries `{rel_id, type_id, host_model, host_obj_id, params, user_id, create/modify times}`), as attributes separate from `data`. So which relationships an object had at any history point is readable from that version.
- **automatic versioning**: by default, creating / updating / deleting a relationship automatically creates a NEW version of BOTH the host and the guest in one transaction: each new version copies its HEAD's data and carries the updated rel lists. dag: the new version is a `base` child of HEAD and HEAD moves to it; timeline: the new version is placed at `max(now, latest + 1)`. The optional `change_log` of the rel apis lands in the new versions' parent entries.
- **per-side version choice**: every rel api accepts `is_host_version_new` and `is_guest_version_new` (default true), independently. With false, that side's automatic version is skipped and the rel lists of its current HEAD version are overwritten IN PLACE (no new version, no change_log record) — the application layer chooses per operation and per side whether the change is worth a version. The rel-head table is synced in the same transaction either way. The returned `host_version_id` / `guest_version_id_new` name the version now carrying the lists (the new one, or the unchanged HEAD).
- **rel-head table**: `{prefix}--rel-head` explicitly records the CURRENT relationships: it always mirrors the `rel_host_list` of every object's HEAD version. Efficient queries in both directions: hosts partition (all rels hosted by an object) and a guest gsi (all rels pointing at an object). Every operation that changes which version is HEAD or its rel_host_list syncs the table IN THE SAME TRANSACTION: rel create/update/delete, dag HEAD moves, timeline creates after the latest, timeline moves, and timeline deletes of the latest version. So moving a dag HEAD to an old version without relationships makes the rel-head rows disappear, and moving it back restores them.
- inherited lists: a new dag version inherits the rel lists of its first `base` parent (empty without one); a new timeline version inherits from the time-wise previous version. So plain version creation keeps the relationship state of the line it continues.

## AWS Resource Instances

All names start with `{prefix}--`, where `{prefix}` = `name_prefix` from `./config.yaml` (authentic value in `./config.0.yaml`) and `--` is the prefix separator of `/doc/aws_oa.md#sub-project-namespace`.

| resource | name | purpose |
|---|---|---|
| dynamodb table | `{prefix}--obj-dag` | object metadata, dag model |
| dynamodb table | `{prefix}--obj-version-dag` | version items, dag model |
| dynamodb table | `{prefix}--obj-timeline` | object metadata, timeline model |
| dynamodb table | `{prefix}--obj-version-timeline` | version items, timeline model |
| dynamodb table | `{prefix}--rel-head` | current relationships (host or guest is HEAD) |
| iam role | `{prefix}--api-role` | lambda execution role |
| lambda | `{prefix}--api` | all api logic |
| api gateway (http api) | `{prefix}--api` | jwt authorizer + route `/api/*` -> lambda |
| dynamodb table | (own prefix of `_0_auth_cognito`)`-user` | user id mapping, owned by `_0_auth_cognito`; name read from its `config_gen.yaml` |

### object metadata tables `{prefix}--obj-dag` / `{prefix}--obj-timeline`

```text
PK  user_id
SK  obj_id                random 0-9a-z id
attributes:
  type_id                 type of the object (plain reference to _3_tag_and_type)
  alias                   optional easy to understand name of the object ('' = unnamed)
  is_deleted              bool
  head_version_id         dag table only: the HEAD version
  create_at / create_at_timezone      unix ms / signed minutes
  modify_at / modify_at_timezone
```

One partition per user; the object listing is one partition query, deleted-status filtering happens in lambda.

### version table `{prefix}--obj-version-dag`

```text
PK  obj_id
SK  version_id            random 0-9a-z id
attributes:
  alias                   optional easy to understand name ('' = unnamed)
  user_id                 owner of the object
  parent_list             list of {parent_id, parent_type, change_log, user_id}; empty = root
  data                    map, the object's data at this version
  rel_host_list           relationships hosted by the object, at this version
  rel_guest_list          relationships pointing at the object, at this version
  create_at / create_at_timezone
```

All versions of one object are one partition; graph checks (parent existence, acyclicity, children of a deleted version) walk the loaded partition in code, since the version count of one object is small. No gsi is needed.

### version table `{prefix}--obj-version-timeline`

```text
PK  obj_id
SK  time_stamp            unix ms, NUMBER sort key: the version identity
attributes:
  time_stamp_timezone
  alias                   optional easy to understand name ('' = unnamed)
  user_id                 owner of the object
  parent_list             at most one entry, the previous version on the timeline
  data                    map, the object's data at this version
  rel_host_list / rel_guest_list      as in the dag version table
  create_at / create_at_timezone     when the version item was written
```

The time stamp being the sort key makes time range queries and 'HEAD = latest' plain sort key conditions.

### relationship table `{prefix}--rel-head`

```text
PK  host_obj_id
SK  rel_id                random 0-9a-z id
attributes:
  host_model              dag / timeline
  type_id                 type of the relationship (plain reference to _3_tag_and_type)
  guest_model / guest_obj_id
  guest_version_id        'HEAD' (floating) or a pinned version id (as string)
  params                  map, owned by the application layer
  user_id                 owner of both objects
  create_at / modify_at (+ timezones)
gsi gsi_guest_obj_id (KEYS_ONLY):
  PK  guest_obj_id
  SK  rel_id
```

Rows mirror the rel_host_list of every object's HEAD version. Host-side query = one partition query; guest-side (reverse) query = gsi keys then per-key GetItem (the gsi is KEYS_ONLY per the project's gsi preference; rel counts are small).

## Access Control

Same two roles as the asset service, from cognito groups in the jwt: no access group -> rejected; with it -> guest (all GET apis); plus the admin group -> writes too. Group names are in local config. `user_id` is resolved from jwt `sub` via the user table of `_0_auth_cognito`. All data is scoped to the caller's `user_id`: every api first resolves the object (for rel apis: both objects) through the metadata table keyed by (user_id, obj_id).

## API

All responses use `{code, data, message}`; code 0 = success, code < 0 = failure. Every `/api/obj*` request carries the query parameter `model` (`dag` / `timeline`), written as `?m` below. Time stamps are unix ms integers; `time_zone` parameters are signed minutes and optional (default 0).

| method + path | role | effect |
|---|---|---|
| GET `/api/me` | guest | user_id, username, email, role |
| GET `/api/obj?m&is_deleted_included=` | guest | list own objects of the model; deleted ones only with `is_deleted_included=true` |
| POST `/api/obj?m` | admin | create object + first version in one transaction: `{type_id, data, obj_alias?, alias?, time_zone?}` (`obj_alias` = alias of the object, `alias` = alias of the first version), timeline also `time_stamp?` (default: creation time) |
| GET `/api/obj/{obj_id}?m` | guest | object metadata |
| PATCH `/api/obj/{obj_id}?m` | admin | `{alias?}` rename the object; `{is_deleted?}` mark deleted / restore; `{head_version_id?}` move HEAD (dag only, syncs rel-head) |
| DELETE `/api/obj/{obj_id}?m` | admin | record deleted status in metadata (restorable) |
| DELETE `/api/obj/{obj_id}?m&permanent=true` | admin | permanent removal: metadata + all versions in one transaction; refused while current relationships exist |
| GET `/api/obj/{obj_id}/head?m` | guest | HEAD version, all attributes (dag: from metadata; timeline: latest) |
| GET `/api/obj/{obj_id}/version?m` | guest | versions without data / rel lists (aliases included). dag: the whole graph; timeline: `?time_start=&time_end=` inclusive range |
| POST `/api/obj/{obj_id}/version?m` | admin | dag: `{data, alias?, parent_list?, change_log?, time_zone?}` (default parent: one `base` entry at HEAD carrying `change_log`; `[]` = a new root), HEAD moves to it; timeline: `{data, alias?, time_stamp?, parent_list?, change_log?, time_zone?}`, occupied time stamp refused, parent entry built automatically unless `parent_list` given (at most one entry, `[]` = no parent) |
| GET `/api/obj/{obj_id}/version/{version_id}?m` | guest | one version, all attributes |
| PATCH `/api/obj/{obj_id}/version/{version_id}?m` | admin | in-place edit, no new version. dag: `{data?, alias?, parent_list?}` (graph must stay acyclic; `[]` allowed); timeline: `{data?, alias?, parent_list?, time_stamp?}` (parent_list at most one entry, `[]` allowed; move = put + delete in one transaction keeping the parent_list as-is, pinned version refused) |
| DELETE `/api/obj/{obj_id}/version/{version_id}?m&time_zone=&is_parent_relinked=` | admin | delete the version; refused for the only remaining version, a pinned guest version, and (dag) the HEAD version; dag children lose their parent entries in the same transaction; timeline with `is_parent_relinked=true` relinks children to the deleted version's parent (or to no parent) in the same transaction |
| POST `/api/obj/{obj_id}/rel?m` | admin | create relationship, this object = host: `{type_id, guest_model, guest_obj_id, guest_version_id?='HEAD', params?, change_log?, time_zone?, is_host_version_new?=true, is_guest_version_new?=true}`; versions both objects (per side: automatic new version or in-place HEAD update) + writes the rel-head row in one transaction |
| GET `/api/obj/{obj_id}/rel-host?m&type_id=` | guest | current relationships hosted by the object (rel-head partition; optional type filter) |
| GET `/api/obj/{obj_id}/rel-guest?m&type_id=` | guest | current relationships pointing at the object (reverse query via the guest gsi) |
| PATCH `/api/obj/{obj_id}/rel/{rel_id}?m` | admin | update `{params?, guest_version_id?, change_log?, time_zone?, is_host_version_new?, is_guest_version_new?}`; versions both objects (per side, as above) + row in one transaction |
| DELETE `/api/obj/{obj_id}/rel/{rel_id}?m&change_log=&time_zone=&is_host_version_new=&is_guest_version_new=` | admin | delete the relationship; versions both objects (per side, as above) + removes the row in one transaction |

## Scripts

```text
_1_obj_service/
  config_gen.py         sub-project binding of shared config utilities +
                        resource names + cognito generated-config reader
  ensure_architect.py   ensure 5 tables -> lambda role -> lambda -> http api;
                        --delete all (--assume-prefix) for removal
  test.py               see below
  backend/              lambda source, zipped by the ensure script together
                        with the shared /aws_utils/id_util.py (id issuing)
    lambda_function.py  auth, routing, model descriptors, the shared obj apis
    history_dag.py      everything specific to the dag model
    history_timeline.py everything specific to the timeline model
    relationship.py     relationships: rel apis, rel-head sync, pin checks
    service_shared.py   response/error shape, parsing, transaction helpers
```

Generic ensure/delete logic (tables, role, lambda, http api, delete confirmation) lives in `/aws_utils/`; refer to `/doc/aws_oa_impl.md#shared-utilities-aws_utils`. This sub-project only defines its table schemas, role policy and lambda env.

The two history model modules expose the same function set (version apis, HEAD resolution, first-version build, version key listing, rel-triggered version build), so `lambda_function.py` dispatches through a model descriptor holding one model's table pair plus its module; `relationship.py` receives descriptors for both sides of a relationship, which is what makes cross-model relationships plain. If the models diverge further in the future, more functions move behind the descriptor instead of growing branches in the shared code.

Deploy order for a fresh account: `_0_auth_cognito` (ensure_cognito.py, ensure_user_table.py) -> `ensure_architect.py` here.

### test.py

```text
backend (default)
  -> shorthand for all five flow items below. every flow selection creates
     a TEMP stack from zero under prefix {prefix}-temp-{timestamp}
     (5 tables, roles, lambda; suspended if same-name resources exist),
     runs the selected flows through the temp lambda with claims of a real
     admin cognito user (fabricated authorizer event, fake type ids), and
     removes every temp resource (attempted even when a check failed)

model      the mandatory ?model= query parameter is required and checked
dag        object CRUD, aliases of the object and of versions (creation /
           listing / in-place edit), version chain / branch / merge,
           parent_list format + edit with cycle prohibition, empty parent
           list (second root, set parents to null), HEAD moves, version
           delete updating both children's parent lists in one transaction,
           soft delete blocking writes until restore, only-version delete
           refusal, permanent removal
timeline   versions along the timeline, automatic and explicit parent
           entries (empty = no parent, set to null), aliases, implicit
           HEAD, duplicate time stamp refusal, range query, time point
           move, delete with parent relink (chain stays connected), and
           permanent removal
rel        dag host + timeline guest: create with floating HEAD guest,
           auto-versions of both sides, historical rel lists in old
           versions, host/guest queries, self-rel and unknown-model
           refusals, params update, per-side in-place variant
           (is_..._version_new false: create / update / delete without new
           versions, mixed choice), pinned guest version with delete/move
           refusals, rel-head sync on dag HEAD moves, rel delete,
           permanent removal refusal while rels exist
rollback   with the lambda switched to a second role whose policy denies
           DeleteItem on the version tables, a permanent removal must fail
           AND leave the metadata and all versions intact (one transaction)

api
  -> the DEPLOYED http api rejects requests without a jwt
     (needs ensure_architect.py to have been run)

--clean [--assume-prefix xxx]
  -> locate residue of failed runs by the {prefix}-temp- name marker
     (lambda / roles / tables) and remove it

run all backend flows:   python test.py
run one flow alone:      python test.py rel
```

The two lambda execution roles of the backend item keep STABLE names (`{prefix}-temp-api-role`, `{prefix}-temp-api-denied-role`, the `-temp-` marker keeps them visible to `--clean`) and are reused across runs, because a freshly created role can stay un-assumable by lambda for several minutes in this aws account; only their inline policies are rewritten each run to point at the current timestamped tables (see `/doc/aws_oa_impl.md#iam-propagation`). The temp prefix timestamp writes the timezone sign as `p`/`m` (e.g. `20260830_04571488p09`), because aws resource names do not allow `+`.

## AWS Permission Settings (for the deploying iam user)

Inline policy for `ensure_architect.py` and `test.py`. Replace `<prefix>` (the `name_prefix` in `./config.0.yaml`) and `<account-id>` (the 12-digit aws account id). The dynamodb arn uses `<prefix>-*`, which covers the 5 deployed tables (`<prefix>--*`) and the `-temp-` tables of `test.py`; account-level permissions shared by the test scripts of all sub-projects (cognito-idp:ListUsers etc.) are listed once in `/doc/aws_oa_impl.md#test-script-permissions`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DynamoDb",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable", "dynamodb:CreateTable",
        "dynamodb:UpdateTable", "dynamodb:DeleteTable"
      ],
      "Resource": "arn:aws:dynamodb:*:<account-id>:table/<prefix>-*"
    },
    {
      "Sid": "LambdaAndRole",
      "Effect": "Allow",
      "Action": [
        "lambda:GetFunction", "lambda:CreateFunction", "lambda:DeleteFunction",
        "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration",
        "lambda:AddPermission", "lambda:InvokeFunction",
        "iam:GetRole", "iam:CreateRole", "iam:DeleteRole",
        "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:PassRole"
      ],
      "Resource": [
        "arn:aws:lambda:*:<account-id>:function:<prefix>--api",
        "arn:aws:lambda:*:<account-id>:function:<prefix>-temp-*",
        "arn:aws:iam::<account-id>:role/<prefix>--api-role",
        "arn:aws:iam::<account-id>:role/<prefix>-temp-*"
      ]
    },
    {
      "Sid": "ApiGateway",
      "Effect": "Allow",
      "Action": [
        "apigateway:GET", "apigateway:POST", "apigateway:PATCH",
        "apigateway:PUT", "apigateway:DELETE"
      ],
      "Resource": "arn:aws:apigateway:*::/*"
    }
  ]
}
```

notes:

- `iam:PassRole` lets the deployer attach the role to the lambda (both the deployed one and temp ones from test.py); the role switch of the rollback check also passes a role.
- api gateway v2 has no fine-grained action names; access is controlled by http verb on the `apigateway:*` arn space. `apigateway:DELETE` is what `ensure_architect.py --delete all` needs to remove the http api: without it every other resource is still removed and the delete run fails only on the api.
- the lambda uses `dynamodb:TransactWriteItems` internally; it needs no extra iam action, transactions are authorized through the per-item actions (PutItem/UpdateItem/DeleteItem) already in the lambda role. The gsi of the rel-head table needs `dynamodb:Query` on `table/...--rel-head/index/*` (included in the deployed role policy).
- permissions of `_0_auth_cognito` (cognito + user table) are documented in `../_0_auth_cognito/auth_cognito_impl.md`.
