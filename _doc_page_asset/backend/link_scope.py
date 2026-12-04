# what lies on the canvas of a public link, and what a write through the link
# may make of it (../doc/link-contract.md#the-visitor-door: "What lies on the
# canvas", "A write keeps the scope"). pure: no boto3, no clock, no request.
# link_service.py reads the records and the yaml of a partition and asks here.
#
# the rules are those of the page (comp-mdx/board/BoardCanvas.js
# boardEntryCanvasGet / boardHolderCanvasGet, comp-mdx/drive/DriveData.js
# storedRead / driveEntryBlobKeyList), read here from the yaml as it is kept:
#
#   canvas   a record of kind canvas: the surface. the link names one by its key
#   holder   yaml { kind, canvas, ... }: a place of a canvas holding things, of
#            the kinds box, single, type, tunnel, otp. a tunnel and an otp seal
#            what is put into them
#   card     yaml { canvas, holder?, comp, lang, raw, ... }: a card of a canvas
#            holding a component of the page with its data. its raw is the
#            page's and is never read here
#   upload   kinds file and folder, yaml { canvas?, holder?, card?, stored, ... }:
#            it lies where its card lies when it names one that exists, else
#            where its holder lies when it names one that exists, else on its
#            own canvas. sealed when its yaml has cipher, tunnel or otp
#   line     yaml { canvas, from, to, label?, drawn? }: a line of a canvas from
#            one thing to another (an end { key, handle } names a holder, a
#            card or an upload), or with a free end ({ place }). it lies on
#            its own canvas; never sealed
#   sealed   encrypted in the browser, with a key or a password that reaches no
#            server. so the service keeps and hands on a sealed thing as any
#            other: its bytes are ciphertext to the service and to a visitor
#            alike, and only who has the key opens them, in the page. nothing
#            here depends on a thing being sealed, but that a card never is
#   blob     the bytes an upload names: stored.blobList (a key, or { key, size }),
#            the stored of each file of entryList (a folder kept as it is),
#            preview.blobKey
#
# the scope of a canvas C:
#   the record of C
#   every holder with canvas C, of any kind
#   every card with canvas C, in no holder that exists or in a holder of the scope
#   every upload lying on C by the rule above (in a card or a holder of the
#   scope, or free with canvas C), sealed or not
#   every blob such an upload names
#   every line with canvas C
#
# a write must leave what it writes in the scope: see create_check / update_check.

import yaml

KIND_CANVAS = "canvas"
KIND_HOLDER = "holder"
KIND_CARD = "card"
KIND_FILE = "file"
KIND_FOLDER = "folder"
KIND_BLOB = "blob"
KIND_LINE = "line"

KIND_UPLOAD_LIST = (KIND_FILE, KIND_FOLDER)
# the kinds whose yaml says where the thing lies: read to find the scope
KIND_YAML_LIST = (KIND_HOLDER, KIND_CARD, KIND_FILE, KIND_FOLDER, KIND_LINE)
# the kinds a visitor may make
KIND_MAKE_LIST = (KIND_BLOB, KIND_FILE, KIND_FOLDER, KIND_HOLDER, KIND_CARD, KIND_LINE)

# the kinds of holder, each of which a visitor may make
HOLDER_KIND_LIST = ("box", "single", "type", "tunnel", "otp")
# what the yaml of an upload has when it is sealed; the yaml of a card has none
SEAL_KEY_LIST = ("cipher", "tunnel", "otp")

FOLDER_MODE_RAW = "raw"

REASON_OUTSIDE = "outsideLink"


class ScopeError(Exception):
    """a write the scope refuses: reason outsideLink (-8), or code -1 for a
    yaml that is not one."""

    def __init__(self, message, code=-8):
        super().__init__(message)
        self.message = message
        self.code = code
        self.reason = REASON_OUTSIDE if code == -8 else ""


def text_of(value):
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def yaml_read(text):
    """the yaml of an item as a mapping; {} for a text that is none (the
    thing then lies nowhere)."""
    try:
        data = yaml.safe_load(text) if isinstance(text, str) else None
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def yaml_need(text):
    """the yaml a write brings: a mapping, or the write is refused (-1)."""
    if not isinstance(text, str):
        raise ScopeError("the data of this kind is a yaml text", code=-1)
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ScopeError("the data is not yaml", code=-1)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ScopeError("the data must be a yaml mapping", code=-1)
    return data


def is_sealed(data):
    return any(data.get(name) for name in SEAL_KEY_LIST)


def stored_blob_key_list(stored):
    blob_list = stored.get("blobList") if isinstance(stored, dict) else None
    key_list = []
    for one in blob_list if isinstance(blob_list, list) else []:
        key = one if isinstance(one, str) else text_of(one.get("key")) if isinstance(one, dict) else ""
        if key:
            key_list.append(key)
    return key_list


def upload_blob_key_list(kind, data):
    """every blob an upload names, in order: its bytes, then its preview."""
    key_list = []
    if kind == KIND_FOLDER and data.get("mode") == FOLDER_MODE_RAW:
        entry_list = data.get("entryList")
        for entry in entry_list if isinstance(entry_list, list) else []:
            if isinstance(entry, dict):
                key_list.extend(stored_blob_key_list(entry.get("stored")))
    else:
        key_list.extend(stored_blob_key_list(data.get("stored")))
    preview = data.get("preview")
    if isinstance(preview, dict) and text_of(preview.get("blobKey")):
        key_list.append(text_of(preview.get("blobKey")))
    return key_list


class Scope:
    """what lies on one canvas of a partition.
    record_by_key: every record of the partition, by its key (the scope and
    what is off it: a write is checked against both).
    key_set: the keys of the scope; item_id_set: their items."""

    def __init__(self, canvas_key, record_by_key):
        self.canvas_key = canvas_key
        self.record_by_key = record_by_key
        self.holder_key_set = set()
        self.card_key_set = set()
        self.upload_key_set = set()
        self.blob_key_set = set()
        self.line_key_set = set()

    @property
    def key_set(self):
        return {self.canvas_key} | self.holder_key_set | self.card_key_set | self.upload_key_set | self.blob_key_set | self.line_key_set

    def thing_lies(self, key):
        """a thing a line may end at (a holder, a card, an upload): True on
        the canvas, False off it, None when nothing of that key is there (a
        thing removed a moment ago)."""
        if key not in self.record_by_key:
            return None
        return key in self.holder_key_set or key in self.card_key_set or key in self.upload_key_set

    def kind_of(self, key):
        record = self.record_by_key.get(key)
        return record["kind"] if record else ""

    def record_of_item(self, item_id):
        for key in self.key_set:
            record = self.record_by_key.get(key)
            if record and record["itemId"] == item_id:
                return record
        return None

    # where a thing naming a holder / a card lies: True in the scope, False
    # off it, None when what it names does not exist (it then lies by its own canvas)

    def holder_place(self, holder_key):
        if not holder_key or self.kind_of(holder_key) != KIND_HOLDER:
            return None
        return holder_key in self.holder_key_set

    def card_place(self, card_key):
        if not card_key or self.kind_of(card_key) != KIND_CARD:
            return None
        return card_key in self.card_key_set

    def card_lies(self, data):
        in_holder = self.holder_place(text_of(data.get("holder")))
        if in_holder is not None:
            return in_holder
        return text_of(data.get("canvas")) == self.canvas_key

    def upload_lies(self, data):
        in_card = self.card_place(text_of(data.get("card")))
        if in_card is not None:
            return in_card
        in_holder = self.holder_place(text_of(data.get("holder")))
        if in_holder is not None:
            return in_holder
        return text_of(data.get("canvas")) == self.canvas_key


def scope_build(record_list, data_by_key, canvas_key):
    """record_list: the records of a partition ({ key, kind, itemId, ... }).
    data_by_key: the yaml of every holder, card and upload, parsed
    (yaml_read), by its key. None when the partition has no canvas of that key."""
    record_by_key = {record["key"]: record for record in record_list}
    canvas = record_by_key.get(canvas_key)
    if canvas is None or canvas["kind"] != KIND_CANVAS:
        return None
    scope = Scope(canvas_key, record_by_key)
    for record in record_list:
        if record["kind"] != KIND_HOLDER:
            continue
        data = data_by_key.get(record["key"]) or {}
        if text_of(data.get("canvas")) == canvas_key:
            scope.holder_key_set.add(record["key"])
    for record in record_list:
        if record["kind"] == KIND_CARD and scope.card_lies(data_by_key.get(record["key"]) or {}):
            scope.card_key_set.add(record["key"])
    for record in record_list:
        if record["kind"] not in KIND_UPLOAD_LIST:
            continue
        data = data_by_key.get(record["key"]) or {}
        if not scope.upload_lies(data):
            continue
        scope.upload_key_set.add(record["key"])
        for blob_key in upload_blob_key_list(record["kind"], data):
            if scope.kind_of(blob_key) == KIND_BLOB:
                scope.blob_key_set.add(blob_key)
    for record in record_list:
        if record["kind"] == KIND_LINE and text_of((data_by_key.get(record["key"]) or {}).get("canvas")) == canvas_key:
            scope.line_key_set.add(record["key"])
    return scope


# ------------------------------------------------------------------ writes


def canvas_own_check(scope, data, what):
    canvas = text_of(data.get("canvas"))
    if canvas not in ("", scope.canvas_key):
        raise ScopeError(f"{what} names another canvas: a link writes on its own canvas only")


def holder_check(scope, data, kind_before=None):
    """the yaml of a holder a visitor writes: on the canvas, of one of the
    kinds; a holder there keeps its kind."""
    kind = data.get("kind")
    if kind not in HOLDER_KIND_LIST:
        raise ScopeError(f"a holder is of one of the kinds {', '.join(HOLDER_KIND_LIST)}")
    if kind_before is not None and kind != kind_before:
        raise ScopeError("a holder keeps its kind")
    if text_of(data.get("canvas")) != scope.canvas_key:
        raise ScopeError("a holder written through a link lies on the canvas of the link")


def place_named_check(scope, data, name, place_get, what):
    """a card or a holder the yaml names: one of the scope, or nothing there
    is (a holder or a card removed a moment ago); never something off the
    canvas, nor a key of another kind."""
    key = text_of(data.get(name))
    if not key:
        return
    if key in scope.record_by_key and place_get(key) is not True:
        raise ScopeError(f"{what} names a {name} that is not on the canvas of the link")


def card_check(scope, data):
    canvas_own_check(scope, data, "the card")
    place_named_check(scope, data, "holder", scope.holder_place, "the card")
    if is_sealed(data):
        raise ScopeError("a card is never sealed")
    if not scope.card_lies(data):
        raise ScopeError("a card written through a link lies on the canvas of the link")


def upload_check(scope, kind, data, blob_made_key_set):
    """the yaml of an upload a visitor writes: on the canvas (in a card or a
    holder of the scope, or free on it), sealed or not, naming only blobs of
    the scope or made through the link."""
    canvas_own_check(scope, data, "the upload")
    place_named_check(scope, data, "card", scope.card_place, "the upload")
    place_named_check(scope, data, "holder", scope.holder_place, "the upload")
    if not scope.upload_lies(data):
        raise ScopeError("an upload written through a link lies on the canvas of the link")
    for blob_key in upload_blob_key_list(kind, data):
        if blob_key not in scope.blob_key_set and blob_key not in blob_made_key_set:
            raise ScopeError(f"the upload names bytes the link does not show: {blob_key}")


def line_check(scope, data):
    """the yaml of a line a visitor writes: on the canvas of the link, each
    end a thing of it (or one removed a moment ago) or a free place; never
    sealed."""
    if text_of(data.get("canvas")) != scope.canvas_key:
        raise ScopeError("a line written through a link lies on the canvas of the link")
    if is_sealed(data):
        raise ScopeError("a line is never sealed")
    for name in ("from", "to"):
        end = data.get(name)
        if not isinstance(end, dict):
            raise ScopeError(f"a line has two ends: {name} is {{ key, handle }} or {{ place }}", code=-1)
        key = text_of(end.get("key"))
        if not key:
            if not isinstance(end.get("place"), dict):
                raise ScopeError(f"a line has two ends: {name} is {{ key, handle }} or {{ place }}", code=-1)
            continue
        if scope.thing_lies(key) is False or (key in scope.record_by_key and scope.kind_of(key) not in (KIND_HOLDER, KIND_CARD) + KIND_UPLOAD_LIST):
            raise ScopeError(f"the line ends at {key}, which is no thing on the canvas of the link")


def create_check(scope, kind, data, blob_made_key_set):
    """a new holder, card, upload or line (data: its yaml, parsed by
    yaml_need). a blob needs no check: it is bytes, kept as made by the link."""
    if kind == KIND_HOLDER:
        holder_check(scope, data)
    elif kind == KIND_CARD:
        card_check(scope, data)
    elif kind == KIND_LINE:
        line_check(scope, data)
    elif kind in KIND_UPLOAD_LIST:
        upload_check(scope, kind, data, blob_made_key_set)
    else:
        raise ScopeError(f"a link makes no {kind or 'thing of no kind'}")


def update_check(scope, record, data, data_before, blob_made_key_set):
    """the yaml an item of the scope is taken to. record: its record;
    data_before: its yaml now."""
    kind = record["kind"]
    key = record["key"]
    if kind == KIND_HOLDER and key in scope.holder_key_set:
        holder_check(scope, data, kind_before=(data_before or {}).get("kind"))
    elif kind == KIND_CARD and key in scope.card_key_set:
        card_check(scope, data)
    elif kind in KIND_UPLOAD_LIST and key in scope.upload_key_set:
        upload_check(scope, kind, data, blob_made_key_set)
    elif kind == KIND_LINE and key in scope.line_key_set:
        line_check(scope, data)
    else:
        raise ScopeError("a link rewrites an upload, a holder, a card or a line on its canvas, nothing else")
