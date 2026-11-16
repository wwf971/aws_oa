import { useEffect, useState } from 'react';
import { observer } from 'mobx-react-lite';
import { Download, FolderOpen, LoaderCircle } from 'lucide-react';
import { timeTextDisplay } from '@wwf971/react-doc';
import { DRIVE_FOLDER_MODE_CIPHER, DRIVE_FOLDER_MODE_RAW, DRIVE_FOLDER_MODE_ZIP, DRIVE_KIND_FOLDER, driveEntryLookGet, driveSizeText } from './DriveData.js';
import { DriveIcon } from './DriveGrid.jsx';
import { driveBytesSave, driveEntryOpen } from './DriveTransfer.js';

const FOLDER_MODE_TEXT = {
	[DRIVE_FOLDER_MODE_RAW]: 'kept as it is: a blob per file',
	[DRIVE_FOLDER_MODE_ZIP]: 'kept as one zip',
	[DRIVE_FOLDER_MODE_CIPHER]: 'encrypted into one file: names and structure inside',
};

// what a cipher asks for, once it is loaded from wherever the source keeps it
function useCipherParamList(source, cipherId) {
	const [paramList, setParamList] = useState(null);
	useEffect(() => {
		let isLive = true;
		setParamList(null);
		if (!cipherId) return undefined;
		void source.cipherGet(cipherId).then((result) => {
			if (isLive) setParamList(result.code === 0 ? result.data.paramList ?? [] : [{ id: 'password', label: 'Password', kind: 'password', isRequired: true }]);
		});
		return () => { isLive = false; };
	}, [source, cipherId]);
	return paramList;
}

const DriveFact = ({ label, children }) => (
	<div className="drive-fact"><span className="drive-fact-label">{label}</span><span className="drive-fact-value">{children}</span></div>
);

// The panel of the cell chosen (doc/README.md#the-groups-view): what it is, the download (with
// what its cipher needs, typed here and dropped after), and, when managing, what changes it.
//   store     the block's DriveStore (the download in progress)
//   source    where bytes and ciphers come from (DriveTransfer.js)
//   manage    undefined (reading), or { groupKey, groupList, isWritable, reason, rename(key, name),
//             leave(groupKey, key), add(groupKey, key), remove(key) }
export const DriveDetail = observer(function DriveDetail({ model, cellKey, store, source, manage, onGroupOpen }) {
	const entry = model.entryByKey.get(cellKey);
	const group = model.groupByKey.get(cellKey);
	if (!entry && !group) return <div className="drive-detail is-empty">Choose an item to see what it is and to download it; a group opens with a double click.</div>;
	return entry ? <DriveDetailEntry model={model} entry={entry} store={store} source={source} manage={manage} /> : <DriveDetailGroup model={model} group={group} store={store} manage={manage} onGroupOpen={onGroupOpen} />;
});

const DriveDetailEntry = observer(function DriveDetailEntry({ model, entry, store, source, manage }) {
	const { descriptor } = entry;
	const look = driveEntryLookGet(entry);
	const paramList = useCipherParamList(source, descriptor.cipher?.id ?? '');
	const { download } = store;
	const isOwn = download.key === entry.key;
	const partCount = descriptor.kind === DRIVE_KIND_FOLDER && descriptor.mode === DRIVE_FOLDER_MODE_RAW
		? descriptor.entryList.reduce((sum, one) => sum + one.stored.blobList.length, 0)
		: descriptor.stored.blobList.length;
	const storedSize = descriptor.kind === DRIVE_KIND_FOLDER && descriptor.mode === DRIVE_FOLDER_MODE_RAW
		? descriptor.entryList.reduce((sum, one) => sum + one.stored.size, 0)
		: descriptor.stored.size;
	const downloadRun = async () => {
		store.downloadStart();
		const result = await driveEntryOpen(entry, source, download.param, (text) => store.downloadProgress(text));
		if (result.code === 0) driveBytesSave(result.data.fileName, result.data.bytes, result.data.contentType);
		store.downloadEnd(result);
	};
	return (
		<div className="drive-detail">
			<div className="drive-detail-head">
				<DriveIcon look={look} size={30} />
				<div className="drive-detail-title">
					<span className="drive-detail-name">{entry.name}</span>
					<span className="drive-detail-type">{look.typeText}</span>
				</div>
			</div>
			<div className="drive-fact-list">
				<DriveFact label="Size">{driveSizeText(descriptor.size)}{descriptor.kind === DRIVE_KIND_FOLDER && descriptor.entryCount !== null ? `, ${descriptor.entryCount} ${descriptor.entryCount === 1 ? 'entry' : 'entries'}` : ''}</DriveFact>
				{descriptor.kind === DRIVE_KIND_FOLDER ? <DriveFact label="Kept">{FOLDER_MODE_TEXT[descriptor.mode]}</DriveFact> : null}
				<DriveFact label="Stored">{driveSizeText(storedSize)}{partCount > 1 ? ` in ${partCount} parts` : ''}</DriveFact>
				<DriveFact label="Encrypted">{descriptor.cipher ? descriptor.cipher.name : 'no'}</DriveFact>
				{descriptor.timeUploaded ? <DriveFact label="Uploaded">{timeTextDisplay(descriptor.timeUploaded)}</DriveFact> : null}
				{entry.parentKeyList.length ? <DriveFact label="In">{entry.parentKeyList.map((key) => model.groupByKey.get(key)?.name ?? key).join(', ')}</DriveFact> : null}
			</div>
			{descriptor.cipher ? (
				<form className="drive-detail-param" onSubmit={(event) => { event.preventDefault(); void downloadRun(); }}>
					{(paramList ?? []).map((param) => (
						<label key={param.id} className="drive-field">
							<span className="drive-field-label">{param.label || param.id}</span>
							<input className="drive-input" type={param.kind === 'password' ? 'password' : 'text'} autoComplete="off" value={isOwn ? download.param[param.id] ?? '' : ''} onChange={(event) => store.downloadParamSet(param.id, event.target.value)} />
						</label>
					))}
				</form>
			) : null}
			<div className="drive-button-row">
				<button type="button" className="doc-button" data-primary disabled={download.isPending || (descriptor.cipher && paramList === null)} onClick={() => void downloadRun()}>
					{download.isPending && isOwn ? <LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> : <Download size={12} aria-hidden="true" />}
					{descriptor.kind === DRIVE_KIND_FOLDER ? 'Download as zip' : 'Download'}
				</button>
			</div>
			<div className="drive-message" {...(isOwn && download.isError ? { 'data-error': true } : {})}>{isOwn ? download.progressText || download.message : ''}</div>
			{manage ? <DriveDetailManage model={model} thing={entry} store={store} manage={manage} /> : null}
		</div>
	);
});

const DriveDetailGroup = observer(function DriveDetailGroup({ model, group, store, manage, onGroupOpen }) {
	return (
		<div className="drive-detail">
			<div className="drive-detail-head">
				<DriveIcon look={driveEntryLookGet({ kind: 'group' })} size={30} />
				<div className="drive-detail-title">
					<span className="drive-detail-name">{group.name}</span>
					<span className="drive-detail-type">group</span>
				</div>
			</div>
			{group.description ? <div className="drive-detail-text">{group.description}</div> : null}
			<div className="drive-fact-list">
				<DriveFact label="Holds">{group.memberEntryList.length} uploads, {group.memberGroupList.length} groups</DriveFact>
				{group.parentKeyList.length ? <DriveFact label="In">{group.parentKeyList.map((key) => model.groupByKey.get(key)?.name ?? key).join(', ')}</DriveFact> : <DriveFact label="In">the top</DriveFact>}
			</div>
			<div className="drive-button-row">
				<button type="button" className="doc-button" onClick={() => onGroupOpen?.(group.key)}><FolderOpen size={12} aria-hidden="true" />Open</button>
			</div>
			{manage ? <DriveDetailManage model={model} thing={group} store={store} manage={manage} /> : null}
		</div>
	);
});

// renaming, leaving the group shown, joining another, removing for good
const DriveDetailManage = observer(function DriveDetailManage({ model, thing, store, manage }) {
	const [name, setName] = useState(thing.name);
	useEffect(() => setName(thing.name), [thing.key, thing.name]);
	const disabled = !manage.isWritable || store.action.isPending;
	const title = manage.isWritable ? '' : manage.reason;
	const groupHere = manage.groupKey ? model.groupByKey.get(manage.groupKey) : undefined;
	const groupOptionList = manage.groupOptionList(thing.key);
	const isGroup = model.groupByKey.has(thing.key);
	return (
		<div className="drive-manage">
			<form className="drive-manage-row" onSubmit={(event) => { event.preventDefault(); void manage.rename(thing.key, name); }}>
				<input className="drive-input" aria-label="Name" value={name} disabled={disabled} title={title} onChange={(event) => setName(event.target.value)} />
				<button type="submit" className="doc-button" disabled={disabled || !name.trim() || name.trim() === thing.name} title={title}>Rename</button>
			</form>
			<div className="drive-manage-row">
				<select className="drive-input" aria-label="A group to add it to" value={store.memberAddKey} disabled={disabled || groupOptionList.length === 0} title={title} onChange={(event) => store.memberAddKeySet(event.target.value)}>
					<option value="">{groupOptionList.length ? 'Add to a group…' : 'No group can take it'}</option>
					{groupOptionList.map((one) => <option key={one.key} value={one.key}>{one.name}</option>)}
				</select>
				<button type="button" className="doc-button" disabled={disabled || !store.memberAddKey} title={title} onClick={() => void manage.add(store.memberAddKey, thing.key)}>Add</button>
			</div>
			<div className="drive-button-row">
				{groupHere ? (
					<button type="button" className="doc-button" disabled={disabled} title={title || `${thing.name} stays in the drive${thing.parentKeyList.length === 1 ? ', at the top' : ''}`} onClick={() => void manage.leave(groupHere.key, thing.key)}>Take out of {groupHere.name}</button>
				) : null}
				{store.confirm === `remove:${thing.key}` ? (
					<>
						<button type="button" className="doc-button" data-danger disabled={disabled} onClick={() => void manage.remove(thing.key)}>{isGroup ? 'Delete the group' : 'Delete for good'}</button>
						<button type="button" className="doc-button" onClick={() => store.confirmSet('')}>Cancel</button>
					</>
				) : (
					<button type="button" className="doc-button" disabled={disabled} title={title || (isGroup ? 'the group goes; what it holds stays' : 'out of every group, its bytes removed')} onClick={() => store.confirmSet(`remove:${thing.key}`)}>Delete…</button>
				)}
			</div>
		</div>
	);
});
