import { useEffect, useMemo, useState } from 'react';
import { observer } from 'mobx-react-lite';
import { ChevronRight, Globe, LoaderCircle } from 'lucide-react';
import { timeTextDisplay, useCompStateStore } from '@wwf971/react-doc';
import { cipherLoad } from '../cipher/cipher-host.js';
import { DRIVE_UNGROUPED_KEY, driveCellListGet, driveModelOfManifestBuild } from '../drive/DriveData.js';
import { DriveStore } from '../drive/DriveStore.js';
import { DriveCellPopover, DriveDetailPopup, driveCellActivate } from '../drive/DriveAction.jsx';
import { DriveGrid, driveCellViewGet } from '../drive/DriveGrid.jsx';
import '../drive/Drive.css';

const SECTION = '~share';

// where the files of the page are: beside the page itself (a temporary page serves index.html,
// share.json, cipher/…, data/… from one folder of the share service's bucket), or, to try the page
// out, a folder a block names (data.base)
function baseUrlGet(data) {
	if (typeof data?.base === 'string' && data.base) return new URL(data.base.endsWith('/') ? data.base : `${data.base}/`, window.location.href).href;
	return new URL('./', window.location.href).href;
}

// the bytes and the ciphers of a download, read from the files of the page
function shareSourceBuild(baseUrl) {
	const cipherByPath = new Map();
	return {
		bytesGet: async (key) => {
			try {
				const response = await fetch(new URL(`data/${encodeURIComponent(key)}`, baseUrl).href, { cache: 'no-store' });
				if (!response.ok) return { code: -1, message: `${key} is not there any more (${response.status}): the page may have been revoked` };
				return { code: 0, message: '', data: { bytes: new Uint8Array(await response.arrayBuffer()) } };
			} catch (error) {
				return { code: -9, message: `${key} was not read (${String(error?.message ?? error)})` };
			}
		},
		cipherGetBuild: (manifest) => async (id) => {
			const one = (manifest.cipherList ?? []).find((cipher) => cipher.id === id);
			if (!one) return { code: -3, message: `the page has no cipher ${id}` };
			if (!cipherByPath.has(one.path)) {
				cipherByPath.set(one.path, fetch(new URL(one.path, baseUrl).href).then(async (response) => (response.ok ? cipherLoad(await response.text()) : { code: -1, message: `the cipher ${id} was not read (${response.status})` })));
			}
			return cipherByPath.get(one.path);
		},
	};
}

// The page of a temporary page (doc/README.md#temporary-pages; doc/share-contract.md): what was
// published, as the drive shows it. A click on a group enters it; a click on an upload downloads
// it, and when it is encrypted asks at the upload for the password the reader was given and
// decrypts it here. The ⋯ of a cell (or a right click) has its details. Nobody signs in; the page
// reads only the files beside it.
//
//   data.base   where the files are, for trying the page out (default: beside the page)
export const AssetShareView = observer(function AssetShareView({ data = {}, config = {} }) {
	const store = useCompStateStore(config, 'assetShareView', () => new DriveStore());
	const baseUrl = baseUrlGet(data);
	const [load, setLoad] = useState({ status: 'loading', message: '', manifest: null });
	useEffect(() => {
		let isLive = true;
		void fetch(new URL('share.json', baseUrl).href, { cache: 'no-store' }).then(async (response) => {
			if (!response.ok) throw new Error(response.status === 403 || response.status === 404 ? 'There is nothing here: the page was revoked, or this is not a temporary page.' : `share.json was not read (${response.status})`);
			return response.json();
		}).then((manifest) => {
			if (isLive) setLoad({ status: 'ready', message: '', manifest });
		}).catch((error) => {
			if (isLive) setLoad({ status: 'error', message: String(error?.message ?? error), manifest: null });
		});
		return () => { isLive = false; };
	}, [baseUrl]);
	const model = useMemo(() => (load.manifest ? driveModelOfManifestBuild(load.manifest) : null), [load.manifest]);
	const source = useMemo(() => {
		if (!load.manifest) return null;
		const built = shareSourceBuild(baseUrl);
		return { bytesGet: built.bytesGet, cipherGet: built.cipherGetBuild(load.manifest) };
	}, [load.manifest, baseUrl]);
	if (load.status === 'loading') return <p className="doc-status drive-loading"><LoaderCircle size={12} className="doc-spin" aria-hidden="true" />Reading the page</p>;
	if (load.status === 'error') return <div className="drive not-prose"><div className="drive-grid-empty">{load.message}</div></div>;
	const keyList = store.pathGet(SECTION);
	const groupKey = keyList.at(-1) ?? '';
	const cellList = driveCellListGet(model, groupKey).map((cell) => driveCellViewGet(model, cell));
	const groupEnter = (key) => store.pathSet(SECTION, [...keyList, key]);
	const nameOf = (key) => (key === DRIVE_UNGROUPED_KEY ? 'Not in a group' : model.groupByKey.get(key)?.name ?? key);
	return (
		<div className="drive not-prose">
			<div className="drive-toolbar">
				<span className="drive-toolbar-title"><Globe size={14} aria-hidden="true" />{load.manifest.title || 'Downloads'}</span>
				<span className="drive-toolbar-gap" />
				{load.manifest.timeCreated ? <span className="drive-note">published {timeTextDisplay(load.manifest.timeCreated)}</span> : null}
			</div>
			<div className="drive-note">Everything here can be downloaded without signing in. What is locked was encrypted before it was uploaded: it is decrypted in this page with the password you were given, which never leaves it.</div>
			<div className="drive-body">
				<section className="drive-section">
					<nav className="drive-place" aria-label="Where this is">
						<button type="button" className="drive-place-segment" aria-current={keyList.length === 0 ? 'true' : undefined} onClick={() => store.pathSet(SECTION, [])}>Everything</button>
						{keyList.map((key, index) => (
							<span key={`${key}-${index}`} className="drive-place-step">
								<ChevronRight size={12} aria-hidden="true" />
								<button type="button" className="drive-place-segment" aria-current={index === keyList.length - 1 ? 'true' : undefined} onClick={() => store.pathSet(SECTION, keyList.slice(0, index + 1))}>{nameOf(key)}</button>
							</span>
						))}
					</nav>
					<div className="drive-grid-scroll">
						<DriveGrid
							cellList={cellList}
							emptyText="Nothing here."
							progressByKey={store.progressByKey}
							keyActive={store.popover.kind ? store.popover.key : ''}
							onActivate={(cell, element) => driveCellActivate({ store, model, source, cell, sectionId: SECTION, anchor: element, onGroupEnter: groupEnter })}
							onMenu={(cell, element) => store.popoverOpen('menu', cell.key, SECTION, element)}
						/>
					</div>
				</section>
			</div>
			<DriveCellPopover store={store} model={model} source={source} onGroupEnter={groupEnter} />
			<DriveDetailPopup store={store} model={model} source={source} onGroupEnter={groupEnter} />
		</div>
	);
});
