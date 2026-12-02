// Makes the doc page of a deployment of the deployment service (doc_page_deploy_impl.md#the-portal):
// the portal Deploy of the service, signed in with the user pool of _0_auth_cognito, and the account
// of the person. How such a page is made, where, and with which ids is the same for every service of
// the remote backend: /script-page/remote-portal-page.mjs. Here: which service this one is.
//
//   cd {react-doc}/main/frontend
//   node --import tsx --import ./src/lib/node-test-register.js {this folder}/page-create.mjs [--out DIR] [--aws-oa DIR] [--react-doc DIR]
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { portalPageMain } from '../../script-page/remote-portal-page.mjs';

portalPageMain({
	dirSub: path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'),
	subName: '_doc_page_deploy',
	configKey: 'doc_page_deploy',
	packageDir: 'backend_remote/deploy',
	typeService: 'remote-deploy.service',
	metadataKey: 'remoteDeploy',
	portalName: 'manage',
	// the way in of a target is a portal of the same type: it has a page of its own (gate-create.mjs)
	portalHiddenNameList: ['gate'],
	portalLabel: 'Deploy',
	title: 'Deployment service',
	objectName: 'Deploy',
	objectDescription: 'the deployment service of this deployment: environments, deployments, builds, targets and their addresses',
	saysBuild: () => 'What the account signed in deploys: workspaces of the vault service built under an environment and placed at targets, with who sees each and the addresses they have.',
});
