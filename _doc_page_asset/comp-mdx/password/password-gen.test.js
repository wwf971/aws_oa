import assert from 'node:assert/strict';
import test from 'node:test';
import { PASSWORD_SET_LIST, passwordEntropyBits, passwordGenerate, passwordOptionRead } from './password-gen.js';

test('a password holds every set chosen, from those sets only, at the length asked', () => {
	const option = passwordOptionRead({ length: 20, setList: ['lower', 'digit', 'symbol'] });
	for (let round = 0; round < 200; round++) {
		const password = passwordGenerate(option);
		assert.equal(password.length, 20);
		assert.match(password, /^[a-z0-9!#$%&*+\-=?@^_~]+$/);
		assert.match(password, /[a-z]/);
		assert.match(password, /[0-9]/);
		assert.match(password, /[!#$%&*+\-=?@^_~]/);
	}
	const clear = passwordOptionRead({ length: 64, isClear: true });
	for (let round = 0; round < 50; round++) assert.doesNotMatch(passwordGenerate(clear), /[lIO01]/);
});

test('every character is equally likely: rejection sampling, no modulo bias', () => {
	const option = { length: 8, setIdList: ['digit'], isClear: false };
	const countByChar = new Map();
	for (let round = 0; round < 4000; round++) for (const char of passwordGenerate(option)) countByChar.set(char, (countByChar.get(char) ?? 0) + 1);
	const mean = (4000 * 8) / 10;
	for (const count of countByChar.values()) assert.ok(Math.abs(count - mean) < mean * 0.08, `${count} against ${mean}`);
});

test('the options read with their bounds, and the strength they give', () => {
	assert.deepEqual(passwordOptionRead({}), { length: 24, setIdList: PASSWORD_SET_LIST.map((one) => one.id), isClear: false, count: 3 });
	assert.equal(passwordOptionRead({ length: 3 }).length, 8);
	assert.equal(passwordOptionRead({ length: 999 }).length, 128);
	assert.deepEqual(passwordOptionRead({ setList: ['nothing'] }).setIdList, ['lower', 'upper', 'digit']);
	assert.equal(passwordEntropyBits({ length: 24, setIdList: ['lower', 'upper', 'digit', 'symbol'], isClear: false }), 149, '24 characters of 76');
	assert.throws(() => passwordGenerate({ length: 2, setIdList: ['lower', 'upper', 'digit'], isClear: false }), /shorter than the sets/);
});
