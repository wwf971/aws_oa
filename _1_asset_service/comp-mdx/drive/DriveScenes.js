import {
	DRIVE_PATH_ROOT, DRIVE_UNGROUPED_KEY, driveCellListGet, driveEntryLookGet, drivePathOf, drivePathRead, driveSizeText,
} from './DriveData.js';

// The scenes of a drive (doc/README.md#the-map): every group is a scene of the switching viewport of
// the package cloud-dev-vis (its doc/card-diagram-flexible-switch.md), at the path of the groups
// walked through to reach it, so the path bar is the way down and a group held by two groups has a
// scene under each:
//
//   /groups                    every group no group holds, each a card showing its own scene, and
//                              the uploads no group holds as a card of their own
//   /groups/{key}/{key}…       one group: the groups it holds as cards showing their scenes (a click
//                              zooms into one), its uploads as icons with their names
//   /groups/~ungrouped         the uploads no group holds
//
// a group keeps one node id (g:{key}) and an upload one (e:{key}) in every scene, so going from a
// scene to one holding the same things moves them rather than replacing them. A click on an
// upload is answered by the mode (onEntryOpen), not by a scene.

const CARD_WIDTH = 300;
const CARD_HEIGHT = 210;
const CARD_GAP = 40;
const ICON_WIDTH = 124;
const ICON_HEIGHT = 78;
const ICON_GAP_X = 16;
const ICON_GAP_Y = 22;
const ENTRY_LINK_PREFIX = 'drive-entry:';

const ICON_OF_CATEGORY = {
	group: 'layers', folder: 'folder', 'folder-zip': 'archive', 'folder-cipher': 'shield', image: 'file', video: 'play', audio: 'play',
	archive: 'archive', sheet: 'file-spreadsheet', code: 'hash', doc: 'book', text: 'file', file: 'file',
};

const columnCountOf = (count, max) => Math.max(1, Math.min(max, Math.ceil(Math.sqrt(count))));

function groupCardBuild(model, key, scenePath, position) {
	const group = model.groupByKey.get(key);
	const count = key === DRIVE_UNGROUPED_KEY ? model.ungroupedKeyList.length : group?.memberEffectiveList.length ?? 0;
	return {
		id: `g:${key}`,
		renderer: { type: 'scene-embed' },
		position,
		size: { width: CARD_WIDTH, height: CARD_HEIGHT },
		data: {
			scene: scenePath,
			title: key === DRIVE_UNGROUPED_KEY ? 'Not in a group' : group?.name ?? key,
			subtitle: `${count} ${count === 1 ? 'item' : 'items'}`,
			icon: 'layers',
			tone: key === DRIVE_UNGROUPED_KEY ? 'slate' : 'violet',
		},
	};
}

function entryIconBuild(model, key, position) {
	const entry = model.entryByKey.get(key);
	const look = driveEntryLookGet(entry);
	return {
		id: `e:${key}`,
		renderer: { type: 'card-icon' },
		position,
		size: { width: ICON_WIDTH, height: ICON_HEIGHT },
		link: `${ENTRY_LINK_PREFIX}${key}`,
		data: {
			title: entry?.name ?? key,
			text: entry ? driveSizeText(entry.descriptor.size) : 'missing',
			icon: ICON_OF_CATEGORY[look.category] ?? 'file',
			tone: look.tone,
			labelSide: 'bottom',
			...(look.isEncrypted ? { statusTone: 'red', badge: 'LOCKED', isBadgeUnder: true } : {}),
			...(entry?.status === 'found' ? {} : { isGhost: true }),
		},
	};
}

// the nodes of a place: its group cards in rows, then its uploads in rows below them
function sceneDiagramBuild(model, path, keyListPlace) {
	const groupKey = keyListPlace.length ? keyListPlace[keyListPlace.length - 1] : '';
	const cellList = driveCellListGet(model, groupKey);
	const groupCellList = cellList.filter((cell) => cell.isGroup);
	const entryCellList = cellList.filter((cell) => !cell.isGroup);
	const isTop = !groupKey;
	if (isTop && model.ungroupedKeyList.length > 0) groupCellList.push({ key: DRIVE_UNGROUPED_KEY, isGroup: true });
	const nodes = [];
	const cardColumn = columnCountOf(groupCellList.length, 3);
	groupCellList.forEach((cell, index) => {
		const position = { x: (index % cardColumn) * (CARD_WIDTH + CARD_GAP), y: Math.floor(index / cardColumn) * (CARD_HEIGHT + CARD_GAP) };
		nodes.push(groupCardBuild(model, cell.key, `${path}/${encodeURIComponent(cell.key)}`, position));
	});
	const top = groupCellList.length ? Math.ceil(groupCellList.length / cardColumn) * (CARD_HEIGHT + CARD_GAP) : 0;
	if (!isTop) {
		const widthCards = groupCellList.length ? cardColumn * (CARD_WIDTH + CARD_GAP) - CARD_GAP : 0;
		const iconColumn = Math.max(columnCountOf(entryCellList.length, 6), Math.floor((widthCards + ICON_GAP_X) / (ICON_WIDTH + ICON_GAP_X)));
		entryCellList.forEach((cell, index) => {
			nodes.push(entryIconBuild(model, cell.key, { x: (index % iconColumn) * (ICON_WIDTH + ICON_GAP_X), y: top + Math.floor(index / iconColumn) * (ICON_HEIGHT + ICON_GAP_Y) }));
		});
	}
	if (nodes.length === 0) {
		nodes.push({
			id: 'empty', renderer: { type: 'card-note' }, position: { x: 0, y: 0 }, size: { width: 260, height: 90 },
			data: { title: isTop ? 'The drive holds nothing yet' : 'Nothing in this group yet', text: 'Upload from the mode Groups, in edit mode or by Manage.', tone: 'slate' },
		});
	}
	return { nodes, connections: [] };
}

// the part of a scene shown: what it draws, made at least as large as a few cells, so a group of
// one or two uploads is not blown up to fill the card showing it (the same scale as its neighbours)
const BOX_WIDTH_MIN = 3 * (ICON_WIDTH + ICON_GAP_X);
const BOX_HEIGHT_MIN = 2 * (ICON_HEIGHT + ICON_GAP_Y) + ICON_GAP_Y;
const BOX_PADDING = 12;

function sceneBoxBuild(diagram) {
	const right = Math.max(...diagram.nodes.map((node) => node.position.x + node.size.width));
	const bottom = Math.max(...diagram.nodes.map((node) => node.position.y + (typeof node.size.height === 'number' ? node.size.height : 90)));
	const width = Math.max(BOX_WIDTH_MIN, right + 2 * BOX_PADDING);
	const height = Math.max(BOX_HEIGHT_MIN, bottom + 2 * BOX_PADDING);
	return { x: right / 2 - width / 2, y: bottom / 2 - height / 2, width, height };
}

// the provider of the scenes of a drive (card-diagram-flexible-switch.md#the-concepts)
//   signature     what the model was read from: a provider made again with the same one is the same
//   title         the name of the drive
//   onEntryOpen   an upload clicked: (key) => void
export function driveProviderBuild(model, { signature, title = '', onEntryOpen } = {}) {
	const nameOf = (key) => (key === DRIVE_UNGROUPED_KEY ? 'Not in a group' : model.groupByKey.get(key)?.name ?? key);
	const provider = {
		signature,
		root: DRIVE_PATH_ROOT,
		title,
		labelGet: (path) => {
			const place = drivePathRead(model, path);
			if (!place) return String(path).split('/').pop() ?? '';
			return place.keyList.length ? nameOf(place.keyList[place.keyList.length - 1]) : 'All groups';
		},
		childListGet: (path) => {
			const place = drivePathRead(model, path);
			if (!place) return [];
			const groupKey = place.keyList.length ? place.keyList[place.keyList.length - 1] : '';
			if (groupKey === DRIVE_UNGROUPED_KEY) return [];
			const childKeyList = driveCellListGet(model, groupKey).filter((cell) => cell.isGroup).map((cell) => cell.key);
			if (!groupKey && model.ungroupedKeyList.length) childKeyList.push(DRIVE_UNGROUPED_KEY);
			return childKeyList.map((key) => ({ path: drivePathOf([...place.keyList, key].map(encodeURIComponent)), label: nameOf(key), description: key === DRIVE_UNGROUPED_KEY ? '' : model.groupByKey.get(key)?.description ?? '' }));
		},
		sceneGet: (path) => {
			const place = drivePathRead(model, path);
			if (!place) return null;
			const label = provider.labelGet(path);
			const groupKey = place.keyList.length ? place.keyList[place.keyList.length - 1] : '';
			const diagram = sceneDiagramBuild(model, path.replace(/\/+$/, ''), place.keyList);
			return {
				path,
				label,
				title: groupKey ? `${label}${title ? ` — ${title}` : ''}` : `All groups${title ? ` — ${title}` : ''}`,
				diagram,
				// the top is only ever focused: what it draws is its box
				...(groupKey ? { box: sceneBoxBuild(diagram) } : {}),
			};
		},
		linkOpen: (link) => {
			if (!String(link).startsWith(ENTRY_LINK_PREFIX)) return false;
			onEntryOpen?.(String(link).slice(ENTRY_LINK_PREFIX.length));
			return true;
		},
	};
	return provider;
}
