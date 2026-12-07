"""Thin S3 (MinIO) helpers. Everything lives in ONE private bucket, $S3_BUCKET."""
import hashlib

import boto3
from botocore.exceptions import ClientError

from .config import settings

s3 = boto3.client("s3", endpoint_url=settings.s3_endpoint_url)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put_bytes(key, data, content_type="application/octet-stream"):
    s3.put_object(Bucket=settings.s3_bucket, Key=key, Body=data, ContentType=content_type)
    return sha256_hex(data)


def get_bytes(key):
    response = s3.get_object(Bucket=settings.s3_bucket, Key=key)
    return response["Body"].read()


def object_exists(key) -> bool:
    try:
        s3.head_object(Bucket=settings.s3_bucket, Key=key)
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise


def copy_object(source_key, destination_key):
    s3.copy_object(
        Bucket=settings.s3_bucket,
        Key=destination_key,
        CopySource={"Bucket": settings.s3_bucket, "Key": source_key},
    )


def delete_object(key):
    s3.delete_object(Bucket=settings.s3_bucket, Key=key)


def ensure_bucket(bucket=None, client=None) -> bool:
    """Create the bucket if missing and keep it private. Returns True if it was created.

    Safe to run on every start: an existing bucket (for example one made with
    `aws s3api create-bucket` in step A1) is left as is, apart from removing any
    bucket policy, so no anonymous access can be granted.
    """
    bucket = bucket or settings.s3_bucket
    client = client or s3
    created = False
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        try:
            client.create_bucket(Bucket=bucket)
            created = True
        except ClientError as race:
            if race.response.get("Error", {}).get("Code") not in {
                "BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                raise
    try:
        client.delete_bucket_policy(Bucket=bucket)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in {"NoSuchBucketPolicy", "NoSuchBucket"}:
            raise
    return created


def iter_object(key, chunk_bytes=None):
    """Yield an object's bytes in chunks (8 KB by default)."""
    response = s3.get_object(Bucket=settings.s3_bucket, Key=key)
    yield from response["Body"].iter_chunks(chunk_bytes or settings.chunk_bytes)


def is_missing(exc: Exception) -> bool:
    return isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in {
        "404", "NoSuchKey", "NotFound"}
