# livestream: implementation

What is asked: `livestream_req.md`. The backend service subsystem this service is registered at: `/_doc_page_service/doc_page_service_impl.md`, and the contract it answers there: `@react-doc/backend_remote/service/doc/remote-service-contract.md#the-provider-contract`.

## The whole in one picture

```text
OBS / a browser ──WHIP (https)──┐                     ┌──WebRTC signalling (wss)── a viewer's page
                 ──RTMP─────────┼─────────┐           │  LL-HLS (https)            the console preview
                                ▼         ▼           ▼
                        ┌─ the edge: one CloudFront distribution ─┐
                        │  /e/{serviceId}/…  -> the engine on air │   https for everything a
                        │  /watch/…          -> the watch page    │   browser opens
                        └───────────────┬─────────────────────────┘
                                        │ http :3333          media: UDP, straight to the engine
                                        ▼
                        ┌─ the engine: one EC2 instance per channel ON AIR ─┐
                        │  OvenMediaEngine (docker, host network)           │   started by sessionStart,
                        │  the agent: admission, reports, the dead man      │   ended by sessionStop, the
                        └───────────────┬───────────────────────────────────┘   end time, or silence
                                        │ engineReport (https, an api answered to anybody)
                                        ▼
a console (a doc page) ──► the backend service subsystem ──► the provider: one function
     api/call              /_doc_page_service                the script backend/livestream_service.py
                                                             its table, EC2, the key value store of the edge
```

Nothing but the engine costs by the hour. Between streams there are rows of a table, a function, a distribution and a security group.

## Concepts

- **A channel** is one instance of the service template `livestream` (mode `multiple`): what one stream is sent to and watched at. An account holds several, each with its own key, links, history and engine. Its name and its settings are the name and the config of the instance, kept by the subsystem.
- **The stream key** of a channel is what a sender proves itself with. It stays the same from one stream to the next, so OBS is set up once; it is replaced on request.
- **A session** is one time on air: an engine started, used and ended. Its state is kept as its history (`stateList`: each state with its time), the current one being the last.
- **The engine** is the machine of a session: an EC2 instance running OvenMediaEngine, made for that session and terminated with it. Nothing is kept on it.
- **A watch link** lets viewers in without an account: an id that is hard to guess, an optional passcode, an end.
- **The edge** is the one address everything a browser opens goes through, with https: a CloudFront distribution that sends `/e/{serviceId}/…` to the engine that channel has on air.

## Session states

```text
              sessionStart                      the agent says ready        a sender is taken in
 (off air) ───────────────► starting ───────────────► ready ─────────────────► live
                               │                        │  ▲                    │
                               │ the engine never       │  └── the sender left ─┘
                               │ reported (10 min)      │
                               ▼                        ▼   sessionStop · the end time ·
                            failed                   stopping   no sender for idleStopMinute
                                                        │
                                                        ▼
                                                      ended   (endReason: stopped | timeUp | idle | engineGone)
```

**Three things end a session, each alone enough**, so an engine is never left running:

| who | when | how |
| --- | --- | --- |
| the person | `sessionStop` | the provider terminates the instance |
| the provider | the end time of the session | a schedule made with the session invokes the provider (`sessionEnd`) |
| the engine itself | its end time passed, or no sender for `idleStopMinute`, or it was told to stop in the answer of a report | the agent shuts the machine down; an instance that shuts down terminates |

Whatever reads a channel afterwards (`channelGet`) finds an engine that is gone and closes the session (`engineGone`).

## The api

The script `backend/livestream_service.py` (`class Livestream(Service)`); every api is declared with `@api`, and what the subsystem answers of it (`GET /template/openrpc?templateName=livestream`) is the reference. In short:

| api | caller | what |
| --- | --- | --- |
| `channelGet()` | page | the channel: its settings as they hold, the hint of its key, how to send (`ingest`), the session on air, its links, the profiles and regions it may choose |
| `streamKeyGet()` | page | the key itself (shown on request, never in a listing) |
| `streamKeyRotate()` | page | a new key; the old one stops working at the next session |
| `sessionStart({ durationMinute? })` | page | an engine started. `-2` when the channel is on air |
| `sessionStop()` | page | the session ended, the engine terminated |
| `sessionExtend({ minute })` | page | a later end time |
| `sessionList({ limit? })` | page | the sessions the channel had, the newest first |
| `previewGet()` | page | where the person watches their own stream now: sources with a token of a few minutes |
| `linkCreate`, `linkUpdate`, `linkRemove` | page | the watch links |
| `watchEnter({ linkId, passcode? })` | **public** | a viewer let in: the title, whether it is on air, the sources |
| `engineReport({ sessionId, token, state, stat })` | **public** | the agent of an engine saying how it is; answered with what it should do |

The settings of a channel are its instance config (`configDefineList`): `profile` (which engine and what it does to the picture), `region` (where the engine runs), `durationMinute` (how long a session lasts when nothing is said), `idleStopMinute`, `isLlhlsOn`.

## Rows

One table (`pk`, `sk`), everything below the account and the instance:

```text
pk u#{userId}
  sk channel#{serviceId}                 the channel: key, keyHash, sessionIdActive, timeCreated, timeKeyMade
  sk session#{serviceId}#{sessionId}     a session: state, stateList, isOpen, region, profileName,
                                         engine { instanceId, instanceType, publicName, publicIp, pricePerHourUsd },
                                         timeEndPlanned, secret, reportHash, timeReport, stat (the last report), endReason
  sk link#{serviceId}#{linkId}           a watch link: name, passcode, timeExpire, isEnabled, enterCount, failCount, timeFailLock
```

- A session id is an `ms_48` id, so the sessions of a channel sort by time. A link id is a random id of 16 characters.
- **Nothing points from a link to its channel**: the address of a watch page names both (`?c={serviceId}&l={linkId}`), the subsystem finds the account of the instance, and the row is read by its key.
- **The key and the passcodes are kept as they are**, in a table only the provider reads: their owner sees them again whenever they set a sender up or tell a viewer. An engine is handed the hash of the key, never the key.

## Who is let onto the engine

OvenMediaEngine asks before it takes a sender in or lets a viewer play (its admission webhook). **The one it asks is the agent on the same machine**, which decides from what the provider gave it when the engine was started, and asks nobody:

| who | sends | the agent checks |
| --- | --- | --- |
| a sender | `…?key={stream key}` | the hash of the key |
| a viewer, the console | `…?t={token}` | the token: signed with the secret of the session, not ended |

```text
token = v1.{payload}.{signature}          both base64url
payload = { k: "play", e: <unix seconds it ends>, l: <linkId, when a link made it> }
signature = HMAC-SHA256(secret of the session, payload text)
```

- **A token is made by the provider** (`previewGet`: 10 minutes, renewed by the console; `watchEnter`: until the session ends or the link does).
- **The key of a channel reaches an engine as its hash only.**
- A link that is disabled or removed lets nobody new in; who is watching stays until the session ends.
- **A passcode typed wrong too often closes its link for a while** (`limit.passcode_fail_max`, `passcode_lock_minute`): the api that lets viewers in is answered to anybody, so it counts.

## The engine

```text
sessionStart
  -> a session row: starting, a secret, a report token, the end time
  -> EC2 RunInstances: the type and image of the profile, in the region of the channel,
     shutdown = terminate, tags (name-prefix, serviceId, sessionId), user data = the boot script
  -> a schedule at the end time
the machine boots (about fifty seconds from going on air to ready, measured)
  -> the engine config and the agent written, the agent started (its dead man watches from then on)
  -> the agent reports "booting" with the public name of the machine
     -> the provider writes the edge entry e/{serviceId} -> that name; the session stays starting
  -> the image of the engine pulled (docker is in the machine image already: the image ECS runs
     on; with the plain one the boot installs docker, a minute more), the engine started on the
     network of the machine itself
  -> the engine answers on the machine, AND the edge sends the channel there (the agent asks the edge)
     -> the agent reports "ready"; the session: ready
a sender connects (WHIP through the edge, or RTMP straight)
  -> the agent reports "live" with what flows (bitrate, picture, viewers); the session: live
every 10 seconds: a report; its answer says go on, a later end time, or stop
before it shuts the machine down: one last report, "stopping", with why (idle, timeUp, told)
```

- **No credentials are on the machine**: it has no role. What it needs it was handed in its user data (the boot script, gzipped: `livestream_engine.py`, `engine_user_data_build`), and what it says it says through an api answered to anybody, proving itself with the report token of its session.
- **The agent** (`engine/engine_agent.py`, standard library only) is the admission server, the reporter and the dead man in one process. **It never stops on an error**: a report that is refused, fails or reaches nobody leaves the machine running until its own end time; only an answer that is done and says stop ends it. Below it there is one more net: the machine shuts itself down a day after its boot whatever the agent does.
- **The profile** of a channel says the machine and the transcoding: `passthrough` (the picture as it is sent; a small machine) or `transcode-720p` (re-encoded to 1280x720 without B-frames; two cores). Both hand out Opus for WebRTC and AAC for LL-HLS. The engine config is one template (`engine/engine_server.xml`) whose parts the profile and the settings of the channel choose.
- **Senders**: WHIP is the one whose address never changes (`https://{edge}/e/{serviceId}/app/stream?direction=whip&key=…`) and is encrypted. RTMP goes straight to the machine (`rtmp://{its name}:1935/app`, stream key `stream?key=…`), whose name is new every session and is shown while it is on air.
- **Media** (WebRTC) flows over UDP between a browser and the machine, encrypted by WebRTC itself; only the signalling needs the edge. A viewer whose network lets no UDP out is served through the TCP relay of the engine (`…?transport=relay`), which the player tries by itself.
- **A sender decides the picture format.** OBS and most browsers send H.264, which every viewer plays and LL-HLS needs. A browser that cannot encode H.264 sends VP8 by WHIP: WebRTC viewers play it, LL-HLS does not (the profile `transcode-720p` re-encodes it for both).
- **The machine is tried zone by zone**: a zone that does not offer the type, or has none left, is passed over for the next default subnet of the region.

## The edge

One CloudFront distribution, a function at the viewer request, a key value store:

```text
/e/{serviceId}/{rest}    the function reads e/{serviceId} of the store
                           found:    the origin of this request becomes http://{engine name}:3333, the path /{rest}
                           missing:  503 { code: -4, message: "the channel is not on air" }
/watch/*                 the watch page, from a private bucket (/watch/ is answered with its index.html)
```

The provider writes an entry with the first report of an engine and removes it when its session ends, so nothing of the distribution is deployed again for a stream.

- **A new entry takes the edge half a minute to see** (25 to 40 seconds, measured; a removal is seen within two). So the edge is told where a channel goes on air while its machine still boots (the report "booting", some forty seconds before the engine is up), and **a session is said ready only when a browser would reach it**: the agent asks the edge for the channel itself (`edgeProbeUrl`), and says ready once the edge no longer answers "not on air". An edge that never does is not waited for longer than two minutes.

- **The origin is named per request** (`cf.updateRequestOrigin` of the function): the behaviour `/e/*` has a placeholder origin nothing answers at, caches nothing, lets every method through (a WHIP post, a websocket upgrade) and hands the engine every header of the viewer but `Host`.
- **The engine is served below a path, so nothing it hands out may name a path from the root.** The playlist of LL-HLS is made with chunk lists relative to itself (the playlist `llhls` of the engine config, `HLSChunklistPathDepth` 0); the default one names `/app/stream/…`, which the edge would look for in its bucket.
- **The key value store takes requests signed with sigv4a only.** The provider function carries the package `awscrt` for it (`engine_architect.py`: `LAMBDA_REQUIREMENT_LIST`). A script of this machine may run a python `awscrt` has no build for, so `livestream_edge.py` gives botocore a signer of its own there, on the package `cryptography` (`edge_client_make`).
- **A store made a moment ago is not read by the function at once** (more than a minute passed in the first run).

## The watch page and the player

- **The player** (`package/comp-mdx/player/livestream-player.js`) is one module without a framework: the WebRTC signalling of the engine, the numbers of what is received (bitrate, picture size, frames, the level of the sound, the delay), LL-HLS where WebRTC fails. The console and the watch page both use it.
- **The test signal** of the same module sends a picture made in the browser (moving bars, a clock with its zone) and a tone by WHIP, with no camera and no microphone. **The picture carries the moment it was drawn** as a row of black and white cells along its bottom; a player that shows it reads the row back and says how long the whole way took (`stat.delayMs`: from this browser to the engine and back to the screen). So a person who sends the test signal and watches the preview sees the picture, hears the tone, and reads the real delay.
- **The level of the sound is measured from the sound itself** once the person has touched the page, so it moves while the picture is still muted (a browser plays nothing aloud before a gesture, and says a level of zero for what it does not play).
- **The watch page** (`watch/`) is a static page at the edge: `https://{edge}/watch/?c={serviceId}&l={linkId}`. It asks `watchEnter` at the subsystem, asks the passcode when the link has one, waits when the channel is off air, and plays.
- **The console** is the react-doc package `package/` (`livestream`): the portal Livestream. It finds the subsystem by what its doc page says (`.doc-page/service.yaml`: a backend, and that it relies on `livestream`).

## Files

```text
config.yaml, config_gen.py     the config of the sub-project, its names, what the provider is told
ensure_architect.py            the role of the product in the user pool, the table, the provider function,
                               the schedule group, the security group of every region, the edge
service_register.py            the template registered at the subsystem (asks the provider what it exposes)
ensure_frontend.py             the watch page placed at the edge
backend/
  lambda_function.py           the provider in lambda: the script behind the frame of aws_utils
  livestream_service.py        the script: channels, sessions, links, the two apis answered to anybody
  livestream_engine.py         what an engine is started with (the boot script), and the launcher of EC2
  livestream_token.py          tokens: made by the provider, checked by the agent
  livestream_edge.py           the entries of the edge
  livestream_store.py          the table on aws (numbers with a fraction written as decimals)
engine/                        what runs on the machine: engine_agent.py (with its test), engine_server.xml
edge/edge-function.js          the function of the distribution
engine_architect.py            the security groups and the edge, as steps of ensure_architect.py and alone
engine_local.py                the engine and the agent on this machine, in docker; the watch page against them
engine_check.py                the engine and the edge proved on aws without the provider: one machine,
                               a stream sent and watched (engine_check_play.mjs: a browser without a window)
watch/                         the watch page
package/                       the react-doc package livestream: the console (mode and portal), the player
script-page/                   the doc pages made of the package: for the product (product-page.mjs), served
                               on this machine against the deployed subsystem (site-dev.mjs) or the local one
page-id.yaml                   the ids of the objects of the product page, kept so its portal keeps its address
livestream_store_local.py      the provider on this machine: stand-ins for everything of aws
test.py, local_serve.py        the service on this machine, in memory, with an engine that is none
check_deploy.py                the deployed service: accounts, a channel, a real engine, a stream sent and watched
```

The product is made by `/_doc_page_deploy/product_livestream_make.py`, beside the other product scripts.

## Scripts, in the order of a first deployment

```text
/_doc_page_service    ensure_architect.py         the backend service subsystem (once for the deployment)
/livestream           ensure_architect.py         everything of this sub-project; nothing that costs by the hour
                      service_register.py         the template at the subsystem; again after the script changed
                      ensure_frontend.py          the watch page
                      check_deploy.py             https: reads only; flow: a real engine for a few minutes
/_doc_page_config     config.0.yaml               signUp.policyByName.livestream: who may register at the
                      ensure_architect.py         product, given the role product-livestream
/_doc_page_deploy     product_livestream_make.py push, then make      the console as a product
```

- **After a change of the script, the agent or the engine config**: `ensure_architect.py` (the provider carries all three), then `service_register.py` (a declaration that changed is a new version of the template; one that did not is left as it is).
- **After a change of the console or the player**: `product_livestream_make.py push`, then `upgrade`; the watch page uses the same player: `ensure_frontend.py`.
- **Who may make a channel** is said by `use` of the config only when the template is first registered. Afterwards it is the subsystem's (`@react-doc/backend_remote/service/doc/README.md#who-may-use-a-service`): change it in the console Services, or at the maintenance door of the subsystem.

## Tests

| | what | needs |
| --- | --- | --- |
| `python3 test.py` | the script behind the frame of a provider, and registered at the subsystem of this machine: 124 checks, in memory. Its table refuses a write the table on aws would refuse | nothing of aws |
| `python3 engine/engine_agent_test.py` | what the agent decides (admission, the dead man, a report's answer) | nothing |
| `python3 engine_local.py` | the engine and the agent in docker on this machine | docker, ffmpeg |
| `python3 engine_check.py` | one real engine through the edge, without the provider | aws, ffmpeg, node with playwright |
| `python3 check_deploy.py` | the whole deployed service as a person uses it | the same |

`local_serve.py --seed` (launch-dev `livestream-local`, port 45211) is what the console is developed against: the subsystem in memory, an engine that only changes its states.

## IAM policy of the deploy user

What `ensure_architect.py`, `engine_check.py` and `check_deploy.py` call beyond what the other sub-projects need (`/doc/aws_oa_impl.md#denied-aws-calls` says how a denied call is reported and added). Replace `<account-id>` and `<prefix>`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Sid": "EngineGroup", "Effect": "Allow",
      "Action": ["ec2:DescribeVpcs", "ec2:DescribeSubnets", "ec2:DescribeSecurityGroups", "ec2:CreateSecurityGroup",
                 "ec2:AuthorizeSecurityGroupIngress", "ec2:RevokeSecurityGroupIngress", "ec2:DeleteSecurityGroup", "ec2:CreateTags"],
      "Resource": "*" },
    { "Sid": "EngineCheck", "Effect": "Allow",
      "Action": ["ec2:RunInstances", "ec2:DescribeInstances", "ec2:DescribeInstanceAttribute", "ec2:GetConsoleOutput", "ec2:TerminateInstances"],
      "Resource": "*" },
    { "Sid": "EngineImage", "Effect": "Allow", "Action": ["ssm:GetParameter"],
      "Resource": ["arn:aws:ssm:*::parameter/aws/service/ecs/optimized-ami/*", "arn:aws:ssm:*::parameter/aws/service/ami-amazon-linux-latest/*"] },
    { "Sid": "Edge", "Effect": "Allow",
      "Action": ["cloudfront:CreateDistribution", "cloudfront:GetDistribution", "cloudfront:GetDistributionConfig", "cloudfront:UpdateDistribution",
                 "cloudfront:DeleteDistribution", "cloudfront:ListDistributions", "cloudfront:TagResource", "cloudfront:CreateInvalidation",
                 "cloudfront:CreateOriginAccessControl", "cloudfront:GetOriginAccessControl", "cloudfront:ListOriginAccessControls",
                 "cloudfront:UpdateOriginAccessControl", "cloudfront:DeleteOriginAccessControl",
                 "cloudfront:CreateFunction", "cloudfront:DescribeFunction", "cloudfront:GetFunction", "cloudfront:UpdateFunction",
                 "cloudfront:PublishFunction", "cloudfront:TestFunction", "cloudfront:DeleteFunction",
                 "cloudfront:CreateKeyValueStore", "cloudfront:DescribeKeyValueStore", "cloudfront:ListKeyValueStores", "cloudfront:DeleteKeyValueStore",
                 "cloudfront-keyvaluestore:DescribeKeyValueStore", "cloudfront-keyvaluestore:GetKey", "cloudfront-keyvaluestore:ListKeys",
                 "cloudfront-keyvaluestore:PutKey", "cloudfront-keyvaluestore:DeleteKey"],
      "Resource": "*" },
    { "Sid": "EdgeBucket", "Effect": "Allow", "Action": ["s3:*"], "Resource": ["arn:aws:s3:::<prefix>--edge", "arn:aws:s3:::<prefix>--edge/*"] },
    { "Sid": "Session", "Effect": "Allow",
      "Action": ["scheduler:GetScheduleGroup", "scheduler:CreateScheduleGroup", "scheduler:DeleteScheduleGroup", "scheduler:ListSchedules"],
      "Resource": "arn:aws:scheduler:*:<account-id>:schedule-group/<prefix>--session" },
    { "Sid": "Provider", "Effect": "Allow",
      "Action": ["lambda:GetFunction", "lambda:CreateFunction", "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration", "lambda:DeleteFunction",
                 "lambda:AddPermission", "lambda:RemovePermission", "lambda:GetPolicy", "lambda:InvokeFunction"],
      "Resource": ["arn:aws:lambda:*:<account-id>:function:<prefix>--provider", "arn:aws:lambda:*:<account-id>:function:*--doc-page-service--api"] },
    { "Sid": "Role", "Effect": "Allow",
      "Action": ["iam:GetRole", "iam:CreateRole", "iam:DeleteRole", "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:PassRole"],
      "Resource": ["arn:aws:iam::<account-id>:role/<prefix>--provider-role", "arn:aws:iam::<account-id>:role/<prefix>--scheduler-role"] },
    { "Sid": "Table", "Effect": "Allow",
      "Action": ["dynamodb:DescribeTable", "dynamodb:CreateTable", "dynamodb:UpdateTable", "dynamodb:DeleteTable"],
      "Resource": "arn:aws:dynamodb:*:<account-id>:table/<prefix>--data" },
    { "Sid": "ProductRole", "Effect": "Allow", "Action": ["cognito-idp:GetGroup", "cognito-idp:CreateGroup"], "Resource": "arn:aws:cognito-idp:*:<account-id>:userpool/*" }
  ]
}
```

What the provider function itself may do is narrower, and written where it is made (`ensure_architect.py`: `provider_role_policy_build`): the rows of its table, engines launched with the tag of this deployment and **only what carries that tag terminated**, the entries of the edge store, the schedules of its own group.
