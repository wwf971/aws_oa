import { useEffect, useState } from 'react';
import { observer } from 'mobx-react-lite';
import { KeyRound, LoaderCircle } from 'lucide-react';
import { cipherLoad, cipherParamMissingGet, cipherUtilBuild } from '../cipher/cipher-host.js';
import { driveSizeText } from './DriveData.js';
import { useDriveModel } from './DriveRead.js';
import { DriveLoading } from './AssetDriveGroups.jsx';
import './Drive.css';

// The mode "cipher" of a drive (doc/README.md#ciphers): its ciphers, each the text of an item
// loaded as a module in the page, with what it takes, and a try that encrypts a text and decrypts
// it back, here, so nothing leaves the page.
export const AssetDriveCipher = observer(function AssetDriveCipher({ config = {} }) {
	if (!config.objectFrontend) return <p className="doc-error">AssetDriveCipher is a mode of a drive (ObjectFrontend).</p>;
	return <AssetDriveCipherRead service={config.objectFrontend} />;
});

const AssetDriveCipherRead = observer(function AssetDriveCipherRead({ service }) {
	const { read, model } = useDriveModel(service);
	if (!model) return <DriveLoading read={read} />;
	const cipherList = [...model.cipherByKey.values()];
	return (
		<div className="drive not-prose">
			<div className="drive-toolbar"><span className="drive-toolbar-title"><KeyRound size={14} aria-hidden="true" />Ciphers of {service.object?.name || 'the drive'}</span></div>
			{cipherList.length === 0 ? <div className="drive-grid-empty">The drive has no cipher: its uploads are kept as they are.</div> : null}
			{cipherList.map((one) => <DriveCipherCard key={one.key} item={one} />)}
		</div>
	);
});

const DriveCipherCard = observer(function DriveCipherCard({ item }) {
	const [loaded, setLoaded] = useState(null);
	const [param, setParam] = useState({});
	const [text, setText] = useState('Hello from the page.');
	const [trial, setTrial] = useState({ isPending: false, message: '', isError: false });
	useEffect(() => {
		let isLive = true;
		void cipherLoad(item.text).then((result) => { if (isLive) setLoaded(result); });
		return () => { isLive = false; };
	}, [item.text]);
	if (!loaded) return <div className="drive-cipher"><LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> Loading {item.name}</div>;
	if (loaded.code !== 0) return <div className="drive-cipher"><div className="drive-cipher-head"><span className="drive-cipher-name">{item.name || item.key}</span></div><div className="drive-message" data-error>{loaded.message}</div></div>;
	const cipher = loaded.data;
	const isKeyOff = cipher.id !== item.key;
	const tryRun = async () => {
		const missing = cipherParamMissingGet(cipher, param);
		if (missing) return setTrial({ isPending: false, message: missing, isError: true });
		setTrial({ isPending: true, message: '', isError: false });
		try {
			const bytes = new TextEncoder().encode(text);
			const input = cipher.input === 'folder' ? [{ path: 'try/text.txt', bytes }, { path: 'try/empty', isDir: true }] : bytes;
			const sealed = await cipher.encrypt(input, param, cipherUtilBuild());
			const opened = await cipher.decrypt(sealed, param, cipherUtilBuild());
			const back = cipher.input === 'folder' ? opened.find((one) => one.path === 'try/text.txt')?.bytes : opened;
			const isSame = new TextDecoder().decode(back ?? new Uint8Array(0)) === text;
			setTrial({ isPending: false, message: `${driveSizeText(bytes.length)} encrypted into ${driveSizeText(sealed.length)}, decrypted back ${isSame ? 'the same' : 'DIFFERENT'}.`, isError: !isSame });
		} catch (error) {
			setTrial({ isPending: false, message: String(error?.message ?? error), isError: true });
		}
		return undefined;
	};
	return (
		<div className="drive-cipher">
			<div className="drive-cipher-head">
				<span className="drive-cipher-name">{cipher.name}</span>
				<span className="drive-cipher-id">{cipher.id} · {cipher.input === 'folder' ? 'a folder into one file' : 'a file'} · {driveSizeText(item.text.length)} of source</span>
			</div>
			{cipher.description ? <div className="drive-note">{cipher.description}</div> : null}
			{isKeyOff ? <div className="drive-message" data-error>Its key is {item.key}, its id {cipher.id}: an upload names a cipher by its id, so the key should be the id.</div> : null}
			<form className="drive-manage-row" onSubmit={(event) => { event.preventDefault(); void tryRun(); }}>
				<input className="drive-input" aria-label="A text to try" value={text} onChange={(event) => setText(event.target.value)} />
				{(cipher.paramList ?? []).map((one) => (
					<input key={one.id} className="drive-input" aria-label={one.label || one.id} placeholder={one.label || one.id} type={one.kind === 'password' ? 'password' : 'text'} autoComplete="off" value={param[one.id] ?? ''} onChange={(event) => setParam({ ...param, [one.id]: event.target.value })} />
				))}
				<button type="submit" className="doc-button" disabled={trial.isPending}>{trial.isPending ? 'Trying…' : 'Try'}</button>
			</form>
			<div className="drive-message" {...(trial.isError ? { 'data-error': true } : {})}>{trial.message}</div>
		</div>
	);
});
