// Makes the doc page of a CV workspace: the page a template is made of, whose instances are each
// person's own place for their application documents
// (@react-doc/backend_remote/template/doc/README.md#a-walk-through-a-cv-workspace). It uses the
// package cv (its sheets, its Desk) and keeps nothing of the package's own doc page but its
// example data:
//
//   entry                 the packages cv and aws-utils, by name
//   documents             Start: sign in, then open the Desk
//   object Account        the auth provider of this deployment (the user pool)
//   storage point cloud   the storage service of this deployment, reached as the person signed in
//   object Profile        partition example: the made-up person, as files (copied into every
//   object Documents        instance of a template); partition real ("My data"): bound to the
//                           storage point, so it holds nothing here and starts empty in an instance,
//                           at a space of its own
//
// The two objects are the ones of the package (the same ids: the example documents name the
// profile by its id), copied with their entry and their partition example ONLY: the partitions
// real and playground of the package folder are a person's own data and are never read here.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/template-cv-page.mjs --out DIR --cv DIR [--aws-oa DIR] [--react-doc DIR]
//
//   --out   the folder of the page: inside generated/ of this sub-project, which git ignores
//   --cv    the folder of the package cv (it holds doc-package.yaml)
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { argMapRead, pageApiOpen, reactDocDirGet, reactDocLoad } from '../../_doc_page_asset/script-page/page-script-util.mjs';

const DIR_SUB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DIR_AWS_OA = path.resolve(DIR_SUB, '..');
const ALIAS = 'cv-space';
const POINT_ID = 'cloud';
const STORAGE_TYPE = 'aws-utils.remote';
// the partition of both objects that is each person's own (the package cv calls it "My data")
const PARTITION_OWN = 'real';
// the partition whose items are files: what every instance has alike
const PARTITION_SHARED = 'example';
const OBJECT_DIR = '.doc-page/object-frontend';

function genRead(yaml, dirAwsOa, subName) {
	const file = path.join(dirAwsOa, subName, 'config_gen.yaml');
	if (!fs.existsSync(file)) throw new Error(`${file} is not there: run the ensure scripts of ${subName} first`);
	return yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {};
}

// an object folder of the package copied: object.yaml, its entry asset, and the one partition of
// files. nothing else of the folder is opened
function objectCopy(yaml, dirFrom, dirTo) {
	const meta = yaml.parse(fs.readFileSync(path.join(dirFrom, 'object.yaml'), 'utf-8'));
	fs.mkdirSync(path.join(dirTo, 'item'), { recursive: true });
	fs.copyFileSync(path.join(dirFrom, 'object.yaml'), path.join(dirTo, 'object.yaml'));
	const entryDir = fs.readdirSync(path.join(dirFrom, 'item')).find((name) => name.split('--')[0] === meta.entry);
	if (!entryDir) throw new Error(`${dirFrom}: its entry asset ${meta.entry} is not there`);
	for (const name of [entryDir, PARTITION_SHARED]) {
		const from = path.join(dirFrom, 'item', name);
		if (fs.existsSync(from)) fs.cpSync(from, path.join(dirTo, 'item', name), { recursive: true, filter: (file) => !path.basename(file).startsWith('.') });
	}
	// the type of the object, from the head of its entry asset
	const item = yaml.parse(fs.readFileSync(path.join(dirFrom, 'item', entryDir, 'item.yaml'), 'utf-8'));
	const head = yaml.parse(fs.readFileSync(path.join(dirFrom, 'item', entryDir, `${item.versionIdHead}.${item.fileExt || 'yaml'}`), 'utf-8'));
	return { id: String(meta.id), typeId: String(head.type), name: String(head.name) };
}

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirGenerated = path.join(DIR_SUB, 'generated');
	if (typeof argMap.out !== 'string' || typeof argMap.cv !== 'string') throw new Error('give --out DIR (inside generated/) and --cv DIR (the package cv)');
	const dirOut = path.resolve(argMap.out);
	if (!dirOut.startsWith(dirGenerated + path.sep)) throw new Error(`${dirOut}: the page is made inside ${dirGenerated} only, which git ignores`);
	const dirMeta = path.join(dirOut, '.doc-page');
	if (fs.existsSync(dirMeta)) throw new Error(`${dirOut} holds a doc page already: name another folder, or remove it first`);
	const dirCv = path.resolve(argMap.cv);
	if (!fs.existsSync(path.join(dirCv, 'doc-package.yaml')) || reactDoc.yaml.parse(fs.readFileSync(path.join(dirCv, 'doc-package.yaml'), 'utf-8'))?.name !== 'cv') throw new Error(`${dirCv} is not the package cv`);
	const dirAwsOa = path.resolve(argMap['aws-oa'] ?? DIR_AWS_OA);
	const provider = genRead(reactDoc.yaml, dirAwsOa, '_0_auth_cognito').auth_provider ?? {};
	const auth = { region: provider.region, userPoolId: provider.userPoolId, clientId: provider.clientId, accountApiUrl: provider.accountApiUrl };
	if (provider.federated) auth.federated = provider.federated;
	const storageUrl = genRead(reactDoc.yaml, dirAwsOa, '_doc_page_storage').doc_page_storage?.api_endpoint;
	const missing = [...Object.entries(auth).filter(([, one]) => !one).map(([key]) => `_0_auth_cognito auth_provider.${key}`), ...(storageUrl ? [] : ['_doc_page_storage doc_page_storage.api_endpoint'])];
	if (missing.length) throw new Error(`missing in the config_gen.yaml of the backends: ${missing.join(', ')}`);

	fs.mkdirSync(dirMeta, { recursive: true });
	// the entry names the package cv once the objects are made: the helper that makes the auth
	// provider finds the packages of react-doc only
	const entryWrite = (isWhole) => fs.writeFileSync(path.join(dirMeta, 'entry.yaml'), [
		'# The entry of a CV workspace page: the documents of a person, drawn by the package cv, with',
		'# their own data kept at the storage point cloud (asset-storage.yaml).',
		'docEntry:',
		'  title: CV workspace',
		'  titleShort: CV',
		`  homeDoc: ~${ALIAS}/start.md`,
		'packageList:',
		...(isWhole ? ['  - name: cv'] : []),
		'  - name: aws-utils',
		'source:',
		'  - action: addFolder',
		`    alias: ${ALIAS}`,
		'    path: ..',
		'    collect: recursive',
		'sidePanelById:',
		'  main:',
		'    tree:',
		`      - doc: ~${ALIAS}/start.md`,
		'        text: Start',
		'',
	].join('\n'));
	entryWrite(false);
	const storageFileWrite = (providerRef) => fs.writeFileSync(path.join(dirMeta, 'asset-storage.yaml'), [
		'# The storage points of this doc page (react-doc main/doc_page_impl_asset_storage.md#declaring-storage-points).',
		'# The partition "real" (My data) of the objects Profile and Documents is bound to the point below:',
		'# what a person writes there is kept at the storage service, in a space of their account.',
		'storagePointList:',
		`  - id: ${POINT_ID}`,
		`    type: ${STORAGE_TYPE}`,
		'    label: Cloud',
		`    config: { url: ${JSON.stringify(storageUrl)} }`,
		`    auth: { provider: ${JSON.stringify(providerRef)} }`,
		'',
	].join('\n'));
	storageFileWrite('frontend:0');
	const api = pageApiOpen(reactDoc, dirOut, dirReactDoc);
	let accountId = '';
	try {
		const created = await api.request('object-frontend/create', { docPageAlias: api.docPageAlias, typeId: 'aws-utils.auth-cognito', name: 'Account', description: 'signs people in with the user pool of this deployment' });
		await api.request('object-frontend/meta/set', { id: created.id, metadata: { auth } });
		accountId = created.id;
	} finally {
		api.close();
	}
	storageFileWrite(`frontend:${accountId}`);
	const objectList = [];
	for (const name of fs.readdirSync(path.join(dirCv, OBJECT_DIR))) {
		const dirFrom = path.join(dirCv, OBJECT_DIR, name);
		if (!fs.existsSync(path.join(dirFrom, 'object.yaml'))) continue;
		const object = objectCopy(reactDoc.yaml, dirFrom, path.join(dirOut, OBJECT_DIR, name));
		// its own partition, bound to the storage point: all its folder holds is the bind
		const dirOwn = path.join(dirOut, OBJECT_DIR, name, 'item', PARTITION_OWN);
		fs.mkdirSync(dirOwn, { recursive: true });
		fs.writeFileSync(path.join(dirOwn, 'partition.yaml'), [
			`storagePoint: ${POINT_ID}`, `storageType: ${STORAGE_TYPE}`, `owner: { ref: frontend:${object.id}, typeId: ${object.typeId} }`, `partition: ${PARTITION_OWN}`, '',
		].join('\n'));
		objectList.push(object);
	}
	const documents = objectList.find((one) => one.typeId === 'cv.jp');
	const profile = objectList.find((one) => one.typeId === 'cv.profile');
	if (!documents || !profile) throw new Error(`${dirCv}: its objects of the types cv.jp and cv.profile were not found`);
	entryWrite(true);
	fs.writeFileSync(path.join(dirOut, 'start.md'), [
		'# Your CV workspace',
		'',
		'A place for your application documents: a Japanese-style CV (履歴書) and a work experience (職務経歴書), drawn from one profile that you fill in once.',
		'',
		'## 1. Sign in',
		'',
		'What you write is kept for your account, at the storage of this workspace. Sign in with the account you made this workspace with:',
		'',
		'<!--renderComp=ObjectFrontend-->', '```yaml', `object: frontend:${accountId}`, 'mode: session', '```',
		'',
		'## 2. Open the Desk',
		'',
		'The switcher at the top left of the page opens the **Desk**: every document, form and profile of this workspace, filed in cabinets.',
		'',
		'- **Example** holds a made-up person with two CVs and a work experience, and the standard forms. It is the same in every workspace made of this template, and is not changed here.',
		'- **My data** is yours alone. **New document** makes a document there, from a standard form or from one of the examples: choose the cabinet **My data** when it asks where.',
		'',
		'A document reads the profile of its own cabinet, so the profile of **My data** starts empty: fill it in once, and every document of yours reads it.',
		'',
		'## What is kept where',
		'',
		'| | kept | whose |',
		'| --- | --- | --- |',
		'| the forms and the examples | with this page, as files | the same for everybody who made a workspace of this template |',
		'| your profile and your documents | at the storage point **Cloud**, in a space of this workspace | yours alone |',
		'',
	].join('\n'));
	process.stdout.write(`made ${dirOut}: the account frontend:${accountId}, ${objectList.map((one) => `${one.name} frontend:${one.id} (${one.typeId})`).join(', ')}; the partition ${PARTITION_OWN} of both is bound to the storage point ${POINT_ID}\n`);
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
