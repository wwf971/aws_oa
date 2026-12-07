// The packages a page of the livestream names by their NAMES and react-doc's package/ folder does
// not hold, as links in one folder a page is given as --package-dir (react-doc dev / build):
//
//   {livestream}/generated/package-link/
//     livestream       -> ../../package                              the console (this sub-project)
//     remote-service   -> {react-doc}/backend_remote/service         the client of the backend service subsystem,
//                                                                    and the backend type a page names it by
//
// What the consoles share (remote-console) comes with remote-service, which names it by the folder
// beside it ({ dir: ../console }): react-doc reads that from where remote-service really lies, not
// from the link, so it needs no link of its own.
//
// generated/ is ignored by git; the links are made when they are needed (ensure: made, or left as
// they are). A product is built the same way, from links of its own
// (/_doc_page_deploy/product_page_util.py: package_link_ensure).
//
//   import { packageLinkEnsure } from './package-link.mjs'
//   node script-page/package-link.mjs [--react-doc DIR]        makes them, prints the folder
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { argMapRead, reactDocDirGet } from '../../script-page/page-script-util.mjs';

const DIR_LIVESTREAM = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const DIR_PACKAGE = path.join(DIR_LIVESTREAM, 'package');
export const DIR_PACKAGE_LINK = path.join(DIR_LIVESTREAM, 'generated', 'package-link');

export function packageLinkEnsure(dirReactDoc) {
	const targetByName = {
		livestream: DIR_PACKAGE,
		'remote-service': path.join(dirReactDoc, 'backend_remote', 'service'),
	};
	fs.mkdirSync(DIR_PACKAGE_LINK, { recursive: true });
	// a link of an earlier form of this folder
	for (const name of fs.readdirSync(DIR_PACKAGE_LINK)) if (!(name in targetByName)) fs.rmSync(path.join(DIR_PACKAGE_LINK, name), { recursive: true, force: true });
	for (const [name, dirTarget] of Object.entries(targetByName)) {
		if (!fs.existsSync(path.join(dirTarget, 'doc-package.yaml'))) throw new Error(`${dirTarget} is no package of react-doc (the package ${name})`);
		const link = path.join(DIR_PACKAGE_LINK, name);
		const target = path.relative(DIR_PACKAGE_LINK, dirTarget);
		let targetNow = '';
		try {
			targetNow = fs.readlinkSync(link);
		} catch {
			// no link of that name yet
		}
		if (targetNow === target) continue;
		fs.rmSync(link, { recursive: true, force: true });
		fs.symlinkSync(target, link);
	}
	return DIR_PACKAGE_LINK;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
	process.stdout.write(`${packageLinkEnsure(reactDocDirGet(argMapRead(process.argv.slice(2))))}\n`);
}
