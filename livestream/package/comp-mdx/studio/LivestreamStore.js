import { observable, runInAction } from 'mobx';
import { READ_LOADING, RemoteConsoleStore, storeObservableMake } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteConsoleStore.js';
import { livestreamApiCreate } from './LivestreamApi.js';
import { TEMPLATE_NAME, clockOffsetGet, endReasonText, sessionIsOpen, settingConfigBuild, settingIsDirty } from './livestream-format.js';

// The state of the console of the livestream (../../doc/README.md). What every console of the
// remote backend keeps (what the service is, whether the session is served, the overview, the
// writes, what is open over it) is the store of the kit below this one (remote-console:
// RemoteConsoleStore). Here: the channels of the account, and what was read of each.
//
//   overview              what GET /overview of the service SUBSYSTEM answered: the templates the
//                         account may use (with its usage of each) and its instances. a channel is
//                         an instance of the template "livestream": channelList
//   channelReadById       per channel, what its api channelGet answered: its settings, how to send,
//                         the session on air, its links. read when a place shows the channel, and
//                         again by itself while it is on air (every 2 s while its engine starts,
//                         every 5 s after), never while it is off air
//   sessionReadById       per channel, its sessions (sessionList), read when its place shows them
//   streamKeyById               per channel, its stream key while it is shown (asked on request, dropped
//                         when hidden: a listing never holds it)
//   previewById           per channel, where its own stream is played now (previewGet): sources
//                         with a token of a few minutes, asked again before it ends
//   monitorById           per channel, what the player of its monitor says: its state, the numbers
//                         of what is received, the test signal
//   settingDraftById      per channel, the settings changed and not yet saved
//
// The console is told which channels are on screen (watchSet): only those are read again.

export { ACCESS_ERROR, ACCESS_OK, ACCESS_REFUSED, ACCESS_SIGNED_OUT, ACCESS_UNKNOWN } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteConsoleStore.js';

const CONSUMER = { kind: 'component', id: 'livestream.console', label: 'Livestream console' };
const ACTION_LABEL_BY_KIND = { apiCall: 'Call an api of the livestream' };

const TICK_MS = 1000;
const POLL_STARTING_MS = 2000;
const POLL_ON_AIR_MS = 5000;
// a preview is asked again this long before its token ends
const PREVIEW_RENEW_MS = 90 * 1000;
export const EXTEND_MINUTE = 30;

export const SIGNAL_OFF = 'off';
export const SIGNAL_STARTING = 'starting';
export const SIGNAL_SENDING = 'sending';
export const SIGNAL_FAILED = 'failed';

const MONITOR_INITIAL = { player: { status: 'idle', kind: '', message: '' }, stat: null, isMuted: true, signal: { status: SIGNAL_OFF, message: '' } };

// the methods a component calls while it draws: they only read (a place read once is asked for
// after the draw, never during it)
const READ_METHOD_LIST = ['instanceGet', 'channelReadGet', 'channelOf', 'sessionReadGet', 'previewGet', 'monitorGet', 'settingDraftGet', 'streamKeyGet'];

export class LivestreamStore extends RemoteConsoleStore {
	templateName = TEMPLATE_NAME;
	channelReadById = new Map();
	sessionReadById = new Map();
	streamKeyById = new Map();
	previewById = new Map();
	monitorById = new Map();
	settingDraftById = new Map();
	// the channels on screen now: read again while on air
	watchIdList = [];
	// the clock of this machine, moved every second while a channel on screen is on air (a countdown reads it)
	timeNowMs = Date.now();
	tickTimer = 0;

	constructor({ templateName = TEMPLATE_NAME } = {}) {
		super({
			consumer: CONSUMER, metadataKey: 'livestream', actionLabelByKind: ACTION_LABEL_BY_KIND,
			apiCreate: (option) => livestreamApiCreate(option, templateName),
		});
		this.templateName = templateName;
		storeObservableMake(this, LivestreamStore, {
			...Object.fromEntries(READ_METHOD_LIST.map((name) => [name, false])),
			templateName: false, watchIdList: false, tickTimer: false,
			channelReadById: observable.shallow, sessionReadById: observable.shallow, streamKeyById: observable.shallow,
			previewById: observable.shallow, monitorById: observable.shallow, settingDraftById: observable.shallow,
		});
	}

	// ------------------------------------------------------------ what the kit asks

	resourceClear() {
		this.channelReadById.clear();
		this.sessionReadById.clear();
		this.streamKeyById.clear();
		this.previewById.clear();
		this.monitorById.clear();
		this.settingDraftById.clear();
	}

	// a new overview: what was read of a channel that is no longer there is dropped
	overviewApply(data) {
		const idSet = new Set((data.instanceList ?? []).map((one) => one.serviceId));
		for (const map of [this.channelReadById, this.sessionReadById, this.streamKeyById, this.previewById, this.monitorById, this.settingDraftById]) {
			for (const id of [...map.keys()]) if (!idSet.has(id)) map.delete(id);
		}
	}

	start() {
		super.start();
		clearInterval(this.tickTimer);
		this.tickTimer = setInterval(() => this.tick(), TICK_MS);
	}

	stop() {
		super.stop();
		clearInterval(this.tickTimer);
		this.tickTimer = 0;
	}

	// read everything again (the button of the bar): the channels on screen too
	async load() {
		await super.load();
		if (this.isServed) await Promise.all(this.watchIdList.map((id) => this.channelRead(id)));
	}

	// ---------------------------------------------------------------- the channels

	// the service template as the subsystem answers it to this account (its usage: how many channels it may hold)
	get template() {
		return (this.overview?.templateList ?? []).find((one) => one.name === this.templateName);
	}

	// the channels of the account: its instances of the template, the oldest first
	get channelList() {
		return (this.overview?.instanceList ?? []).filter((one) => one.template?.name === this.templateName);
	}

	instanceGet(serviceId) { return this.channelList.find((one) => one.serviceId === serviceId); }

	// what was read of a channel: { state: loading | ready | error, channel, message, clockOffsetMs }
	channelReadGet(serviceId) {
		const read = this.channelReadById.get(serviceId);
		if (!read) this.readLater(`channel|${serviceId}`, () => this.channelRead(serviceId));
		return read ?? READ_LOADING;
	}

	// the channel itself, once read
	channelOf(serviceId) { return this.channelReadById.get(serviceId)?.channel; }

	async channelRead(serviceId) {
		if (!this.api || !serviceId) return;
		const before = this.channelReadById.get(serviceId);
		if (before?.isReading) return;
		this.channelReadById.set(serviceId, { ...(before ?? { state: 'loading' }), isReading: true });
		const result = await this.api.channelGet(serviceId);
		const timeRead = Date.now();
		runInAction(() => {
			if (result.code !== 0) {
				// what was read before stays shown; a channel never read says why
				this.channelReadById.set(serviceId, before?.channel
					? { ...before, isReading: false, timeRead, message: result.message }
					: { state: 'error', message: result.message, isReading: false, timeRead });
				return;
			}
			const channel = result.data.channel;
			this.channelReadById.set(serviceId, {
				state: 'ready', channel, message: '', isReading: false, timeRead,
				clockOffsetMs: channel.session ? clockOffsetGet(channel.session, timeRead) : before?.clockOffsetMs ?? 0,
			});
			// another session than before (one began, one ended): what was read of the one before is stale
			if (before?.channel && (before.channel.session?.sessionId ?? '') !== (channel.session?.sessionId ?? '')) this.sessionChangedApply(serviceId);
			if (before?.channel) this.stateChangeSay(before.channel, channel);
		});
	}

	// the channel went from one state to another by itself (its engine came up, a sender arrived or
	// left, its session ended): the note line says so, unless it holds a refusal
	stateChangeSay(channelBefore, channel) {
		if (channelBefore.state === channel.state || this.note.isError) return;
		const name = this.instanceGet(channel.serviceId)?.name ?? 'The channel';
		if (channel.state === 'ready') this.noteSet(channelBefore.state === 'live' ? `${name}: the sender left. The engine waits for one.` : `${name}: the engine is ready. Start sending.`);
		else if (channel.state === 'live') this.noteSet(`${name} is live.`);
		else if (channel.state === 'offline' && channelBefore.session && !this.busyCount) {
			const reason = endReasonText(channel.sessionLast?.endReason);
			this.noteSet(`${name} is off air${reason ? `: ${reason}` : ''}.`);
		}
	}

	// the channel has another session than it had: its history is read again where it is shown
	// (what was read stays on screen meanwhile), and the preview of the one before is none
	sessionChangedApply(serviceId) {
		this.previewById.delete(serviceId);
		if (this.sessionReadById.has(serviceId)) void this.sessionListRead(serviceId);
	}

	// the channels on screen: read now when they were not, and again while on air
	watchSet(idList) {
		this.watchIdList = [...idList];
		for (const id of idList) if (!this.channelReadById.has(id)) void this.channelRead(id);
	}

	// every second: the clock of the countdowns, and the channels on air read again when due
	tick() {
		if (!this.isServed) return;
		const timeNow = Date.now();
		let isAnyOpen = false;
		for (const id of this.watchIdList) {
			const read = this.channelReadById.get(id);
			const session = read?.channel?.session;
			if (!sessionIsOpen(session)) continue;
			isAnyOpen = true;
			const interval = session.state === 'starting' ? POLL_STARTING_MS : POLL_ON_AIR_MS;
			if (!read.isReading && timeNow - (read.timeRead ?? 0) >= interval) void this.channelRead(id);
			const preview = this.previewById.get(id);
			if (preview?.state === 'ready' && preview.timeExpireMs && preview.timeExpireMs - (timeNow + (read.clockOffsetMs ?? 0)) < PREVIEW_RENEW_MS) void this.previewRead(id);
		}
		if (isAnyOpen) runInAction(() => { this.timeNowMs = timeNow; });
	}

	// a channel made at once: the subsystem names it and gives it the settings of the deployment
	async channelCreate() {
		return this.write(() => this.api.channelCreate());
	}

	async channelRename(serviceId, name) {
		const result = await this.write(() => this.api.channelRename(serviceId, name), { isQuiet: true });
		if (result.code === 0) await this.channelRead(serviceId);
		return result;
	}

	async channelRemove(serviceId) {
		return this.write(() => this.api.channelRemove(serviceId), { isQuiet: true, done: 'The channel is removed.' });
	}

	// ---------------------------------------------------------------- the sessions

	// one write of a channel: asked, then the channel read again (its state is what the write changed)
	async channelWrite(serviceId, call, option) {
		const result = await this.write(call, option);
		await this.channelRead(serviceId);
		return result;
	}

	sessionStart(serviceId, durationMinute) {
		return this.channelWrite(serviceId, () => this.api.sessionStart(serviceId, durationMinute), { isQuiet: true, done: 'The engine is starting: about a minute.' });
	}

	sessionStop(serviceId) {
		return this.channelWrite(serviceId, () => this.api.sessionStop(serviceId), { isQuiet: true, done: 'The channel is off air: its engine is released.' });
	}

	sessionExtend(serviceId, minute = EXTEND_MINUTE) {
		return this.channelWrite(serviceId, () => this.api.sessionExtend(serviceId, minute), { done: `The session ends ${minute} minutes later.` });
	}

	// the sessions a channel had: { state, sessionList, sessionCount }
	sessionReadGet(serviceId) {
		const read = this.sessionReadById.get(serviceId);
		if (!read) this.readLater(`session|${serviceId}`, () => this.sessionListRead(serviceId));
		return read ?? READ_LOADING;
	}

	sessionListRead(serviceId) {
		return this.readInto(this.sessionReadById, serviceId, () => this.api.sessionList(serviceId), (data) => ({ sessionList: data.sessionList ?? [], sessionCount: data.sessionCount ?? 0 }));
	}

	// ----------------------------------------------------------------- the key

	// the key of a channel while it is shown: { key, ingest }, or undefined
	streamKeyGet(serviceId) { return this.streamKeyById.get(serviceId); }

	// asked of the service each time it is shown, or copied: nothing of the page keeps it otherwise
	async streamKeyRead(serviceId) {
		const result = await this.api.streamKeyGet(serviceId);
		if (result.code !== 0) this.noteSet(result.message, true);
		return result;
	}

	async streamKeyShow(serviceId) {
		const result = await this.streamKeyRead(serviceId);
		if (result.code === 0) runInAction(() => this.streamKeyById.set(serviceId, { key: result.data.key, ingest: result.data.ingest }));
		return result;
	}

	streamKeyHide(serviceId) { this.streamKeyById.delete(serviceId); }

	async streamKeyRotate(serviceId) {
		const isShown = this.streamKeyById.has(serviceId);
		const result = await this.channelWrite(serviceId, () => this.api.streamKeyRotate(serviceId), { isQuiet: true, done: 'The channel has a new stream key.' });
		if (result.code === 0 && isShown) await this.streamKeyShow(serviceId);
		return result;
	}

	// ---------------------------------------------------------------- the links

	linkCreate(serviceId) {
		return this.channelWrite(serviceId, () => this.api.linkCreate(serviceId));
	}

	linkUpdate(serviceId, args, option = { isQuiet: true }) {
		return this.channelWrite(serviceId, () => this.api.linkUpdate(serviceId, args), option);
	}

	linkRemove(serviceId, linkId) {
		return this.channelWrite(serviceId, () => this.api.linkRemove(serviceId, linkId), { isQuiet: true });
	}

	// a text put on the clipboard, said on the note line
	async textCopy(text, done) {
		try {
			await navigator.clipboard.writeText(text);
			this.noteSet(done);
			return true;
		} catch {
			this.noteSet('This page may not write the clipboard here: select the value and copy it.', true);
			return false;
		}
	}

	// -------------------------------------------------------------- the settings

	settingDraftGet(serviceId) { return this.settingDraftById.get(serviceId) ?? null; }

	settingDraftSet(serviceId, key, value) {
		this.settingDraftById.set(serviceId, { ...(this.settingDraftById.get(serviceId) ?? {}), [key]: value });
	}

	settingDraftReset(serviceId) { this.settingDraftById.delete(serviceId); }

	// the draft written once, as the config of the instance
	async settingSave(serviceId) {
		const channel = this.channelOf(serviceId);
		const draft = this.settingDraftById.get(serviceId);
		if (!channel || !settingIsDirty(channel.setting, draft)) return { code: 0 };
		const result = await this.channelWrite(serviceId, () => this.api.channelSettingSet(serviceId, settingConfigBuild(channel.setting, draft)), {
			done: sessionIsOpen(channel.session) ? 'The settings are saved: they hold from the next session.' : 'The settings are saved.',
		});
		if (result.code === 0) runInAction(() => this.settingDraftById.delete(serviceId));
		return result;
	}

	// --------------------------------------------------------------- the monitor

	// where the stream of a channel is played now: { state, sourceList, timeExpireMs, sessionState }
	previewGet(serviceId) {
		const read = this.previewById.get(serviceId);
		if (!read) this.readLater(`preview|${serviceId}`, () => this.previewRead(serviceId));
		return read ?? READ_LOADING;
	}

	async previewRead(serviceId) {
		const before = this.previewById.get(serviceId);
		if (before?.isReading) return;
		this.previewById.set(serviceId, { ...(before ?? { state: 'loading' }), isReading: true });
		const result = await this.api.previewGet(serviceId);
		runInAction(() => {
			this.previewById.set(serviceId, result.code === 0
				? { state: 'ready', isReading: false, sourceList: result.data.sourceList ?? [], timeExpireMs: result.data.timeExpireMs ?? 0, sessionState: result.data.state }
				: { state: 'error', isReading: false, message: result.message, sourceList: [] });
		});
	}

	monitorGet(serviceId) { return this.monitorById.get(serviceId) ?? MONITOR_INITIAL; }

	monitorPatch(serviceId, patch) {
		this.monitorById.set(serviceId, { ...this.monitorGet(serviceId), ...patch });
	}

	monitorPlayerSet(serviceId, player) {
		this.monitorPatch(serviceId, player.status === 'playing' ? { player } : { player, stat: null });
	}

	monitorStatSet(serviceId, stat) { this.monitorPatch(serviceId, { stat }); }
	monitorMutedSet(serviceId, isMuted) { this.monitorPatch(serviceId, { isMuted }); }
	signalSet(serviceId, signal) { this.monitorPatch(serviceId, { signal }); }
	monitorClear(serviceId) { this.monitorById.delete(serviceId); }
}
