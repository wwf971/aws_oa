# Backend service subsystem: requirement

The sub-project `_doc_page_service` is the backend on AWS of the **backend service subsystem** of react-doc: the part of its remote backend that keeps the backend services a doc page relies on (service templates registered by providers, the instances accounts hold of them, the calls to them).

What the subsystem is, and what it answers, is not written here: react-doc holds the contract, and this sub-project answers it.

- what its concepts are (a template, an instance, a provider, who may use a service, how a doc page relies on one): `@react-doc/backend_remote/service/doc/README.md`
- every route, shape and code, and what a provider answers: `@react-doc/backend_remote/service/doc/remote-service-contract.md`
- the design on AWS (the resources, the rows, who may invoke whom): `@react-doc/backend_remote/aws/remote-service-aws.md`
- the service layer of a desk it is the cloud side of: `@react-doc/main/doc_page_impl_service.md`

What is asked of this sub-project on top of the contract:

1. **Serverless, no fixed fee**: API Gateway, Lambda, DynamoDB.
2. **A service is registered, not built in.** A service is deployed by a sub-project of its own (a provider: `/livestream` is the first) and registers its template here. The subsystem names no provider, and a new one changes nothing of this sub-project.
3. **Every service has the concept of an account.** An instance is held by one account, every call says which account makes it, and two accounts never see each other's. One account may hold several instances of a template; a template may say that an account has one.
4. **Who may use a service is under permission control**, as who may use a doc page template is: an audience of the template, and allowances of an account kept with the account (`_0_auth_cognito`).
5. **The metadata of a service is answered the same way for every service**: its declaration, its apis as OpenRPC, its instances, their state.
6. **The declaration of a service is that of the service layer of react-doc**: a provider is a script of that layer (`service_define.py`) behind a frame, so the same class is a template of a desk and a provider of a cloud.
7. **A portal** to see the templates and the instances: a doc page of react-doc, hosted by this sub-project.
8. **The logic knows no AWS**, so it runs on a desk (the local test, the local server, the tests of providers) and elsewhere later: AWS is at its edges only.

How it is built and run: `doc_page_service_impl.md`.
