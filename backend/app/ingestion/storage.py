import asyncio
import os
from functools import cached_property

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILES_PER_REQUEST = 8
MAX_REQUEST_BYTES = MAX_FILE_BYTES * MAX_FILES_PER_REQUEST + 64 * 1024


class StorageUnavailable(Exception):
    pass


class S3Storage:
    @cached_property
    def bucket(self):
        return os.environ["ILFA_IMPORT_BUCKET"]

    @cached_property
    def client(self):
        return boto3.client(
            "s3",
            endpoint_url=os.environ.get("ILFA_S3_ENDPOINT_URL"),
            config=Config(
                connect_timeout=3,
                read_timeout=5,
                retries={"total_max_attempts": 1},
                s3={"addressing_style": "path"},
            ),
        )

    async def _call(self, operation):
        try:
            return await asyncio.to_thread(operation)
        except (BotoCoreError, ClientError, OSError, KeyError) as error:
            raise StorageUnavailable from error

    async def put(self, key: str, content: bytes):
        await self._call(
            lambda: self.client.put_object(
                Bucket=self.bucket, Key=key, Body=content, ContentType="application/octet-stream"
            )
        )

    async def get(self, key: str) -> bytes:
        def read():
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            with response["Body"] as body:
                return body.read(MAX_FILE_BYTES + 1)

        return await self._call(read)

    async def delete(self, key: str):
        await self._call(lambda: self.client.delete_object(Bucket=self.bucket, Key=key))
