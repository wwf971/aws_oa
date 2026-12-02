# Code service: requirement

The sub-project `_doc_page_code` is the backend on AWS of the **code service** of react-doc: the part of its remote backend that keeps the code a doc page is built from.

What the service is, and what it answers, is not written here: react-doc holds the contract, and this sub-project answers it.

- what its resources are (git repositories, commits, parses, libraries, actions): `@react-doc/backend_remote/code/doc/README.md`
- every route, shape and code: `@react-doc/backend_remote/code/doc/remote-code-contract.md`
- what a parse reads from a commit: `@react-doc/backend_remote/code/doc/remote-code-parse.md`
- the design on AWS (the resources, the rows, the keys): `@react-doc/backend_remote/aws/remote-code-aws.md`

What is asked of this sub-project on top of the contract:

1. **Serverless, no fixed fee**: API Gateway, Lambda, DynamoDB, S3; no CodeCommit, CodeBuild or CodePipeline.
2. **Used by the accounts its access rules serve.** A rule is a role (a group of the user pool of `_0_auth_cognito`), with or without a session that passed MFA; the rules are set by the deployment in its shared config (`_doc_page_config`), and the service keeps a default of its own. Usually: whoever keeps the code of a deployment, with MFA.
3. **A repository is added from GitHub by its url**, and kept as one zip of its `.git` folder. A commit is kept as one zip of its files. A commit remembers its repository and does not need it: the zip of a repository is replaced by a newer one, or removed, at any time.
4. **Each kind of resource has a prefix of its own in the bucket, below the user id.**
5. **A portal** to see the resources and start the actions: a doc page of react-doc, hosted by this sub-project.
6. **The logic knows no AWS**, so it can run elsewhere later (a container, a server): AWS is at its edges only.

How it is built and run: `doc_page_code_impl.md`.
