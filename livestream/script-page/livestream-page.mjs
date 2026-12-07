// Makes a doc page of the livestream: the console (the portal Livestream of the package in
// ../package) for whoever signs in with the user pool of this deployment. The page the PRODUCT is
// made of (product-page.mjs) and the page served while it runs (page-create.mjs, site-dev.mjs) are
// this one page.
//
//   entry                 the packages livestream and remote-service (by their names) and
//                         aws-utils; the portal Livestream opens the page (PortalDefault)
//   .doc-page/service.yaml   ONE address of a backend: the backend service subsystem of this deployment
//                         (/_doc_page_service), asked as the person signed in, and that the page
//                         relies on the service template "livestream". where the livestream itself
//                         runs is nowhere in the page: the subsystem carries every call to it
//   object Account        the auth provider of this deployment (the user pool)
//   object Studio         a studio of the type livestream.studio: it keeps nothing, every account
//                         that opens the page has channels of its own at the subsystem
//   documents             README.md (what this is, the first stream in five steps), account.md
//
// The values come from the config_gen.yaml the ensure scripts of the backends wrote
// (_doc_page_service: where the subsystem is; _0_auth_cognito: the auth provider). The page is the
// same every time: its two objects are made with the ids the first run recorded in ../page-id.yaml,
// so the address of the portal (…?portal=frontend:{id}/studio) and what a deployment shows stay.
//
// The routes of react-doc's asset api are run in node by the helpers of the page scripts
// (/script-page/page-script-util.mjs), so the objects are made by the code the page uses.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { pageApiOpen } from '../../script-page/page-script-util.mjs';

const DIR_LIVESTREAM = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DIR_AWS_OA = path.resolve(DIR_LIVESTREAM, '..');
export const FILE_PAGE_ID = path.join(DIR_LIVESTREAM, 'page-id.yaml');

const TYPE_STUDIO = 'livestream.studio';
const TYPE_ACCOUNT = 'aws-utils.auth-cognito';
export const PORTAL_NAME = 'studio';
const TEMPLATE_NAME = 'livestream';
const BACKEND_ID = 'cloud';
const BACKEND_TYPE = 'remote-service.subsystem';
// the packages the page needs that react-doc's package/ folder does not hold, by the name of their
// folder among the packages given (package-link.mjs). the kit of the consoles comes with remote-service
const PACKAGE_BY_FOLDER = { livestream: 'livestream', 'remote-service': 'remote-service' };

const block = (object, mode, paramLineList) => ['<!--renderComp=ObjectFrontend-->', '```yaml', `object: frontend:${object}`, `mode: ${mode}`, ...(paramLineList ? ['param:', ...paramLineList] : []), '```'].join('\n');

function genRead(yaml, dirAwsOa, subName, key) {
	const file = path.join(dirAwsOa, subName, 'config_gen.yaml');
	if (!fs.existsSync(file)) throw new Error(`${file} is not there: run the ensure scripts of ${subName} first`);
	const value = (yaml.parse(fs.readFileSync(file, 'utf-8')) ?? {})[key];
	if (!value) throw new Error(`${file} has no ${key}: run the ensure scripts of ${subName} first`);
	return value;
}

// the ids of the objects of a page, kept in ../page-id.yaml under a key of that page
export function pageIdRead(yaml, key) {
	const held = fs.existsSync(FILE_PAGE_ID) ? yaml.parse(fs.readFileSync(FILE_PAGE_ID, 'utf-8')) ?? {} : {};
	return { accountObjectId: String(held[key]?.accountObjectId ?? ''), studioObjectId: String(held[key]?.studioObjectId ?? '') };
}

function pageIdWrite(yaml, key, value) {
	const held = fs.existsSync(FILE_PAGE_ID) ? yaml.parse(fs.readFileSync(FILE_PAGE_ID, 'utf-8')) ?? {} : {};
	const text = [
		'# The ids of the objects of the doc pages of the livestream (script-page/livestream-page.mjs),',
		'# written by the first page made and used by every page made after: the address of the portal',
		'# (…?portal=frontend:{studioObjectId}/studio), and what a deployment of the product shows, name the',
		'# studio by its id. No data is filed under them (every account has its channels at the service',
		'# subsystem, under its own user id). Kept in git: an id is no secret.',
		yaml.stringify({ ...held, [key]: value }).trimEnd(),
		'',
	].join('\n');
	fs.writeFileSync(FILE_PAGE_ID, text);
}

// what a page is made with: { subsystemUrl, auth } of this deployment
export function backendOfDeploymentRead(yaml, dirAwsOa = DIR_AWS_OA) {
	const provider = genRead(yaml, dirAwsOa, '_0_auth_cognito', 'auth_provider');
	const auth = { region: provider.region, userPoolId: provider.userPoolId, clientId: provider.clientId, accountApiUrl: provider.accountApiUrl };
	const missing = Object.entries(auth).filter(([, one]) => !one).map(([key]) => `auth_provider.${key}`);
	if (provider.federated) auth.federated = provider.federated;
	const subsystemUrl = genRead(yaml, dirAwsOa, '_doc_page_service', 'doc_page_service').api_endpoint;
	if (!subsystemUrl) missing.push('doc_page_service.api_endpoint');
	if (missing.length) throw new Error(`missing in the config_gen.yaml of the backends: ${missing.join(', ')}`);
	return { subsystemUrl, auth };
}

// the page made in dirOut.
//   reactDoc, dirReactDoc   reactDocLoad() of the page scripts, and the checkout
//   dirPackageSearch        a folder where the packages are found by their names (links: package-link.mjs,
//                           or those of a product)
//   backend                 { subsystemUrl, auth }
//   pageIdKey               the key of ../page-id.yaml the ids of this page are kept under
//   title                   the title of the page
export async function livestreamPageCreate({ reactDoc, dirReactDoc, dirOut, dirPackageSearch, backend, pageIdKey, title = 'Livestream' }) {
	const { yaml } = reactDoc;
	const dirMeta = path.join(dirOut, '.doc-page');
	if (fs.existsSync(dirMeta)) throw new Error(`${dirOut} holds a doc page already: name another folder, or remove it first`);
	for (const [folder, name] of Object.entries(PACKAGE_BY_FOLDER)) {
		const file = path.join(dirPackageSearch, folder, 'doc-package.yaml');
		if (!fs.existsSync(file) || yaml.parse(fs.readFileSync(file, 'utf-8'))?.name !== name) throw new Error(`${dirPackageSearch}: no package ${name} in it (as the folder ${folder})`);
	}
	const idKept = pageIdRead(yaml, pageIdKey);
	const alias = path.basename(dirOut).replace(/[^a-z0-9-]/gi, '-').toLowerCase();

	fs.mkdirSync(dirMeta, { recursive: true });
	const entryWrite = (studioId) => fs.writeFileSync(path.join(dirMeta, 'entry.yaml'), [
		'# The doc page Livestream (@aws_oa/livestream/package/doc/README.md): the console of the livestream,',
		'# for whoever signs in. Made by script-page/livestream-page.mjs of @aws_oa/livestream.',
		'docEntry:',
		`  title: ${title}`,
		`  homeDoc: ~${alias}/README.md`,
		'# livestream: the console and its portal; remote-service: the type of the service backend the page',
		'# names (service.yaml); aws-utils: the auth kind cognito, with the session of its provider',
		'packageList:',
		'  - name: livestream',
		'  - name: remote-service',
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
		`        text: ${title}`,
		`      - doc: ~${alias}/account.md`,
		'        text: Account',
		...(studioId ? [
			'# the address of the site opens the console; a link to a document still opens the document',
			'config:',
			`  PortalDefault: frontend:${studioId}/${PORTAL_NAME}`,
		] : []),
		'',
	].join('\n'));
	const serviceWrite = (providerRef) => fs.writeFileSync(path.join(dirMeta, 'service.yaml'), [
		'# The service backends of this doc page, and the service it relies on',
		'# (@react-doc/main/doc_page_impl_service_dashboard.md#service-backends-of-a-page).',
		'#',
		`# ${BACKEND_ID}: the backend service subsystem of this deployment, asked as the person signed in. it is the one`,
		'# address of a backend this page knows: every service the page relies on is asked there, by the',
		'# name of its template, and the subsystem carries the call to whoever provides it.',
		'backendList:',
		`  - id: ${BACKEND_ID}`,
		`    type: ${BACKEND_TYPE}`,
		'    label: Cloud',
		`    config: { url: ${JSON.stringify(backend.subsystemUrl)} }`,
		`    auth: { provider: ${JSON.stringify(providerRef)} }`,
		'requireList:',
		`  - template: ${TEMPLATE_NAME}`,
		`    backend: ${BACKEND_ID}`,
		'    isRequired: true',
		'    note: the channels of the portal Livestream (each an instance of the template, of the account signed in)',
		'',
	].join('\n'));
	entryWrite('');
	const api = pageApiOpen(reactDoc, dirOut, dirReactDoc, { packageSearchDirList: [dirPackageSearch] });
	let idAccount;
	let idStudio;
	try {
		// an object with the id recorded (the same object again), or a new one
		const objectCreate = async (typeId, name, description, metadata, id) => {
			const created = await api.request('object-frontend/create', { docPageAlias: api.docPageAlias, typeId, name, description, ...(id ? { id } : {}) });
			if (metadata) await api.request('object-frontend/meta/set', { id: created.id, metadata });
			return created.id;
		};
		idAccount = await objectCreate(TYPE_ACCOUNT, 'Account', 'signs people in with the Cognito user pool of this deployment', { auth: backend.auth }, idKept.accountObjectId);
		idStudio = await objectCreate(TYPE_STUDIO, 'Studio', 'the channels of the account signed in, at the livestream this page relies on', null, idKept.studioObjectId);
	} finally {
		api.close();
	}
	serviceWrite(`frontend:${idAccount}`);
	entryWrite(idStudio);
	if (idAccount !== idKept.accountObjectId || idStudio !== idKept.studioObjectId) pageIdWrite(yaml, pageIdKey, { accountObjectId: idAccount, studioObjectId: idStudio });

	fs.writeFileSync(path.join(dirOut, 'README.md'), [
		`# ${title}`,
		'',
		'Stream from OBS or a browser to the people you give a link. A **channel** is what one stream is sent to and watched at. The machine that carries a stream (its **engine**) is started when a channel goes **on air** and released when it goes off: off air, nothing runs and nothing costs.',
		'',
		block(idAccount, 'session'),
		'',
		'## The first stream, in five steps',
		'',
		'1. **Make a channel.** In the console below (or in the portal **Livestream**, the whole window: the switcher at the top left), **New channel** makes one at once. Rename it from its ⋯ menu.',
		'2. **Set up the sender, once.** Open the channel, and under **Send** copy the address for OBS (Settings > Stream > Service: WHIP, Server: the address, Bearer Token: empty). The address holds the stream key of the channel and never changes.',
		'3. **Go on air.** Switch the channel to **On air** and say how long. An engine starts: about a minute. It ends by itself when the time is up, or when nobody sends for a while.',
		'4. **Send, and check.** Start streaming in OBS. The **Monitor** plays the stream as a viewer gets it, with the level of the sound and the numbers of what arrives. No OBS at hand: **Send a test signal** sends a picture and a tone made in the page.',
		'5. **Let viewers in.** Under **Watch links**, **New link** makes an address anybody opens without an account; a click on the link copies it. Give it a passcode or an end from its ⋯ menu. Then switch to **Off air** when you are done.',
		'',
		'## Console',
		'',
		block(idStudio, 'console', ['  height: 720']),
		'',
	].join('\n'));
	fs.writeFileSync(path.join(dirOut, 'account.md'), [
		'# Account',
		'',
		'Who is signed in, the password, the authenticator app. The channels of the livestream are kept for the account signed in, and for nobody else.',
		'',
		block(idAccount, 'session'),
		'',
	].join('\n'));
	return { idAccount, idStudio, alias };
}
