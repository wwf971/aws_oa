// A browser without a window that plays a livestream with the player of the package
// (package/comp-mdx/player/livestream-player.js), or sends its test signal, and says what it saw as
// one json line: what engine_check.py and engine_local.py prove a stream with.
//
//   node engine_check_play.mjs --play '<json of a source list>' [--seconds 20]
//   node engine_check_play.mjs --signal <whip url> [--seconds 20]
//   node engine_check_play.mjs --signal <whip url> --play '<json>'      sends and plays at once
//     --wait-playing 30    how long a source may take to play before it counts as not playing
//     --screenshot FILE    the picture as the browser shows it at the end
//
//   -> { play: { state, stateList, stat, statMax: { audioLevel, bitrate, framerate, frameDecoded },
//                kindPlayed, secondToPlaying, picture, delayList: how old the picture was, second by
//                second, when it carries a time code (the test signal) }, signal: { state, sent: what the sender encodes } }
//
// playwright is found where the workspace keeps it (a node_modules above this folder), or in the
// folder PLAYWRIGHT_DIR names.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const DIR_SELF = path.dirname(fileURLToPath(import.meta.url));
const PATH_PLAYER = path.join(DIR_SELF, 'package/comp-mdx/player/livestream-player.js');

function argMapRead(argList) {
	const argMap = {};
	for (let index = 0; index < argList.length; index += 1) {
		const key = argList[index];
		if (!key.startsWith('--')) throw new Error(`an option starts with "--": ${key}`);
		const value = argList[index + 1];
		if (value === undefined || value.startsWith('--')) argMap[key.slice(2)] = true;
		else {
			argMap[key.slice(2)] = value;
			index += 1;
		}
	}
	return argMap;
}

async function chromiumGet() {
	const require = createRequire(process.env.PLAYWRIGHT_DIR ? path.join(process.env.PLAYWRIGHT_DIR, 'x.js') : import.meta.url);
	return require('playwright').chromium;
}

const PAGE = `<!doctype html><html><head><meta charset="utf-8"><title>livestream check</title></head>
<body style="margin:0;background:#111"><video id="picture" autoplay playsinline style="width:640px;height:360px;background:#000"></video>
<script type="module">
import { livestreamPlayerCreate, livestreamTestSignalStart } from '/livestream-player.js';
window.check = { play: null, signal: null };
window.signalStart = async (url) => {
	const signal = await livestreamTestSignalStart({ url, kind: 'pattern', onState: (state) => { window.check.signal = { state }; } });
	window.check.signal = { state: signal.state };
	window.signalHeld = signal;
};
window.playStart = (sourceList) => {
	const video = document.getElementById('picture');
	const result = { state: null, stateList: [], stat: null, statMax: { audioLevel: 0, bitrate: 0, framerate: 0, frameDecoded: 0, audioBitrate: 0 }, kindPlayed: '', secondToPlaying: null, delayList: [] };
	const timeStart = Date.now();
	window.check.play = result;
	const player = livestreamPlayerCreate({
		video,
		onState: (state) => {
			result.state = state;
			result.stateList.push(state.status + (state.kind ? ':' + state.kind : '') + (state.message ? ' (' + state.message + ')' : ''));
			if (state.status === 'playing' && result.secondToPlaying === null) {
				result.kindPlayed = state.kind;
				result.secondToPlaying = (Date.now() - timeStart) / 1000;
			}
		},
		onStat: (stat) => {
			result.stat = stat;
			if (typeof stat.delayMs === 'number') result.delayList.push(stat.delayMs);
			Object.keys(result.statMax).forEach((key) => { result.statMax[key] = Math.max(result.statMax[key], stat[key] || 0); });
		},
	});
	window.playerHeld = player;
	player.play(sourceList);
};
window.signalStatRead = async () => {
	const pc = window.signalHeld?.pc;
	if (!pc) return null;
	const stat = { framesPerSecond: 0, framesEncoded: 0, width: 0, height: 0, codec: '', encoder: '', limitation: '' };
	const report = await pc.getStats();
	const codecById = {};
	report.forEach((entry) => { if (entry.type === 'codec') codecById[entry.id] = entry.mimeType; });
	report.forEach((entry) => {
		if (entry.type !== 'outbound-rtp' || entry.kind !== 'video') return;
		Object.assign(stat, {
			framesPerSecond: entry.framesPerSecond || 0, framesEncoded: entry.framesEncoded || 0, width: entry.frameWidth || 0, height: entry.frameHeight || 0,
			codec: codecById[entry.codecId] || '', encoder: entry.encoderImplementation || '', limitation: entry.qualityLimitationReason || '',
		});
	});
	return stat;
};
window.pictureRead = () => {
	const video = document.getElementById('picture');
	return { width: video.videoWidth, height: video.videoHeight, currentTime: video.currentTime, isPaused: video.paused, isMuted: video.muted };
};
</script></body></html>`;

function serverStart() {
	const server = http.createServer((request, response) => {
		if (request.url === '/livestream-player.js') {
			response.writeHead(200, { 'Content-Type': 'text/javascript; charset=utf-8', 'Cache-Control': 'no-store' });
			response.end(fs.readFileSync(PATH_PLAYER));
			return;
		}
		response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
		response.end(PAGE);
	});
	return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server)));
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	if (!argMap.play && !argMap.signal) throw new Error('say what to do: --play <json of a source list>, --signal <whip url>, or both');
	const second = Number(argMap.seconds ?? 20);
	const waitPlaying = Number(argMap['wait-playing'] ?? 30);
	const sourceList = argMap.play ? JSON.parse(argMap.play) : null;
	const server = await serverStart();
	const chromium = await chromiumGet();
	const browser = await chromium.launch({
		headless: true,
		args: ['--autoplay-policy=no-user-gesture-required', '--use-fake-ui-for-media-stream'],
	});
	const output = { play: null, signal: null, consoleList: [] };
	try {
		const page = await browser.newPage({ viewport: { width: 700, height: 420 } });
		page.on('console', (message) => {
			if (message.type() === 'error' || message.type() === 'warning') output.consoleList.push(`${message.type()}: ${message.text()}`.slice(0, 300));
		});
		page.on('pageerror', (error) => output.consoleList.push(`pageerror: ${error.message}`.slice(0, 300)));
		await page.goto(`http://127.0.0.1:${server.address().port}/`);
		await page.waitForFunction(() => typeof window.playStart === 'function');
		if (argMap.signal) {
			await page.evaluate((url) => window.signalStart(url), argMap.signal);
			// the engine takes a moment to hand out what it takes in
			await sleep(sourceList ? 4000 : 0);
		}
		if (sourceList) {
			await page.evaluate((list) => window.playStart(list), sourceList);
			const timeEnd = Date.now() + waitPlaying * 1000;
			while (Date.now() < timeEnd) {
				const status = await page.evaluate(() => window.check.play?.state?.status);
				if (status === 'playing' || status === 'failed') break;
				await sleep(300);
			}
		}
		await sleep(second * 1000);
		const check = await page.evaluate(() => JSON.parse(JSON.stringify(window.check)));
		output.play = check.play;
		output.signal = check.signal;
		if (sourceList) output.play.picture = await page.evaluate(() => window.pictureRead());
		if (argMap.signal && output.signal) output.signal.sent = await page.evaluate(() => window.signalStatRead());
		if (typeof argMap.screenshot === 'string') await page.screenshot({ path: argMap.screenshot });
		await page.evaluate(() => {
			window.playerHeld?.stop();
			window.signalHeld?.stop();
		});
		await sleep(300);
	} finally {
		await browser.close();
		server.close();
	}
	process.stdout.write(`${JSON.stringify(output)}\n`);
}

main().catch((error) => {
	process.stderr.write(`${error.stack || error.message}\n`);
	process.exitCode = 1;
});
