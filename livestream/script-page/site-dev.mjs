// Serves the doc page of the livestream while it runs, against the DEPLOYED backend (launch-dev
// aws-livestream): the page made by page-create.mjs in generated/site-page (ignored by git),
// `react-doc dev` on it with the packages it names given as a folder of links (package-link.mjs),
// and the folder removed when the server stops. Nothing of the page is kept: what a person does in
// the console is kept at the service.
//
//   node script-page/site-dev.mjs [--port N] [--host] [--react-doc DIR]
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { argMapRead, reactDocDirGet } from '../../script-page/page-script-util.mjs';
import { packageLinkEnsure } from './package-link.mjs';

const DIR_SCRIPT = path.dirname(fileURLToPath(import.meta.url));
const PORT_DEFAULT = 45213;

const argMap = argMapRead(process.argv.slice(2));
const dirReactDoc = reactDocDirGet(argMap);
const dirLink = packageLinkEnsure(dirReactDoc);
// one place for every run: the dev server keeps what it prepared for a page by its path
const dirPage = path.join(DIR_SCRIPT, '..', 'generated', 'site-page');
const cleanup = () => fs.rmSync(dirPage, { recursive: true, force: true });

// a page left by a run that was killed
cleanup();
const made = spawnSync(process.execPath, [
	'--import', 'tsx', '--import', './src/lib/node-test-register.js',
	path.join(DIR_SCRIPT, 'page-create.mjs'), '--out', dirPage, '--react-doc', dirReactDoc,
], { cwd: path.join(dirReactDoc, 'main/frontend'), stdio: 'inherit' });
if (made.status !== 0) {
	cleanup();
	process.exit(made.status ?? 1);
}
const server = spawn(process.execPath, [
	path.join(dirReactDoc, 'main/frontend/cli/doc-cli.js'), 'dev', dirPage, '--port', String(argMap.port ?? PORT_DEFAULT),
	'--package-dir', dirLink, ...(argMap.host ? ['--host'] : []),
], { stdio: 'inherit' });
// Ctrl+C reaches the server too (one process group): this one waits for it to stop, then cleans up
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => server.kill(signal));
server.on('exit', (code, signal) => {
	cleanup();
	process.exit(code ?? (signal ? 0 : 1));
});
