import { RemoteConsoleBlock } from '@react-doc-package/remote-console/comp-mdx/kit/RemoteConsole.jsx';
import { livestreamConsoleSpecGet } from './LivestreamStudio.jsx';

// The console of the livestream as a block of a document: a box of one height, so walking its
// places moves nothing below it (param.height, in px; 640 when absent).
const HEIGHT_DEFAULT = 640;

export function LivestreamConsole(props) {
	const data = props.data?.param?.height ? props.data : { ...(props.data ?? {}), param: { ...(props.data?.param ?? {}), height: HEIGHT_DEFAULT } };
	return <RemoteConsoleBlock spec={livestreamConsoleSpecGet(props.config?.objectFrontend)} {...props} data={data} />;
}
