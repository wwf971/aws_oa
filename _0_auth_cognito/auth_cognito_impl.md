# Auth Backend (`_0_auth_cognito`): Implementation

The AWS side of signing in and of accounts, for every service of this repository and for the doc pages of react-doc. What it must do is written in `auth_cognito_req.md`, and the part a browser page talks to is fixed by the auth contract of react-doc (`@react-doc/package/aws-utils/doc/auth-contract.md`), which is the source of truth: this backend is written to answer it.

It is three things that work together:

```text
a person (browser page, desktop client)                       a service of ours (lambda behind api gateway)
   │ user name + password (+ MFA code)                           ▲ Authorization: Bearer {access token}
   ▼                                                             │
Cognito user pool  ── tokens ───────────────────────────────────┘
   who a person is: password, MFA, email, groups                 │ token subject -> user_id, is the account active,
                                                                 │ did its session pass the MFA it must use?
   ▲ admin calls                                                 ▼
   │                                                          user table (DynamoDB)
account service (API Gateway + Lambda)  ── reads / writes ──►    who a user is for us: user_id, profile, identities
   an account admin issues, changes, revokes accounts
   a person without an account asks for one  ──► request table (DynamoDB)
```

- **The user pool** is the only place a password is checked. It answers a sign-in with tokens; the access token carries the user's groups.
- **The user table** gives every person a **user id** of our own, independent of Cognito. Every service keys its data by the user id and reads here whether the account is active, and whether it must use MFA.
- **The account service** is the one backend that changes accounts. It is what an **account admin** uses instead of the AWS console.

## Who Is Who

```text
AWS root user              owns the AWS account. never used by anything here
deploy user (IAM)          the credentials in /config/config.0.yaml. runs the ensure and test scripts:
                           creates the pool, the tables, the function, the api. it cannot manage single
                           accounts beyond what the ensure script does (see the policy at the end)
account service role (IAM) what the account service lambda runs as: admin calls on ONE user pool, rows of
                           the user table and of the request table, its own log. nothing else
account admin (a person)   a user of the pool in the group account-admin, WITH MFA turned on. holds no AWS
                           credentials: all it can do is what the account service does for it
user (a person)            a user of the pool. what it may use is said by its groups
                           (doc-storage: the storage service, asset-service: the asset service, ...)
```

The first account admin is a user named in the config (`cognito.user_pool.users`) with `account-admin` among its groups: the ensure script puts it there. From then on accounts are made through the account service.

## Files

| file | what |
|---|---|
| `config.yaml`, `config.0.yaml` | example / authentic config of the sub-project (layered, see `/doc/aws_oa.md#layered-config`): the pool, its clients, groups and first users under `cognito.user_pool`, the account service under `account_service` |
| `config_gen.yaml` | written by the scripts: the ids AWS gave (pool, clients, api) and the block a doc page needs (`auth_provider`). Other sub-projects read the pool id, client ids and the user table name from here |
| `ensure_architect.py` | ensures everything in order (pool, user table, account service); `--delete all` removes it |
| `ensure_cognito.py`, `ensure_user_table.py`, `ensure_account_service.py` | the three stages, each runnable alone |
| `backend/` | the code of the account service lambda; start at `backend/lambda_function.py` |
| `test.py` | tests, on temporary resources only |
| `check_deploy.py` | check of the deployed service over https, as a page uses it |
| `test_user.py` | a throwaway account of the deployed pool (create / list / remove), for trying a doc page by hand or from a browser test |
| `/aws_utils/user_identity_util.py` | the rows of the user table and how a token becomes a user; shared with every service, zipped into their lambdas |

## User Pool

One user pool holds every identity. What the ensure script sets, from `cognito.user_pool` of the config:

| setting | value | why |
|---|---|---|
| who creates accounts | an administrator only (`self_signup_enabled: false`) | nobody can make an account for themselves; a person asks for one ([requests](#requests-for-an-account)) |
| MFA (`mfa`) | `optional`, authenticator apps (TOTP) on | a user who turned MFA on is asked for the code at **every** sign-in. So "has MFA on" means "every session of this user passed MFA", which is what the account service asks of an admin. A pool cannot ask MFA of one group only |
| sign-in name | the user name, a free text | no alias attributes: a person signs in by user name. An account issued by the account service gets its email as user name unless the admin names another |
| email | verified automatically, sent by Cognito's default sender | invitations (temporary password) and password reset codes are emails of Cognito. The default sender allows about 50 emails a day |
| password policy | `password_policy` | |
| groups (`groups`) | plain names, or `{name, description}` | a group is a grant, read by services from the token. `account-admin` and `doc-storage` are the ones this backend itself gives meaning to |

**App clients** (`app_clients`). A client is what a program signs in with; none has a secret.

| client | used by | settings |
|---|---|---|
| `web` | the hosted UI (oauth code flow, redirect to a callback url), and programs signing in with user name + password | `callback_urls`, `oauth`; password, SRP and refresh sign-in |
| `doc` | a doc page signing people in with its own form, against the public json api of Cognito (no redirect, works from any origin) | no oauth; password, SRP and refresh sign-in; token revocation on (signing out ends the refresh token); user existence errors hidden (a wrong user name is answered like a wrong password); access and id token 60 minutes, refresh token 30 days |

The optional client keys (`is_token_revocation_enabled`, `is_user_existence_error_hidden`, `token_validity`) are only managed for a client that names them: a client configured without them keeps what it has on AWS. A client the config does not name at all is never touched.

### Domain (aws-managed)

The aws-managed domain hosts the login/logout/token pages of the hosted UI at `https://<prefix>.auth.<region>.amazoncognito.com`. Configured under `cognito.user_pool.domain` with `type: aws-managed` and `prefix`. The `doc` client does not need it.

- **The prefix is globally unique per region, shared across ALL aws accounts.** A short or common prefix (like `test-cognito`, `demo`, `myapp`) is very likely already taken by someone else, and creation fails with `InvalidParameterException: Domain already associated with another user pool`. "Another user pool" there means a pool in someone else's account. Use a prefix with a personal suffix, e.g. `test-auth-wwf971`.
- Only lowercase letters, numbers, hyphens. No underscore, no leading/trailing hyphen. The words `aws`, `amazon`, `cognito` can be rejected as reserved.
- The prefix of an existing domain cannot be renamed in place: `ensure_cognito.py` deletes the old domain and creates a new one when the configured prefix differs.
- Right after creation the domain may take up to a minute to become resolvable.

### First sign-in of an issued account

An issued account starts with a temporary password (pool status `FORCE_CHANGE_PASSWORD`), which the first sign-in replaces.

```text
through a doc page (client doc)                       through the hosted UI (client web)
  -> sign-in dialog: user name, temporary password      -> open the login url of config_gen.yaml (cognito.login_urls)
  -> Cognito answers NEW_PASSWORD_REQUIRED               -> sign in with user name and temporary password
  -> the dialog asks for a new password                  -> the "change password" page of Cognito
  -> tokens                                              -> redirect to the callback url with ?code=...
```

The `redirect_uri` of a hosted UI login url must exactly match one of the callback urls of the client, otherwise Cognito shows a redirect_mismatch error.

## User Table

Cognito identifies a user by `sub`, but our system does not couple its own user identity to one auth service. A DynamoDB table is the source of truth of who a user is: each user has a random `user_id`, and rows of the table map it to identities in auth services (Cognito now; another identity provider later maps to the same `user_id`, so linking it moves no data).

Table `{name_prefix}-user` (this name is older than the `--` separator rule and is kept). PK `user_id`, SK `auth_id`, and `gsi_auth_id` (PK `auth_id`, KEYS_ONLY).

```text
user_id                  auth_id          what
{id}                     cognito#{sub}    one identity of the user in an auth service:
                                          auth_system_type, user_id_from_auth, username, email
{id}                     profile          the user itself: name, email, username,
                                          status active | disabled, origin, created_at, updated_at,
                                          mfa_required, mfa_required_time, mfa_enabled_time
{id}                     script           marker of the users the ensure script made before profile rows existed
auth-lock#cognito#{sub}  auth-lock        which user_id an identity belongs to (user_id_value)
```

- **identity -> user**: the lock row is read (consistent); the gsi is the fallback for a user from before lock rows. Lambdas deployed before the shared module query `gsi_auth_id` with `cognito#{sub}`; that keeps working, since neither the key schema nor the identity rows changed.
- **user -> identities**: a query of the table with PK = `user_id`.
- **The lock row** is what stops two first requests of one person from making two users: it is written with a condition, in one transaction with the identity and the profile row. A gsi alone cannot do that, since it is eventually consistent.
- **`status`** of the profile is what every service reads to refuse an account: `disabled` is set by the account service when an admin disables it. A service keeps the user id of an identity for a few minutes, never the profile: the profile row is read for every request (one consistent read), so a disabled person is refused at its next request, although an access token already issued is good for an hour.
- **The MFA fields** say whether an account must use MFA ([An account that must use MFA](#an-account-that-must-use-mfa)): `mfa_required` (bool), `mfa_required_time` (unix ms, since when) and `mfa_enabled_time` (unix ms, since when its authenticator app is on; absent while it is off). A row without them, as every row from before, is an account that need not use MFA. Only the account service writes them.
- **`origin`** says how the table came to know the user: `script` (the ensure script), `admin` (issued by an account admin), `auto` (first request of an account made elsewhere, e.g. in the AWS console), `legacy` (a user from before profile rows, which got its profile later).

All of this is implemented once, in `/aws_utils/user_identity_util.py`: `user_ensure` (the user of an identity, made when unknown), `user_resolve` (the user of a request, from the token claims) and `mfa_refusal_get` (the MFA rule, from the profile and the claims). The ensure script, the account service and the other services all go through it.

```text
ensure_user_table.py
  -> ensure the table (create with gsi_auth_id if missing)
  -> for each user of the config:
       -> AdminGetUser -> sub
       -> user_ensure: known identity -> its user_id (profile and lock row added if it lacks them)
                       unknown        -> new user_id, identity + profile + lock row
  -> save the table name and {username: user_id} to config_gen.yaml (user_table)
```

## Account Service

An HTTP API (API Gateway) in front of one Lambda function. Its routes, arguments and answers are the ones of the auth contract and are not repeated here; this section says how they are answered.

```text
{name_prefix}--account-api        http api          CORS: any origin, GET / POST / OPTIONS, headers authorization, content-type
   GET  /status                   no token
   POST /register/request         no token, rate limit of its own (throttle.register_request)
   GET  /me, POST /me/{proxy+}    jwt authorizer
   GET|POST /admin/{proxy+}       jwt authorizer
{name_prefix}--account-api        lambda            python, backend/
{name_prefix}--account-api-role   its role          see "Who is who"
{name_prefix}--account-request    dynamodb table    requests for an account
```

The jwt authorizer accepts an **access token** issued by the pool to one of the clients of `account_service.cognito.app_client_accepted_list`. API Gateway answers a missing or bad token itself (http 401), before the lambda runs.

### Who may call what

```text
a request reaches the lambda (backend/lambda_function.py request_answer)
  -> /status, /register/request                 answered, no token looked at
  -> /me...
       -> caller: token subject -> user_id (user table), its profile read for this request
            -> unknown to the table: the pool is asked; a live pool user is added (origin auto),
               a user the pool no longer has is refused                          -8 accountDisabled
            -> profile status disabled                                           -8 accountDisabled
       -> GET /me: answered, with mfaAccess (what the rule below makes of the session)
       -> any other route: the MFA rule, for an account that must use MFA:
            -> no authenticator app on (profile row)                             -8 mfaSetupRequired
            -> the session signed in before the requirement or before the app    -7 mfaSignInRequired
  -> /admin/...
       -> the token does not carry the admin group                               -8 adminRequired
          (decided from the token alone: nothing is read or written for such a caller)
       -> caller, as above, and the MFA rule
       -> admin check against the pool (AdminGetUser, groups of the user):
            -> not enabled, or no longer in the admin group                      -8 adminRequired
            -> no authenticator app turned on                                    -8 mfaRequired
       -> the route
```

- **The admin check asks the pool, not only the token**, because a token is up to an hour old: an admin whose group was taken away, or whose MFA was reset, stops being an admin at once. A passed check is trusted for 60 seconds per caller in one execution environment; a failed check is never remembered, so turning MFA on works at the next request. When the service itself changes what the check reads of a user (groups, disable, delete, MFA reset), it forgets the passed check of that user.
- **An id token is refused** (`-7`): the authorizer would accept it, since it is issued to the same client, but only the access token carries the user name and is what the contract asks for.
- **An admin cannot lock itself out**: disabling itself, deleting itself, or an update that takes the admin group from itself is refused with `-8`, `data.reason: selfLockout`. Resetting its own MFA is allowed (a lost device): it is then no admin until it turns MFA on again.

### A user, from two sources

What the service answers as `user` is put together from the user table (user id, name, status, whether MFA is required, identities, time created) and the pool (user name, email, groups, MFA, `cognitoStatus`).

- `status` is `disabled` when the profile says so **or** the pool has the user disabled.
- `isAdmin` says the user is in the admin group; whether it can use the admin routes also needs `isMfaEnabled`.
- `isMfaRequired` and `timeMfaRequired` (project time text, `""` when not required) are of the profile row; `isMfaEnabled` is the pool's, read for the answer. `GET /me` alone adds `mfaAccess`: `ok`, `setupRequired` or `signInRequired` for the session that asked.
- **Reading a user keeps its profile row in step with the pool.** Whenever the service reads a user in the pool (`GET /me`, `user/list`, every admin route naming the user), it compares the pool's MFA (`UserMFASettingList` has `SOFTWARE_TOKEN_MFA`) with `mfa_enabled_time`: the app seen on while the row has no time records now; the app seen off removes the time. The row is written only when they differ. This is how the other services, which never ask the pool, know the app.
- `name` is kept in the profile and copied to the pool attribute `name`, so the id token carries it.
- `timeCreated` (and `timeCreated` of a request) is project time text in the zone `+00`, e.g. `20261114_07443316+00`.
- `GET /admin/user/list` joins every user of the pool with the table. A pool user the table does not know yet is added, so it has a user id to be managed by. A user of the table without an identity in this pool is listed too, with `cognitoStatus` `""`.
- `GET /admin/group/list` marks the admin group (`isAdminGroup`) and the groups of `group_default_list` (`isDefault`).

### Issuing, disabling, deleting

```text
create (also: approving a request)
  -> every named group exists in the pool (else -1); none named: group_default_list
  -> AdminCreateUser: user name (default: the email), email marked verified
       -> Cognito emails the invitation: user name + temporary password
  -> the groups
  -> user table: identity, profile (origin admin), lock row

disable                                        enable
  -> profile status disabled  (services         -> AdminEnableUser
     refuse its next request)                   -> profile status active
  -> AdminDisableUser         (no sign-in)      the sessions from before stay ended
  -> AdminUserGlobalSignOut   (every refresh
     token ended)

delete
  -> AdminUserGlobalSignOut, AdminDeleteUser
  -> every row of the user in the user table, and the lock rows of its identities, in one transaction
  the data other services hold under the user id stays

password reset   first sign-in pending -> AdminCreateUser RESEND: a new invitation
                 else                  -> AdminResetUserPassword: the password stops working, a code is emailed
session revoke   AdminUserGlobalSignOut
MFA reset        AdminSetUserMFAPreference: the authenticator app is no longer asked for
                 -> mfa_enabled_time removed: a required account stays required, refused until an app is on again
MFA require      true:  profile mfa_required, mfa_required_time = now -> AdminUserGlobalSignOut
                 false: mfa_required false, mfa_required_time removed; no session is ended
```

- **A password never passes through the service.** A person gives it to Cognito directly; the temporary password of an invitation and a reset code are made and emailed by Cognito.
- **`is_email_sent: false`** (config) is for a stack that must not send email, such as the temporary one of the test: accounts are created without a message, and a password reset is refused (`-1`).
- **What a deleted account can still do.** An access token issued before the deletion is accepted by API Gateway until it expires (up to an hour). The account service refuses such a token and does not bring the user back. Another service that resolves it through `user_resolve` finds no user and makes a new, empty one for that token. To revoke a person at once, disable the account first and delete it later.

### An account that must use MFA

The pool asks MFA of nobody (`OPTIONAL`). An admin may require it of one account (`POST /admin/user/mfa/require`); the requirement is ours, kept in the profile row, and every service of ours (this one, `_5_doc_storage`, the share service of `_1_asset_service`) enforces it through the same function of the shared module, right after the disabled check:

```text
mfa_refusal_get(profile, claims)                       user_identity_util.py, pure
  -> not mfa_required                                  None: served
  -> no mfa_enabled_time (no app on)                   -8  mfaSetupRequired
  -> auth_time of the token (s) * 1000 < mfa_required_time,
     or < mfa_enabled_time                             -7  mfaSignInRequired
  -> else                                              None: served
```

- **Why that is "passed MFA".** With the app on, the pool asks the code at every sign-in, so a session that signed in after the app was turned on and after the requirement passed it. `auth_time` is the time of the sign-in that began the session, and a refresh keeps it. It is whole seconds: a sign-in within the second of the requirement counts as before it, and must sign in once more. A token without `auth_time` counts as before.
- **A session of before is refused at its very next request**, at every service, since the profile row is read for every request. Requiring also ends every refresh token of the account (as `session/revoke`), after the row is written. Requiring an account already required records the time anew, so every session of it ends again.
- **The time the app was turned on is the time this service first saw it on** ([a user, from two sources](#a-user-from-two-sources)), not the time Cognito turned it on, which the pool does not tell. The session that turned the app on began before, so its `GET /me` answers `signInRequired`: the page signs in again, with the code. (A session begun with the code before this service saw the app is refused the same way, and signs in once more.) An account that turns its app off through Cognito's own api, past the page, is caught at the next read of it here; turning it off needs a session that passed MFA.
- **`GET /me` is answered to a refused session**, with `mfaAccess`, since turning the app on is what is left to such an account; every other route under `/me` and `/admin` applies the rule. On `/admin` the rule comes after the token check of the group and before the admin check against the pool, so an admin that must use MFA and has no app is answered `mfaSetupRequired`, one that need not use MFA `mfaRequired` as before.
- **An admin may require MFA of itself**: there is no self-lockout check, its sessions end, and it signs in again with its code (an admin has its app on anyway). `isRequired: false` lifts the requirement and ends nothing. `mfa/reset` of a required account keeps it required and removes `mfa_enabled_time` at once.
- **Nothing new in the role of the lambda**: `AdminGetUser`, `AdminUserGlobalSignOut` and `UpdateItem` on the user table were there already.

### Requests for an account

`POST /register/request` is the one write without a token. Table `{name_prefix}--account-request`, PK `row_type`, SK `row_key`:

```text
row_type  row_key        what
request   {request_id}   one open request: email, name, note, time_created (+ _timezone), expire_at
email     {email}        which request an email has open: request_id, expire_at
```

- All open requests are the one partition `request`, so listing and counting them is one query, without a scan.
- **One open request per email**: the `email` row is written with a condition, in one transaction with the request row. A second request of the same email writes nothing and is answered with the id of the first.
- **A cap** (`register_request.open_count_max`): with that many requests open, every further one is refused with `-10`, `data.limit: requestOpenCount`. The cap is looked at before the email, so a full table answers a known email the same as an unknown one.
- **The answer never tells whether an email has an account**: the pool is not asked at all. A request for an email that has one is seen, and rejected, by the admin.
- **Expiry**: both rows carry `expire_at`, 30 days ahead (`ttl_day`). DynamoDB removes them some time after it (time to live on that attribute); the service already treats a row past it as gone.
- **Rate limit**: API Gateway throttles the route (`throttle.register_request`) and the whole API (`throttle.default`); a request over the limit gets http 429 before the lambda runs. API Gateway enforces a limit on a best-effort basis: of a short burst most requests still get through. It slows a flood down; what bounds the table is the cap above.
- Approving creates the account as above and removes the request; rejecting only removes it. An approval that fails (the user name exists) keeps the request.

### Answers

**One answer format.** Everything the code of the service answers is a json object `{ code, message, data }` and has no other top-level key: a success, every refusal, an unknown route, a malformed body, and a failure inside the service (a catch-all around the handler). `code` is an integer, `0` = done, negative = not done; `message` is text; `message` and `data` are left out when there is nothing to say. The http status follows the code.

| code | http | when |
|---|---|---|
| `0` | 200 | done |
| `-1` | 400 | a missing or malformed argument, a body that is not a json object, an unknown group, a user name that exists, what the pool refuses |
| `-3` | 404 | no such user, request or route |
| `-7` | 401 | an id token instead of the access token; `data.reason: mfaSignInRequired` for a session of an account that must use MFA and signed in before it could pass it |
| `-8` | 403 | `data.reason`: `adminRequired`, `mfaRequired`, `accountDisabled`, `mfaSetupRequired` (must use MFA, no authenticator app on), `selfLockout`, `registerRequestNotOffered` |
| `-10` | 413 | `data.limit`: `requestOpenCount`, `userPool` (a rate or daily email limit of Cognito) |
| `-1` | 500 | a failure inside the service. The detail is in the CloudWatch log of the function, not in the answer |

**What AWS answers before the code runs.** These bodies are made by API Gateway, not by the service, and are not in the format above. A client maps them by their http status:

| http | body | when | to be read as |
|---|---|---|---|
| 401 | `{"message":"Unauthorized"}` | a `/me` or `/admin` route without a token, or with one the jwt authorizer does not accept (expired, not of this pool, not issued to an accepted client) | `-7` not signed in |
| 404 | `{"message":"Not Found"}` | a path or method no route of the API matches, e.g. `GET /register/request` (a path under `/me/` or `/admin/` always matches, and the service answers `-3` itself) | `-3` |
| 429 | `{"message":"Too Many Requests"}` | over a rate limit of the API ([requests](#requests-for-an-account)) | `-10` over a limit; try again later |
| 500, 503, 504 | `{"message":"Internal Server Error"}`, `{"message":"Service Unavailable"}` | the function could not be run or did not answer in time | the service failed |
| 204 | none | the preflight (`OPTIONS`) of a browser, answered from the CORS configuration | |

Every change an admin makes is written to the CloudWatch log of the function as one json line.

## Ensuring and Deleting

```text
ensure_architect.py
  -> user pool        pool -> MFA -> resource servers -> app clients -> public sign-up -> groups
                      -> users of the config (a new one is sent an invitation) -> their groups -> domain
  -> user table       the table, the rows of the config users
  -> account service  request table (+ time to live) -> role -> lambda -> http api (authorizer, routes,
                      stage, lambda permission) -> rate limits
  -> prints the auth provider block, saved in config_gen.yaml as auth_provider
```

**Only the scripts change AWS.** Everything this backend has on AWS is created, configured and removed by the python scripts of this folder (`ensure_architect.py` and the three stages it calls, `test.py`, `check_deploy.py`, `test_user.py`), from the config, so the whole deployment can be reproduced. Nothing is set by hand in the console or by a one-off call. Waiting for AWS (a fresh role becoming assumable, a rewritten policy taking effect) is a retry inside the scripts.

'Ensure' means: create if missing, update if the config differs, never recreate. The group membership of a config user is made exactly what the config lists.

**A denied AWS call does not end the script.** The deploy user is allowed a limited set of actions. When a call is denied, the script records the action and the resource, leaves out only the steps that depend on it, and prints the list at its end together with the IAM statements that allow them; it then exits with the code 2. Running it again after the permission is added does the rest. Nothing is ever reached another way. The steps a person takes to allow it are in `/doc/aws_oa_impl.md#giving-the-deploy-user-a-permission`.

`ensure_architect.py --delete all` removes the account service (with the log group of its function), the user table and the user pool **with every account in it**, after the typed confirmation; `--assume-prefix` names another prefix than the one in the config.

### First use by the owner

```text
1. config.0.yaml: the own user under cognito.user_pool.users, with account-admin (and doc-storage) among its groups
2. python ensure_architect.py
     -> a new user gets the invitation email; an existing one is only put into the groups
     -> the script prints:
          auth:
            region: ...
            userPoolId: ...
            clientId: ...            the doc client
            accountApiUrl: ...
   python check_deploy.py
     -> the deployed service answers over https; a temporary user signs in and is removed again
3. a doc page: an auth provider object (type aws-utils.auth-cognito) with that block as metadata.auth
4. sign in on the page (a temporary password is replaced), open the mode "admin" of the object
     -> "turn on MFA to manage accounts": the QR code, the 6 digits
     -> the admin console opens: issue accounts, answer requests
```

After step 4 the owner is asked for the code of the authenticator app at every sign-in, through every client of the pool.

## Test

`test.py` works on temporary resources only, named `{name_prefix}-temp-{timestamp}...`, made from zero and removed at the end. The deployed pool, tables and service are not touched by it.

| item | what |
|---|---|
| `rule` | no AWS: the MFA rule of the shared module (`mfa_access_get`, `mfa_refusal_get`), from profile rows and claims: `auth_time` as text, as a number, missing; each case of the rule; a sign-in within the second of the requirement |
| `cognito` | a temporary user pool: its settings are the configured ones; ensuring again changes nothing |
| `user-table` | a temporary user table: the rows of the shared module, including a user from before profile rows; a change of a profile shows at the next `user_resolve` (only the user id is cached) |
| `account` | the account service: temporary pool, tables and lambda. Every route of the contract is called by invoking the lambda with the claims API Gateway would pass (as text, `auth_time` the one of the user's real access token). The test users sign in the way a page does (public json api of Cognito, no AWS credentials), and turn on authenticator apps, whose codes the test computes. Its flows can be selected alone: `public`, `me`, `refusal`, `format`, `admin` |

- **The one answer format is tested twice.** Every answer the test receives is checked to be `{code, message, data}` with an integer code and the http status of its code, wherever it is received. The flow `format` in addition walks every route of the contract with different callers, unknown routes, malformed bodies, and two requests that fail inside the service (events API Gateway never sends), which must be answered in the format with http 500.
- **No email leaves a test**: every test user is created with `MessageAction: SUPPRESS` and an `@example.com` address, and the temporary account service runs with `is_email_sent: false`. What the service does when it does send (the invitation, the reset code) is therefore not covered by a test.
- **The flow `admin` needs MFA of the pool**: its caller is a test user that turned on an authenticator app. On a pool that could not be set to allow that, the flow is left out and the run is INCOMPLETE.
- **An account that must use MFA is tested with real sessions** in the flow `admin`: a test user without an app is required (every refresh token ended, `GET /me` says `setupRequired`, other routes `-8`), signs in again and turns an app on (`signInRequired`, `-7`), signs in with its code (served); `mfa/reset` keeps it required; lifting it ends nothing; the admin requires it of itself and signs in again with its code. What another service makes of each session is checked with `user_resolve` and the rule on the same user table. Cognito takes a code once, so a sign-in waits for a fresh 30-second window.
- One temporary pool serves `cognito` and `account`. The lambda role has a stable name and is kept across runs (`/doc/aws_oa.md#test-design`); the test waits until its rewritten policy has taken effect.
- A run that was denied an AWS call, or that had to leave a part out, ends as INCOMPLETE (exit code 2) and lists what was denied, what did not run and what is left on AWS.
- `test.py --clean` removes what earlier runs left: everything named `{name_prefix}-temp-...` (lambdas and their log groups, roles, tables, user pools) and the throwaway accounts `check_deploy.py` and `test_user.py` left in the deployed pool, with their rows of the user table. It does not ask whether such an account is in use.

`check_deploy.py` checks the **deployed** service, over https, with nothing but what a person holds:

```text
check_deploy.py
  -> GET /status: the format, the pool and client of config_gen.yaml, CORS for any origin; a preflight
  -> what API Gateway answers by itself: 401 without a token, 404 for no route, 429 over the rate limit
  -> a temporary user of the real pool: created with SUPPRESS and an @example.com address, in no group
       -> signs in through the doc client (the temporary password is replaced)
       -> GET /me with its access token answers the user (mfaAccess ok)
       -> an admin route refuses it (-8), its id token is refused (-7)
  -> a temporary account admin, made the same way: an account that must use MFA, through API Gateway
       -> turns its authenticator app on, signs in again with its code
       -> requires MFA of itself: its session of before -7 mfaSignInRequired, a session begun with its
          code served (the auth_time API Gateway passes is read), the requirement lifted
  -> always, also after a failed check: each temporary user removes itself with its own token,
     and its rows of the user table are deleted
```

The temporary account admin is an account admin of the real pool for about a minute; its password and the key of its app are never printed nor kept. It never touches a configured user of the pool, nor another throwaway account (`test_user.py` names its accounts the same way: `{name_prefix}-temp-{time}`). A temporary user that could not be removed (its sign-in failed, so it has no token) is named by the script and removed by `test.py --clean`.

## IAM Policy of the Deploy User

What `ensure_architect.py` and `test.py` of this sub-project call. Attach as an inline policy to the IAM user of `/config/config.0.yaml` (IAM console -> users -> the user -> add permissions -> create inline policy -> JSON). `<account-id>` is the 12-digit AWS account id, `<prefix>` the `name_prefix` of `config.0.yaml`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CognitoAccountLevel",
      "Effect": "Allow",
      "Action": [
        "cognito-idp:ListUserPools",
        "cognito-idp:CreateUserPool",
        "cognito-idp:DescribeUserPoolDomain"
      ],
      "Resource": "*"
    },
    {
      "Sid": "CognitoUserPoolLevel",
      "Effect": "Allow",
      "Action": [
        "cognito-idp:DescribeUserPool",
        "cognito-idp:UpdateUserPool",
        "cognito-idp:DeleteUserPool",
        "cognito-idp:AddCustomAttributes",
        "cognito-idp:GetUserPoolMfaConfig",
        "cognito-idp:SetUserPoolMfaConfig",
        "cognito-idp:CreateUserPoolDomain",
        "cognito-idp:DeleteUserPoolDomain",
        "cognito-idp:DescribeResourceServer",
        "cognito-idp:CreateResourceServer",
        "cognito-idp:UpdateResourceServer",
        "cognito-idp:ListUserPoolClients",
        "cognito-idp:DescribeUserPoolClient",
        "cognito-idp:CreateUserPoolClient",
        "cognito-idp:UpdateUserPoolClient",
        "cognito-idp:ListGroups",
        "cognito-idp:CreateGroup",
        "cognito-idp:UpdateGroup",
        "cognito-idp:ListUsers",
        "cognito-idp:AdminGetUser",
        "cognito-idp:AdminCreateUser",
        "cognito-idp:AdminDeleteUser",
        "cognito-idp:AdminUpdateUserAttributes",
        "cognito-idp:AdminListGroupsForUser",
        "cognito-idp:AdminAddUserToGroup",
        "cognito-idp:AdminRemoveUserFromGroup"
      ],
      "Resource": "arn:aws:cognito-idp:*:<account-id>:userpool/*"
    },
    {
      "Sid": "DynamoDb",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable", "dynamodb:CreateTable",
        "dynamodb:UpdateTable", "dynamodb:DeleteTable",
        "dynamodb:DescribeTimeToLive", "dynamodb:UpdateTimeToLive",
        "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem",
        "dynamodb:Query", "dynamodb:Scan"
      ],
      "Resource": [
        "arn:aws:dynamodb:*:<account-id>:table/<prefix>-*",
        "arn:aws:dynamodb:*:<account-id>:table/<prefix>-*/index/*"
      ]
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
        "arn:aws:lambda:*:<account-id>:function:<prefix>--account-api",
        "arn:aws:lambda:*:<account-id>:function:<prefix>-temp-*",
        "arn:aws:iam::<account-id>:role/<prefix>--account-api-role",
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
    },
    {
      "Sid": "LambdaLogGroups",
      "Effect": "Allow",
      "Action": ["logs:DeleteLogGroup"],
      "Resource": "arn:aws:logs:*:<account-id>:log-group:/aws/lambda/<prefix>-*"
    },
    {
      "Sid": "ResidueDiscovery",
      "Effect": "Allow",
      "Action": [
        "lambda:ListFunctions", "iam:ListRoles", "dynamodb:ListTables",
        "logs:DescribeLogGroups"
      ],
      "Resource": "*"
    }
  ]
}
```

Notes:

- `ListUserPools`, `CreateUserPool` and `DescribeUserPoolDomain` are account-level actions, they only accept `Resource: "*"`. Every other Cognito action works on a pool arn. The pool-level resource is `userpool/*` because `test.py` makes temporary pools, whose ids are not known in advance.
- **MFA of the pool** needs `GetUserPoolMfaConfig` and `SetUserPoolMfaConfig`. Without them the pool stays at MFA off, nobody can turn on an authenticator app, and so nobody passes the admin check of the account service.
- `DeleteUserPool` is what removes a temporary pool at the end of a test, and the pool at `--delete all`. `UpdateGroup` is only called when the description of an existing group differs from the config. `AdminDeleteUser` is only called for a throwaway account that could not remove itself (by `check_deploy.py`, `test_user.py remove` without a password, and `test.py --clean`).
- What the deploy user does **not** need: disabling, enabling, signing out or resetting a single account. Those belong to the account service role, which the ensure script creates with a policy naming the one pool and the two tables (`ensure_account_service.py` `role_policy_build`). `iam:PassRole` is what lets the deploy user give that role to the lambda.
- API Gateway v2 has no fine-grained action names; access is controlled by http verb on the `apigateway:*` arn space.
- `logs:DeleteLogGroup` removes the log group Lambda makes for a function at its first invocation, which deleting the function leaves behind: of the temporary function at the end of a test, of the deployed one at `--delete all`.
- After saving a policy change, IAM can take a few minutes to propagate. If a freshly added action still returns AccessDeniedException, wait a bit and retry before assuming the policy is wrong.
- How to find the account id: `/_1_asset_service/asset_service_impl.md#how-to-fill-account-id`. The account-level permissions shared by the test scripts of all sub-projects are in `/doc/aws_oa_impl.md#test-script-permissions`.
