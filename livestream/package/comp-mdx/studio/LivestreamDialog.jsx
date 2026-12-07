import { useState } from 'react';
import { observer } from 'mobx-react-lite';
import { Clock, Copy, ExternalLink, FolderOpen, KeyRound, Pencil, Power, Trash2 } from 'lucide-react';
import { NumValue, SegmentedControl } from '@wwf971/react-comp-misc';
import { docMenuEntryBuild, docMenuSeparatorBuild, timeTextDisplay } from '@wwf971/react-doc';
import { ActionLogPopup, ConfirmForm, FieldForm, RemoteMenu, RemotePopup } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteDialog.jsx';
import { Fact, FactGrid, StatusBadge } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteTable.jsx';
import {
	bitrateText, channelPlaceBuild, costText, endReasonText, framerateText, pictureText, priceText, profilePriceGet, spanText, stateSaysGet,
} from './livestream-format.js';
import { FactAct } from './LivestreamParts.jsx';

// What opens over the console: the menu of a thing (its ⋯ and a right click), and the dialogs: how
// long to go on air, the question before going off air, a name, a passcode, when a link ends, the
// question before a removal, one session. A form is never part of a place: it opens here, from the
// thing it is about. The frame of a dialog, the form of one field and the question before a
// removal are those of every console (remote-console: RemoteDialog.jsx).
//
//   store.menu    { kind: 'channel', id, point, isHere? }       isHere: the channel is the place shown
//                 { kind: 'link', id: linkId, serviceId, point }
//   store.dialog  { kind: 'rename' | 'remove', serviceId, name, isOnAir? }
//                 { kind: 'onAir' | 'offAir' | 'keyNew', serviceId, name? }
//                 { kind: 'linkRename' | 'linkPasscode' | 'linkEnds' | 'linkRemove', serviceId, link }
//                 { kind: 'session', serviceId, session }

// ------------------------------------------------------------------------------- menus

export function LivestreamMenu({ store, go }) {
	return <RemoteMenu store={store} go={go} build={menuBuild} />;
}

function menuBuild(store, menu, go) {
	if (menu.kind === 'channel') {
		const instance = store.instanceGet(menu.id);
		const channel = store.channelOf(menu.id);
		const name = instance?.name ?? '';
		return {
			itemList: [
				...(menu.isHere ? [] : [docMenuEntryBuild('open', FolderOpen, 'Open')]),
				docMenuEntryBuild('rename', Pencil, 'Rename…'),
				docMenuSeparatorBuild('rule'),
				docMenuEntryBuild('remove', Trash2, 'Remove…', { isDanger: true }),
			],
			act: {
				open: () => go(channelPlaceBuild(menu.id)),
				rename: () => store.dialogOpen({ kind: 'rename', serviceId: menu.id, name }),
				remove: () => store.dialogOpen({ kind: 'remove', serviceId: menu.id, name, isOnAir: Boolean(channel?.session) }),
			},
		};
	}
	if (menu.kind === 'link') {
		const link = store.channelOf(menu.serviceId)?.linkList.find((one) => one.linkId === menu.id);
		if (!link) return { itemList: [], act: {} };
		const open = (kind) => () => store.dialogOpen({ kind, serviceId: menu.serviceId, link });
		return {
			itemList: [
				docMenuEntryBuild('copy', Copy, 'Copy address'),
				docMenuEntryBuild('watch', ExternalLink, 'Open the watch page', { title: 'What a viewer sees, in a new tab' }),
				docMenuSeparatorBuild('rule1'),
				docMenuEntryBuild('rename', Pencil, 'Rename…'),
				docMenuEntryBuild('passcode', KeyRound, 'Passcode…', { title: link.passcode ? 'See or change what a viewer is asked' : 'Ask viewers a passcode' }),
				docMenuEntryBuild('ends', Clock, 'Ends…'),
				docMenuEntryBuild('toggle', Power, link.isEnabled ? 'Turn off' : 'Turn on', { title: link.isEnabled ? 'Nobody new is let in; who is watching stays until the session ends' : 'Viewers are let in again' }),
				docMenuSeparatorBuild('rule2'),
				docMenuEntryBuild('remove', Trash2, 'Remove…', { isDanger: true }),
			],
			act: {
				copy: () => void store.textCopy(link.url, `Copied the address of ${link.name}.`),
				watch: () => window.open(link.url, '_blank', 'noopener'),
				rename: open('linkRename'),
				passcode: open('linkPasscode'),
				ends: open('linkEnds'),
				toggle: () => void store.linkUpdate(menu.serviceId, { linkId: link.linkId, isEnabled: !link.isEnabled }, { done: link.isEnabled ? `${link.name} is off: it lets nobody new in.` : `${link.name} is on.` }),
				remove: open('linkRemove'),
			},
		};
	}
	return { itemList: [], act: {} };
}

// ----------------------------------------------------------------------------- dialogs

export const LivestreamDialog = observer(function LivestreamDialog({ store, go }) {
	const { dialog } = store;
	const kind = dialog?.kind ?? '';
	const close = store.dialogClose;
	// a write of a dialog: done, the dialog closes; refused, the dialog says why
	const done = async (promise) => {
		const result = await promise;
		if (result.code === 0) close();
		return result;
	};
	return (
		<>
			<RemotePopup panelId="livestreamRename" title="Rename the channel" isOpen={kind === 'rename'} onClose={close}>
				<FieldForm label="Name" valueStart={dialog?.name} actionLabel="Rename" onCancel={close} onSubmit={(name) => done(store.channelRename(dialog.serviceId, name))} />
			</RemotePopup>
			<RemotePopup panelId="livestreamRemove" title="Remove the channel" isOpen={kind === 'remove'} onClose={close}>
				<ConfirmForm
					what={<>Remove <b>{dialog?.name}</b>?</>}
					says={`Its stream key, its watch links and its history are removed.${dialog?.isOnAir ? ' The channel is on air: its engine is stopped first, and whoever watches is cut off.' : ''}`}
					onCancel={close}
					onConfirm={async () => {
						const result = await store.channelRemove(dialog.serviceId);
						if (result.code === 0) {
							close();
							go('/');
						}
						return result;
					}}
				/>
			</RemotePopup>
			<RemotePopup panelId="livestreamOnAir" title="Go on air" isOpen={kind === 'onAir'} onClose={close}>
				<OnAirForm store={store} serviceId={dialog?.serviceId} />
			</RemotePopup>
			<RemotePopup panelId="livestreamOffAir" title="Go off air" isOpen={kind === 'offAir'} onClose={close}>
				<ConfirmForm
					what={<>Take <b>{dialog?.name}</b> off air?</>}
					says="Its engine is released, and whoever watches is cut off. Going on air again starts a new engine."
					actionLabel="Go off air" busyLabel="Stopping" onCancel={close}
					onConfirm={() => done(store.sessionStop(dialog.serviceId))}
				/>
			</RemotePopup>
			<RemotePopup panelId="livestreamKeyNew" title="New stream key" isOpen={kind === 'keyNew'} onClose={close}>
				<ConfirmForm
					what="Make a new stream key for this channel?"
					says="Whatever was set up with the key it has now (OBS) must be set up again with the new one. An engine on air keeps the key it was started with until the session ends."
					actionLabel="Make a new key" busyLabel="Making" isDanger={false} onCancel={close}
					onConfirm={() => done(store.streamKeyRotate(dialog.serviceId))}
				/>
			</RemotePopup>
			<RemotePopup panelId="livestreamLinkRename" title="Rename the link" isOpen={kind === 'linkRename'} onClose={close}>
				<FieldForm label="Name" valueStart={dialog?.link?.name} actionLabel="Rename" onCancel={close} note="Only you see the name: it tells your links apart." onSubmit={(name) => done(store.linkUpdate(dialog.serviceId, { linkId: dialog.link.linkId, name }))} />
			</RemotePopup>
			<RemotePopup panelId="livestreamLinkPasscode" title="Passcode of the link" isOpen={kind === 'linkPasscode'} onClose={close}>
				<FieldForm
					label="Passcode" valueStart={dialog?.link?.passcode ?? ''} actionLabel="Save" isEmptyOk onCancel={close} placeholder="none"
					note="Asked of a viewer before the stream is shown. Leave it empty for none. A passcode typed wrong too often closes the link for a while."
					onSubmit={(passcode) => done(store.linkUpdate(dialog.serviceId, { linkId: dialog.link.linkId, passcode }))}
				/>
			</RemotePopup>
			<RemotePopup panelId="livestreamLinkEnds" title="When the link ends" isOpen={kind === 'linkEnds'} onClose={close}>
				<LinkEndsForm store={store} dialog={dialog} done={done} />
			</RemotePopup>
			<RemotePopup panelId="livestreamLinkRemove" title="Remove the link" isOpen={kind === 'linkRemove'} onClose={close}>
				<ConfirmForm
					what={<>Remove <b>{dialog?.link?.name}</b>?</>}
					says="Its address lets nobody in any more. Who is watching stays until the session ends."
					onCancel={close}
					onConfirm={() => done(store.linkRemove(dialog.serviceId, dialog.link.linkId))}
				/>
			</RemotePopup>
			<RemotePopup panelId="livestreamSession" title="Session" isOpen={kind === 'session'} onClose={close} isWide>
				<SessionDetail store={store} dialog={dialog} />
			</RemotePopup>
			<ActionLogPopup store={store} go={go} panelId="livestreamAction" />
		</>
	);
});

// how long to go on air, with what the engine is and about what it costs
const OnAirForm = observer(function OnAirForm({ store, serviceId }) {
	const channel = store.channelOf(serviceId);
	const [minute, minuteSet] = useState(channel?.setting.durationMinute ?? 60);
	const [state, stateSet] = useState({ isBusy: false, message: '' });
	if (!channel) return null;
	const { setting, option } = channel;
	const profile = option.profileList.find((one) => one.name === setting.profile);
	const price = profilePriceGet(profile, setting.region);
	const start = async () => {
		stateSet({ isBusy: true, message: '' });
		const result = await store.sessionStart(serviceId, minute);
		if (result.code === 0) store.dialogClose();
		else stateSet({ isBusy: false, message: result.message });
	};
	return (
		<div className="doc-auth-form">
			<FactGrid isSingle>
				<FactAct label="How long" title={`A session lasts ${option.sessionMinuteMax} minutes at most; it can be made longer while it runs`}>
					<NumValue
						data={{ value: minute }} config={{ min: 5, max: option.sessionMinuteMax, step: 5, unitText: 'min', align: 'right' }}
						onEvent={(eventType, eventData) => { if (eventType === 'valueChangeAttempt') minuteSet(Number(eventData.value)); }}
					/>
				</FactAct>
				<Fact label="Engine">{profile?.label ?? setting.profile} · {profile?.instanceType} · {setting.region}</Fact>
				<Fact label="Price">about {priceText(price)} an hour</Fact>
				<Fact label="This session">{costText(price * minute / 60)} at most</Fact>
			</FactGrid>
			<div className="doc-auth-note">
				The engine takes about a minute to start. It is released when you go off air, when the time is up, or when nobody sends for {setting.idleStopMinute} minutes.
			</div>
			<div className="doc-auth-message" data-error={state.message ? '' : undefined}>{state.message}</div>
			<div className="doc-auth-button-row">
				<button type="button" className="doc-button" onClick={store.dialogClose}>Cancel</button>
				<button type="button" className="doc-button" data-primary disabled={state.isBusy} onClick={() => void start()}>{state.isBusy ? 'Starting' : 'Go on air'}</button>
			</div>
		</div>
	);
});

const ENDS_SEG_LIST = [{ value: 'never', label: 'Never' }, { value: 'after', label: 'After' }];
const ENDS_HOUR_MAX = 24 * 90;

// when a link ends: never, or so many hours from now
function LinkEndsForm({ dialog, done, store }) {
	const link = dialog?.link;
	const [choice, choiceSet] = useState(link?.timeExpire ? 'after' : 'never');
	const [hour, hourSet] = useState(24);
	const [state, stateSet] = useState({ isBusy: false, message: '' });
	if (!link) return null;
	const save = async () => {
		stateSet({ isBusy: true, message: '' });
		const result = await done(store.linkUpdate(dialog.serviceId, { linkId: link.linkId, expireHour: choice === 'after' ? hour : 0 }));
		if (result.code !== 0) stateSet({ isBusy: false, message: result.message });
	};
	return (
		<div className="doc-auth-form">
			<FactGrid isSingle>
				<Fact label="Ends now">{link.timeExpire ? timeTextDisplay(link.timeExpire) : 'never'}</Fact>
				<FactAct label="Ends">
					<SegmentedControl
						data={{ valueSelected: choice, segList: ENDS_SEG_LIST }} config={{ widthModeSegment: 'auto' }}
						onEvent={(eventType, eventData) => { if (eventType === 'valueSelectedChange') choiceSet(eventData.valueSelected); }}
					/>
				</FactAct>
				<FactAct label="Hours from now" title={choice === 'after' ? undefined : 'The link never ends'}>
					<NumValue
						data={{ value: hour }} config={{ min: 1, max: ENDS_HOUR_MAX, step: 1, unitText: 'h', align: 'right', isDisabled: choice !== 'after' }}
						onEvent={(eventType, eventData) => { if (eventType === 'valueChangeAttempt') hourSet(Number(eventData.value)); }}
					/>
				</FactAct>
			</FactGrid>
			<div className="doc-auth-note">A link that has ended lets nobody in, as one that is removed. The count starts when this is saved.</div>
			<div className="doc-auth-message" data-error={state.message ? '' : undefined}>{state.message}</div>
			<div className="doc-auth-button-row">
				<button type="button" className="doc-button" onClick={store.dialogClose}>Cancel</button>
				<button type="button" className="doc-button" data-primary disabled={state.isBusy} onClick={() => void save()}>{state.isBusy ? 'Saving' : 'Save'}</button>
			</div>
		</div>
	);
}

// one session: what it was, its states with their times, the engine, the last numbers of what flowed
const SessionDetail = observer(function SessionDetail({ store, dialog }) {
	const session = dialog?.session;
	if (!session) return null;
	const channel = store.channelOf(dialog.serviceId);
	const profile = channel?.option.profileList.find((one) => one.name === session.profileName);
	const says = stateSaysGet(session.state);
	const stat = session.stat ?? {};
	return (
		<div className="doc-console-detail">
			<div className="doc-console-detail-head">
				<span className="doc-console-name">{timeTextDisplay(session.timeCreated)}</span>
				<StatusBadge status={session.state} label={says.label} tone={says.tone} />
			</div>
			{session.message ? <div className="doc-note" data-error={session.state === 'failed' ? '' : undefined}>{session.message}</div> : null}
			<FactGrid>
				<Fact label="Lasted">{session.isOpen ? 'on air' : spanText(session.durationMs)}</Fact>
				<Fact label="Why it ended">{session.isOpen ? '—' : endReasonText(session.endReason) || '—'}</Fact>
				<Fact label="Planned end">{timeTextDisplay(session.timeEndPlanned)}</Fact>
				<Fact label="Engine">{profile?.label ?? session.profileName} · {session.engine.instanceType}</Fact>
				<Fact label="Region">{session.region}</Fact>
				<Fact label="Cost">{costText(session.costAboutUsd)} ({priceText(session.engine.pricePerHourUsd)} an hour)</Fact>
				<Fact label="Sent picture">{stat.video ? `${pictureText(stat.video.width, stat.video.height)} · ${framerateText(stat.video.framerate)}` : '—'}</Fact>
				<Fact label="Sent bitrate">{bitrateText(stat.bitrateIn)}</Fact>
				<Fact label="Viewers at the last report">{stat.viewerCount ?? '—'}</Fact>
			</FactGrid>
			<div className="doc-console-log">
				{session.stateList.map((one, index) => (
					<div key={index} className="doc-console-log-line">
						<span className="doc-console-log-time">{timeTextDisplay(one.time, { part: 'second', isYearShown: false })}</span>
						<span>{stateSaysGet(one.state).label}{one.note ? `: ${one.note}` : ''}</span>
					</div>
				))}
			</div>
		</div>
	);
});
