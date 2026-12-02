// A cipher of the package asset-service (doc/README.md#ciphers): a whole folder into one file
// that says nothing of the folder. It is the text of an item of kind cipher, loaded by the page as
// an ES module, so it imports nothing and runs wherever Web Crypto runs.
//
// An encrypted zip still shows the names of its files, their sizes and the folders: enough to
// guess what it holds. Here the folder becomes a container whose every byte is encrypted:
//
//   the files are cut into chunks of random sizes (4 KB to 256 KB), and the chunks of all the
//   files are laid out in a random order; the index saying which chunk belongs where (the paths,
//   the sizes, the folders) is inside the container too; random bytes pad it to a multiple of
//   64 KB, plus a random number of 64 KB more. so one encrypted file shows its size, rounded,
//   and nothing else
//
//   container   "ASF1"  u32 indexLength  index (json, utf-8)  body (the chunks)  padding
//   index       { v: 1, e: [{ p: path, s: size, d?: 1 (a folder), c: [[bodyOffset, length, fileOffset], …] }] }
//
// the container is then encrypted as the cipher aes-gcm-password encrypts a file (the "ASC1"
// format, authenticated segments), with the same password.

const MAGIC = [0x41, 0x53, 0x43, 0x31];
const HEADER_SIZE = 38;
const TAG_SIZE = 16;
const SEGMENT_SIZE = 1 << 20;
const ROUND_COUNT = 600000;
const ROUND_COUNT_MAX = 10000000;
const SEGMENT_SIZE_MIN = 1024;
const SEGMENT_SIZE_MAX = 64 << 20;

const CONTAINER_MAGIC = [0x41, 0x53, 0x46, 0x31];
const CHUNK_SIZE_MIN = 4096;
const CHUNK_SIZE_MAX = 262144;
const PAD_UNIT = 65536;
const PAD_UNIT_EXTRA_MAX = 3;

const cryptoGet = (util) => util?.crypto ?? globalThis.crypto;

function passwordRequire(param) {
	const password = String(param?.password ?? '');
	if (!password) throw new Error('a password is required');
	return password;
}

// ---------- the segments: the format of aes-gcm-password ----------

async function keyDerive(subtle, password, salt, roundCount) {
	const base = await subtle.importKey('raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveKey']);
	return subtle.deriveKey({ name: 'PBKDF2', salt, iterations: roundCount, hash: 'SHA-256' }, base, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
}

function headerBuild(roundCount, salt, noncePrefix, segmentSize) {
	const header = new Uint8Array(HEADER_SIZE);
	const view = new DataView(header.buffer);
	header.set(MAGIC, 0);
	header[4] = 1;
	header[5] = 1;
	view.setUint32(6, roundCount);
	header.set(salt, 10);
	header.set(noncePrefix, 26);
	view.setUint32(34, segmentSize);
	return header;
}

function headerRead(bytes) {
	if (bytes.length < HEADER_SIZE + TAG_SIZE || MAGIC.some((byte, index) => bytes[index] !== byte)) throw new Error('this is not a file of the cipher folder-scramble-password');
	if (bytes[4] !== 1 || bytes[5] !== 1) throw new Error(`the format ${bytes[4]}.${bytes[5]} of this file is not known to this cipher`);
	const view = new DataView(bytes.buffer, bytes.byteOffset, HEADER_SIZE);
	const roundCount = view.getUint32(6);
	const segmentSize = view.getUint32(34);
	if (roundCount < 1 || roundCount > ROUND_COUNT_MAX) throw new Error('the header asks for a number of rounds out of range');
	if (segmentSize < SEGMENT_SIZE_MIN || segmentSize > SEGMENT_SIZE_MAX) throw new Error('the header names a segment size out of range');
	return { header: bytes.slice(0, HEADER_SIZE), roundCount, salt: bytes.slice(10, 26), noncePrefix: bytes.slice(26, 34), segmentSize };
}

function ivBuild(noncePrefix, index) {
	const iv = new Uint8Array(12);
	iv.set(noncePrefix, 0);
	new DataView(iv.buffer).setUint32(8, index);
	return iv;
}

function aadBuild(header, index, isLast) {
	const aad = new Uint8Array(HEADER_SIZE + 5);
	aad.set(header, 0);
	new DataView(aad.buffer).setUint32(HEADER_SIZE, index);
	aad[HEADER_SIZE + 4] = isLast ? 1 : 0;
	return aad;
}

async function segmentEncrypt(bytes, password, util) {
	const crypto = cryptoGet(util);
	const salt = crypto.getRandomValues(new Uint8Array(16));
	const noncePrefix = crypto.getRandomValues(new Uint8Array(8));
	const header = headerBuild(ROUND_COUNT, salt, noncePrefix, SEGMENT_SIZE);
	const key = await keyDerive(crypto.subtle, password, salt, ROUND_COUNT);
	const count = Math.max(1, Math.ceil(bytes.length / SEGMENT_SIZE));
	const out = new Uint8Array(HEADER_SIZE + bytes.length + count * TAG_SIZE);
	out.set(header, 0);
	let offsetOut = HEADER_SIZE;
	for (let index = 0; index < count; index++) {
		const part = bytes.subarray(index * SEGMENT_SIZE, Math.min(bytes.length, (index + 1) * SEGMENT_SIZE));
		const sealed = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv: ivBuild(noncePrefix, index), additionalData: aadBuild(header, index, index === count - 1), tagLength: 128 }, key, part));
		out.set(sealed, offsetOut);
		offsetOut += sealed.length;
		util?.progress?.((index + 1) / count);
	}
	return out;
}

async function segmentDecrypt(bytes, password, util) {
	const crypto = cryptoGet(util);
	const { header, roundCount, salt, noncePrefix, segmentSize } = headerRead(bytes);
	const key = await keyDerive(crypto.subtle, password, salt, roundCount);
	const body = bytes.length - HEADER_SIZE;
	const sealedSize = segmentSize + TAG_SIZE;
	const count = Math.ceil(body / sealedSize);
	const sizeLast = body - (count - 1) * sealedSize;
	if (sizeLast < TAG_SIZE) throw new Error('the file is cut off');
	const out = new Uint8Array(body - count * TAG_SIZE);
	for (let index = 0; index < count; index++) {
		const start = HEADER_SIZE + index * sealedSize;
		const sealed = bytes.subarray(start, start + (index === count - 1 ? sizeLast : sealedSize));
		let plain;
		try {
			plain = new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: ivBuild(noncePrefix, index), additionalData: aadBuild(header, index, index === count - 1), tagLength: 128 }, key, sealed));
		} catch {
			throw new Error('the password is wrong, or the file was changed');
		}
		out.set(plain, index * segmentSize);
		util?.progress?.((index + 1) / count);
	}
	return out;
}

// ---------- the container ----------

// a whole number in [0, bound), uniform: what is left over a multiple of bound is drawn again
function randomBelow(crypto, bound) {
	if (bound <= 1) return 0;
	const limit = Math.floor(0x100000000 / bound) * bound;
	const word = new Uint32Array(1);
	for (;;) {
		crypto.getRandomValues(word);
		if (word[0] < limit) return word[0] % bound;
	}
}

function shuffle(crypto, list) {
	for (let index = list.length - 1; index > 0; index--) {
		const other = randomBelow(crypto, index + 1);
		[list[index], list[other]] = [list[other], list[index]];
	}
	return list;
}

function pathCheck(path) {
	const text = String(path ?? '');
	if (!text || text.startsWith('/') || text.split('/').some((segment) => segment === '..' || segment === '.')) throw new Error(`a path of the folder is not a relative path: ${JSON.stringify(text)}`);
	return text;
}

export function folderContainerBuild(entryList, util = {}) {
	const crypto = cryptoGet(util);
	const entryShuffled = shuffle(crypto, entryList.map((entry) => ({ path: pathCheck(entry.path), bytes: entry.bytes ?? new Uint8Array(0), isDir: entry.isDir === true })));
	// every file cut into chunks of random sizes, the chunks of all of them shuffled together
	const chunkList = [];
	const indexEntryList = entryShuffled.map((entry, entryIndex) => {
		const indexEntry = { p: entry.path, s: entry.isDir ? 0 : entry.bytes.length, c: [] };
		if (entry.isDir) indexEntry.d = 1;
		for (let offset = 0; !entry.isDir && offset < entry.bytes.length;) {
			const length = Math.min(entry.bytes.length - offset, CHUNK_SIZE_MIN + randomBelow(crypto, CHUNK_SIZE_MAX - CHUNK_SIZE_MIN + 1));
			chunkList.push({ entryIndex, fileOffset: offset, bytes: entry.bytes.subarray(offset, offset + length) });
			offset += length;
		}
		return indexEntry;
	});
	shuffle(crypto, chunkList);
	let bodyOffset = 0;
	for (const chunk of chunkList) {
		indexEntryList[chunk.entryIndex].c.push([bodyOffset, chunk.bytes.length, chunk.fileOffset]);
		bodyOffset += chunk.bytes.length;
	}
	const indexBytes = new TextEncoder().encode(JSON.stringify({ v: 1, e: indexEntryList }));
	const sizeUsed = 8 + indexBytes.length + bodyOffset;
	const sizeTotal = (Math.ceil(sizeUsed / PAD_UNIT) + randomBelow(crypto, PAD_UNIT_EXTRA_MAX + 1)) * PAD_UNIT;
	const container = new Uint8Array(sizeTotal);
	container.set(CONTAINER_MAGIC, 0);
	new DataView(container.buffer).setUint32(4, indexBytes.length);
	container.set(indexBytes, 8);
	let offset = 8 + indexBytes.length;
	for (const chunk of chunkList) {
		container.set(chunk.bytes, offset);
		offset += chunk.bytes.length;
	}
	// the padding: random bytes, so it cannot be told from the chunks once encrypted or not
	for (let start = offset; start < sizeTotal; start += 65536) crypto.getRandomValues(container.subarray(start, Math.min(sizeTotal, start + 65536)));
	return container;
}

export function folderContainerRead(container) {
	if (container.length < 8 || CONTAINER_MAGIC.some((byte, index) => container[index] !== byte)) throw new Error('the decrypted bytes are not a folder container');
	const indexLength = new DataView(container.buffer, container.byteOffset, 8).getUint32(4);
	if (8 + indexLength > container.length) throw new Error('the index of the container is cut off');
	const index = JSON.parse(new TextDecoder().decode(container.subarray(8, 8 + indexLength)));
	if (index?.v !== 1 || !Array.isArray(index.e)) throw new Error('the index of the container is not of version 1');
	const bodyStart = 8 + indexLength;
	const entryList = index.e.map((entry) => {
		const path = pathCheck(entry.p);
		if (entry.d === 1) return { path, bytes: new Uint8Array(0), isDir: true };
		const bytes = new Uint8Array(Number(entry.s) || 0);
		for (const [bodyOffset, length, fileOffset] of entry.c ?? []) {
			if (fileOffset + length > bytes.length || bodyStart + bodyOffset + length > container.length) throw new Error(`a chunk of ${path} lies outside its file or the container`);
			bytes.set(container.subarray(bodyStart + bodyOffset, bodyStart + bodyOffset + length), fileOffset);
		}
		return { path, bytes, isDir: false };
	});
	return entryList.sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
}

export const cipher = {
	id: 'folder-scramble-password',
	name: 'Folder into one file, scrambled, password',
	description: 'A whole folder into one encrypted file: its files cut into chunks laid out in a random order, the names and the structure inside the encrypted part, padded; the file shows its size, rounded, and nothing else. AES-256-GCM, PBKDF2-SHA-256.',
	input: 'folder',
	paramList: [{ id: 'password', label: 'Password', kind: 'password', isRequired: true }],
	// entryList: [{ path, bytes, isDir? }] -> one file
	encrypt: async (entryList, param, util = {}) => segmentEncrypt(folderContainerBuild(entryList, util), passwordRequire(param), util),
	// one file -> [{ path, bytes, isDir }], by path
	decrypt: async (bytes, param, util = {}) => folderContainerRead(await segmentDecrypt(bytes, passwordRequire(param), util)),
};

export default cipher;
