# where the code service keeps things on aws: its rows in dynamodb, its
# objects in s3. code_service.py talks to both through a few calls only, so
# the same service runs on the stand-ins of ../code_store_local.py.
#
# the table is the adapter of the doc storage service as it is
# (/_doc_page_storage/backend/storage_db.py: one table, PK pk + SK sk, a write
# with its conditions as one transaction); the ensure script zips that file
# and storage_s3.py into the lambdas beside this one. the bucket adds what a
# service of zips needs: an object moved to and from a file of the work
# folder (a zip never passes through memory whole), and a url a browser
# downloads an object from under a file name.
#
# what the rows and the keys are: @react-doc/backend_remote/aws/remote-code-aws.md.

from storage_db import Db  # noqa: F401  the table of the service, used as it is
from storage_s3 import Bucket


class CodeBucket(Bucket):
    """client: a boto3 s3 client signing urls with signature version 4."""

    def file_put(self, key, path, content_type):
        """a file of this machine written as an object (in parts, when large)."""
        self.client.upload_file(path, self.bucket_name, key, ExtraArgs={"ContentType": content_type})

    def file_get(self, key, path):
        """an object written into a file of this machine."""
        self.client.download_file(self.bucket_name, key, path)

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
