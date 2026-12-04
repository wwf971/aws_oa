<!-- The implementation design of the AWS side of the doc page asset service: the share service (temporary download pages, a CloudFront distribution per page; the public links of a canvas, a row and at most a schedule per link, read and written through the peer door of the storage service) and the hosting of the site (one statically built page). What it is made of, how a request is authorized and kept inside its account, the bucket and its keys, the life of a distribution, the public links, the site, the readings taken where the contract left a choice, the scripts, the costs, the role of the lambda, the IAM policy of the deploying user. What the service must answer is @react-doc-apps/file-transfer/doc/share-contract.md and link-contract.md there: the package asset-service, the pages and their scripts, are react-doc-apps/file-transfer, outside this repository (#the-package). The old web drive of this sub-project is legacy/ (its own prefix and document). -->

# Doc Page Asset Service Implementation

The share service answers the share contract (`@react-doc-apps/file-transfer/doc/share-contract.md`): a page signed in to the user pool makes a **share**, a temporary page anyone holding its link can open without signing in, served by a CloudFront distribution of its own. Beside it the sub-project hosts **the site**, one page built by react-doc, on a distribution of its own. This document says how both are built. What the service must answer is in the contract and is not repeated here.

```text
the page of a drive (browser, signed in)
   │  https + cors, Authorization: Bearer {access token}
   ▼
API Gateway (http api)  {prefix}--api      checks the token (jwt authorizer on the user pool of _0_auth_cognito),
   │                                       answers the cors preflight, limits the request rate
   ▼
Lambda  {prefix}--api                      the routes of the contract (backend/); never waits for cloudfront
   │            │                  │
   ▼            ▼                  ▼
DynamoDB      S3 {prefix}--share   CloudFront: one distribution per share, made / disabled / deleted at run time
user table      record/{userId}/…       origin  {prefix}--share, origin path /share/{shareId}
(of _0_auth     template/index.html     through the origin access control {prefix}--oac
 _cognito)      share/{shareId}/…  ◄── the page PUTs the files here directly, by signed urls

anyone with the link:   https://d….cloudfront.net/  ──►  share/{shareId}/index.html, share.json, cipher/…, data/…

the site:   https://d….cloudfront.net/ (distribution {prefix}--site)  ──►  S3 {prefix}--site  index.html
```

For a temporary page the share service never reaches the storage service (`_doc_page_storage`): the page in between reads the bytes there as the person signed in and hands them to this service. The **public links of a canvas** (`@react-doc-apps/file-transfer/doc/link-contract.md`) are the other way round: nothing is copied, and the service reads and writes the canvas at the storage service, as its owner, for whoever holds the link: [Public links](#public-links).

Nothing runs while nobody asks, and nothing has a fixed fee ([Costs](#costs)).

## The concepts on AWS

| concept of the contract | where it is |
| --- | --- |
| the service | one http api, one lambda, one bucket, one origin access control, all named `{prefix}--…` |
| an account | a user id of the user table of `_0_auth_cognito`, found from the token (`aws_utils/user_identity_util.py`); its profile row says whether it is disabled and whether it must use MFA |
| a share | one json object, `record/{userId}/{shareId}.json` of the share bucket |
| its files | the objects `share/{shareId}/{path}`; with `index.html`, a copy of the share page, once published |
| the share page | `template/index.html`, placed by `ensure_frontend.py` |
| its distribution | a CloudFront distribution, comment `{prefix}--share-{shareId}`, tags `name-prefix`, `share-id`, `user-id` |
| the site | the bucket `{prefix}--site` (`index.html`) and the distribution of comment `{prefix}--site` |
| a public link | rows of the table `{prefix}--link`; a schedule `{prefix}--link-{linkId}` of the group `{prefix}--link-expire` while it has an end to come |
| the link page | `link-page/index.html` of the share bucket, served by the one distribution of comment `{prefix}--link` |

The code is split so that the routes and the states need no AWS:

```text
backend/lambda_function.py     the door: event of api gateway -> request -> http response; /link/… and /v/… go to
                               the link service, an event { kind: linkExpire } too
backend/share_service.py       every route, the states of a share; reads and writes through two small interfaces
backend/share_s3.py            the bucket: head, list, json get / put, copy, delete, signed PUT urls (thin)
backend/share_cloudfront.py    a distribution: create, get, disable, delete, invalidate (thin); its one form is
                               distribution_config_build of aws_utils (distribution_config_util.py, zipped in), which
                               ensure_architect.py makes the site with too
backend/link_service.py        the public links: the owner's routes, the visitor door, the event of a schedule; over
                               three small interfaces
backend/link_scope.py          what lies on a canvas, and what a write may make of it: pure (yaml in, sets out)
backend/link_db.py             the link table: get, put with a condition, delete, query, the index user (thin)
backend/link_peer.py           the peer door of the storage service: its function invoked with { kind: peer } (thin)
backend/link_scheduler.py      a schedule of a link: set, delete (thin); SchedulerNone where the group is not made
```

`share_service.py` only knows the two interfaces, so the same service runs on in-memory stand-ins in the local test (`test_memory.py`), where the minutes of CloudFront are a call. The lambda is zipped with three standalone modules of `aws_utils` (`id_util.py`, `user_identity_util.py`, `time_text_util.py`).

## A request

```text
a request arrives at api gateway
  -> OPTIONS (the cors preflight)        answered by api gateway itself
  -> GET /status                         a route without an authorizer -> the lambda
  -> any other GET or POST               the jwt authorizer: the token is signed by the user pool, not
                                         expired, and its client_id is one of the app clients of the pool
       -> refused: 401 by api gateway, the lambda never runs
  -> the lambda: ShareService.request()
       -> the route                      none: -3
       -> the group                      the token carries the group of the config (group_access); else -8 groupRequired
       -> the user                       token subject -> user id (user table; a person it does not know yet is
                                         added), its profile row read for this request; status not active:
                                         -8 accountDisabled
       -> MFA, when the account must     (the profile row and the auth_time of the token; the rule of the auth
          use it                         contract, aws_utils user_identity_util.mfa_refusal_get) no authenticator
                                         app on: -8 mfaSetupRequired; the session signed in before the requirement
                                         or before the app was turned on: -7 mfaSignInRequired
       -> the share                      record/{userId}/{shareId}.json
```

**How a request is kept inside its account.** A share is never looked up by its id alone: its record is read at `record/{userId}/{shareId}.json`, the user id taken from the token. A share id of another account names no object, and the answer is `-3`, as for an id that never existed. The files of a share are reached only through its record.

**An account that must use MFA.** An account admin may require MFA of an account through the account service of `_0_auth_cognito`, which writes it into the profile row of the user table (`mfa_required`, `mfa_required_time`, and `mfa_enabled_time`, since when it has seen the authenticator app turned on, absent while it is off: `/_0_auth_cognito/auth_cognito_impl.md#an-account-that-must-use-mfa`). This service only reads them: the lambda keeps the user id of an identity for a few minutes, never the profile, so a session of before the requirement is refused at its very next request although its token is good for an hour. The rule itself is the one function every service of ours calls, so the account service, this service and the share service answer a session alike.

All app clients listed in `_0_auth_cognito/config_gen.yaml` are accepted (the audience list of the authorizer, `clientIdList` of `/status`); after a client is added there, `ensure_architect.py` is run again.

## The bucket

One private bucket, `{prefix}--share` (every public access blocked, versioning off), reached by the lambda, by the browser through signed urls, and by CloudFront for `share/` only.

```text
template/index.html                 the share page (text/html; charset=utf-8, no-cache), placed by ensure_frontend.py
record/{userId}/{shareId}.json      a share: { shareId, userId, title, state, fileList: [{ path, size }], size,
                                    distributionId, domain, timeCreatedMs, timeCreated, timePublished,
                                    timeRevoked, message }
share/{shareId}/share.json          the files of a share, PUT by the page          application/json
share/{shareId}/cipher/{name}.js                                                    text/plain; charset=utf-8
share/{shareId}/data/{name}                                                         application/octet-stream
share/{shareId}/index.html          the copy of the share page made at publish
```

- **The policy** lets `cloudfront.amazonaws.com` `s3:GetObject` on `share/*` only, for a distribution of this account (`AWS:SourceAccount`, and `AWS:SourceArn` like `arn:aws:cloudfront::{account}:distribution/*`): the distribution of a share is made at run time, so its arn cannot be named in advance. The origin path of each distribution is the folder of its share, so a distribution reaches nothing else; `record/` and `template/` are never served.
- **CORS**: `PUT`, `GET`, `HEAD` from any origin, so a page sends the files through the signed urls.
- **Lifecycle**: an unfinished multipart upload is removed after a day. Nothing else expires: a share stays until it is revoked and removed.
- **The signed PUT url** is signed (signature version 4) for exactly the size announced in `share/create` and for the type the contract gives the path; S3 itself refuses another body (`403`). So no file passes `fileSizeMax`, and a share never holds html: the only page it serves is the copy of the service's.
- **The name**: a bucket name may hold `--`, not `_`, which the time stamp of a test prefix has: the bucket of a test stack writes it as `-`, and every bucket is tagged `name-prefix` with its exact prefix.

**Listing.** `share/list`, `account` and the count of `share/create` list `record/{userId}/` and read each record (eight at a time). An account holds few shares (`shareCountMax` that are not revoked, plus the revoked ones not removed yet), so no index is kept.

## The life of a distribution

```text
share/create      the record (uploading); a signed PUT url per file
share/publish     every announced file is listed under share/{shareId}/ with its size   (-1 naming the first missing)
                  -> template/index.html is there                                         (else -1, http 500: not placed)
                  -> s3 copies it to share/{shareId}/index.html
                  -> CreateDistributionWithTags                                           (returns at once; a failure: failed)
                       origin       the share bucket, origin path /share/{shareId}, origin access control {prefix}--oac
                       behavior     GET, HEAD; CachingOptimized; redirect-to-https; SecurityHeadersPolicy (nosniff)
                       root object  index.html
                       comment      {prefix}--share-{shareId}  (also its CallerReference: a repeated create answers the same one)
                       tags         name-prefix, share-id, user-id;  price class of the config
                  -> deploying, with the url https://{domain}/
share/get, list   deploying: GetDistribution; Status Deployed -> ready
share/revoke      the objects share/{shareId}/ are deleted (nothing is served from the origin from then on)
                  -> UpdateDistribution with Enabled false, CreateInvalidation /*  (the edges forget their copies)
                  -> revoking                    (no distribution yet, uploading or failed before it: revoked at once)
share/get, list   revoking: GetDistribution; off and Deployed -> DeleteDistribution with its ETag -> revoked
share/remove      the record goes (revoked; uploading is revoked and removed at once)
```

- **The lambda never waits for CloudFront.** A distribution takes minutes to deploy, the lambda has 29 seconds. Every step returns at once; the next one is taken when the share is read again, as the contract says.
- **`failed`** is the state of a share whose step of AWS failed: creating the distribution (publish), disabling it (revoke), deleting it (a read). The request that met the failure answers `-1` with http 500 and `data.share` in the failed state; `message` says which step and the code of AWS. A read that meets a failure answers the failed share. `share/revoke` takes a failed share up again like any other.
- **What is not a failure**: CloudFront not answering a read (a throttle): the state stays and is asked again next time; a deletion refused because the distribution changed meanwhile or is not deployed yet: still `revoking`; a distribution turned on again outside the service: disabled again; an invalidation refused: still `revoking`, with a message (the distribution goes off all the same).
- **A distribution deleted outside the service** makes a `deploying` share `failed` ("the distribution is gone") and a `revoking` one `revoked`.
- **A distribution left behind** (a lambda that stopped between creating it and writing the record) is found by its comment and removed by `ensure_architect.py --delete all`.
- **The share page** of a share is the copy made when it was published: placing a new one reaches the shares published from then on.

## Public links

What the service must answer is `@react-doc-apps/file-transfer/doc/link-contract.md`. A link is a grant: one canvas of one drive, read or written by whoever holds its token, until a time or without end. Nothing of the canvas is copied and no AWS resource is made per link, so issuing, changing and revoking one take one request.

```text
the owner (signed in)                         a visitor (the link page, no account)
  /link/create, set, revoke, remove             /v/…  Authorization: Bearer {token}     no authorizer at api gateway
     │ jwt authorizer                              │
     ▼                                             ▼
  LinkService.request()                         LinkService.request_visit()
     the account: one of the groups of            token -> sha256 -> token#{hash} -> link#{linkId}
     share.link.cognito.group_access_list,        revoked, or its time passed: -8, at every request
     active, the MFA rule                         permission read, a write: -8 readOnly
     the row link#{linkId} of this account        the scope of the canvas (link_scope.py)
     a schedule at its end (link_scheduler)       the route, asked of the storage service at its peer door
                                                  as the owner, for what the scope lets through
EventBridge Scheduler, at the end of a link ──► { kind: linkExpire, linkId, timeExpireMs } ──► expire_event():
                                                  expired written into the history, when it still ends then
```

**The table** `{prefix}--link` (billed per request; PK `pk`, SK `sk`; time to live on `ttl`):

```text
pk link#{linkId}    sk link           the link: linkId, userId, token, space, partitionId, ownerRef, partition, canvas,
                                      permission, timeExpireMs (null: no end), timeExpireZone,
                                      stateHistory [{ state, timeMs, zoneMin, why }], timeCreatedMs, timeChangedMs, revision
pk token#{sha256}   sk token          linkId: the link of a token (the token itself is in no key)
pk link#{linkId}    sk made#{key}     a blob made, or let go of, through the link: key, itemId, ttl
pk link#{linkId}    sk upload#{id}    an upload in parts begun through the link: uploadId, ttl
index user          userId (hash), timeCreatedMs (range), keys only: the links of an account, newest first
```

- **Only the link row has the keys of the index**, so the index holds links and nothing else; the rows are read from the table after it (two requests, as `/doc/aws_oa.md` prefers).
- **A link row is rewritten on its `revision`** (a put on the condition that it is the one read): the schedule and a request of the owner writing at the same moment do not lose one another; the loser reads again (`row_change`).
- **The state is its history**: the latest entry is the state, and a time that has passed makes a link expired at every read whatever the history says (`state_now_get`); the history is caught up by the schedule, or when the link is next written (`expiry_settle`: the entry carries the time the link ended at, not the time it was noticed).
- **`linkCountMax`** counts the links whose history does not end in `revoked`; it is read, not locked, as the count of shares is.

**The scope of a canvas** is computed from the owner's partition for every request of the door (`link_scope.scope_build`): the index of the partition (`partition/get` at the peer door) gives the records and the hash of every head, and the yaml of every holder, card, upload and line is read (`item/get/list`, 50 a request) and parsed. The warm function keeps what it parsed by `(itemId, hash)` and the index with its scope by `(account, partition, canvas)`: it asks the storage service with the revision it last read, so a partition nobody wrote into costs **one small request** (`isSame`), which is what makes a link page asking every few seconds cheap. A write is checked against the scope as it is at that moment (`create_check`, `update_check`), then handed on; the storage service applies its own rules after (the hash of the head, the limits, the form of an item).

- **What the door hands on** of a visitor's write is a fixed list of arguments; the key of a new record is drawn by the door (`id_util.id_generate`), the owner of a new item is the owner's drive, the space and the partition are the link's. A visitor never names a space, a partition, an owner or a key that reaches the storage service.
- **Sealed things** (a holder of kind `tunnel` or `otp`, an upload whose yaml has `cipher`, `tunnel` or `otp`) are of the scope and are written through the door as any other. They are encrypted in the browser and no key reaches a server, so the service has nothing to keep from a visitor: it reads where a thing lies (`canvas`, `holder`, `card`) and the blobs it names, and hands the bytes on as they are kept. The scope rules have one line about sealing: the yaml of a card has none of those three keys.
- **Blobs** are in the scope while an upload of the scope names them. Between being made and being named, and between the removal of their upload and their own, the door remembers them (`made#` rows, removed by time to live): they are answered in the index and may be read and removed by the link, nothing else.
- **As the link page names it**: the drive of the link page is an object of its own, the same for every link (`config_gen.yaml` `link_page.drive_object_id`, made once by `ensure_architect.py`). The door answers the partition under that reference and the name `cloud` and writes it into `owner.ref` of what it answers; `eventList` is left out of every item.
- **The owner of a link not served** (disabled, gone), a canvas removed, a drive deleted: `-8 linkUnavailable`, at the request that meets it; the link itself stays and is read by `/v/link`.

**The peer door of the storage service** (`/_doc_page_storage/doc_page_storage_impl.md#the-peer-door`) is its function invoked with `{ kind: "peer", userId, method, path, args, timeZone?, clientInstanceId? }` (`link_peer.StoragePeer`); the role of this function may invoke it (`lambda:InvokeFunction` on that one function), and nothing else of the storage service is touched: no table, no bucket. The client instance a visitor's page names is handed on, so the owner's page hears of a visitor's write through its notification channel with an actor that is not its own. An answer larger than an invocation carries (6 MB: the index of a very large partition) is a failure of the request.

**The schedules.** `link_scheduler.Scheduler` keeps one schedule per link with an end to come: `at(…)` the second after it, target this function with the role `{prefix}--scheduler-role`, `ActionAfterCompletion: DELETE`. `ensure_architect.py` makes the group and the role; the function's role may create, update, delete and read schedules of that group only, and pass that one role to the scheduler only. **A deployment whose group is not made** (the step denied to the deploying user) is told of no scheduler (`config_gen.yaml` `share.is_link_scheduled: false`) and serves its links all the same: a link expires by the clock.

**The link page** is one page for every link: the doc page `script-page/link-page.mjs` of the package makes (its drive reached through the visitor door, with the ids of `config_gen.yaml` `link_page`, handed over by `page_backend.py`), built by react-doc as one html file, `link-page/index.html` of the share bucket, served by the distribution of comment `{prefix}--link` (origin path `/link-page`; the bucket policy lets that one distribution read `link-page/*`). `ensure_frontend.py --link-page` makes, builds and places it, then invalidates `/*`. The file is some 24 MB, more than CloudFront compresses by itself (10 MB), so it is kept gzipped at the bucket (`Content-Encoding: gzip`, about 7 MB; the same page compresses to the same bytes, so an unchanged one is not written again). Its url is `share.link_url` of `config_gen.yaml`; a link is `{link_url}?link={token}`.

**PyYAML** is the one package the function needs beyond its runtime: installed for the platform of lambda into `generated/lambda-dep` (`aws_utils` `dep_dir_ensure`) and zipped in.

## The site

One page, built by react-doc as a single html file (`react-doc build --out page.html`), is `index.html` of the private bucket `{prefix}--site`, served by the distribution of comment `{prefix}--site`: the same form as a share (`distribution_config_build`), with the root of the bucket as its origin. Its bucket policy lets that one distribution read it (`AWS:SourceArn` is its arn). `ensure_frontend.py --site` builds and places it, and makes an invalidation of `/` and `/index.html` when it changed: the page is the doc page of the deployment, made for the build in a temporary folder of the package and removed after (`site_page.py`, `@react-doc-apps/file-transfer/doc/README.md#a-drive-in-the-cloud`). Its url is `share.site_url` of `config_gen.yaml`; the ids of the page's objects are the package's (`page-id.yaml` `sitePage`).

## Readings of the contract

Where the contract left a choice, the reading taken is listed here.

- **Absent values of a share** are `null`: `url`, `domain`, `distributionId` before publish, `timePublished`, `timeRevoked`. `message` is `""` when there is nothing to say.
- **A failed step answers `-1` with http 500 and `data.share`**, the share in the state `failed`, its `message` the same as the answer's. A read never fails for it: it answers the failed share.
- **`groupRequired` of `/status`** is the name of the group (`""` when the config asks for none).
- **`usage` of `/account`** counts the shares that are not revoked and the sizes of their files: what `shareCountMax` counts.
- **`share/publish` without the share page placed** answers `-1` with http 500 (the service is not ready, the request is right); the share stays `uploading`. A file of another size than announced is `-1` too, naming it, and both refusals carry `data.path`.
- **`share/upload`** names paths of the share only (`-1` for another one); a path named twice is signed once; an empty `pathList` answers no url.
- **`share/revoke` of an uploading share** (or a failed one without distribution) is `revoked` at once: there is no distribution to wait for.
- **`timeRevoked`** is the time of the revoke; the deletion of the distribution, later, writes no time.
- **A title** is a text of at most 200 characters (`""` is one); **`fileList`** may be empty. `share.json` is not required: the service never reads the files.
- **Limits are checked in order**: the number of files, then each path (grammar, named twice), each size (a whole number, then `fileSizeMax`), the sum, the count of shares.
- **The count of shares** is read, not locked: two creates at the same moment may pass `shareCountMax` by one. A share id is an ms_48 id; it is drawn again when the account has one of it, and two accounts drawing the same one in the same millisecond (1 in 65536) is not guarded against.
- **Two requests on one share at once**: the record is written last-writer-wins; every step is one CloudFront call that can be taken twice (a disable of a disabled distribution, a delete of a deleted one), so the state is right again on the next read.

## One response format

Every response the code of the service produces is one json object `{ code, message, data }`, as for every service of the repository; `ShareService.request()` is the only place an answer is made, and `lambda_handler()` holds a second catch-all around it (the service is made inside it, so a missing environment variable is answered in the format too).

```text
a route answered                 200  { code: 0, data }
a refusal                        the http status of the code   -1 400, -3 404, -7 401, -8 403, -10 413
an unknown route                 404  { code: -3, message }
a failed step of aws             500  { code: -1, message, data: { share } }
anything nobody foresaw          500  { code: -1, message: "the service failed: {error type}" }   the trace goes to the log
a body that is not json          400  { code: -1, message }
```

### What AWS answers itself

| http | body | when | to be read as |
| --- | --- | --- | --- |
| 401 | `{ "message": "Unauthorized" }` | the jwt authorizer: no token, a token that is expired, not of the user pool, or of a client the service does not list | `-7` |
| 429 | `{ "message": "Too Many Requests" }` | the request rate limit of the api (`throttle`: 10 a second, 20 at once) | `-10` |
| 404 | `{ "message": "Not Found" }` | a method the api has no route for (anything but `GET`, `POST`, `OPTIONS`) | `-1` |
| 413 | `{ "message": "Request Entity Too Large" }` | a body larger than api gateway and lambda take (6 MB) | `-10` |
| 500, 502, 503, 504 | `{ "message": "Internal Server Error" }` or alike | the lambda could not be run or did not answer | `-1` |
| 204 | none | the cors preflight | |

The signed urls are S3's own: a `PUT` of another size or type than signed, or an expired url, is answered `403` with an xml body. A share page asks for a path the share does not hold: CloudFront answers S3's `403` (CloudFront may not list the bucket).

## Scripts

Everything the service has on AWS is made, changed and removed by the scripts of this folder, never by hand; the temp stack of the test is made by the same functions as the real one, and the distributions of the shares by the lambda.

```text
ensure_architect.py                 the stack: share bucket (cors, lifecycle, tag) -> site bucket -> origin access control
                                    -> the public links (link table with its index and time to live, the distribution of
                                    the link page, schedule group, scheduler role) -> share bucket policy -> role ->
                                    lambda (PyYAML packed) -> http api (cors, authorizer, routes, the visitor door
                                    without it, rate limit) -> site distribution -> site bucket policy; saves
                                    config_gen.yaml (share: ..., and link_page: the ids of the link page, made once).
                                    reads ../_doc_page_storage/config_gen.yaml (its function): run that ensure first
ensure_architect.py --delete all    removes all of it (typed confirm-YYYYMMDD), every share distribution found by its comment
                                    {prefix}--share-* too: each is disabled, then deleted once CloudFront has deployed that
                                    (the script waits, up to 30 minutes); the link table, the schedule group with its
                                    schedules, the scheduler role, the link distribution; --assume-prefix for an old prefix
ensure_frontend.py                  builds share-page/ of the package (react-doc build) -> template/index.html;  --template-file x.html instead
ensure_frontend.py --refresh-shares also into share/{shareId}/index.html of every share still served (ready, deploying), then an invalidation of each
ensure_frontend.py --site           the doc page of the deployment, made in generated/run-* of the package (site_page.py), built ->
                                    index.html of the site, then an invalidation; the folder removed.  --site <dir> another
                                    doc page;  --site-file x.html
ensure_frontend.py --link-page      the link page: made by script-page/link-page.mjs of the package in generated/run-*, built ->
                                    link-page/index.html of the share bucket, then an invalidation of /*; the folder
                                    removed.  --link-page-file x.html
publish_gh_pages.py                 the same page, made the same way, on the GitHub Pages of the repository: the branch gh-pages,
                                    one commit replaced at each publish; --pages-enable turns Pages on (gh cli). no aws change
drive_write.py legacy|upload|share  writes into the drive of an account as the owner of the deployment: the storage service and
                                    this service asked through their own functions with the account's identity (its sub and
                                    groups, read from the pool), past the authorizer, so their every rule applies. legacy: the
                                    former web drive (legacy/) into the drive, folders as groups; upload: an upload made by
                                    script-page/upload-prepare.mjs of the package; share: a temporary page of a group
                                    (@react-doc-apps/file-transfer/doc/README.md#writing-into-a-drive-from-outside-the-page)
page_backend.py --out FILE          the backend a page of the package is made with (its --backend): the auth provider,
                                    the storage service, this service, the ids of the link page; read from the
                                    config_gen.yaml of the three. site_page.py, ensure_frontend.py --link-page,
                                    /_doc_page_deploy/product_transfer_make.py and launch-dev file-transfer write it so
check_deploy.py                     the deployed stack, read only: what the api and the site answer over https (status,
                                    cors, 401, the page, the security headers, http -> https; the visitor door without
                                    a token and with one no link has; the link page), and every resource held against
                                    what the ensure script would make, the form of every share distribution included,
                                    the link table, the schedule group, the scheduler role, the link distribution
test.py                             (local) the contract on in-memory stand-ins: every route, every state, the refusals,
                                    a failing step of aws, cloudfront in states the service did not make; then the link
                                    contract (test_link.py): the link service on in-memory stand-ins of its table and
                                    scheduler, over the REAL storage service of /_doc_page_storage in memory, through its
                                    peer door: who may issue, the scope of a canvas, every write and every refusal of the
                                    door, uploads, a validity by the clock and by the event of a schedule, restoring,
                                    revoking, removing, the count, what is gone, a deployment without the schedule group
test.py link                        the links of the DEPLOYED service over https: a throwaway account of the pool keeps a
                                    small drive at the storage service, issues a link, the visitor door is read and
                                    written without an account, a validity of a minute is waited for; the account, its
                                    links, its space and its rows of the user table are removed at the end
test.py backend [--ready]           a temp stack on aws -> one real share published through a real distribution (deploying),
                                    revoked (files gone, distribution off, invalidation) -> the temp stack removed but the
                                    disabled distribution and its origin access control; --ready waits until the share is
                                    deployed and reads it over https without a token, then once more after the revoke
test.py --clean                     removes what earlier runs left, the disabled distributions too (waits for CloudFront)
test.py api                         the https part of check_deploy.py
```

- **The role.** The lambda role is made by `ensure_architect.py`; the creation of the lambda is tried again until Lambda can assume it (up to 10 minutes). The role of the test stack has a stable name (`{prefix}-temp-stable--api-role`) and is kept across runs (`/doc/aws_oa_impl.md#iam-propagation`).
- **The users of the test** are fabricated, in a user table of the temp stack: no real account and no Cognito user is touched. Besides two accounts, a token without the group and an account turned off, the flow (local and backend) asks as an account whose profile row it changes between two requests: MFA required without an app, required after its session signed in, its app turned on after, a session after both, the app reset, lifted. Every token says when its session signed in (`auth_time`, as text, as API Gateway passes it).
- **The test leaves its distribution.** CloudFront deletes a distribution only once it has deployed its disabling (minutes), and the origin access control only once no distribution names it. The backend test does not wait for that: `test.py --clean` does, and finishes them.
- **A denied AWS call** does not end a script: it is recorded, the rest goes on, and the list is printed at the end with the IAM statements (exit code 2).

## Costs

There is no fixed fee: an idle deployment costs the bytes it stores. A CloudFront distribution costs nothing while nobody reads it.

| what | billed by | what makes it grow |
| --- | --- | --- |
| API Gateway http api | request | every request, the refused ones too |
| Lambda | request and running time (256 MB; tens of milliseconds, a create of many files a few seconds for the signing) | every request that passes the authorizer |
| S3 | bytes stored, requests | the files of the shares until they are revoked; the PUTs of the page; the reads of CloudFront |
| CloudFront | bytes sent to the internet and requests, by price class (`PriceClass_200`) | someone downloading a share; the free tier of CloudFront covers a modest use |
| CloudFront invalidations | paths beyond the free 1000 a month | one (`/*`) per revoke, two per change of the site |
| DynamoDB | read units of the user table | one read per request (the profile row; the user id of an identity is cached a few minutes in the lambda) |
| DynamoDB, the link table | request | two reads per request of a visitor (the token, the link), a few writes per link; a table with nothing in it costs nothing |
| Lambda, the storage service | request and running time | one invocation per request of a visitor (the index asked with the revision known), a few more when the canvas changed |
| EventBridge Scheduler | invocation (the first 14 million a month are free) | one per link that reaches its end; a schedule and a group have no fee |
| CloudFront, the link page | bytes and requests | one small page per opening of a link, whatever the number of links: one distribution for all of them |
| CloudWatch Logs | bytes written and stored | a few lines per request |

The limits bound the bill of one account: `shareCountMax` × `shareSizeMax` bytes stored and served, `fileSizeMax` per file. An AWS account holds 200 distributions by default; `shareCountMax` per account keeps far below that. A public link stores nothing of its own: what a visitor with permission `write` puts on a canvas is in the owner's space at the storage service, bound by that service's limits of the owner (`spaceSizeMax`), and the request rate of the door is the api's (`throttle`).

## The lambda role

`ensure_architect.py` writes it (`role_policy_build`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "Logs", "Effect": "Allow",
     "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"], "Resource": "*"},
    {"Sid": "UserTable", "Effect": "Allow",
     "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem"],
     "Resource": ["arn:aws:dynamodb:<region>:<account-id>:table/<user table>",
                  "arn:aws:dynamodb:<region>:<account-id>:table/<user table>/index/*"]},
    {"Sid": "ShareBucketObjects", "Effect": "Allow",
     "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], "Resource": "arn:aws:s3:::<prefix>--share/*"},
    {"Sid": "ShareBucketList", "Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": "arn:aws:s3:::<prefix>--share"},
    {"Sid": "ShareDistributions", "Effect": "Allow",
     "Action": ["cloudfront:CreateDistribution*", "cloudfront:TagResource", "cloudfront:GetDistribution",
                "cloudfront:GetDistributionConfig", "cloudfront:UpdateDistribution", "cloudfront:DeleteDistribution",
                "cloudfront:CreateInvalidation"],
     "Resource": "arn:aws:cloudfront::<account-id>:distribution/*"},
    {"Sid": "LinkTable", "Effect": "Allow",
     "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Query"],
     "Resource": ["arn:aws:dynamodb:<region>:<account-id>:table/<prefix>--link",
                  "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>--link/index/*"]},
    {"Sid": "StoragePeerDoor", "Effect": "Allow", "Action": ["lambda:InvokeFunction"],
     "Resource": "<the arn of the api function of the storage service>"},
    {"Sid": "LinkSchedules", "Effect": "Allow",
     "Action": ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule", "scheduler:GetSchedule"],
     "Resource": "arn:aws:scheduler:<region>:<account-id>:schedule/<prefix>--link-expire/*"},
    {"Sid": "SchedulerRolePass", "Effect": "Allow", "Action": ["iam:PassRole"],
     "Resource": "arn:aws:iam::<account-id>:role/<prefix>--scheduler-role",
     "Condition": {"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}}}
  ]
}
```

The four statements of the links are written when the link table is made (`role_policy_link_statement_list`); a test stack, which has no links, gets the first five alone.

- **LinkTable**: the rows of the links, and the index of an account's links.
- **StoragePeerDoor**: a route of the storage service asked as the owner of a link. Whoever may invoke that function may act as any account there, so the permission names that one function and is held by this role alone; the service only ever asks as the account a link row names.
- **LinkSchedules**, **SchedulerRolePass**: the schedules of the group of the service, and the one role they run with handed to the scheduler and to nobody else. That role, `{prefix}--scheduler-role`, is assumed by `scheduler.amazonaws.com` for schedules of this account and may invoke this function, nothing else.
- **UserTable**: the user of a token, and a person the table does not know yet added (a transaction of puts).
- **ShareBucketObjects**: the records, the copy of the share page, the deletion of the files; the signed PUT urls are signed with this role, so it needs `PutObject` for the page to use them.
- **ShareDistributions**: the distributions are made at run time, so their ids are not known when the role is written: every distribution of the account. `CreateDistribution*` covers `CreateDistributionWithTags`, with `TagResource` for its tags. The lambda only ever names a distribution its own records name.

## IAM policy of the deploying user

What the scripts of this sub-project call, beside the account-level statements of `/doc/aws_oa_impl.md#test-script-permissions` (`lambda:ListFunctions`, `iam:ListRoles`, `dynamodb:ListTables`). `<account-id>` is the 12-digit account id, `<region>` the region, `<prefix>` the name prefix of `config.0.yaml`; the temp resources of the test are `<prefix>-temp-*`, so the resources below are written `<prefix>*`. A distribution and an origin access control have ids, not names: their statements name every one of the account.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AssetShareBucket",
      "Effect": "Allow",
      "Action": [
        "s3:CreateBucket", "s3:DeleteBucket", "s3:ListBucket", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads",
        "s3:GetBucketPublicAccessBlock", "s3:PutBucketPublicAccessBlock", "s3:GetBucketVersioning", "s3:PutBucketVersioning",
        "s3:GetBucketCORS", "s3:PutBucketCORS", "s3:GetLifecycleConfiguration", "s3:PutLifecycleConfiguration",
        "s3:GetBucketTagging", "s3:PutBucketTagging", "s3:GetBucketPolicy", "s3:PutBucketPolicy",
        "s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:AbortMultipartUpload"
      ],
      "Resource": ["arn:aws:s3:::<prefix>*", "arn:aws:s3:::<prefix>*/*"]
    },
    {
      "Sid": "AssetShareRole",
      "Effect": "Allow",
      "Action": [
        "iam:GetRole", "iam:CreateRole", "iam:DeleteRole", "iam:PassRole",
        "iam:PutRolePolicy", "iam:GetRolePolicy", "iam:DeleteRolePolicy",
        "iam:ListRolePolicies", "iam:ListAttachedRolePolicies"
      ],
      "Resource": "arn:aws:iam::<account-id>:role/<prefix>*"
    },
    {
      "Sid": "AssetShareLambda",
      "Effect": "Allow",
      "Action": [
        "lambda:GetFunction", "lambda:CreateFunction", "lambda:DeleteFunction",
        "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration",
        "lambda:AddPermission", "lambda:GetPolicy", "lambda:InvokeFunction"
      ],
      "Resource": "arn:aws:lambda:<region>:<account-id>:function:<prefix>*"
    },
    {
      "Sid": "AssetShareHttpApi",
      "Effect": "Allow",
      "Action": ["apigateway:GET", "apigateway:POST", "apigateway:PATCH", "apigateway:DELETE"],
      "Resource": ["arn:aws:apigateway:<region>::/apis", "arn:aws:apigateway:<region>::/apis/*"]
    },
    {
      "Sid": "AssetShareDistribution",
      "Effect": "Allow",
      "Action": [
        "cloudfront:CreateDistribution*", "cloudfront:TagResource", "cloudfront:ListTagsForResource",
        "cloudfront:GetDistribution", "cloudfront:GetDistributionConfig", "cloudfront:UpdateDistribution",
        "cloudfront:DeleteDistribution", "cloudfront:CreateInvalidation", "cloudfront:GetInvalidation",
        "cloudfront:ListInvalidations"
      ],
      "Resource": "arn:aws:cloudfront::<account-id>:distribution/*"
    },
    {
      "Sid": "AssetShareOriginAccessControl",
      "Effect": "Allow",
      "Action": [
        "cloudfront:CreateOriginAccessControl", "cloudfront:GetOriginAccessControl",
        "cloudfront:GetOriginAccessControlConfig", "cloudfront:UpdateOriginAccessControl",
        "cloudfront:DeleteOriginAccessControl"
      ],
      "Resource": "arn:aws:cloudfront::<account-id>:origin-access-control/*"
    },
    {
      "Sid": "AssetShareTestUserTable",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable", "dynamodb:CreateTable", "dynamodb:DeleteTable",
        "dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem"
      ],
      "Resource": [
        "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>*",
        "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>*/index/*"
      ]
    },
    {
      "Sid": "AssetShareLinkTable",
      "Effect": "Allow",
      "Action": ["dynamodb:UpdateTable", "dynamodb:DescribeTimeToLive", "dynamodb:UpdateTimeToLive"],
      "Resource": "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>*"
    },
    {
      "Sid": "AssetShareScheduler",
      "Effect": "Allow",
      "Action": [
        "scheduler:GetScheduleGroup", "scheduler:CreateScheduleGroup", "scheduler:DeleteScheduleGroup",
        "scheduler:TagResource"
      ],
      "Resource": "arn:aws:scheduler:<region>:<account-id>:schedule-group/<prefix>*"
    },
    {
      "Sid": "AssetShareLogGroup",
      "Effect": "Allow",
      "Action": ["logs:DeleteLogGroup"],
      "Resource": "arn:aws:logs:<region>:<account-id>:log-group:/aws/lambda/<prefix>*"
    },
    {
      "Sid": "AssetShareAccountLevel",
      "Effect": "Allow",
      "Action": [
        "cloudfront:ListDistributions", "cloudfront:ListOriginAccessControls",
        "s3:ListAllMyBuckets", "logs:DescribeLogGroups", "scheduler:ListSchedules"
      ],
      "Resource": "*"
    }
  ]
}
```

Why each block exists:

- **AssetShareBucket**: the two buckets with their rules and policies; the objects are the share page and the site (`ensure_frontend.py`) and what the test reads back; the delete actions empty a bucket before `--delete all` and after a test.
- **AssetShareRole**, **AssetShareLambda**, **AssetShareHttpApi**: the role (passed to the lambda), the lambda (invoked by the test), the http api. The `Get…` and `List…` actions are what `check_deploy.py` reads.
- **AssetShareDistribution**: the site distribution (`ensure_architect.py`), its invalidation (`ensure_frontend.py`), what the test and `check_deploy.py` read of a share distribution, and the deletion of every distribution of the prefix (`--delete all`, `test.py --clean`).
- **AssetShareOriginAccessControl**: the one origin access control of the prefix, and one per test stack.
- **AssetShareTestUserTable**: the user table of a test stack, and its fabricated account that is turned off. The deployment itself reads no table: the lambda does, as its role.
- **AssetShareLinkTable**: with the table actions of the block before it, the link table: its index added to a table made before it had one, its time to live.
- **AssetShareScheduler**: the group of the schedules of the links (made, read by `check_deploy.py`, removed with its schedules by `--delete all`). The schedules themselves are made by the function, as its role; the scheduler role is a role of the prefix (**AssetShareRole**). Until this block is attached the links are deployed without their schedules ([Public links](#public-links)).
- **AssetShareLogGroup**: a lambda leaves its log group behind when it is deleted.
- **AssetShareAccountLevel**: listing is account-level in CloudFront, S3 and Logs; a distribution is found by its comment, an origin access control by its name, buckets and log groups of earlier tests by theirs. `scheduler:ListSchedules` (the schedules of the group, read by `check_deploy.py`) is account-level too: AWS judges it on `schedule/*/*` whatever group is named, so a statement naming the group never allows it.

## The package

The package file-transfer, the pages made of it and their scripts are not in this repository: they are `react-doc-apps/file-transfer` (`@react-doc-apps/file-transfer/doc/README.md#the-backend`), found by the config (`share.frontend.package_dir`, beside `react_doc_dir`). What this sub-project takes of it: `share-page/` (built into the share page), `script-page/page-create.mjs` (the site, through `site_page.py`), `script-page/link-page.mjs` (the link page), the ciphers of `comp-mdx/cipher/source/` (`drive_write.py share`). What it gives it: the backend a page is made with (`page_backend.py`), never a path into this repository. The ids the pages of the deployment are made with are the package's (`page-id.yaml`: `sitePage`, `transferPage`), but those of the link page, which this service answers under, are this sub-project's (`config_gen.yaml` `link_page`, made by `ensure_architect.py`). The package finds no file here: it names this repository by `@aws_oa/…` in its documents only.

## Files

```text
_doc_page_asset/
├── doc_page_asset_impl.md     this document
├── config.yaml               example config: the prefix, the group, the limits, the upload, cloudfront, the lambda,
│                             where react-doc and the package are (share.frontend)
├── config.0.yaml             authentic config (not in git)
├── config_gen.py             config loading, the resource names, the config handed to the lambda, the package folder
├── page_backend.py           the backend a page of the package is made with (its --backend)
├── site_page.py              the doc page of the deployment, made in the package for a script and removed after
├── drive_write.py            into the drive of an account, from outside the page
├── publish_gh_pages.py       the doc page of the deployment on the GitHub Pages of aws_oa
├── config_gen.yaml           written by ensure_architect.py (not in git): share: the api endpoint, names, ids, the site,
│                             the link table, the link page url; link_page: the ids of the objects of the link page
├── ensure_architect.py       ensure / --delete all / --assume-prefix
├── ensure_frontend.py        the share page (template/index.html), the site, the link page (link-page/index.html)
├── check_deploy.py           the check of the deployed stack, read only
├── test.py                   local (default) | backend [--ready] | api | link, --clean
├── test_flow.py              the contract flows, shared by local and backend
├── test_link.py              the link contract: its local flow, and the flow over the deployed service (test.py link)
├── test_memory.py            in-memory stand-ins of the bucket and of cloudfront; of the link table, the scheduler
│                             and the peer door of the storage service
├── backend/                  the lambda (zipped with aws_utils id_util.py, user_identity_util.py, time_text_util.py,
│                             distribution_config_util.py, and PyYAML from generated/lambda-dep)
├── generated/                lambda-dep, package-link/asset-service (a link to the package, for a build), run-* of the
│                             link page (not in git)
└── legacy/                   the old web drive of this sub-project (another prefix), kept as it was
```
