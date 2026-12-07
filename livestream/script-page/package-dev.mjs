// Serves the package of the console alone, as a doc page (launch-dev livestream): its documents,
// and its console working the backend service subsystem of THIS machine (launch-dev livestream-local:
// ../local_serve.py --seed, which the page names in package/.doc-page/service.yaml). The packages
// it names by their names are given as a folder of links (package-link.mjs).
//
//   node script-page/package-dev.mjs [--port N] [--host] [--react-doc DIR]
import { spawn } from 'node:child_process';
import path from 'node:path';
import { argMapRead, reactDocDirGet } from '../../script-page/page-script-util.mjs';
import { DIR_PACKAGE, packageLinkEnsure } from './package-link.mjs';

const PORT_DEFAULT = 45212;

const argMap = argMapRead(process.argv.slice(2));
const dirReactDoc = reactDocDirGet(argMap);
const dirLink = packageLinkEnsure(dirReactDoc);
const server = spawn(process.execPath, [
	path.join(dirReactDoc, 'main/frontend/cli/doc-cli.js'), 'dev', DIR_PACKAGE, '--port', String(argMap.port ?? PORT_DEFAULT),
	'--package-dir', dirLink, ...(argMap.host ? ['--host'] : []),
], { stdio: 'inherit' });
// Ctrl+C reaches the server too (one process group): this one waits for it to stop
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => server.kill(signal));
server.on('exit', (code, signal) => process.exit(code ?? (signal ? 0 : 1)));
