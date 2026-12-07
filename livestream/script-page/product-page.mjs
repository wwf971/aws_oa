// Makes the doc page the PRODUCT Livestream is made of (/_doc_page_deploy/product_livestream_make.py
// runs this, pushes the page to a vault as a version, and makes a template and a product of it).
// What the page is: livestream-page.mjs. It is made where it is pushed from, then removed: a folder
// OUTSIDE any git work tree (react-doc remote push sends what git would track), named by --out.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/product-page.mjs --out DIR --package-dir DIR [--react-doc DIR] [--aws-oa DIR]
//
//   --out DIR           the folder of the page: empty or not there yet
//   --package-dir DIR   a folder where the packages livestream, remote-console and remote-service are
//                       found by their names (links to them), as the builder finds them
//   --aws-oa DIR        the repository of the backends (default the one this folder is in)
import path from 'node:path';
import { argMapRead, reactDocDirGet, reactDocLoad } from '../../script-page/page-script-util.mjs';
import { PORTAL_NAME, backendOfDeploymentRead, livestreamPageCreate } from './livestream-page.mjs';

// the ids of the objects of the page, in ../page-id.yaml
const PAGE_ID_KEY = 'productPage';

async function main() {
	const argMap = argMapRead(process.argv.slice(2));
	if (typeof argMap.out !== 'string' || typeof argMap['package-dir'] !== 'string') throw new Error('give --out DIR (the folder of the page) and --package-dir DIR (where the packages are found by their names)');
	const dirReactDoc = reactDocDirGet(argMap);
	const reactDoc = await reactDocLoad(dirReactDoc);
	const dirOut = path.resolve(argMap.out);
	const made = await livestreamPageCreate({
		reactDoc, dirReactDoc, dirOut, dirPackageSearch: path.resolve(argMap['package-dir']),
		backend: backendOfDeploymentRead(reactDoc.yaml, typeof argMap['aws-oa'] === 'string' ? path.resolve(argMap['aws-oa']) : undefined),
		pageIdKey: PAGE_ID_KEY, title: 'Livestream',
	});
	process.stdout.write(`made ${dirOut}: the account frontend:${made.idAccount}, the studio frontend:${made.idStudio} (portal frontend:${made.idStudio}/${PORTAL_NAME})\n`);
}

main().catch((error) => {
	process.stderr.write(`${error.message}\n`);
	process.exitCode = 1;
});
