// How the console of the livestream says its things: the state of a channel, the time a session
// has left, what it cost, why it ended, what flows. Pure, and without an import, so it is tested
// without a page (livestream-format.test.js).

export const TEMPLATE_NAME = 'livestream';

// ------------------------------------------------------------------------- places

// the places of the console: / (the channels) and /{serviceId} (one channel). a channel lies right
// below the root: the path bar shows every segment of a path as a place, and the places below the
// root are the channels
export function placeRead(path) {
	const partList = String(path ?? '').split('/').filter(Boolean);
	return { id: partList[0] ?? '', rest: partList.slice(1) };
}

export function channelPlaceBuild(serviceId) {
	return serviceId ? `/${serviceId}` : '/';
}

// -------------------------------------------------------------------------- states

// the state of a channel, of a session, as a word and a tone of the page's status classes
// (.doc-status[data-tone]: ok, busy, error, plain)
const STATE_SAYS = {
	offline: { label: 'Off air', tone: 'plain' },
	starting: { label: 'Starting', tone: 'busy' },
	ready: { label: 'Ready', tone: 'ok' },
	live: { label: 'Live', tone: 'ok' },
	stopping: { label: 'Stopping', tone: 'busy' },
	ended: { label: 'Ended', tone: 'plain' },
	failed: { label: 'Failed', tone: 'error' },
};

export function stateSaysGet(state) {
	return STATE_SAYS[state] ?? { label: String(state || 'Off air'), tone: 'plain' };
}

// what the head of a channel says beside its switch, while it is on air
const STATE_LINE = {
	starting: 'Starting: the engine is booting, about a minute',
	ready: 'Ready: nobody sends yet',
	live: 'Live',
};

export function stateLineGet(state) {
	return STATE_LINE[state] ?? '';
}

export function sessionIsOpen(session) {
	return Boolean(session?.isOpen);
}

// why a session ended, in words
const END_REASON_SAYS = {
	stopped: 'stopped by its owner',
	timeUp: 'its time was up',
	idle: 'nobody sent for too long',
	engineGone: 'the engine ended by itself',
	bootFailed: 'the engine did not start',
	removed: 'the channel was disabled or removed',
};

export function endReasonText(reason) {
	return END_REASON_SAYS[reason] ?? String(reason ?? '');
}

// the state of a watch link in one word: what a viewer meets
export function linkStateGet(link) {
	if (link?.isEnded) return { label: 'Ended', tone: 'plain' };
	if (!link?.isEnabled) return { label: 'Off', tone: 'plain' };
	if (link?.isLocked) return { label: 'Locked', tone: 'error' };
	return { label: 'On', tone: 'ok' };
}

// ---------------------------------------------------------------------------- time

// what is left of a span, as a clock counts down: 5400000 -> "1:30:00", 65000 -> "1:05", <= 0 -> "0:00"
export function countdownText(leftMs) {
	const second = Math.max(0, Math.floor((Number(leftMs) || 0) / 1000));
	const pad = (value) => String(value).padStart(2, '0');
	const hour = Math.floor(second / 3600);
	const minute = Math.floor((second % 3600) / 60);
	return hour > 0 ? `${hour}:${pad(minute)}:${pad(second % 60)}` : `${minute}:${pad(second % 60)}`;
}

// how long something lasted, in the words of a list: 45000 -> "45 s", 3900000 -> "1 h 5 min"
export function spanText(spanMs) {
	const second = Math.max(0, Math.round((Number(spanMs) || 0) / 1000));
	if (second < 60) return `${second} s`;
	const minute = Math.round(second / 60);
	if (minute < 60) return `${minute} min`;
	return minute % 60 === 0 ? `${Math.floor(minute / 60)} h` : `${Math.floor(minute / 60)} h ${minute % 60} min`;
}

// the moment "now" of the service, from the clock of this machine and how far the two were apart
// when the service last answered (session.timeNowMs against the local clock then)
export function clockOffsetGet(session, timeLocalMs) {
	const timeService = Number(session?.timeNowMs) || 0;
	return timeService ? timeService - timeLocalMs : 0;
}

// what a session on air has left, in ms (never below 0)
export function sessionLeftMs(session, timeLocalMs, clockOffsetMs = 0) {
	const timeEnd = Number(session?.timeEndPlannedMs) || 0;
	return timeEnd ? Math.max(0, timeEnd - (timeLocalMs + clockOffsetMs)) : 0;
}

// how long a session has been on air (an open one: until now; an ended one: what it says)
export function sessionSpanMs(session, timeLocalMs, clockOffsetMs = 0) {
	if (!session) return 0;
	if (!session.isOpen) return Number(session.durationMs) || 0;
	return Math.max(0, timeLocalMs + clockOffsetMs - (Number(session.timeCreatedMs) || 0));
}

// ---------------------------------------------------------------------------- cost

// 0.0216 -> "$0.022", 0.0725 -> "$0.073", 1.5 -> "$1.50": about what something costs
export function priceText(price) {
	const value = Number(price) || 0;
	if (value === 0) return '$0';
	if (value >= 1) return `$${value.toFixed(2)}`;
	return `$${value.toFixed(3).replace(/0+$/, '').replace(/\.$/, '') || '0'}`;
}

// what an hour of the engine of a profile costs in a region ("about $0.022 an hour")
export function profilePriceGet(profile, region) {
	const priceByRegion = profile?.pricePerHourUsd ?? {};
	if (region in priceByRegion) return Number(priceByRegion[region]) || 0;
	const first = Object.values(priceByRegion)[0];
	return Number(first) || 0;
}

// what a session cost so far: its hourly price over the time it ran
export function costSoFarGet(session, timeLocalMs, clockOffsetMs = 0) {
	const price = Number(session?.engine?.pricePerHourUsd) || 0;
	return price * sessionSpanMs(session, timeLocalMs, clockOffsetMs) / 3600000;
}

// a cost in a sentence: "about $0.03"; below a cent "under $0.01"
export function costText(cost) {
	const value = Number(cost) || 0;
	if (value <= 0) return '$0';
	if (value < 0.01) return 'under $0.01';
	return `about $${value.toFixed(2)}`;
}

// ------------------------------------------------------------------- what is received

// 2400000 -> "2.4 Mbps", 128000 -> "128 kbps", 0 -> "—"
export function bitrateText(bitrate) {
	const value = Number(bitrate) || 0;
	if (value <= 0) return '—';
	if (value >= 1000000) return `${(value / 1000000).toFixed(1)} Mbps`;
	return `${Math.round(value / 1000)} kbps`;
}

export function pictureText(width, height) {
	return Number(width) > 0 && Number(height) > 0 ? `${Math.round(width)} × ${Math.round(height)}` : '—';
}

export function framerateText(framerate) {
	const value = Number(framerate) || 0;
	return value > 0 ? `${Math.round(value)} fps` : '—';
}

export function delayText(delayMs) {
	const value = Number(delayMs);
	return Number.isFinite(value) && value > 0 ? `${Math.round(value)} ms` : '—';
}

// the level of the sound, 0..1, as the part of a meter that is lit (a quiet sound still shows)
export function levelPartGet(level) {
	const value = Math.max(0, Math.min(1, Number(level) || 0));
	return value <= 0 ? 0 : Math.min(1, Math.sqrt(value) * 1.15);
}

// ---------------------------------------------------------------------------- links

// the address of a watch link as a row shows it: its host and the end of the link, the middle left out
export function linkUrlShort(url) {
	const text = String(url ?? '');
	const match = /^https?:\/\/([^/]+)(\/.*)?$/.exec(text);
	if (!match) return text;
	const rest = match[2] ?? '';
	return rest.length > 22 ? `${match[1]}/…${rest.slice(-12)}` : `${match[1]}${rest}`;
}

// ------------------------------------------------------------------------- settings

export const SETTING_KEY_LIST = ['profile', 'region', 'durationMinute', 'idleStopMinute', 'isLlhlsOn'];

// the settings as a draft holds them: what the channel says, with what was changed over it
export function settingMerge(setting, draft) {
	return { ...(setting ?? {}), ...(draft ?? {}) };
}

// whether a draft changes anything of the settings it lies over
export function settingIsDirty(setting, draft) {
	return SETTING_KEY_LIST.some((key) => draft && key in draft && draft[key] !== setting?.[key]);
}

// the config an instance is updated with: the whole mapping, of the keys the service declares
export function settingConfigBuild(setting, draft) {
	const merged = settingMerge(setting, draft);
	return Object.fromEntries(SETTING_KEY_LIST.filter((key) => merged[key] !== undefined).map((key) => [key, merged[key]]));
}

// why no channel is made now, in words ('' : one is), from the template as the subsystem answers it
export function channelNewReasonGet(template) {
	if (!template) return 'This account may not use the livestream here: whoever runs the backend, or an account admin, lets it';
	if (template.status && template.status !== 'ready') return template.message || 'The livestream is not ready';
	const usage = template.usage ?? {};
	if (usage.isAllowed === false) return 'This account may not make a channel: whoever runs the backend, or an account admin, lets it';
	const count = Number(usage.instanceCount) || 0;
	const countMax = Number(usage.instanceCountMax) || 0;
	if (countMax > 0 && count >= countMax) return `The account holds as many channels as it may (${countMax})`;
	return '';
}
