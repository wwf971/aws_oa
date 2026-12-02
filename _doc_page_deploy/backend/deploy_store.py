# what the deployment service stands on, on aws. deploy_service.py talks to
# each through a few calls only, so the same service runs on the stand-ins of
# ../deploy_store_local.py.
#
#   the table, the stores of objects   those of the vault service as they are
#                                      (/_doc_page_vault/backend/vault_store.py,
#                                      itself on the adapters of the doc storage
#                                      service): the ensure script zips those
#                                      files into the lambdas beside this one
#   LambdaPeer                         the door between subsystems: the api
#                                      function of the code service, of the
#                                      vault service, invoked with a peer event
#   HttpTransfer                       the bytes behind a signed url
#   KvsEdge                            what the targets answer: the entries of
#                                      the key value store the edge function
#                                      reads (../edge/edge-function.js)
#   AwsDomainHost                      who attaches a domain: route 53 (the
#                                      records), the certificate manager (one
#                                      certificate for the names), cloudfront
#                                      and api gateway (the names they answer to)
#
# design: @react-doc/backend_remote/aws/remote-deploy-aws.md.

import time
import urllib.request

from lambda_door_util import peer_invoke
from vault_store import VaultBucket as DeployBucket  # noqa: F401  re-exported for lambda_function.py
from vault_store import VaultDb as DeployDb  # noqa: F401

CHUNK_SIZE = 1024 * 1024
# a write of the key value store names the version of the store it changes
# (IfMatch): another write meanwhile is asked again
KVS_TRY_MAX = 6
KVS_UPDATE_MAX = 50
KVS_LIST_MAX = 50
# the hosted zone every alias of a cloudfront distribution points into
ZONE_ID_CLOUDFRONT = "Z2FDTNDATAQYW2"
CERTIFICATE_WAIT_SEC = 600
CERTIFICATE_POLL_SEC = 10
TLS_POLICY_CLOUDFRONT = "TLSv1.2_2021"


class LambdaPeer:
    """another service of the backend, asked at its door between subsystems:
    its api function invoked directly, as the account a request is for
    (/aws_utils/lambda_door_util.py). who may invoke the function is iam's to
    say: the two roles of this service, and nobody who only has a token."""

    def __init__(self, lambda_client, function_name):
        self.lambda_client = lambda_client
        self.function_name = function_name

    def call(self, user_id, method, path, args):
        return peer_invoke(self.lambda_client, self.function_name, user_id, method, path, args)


class HttpTransfer:
    """the bytes behind an address a service answered (a signed url of s3)."""

    def get(self, url):
        with urllib.request.urlopen(url) as response:
            return response.read()


class KvsEdge:
    """the entries of the edge in the key value store of its function.
    client: a boto3 client of cloudfront-keyvaluestore (its requests are
    signed with sigv4a: the lambdas carry awscrt for it). url_base: where the
    edge is reached (https://{domain of its distribution}). secret: what the
    tokens of the way in are signed with, bytes."""

    def __init__(self, client, store_arn, url_base, secret):
        self.client = client
        self.store_arn = store_arn
        self.url_base = url_base
        self.secret = secret

    def _etag(self):
        return self.client.describe_key_value_store(KvsARN=self.store_arn)["ETag"]

    def _write(self, call):
        """one write with the version of the store it changes: asked again
        when another write came between."""
        for attempt in range(KVS_TRY_MAX):
            try:
                return call(self._etag())
            except self.client.exceptions.ConflictException:
                time.sleep(0.2 * (attempt + 1))
        raise RuntimeError("the key value store of the edge kept changing: the entry was not written")

    def put(self, name, text):
        self._write(lambda etag: self.client.put_key(KvsARN=self.store_arn, Key=name, Value=text, IfMatch=etag))

    def delete(self, name):
        try:
            self._write(lambda etag: self.client.delete_key(KvsARN=self.store_arn, Key=name, IfMatch=etag))
        except self.client.exceptions.ResourceNotFoundException:
            pass  # no such entry

    def entry_dict(self):
        """every entry the store holds, by name."""
        entry_by_name = {}
        params = {"KvsARN": self.store_arn, "MaxResults": KVS_LIST_MAX}
        while True:
            page = self.client.list_keys(**params)
            for one in page.get("Items") or []:
                entry_by_name[one["Key"]] = one["Value"]
            if not page.get("NextToken"):
                return entry_by_name
            params["NextToken"] = page["NextToken"]

    def sync(self, entry_by_name):
        """the store holds exactly these entries: what differs is written,
        what is not among them removed, some at a time."""
        existing = self.entry_dict()
        put_list = [{"Key": name, "Value": text} for name, text in entry_by_name.items() if existing.get(name) != text]
        delete_list = [{"Key": name} for name in existing if name not in entry_by_name]
        change_list = [("Puts", one) for one in put_list] + [("Deletes", one) for one in delete_list]
        for index in range(0, len(change_list), KVS_UPDATE_MAX):
            part = change_list[index:index + KVS_UPDATE_MAX]
            self._write(lambda etag: self.client.update_keys(
                KvsARN=self.store_arn, IfMatch=etag,
                Puts=[one for kind, one in part if kind == "Puts"], Deletes=[one for kind, one in part if kind == "Deletes"],
            ))


class AwsDomainHost:
    """who attaches a domain on aws, and gives a name of it to an endpoint.

      a domain attached     one certificate for every attached domain and every
                            name below each (example.dev, *.example.dev),
                            validated by records of its hosted zone; the edge
                            distribution answers to those names; the zone
                            points example.dev and *.example.dev at it. from
                            then on a name of a target is one entry of the
                            edge, and nothing here.
      an address of an      the site of a portal: its distribution answers to
      endpoint              the name too (same certificate), and a record of
                            its own points there (it wins over the wildcard).
                            the api of a service: a custom domain of api
                            gateway mapped to the api, and its record.

    route53, acm (us-east-1: cloudfront takes certificates from there only),
    cloudfront, apigw (of the region of the apis): boto3 clients.
    edge_distribution_id: the distribution of the edge. tag_dict: what a
    certificate made here is tagged with."""

    def __init__(self, route53, acm, cloudfront, apigw, edge_distribution_id, tag_dict):
        self.route53 = route53
        self.acm = acm
        self.cloudfront = cloudfront
        self.apigw = apigw
        self.edge_distribution_id = edge_distribution_id
        self.tag_dict = dict(tag_dict)

    # ------------------------------------------------------------------ zones

    def zone_find(self, name):
        """the public hosted zone of exactly that name, or None."""
        page = self.route53.list_hosted_zones_by_name(DNSName=name, MaxItems="5")
        for zone in page.get("HostedZones") or []:
            if zone["Name"].rstrip(".") == name and not (zone.get("Config") or {}).get("PrivateZone"):
                return {"zoneRef": zone["Id"].split("/")[-1], "name": name}
        return None

    def record_change(self, zone_ref, change_list):
        if change_list:
            self.route53.change_resource_record_sets(HostedZoneId=zone_ref, ChangeBatch={"Changes": change_list})

    def alias_change_list(self, action, host, dns_name, zone_id_target):
        """one name pointed at an aws endpoint, for both address families."""
        return [{
            "Action": action,
            "ResourceRecordSet": {
                "Name": host, "Type": record_type,
                "AliasTarget": {"HostedZoneId": zone_id_target, "DNSName": dns_name, "EvaluateTargetHealth": False},
            },
        } for record_type in ("A", "AAAA")]

    def record_delete(self, zone_ref, host):
        """the alias records of one name, whatever they point at."""
        name = host.replace("*", "\\052") + "."
        page = self.route53.list_resource_record_sets(HostedZoneId=zone_ref, StartRecordName=host, MaxItems="10")
        change_list = [
            {"Action": "DELETE", "ResourceRecordSet": one} for one in page.get("ResourceRecordSets") or []
            if one["Name"] == name and one["Type"] in ("A", "AAAA") and one.get("AliasTarget")
        ]
        self.record_change(zone_ref, change_list)

    # ----------------------------------------------------------- certificates

    def certificate_name_list(self, name_list):
        return sorted({one for name in name_list for one in (name, f"*.{name}")})

    def certificate_find(self, san_list):
        """a certificate of this service that covers exactly these names and
        is issued or on its way."""
        for page in self.acm.get_paginator("list_certificates").paginate(CertificateStatuses=["ISSUED", "PENDING_VALIDATION"]):
            for summary in page.get("CertificateSummaryList") or []:
                if sorted(summary.get("SubjectAlternativeNameSummaries") or []) == san_list:
                    return summary["CertificateArn"]
        return None

    def certificate_ensure(self, name_list, log):
        """one certificate for every attached domain and every name below
        each, issued: asked for when there is none, its validation records
        written into the zones, then waited for."""
        san_list = self.certificate_name_list(name_list)
        cert_arn = self.certificate_find(san_list)
        if cert_arn is None:
            cert_arn = self.acm.request_certificate(
                DomainName=san_list[0], SubjectAlternativeNames=san_list[1:] or [san_list[0]], ValidationMethod="DNS",
                Tags=[{"Key": key, "Value": value} for key, value in self.tag_dict.items()],
            )["CertificateArn"]
            log(f"a certificate was asked for: {', '.join(san_list)}")
        time_end = time.time() + CERTIFICATE_WAIT_SEC
        record_done_set = set()
        while True:
            cert = self.acm.describe_certificate(CertificateArn=cert_arn)["Certificate"]
            if cert["Status"] == "ISSUED":
                return cert_arn
            if cert["Status"] not in ("PENDING_VALIDATION",):
                raise RuntimeError(f"the certificate was not issued ({cert['Status']})")
            for option in cert.get("DomainValidationOptions") or []:
                record = option.get("ResourceRecord")
                if record is None or record["Name"] in record_done_set:
                    continue
                domain = option["DomainName"].lstrip("*.")
                zone = next((self.zone_find(name) for name in sorted(name_list, key=len, reverse=True) if domain == name or domain.endswith(f".{name}")), None)
                if zone is None:
                    raise RuntimeError(f"no hosted zone holds {domain}: the certificate cannot be validated")
                self.record_change(zone["zoneRef"], [{"Action": "UPSERT", "ResourceRecordSet": {
                    "Name": record["Name"], "Type": record["Type"], "TTL": 300, "ResourceRecords": [{"Value": record["Value"]}],
                }}])
                record_done_set.add(record["Name"])
                log(f"the validation record of {option['DomainName']} is written")
            if time.time() > time_end:
                raise RuntimeError("the certificate is still being validated: attach the domain again in a few minutes, it goes on from here")
            time.sleep(CERTIFICATE_POLL_SEC)

    # ---------------------------------------------------------- distributions

    def distribution_alias_set(self, distribution_id, alias_change, cert_arn):
        """the names a distribution answers to, changed (alias_change(list)
        -> list), with the certificate for them; the certificate cloudfront
        has for every distribution when no name is left. returns the domain
        of the distribution."""
        fetched = self.cloudfront.get_distribution_config(Id=distribution_id)
        config = fetched["DistributionConfig"]
        alias_before = list((config.get("Aliases") or {}).get("Items") or [])
        alias_list = sorted(set(alias_change(alias_before)))
        domain = self.cloudfront.get_distribution(Id=distribution_id)["Distribution"]["DomainName"]
        cert_before = (config.get("ViewerCertificate") or {}).get("ACMCertificateArn") or ""
        if alias_list == sorted(alias_before) and (not alias_list or cert_before == cert_arn):
            return domain
        config["Aliases"] = {"Quantity": len(alias_list), "Items": alias_list} if alias_list else {"Quantity": 0}
        if alias_list:
            config["ViewerCertificate"] = {
                "ACMCertificateArn": cert_arn, "SSLSupportMethod": "sni-only", "MinimumProtocolVersion": TLS_POLICY_CLOUDFRONT,
                "Certificate": cert_arn, "CertificateSource": "acm",
            }
        else:
            config["ViewerCertificate"] = {"CloudFrontDefaultCertificate": True, "MinimumProtocolVersion": "TLSv1", "CertificateSource": "cloudfront"}
        self.cloudfront.update_distribution(Id=distribution_id, IfMatch=fetched["ETag"], DistributionConfig=config)
        return domain

    # ----------------------------------------------------------------- domains

    def domain_attach(self, name, zone_ref, name_list, log):
        """name_list: every domain attached, this one among them. returns the
        certificate that covers them."""
        cert_arn = self.certificate_ensure(name_list, log)
        alias_list = self.certificate_name_list(name_list)
        domain = self.distribution_alias_set(self.edge_distribution_id, lambda before: [one for one in before if one not in alias_list] + alias_list, cert_arn)
        log(f"the edge answers to {name} and every name below it (cloudfront deploys that in a few minutes)")
        self.record_change(zone_ref, self.alias_change_list("UPSERT", name, domain, ZONE_ID_CLOUDFRONT) + self.alias_change_list("UPSERT", f"*.{name}", domain, ZONE_ID_CLOUDFRONT))
        log(f"{name} and *.{name} point at the edge")
        return cert_arn

    def domain_detach(self, name, zone_ref, name_list, log):
        """name_list: the domains that stay attached. the certificate is left
        where it is: it covers more than is used, and another one is asked
        for when a domain is attached again."""
        gone_list = [name, f"*.{name}"]
        cert_arn = self.certificate_find(self.certificate_name_list(name_list + [name])) or ""
        self.distribution_alias_set(self.edge_distribution_id, lambda before: [one for one in before if one not in gone_list], cert_arn)
        for host in gone_list:
            self.record_delete(zone_ref, host)
        log(f"the edge no longer answers to {name}")

    # ------------------------------------------- addresses of the backend itself

    def endpoint_address_place(self, endpoint, host, zone_ref, cert_ref, log):
        ref = endpoint.get("ref") or {}
        if endpoint.get("kind") == "site":
            domain = self.distribution_alias_set(ref["distributionId"], lambda before: before + [host], cert_ref)
            self.record_change(zone_ref, self.alias_change_list("UPSERT", host, domain, ZONE_ID_CLOUDFRONT))
            log(f"{host} is answered by the distribution of {endpoint.get('label')} (cloudfront deploys that in a few minutes)")
            return
        if endpoint.get("kind") == "api":
            try:
                domain_name = self.apigw.get_domain_name(DomainName=host)
            except self.apigw.exceptions.NotFoundException:
                domain_name = self.apigw.create_domain_name(DomainName=host, DomainNameConfigurations=[{
                    "CertificateArn": cert_ref, "EndpointType": "REGIONAL", "SecurityPolicy": "TLS_1_2",
                }])
            mapping_list = self.apigw.get_api_mappings(DomainName=host).get("Items") or []
            if not any(one["ApiId"] == ref["apiId"] for one in mapping_list):
                self.apigw.create_api_mapping(DomainName=host, ApiId=ref["apiId"], Stage="$default")
            regional = domain_name["DomainNameConfigurations"][0]
            self.record_change(zone_ref, self.alias_change_list("UPSERT", host, regional["ApiGatewayDomainName"], regional["HostedZoneId"]))
            log(f"{host} is answered by the api of {endpoint.get('label')}")
            return
        raise RuntimeError(f"an endpoint of the kind {endpoint.get('kind')} takes no address")

    def endpoint_address_remove(self, endpoint, host, zone_ref, log):
        ref = endpoint.get("ref") or {}
        self.record_delete(zone_ref, host)
        if endpoint.get("kind") == "site":
            fetched = self.cloudfront.get_distribution_config(Id=ref["distributionId"])["DistributionConfig"]
            cert_arn = (fetched.get("ViewerCertificate") or {}).get("ACMCertificateArn") or ""
            self.distribution_alias_set(ref["distributionId"], lambda before: [one for one in before if one != host], cert_arn)
        elif endpoint.get("kind") == "api":
            try:
                for one in self.apigw.get_api_mappings(DomainName=host).get("Items") or []:
                    self.apigw.delete_api_mapping(DomainName=host, ApiMappingId=one["ApiMappingId"])
                self.apigw.delete_domain_name(DomainName=host)
            except self.apigw.exceptions.NotFoundException:
                pass
        log(f"{host} is no longer an address of {endpoint.get('label')}")
