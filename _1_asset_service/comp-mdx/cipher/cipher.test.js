import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { cipher as aesCipher } from './source/aes-gcm-password.js';
import { cipher as folderCipher, folderContainerBuild, folderContainerRead } from './source/folder-scramble-password.js';
import { cipherLoad, cipherParamMissingGet } from './cipher-host.js';
import { crc32, zipBuild } from './zip-write.js';

const dirHere = path.dirname(fileURLToPath(import.meta.url));
const bytesRandom = (size) => {
	const bytes = new Uint8Array(size);
	for (let start = 0; start < size; start += 65536) crypto.getRandomValues(bytes.subarray(start, Math.min(size, start + 65536)));
	return bytes;
};

test('aes-gcm-password: a file back as it was, in one segment, in several, and empty', async () => {
	for (const size of [0, 1, 1000, (1 << 20), (1 << 20) * 2 + 77]) {
		const plain = bytesRandom(size);
		const sealed = await aesCipher.encrypt(plain, { password: 'correct horse' });
		assert.equal(sealed.length, 38 + size + Math.max(1, Math.ceil(size / (1 << 20))) * 16, `size ${size}`);
		assert.deepEqual(await aesCipher.decrypt(sealed, { password: 'correct horse' }), plain);
	}
});

test('aes-gcm-password: a wrong password, a changed byte, a cut end, a moved segment are refused', async () => {
	const plain = bytesRandom((1 << 20) + 5000);
	const sealed = await aesCipher.encrypt(plain, { password: 'pw-1' });
	await assert.rejects(() => aesCipher.decrypt(sealed, { password: 'pw-2' }), /password is wrong, or the file was changed/);
	const changed = sealed.slice();
	changed[100] ^= 1;
	await assert.rejects(() => aesCipher.decrypt(changed, { password: 'pw-1' }), /password is wrong, or the file was changed/);
	// the second segment removed: the first was not sealed as the last
	await assert.rejects(() => aesCipher.decrypt(sealed.slice(0, 38 + (1 << 20) + 16), { password: 'pw-1' }), /password is wrong, or the file was changed/);
	await assert.rejects(() => aesCipher.decrypt(new Uint8Array(10), { password: 'pw-1' }), /not a file of the cipher/);
	await assert.rejects(() => aesCipher.encrypt(plain, {}), /a password is required/);
});

test('folder-scramble-password: a folder back as it was; the container hides the names and rounds the size', async () => {
	const entryList = [
		{ path: 'notes/plan.md', bytes: new TextEncoder().encode('# The plan\n'.repeat(50)) },
		{ path: 'notes/empty', isDir: true },
		{ path: 'photo/beach.jpg', bytes: bytesRandom(700000) },
		{ path: 'zero.txt', bytes: new Uint8Array(0) },
	];
	const container = folderContainerBuild(entryList);
	assert.equal(container.length % 65536, 0, 'padded to a multiple of 64 KB');
	assert.deepEqual(folderContainerRead(container).map((one) => [one.path, one.bytes.length, one.isDir]), [
		['notes/empty', 0, true], ['notes/plan.md', 550, false], ['photo/beach.jpg', 700000, false], ['zero.txt', 0, false],
	]);
	const sealed = await folderCipher.encrypt(entryList, { password: '20261116ac' });
	const text = new TextDecoder('latin1').decode(sealed);
	assert.ok(!text.includes('beach') && !text.includes('plan.md') && !text.includes('The plan'), 'nothing of the folder is readable');
	const opened = await folderCipher.decrypt(sealed, { password: '20261116ac' });
	assert.deepEqual(opened.find((one) => one.path === 'photo/beach.jpg').bytes, entryList[2].bytes);
	assert.equal(new TextDecoder().decode(opened.find((one) => one.path === 'notes/plan.md').bytes), '# The plan\n'.repeat(50));
	await assert.rejects(() => folderCipher.decrypt(sealed, { password: 'other' }), /password is wrong/);
	assert.throws(() => folderContainerBuild([{ path: '../x', bytes: new Uint8Array(1) }]), /not a relative path/);
	// two encryptions of one folder lay the chunks out differently
	const containerTwo = folderContainerBuild(entryList);
	assert.notDeepEqual(containerTwo.subarray(0, 4096), container.subarray(0, 4096));
});

test('a cipher is loaded from its text, checked, and says what it needs', async () => {
	const text = fs.readFileSync(path.join(dirHere, 'source/aes-gcm-password.js'), 'utf-8');
	const loaded = await cipherLoad(text);
	assert.equal(loaded.code, 0, loaded.message);
	assert.equal(loaded.data.id, 'aes-gcm-password');
	const sealed = await loaded.data.encrypt(new TextEncoder().encode('hello'), { password: 'p' });
	assert.equal(new TextDecoder().decode(await aesCipher.decrypt(sealed, { password: 'p' })), 'hello', 'the loaded module and the file are the same cipher');
	assert.equal(cipherParamMissingGet(loaded.data, {}), 'Password is needed');
	assert.equal(cipherParamMissingGet(loaded.data, { password: 'x' }), '');
	assert.match((await cipherLoad('export const cipher = { id: "x" };')).message, /says no input/);
	assert.match((await cipherLoad('export const = ;')).message, /does not load/);
	assert.match((await cipherLoad('')).message, /has no source/);
});

test('a zip made in the page is a zip: unzip reads every file back', async () => {
	assert.equal(crc32(new TextEncoder().encode('123456789')), 0xcbf43926);
	const entryList = [
		{ path: 'a/readme.txt', bytes: new TextEncoder().encode('read me\n'.repeat(100)) },
		{ path: 'a/b', isDir: true },
		{ path: 'a/b/random.bin', bytes: bytesRandom(5000) },
		{ path: '日本語.txt', bytes: new TextEncoder().encode('こんにちは') },
	];
	const zip = await zipBuild(entryList);
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'asset-zip-'));
	const file = path.join(dir, 'x.zip');
	fs.writeFileSync(file, zip);
	const listing = execFileSync('unzip', ['-l', file], { encoding: 'utf-8' });
	assert.match(listing, /a\/readme\.txt/);
	assert.match(listing, /a\/b\//);
	execFileSync('unzip', ['-q', '-o', file, '-d', path.join(dir, 'out')]);
	assert.equal(fs.readFileSync(path.join(dir, 'out/a/readme.txt'), 'utf-8'), 'read me\n'.repeat(100));
	assert.deepEqual(new Uint8Array(fs.readFileSync(path.join(dir, 'out/a/b/random.bin'))), entryList[2].bytes);
	assert.ok(zip.length < 800 + 5000 + 200, 'the text was deflated, the random bytes stored');
});
