// Makes the doc page of a deployment of the code service (remote_code_impl.md#the-portal): the
// portal Code of the service, signed in with the user pool of _0_auth_cognito, and the account of
// the person (its session, its authenticator app, the console of an account admin). The values
// come from the config_gen.yaml the ensure scripts of the backends wrote.
//
// The page is made when it is needed and removed after, always under generated/ of this
// sub-project, which git ignores (site_page.py: the deploy scripts build it in
// generated/run-*/site-page; script-page/site-dev.mjs serves generated/site-page while it runs).
// It is the same page every time: its two objects are made with the ids recorded in this
// sub-project's config_gen.yaml (site_page), which the first run records, so the address of the
// portal (…?portal=frontend:{id}/manage) stays what it was.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/page-create.mjs [--out DIR] [--aws-oa DIR] [--react-doc DIR]
//
//   --out DIR      the folder of the doc page, inside generated/ of this sub-project and holding no doc
//                  page yet (default generated/site-page)
//   --aws-oa DIR   the repository of the backends (default the one this folder is in)
//
// The routes of react-doc's asset api are run in node by the helpers of the asset service's page
// scripts (/_1_asset_service/script-page/page-script-util.mjs), so the objects are made by the code
// the page uses, never by hand.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { argMapRead, pageApiOpen, reactDocDirGet, reactDocLoad } from '../../_1_asset_service/script-page/page-script-util.mjs';

const DIR_SUB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
// the one place a page of this sub-project is made: git ignores it (the root .gitignore of aws_oa)
const DIR_GENERATED = path.join(DIR_SUB, 'generated');
const SUB_NAME = '_6_remote_code';
const CONFIG_GEN_KEY_SITE = 'site_page';
const TYPE_SERVICE = 'remote-code.service';
const PORTAL_NAME = 'manage';

function genRead(yaml, dirAwsOa, dirSub) {
	const file = path.join(dirAwsOa, dirSub, 'config_gen.yaml');
	if (!fs.existsSync(file)) throw new Error(`${file} is not there: run ensure_architect.py of ${dirSub} first`);
	return { file, value: yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {} };
}

function deployValueRead(yaml, dirAwsOa) {
	const auth = genRead(yaml, dirAwsOa, '_0_auth_cognito').value.auth_provider ?? {};
	const value = {
		auth: { region: auth.region, userPoolId: auth.userPoolId, clientId: auth.clientId, accountApiUrl: auth.accountApiUrl },
		codeUrl: genRead(yaml, dirAwsOa, SUB_NAME).value.remote_code?.api_endpoint,
		role: genRead(yaml, dirAwsOa, SUB_NAME).value.remote_code?.role_access ?? '',
	};
	const missing = [...Object.entries(value.auth).filter(([, one]) => !one).map(([key]) => `auth_provider.${key}`), ...(value.codeUrl ? [] : ['remote_code.api_endpoint'])];
	if (missing.length) throw new Error(`missing in the config_gen.yaml of the backends: ${missing.join(', ')}`);
	return value;
}

const block = (object, mode) => ['<!--renderComp=ObjectFrontend-->', '```yaml', `object: frontend:${object}`, `mode: ${mode}`, '```'].join('\n');

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirOut = path.resolve(typeof argMap.out === 'string' ? argMap.out : path.join(DIR_GENERATED, 'site-page'));
	if (!dirOut.startsWith(DIR_GENERATED + path.sep)) throw new Error(`${dirOut}: the page is made inside ${DIR_GENERATED} only, which git ignores`);
	const dirMeta = path.join(dirOut, '.doc-page');
	if (fs.existsSync(dirMeta)) throw new Error(`${dirOut} holds a doc page already: name another folder, or remove it first`);
	const dirAwsOa = path.resolve(argMap['aws-oa'] ?? path.join(DIR_SUB, '..'));
	const value = deployValueRead(reactDoc.yaml, dirAwsOa);
	const gen = genRead(reactDoc.yaml, dirAwsOa, SUB_NAME);
	const site = gen.value[CONFIG_GEN_KEY_SITE] ?? {};
	const siteId = { idAccount: String(site.account_object_id ?? ''), idService: String(site.service_object_id ?? '') };
	const alias = path.basename(dirOut).replace(/[^a-z0-9-]/gi, '-').toLowerCase();
	// the package bringing the portal: the contract side of the code service, in react-doc
	const dirPackage = path.join(dirReactDoc, 'backend_remote', 'code');
	if (!fs.existsSync(path.join(dirPackage, 'doc-package.yaml'))) throw new Error(`${dirPackage} is not the package remote-code`);
	fs.mkdirSync(dirMeta, { recursive: true });
	const entryWrite = (idService) => fs.writeFileSync(path.join(dirMeta, 'entry.yaml'), [
		'# A doc page made by script-page/page-create.mjs of the sub-project _6_remote_code: the portal of a',
		'# deployment of the code service of aws_oa, signed in with the user pool of _0_auth_cognito.',
		'docEntry:',
		'  title: Code service',
		`  homeDoc: ~${alias}/README.md`,
		'# remote-code: the portal and the console (it needs cloud-dev-vis, found by its name);',
		'# aws-utils: the auth kind cognito, with the session and the account console of its provider',
		'packageList:',
		`  - dir: ${JSON.stringify(path.relative(dirMeta, dirPackage).split(path.sep).join('/'))}`,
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
		'        text: Code service',
		`      - doc: ~${alias}/account.md`,
		'        text: Account',
		...(idService ? [
			'# the address of the site opens the portal; a link to a document still opens the document',
			'config:',
			`  PortalDefault: frontend:${idService}/${PORTAL_NAME}`,
		] : []),
		'',
	].join('\n'));
	entryWrite('');
	const api = pageApiOpen(reactDoc, dirOut, dirReactDoc);
	try {
		// an object with the id recorded (the same object again), or a new one
		const objectCreate = async (typeId, name, description, metadata, id) => {
			const created = await api.request('object-frontend/create', { docPageAlias: api.docPageAlias, typeId, name, description, ...(id ? { id } : {}) });
			await api.request('object-frontend/meta/set', { id: created.id, metadata });
			return created.id;
		};
		const idAccount = await objectCreate('aws-utils.auth-cognito', 'Account', 'signs people in with the Cognito user pool of this deployment', { auth: value.auth }, siteId.idAccount);
		const idService = await objectCreate(TYPE_SERVICE, 'Code', 'the code service of this deployment: git repositories, commits, parses and libraries', {
			remoteCode: { url: value.codeUrl, authProvider: `frontend:${idAccount}` },
		}, siteId.idService);
		if (idAccount !== siteId.idAccount || idService !== siteId.idService) {
			fs.writeFileSync(gen.file, reactDoc.yaml.stringify({ ...gen.value, [CONFIG_GEN_KEY_SITE]: { account_object_id: idAccount, service_object_id: idService } }));
		}
		entryWrite(idService);
		fs.writeFileSync(path.join(dirOut, 'README.md'), [
			'# Code Service',
			'',
			`The git repositories, commits, parses and libraries the account signed in keeps at the code service. The service is used by an account holding the role \`${value.role}\`, with a session that passed MFA: sign in below, and turn on an authenticator app on the page **Account** when the account has none.`,
			'',
			block(idAccount, 'session'),
			'',
			'## Console',
			'',
			'The same console is the portal **Code** of this page, in the whole window: the switcher at the top left opens it.',
			'',
			block(idService, 'console'),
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
			`The console of the account admin: an account holding the role \`account-admin\`, signed in above. It gives an account the role \`${value.role}\`.`,
			'',
			block(idAccount, 'admin'),
			'',
		].join('\n'));
		process.stdout.write(`made ${dirOut}: the account frontend:${idAccount}, the code service frontend:${idService} (portal frontend:${idService}/${PORTAL_NAME})\n`);
	} finally {
		api.close();
	}
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
