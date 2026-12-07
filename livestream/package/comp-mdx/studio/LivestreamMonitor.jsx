import { useEffect, useRef } from 'react';
import { observer } from 'mobx-react-lite';
import { LoaderCircle } from 'lucide-react';
import { SegmentedControl } from '@wwf971/react-comp-misc';
import { timeTextDisplay } from '@wwf971/react-doc';
import { Fact, FactGrid } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteTable.jsx';
import { livestreamPlayerCreate, livestreamTestSignalStart } from '../player/livestream-player.js';
import { bitrateText, delayText, endReasonText, framerateText, levelPartGet, pictureText, spanText } from './livestream-format.js';
import { SIGNAL_FAILED, SIGNAL_OFF, SIGNAL_SENDING, SIGNAL_STARTING } from './LivestreamStore.js';

// The monitor of a channel: the stream checked where it was started. The picture has one size
// whatever it shows, so nothing of the page moves when the channel goes on air, starts playing or
// stops. While a sender is live the stream is played here by itself, through the same edge and the
// same engine a viewer gets it from: muted (a browser lets no page start sound unasked), with a
// meter that shows the sound is there, and the numbers of what arrives beside it. A test signal
// (a picture and a tone made in this page) is sent to the channel when no sender is at hand.
//
// The player is the module the watch page uses (../player/livestream-player.js); what it says of
// itself is kept in the store of the console (monitorById), and drawn from there.

const SOUND_SEG_LIST = [{ value: 'off', label: 'Sound off' }, { value: 'on', label: 'Sound on' }];

export const LivestreamMonitor = observer(function LivestreamMonitor({ store, serviceId, channel }) {
	const videoRef = useRef(null);
	const playerRef = useRef(null);
	const signalRef = useRef(null);
	const session = channel.session;
	const state = session?.state ?? 'offline';
	const isLive = state === 'live';
	const monitor = store.monitorGet(serviceId);
	const { player, stat, signal } = monitor;
	const isPlaying = isLive && player.status === 'playing';

	// the player of this monitor: made with its picture, ended with it
	useEffect(() => {
		playerRef.current = livestreamPlayerCreate({
			video: videoRef.current,
			onState: (next) => store.monitorPlayerSet(serviceId, next),
			onStat: (next) => store.monitorStatSet(serviceId, next),
		});
		return () => {
			playerRef.current?.stop();
			playerRef.current = null;
			signalRef.current?.stop();
			signalRef.current = null;
			store.monitorClear(serviceId);
		};
	}, [store, serviceId]);

	// while a sender is live: where the stream is played is asked, then it is played. a token asked
	// again later changes nothing of what plays: it is for the next start
	const preview = isLive ? store.previewGet(serviceId) : null;
	const isSourceReady = preview?.state === 'ready' && (preview.sourceList ?? []).length > 0;
	const playKey = isLive && isSourceReady ? `${session.sessionId}|${monitor.playAskCount ?? 0}` : '';
	useEffect(() => {
		const playerNow = playerRef.current;
		if (!playerNow) return;
		if (!playKey) {
			playerNow.stop();
			return;
		}
		playerNow.play(store.previewById.get(serviceId)?.sourceList ?? []);
	}, [store, serviceId, playKey]);

	useEffect(() => { if (videoRef.current) videoRef.current.muted = monitor.isMuted; }, [monitor.isMuted]);

	// the test signal ends with the session it was sent to
	useEffect(() => {
		if (session || !signalRef.current) return;
		signalRef.current.stop();
		signalRef.current = null;
		store.signalSet(serviceId, { status: SIGNAL_OFF, message: '' });
	}, [store, serviceId, session]);

	const playAgain = async () => {
		await store.previewRead(serviceId);
		store.monitorPatch(serviceId, { playAskCount: (store.monitorGet(serviceId).playAskCount ?? 0) + 1 });
	};
	const signalStop = () => {
		signalRef.current?.stop();
		signalRef.current = null;
		store.signalSet(serviceId, { status: SIGNAL_OFF, message: '' });
	};
	const signalStart = async () => {
		store.signalSet(serviceId, { status: SIGNAL_STARTING, message: '' });
		// the address a sender uses holds the stream key: asked now, kept by nothing of the page
		const key = await store.streamKeyRead(serviceId);
		if (key.code !== 0) {
			store.signalSet(serviceId, { status: SIGNAL_FAILED, message: key.message });
			return;
		}
		const made = await livestreamTestSignalStart({
			url: key.data.ingest.whip.url, kind: 'pattern',
			onState: (next) => {
				if (next.status === 'failed') {
					signalRef.current = null;
					store.signalSet(serviceId, { status: SIGNAL_FAILED, message: next.message });
				} else if (next.status === 'sending') store.signalSet(serviceId, { status: SIGNAL_SENDING, message: '' });
			},
		}).catch((error) => ({ state: { status: 'failed', message: String(error?.message ?? error) }, stop: () => {} }));
		if (made.state.status === 'failed') {
			store.signalSet(serviceId, { status: SIGNAL_FAILED, message: made.state.message });
			return;
		}
		signalRef.current = made;
	};

	const isSignalOurs = signal.status === SIGNAL_SENDING || signal.status === SIGNAL_STARTING;
	// why no test signal is sent now, in words ('' : one may be), and what its line says
	let signalReason = '';
	let signalSays = 'No sender at hand? A test signal checks the channel end to end.';
	if (!session) {
		signalReason = 'The channel is off air';
		signalSays = 'A test signal can be sent once the channel is on air.';
	} else if (state === 'starting') {
		signalReason = 'The engine is still starting';
		signalSays = 'A test signal can be sent once the engine is ready.';
	} else if (isLive && !isSignalOurs) {
		signalReason = 'A sender is live already';
		signalSays = 'A sender is live: no test signal is needed.';
	}
	if (isSignalOurs) signalSays = 'A test signal made in this page is being sent.';
	// what a browser says of an address it could not reach is no sentence: said in words
	if (signal.status === SIGNAL_FAILED) signalSays = `The test signal was not sent: ${/failed to fetch|networkerror|load failed/i.test(signal.message) ? 'the address of the channel was not reached' : signal.message}.`;

	const statEngine = session?.stat ?? {};
	const audioEngine = statEngine.audio;
	const levelPart = isPlaying ? levelPartGet(stat?.audioLevel) : 0;
	return (
		<div className="livestream-monitor">
			<div className="livestream-monitor-main">
				<div className="livestream-monitor-picture" data-state={isPlaying ? 'playing' : state}>
					<video ref={videoRef} className="livestream-monitor-video" autoPlay playsInline muted />
					{isPlaying ? null : <div className="livestream-monitor-says"><MonitorSays store={store} channel={channel} state={state} player={player} preview={preview} onPlayAgain={() => void playAgain()} /></div>}
					{isLive ? <span className="livestream-monitor-live" aria-hidden="true">Live</span> : null}
				</div>
				<div className="livestream-monitor-meter" title="The level of the sound that arrives here (it shows while the monitor is muted too)">
					<span className="livestream-monitor-meter-label">Sound</span>
					<span className="livestream-monitor-meter-track"><span className="livestream-monitor-meter-fill" style={{ width: `${Math.round(levelPart * 100)}%` }} /></span>
				</div>
				<div className="livestream-monitor-act">
					<SegmentedControl
						data={{ valueSelected: monitor.isMuted ? 'off' : 'on', segList: SOUND_SEG_LIST }}
						config={{ widthModeSegment: 'auto' }}
						onEvent={(eventType, eventData) => { if (eventType === 'valueSelectedChange') store.monitorMutedSet(serviceId, eventData.valueSelected !== 'on'); }}
					/>
					<span className="doc-console-grow" />
					{isSignalOurs
						? <button type="button" className="doc-button" title="Stop sending the picture and the tone made in this page" onClick={signalStop}>{signal.status === SIGNAL_STARTING ? 'Starting the test signal' : 'Stop the test signal'}</button>
						: <button type="button" className="doc-button" disabled={Boolean(signalReason)} title={signalReason || 'Send a picture and a tone made in this page to the channel, to check it without OBS'} onClick={() => void signalStart()}>Send a test signal</button>}
				</div>
				<div className="livestream-monitor-reason" data-error={signal.status === SIGNAL_FAILED ? '' : undefined}>{signalSays}</div>
			</div>
			<FactGrid isSingle>
				<Fact label="Sent picture" title="What the engine takes in from the sender">{statEngine.video ? `${pictureText(statEngine.video.width, statEngine.video.height)} · ${framerateText(statEngine.video.framerate)}` : '—'}</Fact>
				<Fact label="Sent bitrate">{bitrateText(statEngine.bitrateIn)}</Fact>
				<Fact label="Sent sound">{audioEngine ? [audioEngine.codec, audioEngine.samplerate ? `${Math.round(audioEngine.samplerate / 1000)} kHz` : '', audioEngine.channel === 2 ? 'stereo' : audioEngine.channel === 1 ? 'mono' : ''].filter(Boolean).join(' · ') : '—'}</Fact>
				<Fact label="Received here" title="What this page plays, through the edge, as a viewer does">{isPlaying && stat ? `${pictureText(stat.width, stat.height)} · ${framerateText(stat.framerate)}` : '—'}</Fact>
				<Fact label="Received bitrate">{isPlaying && stat ? bitrateText(stat.bitrate) : '—'}</Fact>
				<Fact label="Sound level">{isPlaying && stat?.isAudio ? `${Math.round((Number(stat.audioLevel) || 0) * 100)}%` : '—'}</Fact>
				<Fact label="Delay, sender to here" title="How old the picture is when this page shows it: the whole way from the sender through the engine to a viewer. Measured while the test signal is sent, whose picture carries the moment it was drawn">{isPlaying && stat && delayText(stat.delayMs) !== '—' ? delayText(stat.delayMs) : (isPlaying ? 'send the test signal to measure' : '—')}</Fact>
				<Fact label="Waits here" title="How long what arrives waits in this page before it is shown (the buffer of the player)">{isPlaying && stat ? delayText(stat.jitterBufferDelayMs) : '—'}</Fact>
				<Fact label="Lost packets">{isPlaying && stat ? String(stat.packetLost ?? 0) : '—'}</Fact>
				<Fact label="Played as">{isPlaying ? (player.kind === 'llhls' ? 'LL-HLS' : `WebRTC${player.message ? ` (${player.message})` : ''}`) : '—'}</Fact>
				<Fact label="Viewers" title="Who plays the stream now, this monitor included">{session ? String(statEngine.viewerCount ?? 0) : '—'}</Fact>
				<Fact label="Engine load">{session && statEngine.load1 !== undefined ? Number(statEngine.load1).toFixed(2) : '—'}</Fact>
			</FactGrid>
		</div>
	);
});

// what the picture says while nothing plays in it: the state of the channel, and the one thing to do
function MonitorSays({ store, channel, state, player, preview, onPlayAgain }) {
	if (state === 'offline') {
		const last = channel.sessionLast;
		return (
			<>
				<span className="livestream-monitor-title">Off air</span>
				<span>{last ? `Last on air ${timeTextDisplay(last.timeCreated)} for ${spanText(last.durationMs)}: ${endReasonText(last.endReason) || last.state}.` : 'This channel has not been on air yet.'}</span>
			</>
		);
	}
	if (state === 'starting') {
		return (
			<>
				<span className="livestream-monitor-title"><LoaderCircle size={14} aria-hidden="true" className="doc-spin" />Starting the engine</span>
				<span>A machine is booting for this channel: about a minute.</span>
			</>
		);
	}
	if (state === 'ready') {
		return (
			<>
				<span className="livestream-monitor-title">Ready: nobody sends yet</span>
				<span>Start sending from OBS (the addresses are under Send), or send a test signal.</span>
			</>
		);
	}
	// live, and not playing here
	if (preview?.state === 'error') {
		return (
			<>
				<span className="livestream-monitor-title">Live</span>
				<span>Where the stream is played could not be asked: {preview.message}</span>
				<button type="button" className="doc-button" onClick={onPlayAgain}>Try again</button>
			</>
		);
	}
	if (player.status === 'failed' || player.status === 'ended') {
		return (
			<>
				<span className="livestream-monitor-title">Live, but not played here</span>
				{/* one line per way that was tried, as the player says them ("webrtc: …; llhls: …") */}
				{(player.message || (player.status === 'ended' ? 'The stream stopped.' : 'This page could not play the stream.')).split('; ').map((line, index) => <span key={index}>{line}</span>)}
				<button type="button" className="doc-button" disabled={store.busyCount > 0} onClick={onPlayAgain}>Try again</button>
			</>
		);
	}
	return (
		<>
			<span className="livestream-monitor-title"><LoaderCircle size={14} aria-hidden="true" className="doc-spin" />Connecting to the stream</span>
			<span>{player.kind === 'llhls' ? 'Trying LL-HLS.' : player.message ? `Trying WebRTC ${player.message}.` : 'Trying WebRTC.'}</span>
		</>
	);
}
