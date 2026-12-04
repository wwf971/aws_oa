<!-- The implementation design of the storage service: what it is made of on AWS, how a request is authorized and kept inside its space, the table and its keys, the bucket, how a write is one transaction with one revision, how large data travels and where the bytes are kept, the notification channel (on or off by the config), the limits, the one response format and what AWS answers itself, the readings taken where the contract left a choice, the scripts, the costs, the IAM policy of the deploying user. The requirement is doc_page_storage_req.md, which points to the contract. -->

# Storage Service Implementation

The storage service answers the storage contract (`@react-doc/package/aws-utils/doc/storage-contract.md`): a page keeps partitions of frontend objects at it, over https, with the token of a signed-in person. This document says how it is built. What it must answer is in the contract and is not repeated here.

```text
the page (browser)
   │ https + cors                                  │ wss: the notification channel
   │ Authorization: Bearer {access token}          │ (only when the config turns it on)
   │ X-Client-Instance-Id: {id}                    │ ?ticket=… at $connect, frames, $disconnect
   ▼                                               ▼
API Gateway (http api) {prefix}--api       API Gateway (websocket api) {prefix}--notify
   │ checks the token (jwt authorizer on           │ checks nothing: $connect checks the ticket
   │ the user pool of _0_auth_cognito), the        │
   │ cors preflight, the request rate              │
   ▼                                               ▼
Lambda  {prefix}--api      the routes of the contract (backend/), the frames of the channel;
   │            │            │                  │      a write posts its notifications to the
   ▼            ▼            ▼                  ▼      channels, through the websocket api
DynamoDB      DynamoDB      S3 {prefix}--data   DynamoDB {prefix}--notify
user table    {prefix}--data   the bytes kept   tickets, channels, their topics
(of _0_auth   spaces, partitions, in object     (rows ending by themselves)
 _cognito)    items, records,  storage, uploads
              bytes kept in rows ◄── the page PUTs and GETs large bytes here directly, by signed urls
```

Nothing runs while nobody asks: every resource is billed per use ([Costs](#costs)). The notification channel ([Notifications](#notifications)) adds a websocket api and a table of its own, and only where `doc_page_storage.notify.enabled` says so.

## The concepts on AWS

| concept of the contract | where it is |
| --- | --- |
| the service | one http api, one lambda, one table, one bucket, all named `{prefix}--…` |
| an account | a user id of the user table of `_0_auth_cognito`, found from the token (`aws_utils/user_identity_util.py`); its profile row says whether it is disabled and whether it must use MFA |
| a space | a row under the account; its id is the start of the key of everything it holds |
| a partition | a row under the space; its **revision** is a number in that row |
| an item | one row: its metadata with its whole version list and its events |
| a record | one row |
| the bytes of a version | a **blob** named by a `dataId`: a row of the table (the database of the contract) or an object of the bucket (its object storage), by the `storagePreference` of the item and the size ([The bytes of a version](#the-bytes-of-a-version)) |

The code is split so that the rules of an item need no AWS:

```text
backend/lambda_function.py    the door: event of api gateway -> request -> http response; an event of the
                              websocket api -> the notification channel; an event { kind: peer } -> the
                              peer door (#the-peer-door)
backend/storage_service.py    every route; the transactions; reads and writes through two small interfaces
backend/item_logic.py         the rules of ONE item, pure (no boto3, no clock): the port of the local asset store
backend/storage_db.py         the table: get, query, transact (thin)
backend/storage_s3.py         the bucket: put, copy, delete, signed urls (thin)
backend/time_text.py          the time text 20261020_18495741+09
```

`storage_service.py` only knows the two interfaces, so the same service runs on in-memory stand-ins in the local test (`test_memory.py`). The lambda is zipped with four standalone modules of `aws_utils`: `id_util.py`, `user_identity_util.py`, `client_instance_util.py` (the header of the client instance) and `notify_channel_util.py` (the channel, generic, with its table and poster, and their in-memory stand-ins).

## A request

```text
a request arrives at api gateway
  -> OPTIONS (the cors preflight)        answered by api gateway itself
  -> GET /status                         a route without an authorizer -> the lambda
  -> any other GET or POST               the jwt authorizer: the token is signed by the user pool, not
                                         expired, and its client_id is one of the app clients of the pool
       -> refused: 401 by api gateway, the lambda never runs
  -> the lambda: StorageService.request()
       -> the route                      none: -3
       -> the group                      the token carries the group of the config (group_access); else -8 groupRequired
       -> the user                       token subject -> user id (user table; a person it does not know yet is
                                         added), its profile row read for this request; status not active:
                                         -8 accountDisabled
       -> MFA, when the account must     (the profile row and the auth_time of the token; the rule of the auth
          use it                         contract, aws_utils user_identity_util.mfa_refusal_get) no authenticator
                                         app on: -8 mfaSetupRequired; the session signed in before the requirement
                                         or before the app was turned on: -7 mfaSignInRequired
       -> the client instance            X-Client-Instance-Id: absent ''; out of [0-9a-z]{8,64}: -1
                                         (aws_utils client_instance_util.client_instance_id_read)
       -> the space                      the row (user id, space key)
       -> the partition, the items       rows whose key starts with the id of that space
  -> after the route, whatever it answered: what it changed told to the notification channel
```

**An account that must use MFA.** An account admin may require MFA of an account through the account service of `_0_auth_cognito`, which writes it into the profile row of the user table (`mfa_required`, `mfa_required_time`, and `mfa_enabled_time`, since when it has seen the authenticator app turned on, absent while it is off: `/_0_auth_cognito/auth_cognito_impl.md#an-account-that-must-use-mfa`). This service only reads them: the lambda keeps the user id of an identity for a few minutes, never the profile, so a session of before the requirement is refused at its very next request although its token is good for an hour. The rule itself is the one function every service of ours calls, so the account service, this service and the share service answer a session alike.

**How a request is kept inside its space.** No row is ever looked up by an id alone. The space is found by the user id of the token and the key the request names; the partition by the id of that space and the partition id; items, records and blobs by the ids of both. So a partition id or an item id of another account, or of another space of the same account, simply names no row: the answer is `-3`, as for an id that never existed. The same holds for the bucket: every object key starts with `{spaceId}/{partitionId}`, taken from the rows, never from the request.

Since everything a space holds is keyed by its id, a space id must never be given twice. Ids are ms_48 ids, and two made in the same millisecond can be the same (1 in 65536), so the id of a new space is **claimed** in the transaction that makes the space (the `owner` row below); a taken id is drawn again. Partition and item ids are written on the condition that they are free, for the same reason. Uploads and blobs get a random id of 16 characters instead.

All app clients listed in `_0_auth_cognito/config_gen.yaml` are accepted (the audience list of the authorizer, `clientIdList` of `/status`); after a client is added there, `ensure_architect.py` is run again.

## The peer door

Another service of the backend may ask a route **as an account**, for that account, without a token: the door between subsystems (`aws_utils/lambda_door_util.py`, `peer_invoke`, as the services of `remote_service_util.py` have it). The first to use it is the share service of `_doc_page_asset`: a public link of a canvas is read and written there through it, as the owner of the drive (its contract: `@react-doc-apps/file-transfer/doc/link-contract.md#the-visitor-door`).

```text
the function of another service (its role may invoke this function: lambda:InvokeFunction)
  -> invoke, RequestResponse, the event { kind: "peer", userId, method, path, args, timeZone?, clientInstanceId? }
  -> lambda_function.peer_answer -> StorageService.request_peer(user_id, method, path, args, time_zone, client_instance_id)
       -> the route                      the same ROUTE_DICT; none: -3; a public one (/status) answered as is
       -> the account                    its profile row by its user id (user_identity_util.profile_get): none
                                         -8 accountUnknown, not active -8 accountDisabled
       -> no group, no MFA               nobody is signed in: the platform decides who reaches the door (a
                                         role allowed to invoke the function), and the asking service has
                                         checked the person it works for by its own rules
       -> the client instance            the one the asking service names (the page it works for): the actor
                                         of what the request changes; out of the grammar -1
       -> the route as for a page; after it, the notifications as for a page
  <- the answer itself, { code, message, data } (no http response around it)
```

What a service may do through it is what the account may do at the page door: the same routes, the same rules of an item, the same space and limits. Whoever may invoke the function may act as any account, so the permission to invoke it is given to the roles of the services that need it, and named in their own ensure scripts; this deployment grants nothing by itself.

## The table

One table, `{prefix}--data`, billed per request, PK `pk` and SK `sk` (both texts), no index: every read is a get or a query of one `pk`.

| pk | sk | the row | what it holds |
| --- | --- | --- | --- |
| `u#{userId}` | `account` | the usage of an account | `spaceCount`, `size` |
| `u#{userId}` | `s#{key}` | a space | `spaceId`, `key`, `label`, `partitionCount`, `itemCount`, `size`, `timeCreated` |
| `s#{spaceId}` | `owner` | the claim of a space id | `userId`, `key` |
| `s#{spaceId}` | `p#{partitionId}` | a partition | `ownerRef`, `ownerTypeId`, `partition`, **`revision`**, `isDeleted`, `itemCount`, `size`, `recordOrderNext`, `timeCreated`, `timeUpdated` |
| `s#{spaceId}` | `y#{partition}#{ownerRef}` | the identity of a partition | `partitionId`: one partition per `{ ownerRef, partition }` |
| `p#{spaceId}#{partitionId}` | `i#{itemId}` | an item | `itemJson` (the item, below), `size`, `recordKey` |
| `p#{spaceId}#{partitionId}` | `r#{key}` | a record | `key`, `kind`, `itemId`, `name`, `pathList`, `order` |
| `p#{spaceId}#{partitionId}` | `d#{dataId}` | the bytes of a version kept in the database | `data` (binary) |
| `s#{spaceId}` | `m#{uploadId}` | an upload in parts, until a write names it ([Uploads in parts](#uploads-in-parts)) | `uploadIdS3`, `partitionId`, `dataId`, `size`, `contentType`, `partSize`, `partCount`, `metaJson`, `status` (`open`, `complete`), `hash`, `timeBegunMs`, `timeExpireMs` |

```text
what is asked                          how it is read
the spaces of an account               query  pk u#{userId},              sk starts with s#
a space by its key                     get    u#{userId} / s#{key}
the partitions of a space              query  pk s#{spaceId},             sk starts with p#
the partition of an identity           get    s#{spaceId} / y#{partition}#{ownerRef}  ->  get the partition
the uploads in parts of a space        query  pk s#{spaceId},             sk starts with m#
the index of a partition               query  pk p#{spaceId}#{partitionId}, sk starts with i#   (items)
                                       query  the same pk,                  sk starts with r#   (records, then put in order)
items by id, small bytes by id         batch get
```

**An item is one row.** `itemJson` is the item of the contract as json, with its `storagePreference`, its whole `versionList` and `eventList`, plus what the service keeps of each version: `isText`, `metadata` (the version metadata), `dataId` and `dataPlace` (`row` or `s3`: where its bytes are, answered as `database` or `objectStorage`). An item written before the preference existed has none in its json (it is answered `''`) and its versions the `row` or `s3` they were given, so nothing had to be rewritten. This mirrors `item.yaml` of the local store, and it is what makes every write of an item one row: an import, a version deleted with its relinking, a removal. The price is that the metadata of one item must fit a row of 400 KB: it is limited by `itemMetaSizeMax` (350 KB by default, about 1200 versions with short notes), and a write that would pass it is refused with `-10`. The index of a partition never reads bytes: blobs are other rows, under another `sk` prefix.

**Times.** A row keeps a time as the unix time in milliseconds with its zone in minutes (`timeCreated`, `timeCreatedZone`) and answers it as the time text of the project. The times inside an item (versions, events) are kept as the text itself, as the asset store writes them and as an import brings them.

**The order of the records** is a number in each record (`order`); a new record gets `recordOrderNext` of the partition, so it goes to the end.

## The bucket

One private bucket, `{prefix}--data` (every public access blocked, versioning off), reached by the lambda and, through signed urls, by the browser.

```text
data/{spaceId}/{partitionId}/{dataId}        the bytes of one version kept in object storage; also, tagged
                                             react-doc-storage=upload, an upload in parts on its way to a version
upload/{spaceId}/{partitionId}/{uploadId}    bytes on their way: PUT by the page, not yet named by a write
temp/{spaceId}/{partitionId}/{dataId}        a copy of a version kept in a row, made to answer it as dataUrl
```

- **CORS**: `GET`, `PUT`, `HEAD` from any origin and any header, so a page reads and writes through the signed urls, a part with the header of its SHA-1 (`x-amz-checksum-sha1`) too.
- **Lifecycle**: objects under `upload/` and `temp/` are removed after `upload_keep_day` (1 day); an unfinished multipart upload, and an object still carrying the tag of an upload in parts, the day after its session expired (`upload_parted.expire_day` + 1). So an upload nobody named costs nothing for long, and nothing has to run to clean up.
- **The name**: a bucket name may hold `--`, so the bucket follows the naming rule of the project. It may not hold `_`, which the time stamp of a test prefix has: the bucket of a test stack writes it as `-`, and every bucket is tagged `name-prefix` with its exact prefix.

## Writing: one transaction, one revision

Everything inside a partition (items, records, bytes kept in rows) is written by one function, `partition_write()`:

```text
partition_write(change)
  -> read the partition row                       its revision r; marked deleted: -1
  -> change(unit)                                 reads the items and records it needs, changes them in memory
                                                  by the rules of item_logic.py, hands them back to the unit
       -> a rule refuses (-1, -2, -3)             nothing was written: the answer is the refusal
       -> nothing changed (the lock is that       nothing is written, the answer carries the revision r
          already, the same place, ...)
  -> ONE transaction (TransactWriteItems)
       the partition row    revision = r + 1, timeUpdated, the counters      on the condition  revision = r
       the item rows        each with  revision = r + 1  inside it           (new: on the condition that the id is free)
       the record rows, the rows of bytes kept in the database
       the space row        itemCount, size                                  on the condition  size stays within spaceSizeMax
       the account row      size
  -> the condition on the revision failed          somebody else wrote: everything is read again and done again
     (up to 8 times, with a short random wait)     on what is there now
  -> the answer carries the revision r + 1
```

- **No update is lost.** Two writers of the same partition both read revision `r`; only one transaction can find it still `r`. The other reads again, so a rule is always checked against what is really there: of several updates from the same head, one is done and the others get `-2`.
- **What the contract says happens together does**: an item and its record (`item/create` with `record`, `item/delete` with `isRecordRemoved`, `item/import`, `item/remove`), the counters, the revision. Either all of the transaction is written or none of it.
- **`revision` of an item** is written into the item by the transaction that puts it, so it is the revision of the partition at the last write that touched the item. A write of a record alone does not put the item.
- **Uniqueness needs no index**: a key is unique in its partition and an item has one record at most because the write that checks it is serialized with every other write of the partition by the revision.
- The partition row itself (rename, deletion mark, restore) is written the same way, so these grow the revision too.

**More than one transaction.** A transaction holds 100 rows and 4 MB. Two routes may change more: `group/move` and `record/order/set`. They are done in several transactions of at most 60 rows, each a write of its own (the revision grows by the number of transactions, and a request cut in the middle leaves a part done; asking again does the rest). An import brings the bytes of many versions: those are written before the transaction that names them (below), which itself is one row.

**Purging** (`partition/delete` and `space/delete` with `isPurged`) can be more than one request can do, and is made to be asked again:

```text
purge of a partition
  -> the partition is marked deleted and "being purged"     nothing is written into it any more, it cannot be restored
  -> its rows are removed, its objects are removed          as far as the time of the request goes
       -> time is running out                                the answer is { partition } (still there, marked deleted)
  -> the partition row and its identity are removed,        the answer is {}
     with its part of the counters of the space and the account
```

## The bytes of a version

The bytes of a version are a **blob**, named by a random `dataId` and never rewritten; a version names its blob. New bytes are a new blob, and the blob nothing names any more is removed after the write. How the bytes travel (inline or by an upload, by their size) and where they are kept (a row or an object, by the item) are decided apart:

```text
writing: how the bytes come
  text | dataBase64 in the request   at most dataInlineMax
  uploadId                           POST /data/upload/begin answered a signed PUT url on upload/…/{uploadId}
                                     -> the page PUT the bytes there
                                     -> the write reads the object once, a chunk at a time: size, sha1, text or not
                                        (and keeps the bytes when they are at most dataInlineMax: they may go in a row)
  uploadId of an upload in parts     the object is already data/…/{dataId}, its size and hash known (below):
                                     the write reads nothing, removes its tag, and removes its session in its
                                     transaction
writing: where they are kept         item_logic.data_place_choose(storagePreference of the item, size)
  ''  (no preference)                a row up to dataRowAutoMax, else the bucket
  database                           a row up to dataInlineMax (what a row may keep), else the bucket
  objectStorage                      the bucket, however small
    a row                            d#{dataId}, written IN the transaction
    the bucket                       data/…/{dataId}, made BEFORE the transaction (nothing names it yet):
                                     s3 copies the upload, or the lambda puts the bytes the request said
  -> after the transaction: the upload object is removed, and the blob the version named before
reading (item/get/list)
  at most dataInlineMax              inline: version.text, or version.dataBase64; a row is read with one batch get,
                                     an object by the lambda (8 at once)
  larger                             version.dataUrl: a signed GET url on data/…/{dataId}
  no room left in the answer         an object: dataUrl on it; a row: copied to temp/… and answered as dataUrl
```

- **Two sizes.** `dataInlineMax` is what travels inside a request or an answer, and so the most a row ever keeps: at most 350 KB, since a row holds 400 KB. `dataRowAutoMax` (64 KB, at most `dataInlineMax`) is where an item without a preference goes from a row to the bucket. A row is read with the index at no request of its own, but costs a write unit per KB (twice, in a transaction) and about ten times what the bucket asks per GB kept; an object is cheap by the byte and one more request to read. 64 KB keeps text and small images in rows and sends photos to the bucket.
- **A preference is a wish.** No write is refused for it: bytes too large for a row go to the bucket whatever the item prefers. It is read from the item by every write that brings bytes (`item/create` and `item/import` from the request, `item/update` from the item as it is), so changing it with `item/meta/set` moves no bytes and the next write follows it. A write tried again reads the item again, so its bytes follow the preference of the attempt that is applied; an object an earlier attempt put into the bucket is removed once a later one keeps the bytes in a row.
- **`dataPlace`** is kept inside the item as `row` or `s3`, as before the preference existed, and answered at the boundary as `database` or `objectStorage` in every `versionList` (`item_logic.item_public`).
- **The order makes a failure harmless.** Bytes are placed first, named by the transaction, and old bytes removed last. A failure in between leaves bytes that no version names (removed when the partition is purged), never a version without its bytes.
- **The signed PUT url** is signed for a body of exactly the size said in `upload/begin` and for its `Content-Type` (`headerMap`): S3 itself refuses another size or type, so `dataSizeMax` cannot be passed. The lambda signs with signature version 4, which the older signature could not do.
- **The signed GET url** answers with the `contentType` of the item, so a page can hand it to an `<img>`.
- **An answer with many versions** carries inline data up to `answer_inline_max` (4 MB, the config of the deployment; a lambda answer holds 6 MB), then answers the rest as `dataUrl`. A long answer is sent gzip to a caller that takes it.

### Uploads in parts

The api set `upload` of the contract (`@react-doc/package/aws-utils/doc/storage-contract.md#uploads-in-parts`), on when `upload_parted.enabled`: the bytes of one version sent as **parts**, each signed and checked on its own, so a page shows its progress, pauses, resumes after a reload, and sends again only a part that failed. The lambda never reads the bytes: an upload of `dataSizeMax` passes far within the 30 seconds API Gateway gives a request, which a write reading its upload a chunk at a time (above) would not for hundreds of MB.

```text
POST /data/upload/parted/begin     a dataId chosen, s3 CreateMultipartUpload straight to data/…/{dataId}
                                   (ChecksumAlgorithm SHA1, tagged react-doc-storage=upload); the session row
                                   s#{spaceId} / m#{uploadId}; the part size held within part_size_min..max and
                                   made larger when the parts would pass part_count_max
POST /data/upload/parted/target    a signed UploadPart url per part: its exact size and the SHA-1 the page said
                                   (base64) are signed, so s3 refuses another body or another digest
GET  /data/upload/parted/get       s3 ListParts: the parts held with their SHA-1s, what a page resuming does not
                                   send again (a part of its file that has another SHA-1 now it sends again)
POST /data/upload/parted/complete  { hash }: ListParts: every part 1..partCount, each of its size, else -1 naming
                                   the missing ones; s3 CompleteMultipartUpload; the session complete with the
                                   hash the page said
a write naming its uploadId        the session read: complete, not expired, of that partition; the tag removed;
                                   the version names its dataId (no copy); the session row deleted IN the
                                   transaction, on the condition it is still complete: two writes naming it,
                                   one is applied, the other is -3
POST /data/upload/parted/abort     s3 AbortMultipartUpload, or the complete object deleted; the row deleted
```

- **The hash of a version sent in parts** is the SHA-1 of its bytes, as every version's, so the same bytes sent whole or in parts have one hash (a partition moved to another point is checked by its hashes). The page says it at `complete`, having read every part in order: the lambda cannot read the bytes in its time, and s3 has no SHA-1 of a whole object sent in parts (its checksums of a whole object are CRCs). What the service checks is every part, against the SHA-1 the page signed it with; the whole hash is the page's word, about bytes of its own space. Such a version is bytes (`isText: false`) and kept in object storage, whatever the item prefers: its bytes are an object already.
- **Expiry without anything running.** A session lasts `expire_day` (2 days): after it, the service refuses it (`-3`) and removes it with its parts or its object when its space is asked about its uploads (`begin`, `list`), when its partition is purged and when its space is removed. What nobody asks about is removed by the rules of the bucket the day after (an unfinished multipart upload aborted, a tagged object expired).
- **A failure in between** leaves nothing named wrongly: the tag goes before the transaction; a write refused after it leaves the session complete and its object untagged, which the next naming or the sweep at its expiry takes.

## Notifications

The channel of the notification contract (`@react-doc/package/aws-utils/doc/notify-contract.md`) with the topics and events of the storage contract (`storage-contract.md#notifications`). **It is a choice of the deployment**: `doc_page_storage.notify.enabled` of the config. Off, nothing of it is made (`ensure_architect.py` removes what an earlier run made), the lambda is given no channel, `/status` does not list `notify`, and `POST /notify/ticket` is `-3`; the service works as before. On:

```text
POST /notify/ticket { space }      an http route like every other (the token, the group, the account, MFA)
  -> a ticket row: the user id, the client instance of the request, the topic resolved, 60 s
the page opens wss://{api}.execute-api.{region}.amazonaws.com/main?ticket=…
  -> $connect (the same lambda)    the ticket used up (a conditional delete: one connection);
                                   the rows of the channel and of its topic written; else 401
a write of the service
  -> request() after the route      what the request changed (Context.change_list, one entry per step)
                                   merged: one notification per partition, the last revision, the items
  -> the channels of the space     query s#space#{userId}#{key}; post_to_connection to each, 8 at once
                                   a channel gone (410) or past its time to live: its rows removed
the page closes, or api gateway does (idle 10 min, 2 h at most)
  -> $disconnect                    the rows of the channel removed
```

| resource | name | what it is |
| --- | --- | --- |
| websocket api | `{prefix}--notify` | routed by `$request.body.action`: `$connect`, `$disconnect`, and the two-way `subscribe`, `unsubscribe`, `ping`, `$default` (a route response `$default` sends the answer of the lambda back as a frame). Stage `main` (a websocket api has no `$default` stage), with its request rate limit (`notify.throttle`) |
| table | `{prefix}--notify` | tickets, channels and their topics (`notify_channel_util.py` lists the rows); billed per request; a time to live on `ttl` ends the rows of a channel whose `$disconnect` never came (3 hours, more than a channel lives) |
| permission | `apigateway-notify-invoke` | the websocket api may invoke the lambda, beside `apigateway-invoke` of the http api |
| the lambda | `{prefix}--api` | the same function: `TABLE_NOTIFY` and `NOTIFY_ENDPOINT` (the https endpoint of the stage, to post to a channel) in its environment, `notify` in `SERVICE_CONFIG` |

- **The write path tells, not a stream of the table.** A write knows its actor (the user id, the client instance of the request) and its revision; a stream of the table would carry whole item rows (up to 400 KB) and bytes kept in rows, and needs a second consumer. So the request that wrote posts its notifications itself, after its answer is made and before the lambda returns. With no channel on the space it costs one query of the notify table; each channel costs one post of some 20 ms, in parallel.
- **Never fails a write.** The notification is a hint; a failure to tell is logged and swallowed, and the page reads at its next refresh or when its channel opens again.
- **The backend does not filter the sender**: the actor's own channels are told too, and the page compares the client instance (`@react-doc/main/doc_page_impl_client_instance.md`).
- **One topic, the space.** `space/{key}` is filed under `space#{userId}#{key}`: the account of the ticket and the key, whether the space exists yet or not. A ticket and a subscription only resolve topics of the account that asks, so a channel never hears of another account.
- **A request of many steps tells once**: `group/move` of a large group tells its last revision, with the first 100 items it moved (`isItemIdListComplete: false`).
- **The lambda posts with short timeouts** (2 s to connect, 3 s to read, no second attempt): a write waits for its posts.

## Limits

The limits are config of the deployment (`config.yaml`, `doc_page_storage.limit`), handed to the lambda in its environment and answered by `/status` and `/account`.

| `limit` | default | what passes it |
| --- | --- | --- |
| `dataInlineMax` | 256 KB (at most 350 KB) | data said in a request: `-10`; upload it |
| `dataRowAutoMax` | 64 KB (at most `dataInlineMax`) | not a limit, nothing passes it: the size up to which the bytes of an item without a `storagePreference` are kept in a row ([The bytes of a version](#the-bytes-of-a-version)) |
| `dataSizeMax` | 100 MB | `upload/begin`, and the write naming an upload: `-10` |
| `requestListMax` | 100 | `item/get/list`: `-10` |
| `spaceCountMax` | 20 | making one space more: `-10` |
| `spaceSizeMax` | 1 GB | a write that makes the bytes of every version in the space pass it: `-10` (also refused early by `upload/begin`) |
| `itemMetaSizeMax` | 350 KB (at most 380 KB) | a write that makes the metadata of one item pass it: `-10`. Taken up by the contract after the service had it: [Readings of the contract](#readings-of-the-contract) |
| `notifyTopicMax` | 20 (`notify.topic_max`; answered only with the channel on) | a ticket or a subscription giving one channel more topics: `-10` |

Uploads in parts answer their bounds in `/status` as `upload` (`upload_parted` of the config): `partSizeMin` 5 MB (what s3 takes for a part that is not the last), `partSizeDefault` 8 MB, `partSizeMax` 64 MB, `partCountMax` 10000, `expireDay` 2. An upload in parts is a version like any other: `dataSizeMax` and `spaceSizeMax` hold for it (`parted/begin` refuses early, the write naming it again).

Beside them: the request rate of the api (`throttle`: 20 a second, 40 at once; api gateway answers `429`), and `-10` with `data.limit: "answerSizeMax"` for an answer the lambda could not send (over 5.8 MB after gzip; in practice the index of a partition with a very long history).

## One response format

Every response the code of the service produces is one json object `{ code, message, data }`: `code` an integer (0 done, negative a failure), `message` a text, `data` what the route answers; `message` and `data` may be left out, and no other key stands beside them.

```text
StorageService.request()         the only place an answer is made
  a route answered                 200  { code: 0, data }
  a refusal (ApiError, ItemError)  the http status of the code   { code, message, data? }      -1 400, -2 409, -3 404, -7 401, -8 403, -10 413
  an unknown route                 404  { code: -3, message }
  anything nobody foresaw          500  { code: -1, message: "the service failed: {error type}" }   the trace goes to the log
  a write others kept ahead of     503  { code: -1, message }                                       after 8 attempts
lambda_handler()                 a second catch-all around the first
  a body that is not json          400  { code: -1, message }
  the service cannot be made       500  { code: -1, message }      a missing environment variable, a module that does not load:
  (or the event is no event)                                        the service is made inside the handler, not when the module loads
```

So the error shape of the lambda runtime never leaves. The test walks every route with requests that go wrong in every way, makes the service fail on purpose, and holds every answer of the whole flow against the format ([Scripts](#scripts)).

### What AWS answers itself

A few answers are given before the code of the service runs, in AWS's own shape. A client maps them by their http status:

| http | body | when | to be read as |
| --- | --- | --- | --- |
| 401 | `{ "message": "Unauthorized" }` | the jwt authorizer: no token, a token that is expired, not of the user pool, or of a client the service does not list | `-7` |
| 429 | `{ "message": "Too Many Requests" }` | the request rate limit of the api | `-10` |
| 404 | `{ "message": "Not Found" }` | a method the api has no route for (anything but `GET`, `POST`, `OPTIONS`) | `-1` |
| 413 | `{ "message": "Request Entity Too Large" }` | a body larger than api gateway and lambda take (6 MB): larger data goes by an upload | `-10` |
| 500, 502, 503, 504 | `{ "message": "Internal Server Error" }` or alike | the lambda could not be run or did not answer: its time (29 sec) or memory ran out, it was throttled | `-1` |
| 204 | none | the cors preflight | |

The signed urls are S3's own too: a `PUT` of another size or type than signed, or an expired url, is answered `403` with an xml body; a `GET` of an object that is gone `404`.

Checked on the deployment by `check_deploy.py`: the 401, the 404 and the preflight. The 429, the 413 and the 5xx are as AWS documents them.

## Readings of the contract

Where the contract left a choice, or could not be met as written, the reading taken is listed here. The contract has taken each of them up since, but the readings of the storage preference (`storagePreference`, `dataPlace`, small bytes kept in object storage), which are the service's own so far; so this list is the map from a rule of the contract to the place the service decides it.

**The service and its answers**

- **A failure of the service itself** is answered http 500 (503 when a write could not get through the writes of others) with code `-1`, the code the contract gives a 5xx of AWS; "the http status follows the code" does not hold for it.
- **An unknown route**, or a route asked with the other method: `-3`, http 404.
- **`limit` has `itemMetaSizeMax`**, which the service had before the contract, and `-10` may name it; `-10` may also name `answerSizeMax`, which is no config. `dataRowAutoMax` stands in `limit` without being one: nothing is refused by it.
- **`spaceForbidden` is never answered**: no space is shared yet.
- **What AWS answers itself**: the table above, which the contract lists too.

**Spaces and partitions**

- **A write that makes a missing space** is `space/ensure` or `partition/create` only. Every other write into a missing space answers `-3`.
- **`space/delete` counts a partition marked deleted** as held. A purge that does not finish in one request answers `{ space }` (and `partition/delete` answers `{ partition }`): the thing is still there, ask again.
- **`partition/rename`, `partition/delete` and `partition/restore` grow the revision.**
- **A partition marked deleted refuses every write into it** (`-1`); it is still read. `partition/create` of its identity answers it, `isCreated: false`.
- **Counts** (`itemCount`, `size`) include items marked deleted and every version of every item.

**Items**

- `item/create` requires `lang` (`''` is a lang); it may bring `itemId` and `versionId`. A `name` that is not empty is refused (`-1`), there and in `item/meta/set`.
- **The answer of a write carries `version` without its data**: the caller has the bytes it sent.
- `version/checkout`, `version/delete` and `version/lock/set` need a `versionId` (`"head"` is one); elsewhere an absent or empty `versionId` is the head.
- **`placeFrom` / `placeTo` of a `move` event are group paths**, without the name of the partition.
- **`group/move` writes a `move` event into every item it moves**, which the local store does not; a target that holds items is refused.
- **`item/remove` is refused for a locked item.**
- **`item/import`** adds no event, replaces an item whatever its locks, drops a `name`, takes size and hash from the bytes (what the item says is not compared), leaves an event without `userId` without one, and keeps the record of a replaced item when the request brings none. It keeps the `storagePreference` of the item and places every version by it; the `dataPlace` the versions say is not taken.
- **`storagePreference`**: absent and `null` are `''`, as the local store reads them (`storagePreferenceNormalize`); a value outside the three is `-1` on every write that names it, `item/import` included, though an import drops an owner or a save mode out of its grammar: the contract says it of this one. An `item/meta/set` naming the preference the item has is still a write (an event `metaSet`, the revision grows), as every `item/meta/set`.
- **`dataPlace`** is answered in each version of `versionList` (the item, the index). The `version` a read or a write answers does not carry it: the contract does not list it there.
- **A write that changes nothing** (a lock that is that already, the same place, a dependency the version has, a record as it is) writes nothing and answers the revision as it was.
- **Text is answered byte for byte**: a text version that starts with a byte order mark keeps it in `version.text`.

**Records**

- `record/set` of a key the partition does not have: with `itemId` a new record (`kind` `''` when absent), without it `-3`. A second record of an item, or the key of another item: `-1`.
- `name: null` and an empty `pathList` remove them. A path is kept as a text: its grammar is the page's.
- `record/order/set`: the keys named come first, the records not named follow in the order they had; a key the partition does not have is `-3`.

**Large data**

- **"The limit" an answer of `item/get/list` passes** before it switches to `dataUrl` is `answer_inline_max` of the config, which `/status` does not answer.
- **`uploadId`** is a random id of 16 characters, not an ms_48 id. An upload is used by one write, in the partition it was begun for; one that is not there (not sent yet, expired, used) is `-3`.
- `timeZone` is honoured by every route that writes a time, `timeExpire` of an upload included; a zone is `-12` to `+14`.
- **Small bytes kept in object storage are answered inline**, as small bytes in a row: the preference "does not change how bytes travel", which holds for the answer too. The lambda reads the object (8 at once), so `dataPlace: objectStorage` tells a reader its read is slower and one request dearer, not that it comes as `dataUrl`. Once the answer has no room left, an object is answered by a url on itself, without a copy.

## Scripts

Everything the service has on AWS is made, changed and removed by the scripts of this folder, never by hand; the temp stack of the test is made by the same functions as the real one.

```text
ensure_architect.py                 the stack: table -> bucket (cors, lifecycle, tag) -> [notify table, websocket api]
                                    -> role -> lambda -> http api (cors, authorizer, routes, rate limit)
                                    -> [routes, stage, permission of the websocket api]; saves config_gen.yaml.
                                    with notify off: removes the websocket api, its permission, the notify table
ensure_architect.py --delete all    removes all of it (typed confirm-YYYYMMDD); --assume-prefix for an old prefix
check_deploy.py                     the deployed stack, read only: what it answers over https (status, cors,
                                    401, a websocket handshake without a ticket refused), and every resource held
                                    against what the ensure script would make (the channel too, or its absence)
check_deploy.py upload              writes, and removes what it made: an upload in parts start to end on the
                                    deployed lambda and bucket, as a throwaway account (_0_auth_cognito/test_user.py)
                                    in a space of its own: parts of the deployment's size PUT over https with their
                                    SHA-1, resumed, completed, named, read back, given up; the cors preflight of a
                                    part. the space purged and the account removed after
test_item_logic.py                  the rules of an item: pure, no aws, under a second
test.py local                       the contract flow on in-memory stand-ins, the writes of several transactions,
                                    a write tried again after its item changed its storagePreference; the channel
                                    on stand-ins (a request of many writes told once, a ticket expiring, a channel
                                    gone); uploads in parts expiring and swept, purged with their partition; and a
                                    service without the channel nor uploads in parts
test.py                             (backend) a temp stack on aws from zero, always with the channel -> the
                                    contract flow through the temp lambda, the signed urls over https, real
                                    websockets on the channel (python package websockets) -> removal
test.py api                         the https part of check_deploy.py
test.py --clean                     removes what earlier test runs left behind
```

- **The role.** The lambda role is made by `ensure_architect.py`. Lambda cannot assume a role IAM has just made for some minutes; the creation of the lambda is tried again inside the script until it can (`ROLE_ASSUME_WAIT_SEC`, 10 minutes). The role of the test stack has a stable name (`{prefix}-temp-stable--api-role`) and is kept across runs.
- **The users of the test** are fabricated, in a user table of the temp stack: no real account and no Cognito user is touched. The flow asks as two accounts, a token without the group, an account turned off, an account whose profile row it changes between two requests (MFA required without an app, required after its session signed in, its app turned on after, a session after both, the app reset, lifted), no token, and with claims the service fails on. Every token says when its session signed in (`auth_time`, as text, as API Gateway passes it).
- **A denied AWS call** does not end a script: it is recorded, the rest goes on, and the list is printed at the end with the IAM statements (exit code 2).

## Costs

There is no fixed fee: an idle deployment costs the bytes it stores.

| what | billed by | what makes it grow |
| --- | --- | --- |
| API Gateway http api | request | every request, the refused ones too |
| Lambda | request and running time (512 MB; a request runs about 10 to 60 ms) | every request that passes the authorizer; a write that names an upload reads it once, for its hash (an upload in parts is never read: its hash comes from its parts) |
| DynamoDB, on demand | read and write units, bytes stored | a write is one transaction (twice the write units of its rows): the partition, the space, the item, and the bytes when they are kept in a row, so it costs with the size of the item's metadata and of the data, a unit per KB. Reading the index of a partition costs with the metadata of all its items |
| S3 | bytes stored, requests, bytes sent out to the internet | versions kept in object storage (large ones, and small ones of an item that prefers it or that pass `dataRowAutoMax`): a put or a copy when written, a get by the lambda to answer a small one inline; a page downloading large ones is the one cost that grows with use without passing the lambda |
| CloudWatch Logs | bytes written and stored | three short lines per request. The log group keeps them without an end |
| API Gateway websocket api (with notify on) | connection minutes, messages | a page holding a partition of a point that asks for notifications keeps one connection while it is open; every notification is a message to every channel of its space, and a ping every 5 minutes is one more. The lambda runs for `$connect`, `$disconnect`, each frame of a page, and posts within the request that wrote |

The limits bound the bill of one account: `spaceCountMax` × `spaceSizeMax` bytes stored, `dataSizeMax` per upload, the request rate of the api.

## IAM policy of the deploying user

What the scripts of this sub-project call, beside the account-level statements of `/doc/aws_oa_impl.md#test-script-permissions`. `<account-id>` is the 12-digit account id, `<region>` the region, `<prefix>` the name prefix of `config.0.yaml`; the temp resources of the test are `<prefix>-temp-*`, so the resources below are written `<prefix>*`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DocStorageTable",
      "Effect": "Allow",
      "Action": [
        "dynamodb:DescribeTable", "dynamodb:CreateTable", "dynamodb:DeleteTable",
        "dynamodb:DescribeTimeToLive", "dynamodb:UpdateTimeToLive",
        "dynamodb:Scan", "dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem"
      ],
      "Resource": [
        "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>*",
        "arn:aws:dynamodb:<region>:<account-id>:table/<prefix>*/index/*"
      ]
    },
    {
      "Sid": "DocStorageBucket",
      "Effect": "Allow",
      "Action": [
        "s3:CreateBucket", "s3:DeleteBucket", "s3:ListBucket", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads",
        "s3:GetBucketPublicAccessBlock", "s3:PutBucketPublicAccessBlock", "s3:GetBucketVersioning", "s3:PutBucketVersioning",
        "s3:GetBucketCORS", "s3:PutBucketCORS", "s3:GetLifecycleConfiguration", "s3:PutLifecycleConfiguration",
        "s3:GetBucketTagging", "s3:PutBucketTagging",
        "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:AbortMultipartUpload", "s3:GetObjectTagging"
      ],
      "Resource": ["arn:aws:s3:::<prefix>*", "arn:aws:s3:::<prefix>*/*"]
    },
    {
      "Sid": "DocStorageRole",
      "Effect": "Allow",
      "Action": [
        "iam:GetRole", "iam:CreateRole", "iam:DeleteRole", "iam:PassRole",
        "iam:PutRolePolicy", "iam:GetRolePolicy", "iam:DeleteRolePolicy",
        "iam:ListRolePolicies", "iam:ListAttachedRolePolicies"
      ],
      "Resource": "arn:aws:iam::<account-id>:role/<prefix>*"
    },
    {
      "Sid": "DocStorageLambda",
      "Effect": "Allow",
      "Action": [
        "lambda:GetFunction", "lambda:CreateFunction", "lambda:DeleteFunction",
        "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration",
        "lambda:AddPermission", "lambda:GetPolicy", "lambda:RemovePermission", "lambda:InvokeFunction"
      ],
      "Resource": "arn:aws:lambda:<region>:<account-id>:function:<prefix>*"
    },
    {
      "Sid": "DocStorageHttpApi",
      "Effect": "Allow",
      "Action": ["apigateway:GET", "apigateway:POST", "apigateway:PATCH", "apigateway:DELETE"],
      "Resource": ["arn:aws:apigateway:<region>::/apis", "arn:aws:apigateway:<region>::/apis/*"]
    },
    {
      "Sid": "DocStorageLogGroup",
      "Effect": "Allow",
      "Action": ["logs:DeleteLogGroup"],
      "Resource": "arn:aws:logs:<region>:<account-id>:log-group:/aws/lambda/<prefix>*"
    },
    {
      "Sid": "DocStorageResidueDiscovery",
      "Effect": "Allow",
      "Action": ["s3:ListAllMyBuckets", "logs:DescribeLogGroups"],
      "Resource": "*"
    }
  ]
}
```

Why each block exists:

- **DocStorageTable**: the data table and the notify table (its time to live), and for the test its temp tables: `Scan` counts the rows a purge left (none), the item actions make the account that is turned off in the temp user table.
- **DocStorageBucket**: the bucket with its rules; the delete actions empty it before `--delete all` and after a test; `GetObjectTagging` is how `check_deploy.py upload` sees that an object of an upload in parts loses its tag when a write names it.
- **DocStorageRole**, **DocStorageLambda**, **DocStorageHttpApi**: the role (passed to the lambda), the lambda (invoked by the test; `RemovePermission` when the channel is turned off or its api made again), the http api and the websocket api (both are `/apis`). The `Get…` and `List…` actions are what `check_deploy.py` reads.
- **DocStorageLogGroup**: a lambda leaves its log group behind when it is deleted. Without this statement `test.py` and `--delete all` report the log group as left behind and go on; `test.py --clean` removes the ones left once it is attached.
- **DocStorageResidueDiscovery**: `test.py --clean` finds buckets and log groups by name.

The lambda itself runs as its own role, which `ensure_architect.py` writes (`role_policy_build`): its logs, `GetItem` / `Query` / `PutItem` on the user table, the rows of the data table, the objects of the data bucket (get, put, delete; for uploads in parts `AbortMultipartUpload`, `ListMultipartUploadParts` and the tagging of an object: put, delete, get. `s3:PutObject` covers creating a multipart upload, its parts and completing it); with the channel on, the rows of the notify table and `execute-api:ManageConnections` on the websocket api (posting to a channel).

## Files

```text
_doc_page_storage/
├── doc_page_storage_req.md       the requirement: the contract, and what this repository asks on top
├── doc_page_storage_impl.md      this document
├── config.yaml              example config: the prefix, the group, the limits, the channel (off), the lambda
├── config.0.yaml            authentic config (not in git)
├── config_gen.py            config loading, the resource names, the config handed to the lambda
├── config_gen.yaml          written by ensure_architect.py (not in git): the api endpoint, the names
├── ensure_architect.py      ensure / --delete all / --assume-prefix
├── check_deploy.py          the check of the deployed stack, read only
├── test.py                  local | backend (default) | api, --clean
├── test_flow.py             the contract flow, shared by local and backend
├── test_item_logic.py       unit test of the rules of an item
├── test_memory.py           in-memory stand-ins of the table and the bucket
└── backend/                 the lambda (zipped with aws_utils id_util.py, user_identity_util.py,
                             client_instance_util.py, notify_channel_util.py)
```
