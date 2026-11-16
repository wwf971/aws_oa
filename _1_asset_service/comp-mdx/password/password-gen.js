// Strong random passwords, made in the page (doc/README.md#the-password-generator): every
// character drawn uniformly from the sets chosen, by the random numbers of Web Crypto (rejection
// sampling, so no character is likelier than another), with at least one character of each set.
// Nothing is kept: a password lives in the block until the page is left.

export const PASSWORD_SET_LIST = [
	{ id: 'lower', label: 'a-z', text: 'abcdefghijklmnopqrstuvwxyz', textClear: 'abcdefghijkmnpqrstuvwxyz' },
	{ id: 'upper', label: 'A-Z', text: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', textClear: 'ABCDEFGHJKLMNPQRSTUVWXYZ' },
	{ id: 'digit', label: '0-9', text: '0123456789', textClear: '23456789' },
	{ id: 'symbol', label: '!#%', text: '!#$%&*+-=?@^_~', textClear: '!#$%&*+-=?@^_~' },
];
export const PASSWORD_LENGTH_MIN = 8;
export const PASSWORD_LENGTH_MAX = 128;

// what a block says, read with the defaults: { length, setIdList, isClear, count }
export function passwordOptionRead(data = {}) {
	const length = Number(data.length);
	const setIdList = (Array.isArray(data.setList) ? data.setList : PASSWORD_SET_LIST.map((one) => one.id)).filter((id) => PASSWORD_SET_LIST.some((one) => one.id === id));
	const count = Number(data.count);
	return {
		length: Number.isFinite(length) ? Math.max(PASSWORD_LENGTH_MIN, Math.min(PASSWORD_LENGTH_MAX, Math.round(length))) : 24,
		setIdList: setIdList.length ? setIdList : ['lower', 'upper', 'digit'],
		// clear: the characters easily mistaken for one another (l 1 I, O 0) left out
		isClear: data.isClear === true,
		count: Number.isFinite(count) ? Math.max(1, Math.min(10, Math.round(count))) : 3,
	};
}

function randomBelow(random, bound) {
	const limit = Math.floor(0x100000000 / bound) * bound;
	const word = new Uint32Array(1);
	for (;;) {
		random(word);
		if (word[0] < limit) return word[0] % bound;
	}
}

// random(array) fills an array with random numbers: crypto.getRandomValues by default
export function passwordGenerate({ length, setIdList, isClear }, random = (array) => globalThis.crypto.getRandomValues(array)) {
	const setList = PASSWORD_SET_LIST.filter((one) => setIdList.includes(one.id)).map((one) => (isClear ? one.textClear : one.text));
	if (setList.length === 0) throw new Error('choose one set of characters at least');
	if (length < setList.length) throw new Error('the password is shorter than the sets it must hold');
	const alphabet = setList.join('');
	for (;;) {
		let password = '';
		for (let index = 0; index < length; index++) password += alphabet[randomBelow(random, alphabet.length)];
		// drawn again until every set is in it, which keeps every password equally likely
		// among those holding every set
		if (setList.every((set) => [...password].some((char) => set.includes(char)))) return password;
	}
}

export function passwordAlphabetSizeGet({ setIdList, isClear }) {
	return PASSWORD_SET_LIST.filter((one) => setIdList.includes(one.id)).reduce((sum, one) => sum + (isClear ? one.textClear : one.text).length, 0);
}

// the strength: bits of entropy of a password drawn so (slightly less once every set is required)
export function passwordEntropyBits(option) {
	return Math.floor(option.length * Math.log2(Math.max(1, passwordAlphabetSizeGet(option))));
}
