import { compDefine } from '@wwf971/react-doc';
import { AssetShareView } from './AssetShareView.jsx';

export const AssetShareViewDefine = compDefine(AssetShareView, {
	expose: { meta: { label: 'Temporary page', description: 'The groups a temporary page was published with (its share.json), downloaded and decrypted in the page.' } },
});
