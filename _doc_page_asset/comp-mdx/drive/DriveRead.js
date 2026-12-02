import { useMemo, useRef } from 'react';
import { useObjectFrontendDrawTurn } from '@wwf971/react-doc';
import { DRIVE_KIND_BLOB, DRIVE_KIND_CIPHER, DRIVE_KIND_LIST, driveModelBuild } from './DriveData.js';

// The assets of a drive as the modes read them (doc/README.md#the-model): every asset of a drive
// kind, with the data of each yaml one (an upload, a group, a temporary page) and the text of each
// cipher. A blob is not read: its size is in the index of its item, its bytes wait for a download.
//   answers { readList, countLoading, countAll, problemList, signature }
//   signature: the text of what the model is built from, which a memo and a provider of scenes know it by
export function driveAssetListRead(service) {
	const assetList = service.assetList().filter((asset) => DRIVE_KIND_LIST.includes(asset.kind));
	const readList = [];
	const problemList = [];
	const signaturePartList = [];
	let countLoading = 0;
	for (const asset of assetList) {
		const base = { key: asset.key, kind: asset.kind, name: asset.name ?? '', partition: asset.partition ?? '', status: asset.status };
		signaturePartList.push(`${asset.key}|${asset.kind}|${asset.name ?? ''}|${asset.status}|${asset.partition ?? ''}`);
		if (asset.status !== 'found') {
			readList.push(base);
			continue;
		}
		if (asset.kind === DRIVE_KIND_BLOB) {
			const head = asset.item?.versionList?.find((version) => version.versionId === asset.item.versionIdHead);
			readList.push({ ...base, size: head?.size ?? 0 });
			signaturePartList.push(String(head?.hash ?? head?.size ?? ''));
			continue;
		}
		const result = asset.kind === DRIVE_KIND_CIPHER ? service.assetTextGet(asset.key) : service.assetDataGet(asset.key);
		if (result.status === 'loading') {
			countLoading += 1;
			continue;
		}
		if (result.status === 'error') {
			problemList.push(`${asset.name || asset.key}: ${result.message}`);
			readList.push({ ...base, status: 'error' });
			continue;
		}
		readList.push(asset.kind === DRIVE_KIND_CIPHER ? { ...base, text: result.text } : { ...base, data: result.data });
		signaturePartList.push(result.text);
	}
	return { readList, countLoading, countAll: assetList.length, problemList, signature: signaturePartList.join('\u0000') };
}

// the model of a drive, built when its data changes and given once this block's turn to draw has
// come; what was drawn stays while a write is read again
export function useDriveModel(service) {
	const read = driveAssetListRead(service);
	const isLoading = read.countLoading > 0;
	// eslint-disable-next-line react-hooks/exhaustive-deps
	const built = useMemo(() => (isLoading ? null : { model: driveModelBuild(read.readList), signature: read.signature }), [read.signature, isLoading]);
	const builtLast = useRef(null);
	if (built) builtLast.current = built;
	const isDrawTurn = useObjectFrontendDrawTurn(service, Boolean(builtLast.current));
	return { read, model: isDrawTurn ? builtLast.current?.model ?? null : null, signature: builtLast.current?.signature ?? '' };
}
