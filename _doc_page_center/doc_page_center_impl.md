# Management center: implementation

How the sub-project `_doc_page_center` is built and deployed. What it is for: `doc_page_center_req.md`.

```text
_doc_page_center/
  config.yaml              the config, example layer (config.0.yaml: authentic, git-ignored)
  config_gen.py            the names of its resources (its site), which sub-projects its page names
  ensure_frontend.py       its site: ensured, the page built and placed; --delete
  script-page/
    page-create.mjs          makes the doc page of the center
    site-dev.mjs             serves it on this machine while it runs (port 45206)
  generated/               what scripts make (git-ignored)
```

## The page

`script-page/page-create.mjs` makes a doc page of react-doc from what the ensure scripts of the backends recorded:

```text
the config_gen.yaml of                     the page
_0_auth_cognito   the user pool, and    -> an auth provider object (aws-utils.auth-cognito), with
                  Google when it has       "federated" when the pool federates an identity provider
                  it
                                        -> the home object (remote-center.center)   portal Home:
                                           the page opens with it (PortalDefault)
_doc_page_deploy  its api endpoint      -> a deployment service object   portal Deploy
_doc_page_vault   its api endpoint      -> a vault service object        portal Vault
_doc_page_code    its api endpoint      -> a code service object         portal Code
_doc_page_service its api endpoint      -> an object of the subsystem    portal Services
_doc_page_storage its api endpoint      -> a storage point (asset-storage.yaml), and a notebook
                                           whose partition Cloud the point holds
documents: the center, one per service (its console as a block), the asset storage, the account
```

- **The page opens with its Home** (`@react-doc/backend_remote/center`, the package `remote-center`): nobody signed in, the sign-in form stands in the page (registering and **Continue with Google** are steps of it); signed in, a block per service says what the account holds there and opens its portal, or says why the service does not serve the account. Which services, in which order, what relates one to the next and which numbers a block says are written into the entry of the home object by `page-create.mjs` (`HOME_SERVICE_LIST`).
- **The portals are those of the packages of react-doc** (`@react-doc/backend_remote/center`, `deploy`, `vault`, `code`, `service`): the center writes no component. The way in of a target, a portal the type of the deployment service declares for every page, is hidden here (`PortalHiddenList`).
- **The asset storage** is the storage point `cloud` of the page: the storage service of `_doc_page_storage`, reached by the page as the person signed in. It is managed in the settings panel of the page (the storage points, the partitions bound to one, the space of the account), which the document **Asset storage** says. The notebook there is something to manage: its partition **Cloud** is kept at the point.
- **The same page every time.** The ids of its objects are recorded in `config_gen.yaml` (`site_page`), so the addresses of its portals stay what they were.
- **Who is served is not the page's to say.** Each service applies its access rules at every request (a role, with or without MFA: the section `access` of `/_doc_page_config`); an account that uses the storage also holds the role of the storage service (`doc-storage`). An account that registered is given the roles the sign-up policy names (`signUp.roleList` there), so what a new person can do right after signing in is decided in that one place.
- **The page must be one a person is sent back to.** The link of a confirmation email and Google lead to the addresses `account_service.signup.return_url_list` of `/_0_auth_cognito` lists: the address of this site, and `http://localhost:45206/` for the page served on this machine. A site made under another address is added there, and `_0_auth_cognito` ensured again.

## Scripts

```sh
python3 ensure_frontend.py             # the site: bucket, distribution, the page built and placed
python3 ensure_frontend.py --delete    # the site removed
node script-page/site-dev.mjs          # the page served on this machine (port 45206)
```

## A new person, start to end

```text
https://{the site}/                       Home, nobody signed in: the sign-in form
  -> Create an account: an email, a password
       the pool asks the account service: may this address register? (signUp of /_doc_page_config)
  -> an email with a link to this site
  -> the link: Home again; the address is confirmed, the form says so with the email filled in
       the account is given its roles (signUp.roleList) and its rows of the user table
  -> signs in
  -> Home, signed in: Vaults (1 vault: the default vault), Deployments, Code
       a block of a service that does not serve the account says why (Code: its rule asks the
       role doc-page-manage with MFA)
  -> Open: the portal Vault; a doc page and a workspace made in the default vault
```

What decides each step, and where it is changed:

| step | decided by | changed in |
| --- | --- | --- |
| who may register, in which way | the sign-up policy | `/_doc_page_config` (section `signUp`), its ensure script |
| what a new account is given | `signUp.roleList` | the same |
| which role opens which service, with MFA or not | the access rules | `/_doc_page_config` (section `access`), its ensure script |
| that a vault is there | the vault service | `/_doc_page_vault` (the default vault) |
| where a link leads back | the pages listed | `/_0_auth_cognito` (`account_service.signup.return_url_list`) |
| Google | the pool federating it | `/_0_auth_cognito` (`auth_cognito_impl.md#google-as-an-identity-provider`) |

`ensure_frontend.py` is `/aws_utils/site_util.py` (`PortalSite`) with which sub-project this is. It refuses to run while a sub-project its page names was not ensured (`config_gen.SUB_NEEDED_LIST`). After the site is made, run `ensure_architect.py` of `_doc_page_deploy` once more: it gathers the endpoints of the backend, and the center is then one of them (**Addresses** of the portal Deploy).

## IAM policy of the deploy user

The statements `Bucket` and `Site` of the vault service's document (`/_doc_page_vault/doc_page_vault_impl.md#iam-policy-of-the-deploy-user`), with the prefix of this sub-project.
