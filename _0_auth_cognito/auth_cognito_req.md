# Requirement of the Auth Backend (`_0_auth_cognito`)

This sub-project is the AWS side of signing in and of accounts: one Cognito user pool, a user table of our own, and an account service. Every other sub-project with an http api relies on it (its jwt authorizer points at the pool, its lambda resolves a token to a user of the user table).

How it is built is in `auth_cognito_impl.md`.

## The contract with the page

What a browser page may rely on is fixed in the **auth contract** of react-doc:

`@react-doc/package/aws-utils/doc/auth-contract.md`

That document is the source of truth, and this sub-project is implemented to answer it, never the other way round. It covers:

- **Signing in inside the page**: the page calls the public json api of the user pool itself (no redirect, no hosted page). This asks of the pool: MFA `OPTIONAL` with authenticator apps; and of the app client the page uses (`doc`): no secret, password / SRP / refresh sign-in, token revocation, user existence errors hidden.
- **Registering inside the page**, where the deployment lets people: an email and a password sent to the pool, a link by email that leads back to the page, the address confirmed there. This asks of the pool that it takes registrations **with the account service as its trigger**, which decides each one by the sign-up policy of the deployment.
- **Signing in through another identity provider** the pool federates (Google), and being the same user as with a password of the same address: an app client of its own for such sessions, the identity bound to the account of its address.
- **The account service**: every route, argument and answer, through which an **account admin** (a user in the group `account-admin` with MFA turned on) issues, changes, disables and deletes accounts, and a person without an account sends a request for one.
- **Who is who**: root user, deploy user, account service role, account admin, user.
- **First use** by the owner of a deployment.

A change of what the page and the backend promise each other is made in the contract first, then here.

## User model

- A **user** is a person as our services know it: a user id of our own, mapped to one or more identities in auth systems. Services key their data by the user id.
- A **group** of the user pool is a grant. A token carries the groups of its user, and each service decides from them what the user may do.
- Accounts are issued by the ensure script (the first ones, from config) and by an account admin (through the account service). A person makes an account by themselves only where the deployment lets them: **registering** is off unless its config turns it on, and is then decided for each registration by the **sign-up policy** (a mode: nobody, the addresses of an allow list, anybody up to a cap; the ways: a password, Google; the roles a new account is given).
- **One person, one account.** A person who registers with a password and later signs in with Google of the same address, or the other way round, is one user: the same user id, the same data. Signing up a second way turns into signing in.
- **The sign-up policy is config, read while the service runs**, so the mode and the allow list are changed without deploying anything: its own config, or, when the deployment says so, the section `signUp` of the shared config of the remote backend (`/_doc_page_config`).

```text
Cognito User Pool
       │
       │ authenticate
       ▼
      JWT
{
  sub,
  cognito:groups: ["appA", "appB"]
}
       │
       ▼
   API Gateway
       │
       ▼
     Lambda
       │
       ├── know user identity(sub --> userId)
       └── know what user can do based on group
```

## User table

There should be a dynamodb table that maintains a user table as source of truth. Each user has an unique user id, and can be mapped to different identities from different auth system. Each mapping could be conceptually as a tuple (userId, userIdFromAuthService, AuthSystemType, ...). For example, if user is from Cognito, then (userId, sub, 'Cognito', ...). The key and index settings should allow fast retrieval in both direction: 1. given userId, know all identities in auth services quickly. 2. given userIdFromAuthService, know userId quickly.

One user can have mappings to multiple identities from multiple auth services. Thus one userId might have multiple rows in the table.

Beside its identities a user has a profile (name, email, status). A user whose status is not `active` is refused by every service, within a minute of being disabled.

The rows written so far must keep working: other deployed services look a user up by `cognito#{sub}` through the index of the table.

## Architecture ensurement

There should be a python script that accesses aws and ensures the designed architecture is present on aws, including existence of all kinds of resource objects, as well as correct configuration on them (see `/doc/aws_oa.md#arthitecture-ensurement`).

The architecture ensurement on cognito service should follow the following steps:

```text
ensure user pool (with its MFA setting)
       ↓
ensure identity providers (Google, when its client id and secret are configured)
       ↓
ensure app client
       ↓
disable public signup(in case self_signup_enabled==false)
       ↓
ensure groups
       ↓
ensure users
       ↓
ensure group memberships
```

Then the user table with the rows of the configured users, then the account service. Public signup is switched **on** by the account service stage only, after the function is attached to the pool as its trigger: a pool never takes a registration that nothing decides. After ensuring, the script prints the values a page needs for an auth provider (`region`, `userPoolId`, `clientId`, `accountApiUrl`).

The deploy user holds limited permissions. A denied call must not be worked around: the script reports it with the IAM policy to attach, and running it again after the permission is added completes the rest.

## Replaceable

Cognito is what signs people in for the time being. The services of this repository must not be bound to it: each keys its data by a user id of our own, reads the roles of an account and whether its session passed a second factor through one shared reading, and is told which issuer of tokens it trusts by config. Replacing Cognito with an external identity service (Clerk, Auth0) must be a change of this sub-project and of config, and of no service's logic. Where the seams are, and what a replacement has to bring: `auth_cognito_impl.md#another-identity-provider`.

## Signing in through the hosted UI

Beside the form inside a page, the pool keeps the hosted login of Cognito for clients that use a redirect (app client `web`).

```text
app.example.com
    │
    │ redirect
    ▼
auth.example.com/oauth2/authorize
    │
    ▼
Cognito login
    │
    │ redirect_uri
    ▼
app.example.com/callback
```

```text
Cognito User Pool
├─ Users
├─ Groups
├─ App Client
│  └─ Frontend uses it for OAuth/OIDC login
└─ Domain
   └─ provide endpoints such as /authorize /token /logout

API Gateway
├─ JWT Authorizer
│  ├─ issuer   → Cognito User Pool
│  └─ audience → App Client
└─ Routes
   └─ /api/* → Lambda
```

## How a web application is served

API structure.

```text
Public URLs
├─ app.example.com
│  └─ CloudFront Distribution
│     ├─ /*        → S3
│     │              └─ HTML / JS / CSS
│     │
│     └─ /api/*    → API Gateway
│                    └─ Route → Lambda
│
└─ auth.example.com
   └─ Cognito User Pool Domain
      ├─ /oauth2/authorize
      ├─ /oauth2/token
      ├─ /login
      └─ /logout
```

API call process.

```text
Browser
├─ https://app.example.com/*
│      → CloudFront → S3
│
├─ https://auth.example.com/oauth2/authorize
│      → Cognito Managed Login
│
└─ https://app.example.com/api/*
       → CloudFront → API Gateway → Lambda
```
