import { compDefine } from '@wwf971/react-doc';
import { LivestreamConsole } from './LivestreamConsole.jsx';

// The mode of a livestream studio (../../type.yaml: livestream.studio): a mode of a frontend
// object, rendered by the entry component ObjectFrontend, never written as a block itself.
export const LivestreamConsoleDefine = compDefine(LivestreamConsole, {
	placementList: ['objectFrontend'],
	expose: {
		meta: {
			label: 'Livestream: console',
			description: 'The channels an account holds at the livestream, and one channel as a studio: on air and off, the stream checked where it was started, how to send, who may watch.',
			isNotInDoc: true,
		},
	},
});
