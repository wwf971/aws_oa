// Makes the doc page of a deployment of the code service (doc_page_code_impl.md#the-portal): the
// portal Code of the service, signed in with the user pool of _0_auth_cognito, and the account of
// the person. How such a page is made, where, and with which ids is the same for every service of
// the remote backend: /script-page/remote-portal-page.mjs. Here: which service this one is.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/page-create.mjs [--out DIR] [--aws-oa DIR] [--react-doc DIR]
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { portalPageMain } from '../../script-page/remote-portal-page.mjs';

portalPageMain({
	dirSub: path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'),
	subName: '_doc_page_code',
	configKey: 'doc_page_code',
	packageDir: 'backend_remote/code',
	typeService: 'remote-code.service',
	metadataKey: 'remoteCode',
	portalName: 'manage',
	portalLabel: 'Code',
	title: 'Code service',
	objectName: 'Code',
	objectDescription: 'the code service of this deployment: git repositories, commits, parses and libraries',
	saysBuild: () => 'The git repositories, commits, parses and libraries the account signed in keeps at the code service.',
});
