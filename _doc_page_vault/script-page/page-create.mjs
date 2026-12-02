// Makes the doc page of a deployment of the vault service (doc_page_vault_impl.md#the-portal): the
// portal Vault of the service, signed in with the user pool of _0_auth_cognito, and the account of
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
	subName: '_doc_page_vault',
	configKey: 'doc_page_vault',
	packageDir: 'backend_remote/vault',
	typeService: 'remote-vault.service',
	metadataKey: 'remoteVault',
	portalName: 'manage',
	portalLabel: 'Vault',
	title: 'Vault service',
	objectName: 'Vault',
	objectDescription: 'the vault service of this deployment: vaults of doc pages and workspaces, their files and snapshots',
	saysBuild: () => 'The vaults the account signed in keeps at the vault service: doc pages and workspaces as folders of files, and their snapshots.',
});
