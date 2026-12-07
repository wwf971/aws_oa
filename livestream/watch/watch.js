// The watch page of the livestream service (index.html): a viewer with a watch link,
// https://{edge}/watch/?c={serviceId}&l={linkId}.
//
//   config.json (beside this file)   { serviceUrl }: where the backend service subsystem is asked
//   enter()   POST {serviceUrl}/public/api/call { serviceId, api: "watchEnter", params: { linkId, passcode } }
//     -> 0   { title, state: live | ready | offline, sourceList, pollSecond }
//              live      played (the player of the package, livestream-player.js beside this file)
//              ready     the engine is up and nobody sends yet: asked again
//              offline   the channel is off air: asked again
//     -> -8  reason passcodeRequired | passcodeWrong (the passcode is asked) | locked
//     -> -3  no such link
//   while it plays: the picture starts without sound (a browser lets nothing sound before a
//   gesture) and a control turns it on; when the stream ends the page asks again by itself.
//
// Everything a viewer reads is one line of state above the picture, and what stands over the
// picture while nothing plays.
import { livestreamPlayerCreate } from './livestream-player.js';

const CONFIG_NAME = 'config.json';
const POLL_SECOND_DEFAULT = 5;
const RETRY_SECOND = 10;
const HLS_SCRIPT_URL = 'https://cdn.jsdelivr.net/npm/hls.js@1.5.17/dist/hls.min.js';
const PASSCODE_STORE_PREFIX = 'livestream-watch-passcode:';

const el = (id) => document.getElementById(id);
const query = new URLSearchParams(location.search);
const serviceId = query.get('c') || '';
const linkId = query.get('l') || '';

const view = {
	title: el('title'),
	state: el('state'),
	stateText: el('state-text'),
	picture: el('picture'),
	veil: el('veil'),
	veilText: el('veil-text'),
	veilNote: el('veil-note'),
	passcodeForm: el('passcode-form'),
	passcode: el('passcode'),
	passcodeEnter: el('passcode-enter'),
	unmute: el('unmute'),
	stat: el('stat'),
	level: el('level'),
};

let serviceUrl = '';
let pollId = 0;
let isPlaying = false;
let isEntering = false;

// ------------------------------------------------------------------ the view

function stateShow(tone, text) {
	view.state.dataset.tone = tone;
	view.stateText.textContent = text;
}

function veilShow(text, note = '', noteTone = '') {
	view.veil.hidden = false;
	view.veilText.textContent = text;
	view.veilNote.textContent = note;
	view.veilNote.dataset.tone = noteTone;
}

function passcodeShow(isShown) {
	view.passcodeForm.hidden = !isShown;
	if (isShown) view.passcode.focus();
}

function statShow(stat) {
	if (!stat) {
		view.stat.textContent = '';
		view.level.style.width = '0';
		return;
	}
	const partList = [];
	if (stat.width && stat.height) partList.push(`${stat.width}×${stat.height}`);
	if (stat.framerate) partList.push(`${Math.round(stat.framerate)} fps`);
	if (stat.bitrate) partList.push(`${(stat.bitrate / 1e6).toFixed(1)} Mbps`);
	if (stat.jitterBufferDelayMs) partList.push(`buffer ${stat.jitterBufferDelayMs} ms`);
	view.stat.textContent = partList.join(' · ');
	// a level of 0..1 is quiet for most of its range: shown by its root
	view.level.style.width = `${Math.round(Math.min(1, Math.sqrt(stat.audioLevel || 0)) * 100)}%`;
}

function unmuteShow() {
	view.unmute.hidden = !(isPlaying && view.picture.muted);
}

// ---------------------------------------------------------------- the player

let hlsPromise = null;
// hls.js, for a browser that plays no LL-HLS by itself: loaded only when the player asks for it
function hlsGet() {
	if (!hlsPromise) {
		hlsPromise = new Promise((resolve, reject) => {
			const script = document.createElement('script');
			script.src = HLS_SCRIPT_URL;
			script.onload = () => resolve(window.Hls);
			script.onerror = () => reject(new Error('hls.js did not load'));
			document.head.appendChild(script);
		});
	}
	return hlsPromise;
}

const player = livestreamPlayerCreate({
	video: view.picture,
	hlsGet,
	onStat: statShow,
	onState: (state) => {
		if (state.status === 'connecting') {
			stateShow('busy', 'Connecting');
			if (!isPlaying) veilShow('Connecting…');
		} else if (state.status === 'playing') {
			isPlaying = true;
			view.veil.hidden = true;
			stateShow('ok', state.kind === 'llhls' ? 'Live (LL-HLS)' : 'Live');
			unmuteShow();
		} else if (state.status === 'ended' || state.status === 'failed') {
			const wasPlaying = isPlaying;
			isPlaying = false;
			statShow(null);
			unmuteShow();
			stateShow(wasPlaying ? 'plain' : 'error', wasPlaying ? 'The stream ended' : 'Not playing');
			veilShow(wasPlaying ? 'The stream ended' : 'The stream could not be played', wasPlaying ? 'Waiting for it to come back.' : 'Trying again.');
			// the channel is asked again: it may be off air, or send again in a moment
			pollLater(wasPlaying ? 3 : RETRY_SECOND);
		}
	},
});

// ------------------------------------------------------------------ entering

function passcodeKept() {
	try {
		return sessionStorage.getItem(PASSCODE_STORE_PREFIX + linkId) || '';
	} catch (error) {
		return '';
	}
}

function passcodeKeep(passcode) {
	try {
		if (passcode) sessionStorage.setItem(PASSCODE_STORE_PREFIX + linkId, passcode);
		else sessionStorage.removeItem(PASSCODE_STORE_PREFIX + linkId);
	} catch (error) { /* a browser that keeps nothing: the passcode is asked again */ }
}

function pollLater(second) {
	clearTimeout(pollId);
	pollId = setTimeout(() => enter(passcodeKept()), Math.max(1, second) * 1000);
}

async function watchEnterAsk(passcode) {
	let response;
	try {
		response = await fetch(`${serviceUrl}/public/api/call`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			cache: 'no-store',
			body: JSON.stringify({ serviceId, api: 'watchEnter', params: passcode ? { linkId, passcode } : { linkId } }),
		});
	} catch (error) {
		return { code: -9, message: 'the service was not reached' };
	}
	const answer = await response.json().catch(() => null);
	if (!answer || typeof answer.code !== 'number') return { code: -1, message: `the service answered ${response.status}` };
	return answer;
}

async function enter(passcode) {
	if (isEntering || isPlaying) return;
	isEntering = true;
	clearTimeout(pollId);
	const answer = await watchEnterAsk(passcode);
	isEntering = false;
	const data = answer.data || {};
	if (answer.code === 0) {
		passcodeKeep(passcode);
		passcodeShow(false);
		if (data.title) {
			view.title.textContent = data.title;
			document.title = data.title;
		}
		if (data.state === 'live' && Array.isArray(data.sourceList) && data.sourceList.length) {
			player.play(data.sourceList);
			return;
		}
		if (data.state === 'ready') {
			stateShow('busy', 'About to start');
			veilShow('The stream has not started yet', 'It begins here by itself.');
		} else {
			stateShow('plain', 'Off air');
			veilShow('The channel is off air', 'This page waits for the stream.');
		}
		pollLater(Number(data.pollSecond) || POLL_SECOND_DEFAULT);
		return;
	}
	if (answer.code === -8 && (data.reason === 'passcodeRequired' || data.reason === 'passcodeWrong')) {
		passcodeKeep('');
		stateShow('plain', 'Passcode asked');
		veilShow('This stream asks for a passcode', data.reason === 'passcodeWrong' ? 'That passcode is not the one of this link.' : '', data.reason === 'passcodeWrong' ? 'error' : '');
		passcodeShow(true);
		view.passcode.select();
		return;
	}
	if (answer.code === -8 && data.reason === 'locked') {
		passcodeShow(false);
		stateShow('error', 'Closed for a while');
		veilShow('Too many wrong passcodes', 'This link is closed for a while. Try again later.', 'error');
		pollLater(60);
		return;
	}
	if (answer.code === -3) {
		passcodeShow(false);
		stateShow('error', 'No such link');
		veilShow('This link does not exist', 'It was removed, or its address is not complete.', 'error');
		return;
	}
	passcodeShow(false);
	stateShow('error', 'Not reached');
	veilShow('The stream could not be asked for', `${answer.message || 'no answer'}. Trying again.`, 'error');
	pollLater(RETRY_SECOND);
}

function passcodeSubmit() {
	const passcode = view.passcode.value.trim();
	if (!passcode) return;
	view.veilNote.textContent = '';
	enter(passcode);
}

// ------------------------------------------------------------------ the start

function actionBind(element, run) {
	element.addEventListener('click', run);
	element.addEventListener('keydown', (event) => {
		if (event.key === 'Enter' || event.key === ' ') {
			event.preventDefault();
			run();
		}
	});
}

async function start() {
	actionBind(view.passcodeEnter, passcodeSubmit);
	view.passcodeForm.addEventListener('submit', (event) => {
		event.preventDefault();
		passcodeSubmit();
	});
	actionBind(view.unmute, () => {
		view.picture.muted = false;
		const playing = view.picture.play();
		if (playing && playing.catch) playing.catch(() => {});
		unmuteShow();
	});
	view.picture.addEventListener('volumechange', unmuteShow);
	stateShow('plain', '');
	if (!serviceId || !linkId) {
		stateShow('error', 'No such link');
		veilShow('This address is not a watch link', 'A watch link is given by whoever streams.', 'error');
		return;
	}
	try {
		const config = await (await fetch(CONFIG_NAME, { cache: 'no-store' })).json();
		serviceUrl = String(config.serviceUrl || '').replace(/\/+$/, '');
	} catch (error) {
		serviceUrl = '';
	}
	if (!serviceUrl) {
		stateShow('error', 'Not set up');
		veilShow('This page is not set up', 'It does not say where the service is asked.', 'error');
		return;
	}
	enter(passcodeKept());
}

start();
