<!-- The requirement of the storage service: it points to the contract the service answers, and states what this repository asks on top of it. The design is in doc_page_storage_impl.md. -->

# Storage Service Requirement

The storage service is the AWS backend of the storage type `aws-utils.remote` of react-doc: a page keeps partitions of frontend objects (items, their versions, the records naming them) at the service, and talks to it directly from the browser.

## The contract is the requirement

What the service must answer is written in one document, which is the source of truth:

`@react-doc/package/aws-utils/doc/storage-contract.md`

Every route, argument name, code, http status, limit and rule of that document is to be implemented exactly. The service is written against the contract and never the other way round: where the contract leaves a choice or cannot be met, the reading taken is written down ([doc_page_storage_impl.md#readings-of-the-contract](doc_page_storage_impl.md#readings-of-the-contract)) so that the contract can be corrected, and the contract is not edited from here.

The rules of an item (events, locks, save modes, the relinking when a version is deleted) are those of the local asset store of react-doc, `@react-doc/main/doc_page_impl_asset.md#stores-items-versions`.

## What this repository asks on top

- **Only resources billed per use**: an API Gateway http api, one Lambda function, one DynamoDB table billed per request, one private S3 bucket. Nothing with a fixed monthly cost.
- **Who may ask** is decided by the auth backend `_0_auth_cognito`: a token of its user pool (any app client of it), the group named in the config of the service, an account that is not turned off. The service keys its data by the user id of the user table, never by the id Cognito gave.
- **One response format.** Every response the code of the service produces is one json object `{ code, message, data }`, whatever happened.
- **Notifications are a choice of the deployment.** The notification channel of the contract is made only when the config of the deployment turns it on (`doc_page_storage.notify.enabled`); a deployment without it must work as before and say so (`apiSetList` of `/status`). Every change it tells names its actor, the user id and the client instance of the request (`@react-doc/main/doc_page_impl_client_instance.md`).
- **Python scripts only.** Everything on AWS is made, changed and removed by the scripts of the sub-project, so the whole process can be done again on an account that has nothing; the check of a deployment is a script too.
- The project rules of `/doc/aws_oa.md`: layered config, the name prefix with the `--` separator, `ensure_architect.py` with `--delete all`, a test that makes a temporary stack and removes it, `--clean`.
