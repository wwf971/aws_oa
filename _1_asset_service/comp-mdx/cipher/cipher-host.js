// Ciphers as data (doc/README.md#ciphers): a cipher is the text of an item of kind cipher, an ES
// module that imports nothing and exports `cipher` (or a default):
//
//   { id, name, description?, input: 'file' | 'folder',
//     paramList: [{ id, label, kind: 'password' | 'text', isRequired? }],
//     encrypt(input, param, util) -> Promise<Uint8Array>       input: Uint8Array (file) | [{ path, bytes, isDir? }] (folder)
//     decrypt(bytes, param, util) -> Promise<Uint8Array | [{ path, bytes, isDir }]> }
//   util: { crypto, progress?(fraction) }
//
// the page loads it when a download or an upload needs it, from the text it has (an item of the
// drive, or cipher/{id}.js of a temporary page), and keeps the module per text. a cipher runs in
// the page with the page's rights: a drive should hold only ciphers its owner wrote or trusts.

const moduleByText = new Map();

// the url a module is imported from: a blob url in a browser, a data url where there is none (node)
function moduleUrlBuild(text) {
	if (typeof URL?.createObjectURL === 'function' && typeof Blob === 'function' && typeof window !== 'undefined') {
		return URL.createObjectURL(new Blob([text], { type: 'text/javascript' }));
	}
	const bytes = new TextEncoder().encode(text);
	let binary = '';
	for (let offset = 0; offset < bytes.length; offset += 0x8000) binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
	return `data:text/javascript;base64,${btoa(binary)}`;
}

// the cipher a text defines, checked: { code, message, data: cipher }
export async function cipherLoad(text) {
	const source = String(text ?? '');
	if (!source.trim()) return { code: -1, message: 'the cipher has no source' };
	if (!moduleByText.has(source)) {
		moduleByText.set(source, (async () => {
			const url = moduleUrlBuild(source);
			try {
				return await import(/* @vite-ignore */ url);
			} finally {
				if (url.startsWith('blob:')) URL.revokeObjectURL(url);
			}
		})());
	}
	let module;
	try {
		module = await moduleByText.get(source);
	} catch (error) {
		moduleByText.delete(source);
		return { code: -1, message: `the cipher does not load: ${String(error?.message ?? error)}` };
	}
	const cipher = module.cipher ?? module.default;
	const problem = cipherProblemGet(cipher);
	if (problem) return { code: -1, message: problem };
	return { code: 0, message: '', data: cipher };
}

export function cipherProblemGet(cipher) {
	if (!cipher || typeof cipher !== 'object') return 'the cipher module exports no cipher';
	if (!cipher.id || !/^[a-z0-9][a-z0-9-]*$/.test(String(cipher.id))) return 'a cipher has an id of lower case letters, digits and "-"';
	if (cipher.input !== 'file' && cipher.input !== 'folder') return `the cipher ${cipher.id} says no input (file or folder)`;
	if (typeof cipher.encrypt !== 'function' || typeof cipher.decrypt !== 'function') return `the cipher ${cipher.id} lacks encrypt or decrypt`;
	return '';
}

// the parameters a cipher asks for, with what is missing: '' when all are there
export function cipherParamMissingGet(cipher, param = {}) {
	const missing = (cipher?.paramList ?? []).filter((one) => one.isRequired && !String(param[one.id] ?? '')).map((one) => one.label || one.id);
	return missing.length ? `${missing.join(', ')} ${missing.length > 1 ? 'are' : 'is'} needed` : '';
}

export const cipherUtilBuild = (progress) => ({ crypto: globalThis.crypto, progress });
