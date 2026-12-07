// Makes the doc page of the livestream as it is SERVED WHILE IT RUNS on this machine against the
// deployed backend (site-dev.mjs: launch-dev aws-livestream): the same page the product is made
// of (livestream-page.mjs), with the same objects (the ids of the product page in ../page-id.yaml,
// so the address of the portal is the product's), in generated/ of this sub-project, which git
// ignores.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/page-create.mjs [--out DIR] [--react-doc DIR] [--aws-oa DIR]
//
//   --out DIR   the folder of the page, inside generated/ and holding no doc page yet (default generated/site-page)
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { argMapRead, reactDocDirGet, reactDocLoad } from '../../script-page/page-script-util.mjs';
import { PORTAL_NAME, backendOfDeploymentRead, livestreamPageCreate } from './livestream-page.mjs';
import { packageLinkEnsure } from './package-link.mjs';

const DIR_GENERATED = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'generated');
const PAGE_ID_KEY = 'productPage';

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirOut = path.resolve(typeof argMap.out === 'string' ? argMap.out : path.join(DIR_GENERATED, 'site-page'));
	if (!dirOut.startsWith(DIR_GENERATED + path.sep)) throw new Error(`${dirOut}: the page is made inside ${DIR_GENERATED} only, which git ignores`);
	const made = await livestreamPageCreate({
		reactDoc, dirReactDoc, dirOut, dirPackageSearch: packageLinkEnsure(dirReactDoc),
		backend: backendOfDeploymentRead(reactDoc.yaml, typeof argMap['aws-oa'] === 'string' ? path.resolve(argMap['aws-oa']) : undefined),
		pageIdKey: PAGE_ID_KEY, title: 'Livestream',
	});
	process.stdout.write(`made ${dirOut}: the account frontend:${made.idAccount}, the studio frontend:${made.idStudio} (portal frontend:${made.idStudio}/${PORTAL_NAME})\n`);
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
