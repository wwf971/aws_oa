# Shared config of the remote backend: requirement

The sub-project `_doc_page_config` is the **shared config** of a deployment of the remote backend of react-doc on AWS: the one place where the deployment says what several of its services must be told alike.

1. **One place for what concerns several services.** Who may register, what a new account is given, which role opens which service and whether it is asked a second factor (MFA) are decided once, here, not in each service. A service keeps a default of its own for a deployment without this sub-project.
2. **Behaviour by config, not by code.** Whether MFA is asked in a situation (a service, a level of it, a role) is a rule written here. Who may register is a mode written here (`closed`, `allowList`, `open`), with its allow list.
3. **A change needs no deployment of a service.** Running one script of this sub-project is how a rule or the allow list is changed; it holds at every service within about a minute.
4. **The truth is files, the scripts the only writer** (`/doc/aws_oa.md#arthitecture-ensurement`): layered config (`config.yaml`, the authentic `config.0.yaml`), written into AWS by `ensure_architect.py`. What was written before is kept, so a decision can be read back.
5. **Nothing wrong is ever applied.** A section that does not read is refused before it is written; a service that cannot read its rules answers a failure, never "everybody".
6. **It knows no service.** It holds sections and checks their shape; what a section means, and what a service does with it, is the contract's and the service's.

What a section means is fixed by react-doc, which is the source of truth: `@react-doc/backend_remote/config/doc/README.md`. The design on AWS: `@react-doc/backend_remote/aws/remote-config-aws.md`. How this sub-project is built and run: `doc_page_config_impl.md`.
