// Makes the example drive of the package's doc page (doc/README.md): an object of the type
// asset-service.drive in .doc-page/object-frontend/, its partition "example" holding the ciphers of
// the package, made-up files and folders uploaded the ways a drive keeps them (as they are, zipped,
// encrypted, a folder encrypted into one file), and groups holding them, one group in two others.
// Everything is written by the routes of the development server and by the upload of the page
// (DriveTransfer.js driveUploadRun), so it is what the page itself would write.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/example-create.mjs [--react-doc DIR] [--force]
//
// The encrypted examples take the password "example-password" (said in doc/README.md: it is an
// example). --force removes the example drive made before.
import fs from 'node:fs';
import path from 'node:path';
import { DIR_PACKAGE, argMapRead, cipherSourceListRead, pageApiOpen, reactDocDirGet, reactDocLoad, timeTextNow } from './page-script-util.mjs';
import { DRIVE_FOLDER_MODE_CIPHER, DRIVE_FOLDER_MODE_RAW, DRIVE_FOLDER_MODE_ZIP, driveGroupDataBuild, driveModelBuild } from '../comp-mdx/drive/DriveData.js';
import { driveUploadRun } from '../comp-mdx/drive/DriveTransfer.js';

const PARTITION = 'example';
const PASSWORD = 'example-password';
const DRIVE_NAME = 'Example drive';

const text = (value) => new TextEncoder().encode(value);
const svg = (fill, shape) => text(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="12" fill="#f8fafc"/>${shape.replace(/FILL/g, fill)}</svg>\n`);

// the made-up uploads: [{ upload, option }]
function exampleUploadList() {
	const file = (name, bytes, contentType) => ({ kind: 'file', name, fileList: [{ path: name, bytes, contentType }] });
	const folder = (name, fileList) => ({ kind: 'folder', name, fileList });
	return [
		{ key: 'logo', upload: file('logo.svg', svg('#0d9488', '<circle cx="32" cy="32" r="18" fill="FILL"/><circle cx="32" cy="32" r="8" fill="#f8fafc"/>'), 'image/svg+xml'), option: {} },
		{ key: 'notes', upload: file('meeting-notes.md', text('# Meeting, 2026-11-12\n\n- the new drive replaces the old one\n- groups instead of folders\n- the temporary pages for sending files\n'), 'text/markdown'), option: {} },
		{ key: 'budget', upload: file('budget-2026.csv', text('item,amount\nstorage,1.20\nrequests,0.35\ndownloads,2.10\n'), 'text/csv'), option: {} },
		{ key: 'plan', upload: file('secret-plan.md', text('# The plan\n\nNobody reads this without the password.\n'), 'text/markdown'), option: { cipherKey: 'aes-gcm-password', cipherParam: { password: PASSWORD } } },
		{
			key: 'site',
			upload: folder('site', [
				{ path: 'index.html', bytes: text('<!doctype html>\n<title>Site</title>\n<link rel="stylesheet" href="style.css">\n<h1>Hello</h1>\n'), contentType: 'text/html' },
				{ path: 'style.css', bytes: text('h1 { color: #2563eb; }\n'), contentType: 'text/css' },
				{ path: 'img', isDir: true },
			]),
			option: { folderMode: DRIVE_FOLDER_MODE_RAW },
		},
		{
			key: 'photos',
			upload: folder('photos-2026', [
				{ path: 'beach.svg', bytes: svg('#2563eb', '<path d="M8 44 Q20 34 32 44 T56 44 V56 H8 Z" fill="FILL"/><circle cx="46" cy="18" r="7" fill="#d97706"/>'), contentType: 'image/svg+xml' },
				{ path: 'mountain.svg', bytes: svg('#16a34a', '<path d="M6 54 L24 22 L34 38 L42 28 L58 54 Z" fill="FILL"/>'), contentType: 'image/svg+xml' },
			]),
			option: { folderMode: DRIVE_FOLDER_MODE_ZIP },
		},
		{
			key: 'diary',
			upload: folder('diary', [
				{ path: '2026-11-01.md', bytes: text('Cold morning. Started the new drive.\n'), contentType: 'text/markdown' },
				{ path: '2026-11-02.md', bytes: text('The groups work: one file in two groups.\n'), contentType: 'text/markdown' },
				{ path: 'drafts/idea.md', bytes: text('A page anyone with the link can download from.\n'), contentType: 'text/markdown' },
			]),
			option: { folderMode: DRIVE_FOLDER_MODE_CIPHER, cipherKey: 'folder-scramble-password', cipherParam: { password: PASSWORD } },
		},
		{ key: 'readme', upload: file('readme.txt', text('An upload in no group: the top of the drive shows it.\n'), 'text/plain'), option: {} },
	];
}

// key -> the members, in order: uploads by their example key, groups by theirs. "plans" is in
// "documents" and in "team": groups form a DAG, not a tree
const GROUP_LIST = [
	{ key: 'photos', name: 'Photos', description: 'pictures, one folder zipped', memberList: ['@photos', '@logo'] },
	{ key: 'plans', name: 'Plans', description: 'encrypted: the password is example-password', memberList: ['@plan', '@diary'] },
	{ key: 'documents', name: 'Documents', description: '', memberList: ['@notes', '@budget', 'plans'] },
	{ key: 'web', name: 'Web', description: 'a folder kept as it is', memberList: ['@site', '@logo'] },
	{ key: 'team', name: 'Shared with the team', description: 'what the team may download', memberList: ['plans', 'web'] },
];

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirObjectFrontend = path.join(DIR_PACKAGE, '.doc-page/object-frontend');
	const existing = fs.existsSync(dirObjectFrontend) ? fs.readdirSync(dirObjectFrontend).filter((name) => name.endsWith(`--${DRIVE_NAME}`)) : [];
	if (existing.length && argMap.force !== true) throw new Error(`the example drive exists (${existing.join(', ')}): --force makes it again`);
	for (const name of existing) fs.rmSync(path.join(dirObjectFrontend, name), { recursive: true, force: true });
	const api = pageApiOpen(reactDoc, DIR_PACKAGE, dirReactDoc);
	try {
		const created = await api.request('object-frontend/create', { docPageAlias: api.docPageAlias, typeId: 'asset-service.drive', name: DRIVE_NAME, description: 'made-up files and folders of the demonstration, gathered in groups' });
		const id = created.id;
		const assetCreate = async (input) => {
			const body = {
				id, kind: input.kind, ...(input.key ? { key: input.key } : {}), ...(input.name ? { name: input.name } : {}), partition: input.partition ?? PARTITION,
				lang: input.lang ?? (input.bytes ? '' : 'yaml'),
				...(input.bytes ? { dataBase64: Buffer.from(input.bytes).toString('base64'), contentType: input.contentType, fileExt: input.fileExt } : { text: input.text ?? reactDoc.yaml.stringify(input.data ?? {}) }),
				...(input.storagePreference ? { storagePreference: input.storagePreference } : {}),
			};
			try {
				const data = await api.request('object-frontend/asset/create', body);
				return { code: 0, message: '', data: { key: data.key, itemId: data.itemId } };
			} catch (error) {
				return { code: -1, message: String(error.message) };
			}
		};
		// the mode api as driveUploadRun asks it, over the routes; groups are written after the uploads
		const service = {
			assetCreate,
			assetRemove: async (key) => api.request('object-frontend/asset/remove', { id, key }).then(() => ({ code: 0, message: '' }), (error) => ({ code: -1, message: error.message })),
			assetWrite: async () => ({ code: -1, message: 'not used here' }),
			assetDataGet: () => ({ status: 'loading' }),
		};
		const cipherList = cipherSourceListRead();
		for (const cipher of cipherList) {
			const result = await assetCreate({ kind: 'cipher', key: cipher.id, name: cipher.name, lang: 'js', text: cipher.text });
			if (result.code !== 0) throw new Error(`the cipher ${cipher.id}: ${result.message}`);
		}
		const model = driveModelBuild(cipherList.map((cipher) => ({ key: cipher.id, kind: 'cipher', name: cipher.name, text: cipher.text })));
		const keyByExample = new Map();
		for (const { key, upload, option } of exampleUploadList()) {
			const result = await driveUploadRun(service, model, upload, { partition: PARTITION, timeUploaded: timeTextNow(), ...option }, (line) => process.stdout.write(`  ${upload.name}: ${line}\n`));
			if (result.code !== 0) throw new Error(`${upload.name}: ${result.message}`);
			keyByExample.set(key, result.data.key);
		}
		for (const group of GROUP_LIST) {
			const memberList = group.memberList.map((member) => (member.startsWith('@') ? keyByExample.get(member.slice(1)) : member));
			const result = await assetCreate({ kind: 'group', key: group.key, name: group.name, data: driveGroupDataBuild({ description: group.description, memberList }) });
			if (result.code !== 0) throw new Error(`the group ${group.name}: ${result.message}`);
		}
		process.stdout.write(`made frontend:${id} (${DRIVE_NAME}) with ${cipherList.length} ciphers, ${keyByExample.size} uploads and ${GROUP_LIST.length} groups\n`);
	} finally {
		api.close();
	}
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
