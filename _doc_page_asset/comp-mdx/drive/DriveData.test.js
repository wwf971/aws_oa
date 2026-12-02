import assert from 'node:assert/strict';
import test from 'node:test';
import {
	DRIVE_UNGROUPED_KEY, driveBlobPartListBuild, driveCellListGet, driveClosureGet, driveDescriptorBuild, driveDescriptorRead, driveEntryBlobKeyList,
	driveEntryLookGet, driveGroupMemberAddProblem, driveListMove, driveModelBuild, driveModelOfManifestBuild, drivePathOf, drivePathRead,
	driveShareManifestBuild, driveSizeText,
} from './DriveData.js';

const fileData = (fileName, blobKey, cipher) => ({ fileName, contentType: 'image/jpeg', size: 10, timeUploaded: '20261116_21000000+09', stored: { size: 10, blobList: [{ key: blobKey, size: 10 }] }, ...(cipher ? { cipher: { id: cipher, name: cipher } } : {}) });

// photos ─┬─ beach.jpg
//         └─ trips ─── plan.md
// work ──── trips            (trips is in two groups)
// notes.md                   (in none)
function modelBuild(extra = []) {
	return driveModelBuild([
		{ key: 'photos', kind: 'group', name: 'Photos', data: { memberList: ['file-1', 'trips'] } },
		{ key: 'trips', kind: 'group', name: 'Trips', data: { description: 'by year', memberList: ['file-2'] } },
		{ key: 'work', kind: 'group', name: 'Work', data: { memberList: ['trips'] } },
		{ key: 'file-1', kind: 'file', name: 'beach.jpg', data: fileData('beach.jpg', 'blob-1') },
		{ key: 'file-2', kind: 'file', name: 'plan.md', data: fileData('plan.md', 'blob-2', 'aes-gcm-password') },
		{ key: 'file-3', kind: 'file', name: 'notes.md', data: fileData('notes.md', 'blob-3') },
		{ key: 'blob-1', kind: 'blob', size: 10 },
		{ key: 'blob-2', kind: 'blob', size: 64 },
		{ key: 'blob-3', kind: 'blob', size: 10 },
		{ key: 'aes-gcm-password', kind: 'cipher', name: 'AES', text: 'export const cipher = {}' },
		...extra,
	]);
}

test('the model: groups hold uploads and groups, an upload may be in several, the top is what nothing holds', () => {
	const model = modelBuild();
	assert.deepEqual(model.rootGroupKeyList, ['photos', 'work']);
	assert.deepEqual(model.ungroupedKeyList, ['file-3']);
	assert.deepEqual(model.groupByKey.get('trips').parentKeyList.sort(), ['photos', 'work']);
	assert.deepEqual(model.groupByKey.get('photos').memberEntryList, ['file-1']);
	assert.deepEqual(model.groupByKey.get('photos').memberGroupList, ['trips']);
	assert.deepEqual(driveCellListGet(model, ''), [{ key: 'photos', isGroup: true }, { key: 'work', isGroup: true }, { key: 'file-3', isGroup: false }]);
	assert.deepEqual(driveCellListGet(model, 'photos'), [{ key: 'file-1', isGroup: false }, { key: 'trips', isGroup: true }]);
	assert.deepEqual(model.problemList, []);
});

test('no cycle: a membership closing one is refused before it is written, and left out when read', () => {
	const model = modelBuild();
	assert.equal(driveGroupMemberAddProblem(model, 'trips', 'photos'), 'Photos holds Trips already: groups form no cycle');
	assert.equal(driveGroupMemberAddProblem(model, 'trips', 'trips'), 'a group cannot hold itself');
	assert.equal(driveGroupMemberAddProblem(model, 'photos', 'file-1'), 'beach.jpg is in Photos already');
	assert.equal(driveGroupMemberAddProblem(model, 'work', 'file-1'), '');
	assert.equal(driveGroupMemberAddProblem(model, 'work', 'photos'), '', 'a DAG: work may hold photos, which holds trips, which work holds too');
	assert.match(driveGroupMemberAddProblem(model, 'work', 'blob-1'), /no upload or group/);
	// a cycle written by hand: read, reported, one membership left out, nothing loops
	const cyclic = driveModelBuild([
		{ key: 'a', kind: 'group', name: 'A', data: { memberList: ['b'] } },
		{ key: 'b', kind: 'group', name: 'B', data: { memberList: ['a', 'ghost'] } },
	]);
	assert.equal(cyclic.problemList.length, 2);
	assert.match(cyclic.problemList.join('\n'), /holds A, which holds it/);
	assert.match(cyclic.problemList.join('\n'), /names ghost/);
	assert.deepEqual(cyclic.rootGroupKeyList, ['a']);
});

test('the closure of groups, the order of members, and the paths of the map', () => {
	const model = modelBuild();
	assert.deepEqual(driveClosureGet(model, ['photos']), { groupKeyList: ['photos', 'trips'], entryKeyList: ['file-1', 'file-2'] });
	assert.deepEqual(driveClosureGet(model, [DRIVE_UNGROUPED_KEY, 'work']), { groupKeyList: ['work', 'trips'], entryKeyList: ['file-3', 'file-2'] });
	assert.deepEqual(driveListMove(['a', 'b', 'c', 'd'], 'a', 2), ['b', 'c', 'a', 'd']);
	assert.deepEqual(driveListMove(['a', 'b', 'c'], 'c', 0), ['c', 'a', 'b']);
	assert.equal(drivePathOf(['photos', 'trips']), '/groups/photos/trips');
	assert.deepEqual(drivePathRead(model, '/groups/photos/trips'), { keyList: ['photos', 'trips'] });
	assert.deepEqual(drivePathRead(model, '/groups/work/trips@grid'), { keyList: ['work', 'trips'] });
	assert.deepEqual(drivePathRead(model, '/groups'), { keyList: [] });
	assert.equal(drivePathRead(model, '/groups/trips'), null, 'trips is not at the top');
	assert.equal(drivePathRead(model, '/groups/photos/work'), null, 'photos does not hold work');
	assert.deepEqual(drivePathRead(model, `/groups/${DRIVE_UNGROUPED_KEY}`), { keyList: [DRIVE_UNGROUPED_KEY] });
});

test('descriptors read and written back; their blobs; parts of a large upload', () => {
	const folder = driveDescriptorRead('folder', {
		folderName: 'site', mode: 'raw', size: 30, entryCount: 2, timeUploaded: 't',
		entryList: [{ path: 'a.txt', size: 20, contentType: 'text/plain', stored: { size: 20, blobList: [{ key: 'blob-5', size: 20 }] } }, { path: 'img', isDir: true }],
	});
	assert.deepEqual(driveEntryBlobKeyList({ descriptor: folder }), ['blob-5']);
	assert.deepEqual(driveDescriptorRead('folder', driveDescriptorBuild(folder)), folder);
	const cipherFolder = driveDescriptorRead('folder', { folderName: 'x', mode: 'cipher', size: 9, stored: { size: 100, blobList: ['blob-9'] }, cipher: { id: 'folder-scramble-password' } });
	assert.equal(cipherFolder.entryCount, null, 'an encrypted folder does not say how many files it holds');
	assert.equal(driveEntryLookGet({ kind: 'folder', descriptor: cipherFolder }).category, 'folder-cipher');
	assert.equal(driveEntryLookGet({ kind: 'file', descriptor: driveDescriptorRead('file', fileData('a.pdf', 'b')) }).category, 'doc');
	assert.deepEqual(driveBlobPartListBuild(0, 10), [[0, 0]]);
	assert.deepEqual(driveBlobPartListBuild(25, 10), [[0, 10], [10, 10], [20, 5]]);
	assert.equal(driveSizeText(1536), '1.5 KB');
	assert.equal(driveSizeText(500 * 1024 * 1024), '500 MB');
});

test('a temporary page of groups: what it holds, and the same model read back from its share.json', () => {
	const model = modelBuild();
	const { manifest, fileList, problem } = driveShareManifestBuild(model, ['photos'], { title: 'For Hanako', timeCreated: 't' });
	assert.equal(problem, '');
	assert.deepEqual(fileList.map((one) => one.path), ['share.json', 'cipher/aes-gcm-password.js', 'data/blob-1', 'data/blob-2']);
	assert.deepEqual(manifest.rootList, ['photos']);
	assert.deepEqual(manifest.groupList.map((one) => one.key), ['photos', 'trips']);
	assert.ok(!JSON.stringify(manifest).includes('notes.md'), 'what the groups do not reach stays out');
	const shown = driveModelOfManifestBuild(JSON.parse(JSON.stringify(manifest)));
	assert.deepEqual(driveCellListGet(shown, ''), [{ key: 'photos', isGroup: true }]);
	assert.deepEqual(driveCellListGet(shown, 'trips'), [{ key: 'file-2', isGroup: false }]);
	assert.equal(shown.entryByKey.get('file-2').descriptor.cipher.id, 'aes-gcm-password');
	// a cipher the drive lacks
	const lacking = driveModelBuild([
		{ key: 'g', kind: 'group', name: 'G', data: { memberList: ['f'] } },
		{ key: 'f', kind: 'file', name: 'f', data: fileData('f.bin', 'b', 'secret-cipher') },
	]);
	assert.match(driveShareManifestBuild(lacking, ['g'], { title: '', timeCreated: '' }).problem, /secret-cipher .* is not in the drive/);
});
