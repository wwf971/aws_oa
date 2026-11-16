# the objects of the storage service in s3: a thin layer that knows nothing
# of spaces, partitions or items. storage_service.py talks to the bucket
# through these few calls only, so the same service runs against an in-memory
# bucket in the local test (../test_memory.py has the same calls).
#
# what the keys are is in ../doc_storage_impl.md#the-bucket.

CHUNK_SIZE = 1024 * 1024
DELETE_MAX = 1000


class Bucket:
    """client: a boto3 s3 client that signs urls with signature version 4
    (a signed PUT fixes the size and the type of the body, which the older
    signature can not)."""

    def __init__(self, client, bucket_name):
        self.client = client
        self.bucket_name = bucket_name

    def head(self, key):
        """the size of an object; None when there is none."""
        try:
            return self.client.head_object(Bucket=self.bucket_name, Key=key)["ContentLength"]
        except self.client.exceptions.ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def chunk_iter(self, key):
        """the bytes of an object, a chunk at a time."""
        body = self.client.get_object(Bucket=self.bucket_name, Key=key)["Body"]
        try:
            for chunk in body.iter_chunks(CHUNK_SIZE):
                yield chunk
        finally:
            body.close()

    def get(self, key):
        """the bytes of a small object, whole; None when there is none. a
        large one is read with chunk_iter, or handed out as a signed url."""
        try:
            body = self.client.get_object(Bucket=self.bucket_name, Key=key)["Body"]
        except self.client.exceptions.ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        try:
            return body.read()
        finally:
            body.close()

    def put(self, key, data, content_type):
        self.client.put_object(Bucket=self.bucket_name, Key=key, Body=data, ContentType=content_type)

    def copy(self, key_from, key_to):
        """a copy made by s3 itself: the bytes do not pass through the lambda."""
        self.client.copy_object(
            Bucket=self.bucket_name,
            Key=key_to,
            CopySource={"Bucket": self.bucket_name, "Key": key_from},
        )

    def delete(self, key_list):
        key_list = list(dict.fromkeys(key_list))
        for index in range(0, len(key_list), DELETE_MAX):
            self.client.delete_objects(
                Bucket=self.bucket_name,
                Delete={"Objects": [{"Key": key} for key in key_list[index:index + DELETE_MAX]], "Quiet": True},
            )

    def delete_prefix(self, prefix, is_time_left=None):
        """every object under a prefix. is_time_left(): asked between pages;
        False stops. returns True when nothing is left."""
        while True:
            page = self.client.list_objects_v2(Bucket=self.bucket_name, Prefix=prefix, MaxKeys=DELETE_MAX)
            key_list = [one["Key"] for one in page.get("Contents", [])]
            if not key_list:
                return True
            self.delete(key_list)
            if not page.get("IsTruncated"):
                return True
            if is_time_left is not None and not is_time_left():
                return False

    def url_get(self, key, expire_sec, content_type=None):
        """a signed url to GET one object from, valid for expire_sec. the
        answer of s3 says content_type when given."""
        params = {"Bucket": self.bucket_name, "Key": key}
        if content_type:
            params["ResponseContentType"] = content_type
        return self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=expire_sec)

    def url_put(self, key, expire_sec, size, content_type):
        """a signed url to PUT one object to, valid for expire_sec, for a
        body of exactly that size and that type: s3 refuses another one."""
        return self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket_name, "Key": key, "ContentLength": size, "ContentType": content_type},
            ExpiresIn=expire_sec,
        )
