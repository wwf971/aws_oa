// Serves the doc page of the deployment of the backend service subsystem while it runs (launch-dev
// aws-doc-page-service). How: /script-page/remote-portal-dev.mjs.
//
//   node script-page/site-dev.mjs [--port N] [--host] [--react-doc DIR]
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { portalPageServe } from '../../script-page/remote-portal-dev.mjs';

portalPageServe({ dirScript: path.dirname(fileURLToPath(import.meta.url)), portDefault: 45209 });
