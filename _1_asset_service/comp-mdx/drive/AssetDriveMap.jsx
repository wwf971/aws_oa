import { useEffect, useId, useMemo, useRef } from 'react';
import { reaction } from 'mobx';
import { observer } from 'mobx-react-lite';
import { HardDrive, X } from 'lucide-react';
import { useCompStateStore } from '@wwf971/react-doc';
import { SwitchBarMenu, SwitchViewport, switchCaptureActionBuild, useSwitchStore } from '@react-doc-package/cloud-dev-vis/comp-mdx/card-diagram-switch/CardDiagramSwitch.jsx';
import { switchRegistryBuild } from '@react-doc-package/cloud-dev-vis/comp-mdx/card-diagram-switch/SwitchNodeKinds.jsx';
import { cardDiagramNodeRegistry } from '@react-doc-package/cloud-dev-vis/comp-mdx/card-diagram/card-diagram-node-registry.js';
import { DRIVE_PATH_ROOT, drivePathRead } from './DriveData.js';
import { useDriveModel } from './DriveRead.js';
import { DriveStore } from './DriveStore.js';
import { DriveDetail } from './DriveDetail.jsx';
import { DriveLoading, DrivePartitionLine } from './AssetDriveGroups.jsx';
import { driveProviderBuild } from './DriveScenes.js';
import { driveSourceOfServiceBuild } from './DriveTransfer.js';
import './Drive.css';

export const driveSwitchRegistry = switchRegistryBuild(cardDiagramNodeRegistry);
const SECTION_MAP = '~map';

// The mode "map" of a drive (doc/README.md#the-map): every group as a scene of one switching
// viewport, from all the groups down to any one of them, a group a card showing what it holds and
// a click zooming into it. An upload clicked is shown beside the viewport, with its download.
//
//   param.height     the height of the viewport (default 520)
//   param.depthMax   how many levels of groups are drawn inside cards (default 2)
//   param.path       the scene shown first (default /groups)
export const AssetDriveMap = observer(function AssetDriveMap({ data = {}, config = {} }) {
	if (!config.objectFrontend) return <p className="doc-error">AssetDriveMap is a mode of a drive (ObjectFrontend).</p>;
	return <AssetDriveMapRead service={config.objectFrontend} config={config} param={data.param ?? {}} />;
});

const AssetDriveMapRead = observer(function AssetDriveMapRead({ service, config, param }) {
	const store = useCompStateStore(config, 'assetDrive', () => new DriveStore());
	const { read, model, signature } = useDriveModel(service);
	if (!model) return <DriveLoading read={read} />;
	return <AssetDriveMapBody service={service} config={config} param={param} store={store} model={model} signature={signature} />;
});

const AssetDriveMapBody = observer(function AssetDriveMapBody({ service, config, param, store, model, signature }) {
	const instanceId = useId().replace(/[^a-zA-Z0-9]/g, '');
	const rootRef = useRef(null);
	const source = useMemo(() => driveSourceOfServiceBuild(service, model), [service, model]);
	const title = service.object?.name || 'Drive';
	const provider = useMemo(() => driveProviderBuild(model, { signature, title, onEntryOpen: (key) => store.select(SECTION_MAP, key) }),
		// eslint-disable-next-line react-hooks/exhaustive-deps
		[model, signature, title]);
	const pathInitial = typeof param.path === 'string' && drivePathRead(model, param.path) ? param.path : DRIVE_PATH_ROOT;
	const switchStore = useSwitchStore({ provider, registry: driveSwitchRegistry, pathInitial, scope: `.doc-switch-${instanceId}`, config, depthMax: Number(param.depthMax) > 0 ? Number(param.depthMax) : 2 });
	// moving to another scene lets go of the upload chosen in the one before
	useEffect(() => reaction(() => switchStore.pathCurrent, () => { if (store.sectionSelected === SECTION_MAP) store.selectClear(); }), [switchStore, store]);
	const capture = switchCaptureActionBuild({ store: switchStore, rootRef, titleGet: () => title });
	const heightWritten = Number(param.height);
	const height = Number.isFinite(heightWritten) && heightWritten > 0 ? Math.max(320, Math.min(1400, heightWritten)) : 520;
	const remoteList = (service.partitionList ?? []).filter((one) => one.storage?.driverPlace === 'page');
	return (
		<div className="drive not-prose">
			<div className="drive-toolbar">
				<span className="drive-toolbar-title"><HardDrive size={14} aria-hidden="true" />{title}</span>
				{remoteList.map((partition) => <DrivePartitionLine key={partition.id} service={service} partition={partition} />)}
			</div>
			<div className="drive-map-viewport">
				<SwitchViewport store={switchStore} config={config} registry={driveSwitchRegistry} height={height} isInPopup={false} rootRef={rootRef} barTrailing={<SwitchBarMenu action={capture} />} />
				{store.sectionSelected === SECTION_MAP && model.entryByKey.has(store.keySelected) ? (
					<div className="drive-map-detail">
						<button type="button" className="doc-button-icon drive-map-detail-close" aria-label="Close" onClick={() => store.selectClear()}><X size={14} aria-hidden="true" /></button>
						<DriveDetail model={model} cellKey={store.keySelected} store={store} source={source} />
					</div>
				) : null}
			</div>
		</div>
	);
});
