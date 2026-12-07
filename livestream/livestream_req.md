# livestream: requirement

A person streams from OBS (or a browser) to a few viewers, in real time. It replaces a media engine that ran on a home server (`maven-media-engine.zip`: OvenMediaEngine, RTMP in, WebRTC and LL-HLS out, a Flask page with basic auth), which needed a public IPv4 address and served plain http.

## What is asked

1. **Runs on AWS, and costs only while a stream is on air.** What is expensive (the machine that takes the stream in and hands it out) is started when the person is about to stream and released after. What is kept between streams is metadata only.
2. **https everywhere a browser is.** The console, the page a viewer opens, the signalling of a stream.
3. **A service of the backend service subsystem** (`/_doc_page_service`, `@react-doc/backend_remote/service/doc/README.md`): registered there as a service template, used by accounts as instances. An account may hold several, each served independently. Who may use it is the subsystem's to say (audience, allowance).
4. **A management console that is a doc page of react-doc**: a portal of a package, placed as a product. It reaches the service through the subsystem alone; nothing of the page names where the service runs.
5. **The stream is checked from the console itself**: its picture and its sound, in real time, where the person started it.
6. **Follows the rules of this repository** (`/doc/aws_oa.md`): layered config, a name prefix, an ensure script, a test script, one shape for every answer.

## What it is not

- No recording, no transcoding ladder, no chat.
- No audience of thousands: one machine per stream, a few tens of viewers.
- No fixed monthly resource: no Elastic IP, no load balancer, no NAT gateway.

How it is built: `livestream_impl.md`.
