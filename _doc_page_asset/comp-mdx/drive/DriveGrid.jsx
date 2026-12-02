import { observer } from 'mobx-react-lite';
import {
	Check, Ellipsis, File, FileArchive, FileAudio, FileCode, FileImage, FileSpreadsheet, FileText, FileVideo, Folder, FolderArchive, FolderLock, Layers, LoaderCircle, Lock,
} from 'lucide-react';
import { driveEntryLookGet, driveSizeText } from './DriveData.js';
import './Drive.css';

// The look of an upload or a group: its icon, by what it is (doc/README.md#the-groups-view).
const ICON_BY_CATEGORY = {
	group: Layers, folder: Folder, 'folder-zip': FolderArchive, 'folder-cipher': FolderLock, image: FileImage, video: FileVideo, audio: FileAudio,
	archive: FileArchive, sheet: FileSpreadsheet, code: FileCode, doc: FileText, text: FileText, file: File,
};

export function DriveIcon({ look, size = 40 }) {
	const Icon = ICON_BY_CATEGORY[look.category] ?? File;
	return (
		<span className="drive-icon" data-tone={look.tone}>
			<Icon size={size} strokeWidth={1.4} aria-hidden="true" />
			{look.isEncrypted && look.category !== 'folder-cipher' ? <span className="drive-icon-lock" title="encrypted"><Lock size={Math.max(10, Math.round(size * 0.3))} aria-hidden="true" /></span> : null}
		</span>
	);
}

// one cell of a grid: { key, isGroup } of driveCellListGet, drawn from the model
export function driveCellViewGet(model, cell) {
	if (cell.isGroup) {
		const group = model.groupByKey.get(cell.key);
		const count = group ? group.memberEffectiveList.length : 0;
		return { key: cell.key, isGroup: true, name: group?.name ?? cell.key, look: driveEntryLookGet({ kind: 'group' }), note: `${count} ${count === 1 ? 'item' : 'items'}`, isMissing: !group };
	}
	const entry = model.entryByKey.get(cell.key);
	if (!entry) return { key: cell.key, isGroup: false, name: cell.key, look: driveEntryLookGet(null), note: 'missing', isMissing: true };
	return { key: cell.key, isGroup: false, name: entry.name, look: driveEntryLookGet(entry), note: driveSizeText(entry.descriptor.size), isMissing: entry.status !== 'found' };
}

// The grid of a place of the drive (doc/README.md#the-groups-view): near square cells, an icon
// filling most of each and the name under it. A click on a cell is its action (onActivate: a
// group entered, an upload downloaded, its password asked first when it is encrypted); its ⋯
// button, a right click or the menu key open its menu (onMenu). What a cell is doing (a download,
// its steps, a failure) shows under its name. Ordering by dragging is offered when the cells can
// be moved (onMove): a drop places the cell before the one it is dropped on. A grid to choose
// from (markByKey) marks a cell chosen, or included because a cell chosen holds it.
//
//   cellList    [{ key, isGroup, name, look, note, isMissing, actionText? }]
//   onActivate(cell, element), onMenu(cell, element), progressByKey, keyActive (the cell a popover
//   stands at), onMove?(key, indexTo), cellSize (px), markByKey { [key]: 'chosen' | 'included' }
export const DriveGrid = observer(function DriveGrid({ cellList, onActivate, onMenu, progressByKey = {}, keyActive = '', onMove, cellSize = 112, emptyText = 'Nothing here yet.', drag, markByKey }) {
	if (cellList.length === 0) return <div className="drive-grid-empty">{emptyText}</div>;
	const isMovable = typeof onMove === 'function';
	return (
		<div className="drive-grid" role="list" aria-label="The items" style={{ '--drive-cell-size': `${cellSize}px` }}>
			{cellList.map((cell, index) => {
				// a failure asked about in the popover at the cell is shown there, not twice
				const progress = keyActive === cell.key && progressByKey[cell.key]?.isError ? undefined : progressByKey[cell.key];
				const actionText = cell.actionText ?? (cell.isGroup ? 'open' : 'download');
				const mark = markByKey?.[cell.key] ?? '';
				return (
					<div
						key={cell.key}
						role="listitem"
						className={`drive-cell${cell.isGroup ? ' is-group' : ''}${cell.isMissing ? ' is-missing' : ''}${progress?.isPending ? ' is-busy' : ''}${keyActive === cell.key ? ' is-active' : ''}${drag?.keyOver === cell.key && drag.keyDragged !== cell.key ? ' is-drop-before' : ''}${drag?.keyDragged === cell.key ? ' is-dragged' : ''}${mark ? ` is-${mark}` : ''}`}
						draggable={isMovable}
						onContextMenu={onMenu ? (event) => {
							event.preventDefault();
							onMenu(cell, event.currentTarget);
						} : undefined}
						onDragStart={isMovable ? (event) => {
							event.dataTransfer.effectAllowed = 'move';
							event.dataTransfer.setData('text/plain', cell.key);
							drag?.start(cell.key);
						} : undefined}
						onDragOver={isMovable && drag?.keyDragged ? (event) => {
							event.preventDefault();
							drag.over(cell.key);
						} : undefined}
						onDrop={isMovable && drag?.keyDragged ? (event) => {
							event.preventDefault();
							const keyDragged = drag.keyDragged;
							drag.end();
							if (keyDragged && keyDragged !== cell.key) onMove(keyDragged, index);
						} : undefined}
						onDragEnd={isMovable ? () => drag?.end() : undefined}
					>
						<button
							type="button"
							className="drive-cell-main"
							title={[cell.name, cell.look.typeText, cell.note].filter(Boolean).join(' · ')}
							aria-label={`${cell.name}: ${actionText}`}
							{...(markByKey ? { 'aria-pressed': mark === 'chosen' } : {})}
							onClick={(event) => onActivate(cell, event.currentTarget.parentElement)}
							onKeyDown={(event) => {
								if (onMenu && (event.key === 'ContextMenu' || (event.key === 'F10' && event.shiftKey))) {
									event.preventDefault();
									onMenu(cell, event.currentTarget.parentElement);
								}
							}}
						>
							<span className="drive-cell-icon">
								<DriveIcon look={cell.look} size={Math.round(cellSize * 0.42)} />
								{mark ? <span className="drive-cell-check" title={mark === 'chosen' ? 'chosen' : 'included: a group chosen holds it'}><Check size={Math.max(12, Math.round(cellSize * 0.14))} strokeWidth={3} aria-hidden="true" /></span> : null}
								{progress?.isPending ? <span className="drive-cell-busy"><LoaderCircle size={Math.round(cellSize * 0.22)} className="doc-spin" aria-hidden="true" /></span> : null}
							</span>
							<span className="drive-cell-name">{cell.name}</span>
							<span className="drive-cell-note" {...(progress?.isError ? { 'data-error': true } : {})} title={progress?.text || ''}>{progress?.text || cell.note}</span>
						</button>
						{onMenu ? (
							<button type="button" className="drive-cell-more" aria-label={`More for ${cell.name}`} title="Details, and what can be done" onClick={(event) => onMenu(cell, event.currentTarget)}>
								<Ellipsis size={14} aria-hidden="true" />
							</button>
						) : null}
					</div>
				);
			})}
			{isMovable && drag?.keyDragged ? (
				<div
					className={`drive-cell-end${drag.keyOver === '~end' ? ' is-drop-before' : ''}`}
					onDragOver={(event) => {
						event.preventDefault();
						drag.over('~end');
					}}
					onDrop={(event) => {
						event.preventDefault();
						const keyDragged = drag.keyDragged;
						drag.end();
						if (keyDragged) onMove(keyDragged, cellList.length);
					}}
				/>
			) : null}
		</div>
	);
});
