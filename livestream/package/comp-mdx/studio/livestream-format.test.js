import assert from 'node:assert/strict';
import test from 'node:test';
import {
	bitrateText, channelNewReasonGet, channelPlaceBuild, clockOffsetGet, costSoFarGet, costText, countdownText, delayText, endReasonText, framerateText,
	levelPartGet, linkStateGet, linkUrlShort, pictureText, placeRead, priceText, profilePriceGet, sessionLeftMs, sessionSpanMs, settingConfigBuild,
	settingIsDirty, settingMerge, spanText, stateLineGet, stateSaysGet,
} from './livestream-format.js';

test('a place is the channels, or one channel', () => {
	assert.deepEqual(placeRead('/'), { id: '', rest: [] });
	assert.deepEqual(placeRead('/w7abc'), { id: 'w7abc', rest: [] });
	assert.deepEqual(placeRead('/w7abc/more'), { id: 'w7abc', rest: ['more'] });
	assert.equal(channelPlaceBuild('w7abc'), '/w7abc');
	assert.equal(channelPlaceBuild(''), '/');
});

test('the state of a channel is a word and a tone', () => {
	assert.deepEqual(stateSaysGet('offline'), { label: 'Off air', tone: 'plain' });
	assert.deepEqual(stateSaysGet('starting'), { label: 'Starting', tone: 'busy' });
	assert.deepEqual(stateSaysGet('live'), { label: 'Live', tone: 'ok' });
	assert.deepEqual(stateSaysGet('failed'), { label: 'Failed', tone: 'error' });
	assert.equal(stateSaysGet('').label, 'Off air');
	assert.equal(stateLineGet('ready'), 'Ready: nobody sends yet');
	assert.equal(stateLineGet('offline'), '');
	assert.equal(endReasonText('idle'), 'nobody sent for too long');
	assert.equal(endReasonText('somethingNew'), 'somethingNew');
});

test('a watch link says what a viewer meets', () => {
	assert.equal(linkStateGet({ isEnabled: true }).label, 'On');
	assert.equal(linkStateGet({ isEnabled: false }).label, 'Off');
	assert.equal(linkStateGet({ isEnabled: true, isEnded: true }).label, 'Ended');
	assert.equal(linkStateGet({ isEnabled: true, isLocked: true }).label, 'Locked');
	assert.equal(linkUrlShort('https://d1.cloudfront.net/watch/?c=w7abcdefgh1&l=0123456789abcdef'), 'd1.cloudfront.net/…456789abcdef');
	assert.equal(linkUrlShort('https://edge.example/watch/'), 'edge.example/watch/');
});

test('a countdown reads as a clock', () => {
	assert.equal(countdownText(5400000), '1:30:00');
	assert.equal(countdownText(65000), '1:05');
	assert.equal(countdownText(999), '0:00');
	assert.equal(countdownText(-5), '0:00');
	assert.equal(spanText(45000), '45 s');
	assert.equal(spanText(600000), '10 min');
	assert.equal(spanText(3900000), '1 h 5 min');
	assert.equal(spanText(7200000), '2 h');
});

test('the time left is counted against the clock of the service', () => {
	const session = { isOpen: true, timeNowMs: 1000000, timeCreatedMs: 900000, timeEndPlannedMs: 1600000, engine: { pricePerHourUsd: 0.072 } };
	// this machine is 5 s behind the service
	const offset = clockOffsetGet(session, 995000);
	assert.equal(offset, 5000);
	assert.equal(sessionLeftMs(session, 995000, offset), 600000);
	assert.equal(sessionLeftMs(session, 2000000, offset), 0);
	assert.equal(sessionSpanMs(session, 995000, offset), 100000);
	assert.equal(sessionSpanMs({ isOpen: false, durationMs: 42000 }, 5, 0), 42000);
	assert.equal(clockOffsetGet(null, 1), 0);
	// 100 s of an engine at $0.072 an hour
	assert.ok(Math.abs(costSoFarGet(session, 995000, offset) - 0.002) < 1e-9);
});

test('a cost is said as about', () => {
	assert.equal(priceText(0.0216), '$0.022');
	assert.equal(priceText(0.0912), '$0.091');
	assert.equal(priceText(0.09), '$0.09');
	assert.equal(priceText(1.5), '$1.50');
	assert.equal(priceText(0), '$0');
	assert.equal(costText(0), '$0');
	assert.equal(costText(0.004), 'under $0.01');
	assert.equal(costText(0.034), 'about $0.03');
	assert.equal(profilePriceGet({ pricePerHourUsd: { 'ap-northeast-1': 0.02, 'us-east-1': 0.01 } }, 'us-east-1'), 0.01);
	assert.equal(profilePriceGet({ pricePerHourUsd: { 'ap-northeast-1': 0.02 } }, 'eu-west-1'), 0.02);
	assert.equal(profilePriceGet({}, 'x'), 0);
});

test('what is received is said in its units', () => {
	assert.equal(bitrateText(2400000), '2.4 Mbps');
	assert.equal(bitrateText(128000), '128 kbps');
	assert.equal(bitrateText(0), '—');
	assert.equal(pictureText(1280, 720), '1280 × 720');
	assert.equal(pictureText(0, 0), '—');
	assert.equal(framerateText(29.97), '30 fps');
	assert.equal(delayText(182.4), '182 ms');
	assert.equal(delayText(undefined), '—');
	assert.equal(levelPartGet(0), 0);
	assert.ok(levelPartGet(0.01) > 0.1);
	assert.equal(levelPartGet(4), 1);
});

test('a draft of the settings lies over what the channel says', () => {
	const setting = { profile: 'passthrough', region: 'ap-northeast-1', durationMinute: 120, idleStopMinute: 15, isLlhlsOn: true };
	assert.equal(settingIsDirty(setting, {}), false);
	assert.equal(settingIsDirty(setting, { durationMinute: 120 }), false);
	assert.equal(settingIsDirty(setting, { durationMinute: 90 }), true);
	assert.equal(settingMerge(setting, { region: 'us-east-1' }).region, 'us-east-1');
	assert.deepEqual(settingConfigBuild(setting, { isLlhlsOn: false }), { ...setting, isLlhlsOn: false });
});

test('why no channel is made is said from the usage of the template', () => {
	assert.match(channelNewReasonGet(undefined), /may not use/);
	assert.equal(channelNewReasonGet({ status: 'ready', usage: { isAllowed: true, instanceCount: 1, instanceCountMax: 3 } }), '');
	assert.match(channelNewReasonGet({ status: 'ready', usage: { isAllowed: true, instanceCount: 3, instanceCountMax: 3 } }), /as many channels as it may \(3\)/);
	assert.match(channelNewReasonGet({ status: 'ready', usage: { isAllowed: false, instanceCount: 0, instanceCountMax: 3 } }), /may not make a channel/);
	assert.equal(channelNewReasonGet({ status: 'error', message: 'its provider is gone' }), 'its provider is gone');
});
