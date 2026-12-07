import { serviceApiCreate } from '@react-doc-package/remote-service/comp-mdx/console/ServiceApi.js';
import { livestreamApiBuild } from './livestream-api.js';

// The client of the livestream for a console: what livestream-api.js says a console asks, over the
// client of the backend service subsystem the doc page names (remote-service: ServiceApi.js, which asks the
// way every service of the remote backend is asked: the credential of the auth layer, the zone of
// the reader, the client instance). Nothing here is an address of the livestream: the subsystem is
// the one thing a page knows.
//
//   livestreamApiCreate({ url, credentialGet?, clientInstanceIdGet?, fetchFn? }, templateName?)
//     url   the backend service subsystem

export function livestreamApiCreate(option, templateName) {
	return livestreamApiBuild(serviceApiCreate(option), templateName);
}
