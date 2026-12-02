# Deployment service: requirement

The sub-project `_doc_page_deploy` is the backend on AWS of the **deployment service** of react-doc: the part of its remote backend that puts the code service and the vault service together, builds a workspace under an environment, and places what was built where people open it.

What the service is, and what it answers, is not written here: react-doc holds the contract, and this sub-project answers it.

- what its resources are (environments, deployments, builds, targets, releases, addresses): `@react-doc/backend_remote/deploy/doc/README.md`
- every route, shape and code, what a target answers, what a builder is told: `@react-doc/backend_remote/deploy/doc/remote-deploy-contract.md`
- the design on AWS (the resources, the rows, the keys of the buckets, the edge): `@react-doc/backend_remote/aws/remote-deploy-aws.md`

What is asked of this sub-project on top of the contract:

1. **Serverless, no fixed fee**: API Gateway, Lambda, DynamoDB, S3, CloudFront.
2. **Its portal is used by the accounts its access rules serve.** A rule is a role (a group of the user pool of `_0_auth_cognito`), with or without a session that passed MFA, per level: `use` (an account places deployments of its own), `system` (what every account shares: a domain, an address of the backend itself). The rules are set by the deployment in its shared config (`_doc_page_config`), and the service keeps a default of its own.
3. **It stands on the other two services without their knowing it.** It reads them through their contracts, as the account that asks, never through what they store; they are changed for nothing but a door for one another, which every service of the remote backend has.
4. **The storage is designed, not grown.** Objects lie under prefixes that hold ids only: the user id, one prefix per kind of resource. What the internet is answered from is kept apart from what the service keeps for itself.
5. **Who sees a deployment and who edits it are two questions.** A deployment is seen by anybody, by anybody signed in, by the people listed, or by its owner, and that holds where its files are answered, not in the page.
6. **Every address the backend generates can be given a name of a domain**: the addresses of what people deploy, and the addresses of the backend itself (the sites of the portals, the apis). With a control panel for it in the portal.
7. **A portal** to see the resources and start the work: a doc page of react-doc, hosted by this sub-project.
8. **The logic knows no AWS**, so it can run elsewhere later (a container, a server): AWS is at its edges only. What every service of the remote backend does the same way is shared, not copied.

How it is built and run: `doc_page_deploy_impl.md`.
