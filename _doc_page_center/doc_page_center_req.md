# Management center: requirement

The sub-project `_doc_page_center` is the **management center** of a deployment of the remote backend of react-doc on AWS: one page where a person comes in, and where the account signed in manages what it keeps in the cloud.

1. **The way in.** The address of the center opens a landing where a person signs in or registers (with an email and a password, or with Google where the deployment has it). The link of a confirmation email, and Google, lead back to the same landing, which says what came back and lets the person sign in.
2. **From a new person to a doc page without anybody's help.** A person who registered and confirmed their address signs in and finds what their account may use: its default vault is there, a doc page and a workspace are made in it. What a new account may use is the deployment's decision (its shared config, `_doc_page_config`), not this page's.
3. **One page for everything of an account**: its vaults, doc pages and workspaces (the vault service), the code its pages are built from (the code service), its deployments with who sees each and the addresses they have (the deployment service), the services its pages rely on and its instances of them (the backend service subsystem), its asset storage (the storage service), its account.
4. **A doc page of react-doc and its portals.** The center is a doc page, not an app of its own: its landing and each service are portals of it, apps in the whole window, and the same consoles stand in its documents.
5. **It adds no backend.** Everything it shows is asked of the services it names, each deciding at every request who is served. The center itself holds nothing secret.
6. **Hosted like every portal** of the deployment: built as one html file, served by a CloudFront distribution from a private bucket, and so one of the endpoints of the backend the deployment service can give a name of a domain.

How it is built and run: `doc_page_center_impl.md`.
