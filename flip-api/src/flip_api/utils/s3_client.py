# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

import hashlib
from collections import defaultdict
from enum import StrEnum
from typing import Any
from urllib.parse import quote

import boto3
from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import ClientError, EndpointConnectionError

from flip_api.config import get_settings
from flip_api.utils.logger import logger

# S3's ``content-length-range`` policy condition caps the **total HTTP body**
# size (file bytes + multipart framing: boundary strings, the key /
# Content-Type / policy / x-amz-signature form fields, and the file part's
# own Content-Disposition header — typically ~500B to a few KB). Without
# this buffer, a file at exactly the size cap would be rejected at the S3
# edge because the encoded request is unavoidably larger. 16 KB is well
# above any realistic multipart overhead and is 0.015% of the 100 MB
# default cap — negligible storage-cost slack in exchange for a clean
# "file bytes <= MAX_MODEL_FILE_BYTES" semantic the UI guard mirrors.
_MULTIPART_OVERHEAD_BUFFER_BYTES = 16 * 1024

# Upper bound on pre-signed URL lifetime, for both PUT (upload) and GET
# (download) URLs. A leaked URL is a capability against the bucket in
# either direction — writable for PUT, readable for GET — so the leak
# window must stay tight regardless of method. 1800s (30 min) is the
# security ceiling — callers may pass less. It was raised from 600s to
# accommodate larger model-file uploads (up to the MAX_MODEL_FILE_BYTES
# cap): an upload can't reliably finish inside a 10-minute window on a
# typical link, and an expired policy aborts the transfer at the S3 edge.
# Moving this value requires a security review.
MAX_PRESIGNED_URL_TTL_SECONDS = 1800


class PresignAudience(StrEnum):
    """Who will open a presigned URL, and therefore which endpoint host it is signed for.

    SigV4 covers the ``Host`` header, so a URL is only valid at the host it was signed for. On AWS
    every consumer reaches the one regional endpoint and the distinction is moot. In development the
    object store is a compose service: the browser and host-side scripts reach it on the published
    port (``S3_PUBLIC_ENDPOINT_URL``), the fl-api fetches bundles over the docker network
    (``AWS_ENDPOINT_URL_S3``) — two hosts, two signatures (FLIP#1291).
    """

    BROWSER = "browser"
    INTERNAL = "internal"


class S3PreconditionFailedError(Exception):
    """A conditional S3 operation failed because the object changed under the caller.

    Raised by ``copy_object_if_match`` when the source object's ETag no longer
    matches — i.e. the object was replaced between being scanned and being
    promoted. Callers treat this as "abort quietly and let the next reconcile
    pass handle the new object", distinct from a genuine copy failure.
    """


def parse_s3_path(s3_path: str) -> tuple[str, str]:
    """
    Parse an S3 path into bucket and key components.

    The key is everything after the bucket. It is not parsed as a URL: ``#`` and ``?`` are
    ordinary key characters, and a URL parser would end the key at the first one.

    Args:
        s3_path: Full S3 path (e.g., s3://bucket-name/key)

    Returns:
        Tuple containing bucket name and key, e.g. ("bucket-name", "key")
    """
    bucket, _, key = s3_path.removeprefix("s3://").partition("/")
    return bucket, key.lstrip("/")


def hash_s3_key(key: str) -> str:
    """SHA-256 prefix of an S3 key, suitable for log correlation without leaking the key itself."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def attachment_disposition(file_name: str) -> str:
    """``Content-Disposition`` that makes the browser save a presigned GET as ``file_name``.

    A presigned URL is cross-origin, so the browser ignores an ``<a download>`` attribute on it and
    renders inline anything it can; S3 sending this header is what forces the save.
    """
    return f"attachment; filename=\"{file_name}\"; filename*=UTF-8''{quote(file_name)}"


class S3Client:
    """S3 client wrapper for S3 operations."""

    def __init__(self) -> None:
        """Initialize S3 client with AWS credentials.

        The endpoint and credentials come from boto3's own env and chain in every environment —
        ``AWS_ENDPOINT_URL_S3`` plus the task role in production, the dev object store's endpoint and
        static keys in development — never an ``endpoint_url`` here, which is what lets the moto tests
        intercept a vanilla client.
        """
        settings = get_settings()
        self._region = settings.AWS_REGION
        self.client = boto3.client("s3", region_name=self._region)
        self._public_endpoint_url = settings.S3_PUBLIC_ENDPOINT_URL
        self._public_client: Any = None

    def _presigner(self, audience: PresignAudience) -> Any:
        """The client whose endpoint host a presigned URL for ``audience`` must be signed for.

        Without a public endpoint (production) every audience signs against ``self.client``. With
        one (development), browser-bound URLs come from a second client pointed at it, built once.
        """
        if audience is PresignAudience.INTERNAL or self._public_endpoint_url is None:
            return self.client
        if self._public_client is None:
            self._public_client = boto3.client("s3", region_name=self._region, endpoint_url=self._public_endpoint_url)
        return self._public_client

    def get_presigned_url(
        self,
        s3_path: str,
        *,
        audience: PresignAudience,
        expiration: int = MAX_PRESIGNED_URL_TTL_SECONDS,
        response_content_disposition: str | None = None,
    ) -> str:
        """
        Generate a pre-signed URL for downloading a file from S3.

        Args:
            s3_path: Full S3 path (e.g., s3://bucket-name/key)
            expiration: URL expiration time in seconds (default: the 1800s
                security ceiling, so default callers never trip the clamp
                warning below). Values
                above ``MAX_PRESIGNED_URL_TTL_SECONDS`` are silently clamped to
                the ceiling — a warning is logged so an over-limit caller
                leaves an audit trail. Silent clamping is deliberate: the
                ceiling is a hard security policy, never an error condition.
            response_content_disposition: If provided, overrides the
                ``Content-Disposition`` response header S3 sends back for
                this GET — lets the browser save the file under the right
                name even though the client never touches flip-api's own
                response headers for the transfer itself.
            audience: Who opens the URL — the browser or a host-side script, or
                the fl-api over the docker network. Decides which endpoint host
                the URL is signed for (``PresignAudience``). Required, no default:
                the two hosts differ in development, so every caller names its
                consumer at the call site rather than inheriting one.

        Returns:
            str: Pre-signed URL string

        Raises:
            Exception: If URL generation fails
        """
        bucket, key = parse_s3_path(s3_path)
        ttl = min(expiration, MAX_PRESIGNED_URL_TTL_SECONDS)
        if expiration > MAX_PRESIGNED_URL_TTL_SECONDS:
            logger.warning(
                f"Requested GET pre-signed URL TTL {expiration}s exceeds the "
                f"{MAX_PRESIGNED_URL_TTL_SECONDS}s security ceiling; clamped to {ttl}s."
            )

        params: dict[str, Any] = {"Bucket": bucket, "Key": key}
        if response_content_disposition is not None:
            params["ResponseContentDisposition"] = response_content_disposition

        url = self._presigner(audience).generate_presigned_url(
            "get_object",
            Params=params,
            ExpiresIn=ttl,
        )
        return url

    def get_put_presigned_post(
        self,
        s3_path: str,
        max_bytes: int,
        content_type: str | None = None,
        expiration: int = MAX_PRESIGNED_URL_TTL_SECONDS,
    ) -> dict[str, Any]:
        """
        Generate a pre-signed POST policy for uploading a file to S3 with
        explicit size and (optional) content-type constraints baked in.

        S3 enforces the policy at the edge: multipart/form-data POSTs whose
        body exceeds ``max_bytes`` or whose Content-Type form field doesn't
        match the policy are rejected before any bytes land in the bucket.
        The single-PUT URL produced by ``generate_presigned_url("put_object",
        ...)`` carries no such constraints, which is the whole point of
        using POST here instead.

        Args:
            s3_path (str): Full S3 path (e.g., ``s3://bucket-name/key``).
            max_bytes (int): Hard cap on the **file** size in bytes. The
                condition actually sent to S3 is
                ``max_bytes + _MULTIPART_OVERHEAD_BUFFER_BYTES`` because S3
                measures the whole encoded request body, not just the file
                part — see the module-level comment for why.
            content_type (str | None): If provided, the policy locks
                Content-Type to this exact value. If ``None``, any
                Content-Type is accepted but the size cap still applies.
            expiration (int): URL/policy expiration (seconds). Values above
                ``MAX_PRESIGNED_URL_TTL_SECONDS`` are silently clamped to
                the ceiling — a warning is logged so an over-limit caller
                leaves an audit trail. Silent clamping is deliberate: the
                ceiling is a hard security policy, never an error condition.

        Returns:
            dict[str, Any]: ``{"url": ..., "fields": {...}}`` — pass through
            to the client as multipart/form-data POST.

        Raises:
            Exception: If policy generation fails.
        """
        bucket, key = parse_s3_path(s3_path)
        ttl = min(expiration, MAX_PRESIGNED_URL_TTL_SECONDS)
        if expiration > MAX_PRESIGNED_URL_TTL_SECONDS:
            logger.warning(
                f"Requested PUT pre-signed POST TTL {expiration}s exceeds the "
                f"{MAX_PRESIGNED_URL_TTL_SECONDS}s security ceiling; clamped to {ttl}s."
            )
        try:
            request_body_cap = max_bytes + _MULTIPART_OVERHEAD_BUFFER_BYTES
            conditions: list[Any] = [["content-length-range", 0, request_body_cap]]
            fields: dict[str, str] = {}
            if content_type is not None:
                conditions.append({"Content-Type": content_type})
                fields["Content-Type"] = content_type

            # Always the browser (or a host-side script) posting the form, never a hub service.
            response = self._presigner(PresignAudience.BROWSER).generate_presigned_post(
                Bucket=bucket,
                Key=key,
                Fields=fields,
                Conditions=conditions,
                ExpiresIn=ttl,
            )
            # Never log the policy ``url`` itself: it carries
            # X-Amz-Signature / X-Amz-Credential, and writable capability
            # leaks chain into FL supply-chain attacks.
            logger.info(
                f"Generated pre-signed POST policy bucket={bucket} key_hash={hash_s3_key(key)} expires_in={ttl}"
            )
            return response
        except ClientError as e:
            # Log a structured line without the traceback. ``logger.exception``
            # would emit ``str(e)`` via the formatter, and a future boto error
            # shape that embeds a URL fragment in ``Error.Message`` would then
            # leak through ``exc_info``. Keep only the AWS error code, which
            # is an enum-like string (``AccessDenied``, ``NoSuchBucket``, …).
            error_code = e.response.get("Error", {}).get("Code", "Unknown")
            logger.error(
                f"Error generating pre-signed POST policy bucket={bucket} "
                f"key_hash={hash_s3_key(key)} error_code={error_code}"
            )
            raise Exception("Unable to create a pre-signed POST policy") from e

    def create_multipart_upload(self, s3_path: str) -> str:
        """
        Start a multipart upload, whose parts the caller hands out as presigned URLs.

        Args:
            s3_path (str): Full S3 path of the object to create (e.g., ``s3://bucket-name/key``).

        Returns:
            str: The upload id.

        Raises:
            ClientError: If S3 refuses the request.
        """
        bucket, key = parse_s3_path(s3_path)
        return self.client.create_multipart_upload(Bucket=bucket, Key=key)["UploadId"]

    def get_upload_part_presigned_url(
        self,
        s3_path: str,
        upload_id: str,
        part_number: int,
        content_length: int,
        *,
        audience: PresignAudience,
        expiration: int,
    ) -> str:
        """
        Generate a pre-signed URL for uploading one part of a multipart upload.

        The URL is a write capability on that part alone, so it must never be logged.

        Args:
            s3_path (str): Full S3 path of the object being uploaded.
            upload_id (str): The upload id from ``create_multipart_upload``.
            part_number (int): The part the URL uploads (1-based).
            content_length (int): The part's size in bytes. Signed, so the URL takes a body of that size only.
            audience (PresignAudience): Who opens the URL, see ``get_presigned_url``.
            expiration (int): URL lifetime in seconds, clamped to ``MAX_PRESIGNED_URL_TTL_SECONDS``.

        Returns:
            str: Pre-signed URL string.
        """
        bucket, key = parse_s3_path(s3_path)
        return self._presigner(audience).generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": bucket,
                "Key": key,
                "UploadId": upload_id,
                "PartNumber": part_number,
                "ContentLength": content_length,
            },
            ExpiresIn=min(expiration, MAX_PRESIGNED_URL_TTL_SECONDS),
        )

    def complete_multipart_upload(self, s3_path: str, upload_id: str, etags: list[str]) -> None:
        """
        Assemble the uploaded parts of a multipart upload into the object.

        Args:
            s3_path (str): Full S3 path of the object being uploaded.
            upload_id (str): The upload id from ``create_multipart_upload``.
            etags (list[str]): The ETag S3 returned for each part, in part order.

        Raises:
            ClientError: If S3 refuses the request, e.g. an unknown upload id or a part that does not match.
        """
        bucket, key = parse_s3_path(s3_path)
        parts = [{"ETag": etag, "PartNumber": number} for number, etag in enumerate(etags, start=1)]
        self.client.complete_multipart_upload(
            Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
        )

    def abort_multipart_upload(self, s3_path: str, upload_id: str) -> None:
        """
        Abort a multipart upload, discarding the parts uploaded so far.

        Args:
            s3_path (str): Full S3 path of the object being uploaded.
            upload_id (str): The upload id from ``create_multipart_upload``.

        Raises:
            ClientError: If S3 refuses the request, e.g. an upload already completed or aborted.
        """
        bucket, key = parse_s3_path(s3_path)
        self.client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)

    def abort_multipart_uploads(self, s3_prefix: str) -> int:
        """
        Abort every multipart upload in progress under a prefix.

        Args:
            s3_prefix (str): Full S3 path of the prefix (e.g., ``s3://bucket-name/model/``).

        Returns:
            int: How many uploads were aborted.

        Raises:
            ClientError: If S3 refuses a request.
        """
        bucket, prefix = parse_s3_path(s3_prefix)
        uploads = [
            upload
            for page in self.client.get_paginator("list_multipart_uploads").paginate(Bucket=bucket, Prefix=prefix)
            for upload in page.get("Uploads", [])
        ]
        for upload in uploads:
            self.client.abort_multipart_upload(Bucket=bucket, Key=upload["Key"], UploadId=upload["UploadId"])
        return len(uploads)

    def delete_object(self, s3_path: str) -> None:
        """
        Delete an object from S3 bucket.

        Args:
            s3_path: Full S3 path (e.g., s3://bucket-name/key)

        Raises:
            Exception: If deletion fails
        """
        try:
            bucket, key = parse_s3_path(s3_path)
            self.client.delete_object(Bucket=bucket, Key=key)
            logger.info(f"Deleted object {key} from bucket {bucket}")
        except ClientError as e:
            logger.error(f"Error deleting object {key} from bucket {bucket}: {e}")
            raise Exception(f"Unable to delete object {key} from bucket {bucket}")

    def delete_object_if_match(self, s3_path: str, etag: str) -> None:
        """
        Delete an object only if it still carries the given ETag.

        Used by the malware-scan quarantine step so a file re-uploaded between
        the scan and the delete is never destroyed on the strength of the
        *previous* object's verdict. S3 evaluates the precondition atomically,
        closing the gap a read-then-delete would leave open.

        Args:
            s3_path (str): Full S3 path of the object to delete.
            etag (str): ETag the object must still have.

        Raises:
            S3PreconditionFailedError: If the object's ETag no longer matches.
            Exception: If deletion fails for any other reason.
        """
        bucket, key = parse_s3_path(s3_path)
        try:
            self.client.delete_object(Bucket=bucket, Key=key, IfMatch=etag)
            logger.info(f"Deleted object {key} from bucket {bucket} (ETag-pinned)")
        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "Unknown")
            if error_code in ("PreconditionFailed", "412"):
                logger.warning(f"ETag precondition failed deleting {s3_path}: object changed since it was scanned")
                raise S3PreconditionFailedError(f"Object changed: {s3_path}") from e
            logger.error(f"Error deleting object {key} from bucket {bucket}: {error_code}")
            raise Exception(f"Unable to delete object {key} from bucket {bucket}") from e

    def delete_objects(self, s3_paths: list[str]) -> dict[str, Any]:
        """
        Delete multiple objects from one or more S3 buckets in batches of at most 1,000 keys.

        Args:
            s3_paths: List of full S3 paths (e.g., s3://bucket-name/key)

        Returns:
            dict[str, Any]: Dictionary containing deletion results per bucket.

        Raises:
            Exception: If batch deletion fails for any bucket
        """
        try:
            # Group objects by bucket
            bucket_objects = defaultdict(list)
            for s3_path in s3_paths:
                bucket, key = parse_s3_path(s3_path)
                if not bucket:
                    logger.error(f"Invalid S3 path: {s3_path}")
                    continue
                bucket_objects[bucket].append({"Key": key})

            all_responses = {}
            for bucket, objects in bucket_objects.items():
                try:
                    for start in range(0, len(objects), 1000):
                        response = self.client.delete_objects(
                            Bucket=bucket,
                            Delete={
                                "Objects": objects[start : start + 1000],
                                "Quiet": False,
                            },
                        )
                        deleted = [obj["Key"] for obj in response.get("Deleted", [])]
                        errors = [
                            f"{err['Key']} - {err['Code']}: {err['Message']}" for err in response.get("Errors", [])
                        ]

                        if errors:
                            logger.warning(f"Partial success deleting objects from bucket {bucket}. Errors: {errors}")
                        else:
                            logger.info(f"Successfully deleted {len(deleted)} objects from bucket {bucket}")

                        if bucket not in all_responses:
                            all_responses[bucket] = response
                        else:
                            for field in ("Deleted", "Errors"):
                                all_responses[bucket].setdefault(field, []).extend(response.get(field, []))

                except ClientError as e:
                    logger.error(f"Error batch deleting objects from bucket {bucket}: {e}")
                    raise Exception(f"Unable to delete objects from bucket {bucket}: {str(e)}")

            return all_responses

        except Exception:
            logger.exception("Failed to delete S3 objects.")
            raise

    def get_object(self, s3_path: str) -> dict[str, Any]:
        """
        Get object from S3 bucket.

        Args:
            s3_path: Full S3 path (e.g., s3://bucket-name/key)

        Returns:
            dict[str, Any]: Response containing object data.

        Raises:
            EndpointConnectionError: If connection to the S3 endpoint fails.
        """
        bucket, key = parse_s3_path(s3_path)
        try:
            response = self.client.get_object(Bucket=bucket, Key=key)
            return response
        except ClientError as e:
            logger.error(f"Error getting object {key} from bucket {bucket}: {e}")
            raise EndpointConnectionError(
                endpoint_url=f"https://{bucket}.s3.your-region.amazonaws.com/{key}",
                error=e,
            )

    def head_object(self, s3_path: str) -> dict[str, Any]:
        """
        Get object metadata from S3.

        Args:
            s3_path: Full S3 path (e.g., s3://bucket-name/key)

        Returns:
            dict[str, Any]: Metadata of the object.

        Raises:
            Exception: If getting object metadata fails.
        """
        bucket, key = parse_s3_path(s3_path)
        try:
            response = self.client.head_object(Bucket=bucket, Key=key)
            return response
        except ClientError as e:
            logger.error(f"Error getting object metadata for {key} from bucket {bucket}: {e}")
            raise Exception(f"Unable to get object metadata for {key} from bucket {bucket}")

    def object_exists(self, s3_path: str) -> bool:
        """
        Check if an object exists in S3.

        Args:
            s3_path: Full S3 path (e.g., s3://bucket-name/key)

        Returns:
            bool: True if the object exists, False otherwise.

        Raises:
            ClientError: If ``head_object`` fails with any error other than HTTP 404 (e.g.,
                permissions issues).
        """
        bucket, key = parse_s3_path(s3_path)
        try:
            self.client.head_object(Bucket=bucket, Key=key)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "404":
                return False
            logger.error(f"Error checking if object {key} exists in bucket {bucket}: {e}")
            raise

    def upload_file(self, local_path: str, s3_path: str) -> None:
        """
        Upload a local file to S3.

        Used by the FL app bundler to copy repository-owned base application
        templates (read from the local ``FL_APP_BASE_DIR`` tree) into the
        destination bundle bucket, replacing the former S3-to-S3 copy from the
        base bucket (FLIP#724).

        Args:
            local_path (str): Absolute path of the local file to upload.
            s3_path (str): Full destination S3 path (e.g., ``s3://bucket-name/key``).

        Raises:
            Exception: If the upload fails.
        """
        try:
            bucket, key = parse_s3_path(s3_path)
            # boto3's managed upload wraps S3-side failures (AccessDenied, NoSuchBucket, …) in
            # S3UploadFailedError — a boto3.exceptions type, not a botocore ClientError — so it must
            # be caught explicitly alongside ClientError; OSError covers a local-file read failure.
            self.client.upload_file(local_path, bucket, key)
            logger.info(f"Successfully uploaded {local_path} to {s3_path}")
        except (S3UploadFailedError, ClientError, OSError) as e:
            logger.error(f"Error uploading {local_path} to {s3_path}: {e}")
            raise Exception(f"Unable to upload file {local_path} to {s3_path}: {e}") from e

    def copy_object(self, source_s3_path: str, dest_s3_path: str) -> None:
        """
        Copy object from source to destination bucket.

        Args:
            source_s3_path: Full S3 path of the source object (e.g., s3://source-bucket/key)
            dest_s3_path: Full S3 path of the destination object (e.g., s3://dest-bucket/key)

        Raises:
            Exception: If copying the object fails.
        """
        try:
            source_bucket, source_key = parse_s3_path(source_s3_path)
            dest_bucket, dest_key = parse_s3_path(dest_s3_path)

            copy_source = {"Bucket": source_bucket, "Key": source_key}
            self.client.copy_object(CopySource=copy_source, Bucket=dest_bucket, Key=dest_key)
            logger.info(f"Successfully copied {source_s3_path} to {dest_s3_path}")
        except ClientError as e:
            logger.error(f"Error copying {source_s3_path} to {dest_s3_path}: {e}")
            raise Exception(f"Unable to copy object: {e}")

    def copy_object_if_match(self, source_s3_path: str, dest_s3_path: str, etag: str) -> None:
        """
        Copy an object only if the source still carries the given ETag.

        Used by the malware-scan promote step so a file re-uploaded mid-scan
        can never be promoted on the strength of the *previous* object's scan
        verdict: the copy is pinned to the exact bytes that were scanned.
        Uses boto3's managed ``copy`` (not ``copy_object``) so objects above
        the single-request 5 GB CopyObject limit still transfer.

        Args:
            source_s3_path (str): Full S3 path of the source object.
            dest_s3_path (str): Full S3 path of the destination object.
            etag (str): ETag the source object must still have.

        Raises:
            S3PreconditionFailedError: If the source object's ETag no longer
                matches (it was replaced since the caller captured ``etag``).
            Exception: If copying fails for any other reason.
        """
        source_bucket, source_key = parse_s3_path(source_s3_path)
        dest_bucket, dest_key = parse_s3_path(dest_s3_path)
        copy_source = {"Bucket": source_bucket, "Key": source_key}
        try:
            self.client.copy(
                copy_source,
                dest_bucket,
                dest_key,
                ExtraArgs={"CopySourceIfMatch": etag},
            )
            logger.info(f"Successfully copied {source_s3_path} to {dest_s3_path} (ETag-pinned)")
        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "Unknown")
            if error_code in ("PreconditionFailed", "412"):
                logger.warning(
                    f"ETag precondition failed copying {source_s3_path} to {dest_s3_path}: "
                    "source object changed since it was scanned"
                )
                raise S3PreconditionFailedError(f"Source object changed: {source_s3_path}") from e
            logger.error(f"Error copying {source_s3_path} to {dest_s3_path}: {e}")
            raise Exception(f"Unable to copy object: {e}") from e

    def download_file(self, s3_path: str, local_path: str) -> None:
        """
        Download an S3 object to a local file via boto3's managed transfer.

        Streams to disk (never buffers the whole object in memory) — used by
        the malware-scan step to fetch pickle-bearing uploads into a temp
        directory for structural scanning.

        Args:
            s3_path (str): Full S3 path of the object (e.g., ``s3://bucket-name/key``).
            local_path (str): Absolute local destination path.

        Raises:
            Exception: If the download fails.
        """
        try:
            bucket, key = parse_s3_path(s3_path)
            self.client.download_file(bucket, key, local_path)
            logger.info(f"Successfully downloaded {s3_path} to local disk")
        except (ClientError, OSError) as e:
            logger.error(f"Error downloading {s3_path}: {e}")
            raise Exception(f"Unable to download file {s3_path}: {e}") from e

    def list_objects(self, s3_path: str, delimiter: str = "") -> list[str]:
        """
        List object keys across every page under a given S3 path and return full S3 paths.

        Args:
            s3_path: Full S3 path (e.g., s3://bucket-name/prefix/)
            delimiter: Character used to group keys (optional)

        Returns:
            List of full S3 paths (e.g., s3://bucket/key)

        Raises:
            Exception: If listing objects fails, or if the S3 path is invalid.
            RuntimeError: If a truncated response has no valid, advancing continuation token.
        """
        try:
            bucket, prefix = parse_s3_path(s3_path)
            if not bucket:
                raise ValueError(f"Invalid S3 path: {s3_path}")

            params = {
                "Bucket": bucket,
                "Prefix": prefix,
            }
            if delimiter:
                params["Delimiter"] = delimiter

            full_s3_paths: list[str] = []
            seen_tokens: set[str] = set()
            while True:
                response = self.client.list_objects_v2(**params)
                contents = response.get("Contents", [])
                full_s3_paths.extend(f"s3://{bucket}/{obj['Key']}" for obj in contents if not obj["Key"].endswith("/"))

                if not response.get("IsTruncated", False):
                    return full_s3_paths
                token = response.get("NextContinuationToken")
                if not isinstance(token, str) or not token or token in seen_tokens:
                    raise RuntimeError("Incomplete S3 listing: missing, invalid or repeated continuation token")
                seen_tokens.add(token)
                params["ContinuationToken"] = token

        except ClientError as e:
            error_message = f"Error listing objects under '{s3_path}': {e}"
            logger.error(error_message, exc_info=True)
            raise Exception(error_message)
        except ValueError as ve:
            logger.error(str(ve))
            raise Exception(str(ve))
