// Prepares an upload of a drive outside the page (doc/README.md#uploading-and-downloading): files or
// a folder read from disk, zipped or encrypted by the very code of the page (DriveTransfer.js
// driveUploadRun, the ciphers of comp-mdx/cipher/source/), and written into a folder: upload.json
// (the yaml data of the upload, its blobs named by placeholders) and one file per blob.
// drive_write.py upload then writes it into the drive of an account, the placeholders replaced by
// the keys the blobs get.
//
//   node {this folder}/upload-prepare.mjs --out DIR --name NAME (--folder DIR | --file F [--file F …])
//        [--folder-mode zip|raw|cipher] [--cipher ID] [--password-env VAR] [--storage database|objectStorage]
//
//   --file F …        files: several make one folder of those files (named --name); one alone is a file
//   --folder DIR      a folder, with what it holds
//   --cipher ID       a cipher of the package (aes-gcm-password for files, folder-scramble-password with
//                     --folder-mode cipher); its password is read from the environment variable named
//                     by --password-env, so it is on no command line
import fs from 'node:fs';
import path from 'node:path';
import { argMapRead, cipherSourceListRead, timeTextNow } from './page-script-util.mjs';
import { driveModelBuild } from '../comp-mdx/drive/DriveData.js';
import { driveUploadRun } from '../comp-mdx/drive/DriveTransfer.js';

function fileListOf(argList) {
	const fileList = [];
	for (let index = 0; index < argList.length; index++) if (argList[index] === '--file') fileList.push(path.resolve(argList[index + 1]));
	return fileList;
}

function folderRead(dir) {
	const entryList = [];
	const walk = (dirAbs, prefix) => {
		const nameList = fs.readdirSync(dirAbs).sort();
		if (nameList.length === 0 && prefix) entryList.push({ path: prefix.replace(/\/$/, ''), isDir: true });
		for (const name of nameList) {
			const abs = path.join(dirAbs, name);
			if (fs.statSync(abs).isDirectory()) walk(abs, `${prefix}${name}/`);
			else entryList.push({ path: `${prefix}${name}`, bytes: new Uint8Array(fs.readFileSync(abs)) });
		}
	};
	walk(dir, '');
	return entryList;
}

const typeOf = (name) => ({ md: 'text/markdown', txt: 'text/plain', sql: 'application/sql', json: 'application/json', zip: 'application/zip', pdf: 'application/pdf' })[path.extname(name).slice(1).toLowerCase()] ?? 'application/octet-stream';

async function main() {
	const argList = process.argv.slice(2);
	const argMap = argMapRead(argList.filter((one, index) => one !== '--file' && argList[index - 1] !== '--file'));
	if (!argMap.out || !argMap.name) throw new Error('--out DIR and --name NAME are needed');
	const dirOut = path.resolve(argMap.out);
	if (fs.existsSync(dirOut) && fs.readdirSync(dirOut).length) throw new Error(`${dirOut} is not empty`);
	fs.mkdirSync(dirOut, { recursive: true });
	const fileList = fileListOf(argList);
	let upload;
	if (argMap.folder) upload = { kind: 'folder', name: argMap.name, fileList: folderRead(path.resolve(argMap.folder)).map((one) => ({ ...one, contentType: typeOf(one.path) })) };
	else if (fileList.length === 1) upload = { kind: 'file', name: argMap.name, fileList: [{ path: path.basename(fileList[0]), bytes: new Uint8Array(fs.readFileSync(fileList[0])), contentType: typeOf(fileList[0]) }] };
	else if (fileList.length > 1) upload = { kind: 'folder', name: argMap.name, fileList: fileList.map((file) => ({ path: path.basename(file), bytes: new Uint8Array(fs.readFileSync(file)), contentType: typeOf(file) })) };
	else throw new Error('--folder DIR or --file F is needed');
	const cipherParam = {};
	if (argMap.cipher) {
		const password = process.env[argMap['password-env'] ?? ''] ?? '';
		if (!password) throw new Error('the cipher takes a password: name the environment variable holding it with --password-env');
		cipherParam.password = password;
	}
	const cipherList = cipherSourceListRead();
	const model = driveModelBuild(cipherList.map((one) => ({ key: one.id, kind: 'cipher', name: one.name, text: one.text })));
	const blobList = [];
	let made = null;
	// the api of a mode as driveUploadRun asks it: blobs written to the folder under placeholders
	const service = {
		assetCreate: async (input) => {
			if (input.kind === 'blob') {
				const placeholder = `~blob-${blobList.length + 1}`;
				const file = `blob-${blobList.length + 1}.bin`;
				fs.writeFileSync(path.join(dirOut, file), input.bytes);
				blobList.push({ placeholder, file, contentType: input.contentType, fileExt: input.fileExt, size: input.bytes.length, ...(input.storagePreference ? { storagePreference: input.storagePreference } : {}) });
				return { code: 0, message: '', data: { key: placeholder } };
			}
			made = { kind: input.kind, name: input.name, descriptor: input.data };
			return { code: 0, message: '', data: { key: '~upload' } };
		},
		assetRemove: async () => ({ code: 0, message: '' }),
		assetWrite: async () => ({ code: -1, message: 'not used here' }),
		assetDataGet: () => ({ status: 'loading' }),
	};
	const result = await driveUploadRun(service, model, upload, {
		folderMode: argMap['folder-mode'] ?? 'zip', cipherKey: argMap.cipher ?? '', cipherParam, storagePreference: argMap.storage ?? '', timeUploaded: timeTextNow(),
	}, (line) => process.stdout.write(`  ${line}\n`));
	if (result.code !== 0) throw new Error(result.message);
	fs.writeFileSync(path.join(dirOut, 'upload.json'), JSON.stringify({ ...made, blobList }, null, 1));
	process.stdout.write(`prepared ${made.kind} ${made.name}: ${blobList.length} blob(s), ${blobList.reduce((sum, one) => sum + one.size, 0)} bytes, in ${dirOut}\n`);
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
