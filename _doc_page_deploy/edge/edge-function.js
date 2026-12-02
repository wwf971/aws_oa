// The edge of the deployment service on AWS: a CloudFront function (viewer request, runtime
// cloudfront-js-2.0) on the one distribution every target is answered by. It decides what a
// request of a visitor is answered with, from the entries the service keeps in the key value
// store of the function:
//
//   t/{key}   the entry of a target: { p: the prefix of the files it shows, g: 1 when a visitor
//             needs the way in, e: the epoch of its audience }; a target that shows a product
//             may add w: the words of its ways in, n: the query its bare address is sent on with
//   h/{host}  the key of the target a host is an address of
//   s/gate    the secret the tokens of the way in are signed with
//
//   GET https://{edge}/{key}/guide/          t/{key}
//   GET https://docs.example.dev/guide/      h/docs.example.dev, then t/{key}
//     -> no entry                       404
//     -> g = 0                          the request goes on to /{p}/guide/index.html
//     -> g = 1, a cookie that holds     the same
//     -> g = 1, else                    302 {base}__gate/?key={key}&to=guide/
//     -> {base}__gate/…                 goes on to /_system/gate/…   (the way in: always)
//   a product:
//     -> {base}{word of a way in}       302 {base}__gate/?key={key}&gate={word}
//     -> {base}, let in, no query       302 {base}?{n}
//
// It mirrors ../backend/deploy_edge.py (request_resolve) line for line: change both. ../test.py
// runs the two on the same requests (edge-run.mjs loads this file with a stand-in for the module
// `cloudfront`).
//
// The function runs before the cache of CloudFront is asked, at every request: what it lets
// through may be answered from the cache, what it turns away never is.
import cf from 'cloudfront';
import crypto from 'crypto';

const kvs = cf.kvs();

const GATE_DIR = '__gate';
const GATE_PREFIX = '/_system/gate/';
const COOKIE_PREFIX = 'rdg_';
const TOKEN_VERSION = 'v1';
const INDEX_NAME = 'index.html';

async function entryGet(name) {
	try {
		return await kvs.get(name);
	} catch (error) {
		// no such key
		return null;
	}
}

function answerNone() {
	return {
		statusCode: 404,
		statusDescription: 'Not Found',
		headers: { 'content-type': { value: 'text/plain; charset=utf-8' }, 'cache-control': { value: 'no-store' } },
		body: 'Nothing is here.',
	};
}

function answerRedirect(status, location) {
	return {
		statusCode: status,
		statusDescription: status === 301 ? 'Moved Permanently' : 'Found',
		headers: { location: { value: location }, 'cache-control': { value: 'no-store' } },
	};
}

// the runtime of cloudfront functions is not the one of node: no for…of, no destructuring, no
// spread. the ensure script runs this file at cloudfront itself after publishing it
// (../ensure_architect.py: edge_function_check), since ../test.py runs it in node only
function queryTextGet(querystring) {
	const partList = [];
	Object.keys(querystring).forEach((name) => {
		const one = querystring[name];
		const valueList = one.multiValue ? one.multiValue.map((each) => each.value) : [one.value];
		valueList.forEach((value) => {
			partList.push(value === '' ? name : `${name}=${value}`);
		});
	});
	return partList.join('&');
}

// the user id a token was given to, or null: another target, expired, given before the
// audience changed, or not signed by this secret
function tokenCheck(secret, key, token, timeNowSec, epoch) {
	const partList = String(token || '').split('.');
	if (partList.length !== 5 || partList[0] !== TOKEN_VERSION) return null;
	const expireText = partList[1];
	const epochText = partList[2];
	const userId = partList[3];
	if (!/^[0-9]+$/.test(expireText) || !/^[0-9]+$/.test(epochText) || !/^[0-9a-zA-Z]+$/.test(userId)) return null;
	if (Number(expireText) <= timeNowSec || Number(epochText) !== Number(epoch)) return null;
	const message = `${TOKEN_VERSION}.${key}.${Number(expireText)}.${Number(epochText)}.${userId}`;
	const signature = crypto.createHmac('sha256', secret).update(message).digest('hex');
	return signature === partList[4] ? userId : null;
}

async function handler(event) {
	const request = event.request;
	const uri = request.uri;
	const host = request.headers.host ? request.headers.host.value.toLowerCase() : '';
	const queryText = queryTextGet(request.querystring || {});
	let key = await entryGet(`h/${host}`);
	let base;
	let rest;
	if (key) {
		base = '/';
		rest = uri.slice(1);
	} else {
		const segment = uri.split('/')[1] || '';
		if (!segment) return answerNone();
		key = segment;
		if (uri === `/${segment}`) return answerRedirect(301, `/${segment}/${queryText ? `?${queryText}` : ''}`);
		base = `/${segment}/`;
		rest = uri.slice(base.length);
	}
	if (rest === GATE_DIR || rest.startsWith(`${GATE_DIR}/`)) {
		const inner = rest.slice(GATE_DIR.length + 1);
		request.uri = GATE_PREFIX + (inner && !inner.endsWith('/') ? inner : inner + INDEX_NAME);
		return request;
	}
	const text = await entryGet(`t/${key}`);
	if (!text) return answerNone();
	const entry = JSON.parse(text);
	// a way in of a product, by its word
	const word = rest.endsWith('/') ? rest.slice(0, -1) : rest;
	if (word && entry.w && entry.w.indexOf(word) >= 0) {
		return answerRedirect(302, `${base}${GATE_DIR}/?key=${key}&gate=${word}`);
	}
	if (entry.g) {
		const cookie = request.cookies ? request.cookies[COOKIE_PREFIX + key] : undefined;
		const secret = await entryGet('s/gate');
		const userId = secret ? tokenCheck(secret, key, cookie ? cookie.value : '', Math.floor(Date.now() / 1000), entry.e || 0) : null;
		if (userId === null) {
			const to = rest + (queryText ? `?${queryText}` : '');
			return answerRedirect(302, `${base}${GATE_DIR}/?key=${key}&to=${encodeURIComponent(to)}`);
		}
	}
	// the bare address of a product leads to its entry
	if (entry.n && !rest && !queryText) return answerRedirect(302, `${base}?${entry.n}`);
	const path = rest && !rest.endsWith('/') ? rest : rest + INDEX_NAME;
	request.uri = `/${entry.p}/${path}`;
	return request;
}
