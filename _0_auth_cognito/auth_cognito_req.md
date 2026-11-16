# Requirement of the Auth Backend (`_0_auth_cognito`)

This sub-project is the AWS side of signing in and of accounts: one Cognito user pool, a user table of our own, and an account service. Every other sub-project with an http api relies on it (its jwt authorizer points at the pool, its lambda resolves a token to a user of the user table).

How it is built is in `auth_cognito_impl.md`.

## The contract with the page

What a browser page may rely on is fixed in the **auth contract** of react-doc:

`@react-doc/package/aws-utils/doc/auth-contract.md`

That document is the source of truth, and this sub-project is implemented to answer it, never the other way round. It covers:

- **Signing in inside the page**: the page calls the public json api of the user pool itself (no redirect, no hosted page). This asks of the pool: MFA `OPTIONAL` with authenticator apps, accounts created by an administrator only; and of the app client the page uses (`doc`): no secret, password / SRP / refresh sign-in, token revocation, user existence errors hidden.
- **The account service**: every route, argument and answer, through which an **account admin** (a user in the group `account-admin` with MFA turned on) issues, changes, disables and deletes accounts, and a person without an account sends a request for one.
- **Who is who**: root user, deploy user, account service role, account admin, user.
- **First use** by the owner of a deployment.

A change of what the page and the backend promise each other is made in the contract first, then here.

## User model

- A **user** is a person as our services know it: a user id of our own, mapped to one or more identities in auth systems. Services key their data by the user id.
- A **group** of the user pool is a grant. A token carries the groups of its user, and each service decides from them what the user may do.
- Nobody can create an account for themselves. Accounts are issued by the ensure script (the first ones, from config) and by an account admin (through the account service).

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

Then the user table with the rows of the configured users, then the account service. After ensuring, the script prints the values a page needs for an auth provider (`region`, `userPoolId`, `clientId`, `accountApiUrl`).

The deploy user holds limited permissions. A denied call must not be worked around: the script reports it with the IAM policy to attach, and running it again after the permission is added completes the rest.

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
