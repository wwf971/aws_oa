// A zip file made in the page (doc/README.md#folders): a folder uploaded as one zip, and a folder
// downloaded as one (kept as it is, or decrypted from one file). Plain zip: no encryption (a drive
// encrypts with its ciphers), names in utf-8, each file stored or deflated (whichever is smaller)
// where the page can deflate (CompressionStream), up to 4 GB and 65535 entries (no zip64).
//
//   zipBuild([{ path, bytes, isDir?, time? }], { isCompressed? })  -> Promise<Uint8Array>

const CRC_TABLE = (() => {
	const table = new Uint32Array(256);
	for (let index = 0; index < 256; index++) {
		let value = index;
		for (let bit = 0; bit < 8; bit++) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
		table[index] = value >>> 0;
	}
	return table;
})();

export function crc32(bytes) {
	let crc = 0xffffffff;
	for (let index = 0; index < bytes.length; index++) crc = CRC_TABLE[(crc ^ bytes[index]) & 0xff] ^ (crc >>> 8);
	return (crc ^ 0xffffffff) >>> 0;
}

async function deflateRaw(bytes) {
	if (typeof CompressionStream !== 'function') return null;
	try {
		const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream('deflate-raw'));
		return new Uint8Array(await new Response(stream).arrayBuffer());
	} catch {
		return null;
	}
}

function dosTimeOf(date) {
	const time = (date.getHours() << 11) | (date.getMinutes() << 5) | Math.floor(date.getSeconds() / 2);
	const day = ((Math.max(1980, date.getFullYear()) - 1980) << 9) | ((date.getMonth() + 1) << 5) | date.getDate();
	return { time, day };
}

export async function zipBuild(entryList, { isCompressed = true } = {}) {
	if (entryList.length > 0xffff) throw new Error('a zip of more than 65535 entries needs zip64, which is not made here');
	const encoder = new TextEncoder();
	const partList = [];
	const centralList = [];
	let offset = 0;
	for (const entry of entryList) {
		const isDir = entry.isDir === true;
		const pathText = String(entry.path ?? '').replace(/^\/+/, '');
		const name = encoder.encode(isDir && !pathText.endsWith('/') ? `${pathText}/` : pathText);
		const bytes = isDir ? new Uint8Array(0) : entry.bytes ?? new Uint8Array(0);
		const crc = crc32(bytes);
		const deflated = isCompressed && bytes.length > 64 ? await deflateRaw(bytes) : null;
		const isDeflated = deflated !== null && deflated.length < bytes.length;
		const data = isDeflated ? deflated : bytes;
		if (offset + 30 + name.length + data.length > 0xffffffff) throw new Error('a zip of more than 4 GB needs zip64, which is not made here');
		const { time, day } = dosTimeOf(entry.time instanceof Date ? entry.time : new Date());
		const local = new Uint8Array(30 + name.length);
		const localView = new DataView(local.buffer);
		localView.setUint32(0, 0x04034b50, true);
		localView.setUint16(4, 20, true);
		localView.setUint16(6, 0x0800, true);
		localView.setUint16(8, isDeflated ? 8 : 0, true);
		localView.setUint16(10, time, true);
		localView.setUint16(12, day, true);
		localView.setUint32(14, crc, true);
		localView.setUint32(18, data.length, true);
		localView.setUint32(22, bytes.length, true);
		localView.setUint16(26, name.length, true);
		local.set(name, 30);
		const central = new Uint8Array(46 + name.length);
		const centralView = new DataView(central.buffer);
		centralView.setUint32(0, 0x02014b50, true);
		centralView.setUint16(4, 0x0314, true);
		centralView.setUint16(6, 20, true);
		centralView.setUint16(8, 0x0800, true);
		centralView.setUint16(10, isDeflated ? 8 : 0, true);
		centralView.setUint16(12, time, true);
		centralView.setUint16(14, day, true);
		centralView.setUint32(16, crc, true);
		centralView.setUint32(20, data.length, true);
		centralView.setUint32(24, bytes.length, true);
		centralView.setUint16(28, name.length, true);
		centralView.setUint32(38, isDir ? 0x41ed0010 : 0x81a40000, true);
		centralView.setUint32(42, offset, true);
		central.set(name, 46);
		partList.push(local, data);
		centralList.push(central);
		offset += local.length + data.length;
	}
	const centralSize = centralList.reduce((sum, part) => sum + part.length, 0);
	const end = new Uint8Array(22);
	const endView = new DataView(end.buffer);
	endView.setUint32(0, 0x06054b50, true);
	endView.setUint16(8, entryList.length, true);
	endView.setUint16(10, entryList.length, true);
	endView.setUint32(12, centralSize, true);
	endView.setUint32(16, offset, true);
	const out = new Uint8Array(offset + centralSize + 22);
	let position = 0;
	for (const part of [...partList, ...centralList, end]) {
		out.set(part, position);
		position += part.length;
	}
	return out;
}
