// Runs the edge function (edge-function.js) on this machine, for ../test.py: the file as it is
// deployed, with stand-ins for the two modules only CloudFront has (`cloudfront`: the key value
// store; `crypto`: the one of node). It reads one json value from the standard input and writes
// one to the standard output:
//
//   in   { entryByName: { name: text }, timeNowSec, requestList: [{ host, uri, queryText, cookieByName }] }
//   out  [{ kind: "object", key } | { kind: "redirect", status, location } | { kind: "none", status }]
//
// the same shape ../backend/deploy_edge.py (request_resolve) answers, so the two are compared
// request by request.
//
//   node edge-run.mjs < requests.json
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

const input = JSON.parse(fs.readFileSync(0, 'utf-8'));
const dir = path.dirname(fileURLToPath(import.meta.url));
// the function as deployed: two imports CloudFront resolves, then plain code with `handler`
const source = fs.readFileSync(path.join(dir, 'edge-function.js'), 'utf-8')
	.replace("import cf from 'cloudfront';", '')
	.replace("import crypto from 'crypto';", '');
const cf = {
	kvs: () => ({
		get: async (name) => {
			if (!(name in input.entryByName)) throw new Error('KeyNotFound');
			return input.entryByName[name];
		},
	}),
};
// the clock of the function is the one the caller names
class DateFixed extends Date {
	static now() { return input.timeNowSec * 1000; }
}
const context = vm.createContext({ cf, crypto, Date: DateFixed, JSON, Math, Number, String, encodeURIComponent });
vm.runInContext(`${source}\nglobalThis.handler = handler;`, context);

function queryRead(queryText) {
	const querystring = {};
	for (const part of String(queryText || '').split('&')) {
		if (!part) continue;
		const index = part.indexOf('=');
		querystring[index < 0 ? part : part.slice(0, index)] = { value: index < 0 ? '' : part.slice(index + 1) };
	}
	return querystring;
}

const answerList = [];
for (const one of input.requestList) {
	const request = {
		method: 'GET',
		uri: one.uri,
		querystring: queryRead(one.queryText),
		headers: { host: { value: one.host } },
		cookies: Object.fromEntries(Object.entries(one.cookieByName || {}).map(([name, value]) => [name, { value }])),
	};
	const result = await context.handler({ request });
	if (result === request) answerList.push({ kind: 'object', key: request.uri.slice(1) });
	else if (result.statusCode === 404) answerList.push({ kind: 'none', status: 404 });
	else answerList.push({ kind: 'redirect', status: result.statusCode, location: result.headers.location.value });
}
process.stdout.write(JSON.stringify(answerList));
