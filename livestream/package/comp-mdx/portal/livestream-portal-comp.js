import { createElement, Fragment } from 'react';
import { compDefine, compIconDefine } from '@wwf971/react-doc';
import { LivestreamPortal } from './LivestreamPortal.jsx';

// The portal of a livestream studio (../../type.yaml: portalList of livestream.studio;
// @react-doc/main/doc_page_impl_portal.md): the console in the whole window, its place in the address.
// its icon: a sender in the middle, what it sends going out both ways
const LivestreamPortalIcon = compIconDefine(createElement(Fragment, null,
	createElement('circle', { cx: 12, cy: 12, r: 2.2 }),
	createElement('path', { d: 'M8.2 8.2a5.4 5.4 0 0 0 0 7.6M15.8 8.2a5.4 5.4 0 0 1 0 7.6' }),
	createElement('path', { d: 'M5.4 5.4a9.3 9.3 0 0 0 0 13.2M18.6 5.4a9.3 9.3 0 0 1 0 13.2' }),
));

export const LivestreamPortalDefine = compDefine(LivestreamPortal, {
	placementList: ['portal'],
	expose: {
		meta: {
			label: 'Livestream: the portal',
			description: 'The channels of the account as an app of its own in the whole window: every channel an address, on air only while its owner says so.',
			isNotInDoc: true,
		},
		icon: LivestreamPortalIcon,
		portal: { deviceList: ['browser', 'desktop'], switcherPlace: 'own' },
	},
});
