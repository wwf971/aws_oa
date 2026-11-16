// A cipher of the package asset-service (doc/README.md#ciphers): AES-256-GCM with a key derived
// from a password. It is the text of an item of kind cipher, loaded by the page as an ES module,
// so it imports nothing and runs wherever Web Crypto runs (a browser, node 20 and later).
//
// the format of what it writes ("ASC1"), one header and segments:
//
//   0   4   magic "ASC1"
//   4   1   format version 1
//   5   1   key derivation 1: PBKDF2-SHA-256
//   6   4   rounds of PBKDF2 (u32, big endian)
//   10  16  salt
//   26  8   nonce prefix
//   34  4   segment size (u32): the plain bytes of every segment but the last
//   38  …   the segments: AES-256-GCM of each part of the plain bytes, its 16-byte tag after it.
//           nonce of segment i = nonce prefix ‖ u32(i); additional data = the header ‖ u32(i) ‖ isLast
//
// every segment is authenticated with its place and with whether it is the last, so a byte
// changed, a segment moved or cut off, or the end removed is refused, never decrypted wrong.

const MAGIC = [0x41, 0x53, 0x43, 0x31];
const HEADER_SIZE = 38;
const TAG_SIZE = 16;
const SEGMENT_SIZE = 1 << 20;
const ROUND_COUNT = 600000;
// what a header may ask of a reader, so a crafted file cannot make it work for ever
const ROUND_COUNT_MAX = 10000000;
const SEGMENT_SIZE_MIN = 1024;
const SEGMENT_SIZE_MAX = 64 << 20;

const cryptoGet = (util) => util?.crypto ?? globalThis.crypto;

function passwordRequire(param) {
	const password = String(param?.password ?? '');
	if (!password) throw new Error('a password is required');
	return password;
}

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
	if (bytes.length < HEADER_SIZE + TAG_SIZE || MAGIC.some((byte, index) => bytes[index] !== byte)) throw new Error('this is not a file of the cipher aes-gcm-password');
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

export async function aesGcmPasswordEncrypt(bytes, password, util = {}) {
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
		util.progress?.((index + 1) / count);
	}
	return out;
}

export async function aesGcmPasswordDecrypt(bytes, password, util = {}) {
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
		util.progress?.((index + 1) / count);
	}
	return out;
}

export const cipher = {
	id: 'aes-gcm-password',
	name: 'AES-256-GCM, password',
	description: 'One file encrypted with a key derived from a password (PBKDF2-SHA-256, 600 000 rounds), in segments of 1 MB, each authenticated: a wrong password or a changed byte is refused, never decrypted wrong.',
	input: 'file',
	paramList: [{ id: 'password', label: 'Password', kind: 'password', isRequired: true }],
	encrypt: async (bytes, param, util) => aesGcmPasswordEncrypt(bytes, passwordRequire(param), util),
	decrypt: async (bytes, param, util) => aesGcmPasswordDecrypt(bytes, passwordRequire(param), util),
};

export default cipher;
