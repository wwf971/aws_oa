# the objects of the share service in s3: a thin layer that knows nothing of
# shares or accounts. share_service.py talks to the bucket through these few
# calls only, so the same service runs against an in-memory bucket in the
# local test (../test_memory.py has the same calls).
#
# what the keys are is in ../doc_page_asset_impl.md#the-bucket.

import json

DELETE_MAX = 1000

CODE_MISSING_LIST = ("404", "NoSuchKey", "NotFound")


class Bucket:
    """client: a boto3 s3 client that signs urls with signature version 4
    (a signed PUT then fixes the size and the type of the body)."""

    def __init__(self, client, bucket_name):
        self.client = client
        self.bucket_name = bucket_name

    def head(self, key):
        """the size of an object; None when there is none."""
        try:
            return self.client.head_object(Bucket=self.bucket_name, Key=key)["ContentLength"]
        except self.client.exceptions.ClientError as error:
            if error.response.get("Error", {}).get("Code") in CODE_MISSING_LIST:
                return None
            raise

    def size_by_key(self, prefix):
        """{ key: size } of every object under a prefix."""
        size_by_key = {}
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket_name, Prefix=prefix):
            for one in page.get("Contents", []):
                size_by_key[one["Key"]] = one["Size"]
        return size_by_key

    def key_list(self, prefix):
        return sorted(self.size_by_key(prefix))

    def json_get(self, key):
        """the json value an object holds; None when there is none."""
        try:
            body = self.client.get_object(Bucket=self.bucket_name, Key=key)["Body"]
        except self.client.exceptions.ClientError as error:
            if error.response.get("Error", {}).get("Code") in CODE_MISSING_LIST:
                return None
            raise
        try:
            return json.loads(body.read().decode("utf-8"))
        finally:
            body.close()

    def json_put(self, key, value):
        self.client.put_object(
            Bucket=self.bucket_name,
            Key=key,
            Body=json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
        )

    def copy(self, key_from, key_to):
        """a copy made by s3 itself, with the type and the cache-control of
        the object copied."""
        self.client.copy_object(
            Bucket=self.bucket_name,
            Key=key_to,
            CopySource={"Bucket": self.bucket_name, "Key": key_from},
            MetadataDirective="COPY",
        )

    def delete(self, key_list):
        key_list = list(dict.fromkeys(key_list))
        for index in range(0, len(key_list), DELETE_MAX):
            self.client.delete_objects(
                Bucket=self.bucket_name,
                Delete={"Objects": [{"Key": key} for key in key_list[index:index + DELETE_MAX]], "Quiet": True},
            )

    def delete_prefix(self, prefix):
        """every object under a prefix."""
        while True:
            page = self.client.list_objects_v2(Bucket=self.bucket_name, Prefix=prefix, MaxKeys=DELETE_MAX)
            key_list = [one["Key"] for one in page.get("Contents", [])]
            if not key_list:
                return
            self.delete(key_list)
            if not page.get("IsTruncated"):
                return

    def url_put(self, key, expire_sec, size, content_type):
        """a signed url to PUT one object to, valid for expire_sec, for a
        body of exactly that size and that type: s3 refuses another one."""
        return self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket_name, "Key": key, "ContentLength": size, "ContentType": content_type},
            ExpiresIn=expire_sec,
        )
