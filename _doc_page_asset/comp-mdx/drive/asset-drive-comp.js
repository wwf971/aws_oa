import { compDefine } from '@wwf971/react-doc';
import { switchConfigDefineList } from '@react-doc-package/cloud-dev-vis/comp-mdx/card-diagram-switch/SwitchData.js';
import { AssetDriveGroups } from './AssetDriveGroups.jsx';
import { AssetDriveMap } from './AssetDriveMap.jsx';
import { AssetDriveShare } from './AssetDriveShare.jsx';
import { AssetDriveCipher } from './AssetDriveCipher.jsx';

// The modes of a drive (doc/README.md): modes of a frontend object, rendered by the entry component
// ObjectFrontend, never written as blocks themselves. The map draws a switching viewport, so it
// declares that viewport's config (SceneTitleAlign), which a doc page sets under compConfig.
const modeDefine = (label, description, { configDefineList } = {}) => ({ placementList: ['objectFrontend'], expose: { meta: { label, description, isNotInDoc: true, ...(configDefineList ? { configDefineList } : {}) } } });

export const AssetDriveGroupsDefine = compDefine(AssetDriveGroups, modeDefine('Drive: groups', 'The uploads and groups of a drive as a grid of cells; downloads decrypted in the page.'));
export const AssetDriveMapDefine = compDefine(AssetDriveMap, modeDefine('Drive: map', 'Every group of a drive as a scene of one switching viewport.', { configDefineList: switchConfigDefineList }));
export const AssetDriveShareDefine = compDefine(AssetDriveShare, modeDefine('Drive: temporary pages', 'The temporary download pages published from groups of a drive.'));
export const AssetDriveCipherDefine = compDefine(AssetDriveCipher, modeDefine('Drive: ciphers', 'The ciphers of a drive, and a try that encrypts and decrypts in the page.'));
