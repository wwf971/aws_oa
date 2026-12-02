# the objects of the storage service in s3: a thin layer that knows nothing
# of spaces, partitions or items. storage_service.py talks to the bucket
# through these few calls only, so the same service runs against an in-memory
# bucket in the local test (../test_memory.py has the same calls).
#
# what the keys are is in ../doc_page_storage_impl.md#the-bucket.

CHUNK_SIZE = 1024 * 1024
DELETE_MAX = 1000
# the tag an object sent in parts carries until a write names it: a rule of the
# bucket removes the objects still tagged after a while (nobody named them)
UPLOAD_TAG_KEY = "react-doc-storage"
UPLOAD_TAG_VALUE = "upload"
PART_LIST_PAGE_MAX = 1000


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

    # ------------------------------------------------------------ uploads in parts
    #
    # an s3 multipart upload straight to the key the version will name
    # (../doc_page_storage_impl.md#uploads-in-parts): every part signed for its
    # size and its SHA-1, which s3 checks; the object, once complete, carries
    # the tag UPLOAD_TAG_* until a write names it.

    def parted_create(self, key, content_type):
        """a multipart upload of one object -> the upload id of s3."""
        return self.client.create_multipart_upload(
            Bucket=self.bucket_name, Key=key, ContentType=content_type, ChecksumAlgorithm="SHA1",
            Tagging=f"{UPLOAD_TAG_KEY}={UPLOAD_TAG_VALUE}",
        )["UploadId"]

    def parted_url_part(self, key, upload_id_s3, part_number, size, sha1_base64, expire_sec):
        """a signed url to PUT one part to: a body of exactly that size, sent
        with the header x-amz-checksum-sha1 of that value (s3 refuses another)."""
        return self.client.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": self.bucket_name, "Key": key, "UploadId": upload_id_s3, "PartNumber": part_number,
                "ContentLength": size, "ChecksumSHA1": sha1_base64,
            },
            ExpiresIn=expire_sec,
        )

    def parted_part_list(self, key, upload_id_s3):
        """the parts s3 holds of an upload: [{ partNumber, size, etag, sha1 }];
        None when s3 has no such upload (completed, aborted, expired)."""
        part_list = []
        marker = 0
        while True:
            try:
                page = self.client.list_parts(
                    Bucket=self.bucket_name, Key=key, UploadId=upload_id_s3, MaxParts=PART_LIST_PAGE_MAX, PartNumberMarker=marker,
                )
            except self.client.exceptions.ClientError as error:
                if error.response.get("Error", {}).get("Code") in ("NoSuchUpload", "404"):
                    return None
                raise
            for one in page.get("Parts", []):
                part_list.append({
                    "partNumber": one["PartNumber"], "size": one["Size"], "etag": one["ETag"], "sha1": one.get("ChecksumSHA1", ""),
                })
            if not page.get("IsTruncated"):
                return part_list
            marker = page["NextPartNumberMarker"]

    def parted_complete(self, key, upload_id_s3, part_list):
        """the parts made one object (part_list: what parted_part_list answered)."""
        self.client.complete_multipart_upload(
            Bucket=self.bucket_name, Key=key, UploadId=upload_id_s3,
            MultipartUpload={"Parts": [
                {"PartNumber": one["partNumber"], "ETag": one["etag"], "ChecksumSHA1": one["sha1"]} for one in part_list
            ]},
        )

    def parted_abort(self, key, upload_id_s3):
        """the parts sent so far removed; nothing when s3 has no such upload."""
        try:
            self.client.abort_multipart_upload(Bucket=self.bucket_name, Key=key, UploadId=upload_id_s3)
        except self.client.exceptions.ClientError as error:
            if error.response.get("Error", {}).get("Code") not in ("NoSuchUpload", "404"):
                raise

    def tag_clear(self, key):
        """the tags of an object removed (an object sent in parts, named now)."""
        self.client.delete_object_tagging(Bucket=self.bucket_name, Key=key)
