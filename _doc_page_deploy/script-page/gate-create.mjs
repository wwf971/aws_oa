// Makes the page of the way in of the deployment service (doc_page_deploy_impl.md#the-way-in): what
// the edge answers at {target}/__gate/ to a visitor of a target that not everybody sees. It is a doc
// page of react-doc whose address opens one portal, Way in, of the deployment service object
// (the package remote-deploy): it signs the visitor in with the user pool of _0_auth_cognito, asks
// the deployment service for a token of the target, keeps it as a cookie, and goes back.
//
// The page is made when it is needed and removed after, under generated/ of this sub-project
// (ensure_frontend.py builds it as a folder and puts it below _system/gate/ of the edge bucket). Its
// two objects are made with the ids recorded in config_gen.yaml (gate_page).
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/gate-create.mjs --out DIR [--aws-oa DIR] [--react-doc DIR]
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { argMapRead, pageApiOpen, reactDocDirGet, reactDocLoad } from '../../_doc_page_asset/script-page/page-script-util.mjs';

const DIR_SUB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DIR_AWS_OA = path.resolve(DIR_SUB, '..');
const CONFIG_KEY = 'doc_page_deploy';
const CONFIG_GEN_KEY_GATE = 'gate_page';
const PACKAGE_DIR = 'backend_remote/deploy';

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirGenerated = path.join(DIR_SUB, 'generated');
	if (typeof argMap.out !== 'string') throw new Error('--out DIR: the folder the page is made in');
	const dirOut = path.resolve(argMap.out);
	if (!dirOut.startsWith(dirGenerated + path.sep)) throw new Error(`${dirOut}: the page is made inside ${dirGenerated} only, which git ignores`);
	const dirMeta = path.join(dirOut, '.doc-page');
	if (fs.existsSync(dirMeta)) throw new Error(`${dirOut} holds a doc page already: name another folder, or remove it first`);
	const dirAwsOa = path.resolve(argMap['aws-oa'] ?? DIR_AWS_OA);
	const genRead = (subName) => {
		const file = path.join(dirAwsOa, subName, 'config_gen.yaml');
		if (!fs.existsSync(file)) throw new Error(`${file} is not there: run ensure_architect.py of ${subName} first`);
		return { file, value: reactDoc.yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {} };
	};
	const gen = genRead('_doc_page_deploy');
	const auth = genRead('_0_auth_cognito').value.auth_provider ?? {};
	const authValue = { region: auth.region, userPoolId: auth.userPoolId, clientId: auth.clientId, accountApiUrl: auth.accountApiUrl };
	const url = gen.value[CONFIG_KEY]?.api_endpoint;
	const missing = [...Object.entries(authValue).filter(([, one]) => !one).map(([key]) => `auth_provider.${key}`), ...(url ? [] : [`${CONFIG_KEY}.api_endpoint`])];
	if (missing.length) throw new Error(`missing in the config_gen.yaml of the backends: ${missing.join(', ')}`);
	const gateId = gen.value[CONFIG_GEN_KEY_GATE] ?? {};
	const alias = path.basename(dirOut).replace(/[^a-z0-9-]/gi, '-').toLowerCase();
	const dirPackage = path.join(dirReactDoc, PACKAGE_DIR);
	if (!fs.existsSync(path.join(dirPackage, 'doc-package.yaml'))) throw new Error(`${dirPackage} is no package of react-doc`);
	fs.mkdirSync(dirMeta, { recursive: true });
	const entryWrite = (idService) => fs.writeFileSync(path.join(dirMeta, 'entry.yaml'), [
		'# A doc page made by script-page/gate-create.mjs of the sub-project _doc_page_deploy: the way in of',
		'# a target of the deployment service that not everybody sees.',
		'docEntry:',
		'  title: Sign in',
		`  homeDoc: ~${alias}/README.md`,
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
		'        text: Sign in',
		...(idService ? [
			'# the address of the page opens the way in, and nothing else of the page is offered: the portal',
			'# that manages the service and the documents are hidden, and no switcher is drawn',
			'config:',
			`  PortalDefault: frontend:${idService}/gate`,
			'  PortalSwitcherIsOn: false',
			'  PortalHiddenList:',
			`    - frontend:${idService}/manage`,
		] : []),
		'',
	].join('\n'));
	entryWrite('');
	const api = pageApiOpen(reactDoc, dirOut, dirReactDoc);
	try {
		const objectCreate = async (typeId, name, description, metadata, id) => {
			const created = await api.request('object-frontend/create', { docPageAlias: api.docPageAlias, typeId, name, description, ...(id ? { id } : {}) });
			await api.request('object-frontend/meta/set', { id: created.id, metadata });
			return created.id;
		};
		const idAccount = await objectCreate('aws-utils.auth-cognito', 'Account', 'signs people in with the Cognito user pool of this deployment', { auth: authValue }, String(gateId.account_object_id ?? ''));
		const idService = await objectCreate('remote-deploy.service', 'Deploy', 'the deployment service whose targets this page is the way in of', {
			remoteDeploy: { url, authProvider: `frontend:${idAccount}` },
		}, String(gateId.service_object_id ?? ''));
		if (idAccount !== gateId.account_object_id || idService !== gateId.service_object_id) {
			fs.writeFileSync(gen.file, reactDoc.yaml.stringify({ ...gen.value, [CONFIG_GEN_KEY_GATE]: { account_object_id: idAccount, service_object_id: idService } }));
		}
		entryWrite(idService);
		fs.writeFileSync(path.join(dirOut, 'README.md'), [
			'# Sign in',
			'',
			'This site is not open to everybody. Sign in to see whether it is open to you.',
			'',
			['<!--renderComp=ObjectFrontend-->', '```yaml', `object: frontend:${idService}`, 'mode: gate', '```'].join('\n'),
			'',
		].join('\n'));
		process.stdout.write(`made ${dirOut}: the account frontend:${idAccount}, the service frontend:${idService} (portal frontend:${idService}/gate)\n`);
	} finally {
		api.close();
	}
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
