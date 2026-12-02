import { useEffect, useRef, useState } from 'react';
import { observer } from 'mobx-react-lite';
import { Dices, File as FileIcon, Folder, X } from 'lucide-react';
import { PanelPopup } from '@wwf971/react-doc';
import { cipherLoad } from '../cipher/cipher-host.js';
import { passwordGenerate, passwordOptionRead } from '../password/password-gen.js';
import { DRIVE_FOLDER_MODE_CIPHER, DRIVE_FOLDER_MODE_RAW, DRIVE_FOLDER_MODE_ZIP, DRIVE_KIND_FOLDER, driveSizeText } from './DriveData.js';
import { driveDropRead, drivePickRead } from './DriveTransfer.js';

const FOLDER_MODE_LIST = [
	{ id: DRIVE_FOLDER_MODE_ZIP, label: 'Zip it', text: 'one zip file; its names can be read in the zip' },
	{ id: DRIVE_FOLDER_MODE_RAW, label: 'Keep it as it is', text: 'every file kept on its own' },
	{ id: DRIVE_FOLDER_MODE_CIPHER, label: 'Encrypt into one file', text: 'one file that says nothing of the names and the structure' },
];
const STORAGE_PREFERENCE_LIST = [
	{ id: '', label: 'Decided by the size' },
	{ id: 'database', label: 'Database' },
	{ id: 'objectStorage', label: 'Object storage' },
];

// the ciphers of the drive, loaded: [{ key, cipher }], those that load
function useCipherList(model) {
	const [list, setList] = useState([]);
	const signature = [...model.cipherByKey.values()].map((one) => `${one.key}:${one.text.length}`).join(',');
	useEffect(() => {
		let isLive = true;
		void Promise.all([...model.cipherByKey.values()].map(async (one) => ({ key: one.key, result: await cipherLoad(one.text) }))).then((loadedList) => {
			if (isLive) setList(loadedList.filter((one) => one.result.code === 0).map((one) => ({ key: one.key, cipher: one.result.data })));
		});
		return () => { isLive = false; };
	// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [signature]);
	return list;
}

// The dialog of an upload (doc/README.md#uploading-and-downloading). What it shows follows what is
// picked: the folder modes only for a folder, the fields of the cipher chosen, the partition only
// when the drive has several. It says where the upload goes before anything is sent.
//   onRun(option)   the upload of every pending item, one after the other (DriveStore.uploadRun)
export const DriveUploadPopup = observer(function DriveUploadPopup({ store, model, service, onRun }) {
	const { upload } = store;
	const cipherList = useCipherList(model);
	const inputFileRef = useRef(null);
	const inputFolderRef = useRef(null);
	const [isDropOver, setIsDropOver] = useState(false);
	const [passwordRepeat, setPasswordRepeat] = useState('');
	const [isPasswordShown, setIsPasswordShown] = useState(false);
	useEffect(() => {
		if (!upload.isOpen) {
			setPasswordRepeat('');
			setIsPasswordShown(false);
		}
	}, [upload.isOpen]);
	const isFolderPending = upload.pendingList.some((one) => one.kind === DRIVE_KIND_FOLDER);
	const isFilePending = upload.pendingList.some((one) => one.kind !== DRIVE_KIND_FOLDER);
	const isFolderCipher = isFolderPending && upload.folderMode === DRIVE_FOLDER_MODE_CIPHER;
	// a folder encrypted into one file takes a folder cipher; anything else a file cipher, or none
	const cipherInputWanted = isFolderCipher && !isFilePending ? 'folder' : 'file';
	const cipherChoiceList = cipherList.filter((one) => one.cipher.input === cipherInputWanted);
	const cipherChosen = cipherChoiceList.find((one) => one.key === upload.cipherKey);
	const isMixedCipher = isFolderCipher && isFilePending;
	const partitionList = service.partitionList ?? [];
	const partition = partitionList.find((one) => one.id === upload.partition) ?? service.partitionDefault ?? partitionList[0];
	const writeReason = partition ? service.partitionWriteUnavailableReasonGet(partition.id) : 'the drive has no partition';
	const groupList = [...model.groupByKey.values()];
	const passwordParam = cipherChosen?.cipher.paramList?.find((one) => one.kind === 'password');
	const isRepeatWrong = Boolean(passwordParam) && (upload.param[passwordParam.id] ?? '') !== passwordRepeat;
	const problem = upload.pendingList.length === 0 ? 'Choose files or a folder.'
		: isMixedCipher ? 'Encrypting into one file is for a folder: upload the files on their own.'
			: isFolderCipher && !cipherChosen ? 'Choose the cipher the folder is encrypted with.'
				: isRepeatWrong ? 'The two passwords differ.'
					: writeReason;
	const pick = (list) => {
		const uploadList = drivePickRead(list);
		if (uploadList.length) store.uploadPendingAdd(uploadList);
	};
	const sizeOf = (one) => one.fileList.reduce((sum, file) => sum + (file.file?.size ?? file.bytes?.length ?? 0), 0);
	const passwordFill = () => {
		const password = passwordGenerate(passwordOptionRead({ length: 24 }));
		store.uploadParamSet(passwordParam.id, password);
		setPasswordRepeat(password);
		setIsPasswordShown(true);
	};
	return (
		<PanelPopup panelId="assetDriveUpload" title="Upload" isOpen={upload.isOpen} onClose={() => store.uploadClose()} className="drive-popup" bodyClassName="drive-popup-body">
			<form className="drive-form" onSubmit={(event) => { event.preventDefault(); if (!problem) void onRun({ cipherKey: cipherChosen?.key ?? '' }); }}>
				<div
					className={`drive-drop${isDropOver ? ' is-over' : ''}`}
					onDragOver={(event) => { event.preventDefault(); setIsDropOver(true); }}
					onDragLeave={() => setIsDropOver(false)}
					onDrop={(event) => {
						event.preventDefault();
						setIsDropOver(false);
						void driveDropRead(event.dataTransfer).then((uploadList) => { if (uploadList.length) store.uploadPendingAdd(uploadList); });
					}}
				>
					<span>Drop files or a folder here, or</span>
					<button type="button" className="doc-button" onClick={() => inputFileRef.current?.click()}>Choose files…</button>
					<button type="button" className="doc-button" onClick={() => inputFolderRef.current?.click()}>Choose a folder…</button>
					<input ref={inputFileRef} type="file" multiple hidden onChange={(event) => { pick(event.target.files); event.target.value = ''; }} />
					<input ref={inputFolderRef} type="file" multiple hidden webkitdirectory="" onChange={(event) => { pick(event.target.files); event.target.value = ''; }} />
				</div>
				{upload.pendingList.length ? (
					<ul className="drive-pending-list">
						{upload.pendingList.map((one, index) => (
							<li key={`${one.name}-${index}`} className="drive-pending">
								{one.kind === DRIVE_KIND_FOLDER ? <Folder size={14} aria-hidden="true" /> : <FileIcon size={14} aria-hidden="true" />}
								<span className="drive-pending-name">{one.name}</span>
								<span className="drive-pending-note">{one.kind === DRIVE_KIND_FOLDER ? `${one.fileList.length} entries, ` : ''}{driveSizeText(sizeOf(one))}</span>
								<button type="button" className="doc-button-icon" aria-label={`Leave ${one.name} out`} disabled={upload.isPending} onClick={() => store.uploadPendingRemove(index)}><X size={12} aria-hidden="true" /></button>
							</li>
						))}
					</ul>
				) : null}
				{isFolderPending ? (
					<fieldset className="drive-fieldset">
						<legend>A folder is</legend>
						{FOLDER_MODE_LIST.map((mode) => (
							<label key={mode.id} className="drive-choice">
								<input type="radio" name="drive-folder-mode" checked={upload.folderMode === mode.id} onChange={() => { store.uploadFieldSet('folderMode', mode.id); store.uploadFieldSet('cipherKey', ''); }} />
								<span className="drive-choice-label">{mode.label}</span>
								<span className="drive-choice-text">{mode.text}</span>
							</label>
						))}
					</fieldset>
				) : null}
				<label className="drive-field">
					<span className="drive-field-label">{cipherInputWanted === 'folder' ? 'Folder cipher' : 'Encryption'}</span>
					<select className="drive-input" value={cipherChosen?.key ?? ''} onChange={(event) => store.uploadFieldSet('cipherKey', event.target.value)}>
						{cipherInputWanted === 'folder' ? <option value="">Choose a folder cipher…</option> : <option value="">Not encrypted</option>}
						{cipherChoiceList.map((one) => <option key={one.key} value={one.key}>{one.cipher.name}</option>)}
					</select>
				</label>
				{cipherChosen?.cipher.description ? <div className="drive-note">{cipherChosen.cipher.description}</div> : null}
				{(cipherChosen?.cipher.paramList ?? []).map((param) => (
					<div key={param.id} className="drive-field-group">
						<label className="drive-field">
							<span className="drive-field-label">{param.label || param.id}</span>
							<span className="drive-input-row">
								<input className="drive-input" type={param.kind === 'password' && !isPasswordShown ? 'password' : 'text'} autoComplete="new-password" value={upload.param[param.id] ?? ''} onChange={(event) => store.uploadParamSet(param.id, event.target.value)} />
								{param.kind === 'password' ? <button type="button" className="doc-button" title="a strong random password, shown so it can be kept" onClick={passwordFill}><Dices size={12} aria-hidden="true" />Generate</button> : null}
							</span>
						</label>
						{param.kind === 'password' ? (
							<label className="drive-field">
								<span className="drive-field-label">Once more</span>
								<input className="drive-input" type={isPasswordShown ? 'text' : 'password'} autoComplete="new-password" value={passwordRepeat} onChange={(event) => setPasswordRepeat(event.target.value)} />
							</label>
						) : null}
					</div>
				))}
				{passwordParam ? <div className="drive-note" data-warn>Nothing keeps the password: without it the upload cannot be decrypted by anyone.</div> : null}
				<label className="drive-field">
					<span className="drive-field-label">Bytes kept in</span>
					<select className="drive-input" value={upload.storagePreference} onChange={(event) => store.uploadFieldSet('storagePreference', event.target.value)}>
						{STORAGE_PREFERENCE_LIST.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
					</select>
				</label>
				{groupList.length ? (
					<fieldset className="drive-fieldset">
						<legend>Into the groups</legend>
						<div className="drive-check-list">
							{groupList.map((group) => (
								<label key={group.key} className="drive-check">
									<input type="checkbox" checked={upload.groupKeyList.includes(group.key)} onChange={(event) => store.uploadFieldSet('groupKeyList', event.target.checked ? [...upload.groupKeyList, group.key] : upload.groupKeyList.filter((key) => key !== group.key))} />
									<span>{group.name}</span>
								</label>
							))}
						</div>
					</fieldset>
				) : null}
				{partitionList.length > 1 ? (
					<label className="drive-field">
						<span className="drive-field-label">Partition</span>
						<select className="drive-input" value={partition?.id ?? ''} onChange={(event) => store.uploadFieldSet('partition', event.target.value)}>
							{partitionList.map((one) => <option key={one.id} value={one.id}>{one.label || one.id}</option>)}
						</select>
					</label>
				) : null}
				{partition ? <div className="drive-note">Goes to the partition {partition.label || partition.id}, held by {partition.storage?.label ?? partition.storage?.pointId ?? 'the folders of the doc page'}{partition.storage?.driverPlace === 'page' ? ' (the person signed in)' : ''}.</div> : null}
				<div className="drive-message" {...(upload.message ? { 'data-error': true } : {})}>{upload.progressText || upload.message || (upload.pendingList.length ? problem : '')}</div>
				<div className="drive-button-row">
					<button type="submit" className="doc-button" data-primary disabled={Boolean(problem) || upload.isPending}>{upload.isPending ? 'Uploading…' : upload.pendingList.length > 1 ? `Upload ${upload.pendingList.length}` : 'Upload'}</button>
					<button type="button" className="doc-button" disabled={upload.isPending} onClick={() => store.uploadClose()}>Cancel</button>
				</div>
			</form>
		</PanelPopup>
	);
});
