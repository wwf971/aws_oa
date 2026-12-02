# Vault service: requirement

The sub-project `_doc_page_vault` is the backend on AWS of the **vault service** of react-doc: the part of its remote backend that keeps doc pages and workspaces, as the folders a development server reads and writes on a desk.

What the service is, and what it answers, is not written here: react-doc holds the contract, and this sub-project answers it.

- what its resources are (vaults, doc pages and workspaces as root folders, snapshots, the model, actions): `@react-doc/backend_remote/vault/doc/README.md`
- every route, shape and code: `@react-doc/backend_remote/vault/doc/remote-vault-contract.md`
- the design on AWS (the resources, the rows, the keys of the buckets): `@react-doc/backend_remote/aws/remote-vault-aws.md`

What is asked of this sub-project on top of the contract:

1. **Serverless, no fixed fee**: API Gateway, Lambda, DynamoDB, S3, CloudFront for the portal.
2. **Used by the accounts its access rules serve.** A rule is a role (a group of the user pool of `_0_auth_cognito`), with or without a session that passed MFA; the rules are set by the deployment in its shared config (`_doc_page_config`), and the service keeps a default of its own. Usually: an account that keeps vaults of its own, as it is, and whoever runs the backend, with MFA.
3. **Every account has a default vault**, made by the service the first time it serves the account, and never removed: a person who has just registered finds a vault, not an empty place.
4. **The storage is designed, not grown.** The bytes of what the vault keeps are objects under prefixes that hold ids only: the user id, the vault, one prefix per kind of resource. A name or a path is never part of a key. What a page sends is kept apart from what the vault keeps.
5. **Routes for maintenance, beside the routes a page uses.** Whoever runs the deployment (a script, an agent) reaches the same routes as an account, without a person's session, and works through the model of a doc page, never on stored objects.
6. **A portal** to see the resources and start the actions: a doc page of react-doc, hosted by this sub-project.
7. **The logic knows no AWS**, so it can run elsewhere later (a container, a server): AWS is at its edges only. What every service of the remote backend does the same way is shared with the code service, not copied.

How it is built and run: `doc_page_vault_impl.md`.
