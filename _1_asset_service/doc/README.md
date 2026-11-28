<!-- Root document of the package asset-service: the drive (a frontend object type), its model, its modes, how bytes come in and go out encrypted, the ciphers as data, the password generator, the temporary pages and their share service, and a drive kept in the cloud. The wire contract of the share service is share-contract.md; the AWS side of the sub-project is ../asset_service_impl.md; the former web drive is ../legacy/. -->

# asset-service: A Drive of Groups

A **drive** is a frontend object holding what a person uploads: files and folders, gathered in **groups**. It replaces the web drive this folder used to be (a tree of folders with a login page of its own, now in `legacy/`) with a type of react-doc: the drive is shown by blocks of any document, kept in the folders of a doc page or at the storage service of the package aws-utils, and signed in to with its auth provider.

<!--renderComp=DiagramText-->
```text
a document                                  the drive (frontend:{id}, type asset-service.drive)
  ObjectFrontend, mode groups ──┐             uploads    file, folder    what each is (yaml)
  ObjectFrontend, mode map ─────┼── reads ──►  bytes      blob            read when downloaded
  ObjectFrontend, mode share ───┘             groups     group           members, in order: a DAG
                                              ciphers    cipher          code, run in the page
        │ encrypt, decrypt: in the page       pages      share           temporary pages published
        ▼
  the storage of the partition          a partition in the folders of the doc page, or held by
                                        a storage point (aws-utils.remote: the person signed in)
  the share service (doc/share-contract.md)   temporary pages: never reaches the storage
```

Try it below: the drive of this document is made up (`script-page/example-create.mjs`), and its encrypted uploads take the password `example-password`.

## The model

Every piece of a drive is an asset of its object, named by its key. **An upload is two kinds of asset**: a small yaml item saying what it is (its name, size, type, how it is kept and encrypted), and binary items holding its bytes. A view reads the first kind only, so it never downloads bytes to show a cell.

| kind | data | what it is |
| --- | --- | --- |
| `file` | yaml | an uploaded file: `fileName`, `contentType`, `size`, `timeUploaded`, `stored { size, blobList }`, `cipher?` |
| `folder` | yaml | an uploaded folder: `folderName`, `mode` (`raw`, `zip`, `cipher`), `size`, `entryCount?`, and `stored`, or for `raw` an `entryList` of files each with its `stored` |
| `blob` | bytes | the stored bytes of an upload, or one part of them (at most 32 MB a blob) |
| `group` | yaml | `description`, `memberList`: keys of uploads and groups, in the order of the group |
| `cipher` | js | the source of a cipher ([Ciphers](#ciphers)); its key is its id |
| `share` | yaml | a temporary page published from groups ([Temporary pages](#temporary-pages)) |

The kinds are declared in `type.yaml` as kinds of react-doc's registry (react-doc: `main/doc_page_impl_type.md#kinds-of-data-items`): `file`, `folder` and `group` with a schema of the keys above, `blob` as bytes of any media type, `cipher` as a text in js. A write that does not fit its kind is refused, at a storage point in the cloud as in the folders of a doc page.

**Groups form a DAG, not a tree.** An upload may be in any number of groups, a group in any number of groups, and no group may hold itself through its members. A membership that would close a cycle is refused before it is written (`driveGroupMemberAddProblem`); one written by hand is left out when read, and reported. There is no folder of the drive: where an item lies on disk says nothing, and its name is the name of its record.

<!--renderComp=DiagramText-->
```text
the example drive               the top: every group no group holds, then the uploads no group holds

Photos ───────── photos-2026 (a folder, zipped), logo.svg
Documents ────── meeting-notes.md, budget-2026.csv, Plans
Shared with ──── Plans ───────── secret-plan.md (encrypted), diary (a folder encrypted into one file)
  the team       Web ─────────── site (a folder kept as it is), logo.svg
readme.txt                      in no group
```

`Plans` is in two groups and `logo.svg` in two: one item, shown wherever a group holds it.

## The groups view

The mode `groups` draws a place of the drive as a grid of near square cells, an icon filling most of each and the name under it. A click on a cell is what it is for: a group is entered (the line above the grid goes back), an upload is downloaded at once, its steps shown under its name. An encrypted upload first asks for its password in a small prompt at the cell, and downloads when it is given; a folder kept in one cipher file comes down as a zip of its files. The ⋯ of a cell (also a right click, or the menu key) opens its menu: download, **Details…** (a dialog with its size, how it is kept, its cipher, when it was uploaded, the groups it is in, and the files of a folder kept as it is), and, while the drive is changed, the changes below.

<!--renderComp=ObjectFrontend-->
```yaml
object: frontend:w660aa78bjm
mode: groups
```

A block shows **certain groups** by naming them, each a section of its own:

<!--renderComp=ObjectFrontend-->
```yaml
object: frontend:w660aa78bjm
mode: groups
param:
  groupList: [photos, plans]
  cellSize: 96
```

| param | does | default |
| --- | --- | --- |
| `group` | one group shown (its key) | the top of the drive |
| `groupList` | several groups, each a section with its title | |
| `isTitleShown` | a title over a single group | `false` |
| `cellSize` | the size of a cell, in px (72 to 200) | `112` |
| `height` | the most a grid is tall before it scrolls | `26rem` |

**Changing the drive** happens in the edit mode of the document, as every mode writes: **Upload…** into the group shown, **New group…**, and in the menu of a cell, renaming it, adding it to another group, taking it out of the group shown, and deleting it for good, each asked in the same small prompt at the cell. Dragging a cell onto another places it before that one and writes the order of the group. A drive held by a storage point belongs to the person signed in rather than to the document, and a built page has no edit mode: there the mode offers **Manage**, which gives the same controls while the drive can be written.

## The map

The mode `map` puts every group in one switching viewport of the package cloud-dev-vis (its [flexible switch](@react-doc/package/cloud-dev-vis/doc/card-diagram-flexible-switch.md)): at the top, all the groups no group holds, each a card showing what it holds; a click zooms into a group, whose own groups are cards again and whose uploads are icons. The path bar goes back up, and its menus list the groups beside and below. A group held by two groups has a scene under each. An upload clicked is downloaded, as in the grid: its password asked at it first when it is encrypted, the steps of the download in the line above the viewport.

<!--renderComp=ObjectFrontend-->
```yaml
object: frontend:w660aa78bjm
mode: map
param:
  height: 460
```

The scenes are generated from the drive (`DriveScenes.js`): `/groups` is the top, `/groups/{key}/{key}…` a group reached through the groups holding it, `/groups/~ungrouped` the uploads of no group. A group keeps the node id `g:{key}` and an upload `e:{key}` in every scene, so a switch moves what two scenes share.

## Uploading and downloading

Both run in the page. What is encrypted is encrypted before anything leaves the page, and decrypted after everything arrived; the storage, the share service and whoever reads them see only what was stored.

<!--renderComp=DiagramText-->
```text
an upload (DriveTransfer.js driveUploadRun)          a download (driveEntryOpen)
  the files read in the page                           the blobs read, in order, and joined
  a folder: zipped, kept as it is, or given            decrypted by the cipher the upload
    to a folder cipher                                   names, with what the reader types
  encrypted by the cipher chosen                       a folder: one zip of its files
  cut into blobs of at most 32 MB                      handed to the browser as a file
  the upload's yaml, naming its blobs
  the groups chosen, naming the upload
```

| a folder is | kept as | encrypted by |
| --- | --- | --- |
| zipped (`zip`) | one zip file | a file cipher, or nothing; the names can be read in the zip |
| kept as it is (`raw`) | a blob per file, the paths in its yaml | a file cipher on each file, or nothing; the paths stay readable |
| encrypted into one file (`cipher`) | one file | a folder cipher: the names and the structure are inside |

- **The blobs come first.** The upload's yaml is written after its blobs and the groups after the upload, and a failure part way removes the blobs already made, so no bytes are left that nothing names.
- **Where the bytes are kept** may be chosen at the upload: decided by the size, the database, or object storage. It is the `storagePreference` of the blobs, which the storage service honors ([its contract](@react-doc/package/aws-utils/doc/storage-contract.md#where-the-bytes-are-kept)); in the folders of a doc page there is one place, and the item only carries it.
- **Large files** are cut into parts, so no blob passes what one version of the storage may hold. A file is read whole into the page, encrypted and decrypted whole: a few hundred MB is what a browser tab handles well.

## Ciphers

A cipher is a plugin, and it is data: the source of an ES module kept as an item of the drive (kind `cipher`, key = its id), loaded by the page when an upload or a download needs it (`cipher-host.js`). It imports nothing, so the same text runs in a doc page, on a built page and on a temporary page, which receives it as a file.

```js
export const cipher = {
  id: 'aes-gcm-password',             // what an upload names; the key of its item
  name: 'AES-256-GCM, password',
  input: 'file',                      // file: bytes -> bytes; folder: [{ path, bytes, isDir? }] -> bytes, and back
  paramList: [{ id: 'password', label: 'Password', kind: 'password', isRequired: true }],
  encrypt: async (input, param, util) => …,   // util: { crypto, progress? }
  decrypt: async (bytes, param, util) => …,
};
```

| cipher | input | what it writes |
| --- | --- | --- |
| `aes-gcm-password` | a file | AES-256-GCM with a key from the password (PBKDF2-SHA-256, 600 000 rounds), in segments of 1 MB, each authenticated with its place and whether it is the last: a wrong password, a changed byte, a segment moved or the end cut off is refused, never decrypted wrong |
| `folder-scramble-password` | a folder | the files cut into chunks of random sizes laid out in a random order, the index of paths and sizes inside, random padding to a multiple of 64 KB plus a random number more; then encrypted as above. The file shows its rounded size and nothing else, where an encrypted zip still shows every name |

The mode `cipher` lists the ciphers of a drive and tries each one in the page:

<!--renderComp=ObjectFrontend-->
```yaml
object: frontend:w660aa78bjm
mode: cipher
```

A cipher runs with the rights of the page. A drive should hold only ciphers its owner wrote or trusts, the way a doc page holds only components it trusts.

## The password generator

`PasswordGenerate` is a block of any document. Its passwords are drawn in the page by Web Crypto, every character uniformly from the sets chosen (rejection sampling), each set present at least once; nothing is written into the document or sent anywhere. The upload dialog has the same generator beside its password field.

<!--renderComp=PasswordGenerate-->
```yaml
length: 24
count: 3
```

| key | does | default |
| --- | --- | --- |
| `length` | 8 to 128 | `24` |
| `setList` | of `lower`, `upper`, `digit`, `symbol` | all four |
| `isClear` | the characters easily mistaken (`l 1 I O 0`) left out | `false` |
| `count` | how many, 1 to 10 | `3` |

## Temporary pages

A **temporary page** shows one or more groups to anyone holding its link, without signing in, until it is revoked. Each is a CloudFront distribution of its own, at a random address that tells nothing. The **share service** makes them: a backend of its own prefix that never reaches the storage service. The page in between carries the bytes, encrypted as they are kept.

<!--renderComp=DiagramText-->
```text
the mode share (signed in)              the share service (its own prefix)
  the groups chosen                       POST /share/create ──► signed PUT urls
  share.json: groups, uploads, ciphers    PUT  share.json, cipher/…, data/… ──► S3
  the bytes read from the drive           POST /share/publish ──► a CloudFront distribution
  an item of kind share recorded          GET  /share/list: deploying ─► ready
                                          POST /share/revoke: the files removed at once,
anyone with the link                        the distribution disabled, then deleted
  https://d….cloudfront.net/  ──► index.html (AssetShareView) ──► share.json, data/…
  an encrypted upload: its password, typed in the page; decrypted there
```

- **The mode `share`** is the console. It lists the pages published, each with the groups it holds, its state (being deployed, ready, revoked), its link and **Revoke…**. **New temporary page…** opens a dialog: the groups of the drive in the grid of the drive, a click putting one on the page (a group inside a chosen one is marked included), the files that become public listed under them with their sizes and which need a password, then the title and **Publish**. Every page published is an item of the drive (kind `share`) holding its id, link, groups and state, kept in step with what the service answers.
- **The share page** is one page for every temporary page (`share-page/`, built into one html file and kept by the service), the block `AssetShareView`: the groups of its `share.json` in the grid of the drive, downloaded and decrypted in the page.
- **What may travel**: the service signs urls for `share.json`, `cipher/{id}.js` and `data/{key}` only, each with a content type it chooses and the size announced; `index.html` is its own. A client cannot make a temporary page serve a page of its own making.
- **Who may publish**: an account holding the role `asset-service`, checked by the service on every request. The routes, the states and the limits are [the share contract](share-contract.md).

A drive names its share service in its entry: `metadata.share { url, authProvider }`.

## A drive in the cloud

A doc page keeps its drive at the storage service of aws-utils by a type of its own binding a partition to its storage point, so the drive belongs to the person signed in: the same on every machine, on a built page too. The point the generated page declares asks for notifications (`isNotifyEnabled: true`): where the deployment of the storage service has its channel, an upload or a change of a group made on another device shows in an open drive at once, and a tab does not read again what it wrote itself (`@react-doc/package/aws-utils/doc/storage-contract.md#notifications`).

```yaml
# .doc-page/type.yaml of the doc page
typeList:
  - id: asset-site.drive
    extendList: [asset-service.drive]
    partitionList:
      - { id: cloud, label: Cloud, storagePoint: cloud, isDefault: true }   # what is uploaded
      - { id: local, label: This doc page }                                 # the ciphers
```

`script-page/page-create.mjs` makes such a doc page from the deployments of the backends (their `config_gen.yaml`): an auth provider, the storage point, a drive with its ciphers and its share service, its cloud partition bound to the point, and the documents showing them. Nothing of the page is kept: it is generated, so it is **made where it is needed and removed after**, always under `generated/` of this folder, which git ignores: `generated/site-page` while `site-dev.mjs` serves it, `generated/run-*/site-page` for a script (the folder name `site-page` is its alias in links). The values are the deployment's own and stay out of git with the `config_gen.yaml` they come from.

| what | how |
| --- | --- |
| the site bucket of the sub-project, behind its CloudFront distribution | `python3 ensure_frontend.py --site` ([the AWS side](../asset_service_impl.md)): made, built, placed, removed |
| the GitHub Pages of the repository aws_oa | `python3 publish_gh_pages.py`: the branch `gh-pages`, one commit replaced at every publish |
| served from source, to try a change | `node script-page/site-dev.mjs [--port N]` (`launch-dev aws-asset-service`): made, `react-doc dev` on it, removed when the server stops |

`site_page.py` is the one way the python scripts make it (`with site_page_made() as dir_page`), `drive_write.py` included.

**The ids are what is kept.** The data of every account is filed at the storage service under the identity of the drive object of the page (`{ ownerRef: frontend:{id}, partition: cloud }`). So the page is made with the same objects every time: the first run records the ids of the account and the drive in this sub-project's `config_gen.yaml` (`site_page: { account_object_id, drive_object_id }`), and every later run makes them again with those ids (react-doc's `object-frontend/create` takes an `id` made before). Losing that entry would make a page with new objects, which do not see the data; the old partitions are then listed in the Asset service tab, as kept by no object, and putting the ids back finds them again.

Two roles of the user pool matter: `doc-storage` to keep a drive at the storage service, `asset-service` to publish temporary pages.

### Writing into a drive from outside the page

`drive_write.py` is for the owner of the deployment: it writes into the drive of an account without the account's password, asking the storage service and the share service through their own functions with the identity of the account (its sub and its groups, read from the user pool), so every rule of the services applies as for the page. Bytes travel as the page sends them, and a cipher runs only in `script-page/upload-prepare.mjs`, with the code of the page.

```text
python3 drive_write.py legacy --username NAME            the former web drive (legacy/) of the account into its drive:
                                                         every folder of its tree a group, every file an upload,
                                                         an uploaded folder an upload kept as it is; run again, it
                                                         skips what it wrote (each says the node it came from)
node script-page/upload-prepare.mjs --out DIR --name N   files or a folder made into an upload by the code of the
     (--folder D | --file F …) [--cipher ID               page (zipped, encrypted; the password from an environment
     --password-env VAR] [--folder-mode cipher]           variable, never on a command line)
python3 drive_write.py upload --username NAME --dir DIR [--group G]    that upload into the drive, into a group
python3 drive_write.py share --username NAME --group G [--title T]     a temporary page of a group, recorded in the drive
```

## Files

<!--renderComp=DiagramText-->
```text
doc-package.yaml, type.yaml       the package, the type asset-service.drive
comp-mdx/drive/
  DriveData.js                    the model: descriptors, groups as a DAG, cells, paths, a share
  DriveRead.js                    the assets of a drive as the modes read them
  DriveTransfer.js                uploading and downloading, groups changed
  AssetDriveGroups.jsx            mode groups, with DriveGrid, DriveAction (what a click does, the popover
                                  at a cell, the details), DriveUploadPopup
  AssetDriveMap.jsx, DriveScenes.js   mode map: the scenes of the drive
  AssetDriveShare.jsx, DriveShareApi.js   mode share: the console of the share service
  AssetDriveCipher.jsx            mode cipher
comp-mdx/cipher/                  cipher-host.js, zip-write.js, source/ (the two ciphers)
comp-mdx/password/                PasswordGenerate, password-gen.js
comp-mdx/share-view/              AssetShareView: the block of a temporary page
share-page/                       the doc page every temporary page serves
script-page/                      example-create.mjs, page-create.mjs, site-dev.mjs, upload-prepare.mjs
site_page.py                      the doc page of the deployment, made for a script and removed after
drive_write.py                    into the drive of an account, from outside the page
publish_gh_pages.py               the doc page of the drive on GitHub Pages
doc/                              this document, share-contract.md
*.py, backend/                    the share service and the hosting of a built page (aws_oa)
legacy/                           the former web drive
```

Tests: `npm test` here (the model, the ciphers, the zip, the generator); `test.py local` for the share service.

## What is left for later

- **Several accounts in one partition.** A partition at the storage service lies in the space of one account, so a drive in the cloud is one person's. Telling the assets of several accounts apart inside one partition, for who may read and write what, is not designed yet.
- **Expiry.** A temporary page lives until it is revoked; one revoked by a date needs something that runs when nobody asks (a scheduled function).
- **Streaming.** Encrypting, decrypting and zipping take a file whole into the page; the segments of the ciphers are made for streaming, and a download written as it arrives (the File System Access api) would lift the bound.
- **Ordering the top.** The groups at the top keep the order they were made in.
