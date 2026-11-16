import { useEffect, useRef, useState } from 'react';
import { observer } from 'mobx-react-lite';
import { Download, FolderInput, FolderOpen, Info, LoaderCircle, Pencil, Trash2, X } from 'lucide-react';
import { AnchoredPopover, PanelPopup, timeTextDisplay } from '@wwf971/react-doc';
import { DRIVE_FOLDER_MODE_CIPHER, DRIVE_FOLDER_MODE_RAW, DRIVE_FOLDER_MODE_ZIP, DRIVE_KIND_FOLDER, driveEntryLookGet, driveSizeText } from './DriveData.js';
import { DriveIcon } from './DriveGrid.jsx';
import { driveBytesSave, driveEntryOpen } from './DriveTransfer.js';

// What a cell does (doc/README.md#the-groups-view). A click is the action itself: a group is
// entered, an upload downloaded at once; an encrypted one first asks for what its cipher needs, in
// a small prompt at the cell. The steps of a download show on the cell. The rest (details,
// renaming, the groups it is in, deleting) is the menu of the cell, its ⋯ button or a right
// click; the details are a dialog. Nothing stands beside the grid.

const DOWNLOAD_DONE_MS = 2500;
const FOLDER_MODE_TEXT = {
	[DRIVE_FOLDER_MODE_RAW]: 'as it is: a blob per file',
	[DRIVE_FOLDER_MODE_ZIP]: 'as one zip',
	[DRIVE_FOLDER_MODE_CIPHER]: 'encrypted into one file: names and structure inside',
};

// one download: the bytes read, decrypted with param, handed to the browser; the steps on the cell
export async function driveEntryDownload(store, entry, source, param = {}) {
	store.progressSet(entry.key, { isPending: true, text: 'Reading', isError: false });
	const result = await driveEntryOpen(entry, source, param, (text) => store.progressSet(entry.key, { isPending: true, text, isError: false }));
	if (result.code !== 0) {
		store.progressSet(entry.key, { isPending: false, text: result.message, isError: true });
		return result;
	}
	driveBytesSave(result.data.fileName, result.data.bytes, result.data.contentType);
	store.progressSet(entry.key, { isPending: false, text: 'Downloaded', isError: false });
	setTimeout(() => { if (store.progressByKey[entry.key]?.text === 'Downloaded') store.progressSet(entry.key, null); }, DOWNLOAD_DONE_MS);
	return result;
}

// a click on a cell (or Enter): a group entered, an upload downloaded, or its password asked
//   anchor   the element the prompt stands against
export function driveCellActivate({ store, model, source, cell, sectionId, anchor, onGroupEnter }) {
	if (cell.isGroup) {
		store.popoverClose();
		onGroupEnter(cell.key);
		return;
	}
	const entry = model.entryByKey.get(cell.key);
	if (!entry || entry.status !== 'found' || store.progressByKey[cell.key]?.isPending) return;
	if (entry.descriptor.cipher) {
		store.popoverOpen('password', cell.key, sectionId, anchor);
		return;
	}
	store.popoverClose();
	void driveEntryDownload(store, entry, source, {});
}

// the downloads going on, in one line: for a view whose cells cannot show them (the map)
export const DriveProgressLine = observer(function DriveProgressLine({ store, model }) {
	const keyList = Object.keys(store.progressByKey);
	if (keyList.length === 0) return null;
	return (
		<span className="drive-progress-line" aria-live="polite">
			{keyList.map((key) => {
				const progress = store.progressByKey[key];
				return (
					<span key={key} className="drive-message" {...(progress.isError ? { 'data-error': true } : {})}>
						{progress.isPending ? <LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> : null}
						{model.entryByKey.get(key)?.name ?? key}: {progress.text}
					</span>
				);
			})}
		</span>
	);
});

// what a cipher asks for, once it is loaded from wherever the source keeps it
export function useCipherParamList(source, cipherId) {
	const [paramList, setParamList] = useState(null);
	useEffect(() => {
		let isLive = true;
		setParamList(null);
		if (!cipherId || !source) return undefined;
		void source.cipherGet(cipherId).then((result) => {
			if (isLive) setParamList(result.code === 0 ? result.data.paramList ?? [] : [{ id: 'password', label: 'Password', kind: 'password', isRequired: true }]);
		});
		return () => { isLive = false; };
	}, [source, cipherId]);
	return paramList;
}

// the popover dismissed by a pointer going down outside it and its anchor, or by Escape
function usePopoverDismiss(ref, anchor, onClose) {
	useEffect(() => {
		const onPointerDown = (event) => {
			if (ref.current?.contains(event.target) || anchor?.contains(event.target)) return;
			onClose();
		};
		const onKeyDown = (event) => { if (event.key === 'Escape') onClose(); };
		document.addEventListener('pointerdown', onPointerDown, true);
		document.addEventListener('keydown', onKeyDown);
		return () => {
			document.removeEventListener('pointerdown', onPointerDown, true);
			document.removeEventListener('keydown', onKeyDown);
		};
	}, [ref, anchor, onClose]);
}

// The popover open at a cell, whichever it is.
//   manage   undefined (reading), or { isWritable, reason, groupKey (the group shown), groupOptionList(key),
//            rename(key, name), add(groupKey, key), leave(groupKey, key), remove(key) }
export const DriveCellPopover = observer(function DriveCellPopover({ store, model, source, manage, onGroupEnter }) {
	const { popover } = store;
	const anchorRef = useRef(null);
	anchorRef.current = popover.anchor;
	const ref = useRef(null);
	usePopoverDismiss(ref, popover.anchor, () => store.popoverClose());
	if (!popover.kind || !popover.anchor?.isConnected) return null;
	const entry = model.entryByKey.get(popover.key);
	const group = model.groupByKey.get(popover.key);
	const thing = entry ?? group;
	if (!thing) return null;
	return (
		<AnchoredPopover anchorRef={anchorRef} className="drive-popover">
			<span ref={ref} className="drive-popover-body" role="dialog" aria-label={thing.name}>
				{popover.kind === 'password' && entry ? <DrivePasswordPrompt store={store} entry={entry} source={source} /> : null}
				{popover.kind === 'menu' ? <DriveCellMenu store={store} model={model} source={source} thing={thing} manage={manage} onGroupEnter={onGroupEnter} /> : null}
				{popover.kind === 'rename' && manage ? <DriveRenameForm store={store} thing={thing} manage={manage} /> : null}
				{popover.kind === 'group' && manage ? <DriveGroupPick store={store} thing={thing} manage={manage} /> : null}
				{popover.kind === 'delete' && manage ? <DriveDeleteConfirm store={store} model={model} thing={thing} manage={manage} /> : null}
			</span>
		</AnchoredPopover>
	);
});

// the password (and whatever else the cipher asks) of an encrypted upload, then its download
const DrivePasswordPrompt = observer(function DrivePasswordPrompt({ store, entry, source }) {
	const paramList = useCipherParamList(source, entry.descriptor.cipher?.id ?? '');
	const [param, setParam] = useState({});
	const progress = store.progressByKey[entry.key];
	const submit = async () => {
		const result = await driveEntryDownload(store, entry, source, param);
		if (result.code === 0) store.popoverClose();
	};
	return (
		<form className="drive-prompt" onSubmit={(event) => { event.preventDefault(); if (!progress?.isPending) void submit(); }}>
			<span className="drive-prompt-title">{entry.name} is encrypted</span>
			<span className="drive-note">{entry.descriptor.cipher?.name}{entry.kind === DRIVE_KIND_FOLDER ? ': downloaded as a zip of its files' : ''}</span>
			{paramList === null ? <span className="drive-note"><LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> Loading its cipher</span> : null}
			{(paramList ?? []).map((one, index) => (
				<input
					key={one.id}
					className="drive-input"
					type={one.kind === 'password' ? 'password' : 'text'}
					autoComplete="off"
					autoFocus={index === 0}
					placeholder={one.label || one.id}
					aria-label={one.label || one.id}
					value={param[one.id] ?? ''}
					onChange={(event) => setParam({ ...param, [one.id]: event.target.value })}
				/>
			))}
			<span className="drive-prompt-row">
				<button type="submit" className="doc-button" data-primary disabled={paramList === null || progress?.isPending}>
					{progress?.isPending ? <LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> : <Download size={12} aria-hidden="true" />}Download
				</button>
				<span className="drive-message" {...(progress?.isError ? { 'data-error': true } : {})}>{progress?.text && progress.text !== 'Downloaded' ? progress.text : ''}</span>
			</span>
		</form>
	);
});

const DriveCellMenu = observer(function DriveCellMenu({ store, model, source, thing, manage, onGroupEnter }) {
	const isGroup = model.groupByKey.has(thing.key);
	const { popover } = store;
	const anchor = popover.anchor;
	const itemOf = (Icon, label, run, { isDanger = false, isDisabled = false, title = '' } = {}) => (
		<button type="button" className="drive-menu-item" role="menuitem" disabled={isDisabled} title={title} {...(isDanger ? { 'data-danger': true } : {})} onClick={run}>
			<Icon size={13} aria-hidden="true" /><span>{label}</span>
		</button>
	);
	const groupHere = manage?.groupKey ? model.groupByKey.get(manage.groupKey) : undefined;
	const writeTitle = manage && !manage.isWritable ? manage.reason : '';
	return (
		<span className="drive-menu" role="menu">
			{isGroup
				? itemOf(FolderOpen, 'Open', () => { store.popoverClose(); onGroupEnter(thing.key); })
				: itemOf(Download, thing.descriptor.cipher ? 'Download…' : 'Download', () => driveCellActivate({ store, model, source, cell: { key: thing.key, isGroup: false }, sectionId: popover.sectionId, anchor, onGroupEnter }))}
			{itemOf(Info, 'Details…', () => store.detailOpen(thing.key, popover.sectionId))}
			{manage ? (
				<>
					<span className="drive-menu-line" />
					{itemOf(Pencil, 'Rename…', () => store.popoverOpen('rename', thing.key, popover.sectionId, anchor), { isDisabled: !manage.isWritable, title: writeTitle })}
					{itemOf(FolderInput, 'Add to a group…', () => store.popoverOpen('group', thing.key, popover.sectionId, anchor), { isDisabled: !manage.isWritable || manage.groupOptionList(thing.key).length === 0, title: writeTitle || (manage.groupOptionList(thing.key).length ? '' : 'no group can take it') })}
					{groupHere ? itemOf(X, `Take out of ${groupHere.name}`, () => { store.popoverClose(); void manage.leave(groupHere.key, thing.key); }, { isDisabled: !manage.isWritable, title: writeTitle || `${thing.name} stays in the drive` }) : null}
					{itemOf(Trash2, isGroup ? 'Delete the group…' : 'Delete…', () => store.popoverOpen('delete', thing.key, popover.sectionId, anchor), { isDanger: true, isDisabled: !manage.isWritable, title: writeTitle })}
				</>
			) : null}
		</span>
	);
});

const DriveRenameForm = observer(function DriveRenameForm({ store, thing, manage }) {
	const [name, setName] = useState(thing.name);
	return (
		<form className="drive-prompt" onSubmit={(event) => { event.preventDefault(); if (name.trim() && name.trim() !== thing.name) { store.popoverClose(); void manage.rename(thing.key, name.trim()); } }}>
			<span className="drive-prompt-title">Rename</span>
			<span className="drive-prompt-row">
				<input className="drive-input" autoFocus aria-label="Name" value={name} onChange={(event) => setName(event.target.value)} onFocus={(event) => event.target.select()} />
				<button type="submit" className="doc-button" data-primary disabled={!name.trim() || name.trim() === thing.name}>Rename</button>
			</span>
		</form>
	);
});

const DriveGroupPick = observer(function DriveGroupPick({ store, thing, manage }) {
	const optionList = manage.groupOptionList(thing.key);
	return (
		<span className="drive-menu" role="menu">
			<span className="drive-prompt-title">Add {thing.name} to</span>
			{optionList.map((one) => (
				<button key={one.key} type="button" className="drive-menu-item" role="menuitem" onClick={() => { store.popoverClose(); void manage.add(one.key, thing.key); }}>
					<FolderInput size={13} aria-hidden="true" /><span>{one.name}</span>
				</button>
			))}
		</span>
	);
});

const DriveDeleteConfirm = observer(function DriveDeleteConfirm({ store, model, thing, manage }) {
	const isGroup = model.groupByKey.has(thing.key);
	return (
		<span className="drive-prompt">
			<span className="drive-prompt-title">Delete {thing.name}?</span>
			<span className="drive-note">{isGroup ? 'The group goes; what it holds stays in the drive.' : 'Out of every group, its bytes removed for good.'}</span>
			<span className="drive-prompt-row">
				<button type="button" className="doc-button" data-danger autoFocus onClick={() => { store.popoverClose(); void manage.remove(thing.key); }}>Delete</button>
				<button type="button" className="doc-button" onClick={() => store.popoverClose()}>Cancel</button>
			</span>
		</span>
	);
});

// ---------- the details of a cell: a dialog ----------

const DriveFact = ({ label, children }) => (
	<div className="drive-fact"><span className="drive-fact-label">{label}</span><span className="drive-fact-value">{children}</span></div>
);

export const DriveDetailPopup = observer(function DriveDetailPopup({ store, model, source, onGroupEnter }) {
	const entry = model.entryByKey.get(store.detailKey);
	const group = model.groupByKey.get(store.detailKey);
	const thing = entry ?? group;
	return (
		<PanelPopup panelId="assetDriveDetail" title={thing ? thing.name : ''} isOpen={Boolean(thing)} onClose={() => store.detailClose()} className="drive-popup is-detail" bodyClassName="drive-popup-body">
			{entry ? <DriveDetailEntry store={store} model={model} entry={entry} source={source} /> : null}
			{group ? <DriveDetailGroup store={store} model={model} group={group} onGroupEnter={onGroupEnter} /> : null}
		</PanelPopup>
	);
});

const DriveDetailEntry = observer(function DriveDetailEntry({ store, model, entry, source }) {
	const { descriptor } = entry;
	const look = driveEntryLookGet(entry);
	const isRaw = descriptor.kind === DRIVE_KIND_FOLDER && descriptor.mode === DRIVE_FOLDER_MODE_RAW;
	const storedList = isRaw ? descriptor.entryList.map((one) => one.stored) : [descriptor.stored];
	const partCount = storedList.reduce((sum, one) => sum + one.blobList.length, 0);
	const storedSize = storedList.reduce((sum, one) => sum + one.size, 0);
	const buttonRef = useRef(null);
	const progress = store.progressByKey[entry.key];
	return (
		<div className="drive-detail">
			<div className="drive-detail-head">
				<DriveIcon look={look} size={28} />
				<div className="drive-detail-title"><span className="drive-detail-name">{entry.name}</span><span className="drive-detail-type">{look.typeText}</span></div>
			</div>
			<div className="drive-fact-list">
				<DriveFact label="Size">{driveSizeText(descriptor.size)}{descriptor.kind === DRIVE_KIND_FOLDER && descriptor.entryCount !== null ? `, ${descriptor.entryCount} ${descriptor.entryCount === 1 ? 'entry' : 'entries'}` : ''}</DriveFact>
				{descriptor.kind === DRIVE_KIND_FOLDER ? <DriveFact label="Kept">{FOLDER_MODE_TEXT[descriptor.mode]}</DriveFact> : null}
				<DriveFact label="Stored">{driveSizeText(storedSize)}{partCount > 1 ? ` in ${partCount} parts` : ''}</DriveFact>
				<DriveFact label="Encrypted">{descriptor.cipher ? descriptor.cipher.name : 'no'}</DriveFact>
				{descriptor.timeUploaded ? <DriveFact label="Uploaded">{timeTextDisplay(descriptor.timeUploaded)}</DriveFact> : null}
				<DriveFact label="In">{entry.parentKeyList.length ? entry.parentKeyList.map((key) => model.groupByKey.get(key)?.name ?? key).join(', ') : 'no group'}</DriveFact>
			</div>
			{isRaw && descriptor.entryList.length ? (
				<ul className="drive-entry-list">
					{descriptor.entryList.slice(0, 50).map((one) => <li key={one.path}><span>{one.path}{one.isDir ? '/' : ''}</span><span className="drive-note">{one.isDir ? '' : driveSizeText(one.size)}</span></li>)}
				</ul>
			) : null}
			<div className="drive-button-row">
				<button ref={buttonRef} type="button" className="doc-button" data-primary disabled={progress?.isPending} onClick={() => driveCellActivate({ store, model, source, cell: { key: entry.key, isGroup: false }, sectionId: store.detailSectionId, anchor: buttonRef.current, onGroupEnter: () => {} })}>
					{progress?.isPending ? <LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> : <Download size={12} aria-hidden="true" />}
					{descriptor.kind === DRIVE_KIND_FOLDER ? 'Download as zip' : 'Download'}
				</button>
				<span className="drive-message" {...(progress?.isError ? { 'data-error': true } : {})}>{progress?.text ?? ''}</span>
			</div>
		</div>
	);
});

const DriveDetailGroup = observer(function DriveDetailGroup({ store, model, group, onGroupEnter }) {
	return (
		<div className="drive-detail">
			<div className="drive-detail-head">
				<DriveIcon look={driveEntryLookGet({ kind: 'group' })} size={28} />
				<div className="drive-detail-title"><span className="drive-detail-name">{group.name}</span><span className="drive-detail-type">group</span></div>
			</div>
			{group.description ? <div className="drive-detail-text">{group.description}</div> : null}
			<div className="drive-fact-list">
				<DriveFact label="Holds">{group.memberEntryList.length} uploads, {group.memberGroupList.length} groups</DriveFact>
				<DriveFact label="In">{group.parentKeyList.length ? group.parentKeyList.map((key) => model.groupByKey.get(key)?.name ?? key).join(', ') : 'the top'}</DriveFact>
			</div>
			<div className="drive-button-row">
				<button type="button" className="doc-button" data-primary onClick={() => { store.detailClose(); onGroupEnter(group.key); }}><FolderOpen size={12} aria-hidden="true" />Open</button>
			</div>
		</div>
	);
});
