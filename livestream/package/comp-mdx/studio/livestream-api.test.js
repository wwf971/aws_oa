import assert from 'node:assert/strict';
import test from 'node:test';
import { API_BY_NAME, livestreamApiBuild } from './livestream-api.js';

// a subsystem client that only notes what it was asked
function subsystemFake() {
	const askedList = [];
	const note = (route) => async (args) => {
		askedList.push({ route, args });
		return { code: 0, message: '', data: {} };
	};
	return {
		askedList,
		subsystem: {
			url: 'https://subsystem.example', statusGet: note('status'), overviewGet: note('overview'), actionGet: note('actionGet'), actionList: note('actionList'),
			instanceCreate: note('instanceCreate'), instanceUpdate: note('instanceUpdate'), instanceDelete: note('instanceDelete'), apiCall: note('apiCall'),
		},
	};
}

test('a channel is made, named, set and removed as an instance of the subsystem', async () => {
	const { subsystem, askedList } = subsystemFake();
	const api = livestreamApiBuild(subsystem);
	assert.equal(api.url, 'https://subsystem.example');
	await api.channelCreate();
	await api.channelRename('s1', 'Lessons');
	await api.channelSettingSet('s1', { profile: 'passthrough' });
	await api.channelRemove('s1');
	assert.deepEqual(askedList, [
		{ route: 'instanceCreate', args: { templateName: 'livestream' } },
		{ route: 'instanceUpdate', args: { serviceId: 's1', name: 'Lessons' } },
		{ route: 'instanceUpdate', args: { serviceId: 's1', config: { profile: 'passthrough' } } },
		{ route: 'instanceDelete', args: { serviceId: 's1' } },
	]);
});

test('everything else is an api of the service, asked as that instance', async () => {
	const { subsystem, askedList } = subsystemFake();
	const api = livestreamApiBuild(subsystem);
	await api.channelGet('s1');
	await api.sessionStart('s1', 90);
	await api.sessionStart('s1');
	await api.sessionExtend('s1', 30);
	await api.sessionList('s1');
	await api.linkCreate('s1');
	await api.linkUpdate('s1', { linkId: 'l1', isEnabled: false });
	await api.linkRemove('s1', 'l1');
	assert.deepEqual(askedList.map((one) => one.route), Array(8).fill('apiCall'));
	assert.deepEqual(askedList.map((one) => one.args.target), Array(8).fill({ serviceId: 's1' }));
	assert.deepEqual(askedList.map((one) => [one.args.api, one.args.params]), [
		['channelGet', {}],
		['sessionStart', { durationMinute: 90 }],
		['sessionStart', { durationMinute: 0 }],
		['sessionExtend', { minute: 30 }],
		['sessionList', { limit: 30 }],
		['linkCreate', {}],
		['linkUpdate', { linkId: 'l1', isEnabled: false }],
		['linkRemove', { linkId: 'l1' }],
	]);
});

test('every api of the map is one the client calls', () => {
	const { subsystem } = subsystemFake();
	const api = livestreamApiBuild(subsystem);
	for (const name of Object.keys(API_BY_NAME)) assert.equal(typeof api[name], 'function', name);
});

test('a studio of another template name asks for that one', async () => {
	const { subsystem, askedList } = subsystemFake();
	await livestreamApiBuild(subsystem, 'livestream-test').channelCreate();
	assert.deepEqual(askedList[0].args, { templateName: 'livestream-test' });
});
