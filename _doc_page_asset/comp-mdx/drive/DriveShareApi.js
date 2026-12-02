// The client of the share service (doc/share-contract.md): the page asks it over https with CORS,
// with the token of the session of the drive's auth provider. Every answer is { code, message,
// data }, an answer AWS gave itself (the 401 of the authorizer, a 429, a 413) turned into that
// shape by its status, so nothing above sees another shape. -9: the service was not reached.
//
//   url            the base url of the http api of the share service
//   credentialGet  () => Promise<{ code, data: { token }, message }>

const CODE_UNREACHABLE = -9;

export function driveShareApiCreate({ url, credentialGet }) {
	const base = String(url ?? '').replace(/\/+$/, '');
	const request = async (method, route, args = {}, { isPublic = false } = {}) => {
		const headerMap = {};
		if (!isPublic) {
			const credential = await credentialGet();
			if (credential.code !== 0) return { code: credential.code, message: credential.message, data: null };
			headerMap.Authorization = `Bearer ${credential.data.token}`;
		}
		let target = `${base}${route}`;
		const init = { method, headers: headerMap, cache: 'no-store' };
		if (method === 'GET') {
			const query = Object.entries(args).filter(([, value]) => value !== undefined && value !== null && value !== '')
				.map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`).join('&');
			if (query) target += `?${query}`;
		} else {
			headerMap['Content-Type'] = 'application/json';
			init.body = JSON.stringify(args);
		}
		let response;
		try {
			response = await fetch(target, init);
		} catch (error) {
			return { code: CODE_UNREACHABLE, message: `the share service was not reached (${String(error?.message ?? error)})`, data: null };
		}
		const payload = await response.json().catch(() => undefined);
		if (!payload || typeof payload.code !== 'number') {
			if (response.status === 401) return { code: -7, message: 'the share service did not accept the session: sign in again', data: null };
			if (response.status === 403) return { code: -8, message: 'the share service refused the request', data: null };
			if (response.status === 429) return { code: -10, message: 'the share service is asked too often: wait a while', data: null };
			if (response.status === 413) return { code: -10, message: 'the request is larger than the share service takes', data: null };
			return { code: -1, message: `the share service answered ${response.status} without a result`, data: null };
		}
		return { code: payload.code, message: String(payload.message ?? ''), data: payload.data ?? null };
	};
	const timeZone = () => {
		const hour = Math.round(-new Date().getTimezoneOffset() / 60);
		return `${hour >= 0 ? '+' : '-'}${String(Math.abs(hour)).padStart(2, '0')}`;
	};
	return {
		statusGet: () => request('GET', '/status', {}, { isPublic: true }),
		accountGet: () => request('GET', '/account'),
		shareList: () => request('GET', '/share/list'),
		shareGet: (shareId) => request('GET', '/share/get', { shareId }),
		shareCreate: ({ title, fileList }) => request('POST', '/share/create', { title, fileList, timeZone: timeZone() }),
		shareUpload: ({ shareId, pathList }) => request('POST', '/share/upload', { shareId, pathList }),
		sharePublish: (shareId) => request('POST', '/share/publish', { shareId, timeZone: timeZone() }),
		shareRevoke: (shareId) => request('POST', '/share/revoke', { shareId, timeZone: timeZone() }),
		shareRemove: (shareId) => request('POST', '/share/remove', { shareId }),
	};
}

// one file of a share sent to its signed url: { code, message }
export async function driveShareFilePut(upload, bytes) {
	try {
		const response = await fetch(upload.url, { method: upload.method ?? 'PUT', headers: upload.headerMap ?? {}, body: bytes });
		if (response.ok) return { code: 0, message: '' };
		return { code: -1, message: `${upload.path} was refused by the bucket (${response.status})` };
	} catch (error) {
		return { code: CODE_UNREACHABLE, message: `${upload.path} was not sent (${String(error?.message ?? error)})` };
	}
}

export const DRIVE_SHARE_STATE_TEXT = {
	uploading: 'being sent', deploying: 'being deployed', ready: 'ready', revoking: 'being revoked', revoked: 'revoked', failed: 'failed',
};

export const driveShareStateIsMoving = (state) => state === 'deploying' || state === 'revoking' || state === 'uploading';
