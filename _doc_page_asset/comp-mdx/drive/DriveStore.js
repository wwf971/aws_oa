import { makeAutoObservable, observable, runInAction } from 'mobx';

// The state of one block of a drive while it is on the page (doc/README.md#the-groups-view): where
// each section of the block is (the groups entered), the popover open at a cell, what each cell is
// doing (a download and its steps), the dialogs open, the drag, and the last action. It is the
// block's (useCompStateStore): it survives the block mounting again (the document entering edit
// mode) and is lost with the page. A password is typed in its popover and never kept here.
export class DriveStore {
	// the groups entered in each section, from where the section starts: { [sectionId]: [key] }
	pathBySection = {};
	// the popover open at a cell: kind '' (none) | password | menu | rename | group | delete; anchor
	// the element it stands against (a cell, its ⋯ button, a node of the map)
	popover = { kind: '', key: '', sectionId: '', anchor: null };
	// what a cell is doing: { [key]: { text, isPending, isError } }
	progressByKey = {};
	// the dialog of the details of a cell ('' none), and the section it was opened from
	detailKey = '';
	detailSectionId = '';
	// the edit controls outside the edit mode of the document, for a drive the reader owns (a
	// partition at a storage point, written on a built page too)
	isManaging = false;
	upload = { isOpen: false, pendingList: [], folderMode: 'zip', cipherKey: '', param: {}, storagePreference: '', partition: '', groupKeyList: [], isPending: false, progressText: '', message: '' };
	groupNew = { isOpen: false, name: '', description: '', parentKey: '', partition: '', isPending: false, message: '' };
	action = { isPending: false, message: '', isError: false };
	drag = { keyDragged: '', keyOver: '', sectionId: '' };

	constructor() {
		makeAutoObservable(this, { popover: observable.ref });
	}

	pathGet(sectionId) {
		return this.pathBySection[sectionId] ?? [];
	}

	pathSet(sectionId, keyList) {
		this.pathBySection = { ...this.pathBySection, [sectionId]: keyList };
		this.popoverClose();
	}

	// ---------- a cell ----------

	popoverOpen(kind, key, sectionId, anchor) {
		this.popover = { kind, key, sectionId, anchor };
	}

	// a wrong password said in the prompt goes with it
	popoverClose() {
		if (!this.popover.kind) return;
		if (this.popover.kind === 'password' && this.progressByKey[this.popover.key]?.isError) this.progressSet(this.popover.key, null);
		this.popover = { kind: '', key: '', sectionId: '', anchor: null };
	}

	progressSet(key, progress) {
		const next = { ...this.progressByKey };
		if (progress) next[key] = progress;
		else delete next[key];
		this.progressByKey = next;
	}

	detailOpen(key, sectionId = '') {
		this.detailKey = key;
		this.detailSectionId = sectionId;
		this.popoverClose();
	}

	detailClose() {
		this.detailKey = '';
	}

	manageSet(isManaging) {
		this.isManaging = isManaging;
		this.popoverClose();
	}

	actionSet(action) {
		this.action = { isPending: false, message: '', isError: false, ...action };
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
		this.popoverClose();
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
		});
		return result;
	}
}
