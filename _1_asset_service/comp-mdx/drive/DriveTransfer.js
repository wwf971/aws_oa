import { cipherLoad, cipherParamMissingGet, cipherUtilBuild } from '../cipher/cipher-host.js';
import { zipBuild } from '../cipher/zip-write.js';
import {
	DRIVE_BLOB_PART_SIZE_MAX, DRIVE_FOLDER_MODE_CIPHER, DRIVE_FOLDER_MODE_RAW, DRIVE_FOLDER_MODE_ZIP, DRIVE_KIND_BLOB, DRIVE_KIND_FILE, DRIVE_KIND_FOLDER,
	DRIVE_KIND_GROUP, driveBlobPartListBuild, driveDescriptorBuild, driveFileExtOf, driveGroupDataBuild, driveGroupDataRead, driveGroupMemberAddProblem,
} from './DriveData.js';

// How bytes come in and go out of a drive (doc/README.md#uploading-and-downloading). Both run in
// the page: what is encrypted is encrypted here, before anything leaves, and decrypted here, after
// everything arrived; the storage, the share service and whoever reads them see only what was
// stored. Every write goes through the api of the mode (service): the same for a partition in the
// folders of the doc page and one a storage point holds.
//
// a source is where the bytes and the ciphers of a download come from:
//   { bytesGet(blobKey) -> Promise<{ code, message, data: { bytes } }>, cipherGet(id) -> Promise<{ code, message, data: cipher }> }
// the drive's own (driveSourceOfServiceBuild), or the files of a temporary page (AssetShareView)

const fail = (code, message) => ({ code, message });
const MIME_ZIP = 'application/zip';
const MIME_SEALED = 'application/octet-stream';

export function driveSourceOfServiceBuild(service, model) {
	return {
		bytesGet: (key) => service.assetBytesGet(key),
		cipherGet: async (id) => {
			const cipher = model.cipherByKey.get(id);
			return cipher ? cipherLoad(cipher.text) : fail(-3, `the drive has no cipher ${id}`);
		},
	};
}

function bytesConcat(partList) {
	if (partList.length === 1) return partList[0];
	const out = new Uint8Array(partList.reduce((sum, part) => sum + part.length, 0));
	let offset = 0;
	for (const part of partList) {
		out.set(part, offset);
		offset += part.length;
	}
	return out;
}

// ---------- downloading ----------

async function storedRead(stored, source, progress, label) {
	const partList = [];
	for (const [index, blob] of stored.blobList.entries()) {
		progress?.(`Reading ${label}${stored.blobList.length > 1 ? ` (part ${index + 1} of ${stored.blobList.length})` : ''}`);
		const result = await source.bytesGet(blob.key);
		if (result.code !== 0) return result;
		partList.push(result.data.bytes);
	}
	return { code: 0, message: '', data: partList.length ? bytesConcat(partList) : new Uint8Array(0) };
}

async function cipherReady(source, cipherRef, param) {
	const loaded = await source.cipherGet(cipherRef.id);
	if (loaded.code !== 0) return loaded;
	const missing = cipherParamMissingGet(loaded.data, param);
	return missing ? fail(-1, `${missing} to decrypt with ${loaded.data.name}`) : loaded;
}

// an upload as the reader gets it: the file as it was uploaded, or a folder as one zip
//   answers { code, message, data: { fileName, bytes, contentType } }
export async function driveEntryOpen(entry, source, param = {}, progress) {
	const descriptor = entry.descriptor;
	let cipher;
	if (descriptor.cipher) {
		const ready = await cipherReady(source, descriptor.cipher, param);
		if (ready.code !== 0) return ready;
		cipher = ready.data;
	}
	const util = cipherUtilBuild();
	const decrypt = async (bytes) => {
		progress?.(`Decrypting with ${cipher.name}`);
		return cipher.decrypt(bytes, param, util);
	};
	try {
		if (entry.kind === DRIVE_KIND_FILE) {
			const stored = await storedRead(descriptor.stored, source, progress, entry.name);
			if (stored.code !== 0) return stored;
			const bytes = cipher ? await decrypt(stored.data) : stored.data;
			return { code: 0, message: '', data: { fileName: descriptor.fileName || entry.name, bytes, contentType: descriptor.contentType || MIME_SEALED } };
		}
		const zipName = `${descriptor.folderName || entry.name}.zip`;
		if (descriptor.mode === DRIVE_FOLDER_MODE_RAW) {
			const fileList = [];
			for (const [index, one] of descriptor.entryList.entries()) {
				if (one.isDir) {
					fileList.push({ path: one.path, isDir: true });
					continue;
				}
				const stored = await storedRead(one.stored, source, (text) => progress?.(`${text} (${index + 1} of ${descriptor.entryList.length})`), one.path);
				if (stored.code !== 0) return stored;
				fileList.push({ path: one.path, bytes: cipher ? await decrypt(stored.data) : stored.data });
			}
			progress?.('Making the zip');
			return { code: 0, message: '', data: { fileName: zipName, bytes: await zipBuild(fileList), contentType: MIME_ZIP } };
		}
		const stored = await storedRead(descriptor.stored, source, progress, entry.name);
		if (stored.code !== 0) return stored;
		if (descriptor.mode === DRIVE_FOLDER_MODE_ZIP) return { code: 0, message: '', data: { fileName: zipName, bytes: cipher ? await decrypt(stored.data) : stored.data, contentType: MIME_ZIP } };
		// a folder encrypted into one file: the folder cipher gives the files back
		if (!cipher || cipher.input !== 'folder') return fail(-1, 'an encrypted folder names no folder cipher');
		const fileList = await decrypt(stored.data);
		progress?.('Making the zip');
		return { code: 0, message: '', data: { fileName: zipName, bytes: await zipBuild(fileList), contentType: MIME_ZIP } };
	} catch (error) {
		return fail(-1, String(error?.message ?? error));
	}
}

// the bytes handed to the browser as a file to save
export function driveBytesSave(fileName, bytes, contentType) {
	const url = URL.createObjectURL(new Blob([bytes], { type: contentType || MIME_SEALED }));
	const anchor = document.createElement('a');
	anchor.href = url;
	anchor.download = fileName;
	anchor.rel = 'noopener';
	document.body.appendChild(anchor);
	anchor.click();
	anchor.remove();
	setTimeout(() => URL.revokeObjectURL(url), 60000);
}

// ---------- uploading ----------

// what a person picked or dropped: the files of an <input type=file> (webkitRelativePath for a
// folder), or the entries of a drop. answers [{ kind: file | folder, name, fileList: [{ path, file?, isDir? }] }]:
// one per file, one per folder
export function drivePickRead(fileListPicked) {
	const files = [...(fileListPicked ?? [])];
	const folderByName = new Map();
	const uploadList = [];
	for (const file of files) {
		const relative = String(file.webkitRelativePath || '');
		if (!relative.includes('/')) {
			uploadList.push({ kind: DRIVE_KIND_FILE, name: file.name, fileList: [{ path: file.name, file }] });
			continue;
		}
		const [folderName, ...rest] = relative.split('/');
		if (!folderByName.has(folderName)) {
			const upload = { kind: DRIVE_KIND_FOLDER, name: folderName, fileList: [] };
			folderByName.set(folderName, upload);
			uploadList.push(upload);
		}
		folderByName.get(folderName).fileList.push({ path: rest.join('/'), file });
	}
	return uploadList;
}

export async function driveDropRead(dataTransfer) {
	const entryList = [...(dataTransfer?.items ?? [])].map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
	if (entryList.length === 0) return drivePickRead(dataTransfer?.files);
	const fileOf = (entry) => new Promise((resolve, reject) => entry.file(resolve, reject));
	const childListOf = (entry) => new Promise((resolve, reject) => {
		const reader = entry.createReader();
		const all = [];
		const next = () => reader.readEntries((batch) => {
			if (batch.length === 0) resolve(all);
			else {
				all.push(...batch);
				next();
			}
		}, reject);
		next();
	});
	const uploadList = [];
	for (const entry of entryList) {
		if (entry.isFile) {
			const file = await fileOf(entry);
			uploadList.push({ kind: DRIVE_KIND_FILE, name: file.name, fileList: [{ path: file.name, file }] });
			continue;
		}
		const fileList = [];
		const walk = async (dir, prefix) => {
			const childList = await childListOf(dir);
			if (childList.length === 0 && prefix) fileList.push({ path: prefix.replace(/\/$/, ''), isDir: true });
			for (const child of childList) {
				if (child.isFile) fileList.push({ path: `${prefix}${child.name}`, file: await fileOf(child) });
				else await walk(child, `${prefix}${child.name}/`);
			}
		};
		await walk(entry, '');
		uploadList.push({ kind: DRIVE_KIND_FOLDER, name: entry.name, fileList });
	}
	return uploadList;
}

// one upload into the drive:
//   upload    { kind: file | folder, name, fileList: [{ path, file | bytes, isDir?, contentType? }] }
//   option    { folderMode: raw | zip | cipher, cipherKey, cipherParam, storagePreference, partition, groupKeyList, timeUploaded, partSizeMax? }
//   answers   { code, message, data: { key } }, the key of the upload made
// what is written, in order: the blobs, then the upload naming them, then the groups naming it. a
// failure part way removes the blobs already made, so nothing half made is left that no upload names
export async function driveUploadRun(service, model, upload, option, progress) {
	const { folderMode = DRIVE_FOLDER_MODE_ZIP, cipherKey = '', cipherParam = {}, storagePreference = '', partition, groupKeyList = [], timeUploaded = '' } = option;
	const partSizeMax = option.partSizeMax ?? DRIVE_BLOB_PART_SIZE_MAX;
	const isFolder = upload.kind === DRIVE_KIND_FOLDER;
	let cipher;
	if (cipherKey) {
		const source = model.cipherByKey.get(cipherKey);
		if (!source) return fail(-3, `the drive has no cipher ${cipherKey}`);
		const loaded = await cipherLoad(source.text);
		if (loaded.code !== 0) return loaded;
		cipher = loaded.data;
		const isFolderCipherWanted = isFolder && folderMode === DRIVE_FOLDER_MODE_CIPHER;
		if (isFolderCipherWanted !== (cipher.input === 'folder')) return fail(-1, isFolderCipherWanted ? `${cipher.name} encrypts files, not a folder into one file` : `${cipher.name} encrypts a folder into one file`);
		const missing = cipherParamMissingGet(cipher, cipherParam);
		if (missing) return fail(-1, `${missing} to encrypt with ${cipher.name}`);
	} else if (isFolder && folderMode === DRIVE_FOLDER_MODE_CIPHER) return fail(-1, 'choose a folder cipher to encrypt the folder into one file');
	for (const groupKey of groupKeyList) {
		if (!model.groupByKey.has(groupKey)) return fail(-3, `the drive has no group ${groupKey}`);
	}
	const util = cipherUtilBuild();
	const cipherRef = cipher ? { id: cipher.id, name: cipher.name } : null;
	const blobMadeList = [];
	const cleanUp = async (result) => {
		for (const key of blobMadeList) await service.assetRemove(key);
		return result;
	};
	// stored bytes kept as blobs of at most partSizeMax: [{ key, size }]
	const storedWrite = async (bytes, label, { contentType, fileExt }) => {
		const blobList = [];
		const partList = driveBlobPartListBuild(bytes.length, partSizeMax);
		for (const [index, [offset, length]] of partList.entries()) {
			progress?.(`Sending ${label}${partList.length > 1 ? ` (part ${index + 1} of ${partList.length})` : ''}`);
			const result = await service.assetCreate({
				kind: DRIVE_KIND_BLOB, bytes: bytes.subarray(offset, offset + length), contentType, fileExt, partition,
				...(storagePreference ? { storagePreference } : {}),
			});
			if (result.code !== 0) return result;
			blobMadeList.push(result.data.key);
			blobList.push({ key: result.data.key, size: length });
		}
		return { code: 0, message: '', data: { size: bytes.length, blobList } };
	};
	const typeOf = (one) => (cipher ? { contentType: MIME_SEALED, fileExt: 'bin' } : { contentType: one.contentType || 'application/octet-stream', fileExt: driveFileExtOf(one.path) || 'bin' });
	try {
		progress?.('Reading');
		const fileList = [];
		for (const one of upload.fileList) {
			if (one.isDir) fileList.push({ path: one.path, isDir: true, bytes: new Uint8Array(0) });
			else fileList.push({ path: one.path, bytes: one.bytes ?? new Uint8Array(await one.file.arrayBuffer()), contentType: one.contentType ?? one.file?.type ?? '' });
		}
		const size = fileList.reduce((sum, one) => sum + one.bytes.length, 0);
		const encrypt = async (input, label) => {
			progress?.(`Encrypting ${label} with ${cipher.name}`);
			return cipher.encrypt(input, cipherParam, util);
		};
		let descriptor;
		if (!isFolder) {
			const one = fileList[0];
			const stored = await storedWrite(cipher ? await encrypt(one.bytes, one.path) : one.bytes, upload.name, typeOf(one));
			if (stored.code !== 0) return cleanUp(stored);
			descriptor = { kind: DRIVE_KIND_FILE, fileName: upload.name, contentType: one.contentType || 'application/octet-stream', size: one.bytes.length, timeUploaded, stored: stored.data, cipher: cipherRef };
		} else if (folderMode === DRIVE_FOLDER_MODE_RAW) {
			const entryList = [];
			for (const [index, one] of fileList.entries()) {
				if (one.isDir) {
					entryList.push({ path: one.path, isDir: true });
					continue;
				}
				const label = `${one.path} (${index + 1} of ${fileList.length})`;
				const stored = await storedWrite(cipher ? await encrypt(one.bytes, label) : one.bytes, label, typeOf(one));
				if (stored.code !== 0) return cleanUp(stored);
				entryList.push({ path: one.path, size: one.bytes.length, contentType: one.contentType, stored: stored.data });
			}
			descriptor = { kind: DRIVE_KIND_FOLDER, folderName: upload.name, mode: DRIVE_FOLDER_MODE_RAW, size, entryCount: fileList.length, timeUploaded, entryList, cipher: cipherRef };
		} else {
			let bytes;
			if (folderMode === DRIVE_FOLDER_MODE_CIPHER) bytes = await encrypt(fileList, upload.name);
			else {
				progress?.('Making the zip');
				const zip = await zipBuild(fileList);
				bytes = cipher ? await encrypt(zip, `${upload.name}.zip`) : zip;
			}
			const stored = await storedWrite(bytes, upload.name, cipher ? typeOf({}) : { contentType: MIME_ZIP, fileExt: 'zip' });
			if (stored.code !== 0) return cleanUp(stored);
			descriptor = {
				kind: DRIVE_KIND_FOLDER, folderName: upload.name, mode: folderMode, size, timeUploaded, stored: stored.data, cipher: cipherRef,
				// an encrypted folder keeps its count inside: one file says nothing of what it holds
				entryCount: folderMode === DRIVE_FOLDER_MODE_CIPHER ? null : fileList.length,
			};
		}
		progress?.('Writing the upload');
		const made = await service.assetCreate({ kind: descriptor.kind, name: upload.name, data: driveDescriptorBuild(descriptor), partition });
		if (made.code !== 0) return cleanUp(made);
		blobMadeList.length = 0;
		for (const groupKey of groupKeyList) {
			const group = driveGroupNowGet(service, model, groupKey);
			const written = await service.assetWrite(groupKey, driveGroupDataBuild({ ...group, memberList: [...group.memberList, made.data.key] }));
			if (written.code !== 0) return { code: written.code, message: `uploaded, but not put into ${model.groupByKey.get(groupKey)?.name ?? groupKey}: ${written.message}`, data: { key: made.data.key } };
		}
		return { code: 0, message: '', data: { key: made.data.key } };
	} catch (error) {
		return cleanUp(fail(-1, String(error?.message ?? error)));
	}
}

// ---------- groups ----------

// a group as its asset says now: a write of the page is in it at once, while the model it was
// asked from may be the one of before (several uploads into one group, one after the other)
export function driveGroupNowGet(service, model, groupKey) {
	const read = service.assetDataGet(groupKey);
	if (read.status === 'done') return driveGroupDataRead(read.data);
	const group = model.groupByKey.get(groupKey);
	return { description: group?.description ?? '', memberList: [...(group?.memberList ?? [])] };
}

export function driveGroupMemberListWrite(service, model, groupKey, memberList) {
	if (!model.groupByKey.has(groupKey)) return Promise.resolve(fail(-3, `the drive has no group ${groupKey}`));
	return service.assetWrite(groupKey, driveGroupDataBuild({ ...driveGroupNowGet(service, model, groupKey), memberList }));
}

export async function driveGroupMemberAdd(service, model, groupKey, memberKey) {
	const problem = driveGroupMemberAddProblem(model, groupKey, memberKey);
	if (problem) return fail(-1, problem);
	return driveGroupMemberListWrite(service, model, groupKey, [...driveGroupNowGet(service, model, groupKey).memberList, memberKey]);
}

export function driveGroupMemberRemove(service, model, groupKey, memberKey) {
	return driveGroupMemberListWrite(service, model, groupKey, driveGroupNowGet(service, model, groupKey).memberList.filter((key) => key !== memberKey));
}

// a new group, in a group or at the top: { code, message, data: { key } }
export async function driveGroupCreate(service, model, { name, description = '', parentKey = '', partition }) {
	if (!String(name ?? '').trim()) return fail(-1, 'a group has a name');
	const made = await service.assetCreate({ kind: DRIVE_KIND_GROUP, name: name.trim(), data: driveGroupDataBuild({ description, memberList: [] }), partition });
	if (made.code !== 0 || !parentKey) return made;
	const added = await driveGroupMemberListWrite(service, model, parentKey, [...driveGroupNowGet(service, model, parentKey).memberList, made.data.key]);
	return added.code === 0 ? made : { code: added.code, message: `made, but not put into its group: ${added.message}`, data: made.data };
}

// an upload or a group removed for good: out of every group holding it, then the asset (and the
// blobs of an upload). the members of a group stay, at the top where nothing else holds them
export async function driveRemove(service, model, key, progress) {
	const thing = model.entryByKey.get(key) ?? model.groupByKey.get(key);
	if (!thing) return fail(-3, `the drive has no ${key}`);
	for (const parentKey of thing.parentKeyList) {
		const result = await driveGroupMemberRemove(service, model, parentKey, key);
		if (result.code !== 0) return result;
	}
	progress?.(`Removing ${thing.name}`);
	const removed = await service.assetRemove(key);
	if (removed.code !== 0) return removed;
	if (model.entryByKey.has(key)) {
		const descriptor = thing.descriptor;
		const blobKeyList = descriptor.kind === DRIVE_KIND_FOLDER && descriptor.mode === DRIVE_FOLDER_MODE_RAW
			? descriptor.entryList.flatMap((one) => one.stored.blobList.map((blob) => blob.key))
			: descriptor.stored.blobList.map((blob) => blob.key);
		for (const blobKey of blobKeyList) {
			if (model.blobByKey.has(blobKey)) await service.assetRemove(blobKey);
		}
	}
	return { code: 0, message: '' };
}
