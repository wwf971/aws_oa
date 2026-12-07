import { observer } from 'mobx-react-lite';
import { BookOpen } from 'lucide-react';
import { PortalSwitcher } from '@wwf971/react-doc';
import { RemoteConsolePortal } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteConsole.jsx';
import { livestreamConsoleSpecGet } from '../studio/LivestreamStudio.jsx';

// The portal Livestream of a studio: the console (studio/LivestreamStudio.jsx) in the whole
// window. The switcher of portals stands at the left end of its bar, the way to the documents of
// the page at the right. The place the reader is at is the address of the portal, so a channel is
// a link, and Back and Forward are the browser's.
export const LivestreamPortal = observer(function LivestreamPortal({ config = {} }) {
	const portal = config.portal;
	return (
		<RemoteConsolePortal
			spec={livestreamConsoleSpecGet(config.objectFrontend)}
			config={config}
			barLeading={portal?.isSwitcherOffered ? <PortalSwitcher /> : null}
			barTrailing={(
				<button type="button" className="doc-button" title="The documents of this doc page" onClick={() => portal?.docOpen()}>
					<BookOpen size={12} aria-hidden="true" /><span>Documents</span>
				</button>
			)}
		/>
	);
});
