// Makes the doc page of a deployment of a service of react-doc's remote backend: the portal of the
// service, signed in with the user pool of _0_auth_cognito, and the account of the person (its
// session, its authenticator app, the console of an account admin). The same for every such
// service (the code service of _doc_page_code, the vault service of _doc_page_vault): the
// script-page/page-create.mjs of a sub-project only says which service it is.
//
//   portalPageCreate({
//     dirSub              the folder of the sub-project
//     subName             its folder name: where its config_gen.yaml is read
//     configKey           its key in config_gen.yaml (doc_page_code): api_endpoint, access below it
//     packageDir          the folder of the package bringing the portal, relative to react-doc
//     typeService         the type of the service object (remote-code.service)
//     metadataKey         the key of its metadata naming the service (remoteCode: { url, authProvider })
//     portalName          the portal the address of the site opens (manage)
//     title               the title of the page, and of its first document
//     objectName, objectDescription   the service object
//     saysBuild(role)     the paragraph under the title
//     portalLabel         how the page calls the portal (Code)
//     portalHiddenNameList   portals of the service object this page does not offer (the type of
//                            the object declares them for every page: gate, the way in of a target)
//   })
//
// The values come from the config_gen.yaml the ensure scripts of the backends wrote. The page is
// made when it is needed and removed after, always under generated/ of the sub-project, which git
// ignores (/aws_utils/site_util.py builds it in generated/run-*/site-page; site-dev.mjs serves
// generated/site-page while it runs). It is the same page every time: its two objects are made with
// the ids recorded in the sub-project's config_gen.yaml (site_page), which the first run records,
// so the address of the portal (…?portal=frontend:{id}/{portalName}) stays what it was.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {sub-project}/script-page/page-create.mjs [--out DIR] [--aws-oa DIR] [--react-doc DIR]
//
//   --out DIR      the folder of the doc page, inside generated/ of the sub-project and holding no doc
//                  page yet (default generated/site-page)
//   --aws-oa DIR   the repository of the backends (default the one this folder is in)
//
// The routes of react-doc's asset api are run in node by the helpers of the asset service's page
// scripts (/_doc_page_asset/script-page/page-script-util.mjs), so the objects are made by the code
// the page uses, never by hand.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { argMapRead, pageApiOpen, reactDocDirGet, reactDocLoad } from '../_doc_page_asset/script-page/page-script-util.mjs';

const DIR_AWS_OA = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CONFIG_GEN_KEY_SITE = 'site_page';
const SUB_NAME_AUTH = '_0_auth_cognito';

function genRead(yaml, dirAwsOa, subName) {
	const file = path.join(dirAwsOa, subName, 'config_gen.yaml');
	if (!fs.existsSync(file)) throw new Error(`${file} is not there: run ensure_architect.py of ${subName} first`);
	return { file, value: yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {} };
}

const block = (object, mode) => ['<!--renderComp=ObjectFrontend-->', '```yaml', `object: frontend:${object}`, `mode: ${mode}`, '```'].join('\n');

export async function portalPageCreate(spec) {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	// the one place a page of the sub-project is made: git ignores it (the root .gitignore of aws_oa)
	const dirGenerated = path.join(spec.dirSub, 'generated');
	const dirOut = path.resolve(typeof argMap.out === 'string' ? argMap.out : path.join(dirGenerated, 'site-page'));
	if (!dirOut.startsWith(dirGenerated + path.sep)) throw new Error(`${dirOut}: the page is made inside ${dirGenerated} only, which git ignores`);
	const dirMeta = path.join(dirOut, '.doc-page');
	if (fs.existsSync(dirMeta)) throw new Error(`${dirOut} holds a doc page already: name another folder, or remove it first`);
	const dirAwsOa = path.resolve(argMap['aws-oa'] ?? DIR_AWS_OA);
	const gen = genRead(reactDoc.yaml, dirAwsOa, spec.subName);
	const auth = genRead(reactDoc.yaml, dirAwsOa, SUB_NAME_AUTH).value.auth_provider ?? {};
	const ruleList = gen.value[spec.configKey]?.access?.use ?? [];
	const value = {
		auth: { region: auth.region, userPoolId: auth.userPoolId, clientId: auth.clientId, accountApiUrl: auth.accountApiUrl },
		url: gen.value[spec.configKey]?.api_endpoint,
		// who the service serves when the page was made (its access rules: the service says them itself, and a console reads them from it)
		role: ruleList.map((rule) => rule.role).filter(Boolean).join(', '),
		ruleText: ruleList.map((rule) => `\`${rule.role || 'any account'}\`${rule.isMfaRequired ? ' with a session that passed MFA' : ''}`).join(', or '),
		isMfaAsked: ruleList.some((rule) => rule.isMfaRequired),
	};
	const missing = [...Object.entries(value.auth).filter(([, one]) => !one).map(([key]) => `auth_provider.${key}`), ...(value.url ? [] : [`${spec.configKey}.api_endpoint`])];
	// the identity providers a person may sign in through, when the pool has one
	if (auth.federated) value.auth.federated = auth.federated;
	if (missing.length) throw new Error(`missing in the config_gen.yaml of the backends: ${missing.join(', ')}`);
	const site = gen.value[CONFIG_GEN_KEY_SITE] ?? {};
	const siteId = { idAccount: String(site.account_object_id ?? ''), idService: String(site.service_object_id ?? '') };
	const alias = path.basename(dirOut).replace(/[^a-z0-9-]/gi, '-').toLowerCase();
	// the package bringing the portal: the contract side of the service, in react-doc
	const dirPackage = path.join(dirReactDoc, spec.packageDir);
	if (!fs.existsSync(path.join(dirPackage, 'doc-package.yaml'))) throw new Error(`${dirPackage} is no package of react-doc`);
	fs.mkdirSync(dirMeta, { recursive: true });
	const entryWrite = (idService) => fs.writeFileSync(path.join(dirMeta, 'entry.yaml'), [
		`# A doc page made by script-page/page-create.mjs of the sub-project ${spec.subName}: the portal of a`,
		`# deployment of a service of aws_oa, signed in with the user pool of ${SUB_NAME_AUTH}.`,
		'docEntry:',
		`  title: ${spec.title}`,
		`  homeDoc: ~${alias}/README.md`,
		'# the package of the service: its portal and its console (it names the packages it needs itself);',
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
		`        text: ${spec.title}`,
		`      - doc: ~${alias}/account.md`,
		'        text: Account',
		...(idService ? [
			'# the address of the site opens the portal; a link to a document still opens the document',
			'config:',
			`  PortalDefault: frontend:${idService}/${spec.portalName}`,
			...((spec.portalHiddenNameList ?? []).length ? [
				'  # portals the type of the service object declares that this page does not offer',
				'  PortalHiddenList:',
				...spec.portalHiddenNameList.map((name) => `    - frontend:${idService}/${name}`),
			] : []),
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
		const idService = await objectCreate(spec.typeService, spec.objectName, spec.objectDescription, {
			[spec.metadataKey]: { url: value.url, authProvider: `frontend:${idAccount}` },
		}, siteId.idService);
		if (idAccount !== siteId.idAccount || idService !== siteId.idService) {
			fs.writeFileSync(gen.file, reactDoc.yaml.stringify({ ...gen.value, [CONFIG_GEN_KEY_SITE]: { account_object_id: idAccount, service_object_id: idService } }));
		}
		entryWrite(idService);
		fs.writeFileSync(path.join(dirOut, 'README.md'), [
			`# ${spec.title}`,
			'',
			`${spec.saysBuild(value.role)} The service is used by an account holding the role ${value.ruleText}: sign in below${value.isMfaAsked ? ', and turn on an authenticator app on the page **Account** when the role of the account asks for it and the account has none' : ''}.`,
			'',
			block(idAccount, 'session'),
			'',
			'## Console',
			'',
			`The same console is the portal **${spec.portalLabel}** of this page, in the whole window: the switcher at the top left opens it.`,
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
			`The console of the account admin: an account holding the role \`account-admin\`, signed in above. It gives an account a role of the service (${value.ruleText}).`,
			'',
			block(idAccount, 'admin'),
			'',
		].join('\n'));
		process.stdout.write(`made ${dirOut}: the account frontend:${idAccount}, the service frontend:${idService} (portal frontend:${idService}/${spec.portalName})\n`);
	} finally {
		api.close();
	}
}

export function portalPageMain(spec) {
	portalPageCreate(spec).catch((error) => {
		process.stderr.write(`${error.message}\n`);
		process.exitCode = 1;
	});
}
