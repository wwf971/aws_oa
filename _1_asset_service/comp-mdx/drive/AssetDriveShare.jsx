import { useEffect, useMemo } from 'react';
import { makeAutoObservable, runInAction } from 'mobx';
import { observer } from 'mobx-react-lite';
import { Check, Copy, ExternalLink, Globe, Layers, Lock, LoaderCircle, Plus, RefreshCw, Send } from 'lucide-react';
import { PanelPopup, timeTextDisplay, timeTextGet, useCompStateStore, useDocStores } from '@wwf971/react-doc';
import { DRIVE_KIND_SHARE, DRIVE_UNGROUPED_KEY, driveClosureGet, driveEntryLookGet, driveShareManifestBuild, driveSizeText } from './DriveData.js';
import { DriveGrid, DriveIcon } from './DriveGrid.jsx';
import { useDriveModel } from './DriveRead.js';
import { DriveLoading, DrivePartitionLine } from './AssetDriveGroups.jsx';
import { DRIVE_SHARE_STATE_TEXT, driveShareApiCreate, driveShareFilePut, driveShareStateIsMoving } from './DriveShareApi.js';
import './Drive.css';

// how often the shares are asked again while one of them is being deployed or revoked
const POLL_INTERVAL_MS = 15000;
const CONSUMER = { kind: 'component', id: 'asset-service.share', label: 'Temporary pages of a drive' };

// The state of a share console while it is on the page: what the service answered, the new page
// being made, the question open. Nothing of it is saved; a page published is recorded in the drive
// (an asset of kind share) and at the service.
class DriveShareStore {
	status = { code: 1, message: '', data: null };
	shareList = [];
	isLoading = false;
	message = '';
	isError = false;
	// the message is about a page being deployed: it goes once none is
	isMessageOfDeploy = false;
	timeLoaded = 0;
	draft = { groupKeyList: [], title: '', isPending: false, progressText: '', message: '' };
	// the dialog of a new temporary page
	isNewOpen = false;
	confirm = '';
	copiedId = '';
	// the share items of the drive being written now: one write of an item at a time, or the second
	// would carry the hash of before (a conflict, -2)
	itemWritingSet = new Set();

	constructor() {
		makeAutoObservable(this, { itemWritingSet: false });
	}

	// a write of one share item, skipped while another of the same item is on its way
	async itemWriteRun(key, run) {
		if (this.itemWritingSet.has(key)) return { code: 0, message: '' };
		this.itemWritingSet.add(key);
		try {
			return await run();
		} finally {
			this.itemWritingSet.delete(key);
		}
	}

	messageSet(message, isError = false, isOfDeploy = false) {
		this.message = message;
		this.isError = isError;
		this.isMessageOfDeploy = isOfDeploy;
	}

	async statusLoad(api) {
		const status = await api.statusGet();
		runInAction(() => { this.status = status; });
	}

	async listLoad(api) {
		this.isLoading = true;
		const result = await api.shareList();
		runInAction(() => {
			this.isLoading = false;
			if (result.code !== 0) this.messageSet(result.message, true);
			else {
				this.shareList = result.data?.shareList ?? [];
				this.timeLoaded = Date.now();
				if (this.isError) this.messageSet('');
				if (this.isMessageOfDeploy && !this.shareList.some((share) => share.state === 'deploying')) this.messageSet('');
			}
		});
		return result;
	}

	newOpen() {
		this.isNewOpen = true;
		this.draft = { ...this.draft, message: '' };
	}

	newClose() {
		if (!this.draft.isPending) this.isNewOpen = false;
	}

	draftSet(field, value) {
		this.draft = { ...this.draft, [field]: value, message: '' };
	}

	draftGroupToggle(key) {
		const list = this.draft.groupKeyList;
		this.draftSet('groupKeyList', list.includes(key) ? list.filter((one) => one !== key) : [...list, key]);
	}

	draftProgress(progressText) {
		this.draft = { ...this.draft, progressText };
	}

	draftEnd(result) {
		if (result.code === 0) this.isNewOpen = false;
		this.draft = result.code === 0
			? { groupKeyList: [], title: '', isPending: false, progressText: '', message: '' }
			: { ...this.draft, isPending: false, progressText: '', message: result.message };
	}

	confirmSet(confirm) {
		this.confirm = confirm;
	}

	copiedSet(id) {
		this.copiedId = id;
	}
}

// The mode "share" of a drive (doc/README.md#temporary-pages): the temporary download pages
// published from its groups: the pages, and the groups each holds; a new one made in a dialog, its
// groups chosen in the grid of the drive beside the list of what becomes public. Each is a CloudFront distribution of its own, made by the share
// service (doc/share-contract.md), which this console asks over CORS with the session of the
// drive's auth provider: metadata.share { url, authProvider } of the drive's entry. The page reads
// the bytes from the drive as for a download and sends them as they are kept, encrypted where they
// were uploaded encrypted; the share service never reaches the storage of the drive.
export const AssetDriveShare = observer(function AssetDriveShare({ config = {} }) {
	if (!config.objectFrontend) return <p className="doc-error">AssetDriveShare is a mode of a drive (ObjectFrontend).</p>;
	return <AssetDriveShareRead service={config.objectFrontend} config={config} />;
});

const AssetDriveShareRead = observer(function AssetDriveShareRead({ service, config }) {
	const store = useCompStateStore(config, 'assetDriveShare', () => new DriveShareStore());
	const { read, model } = useDriveModel(service);
	if (!model) return <DriveLoading read={read} />;
	return <AssetDriveShareBody service={service} store={store} model={model} />;
});

const AssetDriveShareBody = observer(function AssetDriveShareBody({ service, store, model }) {
	const { authStore } = useDocStores();
	const shareConfig = service.object?.metadata?.share ?? {};
	const providerRef = String(shareConfig.authProvider ?? '');
	const session = providerRef ? authStore?.sessionGet(providerRef) : undefined;
	const isSignedIn = session?.status === 'signedIn';
	const api = useMemo(() => (shareConfig.url ? driveShareApiCreate({ url: shareConfig.url, credentialGet: () => authStore.credentialGet(providerRef, { consumer: CONSUMER }) }) : null),
		// eslint-disable-next-line react-hooks/exhaustive-deps
		[shareConfig.url, providerRef]);
	useEffect(() => { if (api) void store.statusLoad(api); }, [api, store]);
	useEffect(() => { if (api && isSignedIn) void store.listLoad(api); }, [api, isSignedIn, store]);
	const isMoving = store.shareList.some((share) => driveShareStateIsMoving(share.state));
	useEffect(() => {
		if (!api || !isSignedIn || !isMoving) return undefined;
		const timer = setInterval(() => void store.listLoad(api), POLL_INTERVAL_MS);
		return () => clearInterval(timer);
	}, [api, isSignedIn, isMoving, store]);
	const partitionWrite = service.partitionDefault ?? service.partitionList?.[0];
	const writeReason = partitionWrite ? service.partitionWriteUnavailableReasonGet(partitionWrite.id) : 'the drive has no partition';
	const itemByShareId = new Map(model.shareList.map((share) => [share.shareId, share]));
	// a state the service says that the item of the drive does not say yet is written into the item
	useEffect(() => {
		if (writeReason) return;
		for (const share of store.shareList) {
			const item = itemByShareId.get(share.shareId);
			if (item && (item.state !== share.state || item.url !== share.url)) void store.itemWriteRun(item.key, () => service.assetWrite(item.key, shareItemDataBuild(share, item.groupKeyList)));
		}
	// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [store.timeLoaded, writeReason]);
	if (!api) {
		return <div className="drive not-prose"><p className="doc-note">This drive names no share service: <code>metadata.share</code> of its entry holds <code>url</code> (the http api of the share service) and <code>authProvider</code> (the auth provider whose session it trusts). The deployment page made by the script of the package names them (doc/README.md#temporary-pages).</p></div>;
	}
	const publishRun = async () => {
		const groupKeyList = store.draft.groupKeyList;
		const title = store.draft.title.trim() || titleDefaultGet(store, model);
		runInAction(() => { store.draft = { ...store.draft, isPending: true, message: '' }; });
		const result = await sharePublish({ api, service, model, groupKeyList, title, partition: partitionWrite?.id, progress: (text) => store.draftProgress(text) });
		store.draftEnd(result);
		if (result.code === 0) {
			store.messageSet(`${title} is being deployed: its link works in a few minutes.`, false, true);
			void store.listLoad(api);
		}
	};
	const revokeRun = async (share) => {
		store.confirmSet('');
		const result = await api.shareRevoke(share.shareId);
		if (result.code !== 0) return store.messageSet(result.message, true);
		const item = itemByShareId.get(share.shareId);
		if (item && !writeReason) await store.itemWriteRun(item.key, () => service.assetWrite(item.key, shareItemDataBuild(result.data.share, item.groupKeyList)));
		store.messageSet(`${share.title} was revoked: its files are gone, its distribution is being disabled.`);
		return store.listLoad(api);
	};
	const removeRun = async (share) => {
		store.confirmSet('');
		const result = await api.shareRemove(share.shareId);
		if (result.code !== 0) return store.messageSet(result.message, true);
		const item = itemByShareId.get(share.shareId);
		if (item && !writeReason) await store.itemWriteRun(item.key, () => service.assetRemove(item.key));
		store.messageSet(`${share.title} was forgotten.`);
		return store.listLoad(api);
	};
	const limit = store.status.data?.limit;
	const shareRecordedOnlyList = model.shareList.filter((item) => isSignedIn && store.timeLoaded && !store.shareList.some((share) => share.shareId === item.shareId));
	return (
		<div className="drive not-prose">
			<div className="drive-toolbar">
				<span className="drive-toolbar-title"><Globe size={14} aria-hidden="true" />Temporary pages of {service.object?.name || 'the drive'}</span>
				{(service.partitionList ?? []).filter((one) => one.storage?.driverPlace === 'page').map((partition) => <DrivePartitionLine key={partition.id} service={service} partition={partition} />)}
				<span className="drive-toolbar-gap" />
				<span className="drive-partition">
					<span className="drive-partition-label">Share service</span>
					<span className="doc-badge-outline" {...(store.status.code === 0 ? { 'data-primary': true } : {})} title={store.status.message}>{store.status.code === 0 ? 'answers' : store.status.code === 1 ? 'asking' : 'out of reach'}</span>
					{isSignedIn ? <button type="button" className="doc-button-icon" aria-label="Ask the share service again" disabled={store.isLoading} onClick={() => void store.listLoad(api)}><RefreshCw size={12} className={store.isLoading ? 'doc-spin' : ''} aria-hidden="true" /></button> : null}
				</span>
				{isSignedIn ? (
					<button type="button" className="doc-button" data-primary onClick={() => store.newOpen()}><Plus size={12} aria-hidden="true" />New temporary page…</button>
				) : <button type="button" className="doc-button" data-primary onClick={() => void authStore.signInOpen(providerRef, { reason: 'The temporary pages are published as the account signed in.' })}>Sign in</button>}
			</div>
			<div className="drive-share-list">
				{!isSignedIn ? <div className="drive-grid-empty">Sign in to see your temporary pages and publish one.</div> : null}
				{isSignedIn && store.shareList.length === 0 && shareRecordedOnlyList.length === 0 && !store.isLoading ? (
					<div className="drive-grid-empty">
						<span>No temporary page yet. A temporary page puts groups of the drive at a link anyone can open, without signing in, until you revoke it.</span>
						<button type="button" className="doc-button" onClick={() => store.newOpen()}><Plus size={12} aria-hidden="true" />New temporary page…</button>
					</div>
				) : null}
				{store.shareList.map((share) => <DriveShareRow key={share.shareId} share={share} item={itemByShareId.get(share.shareId)} model={model} store={store} onRevoke={revokeRun} onRemove={removeRun} />)}
				{shareRecordedOnlyList.map((item) => (
					<div key={item.key} className="drive-share">
						<div className="drive-share-head"><span className="drive-share-title">{item.title || item.name}</span><span className="doc-badge-outline">not at the service</span></div>
						<DriveShareGroupLine model={model} groupKeyList={item.groupKeyList} />
						<div className="drive-share-meta">Recorded in the drive, unknown to the share service for this account (removed there, or published by another account).</div>
					</div>
				))}
			</div>
			<div className="drive-message" {...(store.isError ? { 'data-error': true } : {})}>{store.message}</div>
			<DriveShareNewPopup store={store} model={model} limit={limit} titleDefault={titleDefaultGet(store, model)} problemOutside={!isSignedIn ? 'Sign in to publish.' : writeReason} onPublish={publishRun} />
		</div>
	);
});

const DriveShareRow = observer(function DriveShareRow({ share, item, model, store, onRevoke, onRemove }) {
	const isLive = share.state === 'ready' || share.state === 'deploying';
	const copy = async () => {
		try {
			await navigator.clipboard.writeText(share.url);
			store.copiedSet(share.shareId);
			setTimeout(() => store.copiedSet(''), 1500);
		} catch {
			store.messageSet('the link could not be copied: select it instead', true);
		}
	};
	return (
		<div className="drive-share">
			<div className="drive-share-head">
				<span className="drive-share-title">{share.title}</span>
				<span className="doc-badge-outline" {...(share.state === 'ready' ? { 'data-primary': true } : {})}>{DRIVE_SHARE_STATE_TEXT[share.state] ?? share.state}</span>
				{driveShareStateIsMoving(share.state) ? <LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> : null}
				<span className="drive-toolbar-gap" />
				{share.state === 'revoking' ? null : share.state !== 'revoked' ? (store.confirm === `revoke:${share.shareId}` ? (
					<>
						<button type="button" className="doc-button" data-danger onClick={() => void onRevoke(share)}>Revoke the page</button>
						<button type="button" className="doc-button" onClick={() => store.confirmSet('')}>Cancel</button>
					</>
				) : <button type="button" className="doc-button" onClick={() => store.confirmSet(`revoke:${share.shareId}`)}>Revoke…</button>) : (
					<button type="button" className="doc-button" title="forget it here and at the service" onClick={() => void onRemove(share)}>Remove</button>
				)}
			</div>
			{share.url && isLive ? (
				<div className="drive-share-url">
					<a href={share.url} target="_blank" rel="noreferrer noopener">{share.url}</a>
					<button type="button" className="doc-button-icon" aria-label="Copy the link" onClick={() => void copy()}>{store.copiedId === share.shareId ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}</button>
					<a className="doc-button-icon" href={share.url} target="_blank" rel="noreferrer noopener" aria-label="Open the page"><ExternalLink size={12} aria-hidden="true" /></a>
				</div>
			) : null}
			<DriveShareGroupLine model={model} groupKeyList={item?.groupKeyList} />
			<div className="drive-share-meta">
				{[`${share.fileCount} files sent, ${driveSizeText(share.size)} (the downloads, the page's list and its ciphers)`, share.timeCreated ? `made ${timeTextDisplay(share.timeCreated)}` : '', share.timeRevoked ? `revoked ${timeTextDisplay(share.timeRevoked)}` : '', share.state === 'deploying' ? 'CloudFront takes a few minutes' : '', share.message || '', item ? '' : 'not recorded in this drive'].filter(Boolean).join(' · ')}
			</div>
		</div>
	);
});

// ---------- a new temporary page: a dialog ----------

// every group once, after the group holding it (from the top down), then the uploads of no group
function shareGroupChoiceListGet(model) {
	const seen = new Set();
	const list = [];
	const walk = (key) => {
		if (seen.has(key) || !model.groupByKey.has(key)) return;
		seen.add(key);
		list.push(key);
		for (const member of model.groupByKey.get(key).memberEffectiveList) if (model.groupByKey.has(member)) walk(member);
	};
	model.rootGroupKeyList.forEach(walk);
	[...model.groupByKey.keys()].forEach(walk);
	if (model.ungroupedKeyList.length) list.push(DRIVE_UNGROUPED_KEY);
	return list;
}

function shareEntrySummaryGet(model, entryKeyList) {
	let size = 0;
	let encryptedCount = 0;
	for (const key of entryKeyList) {
		const entry = model.entryByKey.get(key);
		if (!entry) continue;
		size += entry.descriptor.size ?? 0;
		if (entry.descriptor.cipher) encryptedCount++;
	}
	return { count: entryKeyList.length, size, encryptedCount };
}

const groupNameOf = (model, key) => (key === DRIVE_UNGROUPED_KEY ? 'Not in a group' : model.groupByKey.get(key)?.name ?? key);
const countText = (count, one, many) => `${count} ${count === 1 ? one : many}`;

// The dialog of a new temporary page: the groups of the drive as the grid shows them, a click
// choosing one (a group inside a chosen one is marked included), the files that become public
// listed under them, then the title.
const DriveShareNewPopup = observer(function DriveShareNewPopup({ store, model, limit, titleDefault, problemOutside, onPublish }) {
	const { draft } = store;
	const chosenList = draft.groupKeyList;
	const closure = driveClosureGet(model, chosenList);
	const closureGroupSet = new Set(closure.groupKeyList);
	const summary = shareEntrySummaryGet(model, closure.entryKeyList);
	const markByKey = {};
	const cellList = shareGroupChoiceListGet(model).map((key) => {
		const isChosen = chosenList.includes(key);
		const isIncluded = !isChosen && closureGroupSet.has(key);
		if (isChosen) markByKey[key] = 'chosen';
		else if (isIncluded) markByKey[key] = 'included';
		const own = shareEntrySummaryGet(model, driveClosureGet(model, [key]).entryKeyList);
		const holderKey = isIncluded ? chosenList.find((one) => driveClosureGet(model, [one]).groupKeyList.includes(key)) : '';
		return {
			key,
			isGroup: true,
			name: groupNameOf(model, key),
			look: { ...driveEntryLookGet({ kind: 'group' }), ...(key === DRIVE_UNGROUPED_KEY ? { tone: 'slate' } : {}) },
			note: isIncluded ? `with ${groupNameOf(model, holderKey)}` : `${countText(own.count, 'file', 'files')} · ${driveSizeText(own.size)}`,
			isMissing: false,
			actionText: isChosen ? 'on the page, click to leave it out' : 'click to put it on the page',
		};
	});
	const isOverLimit = Boolean(limit?.shareSizeMax) && summary.size > limit.shareSizeMax;
	const problem = problemOutside || (chosenList.length === 0 ? 'Choose at least one group.' : summary.count === 0 ? 'The groups chosen hold no file.' : isOverLimit ? `More than a page may hold (${driveSizeText(limit.shareSizeMax)}).` : '');
	const summaryText = summary.count ? `${countText(summary.count, 'file', 'files')}, ${driveSizeText(summary.size)}${summary.encryptedCount ? `, ${summary.encryptedCount} encrypted` : ''}` : '';
	return (
		<PanelPopup panelId="assetDriveShareNew" title="New temporary page" isOpen={store.isNewOpen} onClose={() => store.newClose()} className="drive-popup is-wide" bodyClassName="drive-popup-body">
			<form className="drive-form drive-share-form" onSubmit={(event) => { event.preventDefault(); if (!problem && !draft.isPending) void onPublish(); }}>
				<div className="drive-note">The page gets a link of its own. Anyone with the link can open it and download what it holds, without signing in, until you revoke it. What was uploaded encrypted stays encrypted: a reader needs its password.</div>
				<div className="drive-field">
					<span className="drive-field-title">1. The groups on the page</span>
					<span className="drive-field-label">Click a group to put it on the page, click again to leave it out. A group brings the groups inside it.</span>
					<div className="drive-share-pick">
						<DriveGrid cellList={cellList} cellSize={96} markByKey={markByKey} emptyText="The drive has no group yet: make one on the page of the drive." onActivate={(cell) => { if (!draft.isPending) store.draftGroupToggle(cell.key); }} />
					</div>
				</div>
				<div className="drive-field">
					<span className="drive-field-title">2. What becomes public{summaryText ? <span className="drive-field-label">{summaryText}{limit?.shareSizeMax ? ` (a page holds at most ${driveSizeText(limit.shareSizeMax)})` : ''}</span> : null}</span>
					{summary.count === 0 ? <div className="drive-share-public-empty">{chosenList.length ? 'The groups chosen hold no file.' : 'Nothing yet: choose a group above.'}</div> : (
						<ul className="drive-share-public">
							{closure.entryKeyList.map((key) => {
								const entry = model.entryByKey.get(key);
								if (!entry) return null;
								return (
									<li key={key}>
										<DriveIcon look={driveEntryLookGet(entry)} size={14} />
										<span className="drive-share-public-name">{entry.name}</span>
										{entry.descriptor.cipher ? <span className="drive-share-public-lock" title={`encrypted: ${entry.descriptor.cipher.name}`}><Lock size={11} aria-hidden="true" />needs its password</span> : null}
										<span className="drive-share-public-size">{driveSizeText(entry.descriptor.size)}</span>
									</li>
								);
							})}
						</ul>
					)}
				</div>
				<label className="drive-field">
					<span className="drive-field-title">3. Its title, at the top of the page</span>
					<input className="drive-input" placeholder={titleDefault} value={draft.title} disabled={draft.isPending} onChange={(event) => store.draftSet('title', event.target.value)} />
				</label>
				<div className="drive-button-row">
					<button type="submit" className="doc-button" data-primary disabled={Boolean(problem) || draft.isPending} title={problem}>
						{draft.isPending ? <LoaderCircle size={12} className="doc-spin" aria-hidden="true" /> : <Send size={12} aria-hidden="true" />}Publish
					</button>
					<button type="button" className="doc-button" disabled={draft.isPending} onClick={() => store.newClose()}>Cancel</button>
					<span className="drive-message" {...(draft.message || (problem && chosenList.length) ? { 'data-error': true } : {})}>{draft.progressText || draft.message || (chosenList.length ? problem : '')}</span>
				</div>
			</form>
		</PanelPopup>
	);
});

// the groups a page shows, as small group marks
function DriveShareGroupLine({ model, groupKeyList = [] }) {
	if (!groupKeyList?.length) return null;
	return (
		<div className="drive-share-group-list" aria-label="The groups on the page">
			{groupKeyList.map((key) => (
				<span key={key} className="drive-share-group" {...(model.groupByKey.has(key) || key === DRIVE_UNGROUPED_KEY ? {} : { 'data-missing': true })}>
					<Layers size={12} aria-hidden="true" />{groupNameOf(model, key)}
				</span>
			))}
		</div>
	);
}

function titleDefaultGet(store, model) {
	const titleSet = new Set([...store.shareList.map((share) => share.title), ...model.shareList.map((share) => share.title)]);
	for (let index = store.shareList.length + 1; ; index++) if (!titleSet.has(`Temporary page ${index}`)) return `Temporary page ${index}`;
}

function shareItemDataBuild(share, groupKeyList) {
	return {
		shareId: share.shareId, title: share.title, url: share.url ?? '', state: share.state, distributionId: share.distributionId ?? '',
		groupKeyList, fileCount: share.fileCount ?? 0, size: share.size ?? 0, timeCreated: share.timeCreated ?? '', ...(share.timeRevoked ? { timeRevoked: share.timeRevoked } : {}),
	};
}

// one temporary page published: its files announced, sent straight to the bucket of the share
// service by signed urls, the page published, and recorded in the drive
async function sharePublish({ api, service, model, groupKeyList, title, partition, progress }) {
	const { manifest, fileList, problem } = driveShareManifestBuild(model, groupKeyList, { title, timeCreated: timeTextGet() });
	if (problem) return { code: -1, message: problem };
	const manifestBytes = new TextEncoder().encode(JSON.stringify(manifest, null, 1));
	const sizeOf = (one) => (one.source.kind === 'json' ? manifestBytes.length : one.source.kind === 'cipher' ? new TextEncoder().encode(model.cipherByKey.get(one.source.key).text).length : model.blobByKey.get(one.source.key)?.size ?? 0);
	progress('Announcing the files');
	const created = await api.shareCreate({ title, fileList: fileList.map((one) => ({ path: one.path, size: sizeOf(one) })) });
	if (created.code !== 0) return created;
	const { share, uploadList } = created.data;
	const uploadByPath = new Map(uploadList.map((one) => [one.path, one]));
	for (const [index, one] of fileList.entries()) {
		progress(`Sending ${index + 1} of ${fileList.length}: ${one.path}`);
		let bytes;
		if (one.source.kind === 'json') bytes = manifestBytes;
		else if (one.source.kind === 'cipher') bytes = new TextEncoder().encode(model.cipherByKey.get(one.source.key).text);
		else {
			const read = await service.assetBytesGet(one.source.key);
			if (read.code !== 0) return read;
			bytes = read.data.bytes;
		}
		const sent = await driveShareFilePut(uploadByPath.get(one.path), bytes);
		if (sent.code !== 0) return sent;
	}
	progress('Publishing');
	const published = await api.sharePublish(share.shareId);
	if (published.code !== 0) return published;
	progress('Recording it in the drive');
	const recorded = await service.assetCreate({ kind: DRIVE_KIND_SHARE, name: title, data: shareItemDataBuild(published.data.share, groupKeyList), partition });
	if (recorded.code !== 0) return { code: recorded.code, message: `published at ${published.data.share.url}, but not recorded in the drive: ${recorded.message}` };
	return { code: 0, message: '', data: published.data };
}
