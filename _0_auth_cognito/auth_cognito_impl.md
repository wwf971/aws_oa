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
   ▲
   │ the pool asks it while a person registers (its trigger):
   │ may this address? what does the email say? what is a new account given?
Cognito user pool
```

- **The user pool** is the only place a password is checked. It answers a sign-in with tokens; the access token carries the user's groups.
- **The user table** gives every person a **user id** of our own, independent of Cognito. Every service keys its data by the user id and reads here whether the account is active, and whether it must use MFA.
- **The account service** is the one backend that changes accounts. It is what an **account admin** uses instead of the AWS console, and what the pool asks while a person [registers](#registering).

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
| `backend/` | the code of the account service lambda; start at `backend/lambda_function.py`. `backend/pool_trigger.py`: what the pool asks while a person registers |
| `test.py` | tests, on temporary resources only |
| `check_deploy.py` | check of the deployed service over https, as a page uses it |
| `test_user.py` | a throwaway account of the deployed pool (create / list / remove), for trying a doc page by hand or from a browser test |
| `user_allowance.py` | the allowances of an account of the deployed user table (list / set / remove), at the maintenance door |
| `/aws_utils/user_identity_util.py` | the rows of the user table, how a token becomes a user, an identity bound to a user, the MFA rule; shared with every service, zipped into their lambdas |
| `/aws_utils/signup_policy_util.py`, `shared_config_util.py` | the sign-up policy read and applied; the shared config of the remote backend it may be read from (`/_doc_page_config`) |

## User Pool

One user pool holds every identity. What the ensure script sets, from `cognito.user_pool` of the config:

| setting | value | why |
|---|---|---|
| who creates accounts | an administrator only (`self_signup_enabled: false`), or the pool takes registrations (`true`) | `false`: nobody makes an account for themselves; a person asks for one ([requests](#requests-for-an-account)). `true`: a person [registers](#registering), and the account service, as the trigger of the pool, decides each registration. The switch is turned on only once the trigger is attached |
| identity providers (`identity_providers`) | Google, when its client id and secret are configured | a person signs in through it and is the account of its address ([one person, one account](#one-person-one-account)). Not configured: nothing of it is made |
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
| `doc_federated` | a doc page signing people in through another identity provider ("Continue with Google") | `identity_providers: [Google]` and nothing else: no password flow (refresh only), the authorization code flow, the scopes `openid email profile aws.cognito.signin.user.admin`, the callback urls of `account_service.signup.return_url_list`. Made only once the pool has the providers it names |

**A client that signs in through other identity providers only is kept apart.** Its id is recorded under `app_client_federated_ids` of `config_gen.yaml`, not under `app_client_ids`: a sub-project that accepts "every app client" keeps accepting the ones people sign in to directly, and accepts a federated one only once it knows what such a session is ([below](#a-session-of-another-identity-provider)).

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
{id}                     google#{id}      an identity of another provider bound to the user: the
                                          same fields, and via (the auth system that holds the
                                          binding: cognito)
{id}                     profile          the user itself: name, email, username,
                                          status active | disabled, origin, created_at, updated_at,
                                          mfa_required, mfa_required_time, mfa_enabled_time,
                                          allowance (what the account was given beside its groups)
{id}                     script           marker of the users the ensure script made before profile rows existed
auth-lock#cognito#{sub}  auth-lock        which user_id an identity belongs to (user_id_value)
counter#signup           counter          how many accounts registered by themselves (count)
```

- **identity -> user**: the lock row is read (consistent); the gsi is the fallback for a user from before lock rows. Lambdas deployed before the shared module query `gsi_auth_id` with `cognito#{sub}`; that keeps working, since neither the key schema nor the identity rows changed.
- **user -> identities**: a query of the table with PK = `user_id`.
- **One user, several identities.** A user has as many identity rows as it signs in with: the one a token is resolved by (`cognito#{sub}`: the auth system that issues our tokens) and those of the identity providers bound to it. `identity_link` adds one to a user that exists, on the condition that the identity is free (its lock row), so one identity never belongs to two users; the user id, and with it everything any service keeps, does not change.
- **The lock row** is what stops two first requests of one person from making two users: it is written with a condition, in one transaction with the identity and the profile row. A gsi alone cannot do that, since it is eventually consistent.
- **`status`** of the profile is what every service reads to refuse an account: `disabled` is set by the account service when an admin disables it. A service keeps the user id of an identity for a few minutes, never the profile: the profile row is read for every request (one consistent read), so a disabled person is refused at its next request, although an access token already issued is good for an hour.
- **The MFA fields** say whether an account must use MFA ([An account that must use MFA](#an-account-that-must-use-mfa)): `mfa_required` (bool), `mfa_required_time` (unix ms, since when) and `mfa_enabled_time` (unix ms, since when its authenticator app is on; absent while it is off). A row without them, as every row from before, is an account that need not use MFA. Only the account service writes them.
- **`origin`** says how the table came to know the user: `script` (the ensure script), `admin` (issued by an account admin), `signup` (it registered by itself, by a password or through another identity provider), `auto` (first request of an account made elsewhere, e.g. in the AWS console), `legacy` (a user from before profile rows, which got its profile later).

All of this is implemented once, in `/aws_utils/user_identity_util.py`: `user_ensure` (the user of an identity, made when unknown), `identity_link` / `identity_unlink` (an identity bound to a user that exists, taken from it), `user_resolve` (the user of a request, from the token claims), `mfa_refusal_get` (the MFA rule, from the profile and the claims), `counter_get` / `counter_add`, and the allowances of an account (`allowance_set`, `allowance_parse`: [Allowances](#allowances)). The ensure script, the account service and the other services all go through it.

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

**One function, three kinds of events** (`backend/lambda_function.py` `lambda_handler`):

```text
an event of api gateway                     a request of the contract            request_answer
an event with a triggerSource               the pool asks while a person         pool_trigger.PoolTrigger.handle
                                            registers (Registering, below)
{ kind: "maintain", method, path, args }    the maintenance door: whoever may    maintain_answer
                                            invoke the function (the deploy
                                            user: a script of this folder)
```

The trigger is this function and not one of its own on purpose: it is the same code that changes accounts, with the same role, and the deploy user needs no permission for a second function.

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

### The maintenance door

```text
GET  /maintain/signup/policy     { policy, wayAvailableList }    the sign-up policy as the function reads it now
POST /maintain/signup/confirm    { userName } -> {}              a registration confirmed without its link, its
                                                                 address marked confirmed as the link marks it
GET  /maintain/user/get          { userId | userName } -> { user }           one user, as an admin route answers it
POST /maintain/user/allowance/set { userId | userName, name, value | null } -> { user }
                                                                 one allowance of an account written, or taken away
```

Asked by invoking the function (`maintain_invoke` of `/aws_utils/`), never over https: who may is IAM's to say. `signup/confirm` stands in for a person's click on the link of the email, for `check_deploy.py`, which registers an account nobody reads the mail of.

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

The pool asks MFA of nobody (`OPTIONAL`). An admin may require it of one account (`POST /admin/user/mfa/require`); the requirement is ours, kept in the profile row, and every service of ours (this one, `_doc_page_storage`, the share service of `_doc_page_asset`) enforces it through the same function of the shared module, right after the disabled check:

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

### Allowances

**What an account is given, and what it holds, are two things kept in two places.**

<!--renderComp=DiagramText-->
```text
what an account MAY (its metadata)             what it HOLDS now (its state)
  its groups          the pool                   counted by the service that keeps the things:
  an allowance        its profile row              the vault service: its vaults, doc pages,
    template/*  { instanceCountMax: 3 }            templates, the instances it made of each
  written by an account admin                    said by GET /account of that service, and with
  read by the service the name belongs to        each template (usage); never copied here
```

- **An allowance is a name and a small mapping** on the profile row of the account (the attribute `allowance`: one json text, `{ name: { key: value } }`), written by `POST /admin/user/allowance/set` (an account admin) and at the maintenance door (`user_allowance.py`). The shapes it takes are checked where it is written (`allowance_name_read`, `allowance_value_read` of the shared module); what a name means is its reader's, and this service reads none.
- **A service has it without another read**: every service resolves a token to the profile row for every request (`user_resolve`), and `profile_parse` answers the allowances with it. So an allowance holds at the next request of the account, no session ends, and no service needs a permission it had not.
- **It is written on the condition that it is what was read**, so two writers never lose each other's, and never beside another field of the profile.
- **The names there are**: `template/{templateId}` and `template/*` (`{ isAllowed?, instanceCountMax? }`), read by the vault service of the remote backend (`/_doc_page_vault/backend/vault_service.py` `use_decide`; what they mean: `@react-doc/backend_remote/template/doc/README.md#who-may-and-how-many`).
- **How much an account holds is not kept here**, on purpose: the service that keeps the things counts them from its own rows at the moment it is asked (an instance removed counts no more), and a copy in this table would only drift. An account console that wants both shows the allowance from here and the usage from `GET /account` of the service.

```sh
python3 user_allowance.py list   --user-name ada@example.com
python3 user_allowance.py set    --user-name ada@example.com --name "template/*" --value '{"instanceCountMax": 3}'
python3 user_allowance.py remove --user-name ada@example.com --name "template/*"
```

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

## Registering

A person makes an account by themselves where the deployment lets them: `cognito.user_pool.self_signup_enabled`, and a sign-up policy whose mode is not `closed`. The page sends the registration to the pool itself (the auth contract, `@react-doc/package/aws-utils/doc/auth-contract.md#registering-inside-the-page`); **the pool asks the account service at three moments**, and that is all of this backend there is to it:

```text
PreSignUp_SignUp              an email and a password were sent
  -> the user name is the email, lower case              else refused: userNameNotEmail
  -> the sign-up policy (signup_policy_util.signup_decide)
       closed                                            refused: notOffered
       the way is not offered                            refused: wayNotOffered
       allowList, the address not on it                  refused: notListed
       open, as many registered as may                   refused: full
  -> the event back: the pool makes the account, UNCONFIRMED, and sends the email

CustomMessage_SignUp,         the text of the email is asked for
CustomMessage_ResendCode
  -> a link to a page the deployment lists (return_url_list): the one the page asked for
     (ClientMetadata.returnUrl) when it is listed, else the first
       {url}?auth=cognito.confirm&client={clientId}&user={user name}&code={####}
     ({####}: where the pool puts its code)
  -> no page listed: the message of the pool is left as it is (the code, to be typed)

PostConfirmation_ConfirmSignUp   the address was confirmed (the link was opened)
  -> the roles of the policy, as groups of the pool (the general policy; a registration
     under a named one: below)
  -> the rows of the user table: identity, profile (origin signup), lock row
  -> the count of registrations raised, once
```

- **A refusal is an exception**, whose text the pool hands to the page (`… failed with error signUpRefused:{reason} {a sentence}`). Nothing is made and no email is sent: the trigger runs before both.
- **The roles are given before the first sign-in**, so the first token says them.
- **`PostConfirmation` refuses nothing**: the pool has confirmed the account already. A role the pool has no group for is written to the log, and the account is made without it; the ensure script says beforehand which role of the policy the config of the pool does not name.
- **The cap counts confirmed registrations** (`counter#signup`), read where a registration is decided: two at the same moment may both pass it. A check account removed is not counted back.
- **The pool waits 5 seconds** for its trigger, the start of a new execution environment included, and tries again: every step can be done twice (an account found is taken, a binding there is left). The function has 512 MB for a faster start.

**Where the policy is read** (`account_service.signup.policy_source`):

| source | the policy is |
| --- | --- |
| `config` | `account_service.signup.policy` of this sub-project's config, in the function's environment |
| `shared` | the section `signUp` of the shared config of the remote backend (`/_doc_page_config`), read from its table while the function runs and kept a minute: changed there, with no deployment here. While the deployment has no such section, the policy of `config` holds |

The policy has the shape of that section either way (`@react-doc/backend_remote/config/doc/README.md#signup`); `GET /status` says of it what a page shows (`signUp.mode`, `signUp.wayList`: the ways of the policy the deployment has).

### Named policies

A page of an application (a way in of a product of the deployment service, `@react-doc/backend_remote/product/doc/README.md`) registers its people under a sign-up policy of its own: `signUp.policyByName.{name}` (`@react-doc/backend_remote/config/doc/README.md#named-policies`). What it means here, all in `backend/pool_trigger.py`:

```text
PreSignUp_SignUp               ClientMetadata.policy names the policy: THAT one decides
                               (policyUnknown for a name the deployment has not), and the
                               name is kept until the confirmation: a row of the user table,
                               signup#{user name} / pending
PreSignUp_ExternalProvider     the pool hands no word of the page over: let in when the general
                               policy or any named one lets the address register this way
PostConfirmation               the policy the registration was made under is taken off the table:
                                 the general one   its roles, counted (counter#signup)
                                 a named one       no role at all: the account takes the policy
POST /me/policy/take { policy }     the account signed in takes what the policy gives
  -> the address of the account is confirmed          else -8 signUpRefused (emailNotVerified)
  -> it holds every role of the policy already        answered, nothing asked
  -> the policy lets the address in (signup_decide with no way: the mode, the list, the cap)
                                                      else -8 signUpRefused (notOffered, notListed, full)
  -> its roles given (groups of the pool); counted once per account (counter#signup:{name})
```

- **Registering and being given roles are two steps for a named policy**, so that an account that existed before (the operator's own, one of the management center) is given the roles of an application the same way as one that just registered: signed in, by one request. The page that asks makes its credential anew after, so the roles are in the next token.
- **A registration is given what the policy it was made under gives.** That is why the name is kept from `PreSignUp` to `PostConfirmation` (the pool hands the trigger the page's words at the first only): an address the general policy lists too, registering at the page of an application, gets no role of the management center.
- **A row kept for a registration nobody confirms stays** (`signup#{user name}`): small, and overwritten when the address registers again. The list of users skips it like the counters.
- **The route is under `/me`**, so the http api needs no route of its own (`POST /me/{proxy+}`), and the MFA rule of an account that must use it holds as for the others.
- **The roles a policy gives must be groups of the pool** (`cognito.user_pool.groups`): the permission of a product is one (`product-cv`).

### Where a confirmation link may lead

`account_service.signup.return_url_list` names pages exactly (the management center); it is also the list of the callback urls of the federated app client. `return_url_pattern_list` names more pages by a pattern, for the link of a confirmation email only:

```yaml
return_url_pattern_list:
  - pattern: https://{edge}/*/__gate/      # the way in of every target of the deployment service
    label: an application of this site     # what the email calls the place (left out: service_label)
```

A `*` stands for one run of the path without `/`, never for a host (the ensure script refuses one there). The way in of a target is a page of the backend at every target (`@react-doc/backend_remote/aws/remote-deploy-aws.md#the-edge`), so a pattern over it never covers a page an account made. A person who registers at a way in of a product comes back to that way in, which says the address is confirmed and signs them in.

### One person, one account

The pool federates Google (`identity_providers`), and a person who signs in through it **is the account of its address**. The fourth moment the pool asks:

```text
PreSignUp_ExternalProvider    an identity of Google came in for the first time
                              (the user name the pool gives it: Google_{its id at Google})
  -> Google does not vouch for the address (email_verified)      refused: emailNotVerified
  -> the account whose user name is the address, lower case:
       there is one, never confirmed (a registration by password
       nobody opened the link of)                                it is DELETED, and taken as none
       there is none      the sign-up policy decides (way google); then an account is made:
                          AdminCreateUser (no message), a password nobody knows set for good
                          (CONFIRMED), its roles, its rows, counted
       there is one       disabled: refused (accountDisabled)
                          its address not confirmed: refused (emailNotVerified)
  -> the identity bound to that account:
       user table   google#{id} -> the user id of the account (identity_link; via cognito)
       the pool     AdminLinkProviderForUser: a sign-in through Google is from now on a
                    sign-in to this account (its subject, its groups)
```

- **Both orders end the same.** By a password first, then Google: the identity is bound to the account that is there, with no question of the policy (signing in a second way is not registering). Google first, then a password: `SignUp` of that user name is refused by the pool as taken, and the page offers to sign in; the account has a password nobody knows, so the person chooses one through the forgotten-password flow, which sends its code to the address.
- **The key is the user name.** An account a person registers is named by its address in lower case, which `PreSignUp_SignUp` enforces. An account an admin issued under another user name is never bound to by an email: an address proves nothing about it.
- **An unconfirmed registration is dropped, not bound.** Its password was chosen by whoever sent it. Binding Google to it and confirming it would hand the account of a person to a stranger who registered their address first; so it goes, and the account is made anew with a password nobody knows.
- **The first sign-in after a binding fails once**: Cognito answers the sign-in during which the trigger bound the identity with *Already found an entry for username*. The binding is made; the page begins the same sign-in again, once, and is signed in.
- **Our table knows the binding too**, not only the pool: the row `google#{id}` is what makes the user independent of who federates what, and is what a replacement of Cognito finds ([Another identity provider](#another-identity-provider)).

### A session of another identity provider

Cognito asks its MFA of no sign-in that came through another identity provider: it trusts the provider with its own. So "the session signed in after the authenticator app was turned on" does **not** mean "it passed MFA" for such a session, and the rule every service applies would be wrong for it.

```text
the app client doc_federated signs in through Google and in no other way
  -> a token of it says, by its client_id, how its session began
  -> claims_is_federated(claims, client_id_federated_list)          user_identity_util.py
  -> mfa_access_get: where MFA is asked (of the account, or by a service) and the app is on,
     a federated session is signInRequired whatever its auth_time          -7 mfaSignInRequired
     ("sign in with the password and the code")
  -> the admin routes of the account service refuse a federated session the same way
```

- **Safe by default.** A sub-project reads the app clients it accepts from `app_client_ids` of `config_gen.yaml`, which never lists a federated one. It accepts the tokens of one only by also reading `app_client_federated_ids`, which is the same step as telling its MFA rule about them (`/aws_utils/service_architect_util.py` `service_auth_build`: the services of the remote backend; `_doc_page_storage/config_gen.py`). A service that was not taught refuses such a session at its door (401), which is the right answer for it.
- **Why the client and not a claim.** Nothing else in an access token says how its session began: the scopes of a token can be asked narrower by whoever asks. A client that has no other way in cannot be talked into one.

## Another identity provider

Cognito can be replaced by an external identity service (Clerk, Auth0, a server of one's own). What a replacement touches, and what it does not:

```text
                          what it is today                     with another identity service
the page                  the auth kind cognito                another auth kind (a package of react-doc):
                          (react-doc package aws-utils)        @react-doc/main/doc_page_impl_auth.md
                                                               #another-identity-provider
a token                   an access token of the pool          a signed JWT of that service
the door of a service     API Gateway jwt authorizer:          the same authorizer, its issuer and audience
                          issuer the pool, audience its        those of that service (config of the
                          app clients                          sub-project: cognito_issuer, client ids)
token -> user             user_identity_util.user_resolve:     the same, with the auth system of that
                          cognito#{sub} -> user id             service: {system}#{its user id} -> user id
roles of an account       groups of the pool, read from        a claim of its token (what that service is
                          cognito:groups of the token          told to put there), read by a function of
                                                               the same shape as claims_group_list
passed a second factor    profile row (mfa_required,           the same profile row, kept in step by
                          mfa_enabled_time) + auth_time        whatever replaces the account service;
                          of the token, the federated          a claim of that service saying how the
                          client list                          session was verified
accounts                  this sub-project: the account        that service's own console, and a small
                          service, its console, its trigger    backend for what is ours (below)
```

**What does not change**: every service of this repository. Each is handed two functions and a config, and knows no Cognito: `role_list_get(claims)` and `user_get(claims)` (`remote_service_util.RemoteService`, and the same two in `_doc_page_storage`), wired in its `lambda_function.py`; `config.auth` (the issuer and the clients it trusts). The user id, and everything kept under it, does not change either: an identity of the new service is **bound to the user it belongs to** (`identity_link(user_id, "clerk", its user id)`), by the address both vouch for, exactly as Google is bound today.

**What a replacement has to bring**, which is what this sub-project is:

1. tokens a service can check by itself (a JWT with a public key set), carrying the subject, the roles, and when and how the session signed in;
2. the three decisions the pool asks of the account service today, at whatever hooks that service has (a webhook, a rule): may this address register (the sign-up policy, unchanged: `signup_policy_util.py` is pure), which account an identity is (one person, one account), what a new account is given (roles, the rows of the user table);
3. the profile row kept true: `status` (a disabled account), the MFA fields;
4. the routes of the auth contract a page uses that are ours and not the identity service's (`/me`, the requests for an account), or their equivalents in the new kind.

**What is Cognito's alone**, and goes with it: `ensure_cognito.py`, `backend/user_pool.py` (every admin call on the pool), the trigger events of `backend/pool_trigger.py` (its decisions stay: they are written against a pool it is handed, not against boto3), the confirmation link, the federated client.

Not built, and not needed until then: a second auth system resolved beside Cognito at once. `user_resolve` names `cognito`; a deployment with two issuers gives it the auth system of the token it was handed.

## Ensuring and Deleting

```text
ensure_architect.py
  -> user pool        pool -> MFA -> resource servers -> identity providers -> app clients
                      -> public sign-up switched OFF when the config says so -> groups
                      -> users of the config (a new one is sent an invitation) -> their groups -> domain
  -> user table       the table, the rows of the config users
  -> account service  request table (+ time to live) -> role -> lambda
                      -> the pool may invoke it; it is the trigger of the pool (PreSignUp,
                         CustomMessage, PostConfirmation); THEN public sign-up switched on, when
                         the config says so
                      -> http api (authorizer, routes, stage, lambda permission) -> rate limits
                      -> what holds for registering is said (the policy, where it is read, what
                         would not work)
  -> prints the auth provider block, saved in config_gen.yaml as auth_provider
```

**Only the scripts change AWS.** Everything this backend has on AWS is created, configured and removed by the python scripts of this folder (`ensure_architect.py` and the three stages it calls, `test.py`, `check_deploy.py`, `test_user.py`), from the config, so the whole deployment can be reproduced. Nothing is set by hand in the console or by a one-off call. Waiting for AWS (a fresh role becoming assumable, a rewritten policy taking effect) is a retry inside the scripts.

'Ensure' means: create if missing, update if the config differs, never recreate. The group membership of a config user is made exactly what the config lists.

**A denied AWS call does not end the script.** The deploy user is allowed a limited set of actions. When a call is denied, the script records the action and the resource, leaves out only the steps that depend on it, and prints the list at its end together with the IAM statements that allow them; it then exits with the code 2. Running it again after the permission is added does the rest. Nothing is ever reached another way. The steps a person takes to allow it are in `/doc/aws_oa_impl.md#giving-the-deploy-user-a-permission`.

`ensure_architect.py --delete all` removes the account service (with the log group of its function), the user table and the user pool **with every account in it**, after the typed confirmation; `--assume-prefix` names another prefix than the one in the config.

**Public sign-up is never on without the trigger.** A pool is made taking no registration whatever its config says; `ensure_cognito.py` only ever switches it off; the account service stage switches it on, after the function is the trigger of the pool. So no moment exists at which the pool takes a registration nothing decides.

### Letting people register

```text
1. the groups a new account is given exist: cognito.user_pool.groups (doc-page-user)
2. the sign-up policy: account_service.signup
     policy_source: config   and   policy: { mode: allowList, wayList: [password], allowList: [...], roleList: [...] }
   or
     policy_source: shared   and the section signUp of /_doc_page_config (its ensure script run first)
3. account_service.signup.return_url_list: the pages a confirmation link may lead to
4. cognito.user_pool.self_signup_enabled: true
5. python3 ensure_architect.py        it says at its end what holds for registering
   python3 check_deploy.py            a throwaway account registers, through the pool and its trigger
```

Changing the mode or the allow list afterwards: with `policy_source: shared`, the ensure script of `/_doc_page_config` alone; with `config`, this one.

### Google as an identity provider

```text
1. Google Cloud console -> APIs & Services -> OAuth consent screen (once), then
   Credentials -> Create credentials -> OAuth client ID -> Web application
     Authorized redirect URI:
       https://{domain.prefix}.auth.{region}.amazoncognito.com/oauth2/idpresponse
   -> a client id and a client secret
2. config.0.yaml (git-ignored: the secret never goes into config.yaml):
     cognito.user_pool.identity_providers.google: { client_id: "…", client_secret: "…" }
3. the sign-up policy has the way: wayList: [password, google]
4. python3 ensure_architect.py
     -> identity provider created: Google
     -> app client created: doc_federated    (its callback urls: return_url_list)
     -> the auth provider block it prints has "federated": the page shows "Continue with Google"
5. every service that should serve a session of Google is ensured once more, so its door takes
   the tokens of doc_federated and its MFA rule knows them:
     _doc_page_storage, _doc_page_code, _doc_page_vault, _doc_page_deploy
   then the page is made again: _doc_page_center/ensure_frontend.py
```

The deploy user needs `cognito-idp:DescribeIdentityProvider`, `CreateIdentityProvider` and `UpdateIdentityProvider` on the pool for step 4 ([the policy](#iam-policy-of-the-deploy-user)).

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
| `rule` | no AWS: the MFA rule of the shared module (`mfa_access_get`, `mfa_refusal_get`), from profile rows and claims: `auth_time` as text, as a number, missing; each case of the rule; a sign-in within the second of the requirement; a session another identity provider signed in |
| `signup` | no AWS: registering, decided by `backend/pool_trigger.py` over a stand-in of the pool and the user table in memory (`/aws_utils/dynamo_memory_util.py`), with the events the pool sends: the policy before an account is made, the confirmation link (a listed page, never one a page made up), the roles and rows of a confirmed account, an identity of Google bound to the account of its address in both orders, an unconfirmed registration dropped, one identity never bound to two users, the cap |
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
  -> registering, through the deployed pool and its trigger: a throwaway account with an address
     of the mailbox simulator of aws (success+…@simulator.amazonses.com: its mail is read by nobody)
       -> an address the policy does not let in is refused before anything is made
       -> registered, it is no user yet and cannot sign in
       -> the email the trigger writes is a link to a page the deployment lists
       -> confirmed at the maintenance door (the click, stood in for), it signs in and holds the
          roles of the policy in its first token
  -> always, also after a failed check: each temporary user removes itself with its own token,
     and its rows of the user table are deleted
```

The registering part needs the sign-up policy to let that address in: in the mode `allowList`, the list names `"@simulator.amazonses.com"`. Nobody can confirm such an account by its link (the mail goes nowhere), so the entry opens nothing. What the check cannot do is open a real link: the code of a confirmation email is known to the inbox alone. That step is a person's, once.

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
        "cognito-idp:DescribeIdentityProvider",
        "cognito-idp:CreateIdentityProvider",
        "cognito-idp:UpdateIdentityProvider",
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
- **Registering needs nothing more of the deploy user**: the trigger is the function it already manages (`lambda:AddPermission` lets the pool invoke it, `UpdateUserPool` names it as the trigger), and what the trigger itself calls (`AdminSetUserPassword`, `AdminLinkProviderForUser`, `AdminConfirmSignUp`) belongs to the role of the function. The identity provider actions are called only when Google is configured.
- `DeleteUserPool` is what removes a temporary pool at the end of a test, and the pool at `--delete all`. `UpdateGroup` is only called when the description of an existing group differs from the config. `AdminDeleteUser` is only called for a throwaway account that could not remove itself (by `check_deploy.py`, `test_user.py remove` without a password, and `test.py --clean`).
- What the deploy user does **not** need: disabling, enabling, signing out or resetting a single account. Those belong to the account service role, which the ensure script creates with a policy naming the one pool and the two tables (`ensure_account_service.py` `role_policy_build`). `iam:PassRole` is what lets the deploy user give that role to the lambda.
- API Gateway v2 has no fine-grained action names; access is controlled by http verb on the `apigateway:*` arn space.
- `logs:DeleteLogGroup` removes the log group Lambda makes for a function at its first invocation, which deleting the function leaves behind: of the temporary function at the end of a test, of the deployed one at `--delete all`.
- After saving a policy change, IAM can take a few minutes to propagate. If a freshly added action still returns AccessDeniedException, wait a bit and retry before assuming the policy is wrong.
- How to find the account id: `/_doc_page_asset/doc_page_asset_impl.md#how-to-fill-account-id`. The account-level permissions shared by the test scripts of all sub-projects are in `/doc/aws_oa_impl.md#test-script-permissions`.
