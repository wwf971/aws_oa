// Serves the doc page of the deployment while it runs (launch-dev aws-asset-service): the page made by
// page-create.mjs in a temporary folder, `react-doc dev` on it, and the folder removed when the
// server stops. The page is made anew each time from the config_gen.yaml of the backends and the ids
// recorded in this sub-project's (site_page), so nothing of it is kept; what a person does in it is
// kept at the storage service. What edit mode writes into the folder of the page goes with it: the
// documents of the page are written by page-create.mjs, and changed there.
//
//   node script-page/site-dev.mjs [--port N] [--host] [--react-doc DIR]
//
// plain node: page-create.mjs is run as its header says (from react-doc's main/frontend, with tsx).
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DIR_SCRIPT, argMapRead, reactDocDirGet } from './page-script-util.mjs';

const PORT_DEFAULT = 45192;

const argMap = argMapRead(process.argv.slice(2));
const dirReactDoc = reactDocDirGet(argMap);
const port = String(argMap.port ?? PORT_DEFAULT);
// one place for every run: the dev server keeps what it prepared for a page by its path, so the
// next run starts faster. its name, site-page, is the alias of the page in its links
const dirTemp = path.join(os.tmpdir(), 'asset-service-site-dev');
const dirPage = path.join(dirTemp, 'site-page');
const cleanup = () => fs.rmSync(dirTemp, { recursive: true, force: true });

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
	path.join(dirReactDoc, 'main/frontend/cli/doc-cli.js'), 'dev', dirPage, '--port', port, ...(argMap.host ? ['--host'] : []),
], { stdio: 'inherit' });
// Ctrl+C reaches the server too (one process group): this one waits for it to stop, then cleans up
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => server.kill(signal));
server.on('exit', (code, signal) => {
	cleanup();
	process.exit(code ?? (signal ? 0 : 1));
});
