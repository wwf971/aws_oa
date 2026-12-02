<!-- The contract of the share service: temporary download pages, each a CloudFront distribution of its own, published from a drive by the person signed in and readable by anyone holding the link. This document is the source of truth; the AWS side (ensure_architect.py, backend/ of this sub-project) is written to answer it. It never reaches the storage service of aws-utils: the page reads the bytes and hands them over. Parent document: README.md. -->

# Share Contract: Temporary Download Pages

A **temporary page** is a page anyone holding its link can open, without signing in, to download what a person chose to put there: one or more groups of a drive, shown as the drive shows them. Each one is served by a CloudFront distribution of its own, so its address is a random `https://d….cloudfront.net/` that tells nothing, and revoking it takes that address away.

The **share service** makes, lists and revokes them. It is a backend of its own, with resources of its own prefix: it never calls the storage service of aws-utils and is never called by it. The page in between does the carrying: it reads the bytes from the storage service as the person signed in, as it does for a download, and sends them to the share service as they are kept, encrypted where they were uploaded encrypted.

```text
the page of a drive (signed in)                                  the share service (AWS, its own prefix)
  the mode "share"                                                 API Gateway (http api, jwt authorizer)
    1. reads the groups and the bytes      the storage service         │
       of the drive                  ◄──── (aws-utils, unchanged)       ▼
    2. POST /share/create  ─────────────────────────────────────►  Lambda ──► S3 {prefix}--share
         { title, fileList }  ◄── signed PUT urls                      │          share/{shareId}/…
    3. PUT every file (share.json, ciphers, bytes) ─────────────────────┼──────►   (straight to S3)
    4. POST /share/publish ─────────────────────────────────────►      └─► CloudFront: a distribution
         ◄── { share: url, state deploying }                              per share, its origin
    5. GET /share/get until ready                                         share/{shareId}/ of the bucket

anyone with the link
  https://d….cloudfront.net/   ──►  index.html (the share page) ──► share.json, cipher/…, data/…
                                     shows the groups; decrypts a download in the browser
```

## The concepts

- **A share** is one temporary page: an id (ms_48), a title, the files it serves, a distribution, a state.
- **Its files** are what the page sends: `share.json` (what the page shows, [below](#the-files-of-a-share)), the ciphers needed to decrypt (`cipher/{id}.js`), and the bytes (`data/{name}`). The service does not read them; it checks that each arrived with the size announced.
- **The share page** is the page every share serves as `index.html`: the same for all of them, kept by the service (`template/index.html`, placed by `ensure_frontend.py`). A client never sends html: only data files, typed by the service, so a share cannot be used to serve a page of someone's own making.
- **An account** is the person a token stands for, known by its user id (the user table of `_0_auth_cognito`), as for every service of the repository. A share belongs to one account; another account does not see it.

## Requests

- **Where.** `{url}{route}`, the url of the http api (`config_gen.yaml`, `share.api_endpoint`). Reads are `GET` with a query string, writes `POST` with a json body.
- **Who.** `Authorization: Bearer {access token}` of a session of the user pool of `_0_auth_cognito`. Only `GET /status` is answered without one. The token must carry the group `asset-service` (config `group_access`); without it `-8`, `data.reason: groupRequired`.
- **Answer.** Always `{ code, message, data }` and nothing else at the top level, as every service of the repository answers (`/doc/aws_oa.md#implementation-preference`).
- **Time zone.** A write may say `timeZone: "+09"`: the times written into the share are then in that zone, else `+00`. Format `20261020_18495741+09`.
- **CORS.** Any origin, methods `GET`, `POST`, `OPTIONS`, headers `authorization`, `content-type`. The bucket allows `PUT` from any origin for the signed urls.

| code | http | means |
| --- | --- | --- |
| `0` | 200 | done |
| `-1` | 400 | a bad request: a missing argument, a path out of the grammar, a share in a state that does not allow it |
| `-1` | 500 | the service failed |
| `-3` | 404 | no such share (of this account), no such route |
| `-7` | 401 | no token, or one the service does not accept; `data.reason: mfaSignInRequired` for a session of an account that must use MFA and began before it could (the auth contract of aws-utils) |
| `-8` | 403 | the account is disabled, lacks the group, or must use MFA and has no authenticator app on: `data.reason` `accountDisabled`, `groupRequired`, `mfaSetupRequired` |
| `-10` | 413 | over a limit; `data.limit` names it |

What AWS answers itself (a 401 of the authorizer, a 429, a 413, a 5xx) is read by its status, as for the storage service.

## The routes

```text
GET  /status                     no token   { service: "asset-share", contractVersion: 1,
                                              auth: { kind: "cognito", region, userPoolId, clientIdList },
                                              groupRequired, limit: { fileCountMax, fileSizeMax, shareSizeMax, shareCountMax } }
GET  /account                               { userId, name, groupList, limit, usage: { shareCount, size } }
GET  /share/list                            { shareList: [share] }     newest first, each state brought up to date
GET  /share/get       shareId               { share }                  its state brought up to date
POST /share/create    { title, fileList: [{ path, size }] }
                                            { share, uploadList: [{ path, url, method: "PUT", headerMap, timeExpire }] }
POST /share/upload    { shareId, pathList } { uploadList }             new urls for files of a share being uploaded
POST /share/publish   { shareId }           { share }                  every file there with its size -> the page,
                                                                       the distribution; state deploying
POST /share/revoke    { shareId }           { share }                  files removed, distribution disabled; revoking
POST /share/remove    { shareId }           {}                         a revoked share forgotten

share = { shareId, title, state, url, domain, distributionId, fileCount, size, timeCreated, timePublished, timeRevoked, message }
```

**The states of a share.**

```text
uploading    made by share/create: its files may be PUT; nothing is served
deploying    published: the distribution exists and is being deployed by CloudFront (a few minutes); url is known
ready        CloudFront says it is deployed: the link works
revoking     revoked: its files are gone at once (nothing is served from then on), its distribution is disabled
             and is being deployed so
revoked      the distribution is deleted. the share stays listed until share/remove
failed       a step of AWS failed; message says which. share/revoke cleans it up as for any other state
```

- **A state is brought up to date when it is read.** `share/get` and `share/list` ask CloudFront about a share that is `deploying` or `revoking`, and take the next step where it is due: `deploying` becomes `ready` once the distribution is deployed; a disabled distribution that is deployed is deleted, and the share becomes `revoked`. Nothing runs between two requests, so a revoked share is `revoking` until someone lists the shares again; its files were removed when it was revoked.
- **`share/create`** checks the paths and the sizes against the limits, writes the share (`uploading`), and answers a signed PUT url per file, signed for that size and for the content type the service gives the path. A path named twice, or one out of the grammar, is `-1`.
- **`share/upload`** signs again what expired before it was sent (`uploading` only).
- **`share/publish`** (`uploading` only) checks every announced file is in the bucket with its size (`-1` naming the first missing one), copies the share page to `index.html`, creates the distribution, and answers `deploying` with the url.
- **`share/revoke`** is accepted in every state but `revoked`; a second one while `revoking` answers the share as it is.
- **`share/remove`** is refused (`-1`) unless the share is `revoked` (or `uploading`, which is then revoked and removed at once).

**Paths of the files.**

```text
share.json                  application/json             what the page shows
cipher/{name}.js            text/plain; charset=utf-8    the source of a cipher (fetched as text, never run as a script by the browser)
data/{name}                 application/octet-stream     bytes
name = [A-Za-z0-9][A-Za-z0-9._-]{0,127}
```

`index.html` and everything else is refused: the page is the service's. Every file is served with `X-Content-Type-Options: nosniff`, so a data file is downloaded, never rendered.

| `limit` | default | passed: `-10` |
| --- | --- | --- |
| `fileCountMax` | 2000 | the files of one share |
| `fileSizeMax` | 1 GB | one file |
| `shareSizeMax` | 2 GB | the files of one share together |
| `shareCountMax` | 10 | the shares of an account that are not revoked |

## The files of a share

`share.json` is written by the page that publishes and read by the share page; the service never parses it. Its form is the package's ([Temporary pages](README.md#temporary-pages)):

```json
{
  "version": 1,
  "title": "Photos for Hanako",
  "timeCreated": "20261116_21000000+09",
  "rootList": ["group-1"],
  "groupList": [{ "key": "group-1", "name": "Photos", "description": "", "memberList": ["file-3", "group-2"] }],
  "entryList": [{ "key": "file-3", "kind": "file", "name": "beach.jpg", "descriptor": { "...": "as the drive keeps it" } }],
  "dataList": [{ "key": "blob-7", "path": "data/blob-7", "size": 123456 }],
  "cipherList": [{ "id": "aes-gcm-password", "name": "AES-256-GCM, password", "path": "cipher/aes-gcm-password.js" }]
}
```

## On AWS

```text
S3 {prefix}--share        private; read by CloudFront only (origin access control)
  template/index.html                the share page
  share/{shareId}/index.html         a copy of it, made at publish
  share/{shareId}/share.json, cipher/…, data/…    the files of the share
  record/{userId}/{shareId}.json     the share itself (never under share/, so never served)
CloudFront, one distribution per share
  origin        the bucket, origin path /share/{shareId}, origin access control {prefix}--oac
  comment       {prefix}--share-{shareId}; tags name-prefix, share-id, user-id
  behavior      CachingOptimized, redirect to https, SecurityHeadersPolicy (nosniff); default root object index.html
Lambda {prefix}--api, http api {prefix}--api (jwt authorizer on the user pool, every app client of _0_auth_cognito)
```

How it is made, the role of the function and the policy of the deploying user are in [the implementation document](../asset_service_impl.md).
