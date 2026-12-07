// Makes the doc page of a deployment of the backend service subsystem (doc_page_service_impl.md#the-portal):
// the portal Services of the subsystem, signed in with the user pool of _0_auth_cognito, and the
// account of the person. How such a page is made, where, and with which ids is the same for every
// service of the remote backend: /script-page/remote-portal-page.mjs. Here: which service this one is.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/page-create.mjs [--out DIR] [--aws-oa DIR] [--react-doc DIR]
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { portalPageMain } from '../../script-page/remote-portal-page.mjs';

portalPageMain({
	dirSub: path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'),
	subName: '_doc_page_service',
	configKey: 'doc_page_service',
	packageDir: 'backend_remote/service',
	typeService: 'remote-service.service',
	metadataKey: 'remoteService',
	portalName: 'manage',
	portalLabel: 'Services',
	title: 'Backend service subsystem',
	objectName: 'Services',
	objectDescription: 'the backend service subsystem of this deployment: the service templates an account may use, and the instances it holds of them',
	saysBuild: () => 'The backend services the account signed in may use, and the instances it holds of them.',
});
