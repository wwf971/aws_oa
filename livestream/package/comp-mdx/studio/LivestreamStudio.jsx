import { observer } from 'mobx-react-lite';
import { TEMPLATE_NAME, placeRead } from './livestream-format.js';
import { LivestreamDialog, LivestreamMenu } from './LivestreamDialog.jsx';
import { livestreamNavProviderBuild } from './LivestreamNav.js';
import { PlaceChannel } from './LivestreamPlaceChannel.jsx';
import { PlaceChannelList } from './LivestreamPlaceList.jsx';
import { LivestreamStore } from './LivestreamStore.js';
import './Livestream.css';

// The console of the livestream: what one console of the remote backend is (its spec), for the
// frame every console shares (remote-console: RemoteConsole.jsx: the bar with the path, the note
// line, the place, who is served). Here: where the service is asked, its places, what opens over it.
//
//   /                 the channels of the account                LivestreamPlaceList.jsx
//   /{serviceId}      one channel, as a studio                   LivestreamPlaceChannel.jsx
//
// WHERE THE SERVICE IS ASKED is not said by the object of the console and not by this package: the
// doc page says it (.doc-page/service.yaml: a service backend, and that the page relies on the
// service template "livestream"), the service layer of the page resolves it, and the console asks
// that backend, a backend service subsystem, for the channels of the account signed in. So the same console
// works wherever the page is placed, and nothing here is an address of the livestream.

const MISSING_TEXT = 'This doc page names no service backend for the livestream (.doc-page/service.yaml: backendList, requireList).';

// what the service layer of the page resolved for the template: the backend its requirement names
function remoteOfRequireGet(stores, templateName) {
	const serviceStore = stores?.serviceStore;
	const require = serviceStore?.requireGet?.(templateName);
	const backendId = require?.state?.backendId || require?.backend || '';
	const backend = backendId ? serviceStore?.backendGet?.(backendId) : undefined;
	if (!backend) return { url: '', authProvider: '', missingText: MISSING_TEXT };
	return {
		url: String(backend.config?.url ?? ''),
		authProvider: String(serviceStore.backendProviderRefGet?.(backend) ?? backend.auth?.provider ?? ''),
		missingText: `The service backend ${backend.id} of this doc page says no address (.doc-page/service.yaml: backendList, config.url).`,
		authMissingText: `the livestream asks for an account, and the service backend ${backend.id} of this doc page names no auth provider (.doc-page/service.yaml: backendList, auth.provider)`,
	};
}

// what lies at a path
const LivestreamPlace = observer(function LivestreamPlace({ store, go, path }) {
	const place = placeRead(path);
	if (place.id) return <PlaceChannel store={store} go={go} serviceId={place.id} />;
	return <PlaceChannelList store={store} go={go} />;
});

function LivestreamOverlay({ store, go }) {
	return (
		<>
			<LivestreamMenu store={store} go={go} />
			<LivestreamDialog store={store} go={go} />
		</>
	);
}

function specBuild(templateName) {
	return {
		stateKey: 'livestream',
		metadataKey: 'livestream',
		word: 'livestream',
		nameDefault: 'Livestream',
		remoteGet: ({ stores }) => remoteOfRequireGet(stores, templateName),
		storeMake: () => new LivestreamStore({ templateName }),
		navProviderBuild: livestreamNavProviderBuild,
		Place: LivestreamPlace,
		Overlay: LivestreamOverlay,
		className: 'livestream-console',
	};
}

// the spec of a studio: one per service template name (metadata.livestream.template of the object;
// "livestream" when absent), kept, so the frame is handed the same spec at every draw
const specByTemplateName = new Map();

export function livestreamConsoleSpecGet(service) {
	const templateName = String(service?.object?.metadata?.livestream?.template || TEMPLATE_NAME);
	if (!specByTemplateName.has(templateName)) specByTemplateName.set(templateName, specBuild(templateName));
	return specByTemplateName.get(templateName);
}
