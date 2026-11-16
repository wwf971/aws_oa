import { useMemo } from 'react';
import { observer } from 'mobx-react-lite';
import { ChevronRight, FolderPlus, HardDrive, LoaderCircle, RefreshCw, Settings2, Upload } from 'lucide-react';
import { PanelPopup, timeTextGet, useCompStateStore } from '@wwf971/react-doc';
import { DRIVE_UNGROUPED_KEY, driveCellListGet, driveGroupMemberAddProblem, driveListMove } from './DriveData.js';
import { useDriveModel } from './DriveRead.js';
import { DriveStore } from './DriveStore.js';
import { DriveCellPopover, DriveDetailPopup, driveCellActivate } from './DriveAction.jsx';
import { DriveGrid, driveCellViewGet } from './DriveGrid.jsx';
import {
	driveGroupCreate, driveGroupMemberAdd, driveGroupMemberListWrite, driveGroupMemberRemove, driveGroupNowGet, driveRemove, driveSourceOfServiceBuild, driveUploadRun,
} from './DriveTransfer.js';
import { DriveUploadPopup } from './DriveUploadPopup.jsx';
import './Drive.css';

const SECTION_TOP = '~top';

// what the block names to show: one section per group, or the top of the drive
//   param.group       a group (its key), or param.groupList: several, each a section with its title
function sectionListRead(param, model) {
	const keyList = Array.isArray(param.groupList) ? param.groupList.map(String) : param.group ? [String(param.group)] : [];
	if (keyList.length === 0) return [{ id: SECTION_TOP, startKey: '', isTitled: false }];
	return keyList.map((key) => ({ id: key, startKey: key, isTitled: keyList.length > 1 || param.isTitleShown === true, isMissing: key !== DRIVE_UNGROUPED_KEY && !model.groupByKey.has(key) }));
}

export function DriveLoading({ read }) {
	return (
		<p className="doc-status drive-loading">
			<LoaderCircle aria-hidden="true" size={12} className="doc-spin" />
			<span>Reading the drive ({read.countAll - read.countLoading} of {read.countAll})</span>
		</p>
	);
}

// The mode "groups" of a drive (doc/README.md#the-groups-view): the uploads and groups of a place of
// the drive as a grid of near square cells. A click is the action: a group is entered, an upload
// downloaded at once (an encrypted one asks for its password at the cell first). The ⋯ of a cell,
// or a right click, opens its menu: its details (a dialog), and when managing, what changes it.
//
//   param.group / param.groupList   the groups shown (absent: the top of the drive, every group no group holds)
//   param.isTitleShown              a title over a single group
//   param.cellSize                  the size of a cell in px (default 112)
//   param.height                    the most a grid is tall before it scrolls (default 26rem)
//
// Uploading, removing, taking out of a group, ordering by dragging: in the edit mode of the
// document, or by Manage for a drive the reader owns (a partition at a storage point, which a built
// page writes too, having no edit mode).
export const AssetDriveGroups = observer(function AssetDriveGroups({ data = {}, config = {} }) {
	if (!config.objectFrontend) return <p className="doc-error">AssetDriveGroups is a mode of a drive (ObjectFrontend).</p>;
	return <AssetDriveGroupsRead service={config.objectFrontend} config={config} param={data.param ?? {}} />;
});

const AssetDriveGroupsRead = observer(function AssetDriveGroupsRead({ service, config, param }) {
	const store = useCompStateStore(config, 'assetDrive', () => new DriveStore());
	const { read, model } = useDriveModel(service);
	if (!model) return <DriveLoading read={read} />;
	return <AssetDriveGroupsBody service={service} model={model} store={store} param={param} problemList={[...read.problemList, ...model.problemList]} />;
});

const AssetDriveGroupsBody = observer(function AssetDriveGroupsBody({ service, model, store, param, problemList }) {
	const source = useMemo(() => driveSourceOfServiceBuild(service, model), [service, model]);
	const sectionList = sectionListRead(param, model);
	const partitionList = service.partitionList ?? [];
	const partitionWrite = service.partitionDefault ?? partitionList[0];
	const remoteList = partitionList.filter((one) => one.storage?.driverPlace === 'page');
	const isEditing = service.docState?.isEditing === true;
	const isManageOffered = !isEditing && remoteList.length > 0;
	const isManaging = isEditing || (isManageOffered && store.isManaging);
	const writeReason = partitionWrite ? service.partitionWriteUnavailableReasonGet(partitionWrite.id) : 'the drive has no partition';
	const cellSize = Math.max(72, Math.min(200, Number(param.cellSize) || 112));
	const heightMax = typeof param.height === 'string' && param.height ? param.height : Number(param.height) > 0 ? `${Number(param.height)}px` : '26rem';
	const placeOf = (section) => {
		const keyList = store.pathGet(section.id);
		return { keyList, groupKey: keyList.length ? keyList[keyList.length - 1] : section.startKey };
	};
	// the section a popover or the details stand in: the group it shows is the one a cell leaves
	const sectionOf = (sectionId) => sectionList.find((one) => one.id === sectionId) ?? sectionList[0];
	const sectionFirst = sectionList[0];
	const groupKeyOfPopover = placeOf(sectionOf(store.popover.sectionId)).groupKey;
	const groupEnter = (sectionId) => (key) => {
		const section = sectionOf(sectionId);
		store.pathSet(section.id, [...placeOf(section).keyList, key]);
	};
	const manage = isManaging ? {
		groupKey: model.groupByKey.has(groupKeyOfPopover) ? groupKeyOfPopover : '',
		isWritable: !writeReason,
		reason: writeReason,
		groupOptionList: (key) => [...model.groupByKey.values()].filter((group) => !driveGroupMemberAddProblem(model, group.key, key)).map((group) => ({ key: group.key, name: group.name })),
		rename: (key, name) => store.actionRun(() => service.assetMetaSet(key, { name: name.trim() }), 'Renamed.'),
		leave: (groupKey, key) => store.actionRun(() => driveGroupMemberRemove(service, model, groupKey, key), `Taken out of ${model.groupByKey.get(groupKey)?.name}.`),
		add: (groupKey, key) => store.actionRun(() => driveGroupMemberAdd(service, model, groupKey, key), `Added to ${model.groupByKey.get(groupKey)?.name}.`),
		remove: (key) => store.actionRun(() => driveRemove(service, model, key, (text) => store.actionSet({ isPending: true, message: text })), 'Deleted.'),
	} : undefined;
	// a cell dragged before another: the new order written into the group shown
	const moveIn = (groupKey) => (key, indexTo) => {
		const listNow = driveGroupNowGet(service, model, groupKey).memberList;
		const cellKeyList = driveCellListGet(model, groupKey).map((cell) => cell.key);
		const indexFrom = cellKeyList.indexOf(key);
		const cellKeyNext = driveListMove(cellKeyList, key, indexFrom < indexTo ? indexTo - 1 : indexTo);
		// members the model leaves out (written by hand, naming nothing) keep their place at the end
		const memberList = [...cellKeyNext, ...listNow.filter((one) => !cellKeyNext.includes(one))];
		void store.actionRun(() => driveGroupMemberListWrite(service, model, groupKey, memberList), 'The order was saved.');
	};
	const uploadRun = (pickOption) => store.uploadRun((pending, progress) => driveUploadRun(service, model, pending, {
		folderMode: store.upload.folderMode, cipherKey: pickOption.cipherKey, cipherParam: store.upload.param, storagePreference: store.upload.storagePreference,
		partition: store.upload.partition || partitionWrite?.id, groupKeyList: store.upload.groupKeyList, timeUploaded: timeTextGet(),
	}, progress));
	return (
		<div className="drive not-prose">
			<div className="drive-toolbar">
				<span className="drive-toolbar-title"><HardDrive size={14} aria-hidden="true" />{service.object?.name || 'Drive'}</span>
				{remoteList.map((partition) => <DrivePartitionLine key={partition.id} service={service} partition={partition} />)}
				<span className="drive-toolbar-gap" />
				{isManaging ? (
					<>
						<button type="button" className="doc-button" data-primary disabled={Boolean(writeReason)} title={writeReason || 'files or a folder, into the group shown'} onClick={() => {
							const groupKey = placeOf(sectionFirst).groupKey;
							store.uploadOpen({ partition: partitionWrite?.id, groupKeyList: model.groupByKey.has(groupKey) ? [groupKey] : [] });
						}}><Upload size={12} aria-hidden="true" />Upload…</button>
						<button type="button" className="doc-button" disabled={Boolean(writeReason)} title={writeReason || 'a group, in the group shown'} onClick={() => {
							const groupKey = placeOf(sectionFirst).groupKey;
							store.groupNewOpen({ parentKey: model.groupByKey.has(groupKey) ? groupKey : '', partition: partitionWrite?.id });
						}}><FolderPlus size={12} aria-hidden="true" />New group…</button>
					</>
				) : null}
				{isManageOffered ? (
					<button type="button" className="doc-button" aria-pressed={store.isManaging} title="upload, remove and order: the drive is yours, held by its storage point" onClick={() => store.manageSet(!store.isManaging)}><Settings2 size={12} aria-hidden="true" />{store.isManaging ? 'Done' : 'Manage'}</button>
				) : null}
			</div>
			<div className="drive-body">
				<div className="drive-section-list">
					{sectionList.map((section) => {
						const place = placeOf(section);
						const cellList = section.isMissing ? [] : driveCellListGet(model, place.groupKey).map((cell) => driveCellViewGet(model, cell));
						const isOrdered = isManaging && !writeReason && model.groupByKey.has(place.groupKey);
						return (
							<section key={section.id} className="drive-section">
								{section.isTitled ? <div className="drive-section-title">{model.groupByKey.get(section.startKey)?.name ?? (section.startKey === DRIVE_UNGROUPED_KEY ? 'Not in a group' : section.startKey)}</div> : null}
								{section.isTitled && place.keyList.length === 0 ? null : <DrivePlaceBar model={model} section={section} keyList={place.keyList} onPathSet={(keyList) => store.pathSet(section.id, keyList)} />}
								<div className="drive-grid-scroll" style={{ maxHeight: heightMax }}>
									<DriveGrid
										cellList={cellList}
										cellSize={cellSize}
										progressByKey={store.progressByKey}
										keyActive={store.popover.sectionId === section.id ? store.popover.key : ''}
										emptyText={section.isMissing ? `The drive has no group ${section.startKey}.` : driveEmptyTextGet(service, remoteList, place.groupKey ? 'This group holds nothing yet.' : 'The drive holds nothing yet.')}
										onActivate={(cell, element) => driveCellActivate({ store, model, source, cell, sectionId: section.id, anchor: element, onGroupEnter: groupEnter(section.id) })}
										onMenu={(cell, element) => store.popoverOpen('menu', cell.key, section.id, element)}
										onMove={isOrdered ? moveIn(place.groupKey) : undefined}
										drag={isOrdered ? {
											keyDragged: store.drag.sectionId === section.id ? store.drag.keyDragged : '', keyOver: store.drag.keyOver,
											start: (key) => store.dragStart(section.id, key), over: (key) => store.dragOver(key), end: () => store.dragEnd(),
										} : undefined}
									/>
								</div>
							</section>
						);
					})}
				</div>
			</div>
			<DriveCellPopover store={store} model={model} source={source} manage={manage} onGroupEnter={groupEnter(store.popover.sectionId)} />
			<DriveDetailPopup store={store} model={model} source={source} onGroupEnter={groupEnter(store.detailSectionId)} />
			<div className="drive-message" {...(store.action.isError ? { 'data-error': true } : {})}>{store.action.message}</div>
			{problemList.length ? (
				<details className="drive-problem">
					<summary>{problemList.length} {problemList.length === 1 ? 'thing does' : 'things do'} not fit in the data</summary>
					<ul>{problemList.slice(0, 40).map((problem, index) => <li key={index}>{problem}</li>)}</ul>
				</details>
			) : null}
			<DriveUploadPopup store={store} model={model} service={service} onRun={uploadRun} />
			<DriveGroupNewPopup store={store} model={model} onRun={() => store.groupNewRun((input) => driveGroupCreate(service, model, { ...input, name: input.name.trim() || groupNameDefaultGet(model) }))} />
		</div>
	);
});

// where a section is: its start, then the groups entered, each a button back to it
const DrivePlaceBar = observer(function DrivePlaceBar({ model, section, keyList, onPathSet }) {
	const startLabel = section.startKey ? (model.groupByKey.get(section.startKey)?.name ?? (section.startKey === DRIVE_UNGROUPED_KEY ? 'Not in a group' : section.startKey)) : 'All groups';
	return (
		<nav className="drive-place" aria-label="Where this is in the drive">
			<button type="button" className="drive-place-segment" aria-current={keyList.length === 0 ? 'true' : undefined} onClick={() => onPathSet([])}>{startLabel}</button>
			{keyList.map((key, index) => (
				<span key={`${key}-${index}`} className="drive-place-step">
					<ChevronRight size={12} aria-hidden="true" />
					<button type="button" className="drive-place-segment" aria-current={index === keyList.length - 1 ? 'true' : undefined} onClick={() => onPathSet(keyList.slice(0, index + 1))}>
						{key === DRIVE_UNGROUPED_KEY ? 'Not in a group' : model.groupByKey.get(key)?.name ?? key}
					</button>
				</span>
			))}
		</nav>
	);
});

// a partition a storage point holds: its state, and what to do about it
// what an empty grid says: "nothing yet" only once every partition kept at a storage point was
// read; before, why it was not (signed out, reading, not allowed, out of reach)
export function driveEmptyTextGet(service, remoteList, textEmpty) {
	const statusOf = (partition) => partition.storage?.remote?.status ?? 'idle';
	const signedOut = remoteList.find((one) => statusOf(one) === 'authRequired');
	if (signedOut) {
		return (
			<span className="drive-empty-why">
				<span>Not read yet: what {signedOut.label || signedOut.id} keeps is read once you are signed in.</span>
				<button type="button" className="doc-button" data-primary onClick={() => void service.partitionSignIn(signedOut.id)}>Sign in</button>
			</span>
		);
	}
	if (remoteList.some((one) => ['idle', 'loading'].includes(statusOf(one)))) return 'Reading the drive…';
	const failed = remoteList.find((one) => ['forbidden', 'unreachable', 'error'].includes(statusOf(one)));
	if (failed) return `${failed.label || failed.id} was not read${failed.storage.remote.message ? `: ${failed.storage.remote.message}` : '.'}`;
	return textEmpty;
}

export const DrivePartitionLine = observer(function DrivePartitionLine({ service, partition }) {
	const remote = partition.storage?.remote;
	const status = remote?.status ?? 'idle';
	const text = { idle: 'not read', loading: 'reading', ready: remote?.isFromCache ? 'from the cache' : 'read', absent: 'empty', authRequired: 'signed out', forbidden: 'not allowed', unreachable: 'out of reach', error: 'failed' }[status] ?? status;
	return (
		<span className="drive-partition" title={remote?.message || partition.description || ''}>
			<span className="drive-partition-label">{partition.label || partition.id}</span>
			<span className="doc-badge-outline" {...(status === 'ready' && !remote?.isFromCache ? { 'data-primary': true } : {})}>{text}</span>
			{status === 'authRequired' ? <button type="button" className="doc-button" data-primary onClick={() => void service.partitionSignIn(partition.id)}>Sign in</button> : (
				<button type="button" className="doc-button-icon" aria-label={`Read ${partition.label || partition.id} again`} title="ask the storage point whether it changed" disabled={remote?.isRefreshing || status === 'loading'} onClick={() => void service.partitionRefresh(partition.id)}>
					<RefreshCw size={12} className={remote?.isRefreshing ? 'doc-spin' : ''} aria-hidden="true" />
				</button>
			)}
		</span>
	);
});

function groupNameDefaultGet(model) {
	const nameSet = new Set([...model.groupByKey.values()].map((group) => group.name));
	for (let index = model.groupByKey.size + 1; ; index++) if (!nameSet.has(`Group ${index}`)) return `Group ${index}`;
}

const DriveGroupNewPopup = observer(function DriveGroupNewPopup({ store, model, onRun }) {
	const { groupNew } = store;
	const parent = model.groupByKey.get(groupNew.parentKey);
	return (
		<PanelPopup panelId="assetDriveGroupNew" title="New group" isOpen={groupNew.isOpen} onClose={() => store.groupNewClose()} className="drive-popup is-small" bodyClassName="drive-popup-body">
			<form className="drive-form" onSubmit={(event) => { event.preventDefault(); void onRun(); }}>
				<label className="drive-field">
					<span className="drive-field-label">Name</span>
					<input className="drive-input" autoFocus placeholder={groupNameDefaultGet(model)} value={groupNew.name} onChange={(event) => store.groupNewFieldSet('name', event.target.value)} />
				</label>
				<label className="drive-field">
					<span className="drive-field-label">Description</span>
					<input className="drive-input" value={groupNew.description} onChange={(event) => store.groupNewFieldSet('description', event.target.value)} />
				</label>
				<div className="drive-note">Goes {parent ? `into ${parent.name}` : 'to the top of the drive'}; it may join more groups later.</div>
				<div className="drive-message" data-error>{groupNew.message}</div>
				<div className="drive-button-row">
					<button type="submit" className="doc-button" data-primary disabled={groupNew.isPending}>{groupNew.isPending ? 'Making…' : 'Make the group'}</button>
					<button type="button" className="doc-button" onClick={() => store.groupNewClose()}>Cancel</button>
				</div>
			</form>
		</PanelPopup>
	);
});
