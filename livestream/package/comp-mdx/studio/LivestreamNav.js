import { channelPlaceBuild, placeRead } from './livestream-format.js';

// The places of the console as a tree of paths, for the path-based view of cloud-dev-vis
// (PathNav.js: pathNavBuild, PathNavBar). A place is what the console shows at one time:
//
//   /                 the channels of the account
//   /{serviceId}      one channel, as a studio
//
// The tree is read from the state of the console as it is now (LivestreamStore): a place whose
// channel is gone (removed) is no place, and the view shows the one above it.

export function livestreamNavProviderBuild(store, serviceName) {
	return {
		root: '/',
		isFound: (path) => {
			const place = placeRead(path);
			if (!place.id) return true;
			if (place.rest.length > 0) return false;
			// before the account is read nothing says a channel is gone
			if (!store.isServed) return true;
			return Boolean(store.instanceGet(place.id));
		},
		labelGet: (path) => {
			const place = placeRead(path);
			if (!place.id) return serviceName;
			return store.instanceGet(place.id)?.name ?? place.id;
		},
		childListGet: (path) => {
			if (placeRead(path).id) return [];
			return store.channelList.map((one) => ({ path: channelPlaceBuild(one.serviceId), label: one.name }));
		},
	};
}
