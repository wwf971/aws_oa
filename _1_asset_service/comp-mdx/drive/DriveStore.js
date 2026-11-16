import { makeAutoObservable, runInAction } from 'mobx';

// The state of one block of a drive while it is on the page (doc/README.md#the-groups-view): where
// each section of the block is (the groups entered), the cell chosen, the dialog open, the drag,
// and the last action. It is the block's (useCompStateStore): it survives the block mounting again
// (the document entering edit mode) and is lost with the page. Passwords typed here are memory
// only, and dropped after the action they were typed for.
export class DriveStore {
	// the groups entered in each section, from where the section starts: { [sectionId]: [key] }
	pathBySection = {};
	keySelected = '';
	sectionSelected = '';
	// the edit controls outside the edit mode of the document, for a drive the reader owns (a
	// partition at a storage point, written on a built page too)
	isManaging = false;
	upload = { isOpen: false, pendingList: [], folderMode: 'zip', cipherKey: '', param: {}, storagePreference: '', partition: '', groupKeyList: [], isPending: false, progressText: '', message: '' };
	groupNew = { isOpen: false, name: '', description: '', parentKey: '', partition: '', isPending: false, message: '' };
	// the question open: 'remove:{key}', 'leave:{groupKey}:{key}'
	confirm = '';
	download = { key: '', param: {}, isPending: false, progressText: '', message: '', isError: false };
	action = { isPending: false, message: '', isError: false };
	drag = { keyDragged: '', keyOver: '', sectionId: '' };
	// the group a cell is being added to (the menu "Add to a group")
	memberAddKey = '';

	constructor() {
		makeAutoObservable(this);
	}

	pathGet(sectionId) {
		return this.pathBySection[sectionId] ?? [];
	}

	pathSet(sectionId, keyList) {
		this.pathBySection = { ...this.pathBySection, [sectionId]: keyList };
		this.keySelected = '';
		this.confirm = '';
	}

	select(sectionId, key) {
		const isSame = this.keySelected === key && this.sectionSelected === sectionId;
		this.keySelected = isSame ? '' : key;
		this.sectionSelected = sectionId;
		this.confirm = '';
		this.memberAddKey = '';
		if (this.download.key !== this.keySelected) this.download = { key: this.keySelected, param: {}, isPending: false, progressText: '', message: '', isError: false };
	}

	selectClear() {
		this.keySelected = '';
		this.confirm = '';
		this.memberAddKey = '';
	}

	manageSet(isManaging) {
		this.isManaging = isManaging;
		this.confirm = '';
	}

	confirmSet(confirm) {
		this.confirm = confirm;
	}

	memberAddKeySet(key) {
		this.memberAddKey = key;
	}

	actionSet(action) {
		this.action = { isPending: false, message: '', isError: false, ...action };
	}

	// ---------- download ----------

	downloadParamSet(id, value) {
		this.download = { ...this.download, param: { ...this.download.param, [id]: value }, message: '', isError: false };
	}

	downloadProgress(progressText) {
		this.download = { ...this.download, progressText };
	}

	downloadStart() {
		this.download = { ...this.download, isPending: true, progressText: '', message: '', isError: false };
	}

	downloadEnd(result) {
		this.download = { ...this.download, isPending: false, progressText: '', message: result.code === 0 ? 'Downloaded.' : result.message, isError: result.code !== 0, param: result.code === 0 ? {} : this.download.param };
	}

	// ---------- upload ----------

	uploadOpen({ pendingList = [], partition, groupKeyList = [] }) {
		this.upload = { ...this.upload, isOpen: true, pendingList, partition, groupKeyList, param: {}, isPending: false, progressText: '', message: '' };
	}

	uploadClose() {
		this.upload = { ...this.upload, isOpen: false, param: {}, pendingList: [] };
	}

	uploadFieldSet(field, value) {
		this.upload = { ...this.upload, [field]: value, message: '' };
	}

	uploadParamSet(id, value) {
		this.upload = { ...this.upload, param: { ...this.upload.param, [id]: value }, message: '' };
	}

	uploadPendingAdd(list) {
		this.upload = { ...this.upload, pendingList: [...this.upload.pendingList, ...list], message: '' };
	}

	uploadPendingRemove(index) {
		this.upload = { ...this.upload, pendingList: this.upload.pendingList.filter((_, one) => one !== index) };
	}

	uploadProgress(progressText) {
		this.upload = { ...this.upload, progressText };
	}

	uploadMessageSet(message) {
		this.upload = { ...this.upload, message, isPending: false, progressText: '' };
	}

	// one upload after the other: a write of a frontend object waits for the one before
	async uploadRun(run) {
		this.upload = { ...this.upload, isPending: true, message: '' };
		const { pendingList } = this.upload;
		for (let index = 0; index < pendingList.length; index++) {
			const result = await run(pendingList[index], (text) => this.uploadProgress(pendingList.length > 1 ? `${index + 1} of ${pendingList.length}: ${text}` : text));
			if (result.code !== 0) {
				runInAction(() => {
					// what was uploaded leaves the list; what failed stays, with why
					this.upload = { ...this.upload, pendingList: pendingList.slice(index), isPending: false, progressText: '', message: `${pendingList[index].name}: ${result.message}` };
				});
				return;
			}
		}
		runInAction(() => {
			const count = pendingList.length;
			this.upload = { ...this.upload, isOpen: false, isPending: false, progressText: '', pendingList: [], param: {} };
			this.action = { isPending: false, message: `${count === 1 ? `${pendingList[0].name} was` : `${count} uploads were`} uploaded.`, isError: false };
		});
	}

	// ---------- a new group ----------

	groupNewOpen({ parentKey = '', partition }) {
		this.groupNew = { isOpen: true, name: '', description: '', parentKey, partition, isPending: false, message: '' };
	}

	groupNewClose() {
		this.groupNew = { ...this.groupNew, isOpen: false };
	}

	groupNewFieldSet(field, value) {
		this.groupNew = { ...this.groupNew, [field]: value, message: '' };
	}

	async groupNewRun(run) {
		this.groupNew = { ...this.groupNew, isPending: true, message: '' };
		const result = await run(this.groupNew);
		runInAction(() => {
			if (result.code !== 0) this.groupNew = { ...this.groupNew, isPending: false, message: result.message };
			else {
				this.groupNew = { ...this.groupNew, isOpen: false, isPending: false };
				this.action = { isPending: false, message: 'The group was made.', isError: false };
			}
		});
	}

	// ---------- dragging ----------

	dragStart(sectionId, key) {
		this.drag = { keyDragged: key, keyOver: '', sectionId };
	}

	dragOver(key) {
		if (this.drag.keyOver !== key) this.drag = { ...this.drag, keyOver: key };
	}

	dragEnd() {
		this.drag = { keyDragged: '', keyOver: '', sectionId: '' };
	}

	// one write that may take a while, with its message after it
	async actionRun(run, messageDone) {
		this.action = { isPending: true, message: '', isError: false };
		const result = await run();
		runInAction(() => {
			this.action = { isPending: false, message: result.code === 0 ? messageDone : result.message, isError: result.code !== 0 };
			this.confirm = '';
		});
		return result;
	}
}
