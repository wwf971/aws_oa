import { useEffect } from 'react';
import { observer } from 'mobx-react-lite';
import { AddButton, PlaceHead, timeShort } from '@react-doc-package/remote-console/comp-mdx/kit/RemotePlace.jsx';
import { CellNumber, CellText, CellTwoLine, RemoteTable, StatusBadge } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteTable.jsx';
import { channelNewReasonGet, channelPlaceBuild, spanText, stateSaysGet } from './livestream-format.js';

// The channels of the account: what each is called, whether it is on air, where its engine runs
// and what it does to the picture, when it was last on air, who watches now. A click on a channel
// opens it; a new channel is made at once (the service names it and gives it the settings of the
// deployment), and what a form would ask is changed afterwards, where it is shown.

export const PlaceChannelList = observer(function PlaceChannelList({ store, go }) {
	const channelList = store.channelList;
	const idKey = channelList.map((one) => one.serviceId).join('|');
	// the channels on screen: each is read, and read again while it is on air
	useEffect(() => {
		store.watchSet(idKey ? idKey.split('|') : []);
		return () => store.watchSet([]);
	}, [store, idKey]);

	const template = store.template;
	const reason = channelNewReasonGet(template);
	const usage = template?.usage;
	const create = async () => {
		const result = await store.channelCreate();
		if (result.code === 0 && result.data?.instance?.serviceId) go(channelPlaceBuild(result.data.instance.serviceId));
	};
	const profileLabelGet = (channel) => channel.option?.profileList?.find((one) => one.name === channel.setting?.profile)?.label ?? channel.setting?.profile ?? '';
	const columnList = [
		{ id: 'name', label: 'Channel', width: 240, render: (row) => <CellText text={row.instance.name} /> },
		{
			id: 'state', label: 'State', width: 110,
			render: (row) => {
				if (!row.channel) return <CellText text={row.read.state === 'error' ? row.read.message : ''} isMuted />;
				const says = stateSaysGet(row.channel.state);
				return <StatusBadge status={row.channel.state} label={says.label} tone={says.tone} />;
			},
		},
		{ id: 'engine', label: 'Engine', width: 190, render: (row) => (row.channel ? <CellTwoLine main={profileLabelGet(row.channel)} sub={row.channel.setting?.region} /> : null) },
		{
			id: 'air', label: 'On air', width: 190,
			render: (row) => {
				const { channel } = row;
				if (!channel) return null;
				if (channel.session) return <CellTwoLine main={`since ${timeShort(channel.session.timeCreated)}`} sub={`until ${timeShort(channel.session.timeEndPlanned)}`} />;
				if (channel.sessionLast) return <CellTwoLine main={`last ${timeShort(channel.sessionLast.timeCreated)}`} sub={`for ${spanText(channel.sessionLast.durationMs)}`} />;
				return <CellText text="never yet" isMuted />;
			},
		},
		{ id: 'viewer', label: 'Viewers', width: 90, align: 'right', render: (row) => <CellNumber text={row.channel?.session ? String(row.channel.session.stat?.viewerCount ?? 0) : ''} /> },
	];
	const rowList = channelList.map((instance) => {
		const read = store.channelReadGet(instance.serviceId);
		return { id: instance.serviceId, instance, read, channel: read.channel };
	});
	return (
		<div className="doc-console-place">
			<PlaceHead title="Channels" says="A channel is what one stream is sent to and watched at. Its engine is a machine that runs only while the channel is on air; off air there is nothing that costs.">
				<AddButton label="New channel" title={reason || 'A channel made at once: it is named and set up afterwards'} isDisabled={Boolean(reason) || store.busyCount > 0} onClick={() => void create()} />
				{usage?.isAllowed ? <span className="doc-console-section-says">{usage.instanceCount} of {usage.instanceCountMax}</span> : null}
			</PlaceHead>
			{reason ? <div className="doc-note">{reason}.</div> : null}
			<RemoteTable
				store={store} tableId="channel" columnList={columnList} rowList={rowList}
				emptyText={reason ? 'No channel.' : 'No channel yet. Make the first one with New channel.'}
				onRowClick={(row) => go(channelPlaceBuild(row.id))}
				onRowMenu={(row, point) => store.menuOpen({ kind: 'channel', id: row.id, point })}
			/>
		</div>
	);
});
