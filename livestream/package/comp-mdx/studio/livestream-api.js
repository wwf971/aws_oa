// The livestream as the console asks it: one function per thing it does, over the client of a
// backend service subsystem (remote-service: ServiceApi.js). A channel is ONE instance of the service template
// "livestream": it is made, named, set and removed at the subsystem, and everything else is an api of
// the service, asked as that instance (../../../backend/livestream_service.py declares them; the
// subsystem answers their declaration at GET /template/openrpc?templateName=livestream).
//
// Pure: it is handed the subsystem's client, so it is tested with a made-up one (livestream-api.test.js).
// LivestreamApi.js makes it over the real client.
//
//   livestreamApiBuild(subsystem) -> { url, statusGet, overviewGet, actionGet, actionList, …below }
//     every call answers { code, message, data }

import { TEMPLATE_NAME } from './livestream-format.js';

// the apis of the service a page may call, by the name of the function that calls each
export const API_BY_NAME = {
	channelGet: 'channelGet',
	streamKeyGet: 'streamKeyGet',
	streamKeyRotate: 'streamKeyRotate',
	sessionStart: 'sessionStart',
	sessionStop: 'sessionStop',
	sessionExtend: 'sessionExtend',
	sessionList: 'sessionList',
	previewGet: 'previewGet',
	linkCreate: 'linkCreate',
	linkUpdate: 'linkUpdate',
	linkRemove: 'linkRemove',
};

export function livestreamApiBuild(subsystem, templateName = TEMPLATE_NAME) {
	const call = (serviceId, api, params) => subsystem.apiCall({ target: { serviceId }, api, params: params ?? {} });
	return {
		url: subsystem.url,
		statusGet: subsystem.statusGet,
		// what the account holds at the subsystem: its templates (with the usage of each), its instances
		overviewGet: subsystem.overviewGet,
		actionGet: subsystem.actionGet,
		actionList: subsystem.actionList,

		// ------------------------------------------------ a channel as an instance of the subsystem
		// made at once: the subsystem names it (Livestream, Livestream 2, …) and gives it the settings of the deployment
		channelCreate: () => subsystem.instanceCreate({ templateName }),
		channelRename: (serviceId, name) => subsystem.instanceUpdate({ serviceId, name }),
		// the whole config of the instance (livestream-format.js: settingConfigBuild)
		channelSettingSet: (serviceId, config) => subsystem.instanceUpdate({ serviceId, config }),
		// the provider is asked to let go first: an engine on air is stopped, what it kept is removed
		channelRemove: (serviceId) => subsystem.instanceDelete({ serviceId }),

		// ------------------------------------------------------------ the apis of the service
		channelGet: (serviceId) => call(serviceId, API_BY_NAME.channelGet),
		streamKeyGet: (serviceId) => call(serviceId, API_BY_NAME.streamKeyGet),
		streamKeyRotate: (serviceId) => call(serviceId, API_BY_NAME.streamKeyRotate),
		sessionStart: (serviceId, durationMinute) => call(serviceId, API_BY_NAME.sessionStart, { durationMinute: Number(durationMinute) || 0 }),
		sessionStop: (serviceId) => call(serviceId, API_BY_NAME.sessionStop),
		sessionExtend: (serviceId, minute) => call(serviceId, API_BY_NAME.sessionExtend, { minute: Number(minute) }),
		sessionList: (serviceId, limit = 30) => call(serviceId, API_BY_NAME.sessionList, { limit }),
		previewGet: (serviceId) => call(serviceId, API_BY_NAME.previewGet),
		linkCreate: (serviceId, args = {}) => call(serviceId, API_BY_NAME.linkCreate, args),
		// args: { linkId, name?, passcode?, isEnabled?, expireHour? }; a key left out is not changed
		linkUpdate: (serviceId, args) => call(serviceId, API_BY_NAME.linkUpdate, args),
		linkRemove: (serviceId, linkId) => call(serviceId, API_BY_NAME.linkRemove, { linkId }),
	};
}
