// Makes the doc page of the management center (doc_page_center_impl.md): one page where a person
// comes in (signs in, registers) and the account signed in manages what it keeps in the cloud. It
// brings together what the services of the remote backend of react-doc each have a portal for, and
// adds nothing of its own:
//
//   the portal Home      the page it opens with: the way in, then what the account keeps at each
//                        service, each opening its portal (the package remote-center of react-doc)
//   the portal Deploy    environments, deployments, builds, targets, who sees each, addresses
//   the portal Vault     vaults, doc pages (with their archive and trash), workspaces, snapshots
//   the portal Code      repositories, commits, parses, libraries
//   the portal Services  the service templates the account may use, its instances of them
//   documents            the same consoles as blocks, the asset storage of the page (a
//                        notebook kept at the storage service), the account of the person
//
// The values come from the config_gen.yaml the ensure scripts of the backends wrote (the user pool
// of _0_auth_cognito, the apis of _doc_page_deploy, _doc_page_vault, _doc_page_code,
// _doc_page_service and _doc_page_storage). The page is made when it is needed and removed after, under generated/ of
// this sub-project, which git ignores (/aws_utils/site_util.py builds it in
// generated/run-*/site-page; site-dev.mjs serves generated/site-page while it runs). It is the same
// page every time: its objects are made with the ids recorded in config_gen.yaml (site_page), which
// the first run records, so the addresses of its portals stay what they were.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/page-create.mjs [--out DIR] [--aws-oa DIR] [--react-doc DIR]
//
// The routes of react-doc's asset api are run in node by the helpers of the page scripts
// (/script-page/page-script-util.mjs), so the objects are made by the code
// the page uses, never by hand.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { argMapRead, pageApiOpen, reactDocDirGet, reactDocLoad } from '../../script-page/page-script-util.mjs';

const DIR_SUB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DIR_AWS_OA = path.resolve(DIR_SUB, '..');
const CONFIG_GEN_KEY_SITE = 'site_page';
const POINT_ID = 'cloud';
const TYPE_NOTEBOOK = 'center.notebook';
// the home of the center: the object the landing portal of the page belongs to (react-doc backend_remote/center)
const TYPE_CENTER = 'remote-center.center';
const PACKAGE_DIR_CENTER = 'backend_remote/center';
const PORTAL_NAME_HOME = 'home';
const PORTAL_NAME_SERVICE = 'manage';
// the services: where each is reached, the package bringing its portal, its object
const SERVICE_LIST = [
	{ key: 'deploy', sub: '_doc_page_deploy', configKey: 'doc_page_deploy', packageDir: 'backend_remote/deploy', type: 'remote-deploy.service', metadataKey: 'remoteDeploy', name: 'Deploy', doc: 'deploy.md', docText: 'Deployments', description: 'the deployment service: environments, deployments, builds, targets and their addresses' },
	{ key: 'vault', sub: '_doc_page_vault', configKey: 'doc_page_vault', packageDir: 'backend_remote/vault', type: 'remote-vault.service', metadataKey: 'remoteVault', name: 'Vault', doc: 'vault.md', docText: 'Vaults and doc pages', description: 'the vault service: vaults of doc pages and workspaces, their files and snapshots' },
	{ key: 'code', sub: '_doc_page_code', configKey: 'doc_page_code', packageDir: 'backend_remote/code', type: 'remote-code.service', metadataKey: 'remoteCode', name: 'Code', doc: 'code.md', docText: 'Code', description: 'the code service: git repositories, commits, parses and libraries' },
	{ key: 'service', sub: '_doc_page_service', configKey: 'doc_page_service', packageDir: 'backend_remote/service', type: 'remote-service.service', metadataKey: 'remoteService', name: 'Services', doc: 'service.md', docText: 'Services', description: 'the backend service subsystem: the service templates registered at this backend, and the instances the account holds of them' },
];
// what the home says of each service, in the order a person meets them: what a page shows first,
// then where it is placed, then what it is built from, then what runs for it. relation: how one
// relates to the next.
// factList: what of GET /account of the service a block says
const HOME_SERVICE_LIST = [
	{
		key: 'vault', label: 'Vaults', says: 'What a page shows: doc pages and workspaces as folders of files, with snapshots. A workspace is made from nothing, or of a template offered to you: Open, then Templates.',
		relation: 'a deployment names a workspace of a vault',
		factList: [{ key: 'vaultCount', label: 'Vaults' }, { key: 'docPageCount', label: 'Doc pages' }, { key: 'workspaceCount', label: 'Workspaces' }, { key: 'instanceCount', label: 'Made of templates' }, { key: 'size', label: 'Size', format: 'size' }],
	},
	{
		key: 'deploy', label: 'Deployments', says: 'A workspace built and placed where people open it, with who sees it. A product places deployments as an application for other people, with ways in of its own.',
		relation: 'an environment of a deployment chooses libraries of code',
		factList: [{ key: 'deploymentCount', label: 'Deployments' }, { key: 'productCount', label: 'Products' }, { key: 'environmentCount', label: 'Environments' }, { key: 'targetCount', label: 'Targets' }, { key: 'buildCount', label: 'Builds' }],
	},
	{
		key: 'code', label: 'Code', says: 'What a page is built from: git repositories, commits, parses, libraries.',
		relation: 'a page may rely on services, which the backend service subsystem keeps',
		factList: [{ key: 'repoCount', label: 'Repositories' }, { key: 'commitCount', label: 'Commits' }, { key: 'libraryCount', label: 'Libraries' }, { key: 'size', label: 'Size', format: 'size' }],
	},
	{
		key: 'service', label: 'Services', says: 'What runs for a page: service templates registered at this backend (a livestream channel), and the instances of them that are yours. A page names the template it relies on, never where the service runs.',
		relation: '',
		factList: [{ key: 'instanceCount', label: 'Instances' }],
	},
];
const CONSOLE_HEIGHT = 640;

function genRead(yaml, dirAwsOa, subName) {
	const file = path.join(dirAwsOa, subName, 'config_gen.yaml');
	if (!fs.existsSync(file)) throw new Error(`${file} is not there: run the ensure scripts of ${subName} first`);
	return yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {};
}

const block = (object, mode, paramLineList) => ['<!--renderComp=ObjectFrontend-->', '```yaml', `object: frontend:${object}`, `mode: ${mode}`, ...(paramLineList ? ['param:', ...paramLineList] : []), '```'].join('\n');

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirGenerated = path.join(DIR_SUB, 'generated');
	const dirOut = path.resolve(typeof argMap.out === 'string' ? argMap.out : path.join(dirGenerated, 'site-page'));
	if (!dirOut.startsWith(dirGenerated + path.sep)) throw new Error(`${dirOut}: the page is made inside ${dirGenerated} only, which git ignores`);
	const dirMeta = path.join(dirOut, '.doc-page');
	if (fs.existsSync(dirMeta)) throw new Error(`${dirOut} holds a doc page already: name another folder, or remove it first`);
	const dirAwsOa = path.resolve(argMap['aws-oa'] ?? DIR_AWS_OA);
	const auth = genRead(reactDoc.yaml, dirAwsOa, '_0_auth_cognito').auth_provider ?? {};
	const value = {
		auth: { region: auth.region, userPoolId: auth.userPoolId, clientId: auth.clientId, accountApiUrl: auth.accountApiUrl },
		storageUrl: genRead(reactDoc.yaml, dirAwsOa, '_doc_page_storage').doc_page_storage?.api_endpoint,
		urlByKey: {},
		ruleTextByKey: {},
	};
	// the identity providers a person may sign in through, when the pool has one ("Continue with Google")
	if (auth.federated) value.auth.federated = auth.federated;
	const missing = [...Object.entries(value.auth).filter(([, one]) => !one).map(([key]) => `_0_auth_cognito auth_provider.${key}`), ...(value.storageUrl ? [] : ['_doc_page_storage doc_page_storage.api_endpoint'])];
	for (const service of SERVICE_LIST) {
		const gen = genRead(reactDoc.yaml, dirAwsOa, service.sub)[service.configKey] ?? {};
		value.urlByKey[service.key] = gen.api_endpoint;
		// who the service serves when the page is made (the service says it itself; a console reads it there)
		value.ruleTextByKey[service.key] = (gen.access?.use ?? []).map((rule) => `\`${rule.role || 'any account'}\`${rule.isMfaRequired ? ' with MFA' : ''}`).join(', or ');
		if (!gen.api_endpoint) missing.push(`${service.sub} ${service.configKey}.api_endpoint`);
		if (!fs.existsSync(path.join(dirReactDoc, service.packageDir, 'doc-package.yaml'))) throw new Error(`${path.join(dirReactDoc, service.packageDir)} is no package of react-doc`);
	}
	if (!fs.existsSync(path.join(dirReactDoc, PACKAGE_DIR_CENTER, 'doc-package.yaml'))) throw new Error(`${path.join(dirReactDoc, PACKAGE_DIR_CENTER)} is no package of react-doc`);
	if (missing.length) throw new Error(`missing in the config_gen.yaml of the backends: ${missing.join(', ')}`);
	const fileGen = path.join(DIR_SUB, 'config_gen.yaml');
	const genSelf = fs.existsSync(fileGen) ? reactDoc.yaml.parse(fs.readFileSync(fileGen, 'utf-8')) ?? {} : {};
	const siteId = genSelf[CONFIG_GEN_KEY_SITE] ?? {};
	const alias = path.basename(dirOut).replace(/[^a-z0-9-]/gi, '-').toLowerCase();
	fs.mkdirSync(dirMeta, { recursive: true });
	const packageDirGet = (dir) => JSON.stringify(path.relative(dirMeta, path.join(dirReactDoc, dir)).split(path.sep).join('/'));
	// idByKey: the ids of the objects of the page, once they are made (the config naming them is written then)
	const entryWrite = (idByKey) => fs.writeFileSync(path.join(dirMeta, 'entry.yaml'), [
		'# A doc page made by script-page/page-create.mjs of the sub-project _doc_page_center: the',
		'# management center of a deployment of the remote backend of react-doc on aws.',
		'docEntry:',
		'  title: Management center',
		'  titleShort: Center',
		`  homeDoc: ~${alias}/README.md`,
		'# the packages of the services (each brings its portal and its console, and names the',
		'# packages it needs itself); remote-center: the home the page opens with; aws-utils: the auth',
		'# kind cognito, the storage type, the notebook',
		'packageList:',
		`  - dir: ${packageDirGet(PACKAGE_DIR_CENTER)}`,
		...SERVICE_LIST.map((service) => `  - dir: ${packageDirGet(service.packageDir)}`),
		'  - name: aws-utils',
		'source:',
		'  - action: addFolder',
		`    alias: ${alias}`,
		'    path: ..',
		'    collect: recursive',
		'sidePanelById:',
		'  main:',
		'    tree:',
		`      - doc: ~${alias}/README.md`,
		'        text: Management center',
		...SERVICE_LIST.flatMap((service) => [`      - doc: ~${alias}/${service.doc}`, `        text: ${service.docText}`]),
		`      - doc: ~${alias}/storage.md`,
		'        text: Asset storage',
		`      - doc: ~${alias}/account.md`,
		'        text: Account',
		...(idByKey ? [
			'config:',
			'  # the page opens with the home of the center: the way in, then what the account keeps',
			`  PortalDefault: frontend:${idByKey.center}/${PORTAL_NAME_HOME}`,
			'  # the way in of a target is a portal the type of the deployment service declares for every',
			'  # page: it has a page of its own at the edge, and is not offered here',
			'  PortalHiddenList:',
			`    - frontend:${idByKey.deploy}/gate`,
			'  # the home first in the switcher, then the services as a person meets them',
			'  PortalRankById:',
			`    frontend:${idByKey.center}/${PORTAL_NAME_HOME}: 0`,
			...HOME_SERVICE_LIST.map((service, index) => `    frontend:${idByKey[service.key]}/${PORTAL_NAME_SERVICE}: ${index + 1}`),
		] : []),
		'',
	].join('\n'));
	entryWrite(undefined);
	fs.writeFileSync(path.join(dirMeta, 'type.yaml'), [
		'# The notebook of this doc page: the notebook of the package aws-utils, with its partition',
		`# "cloud" held by the storage point ${POINT_ID} (asset-storage.yaml): what the asset storage keeps.`,
		'typeList:',
		`  - id: ${TYPE_NOTEBOOK}`,
		'    label: Notebook (cloud)',
		'    extendList: [aws-utils.notebook]',
		'    partitionList:',
		'      - { id: local, label: This doc page, description: "notes in the folders of the doc page" }',
		`      - { id: cloud, label: Cloud, description: "notes of the person signed in, kept at the storage service", storagePoint: ${POINT_ID}, isDefault: true }`,
		'',
	].join('\n'));
	const storageFileWrite = (providerRef) => fs.writeFileSync(path.join(dirMeta, 'asset-storage.yaml'), [
		'# The storage points of this doc page (react-doc main/doc_page_impl_asset_storage.md#declaring-storage-points).',
		'storagePointList:',
		'  # the storage service of aws-utils, reached by the page itself as the person signed in',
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
		const idByKey = {};
		idByKey.account = await objectCreate('aws-utils.auth-cognito', 'Account', 'signs people in with the Cognito user pool of this deployment', { auth: value.auth }, String(siteId.account_object_id ?? ''));
		storageFileWrite(`frontend:${idByKey.account}`);
		for (const service of SERVICE_LIST) {
			idByKey[service.key] = await objectCreate(service.type, service.name, service.description, {
				[service.metadataKey]: { url: value.urlByKey[service.key], authProvider: `frontend:${idByKey.account}` },
			}, String(siteId[`${service.key}_object_id`] ?? ''));
		}
		idByKey.notebook = await objectCreate(TYPE_NOTEBOOK, 'Notes', 'notes of the person signed in, kept at the storage service: what the asset storage of this page holds', null, String(siteId.notebook_object_id ?? ''));
		// the home of the center: which auth provider signs people in, which services it shows
		idByKey.center = await objectCreate(TYPE_CENTER, 'Home', 'the way in to the management center, and what the account signed in keeps at each service', {
			remoteCenter: {
				authProvider: `frontend:${idByKey.account}`,
				title: 'Management center',
				says: 'Your doc pages, workspaces and vaults in the cloud, and where they are placed.',
				accountDoc: `~${alias}/account.md`,
				serviceList: HOME_SERVICE_LIST.map((service) => {
					const spec = SERVICE_LIST.find((one) => one.key === service.key);
					return { ...service, object: `frontend:${idByKey[service.key]}`, metadataKey: spec.metadataKey, portal: PORTAL_NAME_SERVICE };
				}),
			},
		}, String(siteId.center_object_id ?? ''));
		const siteIdNext = Object.fromEntries(Object.entries(idByKey).map(([key, id]) => [`${key}_object_id`, id]));
		if (JSON.stringify(siteIdNext) !== JSON.stringify(siteId)) fs.writeFileSync(fileGen, reactDoc.yaml.stringify({ ...genSelf, [CONFIG_GEN_KEY_SITE]: siteIdNext }));
		entryWrite(idByKey);
		const session = block(idByKey.account, 'session');
		fs.writeFileSync(path.join(dirOut, 'README.md'), [
			'# Management center',
			'',
			'What an account keeps in the cloud, in one place. The page opens with its **Home**: there a person signs in or registers, and, signed in, sees what the account keeps at each service. The same home stands here as a block:',
			'',
			block(idByKey.center, 'home'),
			'',
			'## What is here',
			'',
			'<!--renderComp=DiagramText-->',
			'```text',
			'Code            what a page is built from      repositories, commits, parses, libraries',
			'  │ an environment chooses libraries',
			'Vaults          what a page shows              doc pages (archive, trash), workspaces, snapshots',
			'  │ a deployment names a workspace',
			'Deployments     the two put together           environments, deployments, builds,',
			'                                               targets, who sees each, their addresses',
			'Services        what runs for a page           service templates registered at the backend,',
			'                                               the instances of them that are yours',
			'Asset storage   what the objects of a page     partitions kept at the storage service',
			'                keep outside its folders',
			'```',
			'',
			'Each of the services is a **portal** of this page, an app in the whole window: a block of the home opens it, and so does the switcher at the top left (**Home**, **Vault**, **Deploy**, **Code**, **Services**). The same consoles stand in the documents listed at the left, as blocks.',
			'',
			'## Who is served',
			'',
			'Each service says who it serves, by rules the deployment sets in one place (its shared config): a role an account holds, with or without a session that passed MFA. When this page was made:',
			'',
			...SERVICE_LIST.map((service) => `- **${service.docText}**: ${value.ruleTextByKey[service.key] || 'any account'}`),
			'',
			'An account that registered by itself is given the roles the deployment names for it; an account admin gives any other role on the page **Account**. A service that does not serve the account says why in its block of the home, and what to do.',
			'',
			...SERVICE_LIST.map((service) => `- [${service.docText}](./${service.doc})`),
			'- [Asset storage](./storage.md)',
			'- [Account](./account.md)',
			'',
		].join('\n'));
		const saysByKey = {
			deploy: 'A workspace of a vault, built under an environment and placed at targets. For each deployment: **who sees it** (anybody, anybody signed in, the people listed, only you), which is kept apart from who edits it (nobody at a static site: what it shows is edited in the vault); which portals it shows; its builds; where it is placed. **Addresses** lists every address the backend generated, of your targets and of the backend itself, and gives one a name of a domain.',
			vault: 'Vaults, and in them doc pages and workspaces as folders of files, with snapshots. A doc page is filed in use, in the **archive** (kept, its files not changed) or in the **trash** (restored, or removed for good); it may be mounted by any number of workspaces.',
			code: 'Git repositories added by their url, commits taken out of them, parses of what a commit declares, and the libraries an environment of a deployment chooses from.',
			service: 'The backend services a page relies on: the service templates registered at this backend that the account may use (each says its apis, its settings, and whether an account may hold several instances), and the instances of them that are yours, each with its settings, its state and its health. A doc page names the template it relies on; the subsystem carries every call to the service that answers it.',
		};
		for (const service of SERVICE_LIST) {
			fs.writeFileSync(path.join(dirOut, service.doc), [
				`# ${service.docText}`,
				'',
				saysByKey[service.key],
				'',
				`The same console is the portal **${service.name}** of this page, in the whole window.`,
				'',
				block(idByKey[service.key], 'console', [`  height: ${CONSOLE_HEIGHT}`]),
				'',
			].join('\n'));
		}
		fs.writeFileSync(path.join(dirOut, 'storage.md'), [
			'# Asset storage',
			'',
			`This page has one **storage point**, \`${POINT_ID}\`: the storage service of the deployment, reached by the page itself as the person signed in. A partition of a frontend object bound to it is kept there instead of in the folders of the page, so it is yours on every machine. The notebook below is one: its partition **Cloud** is held by the point.`,
			'',
			session,
			'',
			block(idByKey.notebook, 'notes', ['  partition: cloud']),
			'',
			'## Managing it',
			'',
			'The storage is managed in the settings panel of the page (the gear at the top right):',
			'',
			'- **Asset service**, group **Storage points**: the points of the page with their type, their state and what each holds; the partitions bound to a point with their items, their size and **Compact**; the account and the space at the storage service, with the partitions no object names any more (restore, or remove for good).',
			'- **Frontend objects**, an object, **Partitions**: the storage point of each partition; **Storage…** moves a partition to a point and back, with or without keeping a copy; **Copy…** copies the items of one partition into another.',
			'',
			'What the point told this tab of changes made elsewhere (another tab, another device), and what the page did with each:',
			'',
			block(idByKey.notebook, 'changes', ['  partition: cloud']),
			'',
		].join('\n'));
		fs.writeFileSync(path.join(dirOut, 'account.md'), [
			'# Account',
			'',
			'Who is signed in, the password, the authenticator app, the identities the account signs in with.',
			'',
			session,
			'',
			'## Account admin',
			'',
			'The console of the account admin: an account holding the role `account-admin`, signed in above. It issues accounts and gives an account its roles.',
			'',
			block(idByKey.account, 'admin'),
			'',
		].join('\n'));
		process.stdout.write(`made ${dirOut}: the home frontend:${idByKey.center}, the account frontend:${idByKey.account}, the services ${SERVICE_LIST.map((service) => `frontend:${idByKey[service.key]}`).join(', ')}, the notebook frontend:${idByKey.notebook}\n`);
	} finally {
		api.close();
	}
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
