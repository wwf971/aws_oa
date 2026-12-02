// Serves the doc page of a deployment while it runs (launch-dev aws-doc-page-code, aws-doc-page-vault):
// the page made by script-page/page-create.mjs of a sub-project in its generated/site-page (ignored
// by git), `react-doc dev` on it, and the folder removed when the server stops. The page is made
// anew each time from the config_gen.yaml of the backends and the ids recorded in the sub-project's
// (site_page), so nothing of it is kept; what a person does in the portal is kept at the service.
//
//   portalPageServe({ dirScript, portDefault })      dirScript: script-page/ of the sub-project
//
//   node script-page/site-dev.mjs [--port N] [--host] [--react-doc DIR]
//
// plain node: page-create.mjs is run as its header says (from react-doc's main/frontend, with tsx).
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { argMapRead, reactDocDirGet } from '../_doc_page_asset/script-page/page-script-util.mjs';

export function portalPageServe({ dirScript, portDefault }) {
	const argMap = argMapRead(process.argv.slice(2));
	const dirReactDoc = reactDocDirGet(argMap);
	const port = String(argMap.port ?? portDefault);
	// one place for every run: the dev server keeps what it prepared for a page by its path, so the
	// next run starts faster. its name, site-page, is the alias of the page in its links
	const dirPage = path.join(dirScript, '..', 'generated', 'site-page');
	const cleanup = () => fs.rmSync(dirPage, { recursive: true, force: true });

	// a page left by a run that was killed
	cleanup();
	const made = spawnSync(process.execPath, [
		'--import', 'tsx', '--import', './src/lib/node-test-register.js',
		path.join(dirScript, 'page-create.mjs'), '--out', dirPage, '--react-doc', dirReactDoc,
	], { cwd: path.join(dirReactDoc, 'main/frontend'), stdio: 'inherit' });
	if (made.status !== 0) {
		cleanup();
		process.exit(made.status ?? 1);
	}

	const server = spawn(process.execPath, [
		path.join(dirReactDoc, 'main/frontend/cli/doc-cli.js'), 'dev', dirPage, '--port', port, ...(argMap.host ? ['--host'] : []),
	], { stdio: 'inherit' });
	// Ctrl+C reaches the server too (one process group): this one waits for it to stop, then cleans up
	for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => server.kill(signal));
	server.on('exit', (code, signal) => {
		cleanup();
		process.exit(code ?? (signal ? 0 : 1));
	});
}
