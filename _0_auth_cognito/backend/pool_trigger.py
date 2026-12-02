# what the user pool asks the account service while a person registers: the
# pool trigger. cognito invokes the function of the account service with an
# event that has a triggerSource, and waits (5 seconds at most) for the same
# event back; an exception refuses what the pool was about to do.
# ../auth_cognito_impl.md#registering
#
# START READING HERE: PoolTrigger.handle -> the method of the trigger source.
#
#   PreSignUp_SignUp             a person registers with an email and a password:
#                                the sign-up policy decides (signup_policy_util),
#                                BEFORE the account is made or an email is sent
#   PreSignUp_ExternalProvider   a person comes back from another identity provider
#                                (Google) for the first time: the identity is bound
#                                to the account of its email, which is made when
#                                there is none and the policy lets it register
#   PreSignUp_AdminCreateUser    an account admin (or this trigger) issues an
#                                account: nothing to decide
#   CustomMessage_SignUp,        the email that confirms an address: a link back to
#   CustomMessage_ResendCode     the page the person registered at, carrying the code
#   PostConfirmation_ConfirmSignUp   the address is confirmed: the account is given
#                                its roles and its rows of the user table
#
# ONE PERSON, ONE ACCOUNT. the user name of an account a person registers is
# its email, lower case. so whatever way a person comes in by, the account of
# an email is found by that name, and a second way is bound to it instead of
# making a second account:
#
#   registered by password, later "continue with Google" of the same address
#     -> PreSignUp_ExternalProvider finds the account: Google is bound to it,
#        and the person is signed in to the account it had
#   registered with Google, later registers by password with the same address
#     -> the pool refuses the user name as taken; the page says that the
#        address has an account and offers to sign in (with Google, or by a
#        password chosen through "forgot the password")
#
# an account made for a Google identity is a full account of the pool with a
# password nobody knows, so the same person can choose one later.
#
# a registration by password nobody confirmed proves nothing: whoever sent it
# chose its password and may not own the address. when Google then vouches for
# that address, the unconfirmed registration is dropped and the account made
# anew, so no password a stranger chose opens it.
#
# NAMED POLICIES. a page of an application (a way in of a product) registers a
# person under a sign-up policy of its own, by its name (clientMetadata.policy;
# signup_policy_util: policyByName):
#
#   PreSignUp_SignUp             decided by THAT policy
#   PreSignUp_ExternalProvider   the pool hands no word of the page over: an
#                                address is let in when the general policy or any
#                                named one lets it register this way
#   PostConfirmation             the roles of the GENERAL policy, to an account
#                                that registered under the general policy only:
#                                an account made for an application is given
#                                nothing of the management center, whatever lists
#                                its address is on. which policy a registration
#                                was made under is kept from PreSignUp to here
#                                (pending_put, pending_take: a row of the user
#                                table by the user name)
#   what a named policy gives    given when the account takes the policy, signed
#                                in (policy_take, a route of the account service)
#
# this module knows no boto3: it is handed the pool (the functions of
# user_pool.py, or a stand-in), the low level client of the user table, and
# what the deployment says. so its decisions are tested on a desk
# (../test.py signup).

from urllib.parse import quote

import re

from signup_policy_util import (
    REFUSAL_POLICY_UNKNOWN,
    WAY_GOOGLE,
    WAY_PASSWORD,
    policy_name_read,
    signup_decide,
    signup_policy_name_list,
    signup_policy_named_get,
    signup_policy_read,
    signup_refusal_text,
)
from user_identity_util import (
    AUTH_SYSTEM_COGNITO,
    AUTH_SYSTEM_GOOGLE,
    COUNTER_SIGN_UP,
    counter_add,
    counter_get,
    identity_link,
    user_ensure,
)

ORIGIN_SIGN_UP = "signup"


def counter_name_get(policy_name):
    """the count of a policy: the accounts that registered under the general
    one, the accounts that took a named one."""
    return f"{COUNTER_SIGN_UP}:{policy_name}" if policy_name else COUNTER_SIGN_UP


# which policy a registration by password was made under, kept until its address is confirmed:
# a row of the user table by the user name (no user id is one: PK_PENDING_PREFIX)
PK_PENDING_PREFIX = "signup#"
SK_PENDING = "pending"


def url_pattern_match(pattern, url):
    """an address against a pattern of the deployment: the pattern as it is
    written, a "*" standing for one run of characters that holds no "/"."""
    regex = "[^/]+".join(re.escape(part) for part in str(pattern).split("*"))
    return re.fullmatch(regex, str(url)) is not None

# UserStatus of a registration by password whose address nobody confirmed yet
STATUS_UNCONFIRMED = "UNCONFIRMED"

# the identity providers the pool may federate: the name cognito knows it by
# (the prefix of the user name it gives such an identity: Google_1234), the way
# of the sign-up policy it is, and the auth system its identity is kept under
# in the user table
PROVIDER_LIST = [
    {"name": "Google", "way": WAY_GOOGLE, "authSystemType": AUTH_SYSTEM_GOOGLE, "label": "Google"},
]

# why a sign-in through another identity provider is refused, beside the
# refusals of the sign-up policy
REFUSAL_EMAIL_NOT_VERIFIED = "emailNotVerified"
REFUSAL_ACCOUNT_DISABLED = "accountDisabled"
REFUSAL_USER_NAME = "userNameNotEmail"
REFUSAL_PROVIDER_UNKNOWN = "providerUnknown"
REFUSAL_IDENTITY_TAKEN = "identityTaken"
REFUSAL_TEXT_BY_REASON = {
    REFUSAL_EMAIL_NOT_VERIFIED: "the identity provider does not vouch for the address of this account",
    REFUSAL_ACCOUNT_DISABLED: "the account of this address is disabled",
    REFUSAL_USER_NAME: "the user name of an account a person registers is its email, in lower case",
    REFUSAL_PROVIDER_UNKNOWN: "this identity provider is not one the account service knows",
    REFUSAL_IDENTITY_TAKEN: "this identity is bound to another account already",
}

# what the link of a confirmation email carries, read by the page it leads to
# (@react-doc/package/aws-utils/doc/auth-contract.md#the-confirmation-link)
LINK_ACTION_CONFIRM = "cognito.confirm"

MESSAGE_SUBJECT = "Confirm your email"


class TriggerRefusal(Exception):
    """what the pool was about to do is refused. the pool answers the page
    "… failed with error {this text}", which starts with a word the page
    reads: signUpRefused:{reason}."""

    def __init__(self, reason, text=None):
        super().__init__(text or f"signUpRefused:{reason} {REFUSAL_TEXT_BY_REASON.get(reason, 'registering was refused')}")
        self.reason = reason


def provider_parse(user_name):
    """the user name cognito gives an identity of another provider,
    {provider}_{its id there} -> (the provider of PROVIDER_LIST, the id), or
    (None, '') for a name that is none."""
    name, _separator, provider_user_id = str(user_name or "").partition("_")
    provider = next((one for one in PROVIDER_LIST if one["name"].lower() == name.lower()), None)
    return (provider, provider_user_id) if provider and provider_user_id else (None, "")


def email_read(attribute_dict):
    return str((attribute_dict or {}).get("email") or "").strip().lower()


def link_build(return_url, client_id, user_name, code):
    """the address a confirmation email leads to: the page the person
    registered at, with what confirms the address. code is the placeholder
    cognito fills in ({####}), so it is not encoded."""
    separator = "&" if "?" in return_url else "?"
    return f"{return_url}{separator}auth={LINK_ACTION_CONFIRM}&client={quote(client_id, safe='')}&user={quote(user_name, safe='')}&code={code}"


def message_build(link, service_label):
    """the email of a confirmation link, as html. the link is the one thing
    in it: a person clicks it, the page confirms the address and offers to
    sign in."""
    return (
        '<div style="font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; font-size: 15px; line-height: 1.5; color: #1f2328;">'
        f"<p>Someone registered an account at {service_label} with this address.</p>"
        f'<p><a href="{link}" style="display: inline-block; padding: 8px 16px; border-radius: 6px; background: #1f6feb; color: #ffffff; text-decoration: none;">Confirm this email</a></p>'
        "<p>The link opens the page, confirms the address, and lets you sign in. It works for 24 hours.</p>"
        '<p style="color: #57606a;">If that was not you, do nothing: an account whose address is not confirmed cannot be used.</p>'
        f'<p style="color: #57606a; font-size: 12px; word-break: break-all;">{link}</p>'
        "</div>"
    )


class PoolTrigger:
    """pool: the user pool (the functions of user_pool.py: user_get,
    user_create_confirmed, user_delete, user_group_add, provider_link).
    dynamodb, table_user: the user table. policy_get(): the sign-up policy as
    it holds now (a section of the shared config, or the one of the service's
    own config). setting: {
      returnUrlList     where a confirmation link may lead: the first is used
                        when the page asked for none, or for one not listed
      returnUrlPatternList   more addresses a link may lead to, as patterns
                        ("*": one run without "/"): the ways in of the targets
                        of the deployment service, which are pages of the backend.
                        each a text, or { pattern, label }: label is what the
                        email calls the place, for a link the pattern covers
      wayAvailableList  the ways the deployment has (google only where the pool
                        federates it)
      serviceLabel      what the email calls the place a person registered at
    }"""

    def __init__(self, pool, dynamodb, table_user, policy_get, setting, log=None):
        self.pool = pool
        self.dynamodb = dynamodb
        self.table_user = table_user
        self.policy_get = policy_get
        self.setting = setting
        self.log = log or (lambda action, **detail: None)

    def handle(self, event):
        """one event of the pool -> the event, as cognito expects it back."""
        source = event.get("triggerSource") or ""
        run = {
            "PreSignUp_SignUp": self.sign_up_password,
            "PreSignUp_ExternalProvider": self.sign_up_external,
            "CustomMessage_SignUp": self.message_confirm,
            "CustomMessage_ResendCode": self.message_confirm,
            "PostConfirmation_ConfirmSignUp": self.confirmed,
        }.get(source)
        if run is not None:
            run(event)
        return event

    # ------------------------------------------------------------- deciding

    def policy(self):
        return signup_policy_read(self.policy_get())

    def reason_get(self, policy, policy_name, email, way):
        """why one policy (the general one, or a named one) refuses an address
        in a way, or None. way None: taking what the policy gives."""
        return signup_decide(
            policy, email, way,
            count_get=lambda: counter_get(self.dynamodb, self.table_user, counter_name_get(policy_name)),
            way_available_list=self.setting.get("wayAvailableList") or [],
        )

    def decide(self, email, way, policy_name=""):
        """the sign-up policy applied to one registration: raises when
        refused. policy_name: the named policy the page registers under."""
        policy = signup_policy_named_get(self.policy(), policy_name)
        reason = REFUSAL_POLICY_UNKNOWN if policy is None else self.reason_get(policy, policy_name, email, way)
        if reason is not None:
            self.log("sign-up refused", email=email, way=way, policy=policy_name, reason=reason)
            raise TriggerRefusal(reason, signup_refusal_text(reason))

    def decide_any(self, email, way):
        """a registration the pool hands no word of the page for (another
        identity provider): let in when the general policy or any named one
        lets the address register this way. refused with the reason of the
        general one."""
        general = self.policy()
        reason = self.reason_get(general, "", email, way)
        if reason is None:
            return
        for name in signup_policy_name_list(general):
            if self.reason_get(general["policyByName"][name], name, email, way) is None:
                return
        self.log("sign-up refused", email=email, way=way, reason=reason)
        raise TriggerRefusal(reason, signup_refusal_text(reason))

    def pending_key(self, username):
        return {"user_id": {"S": f"{PK_PENDING_PREFIX}{username}"}, "auth_id": {"S": SK_PENDING}}

    def pending_put(self, username, policy_name):
        """the policy a registration was made under, kept until the address
        is confirmed (the pool hands the trigger no word of the page then)."""
        self.dynamodb.put_item(TableName=self.table_user, Item=dict(self.pending_key(username), policy={"S": policy_name or "-"}))

    def pending_take(self, username):
        """the policy a registration was made under ('' the general one),
        taken off the table; None when nothing was kept (a registration from
        before this was kept: the general policy)."""
        item = self.dynamodb.get_item(TableName=self.table_user, Key=self.pending_key(username), ConsistentRead=True).get("Item")
        if item is None:
            return None
        self.dynamodb.delete_item(TableName=self.table_user, Key=self.pending_key(username))
        policy_name = item.get("policy", {}).get("S") or "-"
        return "" if policy_name == "-" else policy_name

    def policy_name_get(self, event):
        """the named policy a page registers a person under ('' for none)."""
        try:
            return policy_name_read((event["request"].get("clientMetadata") or {}).get("policy"))
        except ValueError:
            raise TriggerRefusal(REFUSAL_POLICY_UNKNOWN, signup_refusal_text(REFUSAL_POLICY_UNKNOWN))

    def sign_up_password(self, event):
        """a person registers with an email and a password. the user name is
        the email, lower case: that is how the account of an address is found
        again by every way in. then the policy."""
        email = email_read(event["request"].get("userAttributes"))
        if not email or event.get("userName") != email:
            raise TriggerRefusal(REFUSAL_USER_NAME)
        policy_name = self.policy_name_get(event)
        self.decide(email, WAY_PASSWORD, policy_name)
        self.pending_put(email, policy_name)
        # confirmed by the link of the email, never here
        event["response"]["autoConfirmUser"] = False
        event["response"]["autoVerifyEmail"] = False

    def sign_up_external(self, event):
        """a person comes back from another identity provider for the first
        time. the identity is bound to the account whose user name is its
        email: the one it has, or one made now when the policy lets the
        address register. the provider must vouch for the address."""
        provider, provider_user_id = provider_parse(event.get("userName"))
        if provider is None:
            raise TriggerRefusal(REFUSAL_PROVIDER_UNKNOWN)
        attribute_dict = event["request"].get("userAttributes") or {}
        email = email_read(attribute_dict)
        if not email or str(attribute_dict.get("email_verified")).lower() != "true":
            raise TriggerRefusal(REFUSAL_EMAIL_NOT_VERIFIED)
        user = self.pool.user_get(email)
        if user is not None and user["status"] == STATUS_UNCONFIRMED:
            # a registration by password nobody confirmed: its password was
            # chosen by whoever sent it. the provider vouches for the address
            # now, so that registration goes, and the account is made anew
            self.pool.user_delete(email)
            self.pending_take(email)
            self.log("sign-up unconfirmed dropped", email=email, provider=provider["name"])
            user = None
        if user is None:
            self.decide_any(email, provider["way"])
            user = self.pool.user_create_confirmed(email, email, str(attribute_dict.get("name") or ""))
            self.account_setup(user)
        elif not user["is_enabled"]:
            raise TriggerRefusal(REFUSAL_ACCOUNT_DISABLED)
        elif not user.get("is_email_verified"):
            raise TriggerRefusal(REFUSAL_EMAIL_NOT_VERIFIED, f"signUpRefused:{REFUSAL_EMAIL_NOT_VERIFIED} the address of the account is not confirmed: sign in with its password")
        profile, _is_created = user_ensure(
            self.dynamodb, self.table_user, AUTH_SYSTEM_COGNITO, user["sub"], username=user["username"], email=email, name=user.get("name") or "",
        )
        result = identity_link(
            self.dynamodb, self.table_user, profile["user_id"], provider["authSystemType"], provider_user_id,
            username=str(event.get("userName") or ""), email=email, via=AUTH_SYSTEM_COGNITO,
        )
        if result == "taken":
            raise TriggerRefusal(REFUSAL_IDENTITY_TAKEN)
        self.pool.provider_link(user["username"], provider["name"], provider_user_id)
        self.log("identity bound", user=profile["user_id"], provider=provider["name"], result=result)

    # ---------------------------------------------------------- the account

    def role_give(self, username, role_list):
        """roles given to an account (groups of the pool) -> the ones given.
        a role the pool has no group for is said, and the rest is given."""
        given_list = []
        for role in role_list:
            try:
                self.pool.user_group_add(username, role)
                given_list.append(role)
            except Exception as error:
                self.log("sign-up role not given", username=username, role=role, error=f"{type(error).__name__}: {error}")
        return given_list

    def account_setup(self, user, is_general=None):
        """what an account that registered is given: its rows of the user
        table, and the roles of the GENERAL policy when it registered under
        that one (an account made under a named policy is given nothing
        here: it takes that policy, signed in). is_general None: the page
        said no policy (another identity provider): the general policy gives
        its roles when it lets the address in. counted once."""
        general = self.policy()
        if is_general is None:
            # the address and the mode decide, not the cap: the account is made already
            is_general = signup_decide(general, user.get("email") or user["username"], None) is None
        if is_general:
            self.role_give(user["username"], general["roleList"])
        profile, is_created = user_ensure(
            self.dynamodb, self.table_user, AUTH_SYSTEM_COGNITO, user["sub"],
            username=user["username"], email=user.get("email") or "", name=user.get("name") or "", origin=ORIGIN_SIGN_UP,
        )
        if is_created and is_general:
            counter_add(self.dynamodb, self.table_user, COUNTER_SIGN_UP)
        self.log("sign-up account", user=profile["user_id"], username=user["username"], is_created=is_created, is_general=is_general)
        return profile

    def policy_take(self, username, email, policy_name, role_held_list):
        """an account signed in takes what a named policy gives: its roles,
        when the policy lets the address of the account in (the address, the
        mode and the cap decide; no way is asked). returns { policy, roleList,
        roleGivenList }; raises TriggerRefusal. counted once per account: when
        the first of its roles is given."""
        policy = signup_policy_named_get(self.policy(), policy_name) if policy_name else None
        if policy is None:
            raise TriggerRefusal(REFUSAL_POLICY_UNKNOWN, signup_refusal_text(REFUSAL_POLICY_UNKNOWN))
        role_missing_list = [role for role in policy["roleList"] if role not in role_held_list]
        if not role_missing_list:
            return {"policy": policy_name, "roleList": list(policy["roleList"]), "roleGivenList": []}
        reason = self.reason_get(policy, policy_name, email, None)
        if reason is not None:
            self.log("policy take refused", username=username, policy=policy_name, reason=reason)
            raise TriggerRefusal(reason, signup_refusal_text(reason))
        given_list = self.role_give(username, role_missing_list)
        if given_list and len(role_missing_list) == len(policy["roleList"]):
            counter_add(self.dynamodb, self.table_user, counter_name_get(policy_name))
        self.log("policy taken", username=username, policy=policy_name, given=given_list)
        return {"policy": policy_name, "roleList": list(policy["roleList"]), "roleGivenList": given_list}

    def confirmed(self, event):
        """the address of a registration by password is confirmed: the
        account gets its roles and its rows. nothing here refuses: the pool
        has confirmed the account already."""
        attribute_dict = event["request"].get("userAttributes") or {}
        try:
            # the policy the registration was made under: a named one gives nothing here
            policy_name = self.pending_take(event.get("userName") or "")
            self.account_setup({
                "username": event.get("userName") or "", "sub": attribute_dict.get("sub") or "",
                "email": email_read(attribute_dict), "name": attribute_dict.get("name") or "",
            }, is_general=not policy_name)
        except Exception as error:
            self.log("sign-up account not set up", username=event.get("userName"), error=f"{type(error).__name__}: {error}")

    # ------------------------------------------------------------ the email

    def return_place_get(self, url_asked):
        """where a confirmation link leads, and what the email calls that
        place -> (url, label): the address the page asked for when the
        deployment lists it or a pattern of it covers it, else the first one
        listed. a page never sends a person anywhere the deployment does not
        name."""
        url_list = list(self.setting.get("returnUrlList") or [])
        label = self.setting.get("serviceLabel") or ""
        if url_asked and url_asked in url_list:
            return url_asked, label
        for one in self.setting.get("returnUrlPatternList") or []:
            pattern = one.get("pattern") if isinstance(one, dict) else one
            if url_asked and pattern and url_pattern_match(pattern, url_asked):
                return url_asked, (one.get("label") if isinstance(one, dict) else "") or label
        return (url_list[0] if url_list else ""), label

    def return_url_get(self, url_asked):
        return self.return_place_get(url_asked)[0]

    def message_confirm(self, event):
        """the email that confirms an address: one link back to the page.
        without an address to lead to, the message of the pool is left as it
        is (the code, to be typed)."""
        return_url, label = self.return_place_get((event["request"].get("clientMetadata") or {}).get("returnUrl"))
        if not return_url:
            return
        link = link_build(return_url, (event.get("callerContext") or {}).get("clientId") or "", event.get("userName") or "", event["request"]["codeParameter"])
        event["response"]["emailSubject"] = MESSAGE_SUBJECT
        event["response"]["emailMessage"] = message_build(link, label or "this service")
