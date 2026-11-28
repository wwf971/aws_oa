// Makes the doc page of a deployment (doc/README.md#a-drive-in-the-cloud): a drive kept at the
// storage service of aws-utils for the person signed in, its temporary pages at the share service of
// this sub-project, and the account of the user pool. The values come from the config_gen.yaml the
// ensure scripts of the backends wrote.
//
// The page is made when it is needed and removed after, always under generated/ of this sub-project,
// which git ignores (site_page.py: the deploy scripts build it in generated/run-*/site-page;
// script-page/site-dev.mjs serves generated/site-page while it runs). It is the same page
// every time: the account and the drive are made with the ids recorded in this sub-project's
// config_gen.yaml (site_page), which the first run records. The data of every account is filed at
// the storage service under the id of the drive, so those ids are what must be kept, not a folder.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/page-create.mjs [--out DIR] [--aws-oa DIR] [--react-doc DIR]
//
//   --out DIR      the folder of the doc page, inside generated/ of this sub-project and holding no doc
//                  page yet (default generated/site-page); its name is the alias of the page in links
//                  (site-page, as the scripts name it)
//   --aws-oa DIR   the repository of the backends (default the one this folder is in): _0_auth_cognito,
//                  _5_doc_storage and _1_asset_service, each with its config_gen.yaml
import fs from 'node:fs';
import path from 'node:path';
import { DIR_PACKAGE, argMapRead, cipherSourceListRead, pageApiOpen, reactDocDirGet, reactDocLoad } from './page-script-util.mjs';

const POINT_ID = 'cloud';
const TYPE_DRIVE = 'asset-site.drive';
// the ids of the objects of the page, in the config_gen.yaml of this sub-project
const CONFIG_GEN_KEY_SITE = 'site_page';
// the one place a page of this sub-project is made: git ignores it (the root .gitignore of aws_oa)
const DIR_GENERATED = path.join(DIR_PACKAGE, 'generated');

// { file, configGen, idAccount, idDrive }: what the first run recorded, '' before it
function siteIdRead(yaml, dirAwsOa) {
	const file = path.join(dirAwsOa, '_1_asset_service', 'config_gen.yaml');
	const configGen = fs.existsSync(file) ? yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {} : {};
	const site = configGen[CONFIG_GEN_KEY_SITE] ?? {};
	return { file, configGen, idAccount: String(site.account_object_id ?? ''), idDrive: String(site.drive_object_id ?? '') };
}

function siteIdWrite(yaml, siteId, idAccount, idDrive) {
	const configGen = { ...siteId.configGen, [CONFIG_GEN_KEY_SITE]: { account_object_id: idAccount, drive_object_id: idDrive } };
	fs.writeFileSync(siteId.file, yaml.stringify(configGen));
}

function deployValueRead(yaml, dirAwsOa) {
	const genRead = (dirSub) => {
		const file = path.join(dirAwsOa, dirSub, 'config_gen.yaml');
		if (!fs.existsSync(file)) throw new Error(`${file} is not there: run ensure_architect.py of ${dirSub} first`);
		return yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {};
	};
	const auth = genRead('_0_auth_cognito').auth_provider ?? {};
	const value = {
		auth: { region: auth.region, userPoolId: auth.userPoolId, clientId: auth.clientId, accountApiUrl: auth.accountApiUrl },
		storageUrl: genRead('_5_doc_storage').doc_storage?.api_endpoint,
		shareUrl: genRead('_1_asset_service').share?.api_endpoint,
	};
	const missing = [...Object.entries(value.auth).filter(([, one]) => !one).map(([key]) => `auth_provider.${key}`), ...(value.storageUrl ? [] : ['doc_storage.api_endpoint']), ...(value.shareUrl ? [] : ['share.api_endpoint'])];
	if (missing.length) throw new Error(`missing in the config_gen.yaml of the backends: ${missing.join(', ')}`);
	return value;
}

const block = (object, mode, paramLineList) => ['<!--renderComp=ObjectFrontend-->', '```yaml', `object: frontend:${object}`, `mode: ${mode}`, ...(paramLineList ? ['param:', ...paramLineList] : []), '```'].join('\n');

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirOut = path.resolve(typeof argMap.out === 'string' ? argMap.out : path.join(DIR_GENERATED, 'site-page'));
	if (!dirOut.startsWith(DIR_GENERATED + path.sep)) throw new Error(`${dirOut}: the page is made inside ${DIR_GENERATED} only, which git ignores`);
	const dirMeta = path.join(dirOut, '.doc-page');
	if (fs.existsSync(dirMeta)) throw new Error(`${dirOut} holds a doc page already: name another folder, or remove it first`);
	const dirAwsOa = path.resolve(argMap['aws-oa'] ?? path.join(DIR_PACKAGE, '..'));
	const value = deployValueRead(reactDoc.yaml, dirAwsOa);
	const siteId = siteIdRead(reactDoc.yaml, dirAwsOa);
	const alias = path.basename(dirOut).replace(/[^a-z0-9-]/gi, '-').toLowerCase();
	fs.mkdirSync(dirMeta, { recursive: true });
	const packageDir = path.relative(dirMeta, DIR_PACKAGE).split(path.sep).join('/') || '.';
	fs.writeFileSync(path.join(dirMeta, 'entry.yaml'), [
		'# A doc page made by script-page/page-create.mjs of the package asset-service: it uses a deployment',
		'# of the backends of aws_oa (the storage service and the auth backend of aws-utils, the share service).',
		'docEntry:',
		'  title: Asset drive',
		`  homeDoc: ~${alias}/README.md`,
		'# the package bringing the drive (it needs aws-utils and cloud-dev-vis, found by their names)',
		'packageList:',
		`  - dir: ${JSON.stringify(packageDir)}`,
		'source:',
		'  - action: addFolder',
		`    alias: ${alias}`,
		'    path: ..',
		'    collect: recursive',
		'sidePanelById:',
		'  main:',
		'    tree:',
		`      - doc: ~${alias}/README.md`,
		'        text: Drive',
		`      - doc: ~${alias}/pages.md`,
		'        text: Temporary pages',
		`      - doc: ~${alias}/account.md`,
		'        text: Account',
		'',
	].join('\n'));
	fs.writeFileSync(path.join(dirMeta, 'type.yaml'), [
		'# The drive of this doc page: the drive of the package asset-service, what is uploaded kept at the',
		`# storage point ${POINT_ID} (asset-storage.yaml) for the person signed in, the ciphers in the folders of the page.`,
		'typeList:',
		`  - id: ${TYPE_DRIVE}`,
		'    label: Asset drive (cloud)',
		'    extendList: [asset-service.drive]',
		'    partitionList:',
		`      - { id: cloud, label: Cloud, description: "what the person signed in uploads, kept at the storage service", storagePoint: ${POINT_ID}, isDefault: true }`,
		'      - { id: local, label: This doc page, description: "the ciphers, in the folders of the doc page" }',
		'',
	].join('\n'));
	const storageFileWrite = (providerRef) => fs.writeFileSync(path.join(dirMeta, 'asset-storage.yaml'), [
		'# The storage points of this doc page (react-doc main/doc_page_impl_asset_storage.md#declaring-storage-points).',
		'storagePointList:',
		'  # the storage service of aws-utils, reached by the page itself as the person signed in to the auth provider.',
		'  # isNotifyEnabled: an upload made on another device shows at once (where the deployment of the',
		'  # storage service has its notification channel; without it the page asks as before)',
		`  - id: ${POINT_ID}`,
		'    type: aws-utils.remote',
		'    label: Cloud',
		`    config: { url: ${JSON.stringify(value.storageUrl)}, isNotifyEnabled: true }`,
		`    auth: { provider: ${JSON.stringify(providerRef)} }`,
		'',
	].join('\n'));
	storageFileWrite('frontend:0');
	const api = pageApiOpen(reactDoc, dirOut, dirReactDoc);
	try {
		// an object with the id recorded (the same object again), or a new one
		const objectCreate = async (typeId, name, description, metadata, id) => {
			const created = await api.request('object-frontend/create', { docPageAlias: api.docPageAlias, typeId, name, description, ...(id ? { id } : {}) });
			if (metadata) await api.request('object-frontend/meta/set', { id: created.id, metadata });
			return created.id;
		};
		const idAccount = await objectCreate('aws-utils.auth-cognito', 'Account', 'signs people in with the Cognito user pool of this deployment', { auth: value.auth }, siteId.idAccount);
		storageFileWrite(`frontend:${idAccount}`);
		const idDrive = await objectCreate(TYPE_DRIVE, 'Drive', 'what the person signed in uploads, in groups; the temporary pages published from it', {
			share: { url: value.shareUrl, authProvider: `frontend:${idAccount}` },
		}, siteId.idDrive);
		if (idAccount !== siteId.idAccount || idDrive !== siteId.idDrive) siteIdWrite(reactDoc.yaml, siteId, idAccount, idDrive);
		// the partition cloud bound to the storage point now (its partition.yaml), so the page reads
		// what the storage service keeps for it before anything is written
		await api.request('object-frontend/partition/create', { id: idDrive, partition: 'cloud', storagePoint: POINT_ID });
		for (const cipher of cipherSourceListRead()) {
			await api.request('object-frontend/asset/create', { id: idDrive, kind: 'cipher', key: cipher.id, name: cipher.name, lang: 'js', text: cipher.text, partition: 'local' });
		}
		fs.writeFileSync(path.join(dirOut, 'README.md'), [
			'# Asset Drive',
			'',
			'Your files and folders, kept at the storage service as the account signed in, gathered in groups. Sign in first; **Manage** (or the edit mode of the document) uploads, makes groups, orders them and removes. What is encrypted is encrypted in this page before it is sent, and decrypted in this page after it is read.',
			'',
			block(idAccount, 'session'),
			'',
			'## Groups',
			'',
			block(idDrive, 'groups'),
			'',
			'## Map',
			'',
			'Every group, from all of them at the top down to any one: a click zooms into a group.',
			'',
			block(idDrive, 'map', ['  height: 520']),
			'',
			'## A strong password',
			'',
			'For an upload encrypted with a password: the password is kept nowhere, so keep it yourself.',
			'',
			'<!--renderComp=PasswordGenerate-->',
			'```yaml',
			'length: 24',
			'count: 3',
			'```',
			'',
		].join('\n'));
		fs.writeFileSync(path.join(dirOut, 'pages.md'), [
			'# Temporary Pages',
			'',
			'A temporary page puts groups of your drive at a link of its own: anyone with the link can open it and download what those groups hold, without signing in, until you revoke it. Your files themselves are on the page [Drive](~' + alias + '/README.md); here, **New temporary page…** chooses the groups to publish and shows which files become public. Publishing needs an account with the role `asset-service`. What was uploaded encrypted stays encrypted: a reader needs its password.',
			'',
			block(idDrive, 'share'),
			'',
			'## The ciphers of the drive',
			'',
			block(idDrive, 'cipher'),
			'',
		].join('\n'));
		fs.writeFileSync(path.join(dirOut, 'account.md'), [
			'# Account',
			'',
			'Who is signed in, the password, the authenticator app.',
			'',
			block(idAccount, 'session'),
			'',
			'## Account admin',
			'',
			'The console of the account admin: an account holding the role `account-admin`, signed in above.',
			'',
			block(idAccount, 'admin'),
			'',
		].join('\n'));
		process.stdout.write(`made ${dirOut}: the account frontend:${idAccount}, the drive frontend:${idDrive}${siteId.idDrive ? '' : ` (recorded in ${siteId.file})`}\n`);
	} finally {
		api.close();
	}
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
