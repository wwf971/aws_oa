<!-- The requirement of the asset service, in short: what it is for and what it must do. The package's design is doc/README.md; the AWS side is asset_service_impl.md; the former web drive is legacy/. -->

# Asset Service: Requirement

A place for one's files and folders, refactored from a web drive of its own (`legacy/`: a tree of folders in DynamoDB, the bytes in S3, a login page) into a **package of react-doc**: the assets are items of a **frontend object** of a new type, kept by the storage service and signed in by the auth backend that the package aws-utils already uses (`_5_doc_storage`, `_0_auth_cognito`). No backend of its own keeps the assets.

## What it must do

- **Uploads are files and folders.** A folder is kept as it is (a blob per file), as one zip, or encrypted into one file. The person chooses at the upload.
- **Groups, not a tree.** An upload belongs to any number of groups; a group belongs to any number of groups; nothing may hold itself through its members (the groups form a DAG). The order of a group is its own.
- **The view of a group** is a grid of near square cells, an icon filling most of each cell and the name under it. A document shows certain groups by a block naming them. In edit mode the person uploads into a group (choosing the encryption and typing its parameters), takes things out of a group, and orders a group by dragging.
- **A map** reaches any group from all the groups at the top, by the switching viewport of the card diagram framework (cloud-dev-vis).
- **Where the bytes are kept** may be said per upload: the database, object storage, or decided by the size. This is a contract of the storage type (`aws-utils.remote`), honored by the storage service; a storage in the folders of a doc page has one place and only carries the preference.
- **Encryption is a plugin, and data.** A cipher has an id and a name, encrypts and decrypts, and is an item of the drive (its source, loaded by the page): it runs in the page, so encrypting happens before an upload leaves and decrypting after a download arrived.
- **A folder cipher** turns a folder into one file that does not show its structure: its files cut and laid out at random, the names inside the encrypted part, with one password.
- **A password generator** is a block of any document.
- **Accounts.** Whoever has an account of the user pool with the role of the storage service keeps a drive of their own. How the assets of several accounts in one partition would be told apart for access is left for later: a partition at the storage service lies in the space of one account.
- **Temporary pages.** From a page signed in, the person publishes one or more groups as a page anyone with its link can open and download from, without signing in, at a CloudFront distribution of its own, and revokes it. Each page published is an item of the drive. This is a **separate service with resources of its own prefix**: it never reaches the storage service; the page carries the bytes between them, over CORS.
- **The page itself** (the one needing a sign-in) can be published to an S3 bucket served by a CloudFront distribution.
- Everything on AWS is made by the python scripts of this folder (`/doc/aws_oa.md`).
