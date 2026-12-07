import { useEffect } from 'react';
import { observer } from 'mobx-react-lite';
import { Eye, EyeOff, History, KeyRound, Link2, MonitorPlay, RadioTower, Server, Settings2, Users } from 'lucide-react';
import { NumValue, SegmentedControl } from '@wwf971/react-comp-misc';
import { timeTextDisplay } from '@wwf971/react-doc';
import { RemoteChain } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteChain.jsx';
import { RowMenuButton } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteDialog.jsx';
import { AddButton, SectionHead, timeShort } from '@react-doc-package/remote-console/comp-mdx/kit/RemotePlace.jsx';
import { CellNumber, CellText, CellTwoLine, RemoteTable, StatusBadge } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteTable.jsx';
import {
	bitrateText, costSoFarGet, costText, countdownText, endReasonText, linkStateGet, linkUrlShort, priceText, profilePriceGet, sessionLeftMs, settingIsDirty,
	settingMerge, spanText, stateLineGet, stateSaysGet,
} from './livestream-format.js';
import { LivestreamMonitor } from './LivestreamMonitor.jsx';
import { CopyAskButton, FactAct } from './LivestreamParts.jsx';
import { EXTEND_MINUTE } from './LivestreamStore.js';

// One channel, laid out as a studio, top to bottom. Its head stays where it is while the rest
// scrolls: what the channel is called, and whether it is on air, as a switch whose marked half is
// the state.
//
//   head       the name · Off air | On air · while on air: the state, the time left, +30 min, the cost so far
//   the way    a sender, the engine, the viewers: how a stream goes through the channel, with what
//              flows now; a click on one shows its part below
//   Monitor    the stream played where it was started, with the numbers of what arrives
//   Send       how a sender is set up (OBS as WHIP, RTMP), the stream key
//   Watch      the links viewers open without an account
//   Settings   the profile, the region, how long a session lasts: a draft, saved once
//   Sessions   the times the channel was on air
//
// Whatever asks something (how long to go on air, a new name, a passcode) opens as a dialog from
// the thing it is about (LivestreamDialog.jsx); nothing of this place is a form but the settings.

const AIR_SEG_LIST = [{ value: 'off', label: 'Off air' }, { value: 'on', label: 'On air' }];
const ON_OFF_SEG_LIST = [{ value: 'on', label: 'On' }, { value: 'off', label: 'Off' }];
const KEY_MASK = '••••';

export const PlaceChannel = observer(function PlaceChannel({ store, go, serviceId }) {
	const instance = store.instanceGet(serviceId);
	// the channel on screen: read, and read again while it is on air
	useEffect(() => {
		store.watchSet([serviceId]);
		return () => {
			store.watchSet([]);
			store.streamKeyHide(serviceId);
		};
	}, [store, serviceId]);
	const read = store.channelReadGet(serviceId);
	if (!instance) return null;
	const channel = read.channel;
	if (!channel) {
		return (
			<div className="doc-console-place">
				<div className="doc-console-head">
					<div className="doc-console-title"><span className="doc-console-name">{instance.name}</span></div>
				</div>
				{read.state === 'error'
					? <div className="doc-note" data-error>The channel could not be read: {read.message}</div>
					: <div className="doc-status">Reading the channel</div>}
			</div>
		);
	}
	const clockOffsetMs = read.clockOffsetMs ?? 0;
	return (
		<div className="doc-console-place livestream-channel">
			<ChannelHead store={store} serviceId={serviceId} instance={instance} channel={channel} clockOffsetMs={clockOffsetMs} />
			<div className="livestream-channel-body">
				<ChannelWay channel={channel} />
				<div data-part="monitor"><SectionHead title="Monitor" Icon={MonitorPlay} says="the stream as a viewer gets it, played here while a sender is live" /></div>
				<LivestreamMonitor store={store} serviceId={serviceId} channel={channel} />
				<div data-part="send" />
				<SectionSend store={store} serviceId={serviceId} channel={channel} />
				<div data-part="watch" />
				<SectionLink store={store} serviceId={serviceId} channel={channel} />
				<SectionSetting store={store} serviceId={serviceId} channel={channel} />
				<SectionSession store={store} serviceId={serviceId} channel={channel} />
			</div>
		</div>
	);
});

// ------------------------------------------------------------------------------ head

const ChannelHead = observer(function ChannelHead({ store, serviceId, instance, channel, clockOffsetMs }) {
	const session = channel.session;
	const isOnAir = Boolean(session);
	const profile = channel.option.profileList.find((one) => one.name === channel.setting.profile);
	const price = profilePriceGet(profile, channel.setting.region);
	const isSettingWrong = channel.settingProblemList.length > 0;
	const airAsk = (value) => {
		if (value === 'on') {
			if (isSettingWrong) store.noteSet(`The channel cannot go on air: ${channel.settingProblemList[0].message}. Change it under Settings.`, true);
			else store.dialogOpen({ kind: 'onAir', serviceId });
		} else store.dialogOpen({ kind: 'offAir', serviceId, name: instance.name });
	};
	return (
		<div className="doc-console-head livestream-channel-head">
			<div className="doc-console-title">
				<span className="doc-console-name">{instance.name}</span>
				<RowMenuButton title="Rename or remove the channel" onOpen={(point) => store.menuOpen({ kind: 'channel', id: serviceId, point, isHere: true })} />
				<SegmentedControl
					data={{ valueSelected: isOnAir ? 'on' : 'off', segList: AIR_SEG_LIST }}
					config={{ widthModeSegment: 'auto', isDisabled: store.busyCount > 0 }}
					onEvent={(eventType, eventData) => { if (eventType === 'valueSelectedChange') airAsk(eventData.valueSelected); }}
				/>
			</div>
			<div className="livestream-air-line">
				{isOnAir
					? <AirLine store={store} serviceId={serviceId} channel={channel} session={session} clockOffsetMs={clockOffsetMs} />
					: <span className="doc-console-says">Off air: nothing is running, and nothing costs. {profile ? `Going on air starts an engine (${profile.label}, ${profile.instanceType}, in ${channel.setting.region}): about ${priceText(price)} an hour.` : 'Its settings name an engine this deployment has not: change them under Settings before going on air.'}</span>}
			</div>
		</div>
	);
});

// what the head says while the channel is on air: its state, the time it has left, the cost so far
const AirLine = observer(function AirLine({ store, serviceId, channel, session, clockOffsetMs }) {
	const says = stateSaysGet(session.state);
	const timeNow = store.timeNowMs;
	const leftMs = sessionLeftMs(session, timeNow, clockOffsetMs);
	const minuteMax = channel.option.sessionMinuteMax;
	const isAtMax = session.timeEndPlannedMs + EXTEND_MINUTE * 60000 - session.timeCreatedMs > minuteMax * 60000;
	const extendReason = isAtMax ? `A session lasts ${minuteMax} minutes at most, extensions included` : '';
	return (
		<>
			<StatusBadge status={session.state} label={says.label} tone={says.tone} title={stateLineGet(session.state)} />
			<span className="livestream-air-fact" title={`The session ends ${timeTextDisplay(session.timeEndPlanned)}; the engine is released then`}>
				<span className="livestream-air-figure">{countdownText(leftMs)}</span> left
			</span>
			<button type="button" className="doc-button" disabled={Boolean(extendReason) || store.busyCount > 0} title={extendReason || `End the session ${EXTEND_MINUTE} minutes later`} onClick={() => void store.sessionExtend(serviceId)}>+{EXTEND_MINUTE} min</button>
			<span className="livestream-air-fact" title={`${session.engine.instanceType} in ${session.region}: about ${priceText(session.engine.pricePerHourUsd)} an hour, for the time it runs`}>
				<span className="livestream-air-figure">{costText(costSoFarGet(session, timeNow, clockOffsetMs))}</span> so far
			</span>
		</>
	);
});

// --------------------------------------------------------------------------- the way

// how a stream goes through the channel, before any of its parts is read: who sends, the engine
// that takes it in and hands it out, who watches. each says what flows now; a click shows its part
function ChannelWay({ channel }) {
	const session = channel.session;
	const stat = session?.stat ?? {};
	const profile = channel.option.profileList.find((one) => one.name === (session?.profileName ?? channel.setting.profile));
	const linkOnCount = channel.linkList.filter((link) => link.isEnabled && !link.isEnded).length;
	const linkList = [
		{
			id: 'send', Icon: RadioTower, label: 'Sender', count: session?.state === 'live' ? bitrateText(stat.bitrateIn) : '—',
			says: session?.state === 'live' ? 'OBS or a browser is sending' : 'OBS or a browser, set up once with the address of the channel', next: 'the engine takes it in',
		},
		{
			id: 'monitor', Icon: Server, label: 'Engine', count: stateSaysGet(session?.state ?? 'offline').label,
			says: profile ? `${profile.label} · ${profile.instanceType} in ${session?.region ?? channel.setting.region}: a machine that runs only while on air` : 'a machine that runs only while on air', next: 'played through the edge',
		},
		{
			id: 'watch', Icon: Users, label: 'Viewers', count: session ? String(stat.viewerCount ?? 0) : '—',
			says: linkOnCount ? `${linkOnCount} watch ${linkOnCount === 1 ? 'link lets' : 'links let'} people in without an account` : 'no watch link lets anybody in yet', next: '',
		},
	];
	// the part of the place a tile is about, brought to the top of what scrolls
	const partShow = (id) => document.querySelector(`.livestream-channel-body [data-part="${id}"]`)?.scrollIntoView({ block: 'start', behavior: 'smooth' });
	return <RemoteChain label="How a stream goes through the channel" linkList={linkList} onOpen={partShow} />;
}

// ------------------------------------------------------------------------------ send

// how a sender is set up. the addresses hold the stream key, which is shown only on request: a
// row shows it masked, and Copy asks the service for the address as it is
const SectionSend = observer(function SectionSend({ store, serviceId, channel }) {
	const shown = store.streamKeyGet(serviceId);
	const ingest = shown?.ingest ?? channel.ingest;
	const keyText = shown ? shown.key : `${KEY_MASK}${channel.keyHint}`;
	const mask = (text) => String(text ?? '').replace('{stream key}', `${KEY_MASK}${channel.keyHint}`);
	const ingestAsk = async (pick) => {
		const result = await store.streamKeyRead(serviceId);
		return result.code === 0 ? pick(result.data) : '';
	};
	const rtmp = ingest.rtmp;
	return (
		<>
			<SectionHead title="Send" Icon={RadioTower} says="how OBS, or anything that sends, is set up for this channel" />
			<div className="doc-fact-grid is-single">
				<FactAct label="OBS: Service" value="WHIP" title="Settings > Stream > Service: WHIP. Its address never changes, and what it carries is encrypted" />
				<FactAct label="OBS: Server" value={mask(ingest.whip.url)} title="The address of the channel, with its stream key in it. It stays the same from one stream to the next">
					<CopyAskButton title="Copy the address, with the stream key in it" textGet={() => ingestAsk((data) => data.ingest.whip.url)} />
				</FactAct>
				<FactAct label="OBS: Bearer Token" value="leave empty" title="The stream key is in the address" />
				<FactAct label="RTMP: Server" value={rtmp ? rtmp.server : 'only while on air'} title="For a sender that has no WHIP. It goes straight to the engine, whose name is new every session">
					<CopyAskButton title={rtmp ? 'Copy the server' : 'There is an engine only while the channel is on air'} isDisabled={!rtmp} textGet={() => ingestAsk((data) => data.ingest.rtmp?.server ?? '')} />
				</FactAct>
				<FactAct label="RTMP: Stream key" value={rtmp ? mask(rtmp.streamKey) : 'only while on air'}>
					<CopyAskButton title={rtmp ? 'Copy what goes into the stream key field' : 'There is an engine only while the channel is on air'} isDisabled={!rtmp} textGet={() => ingestAsk((data) => data.ingest.rtmp?.streamKey ?? '')} />
				</FactAct>
				<FactAct label="Stream key" value={keyText} title={`What a sender proves itself with. Made ${timeTextDisplay(channel.timeKeyMade)}`}>
					<button type="button" className="doc-button" title={shown ? 'Hide the key again' : 'Show the key, and the addresses with it'} onClick={() => (shown ? store.streamKeyHide(serviceId) : void store.streamKeyShow(serviceId))}>
						{shown ? <EyeOff size={12} aria-hidden="true" /> : <Eye size={12} aria-hidden="true" />}<span>{shown ? 'Hide' : 'Show'}</span>
					</button>
					<button type="button" className="doc-button" title="A new stream key: whatever was set up with this one must be set up again" onClick={() => store.dialogOpen({ kind: 'keyNew', serviceId })}>
						<KeyRound size={12} aria-hidden="true" /><span>New key…</span>
					</button>
				</FactAct>
			</div>
		</>
	);
});

// ----------------------------------------------------------------------- watch links

const SectionLink = observer(function SectionLink({ store, serviceId, channel }) {
	const linkList = channel.linkList;
	const countMax = channel.option.linkCountMax;
	const reason = linkList.length >= countMax ? `A channel has ${countMax} watch links at most` : '';
	const columnList = [
		{ id: 'name', label: 'Link', width: 150, render: (link) => <CellText text={link.name} /> },
		{ id: 'url', label: 'Address (click to copy)', width: 230, render: (link) => <CellText text={linkUrlShort(link.url)} title={link.url} /> },
		{ id: 'passcode', label: 'Passcode', width: 90, render: (link) => <CellText text={link.passcode ? 'set' : 'none'} isMuted={!link.passcode} /> },
		{ id: 'expire', label: 'Ends', width: 140, render: (link) => <CellNumber text={link.timeExpire ? timeShort(link.timeExpire) : 'never'} /> },
		{ id: 'enter', label: 'Entered', width: 150, render: (link) => (link.enterCount ? <CellTwoLine main={`${link.enterCount} ${link.enterCount === 1 ? 'time' : 'times'}`} sub={`last ${timeShort(link.timeEntered)}`} /> : <CellText text="not yet" isMuted />) },
		{ id: 'state', label: 'State', width: 90, render: (link) => { const says = linkStateGet(link); return <StatusBadge status={says.label} label={says.label} tone={says.tone} />; } },
	];
	return (
		<>
			<SectionHead title="Watch links" Icon={Link2} says="an address viewers open without an account; a click on a link copies it">
				<AddButton label="New link" title={reason || 'A link made at once: it is named, given a passcode or an end afterwards'} isDisabled={Boolean(reason) || store.busyCount > 0} onClick={() => void store.linkCreate(serviceId)} />
			</SectionHead>
			<RemoteTable
				store={store} tableId="link" columnList={columnList} rowList={linkList} rowIdGet={(link) => link.linkId} isFill={false} rowCountMax={6}
				emptyText="No watch link yet: nobody but you sees the stream."
				onRowClick={(link) => void store.textCopy(link.url, `Copied the address of ${link.name}.`)}
				onRowMenu={(link, point) => store.menuOpen({ kind: 'link', id: link.linkId, serviceId, point })}
			/>
		</>
	);
});

// --------------------------------------------------------------------------- settings

// the settings of the channel (its instance config at the backend service subsystem): a draft, saved once
const SectionSetting = observer(function SectionSetting({ store, serviceId, channel }) {
	const draft = store.settingDraftGet(serviceId);
	const setting = settingMerge(channel.setting, draft);
	const isDirty = settingIsDirty(channel.setting, draft);
	const { option } = channel;
	const profile = option.profileList.find((one) => one.name === setting.profile);
	const problemByKey = Object.fromEntries(channel.settingProblemList.map((one) => [one.key, one.message]));
	const set = (key) => (value) => store.settingDraftSet(serviceId, key, value);
	const segOf = (key, segList, valueGet = (value) => value) => (
		<SegmentedControl
			data={{ valueSelected: valueGet(setting[key]), segList }}
			config={{ widthModeSegment: 'auto' }}
			onEvent={(eventType, eventData) => { if (eventType === 'valueSelectedChange') set(key)(key === 'isLlhlsOn' ? eventData.valueSelected === 'on' : eventData.valueSelected); }}
		/>
	);
	const numOf = (key, max) => (
		<NumValue
			data={{ value: setting[key] }} config={{ min: 1, max, step: 5, unitText: 'min', align: 'right' }}
			onEvent={(eventType, eventData) => { if (eventType === 'valueChangeAttempt') set(key)(Number(eventData.value)); }}
		/>
	);
	return (
		<>
			<SectionHead title="Settings" Icon={Settings2} says={channel.session ? 'what is changed while on air holds from the next session' : 'what the next session is started with'}>
				<button type="button" className="doc-button" data-primary={isDirty ? '' : undefined} disabled={!isDirty || store.busyCount > 0} title={isDirty ? 'Save the settings of the channel' : 'Nothing is changed'} onClick={() => void store.settingSave(serviceId)}>Save</button>
				<button type="button" className="doc-button" disabled={!isDirty} title={isDirty ? 'Back to the settings as they are saved' : 'Nothing is changed'} onClick={() => store.settingDraftReset(serviceId)}>Reset</button>
			</SectionHead>
			<div className="doc-fact-grid is-single livestream-setting">
				<FactAct label="Profile" title="The machine of the engine, and what it does to the picture">
					{segOf('profile', option.profileList.map((one) => ({ value: one.name, label: one.label })))}
				</FactAct>
				<div className="livestream-setting-says" data-error={problemByKey.profile ? '' : undefined}>
					{problemByKey.profile ?? (profile ? `${profile.says}. ${profile.instanceType}: about ${priceText(profilePriceGet(profile, setting.region))} an hour in ${setting.region}.` : '')}
				</div>
				<FactAct label="Region" title="Where the engine runs: near the sender and the viewers is best">
					{segOf('region', option.regionList.map((one) => ({ value: one, label: one })))}
				</FactAct>
				{problemByKey.region ? <div className="livestream-setting-says" data-error>{problemByKey.region}</div> : null}
				<FactAct label="Session length" title={`How long a session lasts when going on air names no time (${option.sessionMinuteMax} minutes at most)`}>
					{numOf('durationMinute', option.sessionMinuteMax)}
				</FactAct>
				<FactAct label="Stop when nobody sends for" title="An engine nobody sends to for this long ends its session by itself">
					{numOf('idleStopMinute', option.sessionMinuteMax)}
				</FactAct>
				<FactAct label="LL-HLS for viewers" title="Offered to a viewer whose browser cannot play WebRTC: a few seconds behind">
					{segOf('isLlhlsOn', ON_OFF_SEG_LIST, (value) => (value === false ? 'off' : 'on'))}
				</FactAct>
			</div>
		</>
	);
});

// --------------------------------------------------------------------------- sessions

const SectionSession = observer(function SectionSession({ store, serviceId, channel }) {
	const read = store.sessionReadGet(serviceId);
	const profileLabelGet = (name) => channel.option.profileList.find((one) => one.name === name)?.label ?? name;
	const columnList = [
		{ id: 'begin', label: 'Began', width: 150, render: (session) => <CellNumber text={timeShort(session.timeCreated)} /> },
		{ id: 'span', label: 'Lasted', width: 100, render: (session) => <CellNumber text={session.isOpen ? 'on air' : spanText(session.durationMs)} /> },
		{ id: 'state', label: 'State', width: 100, render: (session) => { const says = stateSaysGet(session.state); return <StatusBadge status={session.state} label={says.label} tone={says.tone} />; } },
		{ id: 'reason', label: 'Why it ended', width: 220, render: (session) => <CellText text={session.isOpen ? '' : endReasonText(session.endReason)} title={session.message || undefined} /> },
		{ id: 'engine', label: 'Engine', width: 190, render: (session) => <CellTwoLine main={profileLabelGet(session.profileName)} sub={session.region} /> },
		{ id: 'cost', label: 'Cost', width: 110, align: 'right', render: (session) => <CellNumber text={session.isOpen ? '' : costText(session.costAboutUsd)} /> },
	];
	return (
		<>
			<SectionHead title="Sessions" Icon={History} says={`the times the channel was on air${read.sessionCount ? `: ${read.sessionCount}` : ''}`} />
			<RemoteTable
				store={store} tableId="session" columnList={columnList} rowList={read.sessionList ?? []} rowIdGet={(session) => session.sessionId} isFill={false} rowCountMax={8}
				emptyText={read.state === 'loading' ? 'Reading the sessions.' : read.state === 'error' ? `The sessions could not be read: ${read.message}` : 'The channel has not been on air yet.'}
				onRowClick={(session) => store.dialogOpen({ kind: 'session', serviceId, session })}
			/>
		</>
	);
});
