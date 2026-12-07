// The edge of the livestream service: a CloudFront function (viewer request, runtime
// cloudfront-js-2.0) on the one distribution everything a browser opens goes through
// (../livestream_impl.md#the-edge). It sends a request for a channel to the engine that channel
// has on air, from the entries the provider keeps in the key value store of the function:
//
//   e/{serviceId}   { d: the public name of the machine of the engine, p: its signalling port }
//                   written when an engine reports ready, removed when its session ends
//
//   wss://{edge}/e/{serviceId}/app/stream?t=…               the signalling of a viewer
//   https://{edge}/e/{serviceId}/app/stream/llhls.m3u8?t=…  LL-HLS
//   https://{edge}/e/{serviceId}/app/stream?direction=whip&key=…   a sender by WHIP
//     -> an entry      the origin of THIS request becomes http://{d}:{p}, its path /app/stream…
//                      (the query, the method, the body and the headers go on as they are)
//     -> no entry      503 { code: -4, message: "the channel is not on air" }
//     -> OPTIONS, no   204 with the cors headers (a browser asks before it reads the 503)
//        entry
//   anything not below /e/   the bucket of the edge (the watch page): a folder is answered with
//                            its index.html, /watch is sent on to /watch/
//
// The engine speaks plain http on its machine; https ends here. The media of WebRTC does not come
// this way (udp, straight between a browser and the machine).
//
// The runtime of cloudfront functions is not the one of node: no for…of, no destructuring, no
// spread. ../engine_architect.py runs this file at cloudfront itself after publishing it
// (edge_function_check).
import cf from 'cloudfront';

const kvs = cf.kvs();

const PREFIX = '/e/';
const ENTRY_PREFIX = 'e/';
const PORT_DEFAULT = 3333;
const ID_REGEX = /^[0-9a-z]{1,32}$/;
const INDEX_NAME = 'index.html';
const WATCH_DIR = '/watch';

const CORS_HEADERS = {
	'access-control-allow-origin': { value: '*' },
	'access-control-allow-methods': { value: 'GET, POST, PATCH, DELETE, OPTIONS' },
	'access-control-allow-headers': { value: 'authorization, content-type, if-match' },
	'access-control-max-age': { value: '60' },
	'cache-control': { value: 'no-store' },
};

async function entryGet(name) {
	try {
		return await kvs.get(name, { format: 'json' });
	} catch (error) {
		// no such key
		return null;
	}
}

function answerOffAir(method) {
	if (method === 'OPTIONS') {
		return { statusCode: 204, statusDescription: 'No Content', headers: CORS_HEADERS };
	}
	const headers = { 'content-type': { value: 'application/json; charset=utf-8' } };
	Object.keys(CORS_HEADERS).forEach((name) => {
		headers[name] = CORS_HEADERS[name];
	});
	return {
		statusCode: 503,
		statusDescription: 'Service Unavailable',
		headers: headers,
		body: JSON.stringify({ code: -4, message: 'the channel is not on air' }),
	};
}

// a request for the bucket of the edge: a bucket has no index of a folder by itself
function bucketRequest(request) {
	const uri = request.uri;
	if (uri === WATCH_DIR) {
		const queryText = queryTextGet(request.querystring || {});
		return {
			statusCode: 301,
			statusDescription: 'Moved Permanently',
			headers: { location: { value: WATCH_DIR + '/' + (queryText ? '?' + queryText : '') }, 'cache-control': { value: 'no-store' } },
		};
	}
	if (uri.charAt(uri.length - 1) === '/') request.uri = uri + INDEX_NAME;
	return request;
}

function queryTextGet(querystring) {
	const partList = [];
	Object.keys(querystring).forEach((name) => {
		const one = querystring[name];
		const valueList = one.multiValue ? one.multiValue.map((each) => each.value) : [one.value];
		valueList.forEach((value) => {
			partList.push(value === '' ? name : name + '=' + value);
		});
	});
	return partList.join('&');
}

async function handler(event) {
	const request = event.request;
	const uri = request.uri;
	if (uri.indexOf(PREFIX) !== 0) return bucketRequest(request);
	const rest = uri.slice(PREFIX.length);
	const slash = rest.indexOf('/');
	const serviceId = slash < 0 ? rest : rest.slice(0, slash);
	if (!ID_REGEX.test(serviceId)) return answerOffAir(request.method);
	const entry = await entryGet(ENTRY_PREFIX + serviceId);
	if (!entry || !entry.d) return answerOffAir(request.method);
	cf.updateRequestOrigin({
		domainName: entry.d,
		customOriginConfig: { port: Number(entry.p) || PORT_DEFAULT, protocol: 'http', sslProtocols: ['TLSv1.2'] },
	});
	request.uri = slash < 0 ? '/' : rest.slice(slash);
	return request;
}
