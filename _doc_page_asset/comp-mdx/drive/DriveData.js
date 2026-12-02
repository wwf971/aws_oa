// The data of a drive (doc/README.md#the-model), pure: no React, no page. Every piece of a drive
// is an asset of its object, named by its key:
//
//   file     yaml   an uploaded file: what it is (name, size, type), where its bytes are kept, how
//                   they are encrypted                                 (a descriptor)
//   folder   yaml   an uploaded folder: kept as it is (a blob per file), as one zip, or encrypted
//                   into one file by a folder cipher                    (a descriptor)
//   blob     bytes  the stored bytes, or one part of them; read only when downloaded
//   group    yaml   { description, memberList: [key] }: uploads and groups, in order
//   cipher   js     the source of a cipher (cipher-host.js)
//   share    yaml   a temporary page published from groups (doc/share-contract.md)
//
// an upload belongs to any number of groups, a group to any number of groups, and nothing may
// hold itself through its members: the groups form a DAG. there is no tree and no folder of the
// drive: where an asset lies on disk says nothing.

export const DRIVE_KIND_FILE = 'file';
export const DRIVE_KIND_FOLDER = 'folder';
export const DRIVE_KIND_BLOB = 'blob';
export const DRIVE_KIND_GROUP = 'group';
export const DRIVE_KIND_CIPHER = 'cipher';
export const DRIVE_KIND_SHARE = 'share';
export const DRIVE_KIND_LIST = [DRIVE_KIND_FILE, DRIVE_KIND_FOLDER, DRIVE_KIND_BLOB, DRIVE_KIND_GROUP, DRIVE_KIND_CIPHER, DRIVE_KIND_SHARE];
export const DRIVE_ENTRY_KIND_LIST = [DRIVE_KIND_FILE, DRIVE_KIND_FOLDER];

// the folder modes of an upload
export const DRIVE_FOLDER_MODE_RAW = 'raw';
export const DRIVE_FOLDER_MODE_ZIP = 'zip';
export const DRIVE_FOLDER_MODE_CIPHER = 'cipher';

// the part a blob holds at most: an upload larger than this is kept in several
export const DRIVE_BLOB_PART_SIZE_MAX = 32 * 1024 * 1024;

// the paths of the map (DriveScenes.js): /groups is every group, /groups/{key}/{key}… one group
// reached from the top through groups holding one another
export const DRIVE_PATH_ROOT = '/groups';
// the uploads no group holds, shown as a group of their own at the top (no asset)
export const DRIVE_UNGROUPED_KEY = '~ungrouped';

const textOf = (value) => (typeof value === 'string' ? value : value === undefined || value === null ? '' : String(value));
const numberOf = (value) => (Number.isFinite(Number(value)) ? Number(value) : 0);

// ---------- descriptors ----------

function storedRead(stored) {
	const blobList = (Array.isArray(stored?.blobList) ? stored.blobList : [])
		.map((one) => (typeof one === 'string' ? { key: one, size: 0 } : { key: textOf(one?.key), size: numberOf(one?.size) }))
		.filter((one) => one.key);
	return { size: numberOf(stored?.size), blobList };
}

function cipherRefRead(cipher) {
	return cipher && typeof cipher === 'object' && cipher.id ? { id: textOf(cipher.id), name: textOf(cipher.name) || textOf(cipher.id) } : null;
}

// what the yaml of an upload says, every key read as far as it can be
export function driveDescriptorRead(kind, data) {
	const source = data && typeof data === 'object' ? data : {};
	if (kind === DRIVE_KIND_FOLDER) {
		const mode = [DRIVE_FOLDER_MODE_RAW, DRIVE_FOLDER_MODE_ZIP, DRIVE_FOLDER_MODE_CIPHER].includes(source.mode) ? source.mode : DRIVE_FOLDER_MODE_ZIP;
		return {
			kind,
			folderName: textOf(source.folderName),
			mode,
			size: numberOf(source.size),
			entryCount: source.entryCount === undefined ? null : numberOf(source.entryCount),
			timeUploaded: textOf(source.timeUploaded),
			stored: storedRead(source.stored),
			entryList: mode === DRIVE_FOLDER_MODE_RAW ? (Array.isArray(source.entryList) ? source.entryList : []).map((entry) => ({
				path: textOf(entry?.path), size: numberOf(entry?.size), contentType: textOf(entry?.contentType), isDir: entry?.isDir === true, stored: storedRead(entry?.stored),
			})).filter((entry) => entry.path) : [],
			cipher: cipherRefRead(source.cipher),
		};
	}
	return {
		kind: DRIVE_KIND_FILE,
		fileName: textOf(source.fileName),
		contentType: textOf(source.contentType),
		size: numberOf(source.size),
		timeUploaded: textOf(source.timeUploaded),
		stored: storedRead(source.stored),
		cipher: cipherRefRead(source.cipher),
	};
}

// the yaml data of a new upload, keys written only when they say something
export function driveDescriptorBuild(descriptor) {
	const stored = (one) => ({ size: one.size, blobList: one.blobList.map((blob) => ({ key: blob.key, size: blob.size })) });
	const cipher = descriptor.cipher ? { cipher: { id: descriptor.cipher.id, name: descriptor.cipher.name } } : {};
	if (descriptor.kind === DRIVE_KIND_FOLDER) {
		return {
			folderName: descriptor.folderName,
			mode: descriptor.mode,
			size: descriptor.size,
			...(descriptor.entryCount === null || descriptor.entryCount === undefined ? {} : { entryCount: descriptor.entryCount }),
			timeUploaded: descriptor.timeUploaded,
			...(descriptor.mode === DRIVE_FOLDER_MODE_RAW
				? { entryList: descriptor.entryList.map((entry) => (entry.isDir ? { path: entry.path, isDir: true } : { path: entry.path, size: entry.size, contentType: entry.contentType, stored: stored(entry.stored) })) }
				: { stored: stored(descriptor.stored) }),
			...cipher,
		};
	}
	return { fileName: descriptor.fileName, contentType: descriptor.contentType, size: descriptor.size, timeUploaded: descriptor.timeUploaded, stored: stored(descriptor.stored), ...cipher };
}

// every blob an upload names, in order
export function driveEntryBlobKeyList(entry) {
	const descriptor = entry?.descriptor;
	if (!descriptor) return [];
	if (descriptor.kind === DRIVE_KIND_FOLDER && descriptor.mode === DRIVE_FOLDER_MODE_RAW) return descriptor.entryList.flatMap((one) => one.stored.blobList.map((blob) => blob.key));
	return descriptor.stored.blobList.map((blob) => blob.key);
}

// [offset, length] of each part of bytes of a size, kept as blobs of at most partSizeMax
export function driveBlobPartListBuild(size, partSizeMax = DRIVE_BLOB_PART_SIZE_MAX) {
	const partList = [];
	for (let offset = 0; offset < size || partList.length === 0; offset += partSizeMax) partList.push([offset, Math.min(partSizeMax, size - offset)]);
	return partList;
}

export function driveGroupDataRead(data) {
	const source = data && typeof data === 'object' ? data : {};
	const seen = new Set();
	const memberList = (Array.isArray(source.memberList) ? source.memberList : []).map(textOf).filter((key) => key && !seen.has(key) && seen.add(key));
	return { description: textOf(source.description), memberList };
}

export function driveGroupDataBuild(group) {
	return { ...(group.description ? { description: group.description } : {}), memberList: [...group.memberList] };
}

export function driveShareDataRead(data) {
	const source = data && typeof data === 'object' ? data : {};
	return {
		shareId: textOf(source.shareId),
		title: textOf(source.title),
		url: textOf(source.url),
		state: textOf(source.state),
		distributionId: textOf(source.distributionId),
		groupKeyList: (Array.isArray(source.groupKeyList) ? source.groupKeyList : []).map(textOf).filter(Boolean),
		fileCount: numberOf(source.fileCount),
		size: numberOf(source.size),
		timeCreated: textOf(source.timeCreated),
		timeRevoked: textOf(source.timeRevoked),
	};
}

// ---------- the model ----------

// the drive as its assets say now
//   assetList   [{ key, kind, name, partition, status, data?, text? }]: what the object records,
//               with the data of each yaml asset and the text of each cipher, as far as read
export function driveModelBuild(assetList) {
	const entryByKey = new Map();
	const groupByKey = new Map();
	const blobByKey = new Map();
	const cipherByKey = new Map();
	const shareList = [];
	const problemList = [];
	const keyOrder = new Map();
	assetList.forEach((asset, index) => {
		keyOrder.set(asset.key, index);
		const base = { key: asset.key, name: textOf(asset.name), partition: textOf(asset.partition), status: asset.status ?? 'found' };
		if (asset.kind === DRIVE_KIND_FILE || asset.kind === DRIVE_KIND_FOLDER) {
			const descriptor = driveDescriptorRead(asset.kind, asset.data);
			entryByKey.set(asset.key, { ...base, kind: asset.kind, descriptor, name: base.name || descriptor.fileName || descriptor.folderName || asset.key, parentKeyList: [] });
		} else if (asset.kind === DRIVE_KIND_GROUP) {
			groupByKey.set(asset.key, { ...base, kind: asset.kind, name: base.name || asset.key, ...driveGroupDataRead(asset.data), memberEntryList: [], memberGroupList: [], parentKeyList: [] });
		} else if (asset.kind === DRIVE_KIND_BLOB) {
			blobByKey.set(asset.key, { ...base, kind: asset.kind, size: numberOf(asset.size) });
		} else if (asset.kind === DRIVE_KIND_CIPHER) {
			cipherByKey.set(asset.key, { ...base, kind: asset.kind, text: textOf(asset.text) });
		} else if (asset.kind === DRIVE_KIND_SHARE) {
			shareList.push({ ...base, kind: asset.kind, ...driveShareDataRead(asset.data) });
		}
	});
	// the members of each group, as far as they are uploads and groups; a member that is none of
	// them is a problem, and a membership closing a cycle (written by hand) is left out and reported
	for (const group of groupByKey.values()) {
		group.memberEffectiveList = [];
		for (const key of group.memberList) {
			if (entryByKey.has(key) || groupByKey.has(key)) group.memberEffectiveList.push(key);
			else problemList.push(`the group ${group.name} names ${key}, which is no upload or group of the drive`);
		}
	}
	const state = new Map();
	const visit = (group) => {
		state.set(group.key, 'open');
		group.memberEffectiveList = group.memberEffectiveList.filter((key) => {
			const member = groupByKey.get(key);
			if (!member) return true;
			if (state.get(key) === 'open') {
				problemList.push(`the group ${group.name} holds ${member.name}, which holds it: the membership is left out (groups form no cycle)`);
				return false;
			}
			if (!state.has(key)) visit(member);
			return true;
		});
		state.set(group.key, 'done');
	};
	for (const group of groupByKey.values()) if (!state.has(group.key)) visit(group);
	for (const group of groupByKey.values()) {
		for (const key of group.memberEffectiveList) {
			const member = entryByKey.get(key) ?? groupByKey.get(key);
			member.parentKeyList.push(group.key);
			(entryByKey.has(key) ? group.memberEntryList : group.memberGroupList).push(key);
		}
	}
	const byOrder = (a, b) => (keyOrder.get(a) ?? 0) - (keyOrder.get(b) ?? 0);
	const rootGroupKeyList = [...groupByKey.values()].filter((group) => group.parentKeyList.length === 0).map((group) => group.key).sort(byOrder);
	const ungroupedKeyList = [...entryByKey.values()].filter((entry) => entry.parentKeyList.length === 0).map((entry) => entry.key).sort(byOrder);
	return { entryByKey, groupByKey, blobByKey, cipherByKey, shareList, rootGroupKeyList, ungroupedKeyList, problemList };
}

// every group reachable from one through its members, itself included
export function driveGroupDescendantKeySet(model, groupKey) {
	const seen = new Set();
	const walk = (key) => {
		if (seen.has(key)) return;
		seen.add(key);
		for (const member of model.groupByKey.get(key)?.memberGroupList ?? []) walk(member);
	};
	walk(groupKey);
	return seen;
}

// why a key cannot become a member of a group ('' when it can): it is no upload or group, it is
// there already, or it is the group or holds it (a cycle)
export function driveGroupMemberAddProblem(model, groupKey, memberKey) {
	const group = model.groupByKey.get(groupKey);
	if (!group) return `there is no group ${groupKey}`;
	if (!model.entryByKey.has(memberKey) && !model.groupByKey.has(memberKey)) return `${memberKey} is no upload or group of the drive`;
	if (group.memberList.includes(memberKey)) return `${model.entryByKey.get(memberKey)?.name ?? model.groupByKey.get(memberKey)?.name} is in ${group.name} already`;
	if (memberKey === groupKey) return 'a group cannot hold itself';
	if (model.groupByKey.has(memberKey) && driveGroupDescendantKeySet(model, memberKey).has(groupKey)) {
		return `${model.groupByKey.get(memberKey).name} holds ${group.name} already: groups form no cycle`;
	}
	return '';
}

// a list with one of its items moved to another place
export function driveListMove(list, key, indexTo) {
	const indexFrom = list.indexOf(key);
	if (indexFrom < 0) return [...list];
	const next = list.filter((one) => one !== key);
	next.splice(Math.max(0, Math.min(next.length, indexTo)), 0, key);
	return next;
}

// what groups hold, and what they hold in turn: { groupKeyList, entryKeyList } in the order reached
export function driveClosureGet(model, groupKeyList) {
	const groupSeen = new Set();
	const entrySeen = new Set();
	const walk = (key) => {
		const group = model.groupByKey.get(key);
		if (!group || groupSeen.has(key)) return;
		groupSeen.add(key);
		for (const member of group.memberEffectiveList) {
			if (model.groupByKey.has(member)) walk(member);
			else entrySeen.add(member);
		}
	};
	for (const key of groupKeyList) {
		if (key === DRIVE_UNGROUPED_KEY) model.ungroupedKeyList.forEach((entryKey) => entrySeen.add(entryKey));
		else walk(key);
	}
	return { groupKeyList: [...groupSeen], entryKeyList: [...entrySeen] };
}

// the members of a place of the drive, as cells: the top (rootKey '') shows every group no group
// holds, then the uploads no group holds; a group shows its members in its order
export function driveCellListGet(model, groupKey) {
	if (!groupKey) return [...model.rootGroupKeyList.map((key) => ({ key, isGroup: true })), ...model.ungroupedKeyList.map((key) => ({ key, isGroup: false }))];
	if (groupKey === DRIVE_UNGROUPED_KEY) return model.ungroupedKeyList.map((key) => ({ key, isGroup: false }));
	const group = model.groupByKey.get(groupKey);
	return (group?.memberEffectiveList ?? []).map((key) => ({ key, isGroup: model.groupByKey.has(key) }));
}

// ---------- the paths of the map ----------

export function drivePathOf(keyList) {
	return [DRIVE_PATH_ROOT, ...keyList].join('/');
}

// the groups a path walks through, each a member of the one before: { keyList } or null
export function drivePathRead(model, path) {
	const text = String(path ?? '').split('@')[0].split('#')[0].replace(/\/+$/, '');
	if (text !== DRIVE_PATH_ROOT && !text.startsWith(`${DRIVE_PATH_ROOT}/`)) return null;
	const keyList = text === DRIVE_PATH_ROOT ? [] : text.slice(DRIVE_PATH_ROOT.length + 1).split('/').map(decodeURIComponent);
	for (let index = 0; index < keyList.length; index++) {
		const key = keyList[index];
		if (key === DRIVE_UNGROUPED_KEY) {
			if (index !== 0 || keyList.length !== 1) return null;
			continue;
		}
		const group = model.groupByKey.get(key);
		if (!group) return null;
		const parentKey = keyList[index - 1];
		if (index === 0 ? !model.rootGroupKeyList.includes(key) : !model.groupByKey.get(parentKey)?.memberGroupList.includes(key)) return null;
	}
	return { keyList };
}

// ---------- how an upload looks ----------

const EXT_BY_CATEGORY = {
	image: ['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'heic', 'tif', 'tiff', 'ico', 'avif'],
	video: ['mp4', 'mov', 'mkv', 'webm', 'avi', 'm4v'],
	audio: ['mp3', 'wav', 'flac', 'm4a', 'ogg', 'aac'],
	archive: ['zip', '7z', 'rar', 'tar', 'gz', 'tgz', 'bz2', 'xz'],
	sheet: ['xlsx', 'xls', 'csv', 'tsv', 'ods', 'numbers'],
	code: ['js', 'ts', 'jsx', 'tsx', 'py', 'sql', 'json', 'yaml', 'yml', 'html', 'css', 'sh', 'c', 'cpp', 'h', 'java', 'go', 'rs', 'cs', 'xml'],
	doc: ['pdf', 'doc', 'docx', 'ppt', 'pptx', 'odt', 'key', 'pages'],
	text: ['txt', 'md', 'mdx', 'log', 'rtf'],
};

export function driveFileExtOf(name) {
	const match = /\.([A-Za-z0-9]{1,8})$/.exec(String(name ?? ''));
	return match ? match[1].toLowerCase() : '';
}

// what an upload is, for its icon and its words: { category, tone, isEncrypted, typeText }
//   category  group | folder | folder-zip | folder-cipher | image | video | audio | archive | sheet
//             | code | doc | text | file
export function driveEntryLookGet(entry) {
	if (!entry) return { category: 'file', tone: 'slate', isEncrypted: false, typeText: '' };
	if (entry.kind === DRIVE_KIND_GROUP) return { category: 'group', tone: 'violet', isEncrypted: false, typeText: 'group' };
	const descriptor = entry.descriptor;
	const isEncrypted = Boolean(descriptor?.cipher);
	if (entry.kind === DRIVE_KIND_FOLDER) {
		if (descriptor.mode === DRIVE_FOLDER_MODE_CIPHER) return { category: 'folder-cipher', tone: 'red', isEncrypted: true, typeText: 'folder, encrypted into one file' };
		if (descriptor.mode === DRIVE_FOLDER_MODE_ZIP) return { category: 'folder-zip', tone: 'amber', isEncrypted, typeText: isEncrypted ? 'folder, zipped, encrypted' : 'folder, zipped' };
		return { category: 'folder', tone: 'amber', isEncrypted, typeText: isEncrypted ? 'folder, each file encrypted' : 'folder' };
	}
	const ext = driveFileExtOf(descriptor?.fileName || entry.name);
	const category = Object.keys(EXT_BY_CATEGORY).find((one) => EXT_BY_CATEGORY[one].includes(ext))
		?? (descriptor?.contentType?.startsWith('image/') ? 'image' : descriptor?.contentType?.startsWith('text/') ? 'text' : 'file');
	const tone = { image: 'teal', video: 'violet', audio: 'violet', archive: 'amber', sheet: 'green', code: 'blue', doc: 'red', text: 'blue', file: 'slate' }[category];
	return { category, tone, isEncrypted, typeText: [ext ? ext.toUpperCase() : 'file', isEncrypted ? 'encrypted' : ''].filter(Boolean).join(', ') };
}

export function driveSizeText(size) {
	const bytes = numberOf(size);
	if (bytes < 1024) return `${bytes} B`;
	const unitList = ['KB', 'MB', 'GB', 'TB'];
	let value = bytes / 1024;
	let index = 0;
	while (value >= 1024 && index < unitList.length - 1) {
		value /= 1024;
		index += 1;
	}
	return `${value >= 100 ? Math.round(value) : value.toFixed(1).replace(/\.0$/, '')} ${unitList[index]}`;
}

// ---------- a temporary page ----------

// what a temporary page of some groups holds (doc/share-contract.md#the-files-of-a-share):
//   manifest   the data of share.json (the groups reached, their uploads, the blobs, the ciphers)
//   fileList   [{ path, source: { kind: json } | { kind: blob, key } | { kind: cipher, key } }]
//   problem    '' or why it cannot be made (a cipher an upload names is not in the drive)
export function driveShareManifestBuild(model, groupKeyList, { title, timeCreated }) {
	const closure = driveClosureGet(model, groupKeyList);
	const isUngrouped = groupKeyList.includes(DRIVE_UNGROUPED_KEY);
	const groupList = closure.groupKeyList.map((key) => {
		const group = model.groupByKey.get(key);
		return { key, name: group.name, description: group.description, memberList: [...group.memberEffectiveList] };
	});
	if (isUngrouped) groupList.push({ key: DRIVE_UNGROUPED_KEY, name: 'Not in a group', description: '', memberList: [...model.ungroupedKeyList] });
	const entryList = closure.entryKeyList.map((key) => {
		const entry = model.entryByKey.get(key);
		return { key, kind: entry.kind, name: entry.name, descriptor: driveDescriptorBuild(entry.descriptor) };
	});
	const blobKeyList = [...new Set(closure.entryKeyList.flatMap((key) => driveEntryBlobKeyList(model.entryByKey.get(key))))];
	const cipherIdList = [...new Set(closure.entryKeyList.map((key) => model.entryByKey.get(key).descriptor.cipher?.id).filter(Boolean))];
	let problem = '';
	const cipherList = cipherIdList.map((id) => {
		const cipher = model.cipherByKey.get(id);
		if (!cipher && !problem) problem = `the cipher ${id} an upload is encrypted with is not in the drive`;
		return { id, name: cipher?.name || id, path: `cipher/${id}.js`, key: cipher?.key ?? '' };
	});
	const manifest = {
		version: 1,
		title,
		timeCreated,
		rootList: groupKeyList.filter((key) => key === DRIVE_UNGROUPED_KEY || model.groupByKey.has(key)),
		groupList,
		entryList,
		dataList: blobKeyList.map((key) => ({ key, path: `data/${key}`, size: model.blobByKey.get(key)?.size ?? 0 })),
		cipherList: cipherList.map(({ id, name, path }) => ({ id, name, path })),
	};
	const fileList = [
		{ path: 'share.json', source: { kind: 'json' } },
		...cipherList.filter((one) => one.key).map((one) => ({ path: one.path, source: { kind: 'cipher', key: one.key } })),
		...blobKeyList.map((key) => ({ path: `data/${key}`, source: { kind: 'blob', key } })),
	];
	return { manifest, fileList, problem, groupCount: groupList.length, entryCount: entryList.length };
}

// the model a temporary page shows, from its share.json: the same as a drive's
export function driveModelOfManifestBuild(manifest) {
	const assetList = [
		...(manifest?.groupList ?? []).filter((group) => group.key !== DRIVE_UNGROUPED_KEY).map((group) => ({ key: group.key, kind: DRIVE_KIND_GROUP, name: group.name, data: { description: group.description, memberList: group.memberList } })),
		...(manifest?.entryList ?? []).map((entry) => ({ key: entry.key, kind: entry.kind, name: entry.name, data: entry.descriptor })),
		...(manifest?.dataList ?? []).map((one) => ({ key: one.key, kind: DRIVE_KIND_BLOB, size: one.size })),
	];
	const model = driveModelBuild(assetList);
	// the top of a temporary page is what was published, in that order
	const ungrouped = (manifest?.groupList ?? []).find((group) => group.key === DRIVE_UNGROUPED_KEY);
	model.rootGroupKeyList = (manifest?.rootList ?? []).filter((key) => model.groupByKey.has(key));
	model.ungroupedKeyList = ungrouped ? ungrouped.memberList.filter((key) => model.entryByKey.has(key)) : [];
	return model;
}
