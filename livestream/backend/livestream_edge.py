# the entries of the edge (../livestream_impl.md#the-edge): which engine a
# channel has on air, kept in the key value store the function of the edge
# reads (../edge/edge-function.js).
#
#   e/{serviceId}   { "d": the public name of the machine, "p": its signalling port }
#
#   EdgeTable(client, store_arn)     put(service_id, entry) / delete(service_id) / get(service_id)
#                                    / entry_dict(): over the key value store of cloudfront
#   EdgeTableLocal()                 the same, a mapping in memory (test.py, local_serve.py)
#   edge_client_make(client_make)    the boto3 client of cloudfront-keyvaluestore, able to sign
#
# the way of the deployment service is kept (its KvsEdge,
# /_doc_page_deploy/backend/deploy_store.py: every write names the version of
# the store it changes, and is asked again when another write came between;
# here also for the second way the store says so: version_stale_is).
# that class is not used as it is: its module brings the stores of the vault
# service with it, which this provider has no use for.
#
# SIGNING. the key value store takes requests signed with sigv4a only (one
# signature for every region), which botocore leaves to the package awscrt:
#   in the provider function   awscrt is in the zip (engine_architect.py: LAMBDA_REQUIREMENT_LIST)
#   in a script of this machine   awscrt has no build for every python a desk runs (python 3.8 on
#                              an arm mac has none), so edge_client_make() gives botocore a signer
#                              written here on the package cryptography (SigV4aAuthPlain) when
#                              awscrt is missing. the same client, the same calls.

import hashlib
import hmac
import json
import time

ENTRY_PREFIX = "e/"
SERVICE_NAME = "cloudfront-keyvaluestore"
# a write names the version of the store it changes (IfMatch): another write meanwhile is asked again
TRY_MAX = 6
LIST_MAX = 50


def entry_name(service_id):
    return f"{ENTRY_PREFIX}{service_id}"


def version_stale_is(error):
    """whether a write was refused because the version it named is no longer
    the one of the store (another write came between). the store says so in
    two ways: a ConflictException, and (seen with two scripts writing at once)
    a ValidationException "Pre-Condition failed during update of Key-Value-Store"."""
    code = error.response["Error"]["Code"]
    return code == "ConflictException" or (code == "ValidationException" and "Pre-Condition" in error.response["Error"].get("Message", ""))


class EdgeTable:
    """the entries of the edge in the key value store of its function.
    client: a boto3 client of cloudfront-keyvaluestore (edge_client_make)."""

    def __init__(self, client, store_arn):
        self.client = client
        self.store_arn = store_arn

    def _etag(self):
        return self.client.describe_key_value_store(KvsARN=self.store_arn)["ETag"]

    def _write(self, call):
        """one write with the version of the store it changes: asked again,
        with the version as it is then, when another write came between."""
        for attempt in range(TRY_MAX):
            try:
                return call(self._etag())
            except self.client.exceptions.ClientError as error:
                if not version_stale_is(error):
                    raise
                time.sleep(0.2 * (attempt + 1))
        raise RuntimeError("the key value store of the edge kept changing: the entry was not written")

    def put(self, service_id, entry):
        """the channel is on air at this engine: { "d": public name, "p": signalling port }."""
        text = json.dumps(entry, separators=(",", ":"), sort_keys=True)
        self._write(lambda etag: self.client.put_key(KvsARN=self.store_arn, Key=entry_name(service_id), Value=text, IfMatch=etag))

    def delete(self, service_id):
        """the channel is off air. no entry is fine."""
        try:
            self._write(lambda etag: self.client.delete_key(KvsARN=self.store_arn, Key=entry_name(service_id), IfMatch=etag))
        except self.client.exceptions.ResourceNotFoundException:
            pass

    def get(self, service_id):
        """the entry of a channel, or None."""
        try:
            return json.loads(self.client.get_key(KvsARN=self.store_arn, Key=entry_name(service_id))["Value"])
        except self.client.exceptions.ResourceNotFoundException:
            return None

    def entry_dict(self):
        """every entry the store holds, by service id (a check script: what is on air)."""
        entry_by_id = {}
        params = {"KvsARN": self.store_arn, "MaxResults": LIST_MAX}
        while True:
            page = self.client.list_keys(**params)
            for one in page.get("Items") or []:
                if one["Key"].startswith(ENTRY_PREFIX):
                    entry_by_id[one["Key"][len(ENTRY_PREFIX):]] = json.loads(one["Value"])
            if not page.get("NextToken"):
                return entry_by_id
            params["NextToken"] = page["NextToken"]


class EdgeTableLocal:
    """the entries of the edge with no edge behind: a mapping in memory."""

    def __init__(self):
        self.entry_by_id = {}

    def put(self, service_id, entry):
        self.entry_by_id[service_id] = dict(entry)

    def delete(self, service_id):
        self.entry_by_id.pop(service_id, None)

    def get(self, service_id):
        entry = self.entry_by_id.get(service_id)
        return dict(entry) if entry is not None else None

    def entry_dict(self):
        return {service_id: dict(entry) for service_id, entry in self.entry_by_id.items()}


def edge_client_make(client_make=None):
    """the boto3 client of cloudfront-keyvaluestore, able to sign what the
    store takes. no argument: made with plain boto3 (the provider function).
    client_make(service, region): made with that (a script: the credentials of
    the config)."""
    sigv4a_ensure()
    if client_make is None:
        import boto3

        return boto3.client(SERVICE_NAME)
    return client_make(SERVICE_NAME, None)


# ------------------------------------------------------------------- signing


def sigv4a_ensure():
    """botocore can sign with sigv4a: with awscrt when it is there, else with
    the signer below, given to botocore under the name it looks sigv4a up by."""
    import botocore.auth

    if "v4a" in botocore.auth.AUTH_TYPE_MAPS:
        return
    try:
        import cryptography  # noqa: F401
    except ImportError:
        raise RuntimeError(
            "the key value store of cloudfront takes sigv4a only: this python has neither the package awscrt nor cryptography "
            "(a provider function carries awscrt: engine_architect.LAMBDA_REQUIREMENT_LIST)"
        )
    botocore.auth.AUTH_TYPE_MAPS["v4a"] = sigv4a_auth_class_build()


ALGORITHM = "AWS4-ECDSA-P256-SHA256"
# the order of the curve P-256
CURVE_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
KEY_BIT_COUNT = 256


def sigv4a_private_number_derive(access_key_id, secret_access_key):
    """the private number of the P-256 key sigv4a signs with, derived from an
    access key (a key derivation in counter mode over HMAC-SHA256, as aws
    specifies it): the first candidate below the order of the curve, plus one."""
    key = ("AWS4A" + secret_access_key).encode("utf-8")
    for counter in range(1, 255):
        fixed = (
            (1).to_bytes(4, "big") + ALGORITHM.encode("ascii") + b"\x00" + access_key_id.encode("utf-8")
            + bytes([counter]) + KEY_BIT_COUNT.to_bytes(4, "big")
        )
        candidate = int.from_bytes(hmac.new(key, fixed, hashlib.sha256).digest(), "big")
        if candidate <= CURVE_ORDER - 2:
            return candidate + 1
    raise RuntimeError("no signing key could be derived from the access key")


def sigv4a_auth_class_build():
    """the signer botocore is given for sigv4a where awscrt is missing: the
    request made canonical as for sigv4 (botocore's own code), then signed
    with ECDSA P-256 instead of an HMAC chain, for every region at once."""
    from botocore.auth import SigV4Auth
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    class SigV4aAuthPlain(SigV4Auth):
        def _modify_request_before_signing(self, request):
            super()._modify_request_before_signing(request)
            if "X-Amz-Region-Set" in request.headers:
                del request.headers["X-Amz-Region-Set"]
            # the regions the signature holds in: what the endpoint says ("*": all)
            request.headers["X-Amz-Region-Set"] = self._region_name

        def credential_scope(self, request):
            return f"{request.context['timestamp'][0:8]}/{self._service_name}/aws4_request"

        def scope(self, request):
            return f"{self.credentials.access_key}/{self.credential_scope(request)}"

        def string_to_sign(self, request, canonical_request):
            return "\n".join([
                ALGORITHM, request.context["timestamp"], self.credential_scope(request),
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ])

        def signature(self, string_to_sign, request):
            number = sigv4a_private_number_derive(self.credentials.access_key, self.credentials.secret_key)
            key = ec.derive_private_key(number, ec.SECP256R1())
            return key.sign(string_to_sign.encode("utf-8"), ec.ECDSA(hashes.SHA256())).hex()

        def _inject_signature_to_request(self, request, signature):
            header_text = self.signed_headers(self.headers_to_sign(request))
            request.headers["Authorization"] = f"{ALGORITHM} Credential={self.scope(request)}, SignedHeaders={header_text}, Signature={signature}"

    return SigV4aAuthPlain

