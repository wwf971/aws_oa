import { observer } from 'mobx-react-lite';
import {
	File, FileArchive, FileAudio, FileCode, FileImage, FileSpreadsheet, FileText, FileVideo, Folder, FolderArchive, FolderLock, Layers, Lock,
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
// filling most of each and the name under it. A click chooses a cell, a double click (or Enter)
// opens it: a group is entered, an upload is downloaded. Ordering by dragging is offered when the
// cells can be moved (onMove): a drop places the cell before the one it is dropped on.
//
//   cellList    [{ key, isGroup, name, look, note, isMissing }]
//   keySelected, onSelect(key), onOpen(cell), onMove?(key, indexTo), cellSize (px)
export const DriveGrid = observer(function DriveGrid({ cellList, keySelected, onSelect, onOpen, onMove, cellSize = 112, emptyText = 'Nothing here yet.', drag }) {
	if (cellList.length === 0) return <div className="drive-grid-empty">{emptyText}</div>;
	const isMovable = typeof onMove === 'function';
	return (
		<div className="drive-grid" role="listbox" aria-label="The items" style={{ '--drive-cell-size': `${cellSize}px` }}>
			{cellList.map((cell, index) => (
				<div
					key={cell.key}
					role="option"
					tabIndex={0}
					aria-selected={cell.key === keySelected}
					className={`drive-cell${cell.isGroup ? ' is-group' : ''}${cell.isMissing ? ' is-missing' : ''}${drag?.keyOver === cell.key && drag.keyDragged !== cell.key ? ' is-drop-before' : ''}${drag?.keyDragged === cell.key ? ' is-dragged' : ''}`}
					title={[cell.name, cell.look.typeText, cell.note].filter(Boolean).join(' · ')}
					draggable={isMovable}
					onClick={() => onSelect(cell.key)}
					onDoubleClick={() => onOpen(cell)}
					onKeyDown={(event) => {
						if (event.key === 'Enter') onOpen(cell);
						if (event.key === ' ') {
							event.preventDefault();
							onSelect(cell.key);
						}
					}}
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
					<span className="drive-cell-icon"><DriveIcon look={cell.look} size={Math.round(cellSize * 0.42)} /></span>
					<span className="drive-cell-name">{cell.name}</span>
					<span className="drive-cell-note">{cell.note}</span>
				</div>
			))}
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
