<!-- The package livestream: the console a person works their channels of the livestream from, as a mode of a frontend object and as a portal. This document says what the console is, how a doc page names the service it works, the walk of one stream from making a channel to going off air, how a sender is set up, what costs and when, and how viewers are let in. The service behind it: @aws_oa/livestream/livestream_impl.md. The backend service subsystem it is asked through: @react-doc/backend_remote/service/doc/README.md. -->

# livestream: the Console

A person streams from OBS, or from a browser, to the people they give a link. The **livestream** is the service that carries the stream; this package is its **console**: the page a person makes their channels in, takes one on air, checks the stream where it was started, and lets viewers in.

<!--renderComp=DiagramText-->
```text
 a sender                    the channel on air                    viewers
┌──────────────────┐        ┌──────────────────────────┐        ┌──────────────────┐
│ OBS, or a browser│  WHIP  │ its engine: one machine, │ WebRTC │ a watch link,    │
│ set up once with │ ─────► │ started when the channel │ ─────► │ opened without   │
│ the address of   │ (RTMP) │ goes on air, released    │(LL-HLS)│ an account       │
│ the channel      │        │ when it goes off         │        │                  │
└──────────────────┘        └──────────────────────────┘        └──────────────────┘
                                         ▲
                 the console: makes the channel, switches it on air and off,
                 plays the stream as a viewer gets it, gives the links
```

## The concepts

- **A channel** is what one stream is sent to and watched at. It has a name, a **stream key** a sender proves itself with, its **watch links**, its settings and its history. An account holds several, each on its own.
- **On air** is a state of a channel, and the only thing that costs: going on air starts **an engine** (a machine that takes the stream in and hands it out), going off air releases it. Off air, a channel is a few rows of a table.
- **A session** is one time on air. It ends when its owner says so, when its time is up, or when nobody sent for a while: an engine is never left running by forgetting it.
- **The monitor** plays the stream in the console as a viewer gets it: through the same edge, from the same engine. What is seen and heard there is what viewers see and hear.
- **A watch link** is an address anybody opens without an account. It may ask a passcode, and may end.

## A studio in a doc page

The console is a mode and a portal of a frontend object of the type `livestream.studio`. **The object keeps nothing**: no address, no channel. Two things are said elsewhere, each by whoever owns it:

| what | said by | where |
| --- | --- | --- |
| where services are asked, and who signs in | the doc page | `.doc-page/service.yaml`: a service backend (a backend service subsystem) |
| that the page relies on the livestream | the doc page | the same file: `requireList` names the service template `livestream` |
| the channels | the account signed in | at the backend service subsystem: each channel an instance of that template |

```yaml
# .doc-page/service.yaml of a doc page that shows the console
backendList:
  - id: cloud
    type: remote-service.subsystem
    label: Cloud
    config: { url: https://… }           # the backend service subsystem: the one address the page knows
    auth: { provider: frontend:w6… }     # who signs in
requireList:
  - template: livestream
    backend: cloud
```

- **Nothing of the page says where the livestream runs.** The page knows the subsystem; the subsystem carries every call to whoever provides the template (`@react-doc/backend_remote/service/doc/README.md#how-a-doc-page-relies-on-a-service`).
- **Everybody who opens the page has channels of their own**: a channel is kept for the account signed in. So one page serves every account, as a product does.
- **Who may make a channel, and how many**, is the subsystem's to say (the audience of the template, an allowance of the account). The console shows it (`2 of 3`), and says why when a channel cannot be made.
- The page of this package names the subsystem run on this machine (`launch-dev livestream-local`): [the console on this machine](console.md).

## One stream, start to end

<!--renderComp=DiagramText-->
```text
Channels          New channel               made at once, named by the service
  the channel     ⋯ Rename…                 what it is called
    Send          Copy (OBS: Server)        into OBS, once: the address never changes
    Off air | On air   -> On air            how long; about what it costs
                  Starting  (about a minute: a machine boots)
                  Ready     nobody sends yet
    OBS           Start Streaming
                  Live      the monitor plays it; the numbers of what arrives
    Watch links   New link, a click copies  given to viewers
    Off air | On air   -> Off air           the engine is released
    Sessions      one more row              when, how long, why it ended, about what it cost
```

1. **Make a channel.** `New channel` makes one at once. What a form would ask is changed afterwards, where it is shown: its name from its `⋯`, its settings under Settings.
2. **Set up the sender, once** ([below](#setting-up-a-sender)).
3. **Go on air.** The switch `Off air | On air` shows the state by its marked half; a click on the other half asks: how long, and says about what the session costs. The head then says the state, the time left, and the cost so far; `+30 min` moves the end.
4. **Send, and check.** Once a sender is live, the monitor plays the stream by itself, muted (a browser lets no page start sound unasked), with a meter that shows the sound is there. `Sound on` lets it be heard.
5. **Let viewers in.** A watch link is made at once; a click on its row copies its address.
6. **Go off air.** The engine is released, and whoever watches is cut off.

## Setting up a sender

| | OBS as WHIP | RTMP |
| --- | --- | --- |
| where in OBS | Settings › Stream › Service: **WHIP** | Settings › Stream › Service: Custom |
| Server | the address of the channel (Send › OBS: Server › Copy) | the server of the engine (Send › RTMP: Server) |
| key | none: the address holds it; Bearer Token stays empty | Send › RTMP: Stream key |
| changes | **never**: set up once | **every session**: the engine is another machine each time |
| on its way | encrypted (https, then WebRTC) | not encrypted |

- **WHIP is the way to use.** RTMP is for a sender that has no WHIP.
- **In OBS**: keyframe interval 1 s, no B-frames, about 3000 kbps at 1280x720 and 30 frames, a hardware encoder where there is one. A stream sent with B-frames plays with a stutter over WebRTC; the profile `720p` of a channel re-encodes it for a sender that cannot be set up.
- **The stream key is shown on request** (Send › Show), and `Copy` copies an address with the key in it without showing it. `New key…` replaces it: whatever was set up with the old one is set up again.
- **No sender at hand**: `Send a test signal` sends a picture (moving bars, a clock with its zone) and a tone made in the page, by WHIP, as OBS would. The monitor then plays what came back through the engine: the channel checked end to end.

## What costs, and when

| | costs |
| --- | --- |
| a channel off air | nothing |
| a channel on air | its engine, by the hour, from Starting until the session ends. The console says "about" what: the price of the machine of its profile in its region |
| viewers | what is sent to them (a stream of 2 Mbps is about 0.9 GB an hour for each viewer) |

**Three things end a session, each alone enough**: its owner (`Off air`), its end time, and the engine itself when nobody sent for the time its settings say. So the most a forgotten channel costs is one session.

## Letting viewers in

A watch link is an address of the watch page of the livestream. Whoever opens it is asked the passcode when the link has one, waits when the channel is off air, and is shown the stream when it is live.

| of a link | from its `⋯`, or a right click |
| --- | --- |
| its name | Rename… (only its owner sees it: it tells the links apart) |
| a passcode | Passcode… (typed wrong too often, the link is closed for a while) |
| an end | Ends… (never, or so many hours from now) |
| off, for a while | Turn off: nobody new is let in; who is watching stays until the session ends |

## The places of the console

| place | what |
| --- | --- |
| `/` | the channels: whether each is on air, its engine, when it was last on air, who watches |
| `/{serviceId}` | one channel: the head with the switch; how a stream goes through it (sender, engine, viewers); Monitor, Send, Watch links, Settings, Sessions |

The settings of a channel are a draft until `Save`: the profile (the machine of the engine, and what it does to the picture), the region (where the engine runs: near the sender and the viewers is best), how long a session lasts, after how long without a sender it ends, and whether viewers are offered LL-HLS where their browser cannot play WebRTC. What is changed while on air holds from the next session.

## Files

```text
doc-package.yaml, type.yaml       the package; the type livestream.studio with its mode and its portal
comp-mdx/studio/                  the console
  LivestreamStudio.jsx              what the console is for the frame every console shares (its spec):
                                    where the service is asked, its places, what opens over it
  LivestreamStore.js                its state: the channels, what was read of each, the writes
  LivestreamApi.js, livestream-api.js   the livestream as the console asks it, over the subsystem's client
  LivestreamPlaceList.jsx           the channels
  LivestreamPlaceChannel.jsx        one channel
  LivestreamMonitor.jsx             the monitor
  LivestreamDialog.jsx              the menus and the dialogs
  livestream-format.js              how its things are said (pure; livestream-format.test.js)
comp-mdx/portal/                  the portal Livestream: the console in the whole window
comp-mdx/player/                  the player and the test signal, shared with the watch page
.doc-page/                        the package as a doc page: a studio that works the subsystem of this machine
```

The frame, the table of a place, the dialogs and the menus are those of every console of the remote backend (`@react-doc/backend_remote/console/doc/README.md`); the client of the subsystem is the package `remote-service`.
