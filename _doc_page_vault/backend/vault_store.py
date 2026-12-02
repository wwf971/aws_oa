# where the vault service keeps things on aws: its rows in dynamodb, its
# objects in s3. vault_service.py talks to them through a few calls only, so
# the same service runs on the stand-ins of ../vault_store_local.py.
#
# the table and the bucket are the adapters of the doc storage service as they
# are (/_doc_page_storage/backend/storage_db.py, storage_s3.py: one table, PK pk
# + SK sk, a write with its conditions as one transaction); the ensure script
# zips those files into the lambdas beside this one. added here: what the
# vault needs beyond them.
#
# two buckets (@react-doc/backend_remote/aws/remote-vault-aws.md#the-buckets):
#   the data bucket       what the vault keeps: the bytes of files, snapshots.
#                         written by the service only
#   the transfer bucket   what a page sends before the service takes it in.
#                         written by a browser through a signed url; everything
#                         in it is removed by a lifecycle rule after a day

from storage_db import Db
from storage_s3 import Bucket

LIST_MAX = 1000


class VaultDb(Db):
    def key_scan(self):
        """the keys of every row of the table, (pk, sk): for the maintenance
        door, which lists the accounts that hold something."""
        params = {"TableName": self.table_name, "ProjectionExpression": "pk, sk"}
        while True:
            page = self.client.scan(**params)
            for row in page.get("Items", []):
                yield row["pk"], row["sk"]
            if not page.get("LastEvaluatedKey"):
                return
            params["ExclusiveStartKey"] = page["LastEvaluatedKey"]


class VaultBucket(Bucket):
    """client: a boto3 s3 client signing urls with signature version 4."""

    def file_put(self, key, path, content_type):
        """a file of this machine written as an object (in parts, when large)."""
        self.client.upload_file(path, self.bucket_name, key, ExtraArgs={"ContentType": content_type})

    def file_get(self, key, path):
        """an object written into a file of this machine."""
        self.client.download_file(self.bucket_name, key, path)

    def take(self, bucket_from, key_from, key_to, content_type):
        """an object of another bucket copied into this one by s3 itself: the
        bytes do not pass through the lambda."""
        self.client.copy(
            {"Bucket": bucket_from.bucket_name, "Key": key_from}, self.bucket_name, key_to,
            ExtraArgs={"ContentType": content_type, "MetadataDirective": "REPLACE"},
        )

    def key_size_list(self, prefix):
        """[(key, size)] of every object under a prefix."""
        result = []
        params = {"Bucket": self.bucket_name, "Prefix": prefix, "MaxKeys": LIST_MAX}
        while True:
            page = self.client.list_objects_v2(**params)
            result.extend((one["Key"], one["Size"]) for one in page.get("Contents", []))
            if not page.get("IsTruncated"):
                return result
            params["ContinuationToken"] = page["NextContinuationToken"]

    def url_download(self, key, expire_sec, file_name):
        """a signed url a browser downloads the object from, saved as file_name."""
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket_name,
                "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{file_name}"',
            },
            ExpiresIn=expire_sec,
        )
