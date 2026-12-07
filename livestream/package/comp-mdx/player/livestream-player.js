// The player of a livestream, and the test signal: one module without a framework and without an
// import, used as it is by the watch page (a copy of this file beside it) and by the console (a
// component hands it a <video>). It knows the engine only by the addresses it is handed
// (@aws_oa/livestream/livestream_impl.md#the-watch-page-and-the-player).
//
//   livestreamPlayerCreate({ video, onState, onStat, hlsGet? }) -> { play(sourceList), stop(), statGet(), pc }
//     sourceList   [{ kind: 'webrtc', url: 'wss://…?t=…' }, { kind: 'llhls', url: 'https://….m3u8?t=…' }]:
//                  tried in their order. a webrtc source is tried as it is, then once more through
//                  the tcp relay of the engine (for a network that lets no udp out)
//     onState      ({ status: 'idle' | 'connecting' | 'playing' | 'failed' | 'ended', kind, message })
//     onStat       about once a second while playing: { bitrate, width, height, framerate,
//                  audioLevel (0..1), audioBitrate, packetLost, jitterBufferDelayMs, isAudio,
//                  isVideo, timeMs, delayMs }
//                  audioLevel: measured here from the sound itself once the person has touched
//                  the page (so it moves while the picture is still muted); before that, what
//                  the browser says of what it plays out, which is 0 while muted
//                  delayMs: how old the picture is when it is shown, from the moment it was made
//                  to the screen, when the picture carries a time code (the test signal below
//                  does, sent from a machine with the same clock: this one); else null
//     hlsGet       optional, async () -> the Hls class of hls.js, for a browser that does not play
//                  LL-HLS itself. this module never loads it
//     pc           the RTCPeerConnection while a webrtc source plays, else null
//
//   livestreamTestSignalStart({ url, kind, onState? }) -> { stop(), state, stream }
//     publishes a picture made here (moving bars, a clock with its zone) and a tone to url by WHIP:
//     a canvas and WebAudio, no camera and no microphone. kind: 'pattern'. the picture carries
//     the moment it was drawn as a row of black and white cells at its bottom (the time code): a
//     player that shows it says how long the way through the engine took (stat.delayMs)
//
// The signalling of a webrtc source is the one of OvenMediaEngine, over a websocket:
//
//   -> { command: 'request_offer' }
//   <- { command: 'offer', id, peer_id, sdp: { type, sdp }, candidates: [...], iceServers? | ice_servers? }
//   -> { command: 'answer', id, peer_id, sdp }
//   -> { command: 'candidate', id, peer_id, candidates: [candidate] }     <- the same, from the engine
//   <- { command: 'ping' }   -> { command: 'pong' }
//   -> { command: 'stop', id }                                            when the player leaves

const STATUS_IDLE = 'idle';
const STATUS_CONNECTING = 'connecting';
const STATUS_PLAYING = 'playing';
const STATUS_FAILED = 'failed';
const STATUS_ENDED = 'ended';

const KIND_WEBRTC = 'webrtc';
const KIND_LLHLS = 'llhls';

// how long one attempt may take to show something before the next source is tried
const CONNECT_TIMEOUT_MS = 12000;
const STAT_INTERVAL_MS = 1000;
// a connection that says "disconnected" may come back: it is given this long
const DISCONNECT_GRACE_MS = 5000;
const TRANSPORT_RELAY = 'relay';
const HLS_TYPE = 'application/vnd.apple.mpegurl';

export function livestreamPlayerCreate({ video, onState, onStat, hlsGet }) {
	let state = { status: STATUS_IDLE, kind: '', message: '' };
	let stat = null;
	// one attempt at one source: what it holds, so stop() ends exactly that
	let attempt = null;
	// a new play() or stop() makes every older attempt stale
	let generation = 0;

	const stateSet = (status, kind, message = '') => {
		state = { status, kind, message };
		if (typeof onState === 'function') onState(state);
	};

	const attemptEnd = () => {
		const one = attempt;
		attempt = null;
		if (!one) return;
		one.isEnded = true;
		clearTimeout(one.timeoutId);
		clearTimeout(one.graceId);
		clearInterval(one.statId);
		if (one.delayWatch) one.delayWatch.stop();
		if (one.levelWatch) one.levelWatch.stop();
		if (one.ws) {
			try {
				if (one.ws.readyState === 1 && one.offerId !== undefined) one.ws.send(JSON.stringify({ command: 'stop', id: one.offerId }));
				one.ws.onclose = null;
				one.ws.close();
			} catch (error) { /* closed already */ }
		}
		if (one.pc) one.pc.close();
		if (one.hls) one.hls.destroy();
		if (video) {
			video.srcObject = null;
			if (one.isSrcSet) {
				video.removeAttribute('src');
				video.load();
			}
		}
	};

	// the sources as attempts: a webrtc source twice, the second time through the tcp relay
	const attemptListBuild = (sourceList) => {
		const list = [];
		(sourceList || []).forEach((source) => {
			if (!source || !source.url) return;
			if (source.kind === KIND_WEBRTC) {
				list.push({ kind: KIND_WEBRTC, url: source.url, isRelay: transportOf(source.url) === TRANSPORT_RELAY });
				if (!transportOf(source.url)) list.push({ kind: KIND_WEBRTC, url: urlQueryAdd(source.url, 'transport', TRANSPORT_RELAY), isRelay: true });
			} else if (source.kind === KIND_LLHLS) list.push({ kind: KIND_LLHLS, url: source.url });
		});
		return list;
	};

	const play = (sourceList) => {
		attemptEnd();
		generation += 1;
		const mine = generation;
		const list = attemptListBuild(sourceList);
		const messageList = [];
		const next = (index) => {
			if (mine !== generation) return;
			attemptEnd();
			if (index >= list.length) {
				stateSet(STATUS_FAILED, '', messageList.join('; ') || 'nothing to play');
				return;
			}
			const source = list[index];
			stateSet(STATUS_CONNECTING, source.kind, source.isRelay ? 'through the relay' : '');
			const fail = (message) => {
				if (mine !== generation) return;
				messageList.push(`${source.kind}${source.isRelay ? ' (relay)' : ''}: ${message}`);
				next(index + 1);
			};
			const end = (message) => {
				if (mine !== generation) return;
				attemptEnd();
				stateSet(STATUS_ENDED, source.kind, message);
			};
			if (source.kind === KIND_WEBRTC) webrtcStart(source, fail, end);
			else hlsStart(source, fail, end);
		};
		next(0);
	};

	const stop = () => {
		generation += 1;
		attemptEnd();
		stat = null;
		stateSet(STATUS_IDLE, '');
	};

	// ---------------------------------------------------------------- webrtc

	const webrtcStart = (source, fail, end) => {
		const one = { kind: KIND_WEBRTC, ws: null, pc: null, offerId: undefined, peerId: undefined, isEnded: false, isPlaying: false, statBefore: null };
		attempt = one;
		const playingSet = () => {
			if (one.isEnded || one.isPlaying) return;
			one.isPlaying = true;
			clearTimeout(one.timeoutId);
			stateSet(STATUS_PLAYING, KIND_WEBRTC, source.isRelay ? 'through the relay' : '');
			one.delayWatch = delayWatchStart(video);
			one.statId = setInterval(() => webrtcStatRead(one), STAT_INTERVAL_MS);
		};
		const lost = (message) => {
			if (one.isEnded) return;
			// before anything played: the next source. after: the stream ended (the sender left, the engine stopped)
			if (one.isPlaying) end(message);
			else fail(message);
		};
		one.timeoutId = setTimeout(() => lost('nothing arrived in time'), CONNECT_TIMEOUT_MS);
		let ws;
		try {
			ws = new WebSocket(source.url);
		} catch (error) {
			lost(`the address does not open (${messageOf(error)})`);
			return;
		}
		one.ws = ws;
		const send = (message) => {
			if (ws.readyState === 1) ws.send(JSON.stringify(message));
		};
		ws.onopen = () => send({ command: 'request_offer' });
		ws.onerror = () => lost('the signalling was not reached, or refused');
		ws.onclose = () => lost(one.isPlaying ? 'the stream ended' : 'the signalling closed');
		ws.onmessage = (event) => {
			if (one.isEnded) return;
			let message;
			try {
				message = JSON.parse(event.data);
			} catch (error) {
				return;
			}
			if (!message || typeof message !== 'object') return;
			if (message.error) {
				lost(`the engine says: ${typeof message.error === 'string' ? message.error : JSON.stringify(message.error)}`);
				return;
			}
			if (message.command === 'ping') send({ command: 'pong' });
			else if (message.command === 'offer') offerTake(message);
			else if (message.command === 'candidate' && one.pc) candidateListAdd(one.pc, message.candidates);
			else if (message.command === 'stop') lost('the stream ended');
		};

		const offerTake = async (message) => {
			if (one.pc) return;
			one.offerId = message.id;
			one.peerId = message.peer_id;
			const iceServerList = iceServerListRead(message.iceServers || message.ice_servers);
			const pc = new RTCPeerConnection({
				iceServers: iceServerList,
				// the relay is asked for: nothing but the relay is tried (a network that lets no udp out)
				iceTransportPolicy: source.isRelay && iceServerList.length ? 'relay' : 'all',
			});
			one.pc = pc;
			const stream = new MediaStream();
			one.levelWatch = levelWatchStart(stream);
			pc.ontrack = (trackEvent) => {
				stream.addTrack(trackEvent.track);
				if (video && video.srcObject !== stream) {
					video.srcObject = stream;
					const playing = video.play();
					if (playing && playing.catch) playing.catch(() => { /* a browser that wants a gesture first: the page offers one */ });
				}
			};
			pc.onicecandidate = (iceEvent) => {
				if (iceEvent.candidate) send({ id: one.offerId, peer_id: one.peerId, command: 'candidate', candidates: [iceEvent.candidate] });
			};
			pc.onconnectionstatechange = () => {
				if (one.isEnded) return;
				clearTimeout(one.graceId);
				if (pc.connectionState === 'connected') playingSet();
				else if (pc.connectionState === 'failed') lost('the media did not get through');
				else if (pc.connectionState === 'disconnected') one.graceId = setTimeout(() => lost('the media stopped arriving'), DISCONNECT_GRACE_MS);
				else if (pc.connectionState === 'closed') lost('the connection closed');
			};
			try {
				await pc.setRemoteDescription(message.sdp);
				candidateListAdd(pc, message.candidates);
				const answer = await pc.createAnswer();
				// the engine sends stereo opus: the answer must say so, or a browser plays it as mono
				const sdp = opusStereoKeep(message.sdp.sdp, answer.sdp);
				const description = { type: answer.type, sdp };
				send({ id: one.offerId, peer_id: one.peerId, command: 'answer', sdp: description });
				await pc.setLocalDescription(description);
			} catch (error) {
				lost(`the offer of the engine was not taken (${messageOf(error)})`);
			}
		};
	};

	const webrtcStatRead = async (one) => {
		if (one.isEnded || !one.pc) return;
		let report;
		try {
			report = await one.pc.getStats();
		} catch (error) {
			return;
		}
		if (one.isEnded) return;
		const now = { timeMs: Date.now(), videoByte: 0, audioByte: 0, width: 0, height: 0, framerate: 0, audioLevel: 0, packetLost: 0, delaySum: 0, delayCount: 0, isAudio: false, isVideo: false };
		report.forEach((entry) => {
			if (entry.type !== 'inbound-rtp') return;
			const kind = entry.kind || entry.mediaType;
			if (kind === 'video') {
				now.isVideo = true;
				now.videoByte += entry.bytesReceived || 0;
				now.width = entry.frameWidth || now.width;
				now.height = entry.frameHeight || now.height;
				now.framerate = entry.framesPerSecond || now.framerate;
				now.frameDecoded = entry.framesDecoded || 0;
				now.packetLost += entry.packetsLost || 0;
				now.delaySum += entry.jitterBufferDelay || 0;
				now.delayCount += entry.jitterBufferEmittedCount || 0;
			} else if (kind === 'audio') {
				now.isAudio = true;
				now.audioByte += entry.bytesReceived || 0;
				now.audioLevel = Math.max(now.audioLevel, entry.audioLevel || 0);
				now.packetLost += entry.packetsLost || 0;
			}
		});
		const before = one.statBefore;
		one.statBefore = now;
		const second = before ? Math.max(0.001, (now.timeMs - before.timeMs) / 1000) : 0;
		const delayCount = before ? now.delayCount - before.delayCount : now.delayCount;
		const delaySum = before ? now.delaySum - before.delaySum : now.delaySum;
		stat = {
			bitrate: before ? Math.max(0, Math.round((now.videoByte - before.videoByte) * 8 / second)) : 0,
			width: now.width,
			height: now.height,
			// a browser that does not say the frames of a second: counted from the frames decoded
			framerate: now.framerate || (before && now.frameDecoded !== undefined ? Math.round((now.frameDecoded - (before.frameDecoded || 0)) / second) : 0),
			audioLevel: Math.max(now.audioLevel, (one.levelWatch && one.levelWatch.read()) || 0),
			audioBitrate: before ? Math.max(0, Math.round((now.audioByte - before.audioByte) * 8 / second)) : 0,
			packetLost: now.packetLost,
			jitterBufferDelayMs: delayCount > 0 ? Math.round(delaySum / delayCount * 1000) : 0,
			frameDecoded: now.frameDecoded || 0,
			isAudio: now.isAudio,
			isVideo: now.isVideo,
			timeMs: now.timeMs,
			delayMs: one.delayWatch ? one.delayWatch.take() : null,
		};
		if (typeof onStat === 'function') onStat(stat);
	};

	// ----------------------------------------------------------------- ll-hls

	const hlsStart = async (source, fail, end) => {
		const one = { kind: KIND_LLHLS, isEnded: false, isPlaying: false, hls: null, isSrcSet: false, frameBefore: null };
		attempt = one;
		if (!video) {
			fail('no picture to play into');
			return;
		}
		const playingSet = () => {
			if (one.isEnded || one.isPlaying) return;
			one.isPlaying = true;
			clearTimeout(one.timeoutId);
			stateSet(STATUS_PLAYING, KIND_LLHLS);
			one.delayWatch = delayWatchStart(video);
			one.statId = setInterval(() => hlsStatRead(one), STAT_INTERVAL_MS);
		};
		const lost = (message) => {
			if (one.isEnded) return;
			if (one.isPlaying) end(message);
			else fail(message);
		};
		one.timeoutId = setTimeout(() => lost('nothing arrived in time'), CONNECT_TIMEOUT_MS);
		video.addEventListener('playing', playingSet, { once: true });
		const isNative = Boolean(video.canPlayType && video.canPlayType(HLS_TYPE));
		if (isNative) {
			one.isSrcSet = true;
			video.onerror = () => lost('the playlist did not play');
			video.onended = () => lost('the stream ended');
			video.src = source.url;
			const playing = video.play();
			if (playing && playing.catch) playing.catch(() => { /* a gesture first */ });
			return;
		}
		let Hls = null;
		try {
			Hls = typeof hlsGet === 'function' ? await hlsGet() : null;
		} catch (error) {
			Hls = null;
		}
		if (one.isEnded) return;
		if (!Hls || !Hls.isSupported || !Hls.isSupported()) {
			lost('this browser does not play LL-HLS by itself');
			return;
		}
		const hls = new Hls({ lowLatencyMode: true, backBufferLength: 30 });
		one.hls = hls;
		hls.on(Hls.Events.ERROR, (_name, data) => {
			if (data && data.fatal) lost(`the playlist did not play (${data.details || data.type})`);
		});
		hls.loadSource(source.url);
		hls.attachMedia(video);
		hls.on(Hls.Events.MANIFEST_PARSED, () => {
			const playing = video.play();
			if (playing && playing.catch) playing.catch(() => { /* a gesture first */ });
		});
	};

	const hlsStatRead = (one) => {
		if (one.isEnded || !video) return;
		const quality = video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
		const frame = quality ? quality.totalVideoFrames : 0;
		const timeMs = Date.now();
		const before = one.frameBefore;
		one.frameBefore = { frame, timeMs };
		stat = {
			bitrate: 0,
			width: video.videoWidth || 0,
			height: video.videoHeight || 0,
			framerate: before ? Math.round((frame - before.frame) / Math.max(0.001, (timeMs - before.timeMs) / 1000)) : 0,
			audioLevel: 0,
			audioBitrate: 0,
			packetLost: 0,
			jitterBufferDelayMs: 0,
			frameDecoded: frame,
			isAudio: true,
			isVideo: (video.videoWidth || 0) > 0,
			timeMs,
			delayMs: one.delayWatch ? one.delayWatch.take() : null,
		};
		if (typeof onStat === 'function') onStat(stat);
	};

	return {
		play,
		stop,
		statGet: () => stat,
		stateGet: () => state,
		get pc() {
			return attempt && attempt.pc ? attempt.pc : null;
		},
	};
}

// -------------------------------------------------------------- test signal

const SIGNAL_WIDTH = 1280;
const SIGNAL_HEIGHT = 720;
const SIGNAL_RATE = 30;
const SIGNAL_TONE_HZ = 440;
const SIGNAL_TONE_GAIN = 0.12;
const ICE_GATHER_TIMEOUT_MS = 2500;
const BAR_COLOR_LIST = ['#c0c0c0', '#c0c000', '#00c0c0', '#00c000', '#c000c0', '#c00000', '#0000c0'];

export async function livestreamTestSignalStart({ url, kind = 'pattern', onState }) {
	if (kind !== 'pattern') throw new Error(`no such test signal: ${kind}`);
	const signal = { state: { status: STATUS_CONNECTING, message: '' }, stream: null, pc: null, stop: () => {} };
	const stateSet = (status, message = '') => {
		signal.state = { status, message };
		if (typeof onState === 'function') onState(signal.state);
	};

	// the picture: bars that move, the time with its zone, a counter of frames
	const canvas = document.createElement('canvas');
	canvas.width = SIGNAL_WIDTH;
	canvas.height = SIGNAL_HEIGHT;
	const context = canvas.getContext('2d');
	let frame = 0;
	const draw = () => {
		frame += 1;
		const barWidth = SIGNAL_WIDTH / BAR_COLOR_LIST.length;
		const shift = (frame * 4) % SIGNAL_WIDTH;
		for (let index = 0; index < BAR_COLOR_LIST.length + 1; index += 1) {
			context.fillStyle = BAR_COLOR_LIST[index % BAR_COLOR_LIST.length];
			context.fillRect(Math.round(index * barWidth - (shift % barWidth)), 0, Math.ceil(barWidth) + 1, SIGNAL_HEIGHT);
		}
		context.fillStyle = 'rgba(0, 0, 0, 0.72)';
		context.fillRect(0, SIGNAL_HEIGHT / 2 - 110, SIGNAL_WIDTH, 220);
		context.fillStyle = '#ffffff';
		context.textAlign = 'center';
		context.font = '600 44px system-ui, -apple-system, "Segoe UI", sans-serif';
		context.fillText('Test signal', SIGNAL_WIDTH / 2, SIGNAL_HEIGHT / 2 - 40);
		context.font = '600 72px system-ui, -apple-system, "Segoe UI", sans-serif';
		context.fillText(clockText(new Date()), SIGNAL_WIDTH / 2, SIGNAL_HEIGHT / 2 + 44);
		context.font = '400 28px system-ui, -apple-system, "Segoe UI", sans-serif';
		context.fillText(`frame ${frame}`, SIGNAL_WIDTH / 2, SIGNAL_HEIGHT / 2 + 92);
		timecodeDraw(context, SIGNAL_WIDTH, SIGNAL_HEIGHT, Date.now());
	};
	draw();
	// a timer, not the frames of the page: a tab in the background still sends
	const drawId = setInterval(draw, Math.round(1000 / SIGNAL_RATE));
	const streamVideo = canvas.captureStream(SIGNAL_RATE);

	// the sound: a quiet tone
	const AudioContextClass = window.AudioContext || window.webkitAudioContext;
	const audioContext = new AudioContextClass();
	const oscillator = audioContext.createOscillator();
	oscillator.frequency.value = SIGNAL_TONE_HZ;
	const gain = audioContext.createGain();
	gain.gain.value = SIGNAL_TONE_GAIN;
	const audioOut = audioContext.createMediaStreamDestination();
	oscillator.connect(gain).connect(audioOut);
	oscillator.start();
	if (audioContext.state === 'suspended') audioContext.resume().catch(() => {});

	const stream = new MediaStream([...streamVideo.getVideoTracks(), ...audioOut.stream.getAudioTracks()]);
	signal.stream = stream;
	const pc = new RTCPeerConnection();
	signal.pc = pc;
	let resourceUrl = '';
	let isStopped = false;
	signal.stop = () => {
		if (isStopped) return;
		isStopped = true;
		clearInterval(drawId);
		try {
			oscillator.stop();
		} catch (error) { /* stopped already */ }
		audioContext.close().catch(() => {});
		stream.getTracks().forEach((track) => track.stop());
		pc.close();
		// the engine is told the sender left (it would notice by itself after a while)
		if (resourceUrl) fetch(resourceUrl, { method: 'DELETE' }).catch(() => {});
		stateSet('stopped');
	};

	try {
		stream.getTracks().forEach((track) => {
			const transceiver = pc.addTransceiver(track, { direction: 'sendonly', streams: [stream] });
			if (track.kind === 'video') h264Prefer(transceiver);
		});
		pc.onconnectionstatechange = () => {
			if (isStopped) return;
			if (pc.connectionState === 'connected') stateSet('sending');
			else if (pc.connectionState === 'failed') {
				stateSet(STATUS_FAILED, 'the media did not get through to the engine');
			}
		};
		await pc.setLocalDescription(await pc.createOffer());
		await iceGatherWait(pc, ICE_GATHER_TIMEOUT_MS);
		const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/sdp' }, body: pc.localDescription.sdp });
		const text = await response.text();
		if (!response.ok) {
			let message = `the engine answered ${response.status}`;
			if (response.status === 401 || response.status === 403) message = 'the engine refused the stream key';
			if (response.status === 503) message = 'the channel is not on air';
			throw new Error(message);
		}
		const location = response.headers.get('Location');
		if (location) resourceUrl = livestreamWhipResourceUrlGet(url, location);
		await pc.setRemoteDescription({ type: 'answer', sdp: text });
	} catch (error) {
		const message = messageOf(error);
		signal.stop();
		stateSet(STATUS_FAILED, message);
	}
	return signal;
}

// --------------------------------------------------------------- time code
//
// The moment a picture was drawn, written into the picture itself: a row of cells along its
// bottom, white for 1 and black for 0, large enough to come through an encoder unharmed.
//
//   white black | 32 bits of the unix milliseconds (the low 32, the high bit first) | 4 bits: the
//   xor of the 8 groups of four | black white
//
// A player that finds the row in the picture it shows knows how old that picture is, as long as
// the clock that drew it is its own (the test signal sent and watched from one machine).

const TIMECODE_CELL_COUNT = 40;
const TIMECODE_BIT_COUNT = 32;
const TIMECODE_HEIGHT_PART = 28 / 720;
const TIMECODE_MODULO = 4294967296;
// a picture older than this is no measurement: another clock drew it
const TIMECODE_DELAY_MAX_MS = 60000;
const TIMECODE_SAMPLE_WIDTH = 4;

function timecodeBitListBuild(timeMs) {
	const value = Math.floor(timeMs % TIMECODE_MODULO);
	const dataList = [];
	for (let index = TIMECODE_BIT_COUNT - 1; index >= 0; index -= 1) dataList.push(Math.floor(value / 2 ** index) % 2);
	const parityList = [0, 0, 0, 0];
	dataList.forEach((bit, index) => {
		parityList[index % 4] ^= bit;
	});
	return [1, 0, ...dataList, ...parityList, 0, 1];
}

function timecodeDraw(context, width, height, timeMs) {
	const cellWidth = width / TIMECODE_CELL_COUNT;
	const stripHeight = Math.round(height * TIMECODE_HEIGHT_PART);
	timecodeBitListBuild(timeMs).forEach((bit, index) => {
		context.fillStyle = bit ? '#ffffff' : '#000000';
		context.fillRect(Math.round(index * cellWidth), height - stripHeight, Math.ceil(cellWidth), stripHeight);
	});
}

// the unix milliseconds (their low 32 bits) the picture a video shows now was drawn at, or null
// when its bottom row is no time code
function timecodeRead(video, canvas) {
	const width = video.videoWidth;
	const height = video.videoHeight;
	if (!width || !height) return null;
	const stripHeight = Math.max(2, Math.round(height * TIMECODE_HEIGHT_PART));
	canvas.width = TIMECODE_CELL_COUNT * TIMECODE_SAMPLE_WIDTH;
	canvas.height = 2;
	const context = canvas.getContext('2d', { willReadFrequently: true });
	let pixel;
	try {
		// the middle band of the row, each cell squeezed to a few pixels
		context.drawImage(video, 0, height - stripHeight * 0.75, width, stripHeight * 0.5, 0, 0, canvas.width, canvas.height);
		pixel = context.getImageData(0, 0, canvas.width, 1).data;
	} catch (error) {
		return null;
	}
	const bitList = [];
	for (let index = 0; index < TIMECODE_CELL_COUNT; index += 1) {
		const at = (index * TIMECODE_SAMPLE_WIDTH + Math.floor(TIMECODE_SAMPLE_WIDTH / 2)) * 4;
		const light = (pixel[at] + pixel[at + 1] + pixel[at + 2]) / 3;
		// a cell that is neither dark nor light: no time code here
		if (light > 96 && light < 160) return null;
		bitList.push(light >= 160 ? 1 : 0);
	}
	if (bitList[0] !== 1 || bitList[1] !== 0 || bitList[TIMECODE_CELL_COUNT - 2] !== 0 || bitList[TIMECODE_CELL_COUNT - 1] !== 1) return null;
	const dataList = bitList.slice(2, 2 + TIMECODE_BIT_COUNT);
	const parityList = [0, 0, 0, 0];
	let value = 0;
	dataList.forEach((bit, index) => {
		parityList[index % 4] ^= bit;
		value = value * 2 + bit;
	});
	if (parityList.some((bit, index) => bit !== bitList[2 + TIMECODE_BIT_COUNT + index])) return null;
	return value;
}

// the level of the sound of a stream, measured from the sound itself (the root of the mean square
// of the last moments, 0..1): it does not depend on whether anything is played out, so it moves
// while the picture is muted. a browser lets a page listen only after the person has touched it:
// read() answers null until then.
function levelWatchStart(stream) {
	const AudioContextClass = typeof window !== 'undefined' ? window.AudioContext || window.webkitAudioContext : null;
	if (!AudioContextClass) return { read: () => null, stop: () => {} };
	let context = null;
	let analyser = null;
	let buffer = null;
	const isReady = () => {
		if (!stream.getAudioTracks().length) return false;
		if (!context) {
			// asked for before the person touched the page, a browser only warns: not asked for
			if (navigator.userActivation && !navigator.userActivation.hasBeenActive) return false;
			context = new AudioContextClass();
			analyser = context.createAnalyser();
			analyser.fftSize = 1024;
			context.createMediaStreamSource(stream).connect(analyser);
			buffer = new Float32Array(analyser.fftSize);
		}
		if (context.state === 'suspended') context.resume().catch(() => {});
		return context.state === 'running';
	};
	return {
		read: () => {
			if (!isReady()) return null;
			analyser.getFloatTimeDomainData(buffer);
			let sum = 0;
			for (let index = 0; index < buffer.length; index += 1) sum += buffer[index] * buffer[index];
			return Math.min(1, Math.sqrt(sum / buffer.length));
		},
		stop: () => {
			if (context) context.close().catch(() => {});
			context = null;
		},
	};
}

// how old the picture a video shows is, read frame by frame; take() answers the middle one of
// what was read since it was last asked (null: the picture carries no time code)
function delayWatchStart(video) {
	if (!video || typeof document === 'undefined') return { take: () => null, stop: () => {} };
	const canvas = document.createElement('canvas');
	let list = [];
	let isStopped = false;
	let timerId = 0;
	const read = () => {
		if (isStopped) return;
		const timeMs = timecodeRead(video, canvas);
		if (timeMs !== null) {
			const delay = ((Date.now() % TIMECODE_MODULO) - timeMs + TIMECODE_MODULO) % TIMECODE_MODULO;
			if (delay < TIMECODE_DELAY_MAX_MS) list.push(delay);
		}
		next();
	};
	const next = () => {
		if (isStopped) return;
		// with every frame shown, where the browser says when that is; else a few times a second
		if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(read);
		else timerId = setTimeout(read, 200);
	};
	next();
	return {
		take: () => {
			const taken = list.slice().sort((one, other) => one - other);
			list = [];
			return taken.length ? Math.round(taken[Math.floor(taken.length / 2)]) : null;
		},
		stop: () => {
			isStopped = true;
			clearTimeout(timerId);
		},
	};
}

// ------------------------------------------------------------------ pieces

function messageOf(error) {
	return String((error && error.message) || error);
}

function transportOf(url) {
	try {
		return (new URL(url).searchParams.get('transport') || '').toLowerCase();
	} catch (error) {
		return '';
	}
}

function urlQueryAdd(url, name, value) {
	return `${url}${url.includes('?') ? '&' : '?'}${name}=${encodeURIComponent(value)}`;
}

// the ice servers of an offer of the engine, as a browser takes them
function iceServerListRead(list) {
	if (!Array.isArray(list)) return [];
	return list.filter((one) => one && one.urls).map((one) => ({
		urls: one.urls,
		username: one.username || one.user_name,
		credential: one.credential,
	}));
}

function candidateListAdd(pc, list) {
	(Array.isArray(list) ? list : []).forEach((candidate) => {
		if (candidate && candidate.candidate) pc.addIceCandidate(candidate).catch(() => { /* one that does not apply */ });
	});
}

// when the offer says stereo for opus, the answer says it too
function opusStereoKeep(offerSdp, answerSdp) {
	const offerMatch = /a=rtpmap:(\d+) opus\/48000\/2/i.exec(offerSdp || '');
	if (!offerMatch || !new RegExp(`a=fmtp:${offerMatch[1]} [^\\r\\n]*stereo=1`).test(offerSdp)) return answerSdp;
	const answerMatch = /a=rtpmap:(\d+) opus\/48000\/2/i.exec(answerSdp || '');
	if (!answerMatch) return answerSdp;
	const line = new RegExp(`(a=fmtp:${answerMatch[1]} [^\\r\\n]*)`);
	const found = line.exec(answerSdp);
	if (!found || /stereo=1/.test(found[1])) return answerSdp;
	return answerSdp.replace(line, '$1;stereo=1');
}

// h264 first among what the browser can send: every viewer plays it, and LL-HLS needs it
function h264Prefer(transceiver) {
	if (!transceiver.setCodecPreferences || !window.RTCRtpSender || !RTCRtpSender.getCapabilities) return;
	const capability = RTCRtpSender.getCapabilities('video');
	if (!capability || !capability.codecs) return;
	const isH264 = (codec) => /h264/i.test(codec.mimeType);
	// the constrained baseline profile first (no B-frames)
	const rank = (codec) => (isH264(codec) ? (/profile-level-id=42e0/i.test(codec.sdpFmtpLine || '') ? 0 : 1) : 2);
	const list = capability.codecs.slice().sort((one, other) => rank(one) - rank(other));
	if (!list.some(isH264)) return;
	try {
		transceiver.setCodecPreferences(list);
	} catch (error) { /* the order the browser has */ }
}

function iceGatherWait(pc, timeoutMs) {
	if (pc.iceGatheringState === 'complete') return Promise.resolve();
	return new Promise((resolve) => {
		const done = () => {
			clearTimeout(timeoutId);
			pc.removeEventListener('icegatheringstatechange', check);
			resolve();
		};
		const check = () => {
			if (pc.iceGatheringState === 'complete') done();
		};
		const timeoutId = setTimeout(done, timeoutMs);
		pc.addEventListener('icegatheringstatechange', check);
	});
}

// 2026-12-07 04:44:10 +09
function clockText(date) {
	const pad = (value) => String(value).padStart(2, '0');
	const offsetMin = -date.getTimezoneOffset();
	const zone = `${offsetMin < 0 ? '-' : '+'}${pad(Math.trunc(Math.abs(offsetMin) / 60))}`;
	return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())} ${zone}`;
}

// The session of a sender, as the engine names it after taking it in (the header Location of its
// answer): an address from the root of the ENGINE. An engine reached below a path (the edge serves
// it at /e/{channel}/…) names the session without that path, so the path is put back: the address
// asked ends with the path the engine itself saw, and the name of the session begins with it.
//
//   asked  https://edge/e/abc/app/stream?direction=whip     named  /app/stream/Xy12?direction=whip
//   ->     https://edge/e/abc/app/stream/Xy12?direction=whip
//   asked  http://engine:3333/app/stream?direction=whip     ->     as named
export function livestreamWhipResourceUrlGet(url, location) {
	const asked = new URL(url);
	const named = new URL(location, url);
	if (named.origin !== asked.origin || named.pathname.startsWith(asked.pathname)) return named.toString();
	const path = asked.pathname;
	for (let index = path.indexOf('/', 1); index > 0; index = path.indexOf('/', index + 1)) {
		if (named.pathname.startsWith(path.slice(index))) {
			named.pathname = path.slice(0, index) + named.pathname;
			break;
		}
	}
	return named.toString();
}
