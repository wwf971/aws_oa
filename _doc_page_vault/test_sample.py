# a small doc page folder made on this machine, laid out by the folder
# convention of react-doc: documents, an entry naming its source rules and its
# side panel, an asset item, a frontend object with its entry asset and one
# more item in a partition, a component, a virtual root of managed documents.
# the local test (test.py local) and the local server (local_serve.py) put it
# into a vault, so nothing of a desk is needed. every name in it is made up.
#
#   page_sample_file_dict()        { path: text or bytes }
#   page_sample_zip(top_folder)    the same as the bytes of a zip, as a desk
#                                  makes it of a folder (with what a desk adds)
#   workspace_sample_file_dict()   the folder of a workspace
#   page_storage_file_dict()       what a doc page adds to keep a partition of its
#                                  object at a remote storage point
#   workspace_storage_file_dict()  a workspace declaring a remote point for its doc pages

import io
import zipfile

OBJECT_ID = "w6x0sample01"
ENTRY_ITEM_ID = "w6x0sample02"
ENTRY_VERSION_ID = "w6x0sample03"
CARD_ITEM_ID = "w6x0sample04"
CARD_VERSION_ID = "w6x0sample05"
ASSET_ITEM_ID = "w6x0sample06"
ASSET_VERSION_ID = "w6x0sample07"
OBJECT_DIR = f".doc-page/object-frontend/{OBJECT_ID}--Reading list"
PNG_BYTES = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082")


def _item_yaml(item_id, version_id, name, owner_ref="", role=""):
    owner = f"owner:\n  ref: {owner_ref}\n  role: {role}\n" if owner_ref else ""
    return (
        f"itemId: {item_id}\nname: {name!r}\nlang: yaml\ncontentType: text/yaml\nfileExt: yaml\n{owner}"
        f"versionIdHead: {version_id}\nisDeleted: false\nisLocked: false\ntimeCreated: 20261129_10000000+09\n"
        f"versionList:\n  - versionId: {version_id}\n    versionIdPrevList: []\n    time: 20261129_10000000+09\n    size: 10\n"
    )


def page_sample_file_dict():
    return {
        "index.md": "# Sample page\n\nThe home document.\n",
        "guide/install.md": "# Install\n\nHow it is installed.\n",
        "guide/use.md": "# Use\n\nHow it is used: see [install](./install.md).\n",
        "guide/名前.md": "# 名前\n\nA document whose name is not ASCII.\n",
        "image/dot.png": PNG_BYTES,
        ".doc-page/entry.yaml": (
            "docEntry:\n  title: Sample page\n  homeDoc: ~sample/index.md\n"
            "packageList:\n  - name: cloud-dev-vis\n"
            "source:\n  file: ./source.yaml\nsidePanelById:\n  main:\n    file: ./side-panel.yaml\n"
        ),
        ".doc-page/source.yaml": "rules:\n  - action: addFolder\n    alias: sample\n    path: ..\n    collect: recursive\n",
        ".doc-page/side-panel.yaml": "sidePanelById:\n  main:\n    tree:\n      - doc: ~sample/index.md\n        text: Sample page\n",
        ".doc-page/comp-mdx/comp.yaml": "compList:\n  - tagName: SampleCounter\n    entry: ./counter.js\n",
        ".doc-page/comp-mdx/counter.js": "export const SampleCounter = {};\n",
        f".doc-page/asset/{ASSET_ITEM_ID}--stock/item.yaml": _item_yaml(ASSET_ITEM_ID, ASSET_VERSION_ID, "stock"),
        f".doc-page/asset/{ASSET_ITEM_ID}--stock/{ASSET_VERSION_ID}.yaml": "rows:\n  - [apple, 3]\n",
        f"{OBJECT_DIR}/object.yaml": f"id: {OBJECT_ID}\nentry: {ENTRY_ITEM_ID}\n",
        f"{OBJECT_DIR}/item/{ENTRY_ITEM_ID}/item.yaml": _item_yaml(ENTRY_ITEM_ID, ENTRY_VERSION_ID, "", f"frontend:{OBJECT_ID}", "entry"),
        f"{OBJECT_DIR}/item/{ENTRY_ITEM_ID}/{ENTRY_VERSION_ID}.yaml": "name: Reading list\ntype: example.list\ndescription: books to read\n",
        f"{OBJECT_DIR}/item/example/item-list.yaml": f"itemList:\n  - id: {CARD_ITEM_ID}\n",
        f"{OBJECT_DIR}/item/example/{CARD_ITEM_ID}--dune/item.yaml": _item_yaml(CARD_ITEM_ID, CARD_VERSION_ID, "dune", f"frontend:{OBJECT_ID}", "item"),
        f"{OBJECT_DIR}/item/example/{CARD_ITEM_ID}--dune/{CARD_VERSION_ID}.yaml": "title: Dune\nauthor: Frank Herbert\n",
        ".doc-page/doc-managed/w6x0sample08--notes/root.yaml": "rootId: w6x0sample08\nalias: notes\nmode: text\n",
        ".doc-page/doc-managed/w6x0sample08--notes/w6x0sample09--a.doc.yaml": "path: a.md\n",
        ".doc-page/doc-managed/w6x0sample08--notes/w6x0sample09--a.md": "# A\n",
    }


def page_sample_zip(top_folder="sample-page", file_dict=None):
    """the folder zipped as a desk does it: under its own name at the top,
    with a resource fork and a .DS_Store beside the files."""
    buffer = io.BytesIO()
    prefix = f"{top_folder}/" if top_folder else ""
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for path, data in (file_dict or page_sample_file_dict()).items():
            zip_file.writestr(f"{prefix}{path}", data)
        zip_file.writestr(f"{prefix}.DS_Store", b"\x00\x00")
        zip_file.writestr(f"__MACOSX/{prefix}._index.md", b"\x00")
    return buffer.getvalue()


def workspace_sample_file_dict():
    return {
        ".doc-workspace/workspace.yaml": "title: Sample workspace\npackageList:\n  - name: cloud-dev-vis\n",
        ".doc-workspace/hotkey.yaml": "keyList: []\n",
    }


# what a template is made of in the test: the sample page with a storage point
# of a remote type declared, and the partition "mine" of its object bound to it
# (nothing but the bind lies in the folder: the items are at the point)
STORAGE_POINT_ID = "cloud"
STORAGE_TYPE_REMOTE = "aws-utils.remote"
STORAGE_URL = "https://storage.example.com"
PARTITION_REMOTE = "mine"
WORKSPACE_POINT_ID = "team"
WORKSPACE_POINT_SPACE = "team-notes"


def page_storage_file_dict():
    return {
        ".doc-page/asset-storage.yaml": (
            "# The storage points of this doc page.\n# A remote one keeps a partition at a backend the page reaches itself.\n\n"
            "storagePointList:\n"
            f"  - id: {STORAGE_POINT_ID}\n    type: {STORAGE_TYPE_REMOTE}\n    label: Cloud\n"
            f"    config: {{ url: \"{STORAGE_URL}\", cacheMode: readThrough }}\n"
            "    auth: { provider: frontend:w6x0sample10 }\n"
            "  - id: pack-small\n    type: file-pack\n    config: { packSizeMax: 1048576 }\n"
        ),
        f"{OBJECT_DIR}/item/{PARTITION_REMOTE}/partition.yaml": (
            f"storagePoint: {STORAGE_POINT_ID}\nstorageType: {STORAGE_TYPE_REMOTE}\n"
            f"owner: {{ ref: frontend:{OBJECT_ID}, typeId: example.list }}\npartition: {PARTITION_REMOTE}\n"
        ),
    }


def workspace_storage_file_dict():
    return {
        ".doc-workspace/asset-storage.yaml": (
            "storagePointList:\n"
            f"  - id: {WORKSPACE_POINT_ID}\n    type: {STORAGE_TYPE_REMOTE}\n"
            f"    config: {{ url: \"{STORAGE_URL}\", space: {WORKSPACE_POINT_SPACE} }}\n"
            "    auth: { provider: frontend:w6x0sample10 }\n"
        ),
    }
