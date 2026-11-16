// What the scripts of script-page/ share: the routes of the asset api of react-doc's development
// server, run in node over the files of one doc page, so the objects and items a script makes are
// made by the code the page uses (the Frontend objects tab, a mode's assetCreate), never by hand.
//
// The scripts run from react-doc's main/frontend, where tsx (which reads the plugin's TypeScript)
// is installed; the second --import is the loader the plugin's own tests use:
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/<script>.mjs …
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const DIR_SCRIPT = path.dirname(fileURLToPath(import.meta.url));
// the package (and sub-project) folder
export const DIR_PACKAGE = path.resolve(DIR_SCRIPT, '..');

// react-doc: --react-doc DIR, else REACT_DOC_DIR, else beside aws_oa
export function reactDocDirGet(argMap) {
	const dir = path.resolve(argMap['react-doc'] ?? process.env.REACT_DOC_DIR ?? path.resolve(DIR_PACKAGE, '../../react-doc'));
	if (!fs.existsSync(path.join(dir, 'main/frontend/plugin/doc-asset-server.ts'))) throw new Error(`${dir} is no checkout of react-doc (give --react-doc DIR)`);
	return dir;
}

export function argMapRead(argList) {
	const argMap = {};
	for (let index = 0; index < argList.length; index++) {
		const key = argList[index];
		if (!key.startsWith('--')) throw new Error(`an option starts with "--": ${key}`);
		const value = argList[index + 1];
		if (value === undefined || value.startsWith('--')) argMap[key.slice(2)] = true;
		else {
			argMap[key.slice(2)] = value;
			index += 1;
		}
	}
	return argMap;
}

export async function reactDocLoad(dirReactDoc) {
	const dirFrontend = path.join(dirReactDoc, 'main/frontend');
	const importOf = (relPath) => import(pathToFileURL(path.join(dirFrontend, relPath)).href);
	const [{ assetStoreCreate }, { docAssetMiddlewareCreate }, { docAssetConfigLoad, loadConfigDoc }, { objectFrontendConfigOfDocPageListGet }] = await Promise.all([
		importOf('plugin/doc-asset-store.ts'), importOf('plugin/doc-asset-server.ts'), importOf('plugin/doc-source.ts'), importOf('plugin/doc-object-frontend.ts'),
	]);
	const yaml = createRequire(path.join(dirFrontend, 'package.json'))('yaml');
	return { assetStoreCreate, docAssetMiddlewareCreate, docAssetConfigLoad, loadConfigDoc, objectFrontendConfigOfDocPageListGet, yaml, dirFrontend };
}

// one request of the asset api of the development server, answered { code, message, data }
function requestRun(middleware, route, body) {
	return new Promise((resolve) => {
		const req = new EventEmitter();
		req.method = 'POST';
		req.url = `/__doc-asset/${route}`;
		const res = { statusCode: 200, setHeader: () => {}, end: (text) => resolve(JSON.parse(String(text))) };
		middleware(req, res, () => resolve({ code: -1, message: `no route ${route}`, data: null }));
		process.nextTick(() => {
			req.emit('data', Buffer.from(JSON.stringify(body ?? {})));
			req.emit('end');
		});
	});
}

// the asset api over the doc page of dirPage, as `react-doc dev dirPage` would serve it alone, with
// the packages found in react-doc's package/ (aws-utils, cloud-dev-vis) and beside this one.
// answers { request(route, body), docPageAlias, close() }
export function pageApiOpen(reactDoc, dirPage, dirReactDoc) {
	const configFile = path.join(dirPage, 'config.page-script.yaml');
	fs.writeFileSync(configFile, `docEntry:\n  dir: .\npackageSearchDirList:\n  - ${JSON.stringify(path.join(dirReactDoc, 'package'))}\n`);
	const { assetStoreCreate, docAssetMiddlewareCreate, docAssetConfigLoad, loadConfigDoc, objectFrontendConfigOfDocPageListGet } = reactDoc;
	const middleware = docAssetMiddlewareCreate({
		endpoint: '/__doc-asset',
		storeGet: () => assetStoreCreate(docAssetConfigLoad(configFile)),
		rootAbsPathByPathGet: () => new Map(),
		usageScan: () => [],
		objectFrontendConfigGet: () => {
			const configDoc = loadConfigDoc(configFile);
			const assetConfig = docAssetConfigLoad(configFile);
			const assetFolderByAlias = new Map(assetConfig.docPageList.map((docPage) => [docPage.alias, docPage.folderDefault]));
			return objectFrontendConfigOfDocPageListGet(configDoc.docEntry.docPageList, dirPage, assetFolderByAlias, configDoc.typeDeclared.typeList, assetConfig.storage);
		},
	});
	const docPageAlias = loadConfigDoc(configFile).docEntry.docPageList[0].alias;
	return {
		docPageAlias,
		request: async (route, body) => {
			const result = await requestRun(middleware, route, body);
			if (result.code !== 0) throw new Error(`${route}: ${result.message}`);
			return result.data;
		},
		close: () => fs.rmSync(configFile, { force: true }),
	};
}

// the sources of the ciphers the package brings, by id
export function cipherSourceListRead() {
	const dir = path.join(DIR_PACKAGE, 'comp-mdx/cipher/source');
	return fs.readdirSync(dir).filter((name) => name.endsWith('.js')).sort().map((name) => {
		const text = fs.readFileSync(path.join(dir, name), 'utf-8');
		// the id and the name are those of the exported cipher object
		const exported = text.slice(text.indexOf('export const cipher = {'));
		const id = /\bid: '([a-z0-9-]+)'/.exec(exported)?.[1] ?? name.replace(/\.js$/, '');
		const label = /\bname: '([^']+)'/.exec(exported)?.[1] ?? id;
		return { id, name: label, text, file: path.join(dir, name) };
	});
}

// the time text of the project, 20261116_21000000+09, of now in the zone of the machine
export function timeTextNow() {
	const date = new Date();
	const pad = (value, size = 2) => String(value).padStart(size, '0');
	const offset = -date.getTimezoneOffset();
	const zone = `${offset >= 0 ? '+' : '-'}${pad(Math.floor(Math.abs(offset) / 60))}`;
	return `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}_${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}${pad(Math.floor(date.getMilliseconds() / 10))}${zone}`;
}
