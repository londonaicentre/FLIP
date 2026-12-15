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

"""Unit tests for ``flip_api.utils.s3_client``.

Pins two contracts on both ``S3Client.get_put_presigned_post`` (upload) and
``S3Client.get_presigned_url`` (download):

* the policy/URL the method returns must never appear in a log line; and
* the TTL it requests from boto3 must satisfy the 1800 s ceiling that
  ``MAX_PRESIGNED_URL_TTL_SECONDS`` encodes — shared by both directions
  since a leaked URL is a capability against the bucket either way.

Together with the tests in
``tests/unit/file_services/test_presigned_url_for_upload.py``,
``tests/unit/file_services/test_download_file.py``, and
``tests/unit/file_services/test_retrieve_federated_results.py``, this
module forms the policy retest required by the FLIP-PT review brief:
no log line may contain ``X-Amz-Signature=``, ``X-Amz-Credential=``,
or any ``s3.amazonaws.com/...?...`` URL.
"""

import logging
from unittest.mock import MagicMock, call, patch

import pytest
from botocore.exceptions import ClientError

from flip_api.config import Settings
from flip_api.utils.s3_client import (
    _MULTIPART_OVERHEAD_BUFFER_BYTES,
    MAX_PRESIGNED_URL_TTL_SECONDS,
    PresignAudience,
    S3Client,
    parse_s3_path,
)
from tests.unit._log_policy import _FAKE_SIGNED_URL, _assert_logs_have_no_presigned_url


@pytest.mark.parametrize(
    ("s3_path", "expected"),
    [
        ("s3://bucket/prefix/model-id/weights.pt", ("bucket", "prefix/model-id/weights.pt")),
        ("s3://bucket", ("bucket", "")),
        ("s3://bucket//doubled.pt", ("bucket", "doubled.pt")),
        # `#` and `?` are ordinary key characters: the key is the whole path, never cut at one.
        ("s3://bucket/model-id/weights.pt#x.txt", ("bucket", "model-id/weights.pt#x.txt")),
        ("s3://bucket/model-id/weights.pt?x.txt", ("bucket", "model-id/weights.pt?x.txt")),
    ],
)
def test_parse_s3_path_returns_the_bucket_and_the_whole_key(s3_path, expected):
    assert parse_s3_path(s3_path) == expected


@pytest.fixture
def s3_client_with_mock_boto():
    """Build an ``S3Client`` whose underlying boto3 client is a MagicMock.

    The wrapper class touches ``boto3.client(...)`` in ``__init__``, so we
    intercept the constructor first, then expose the wrapper plus the
    underlying mock for assertions.
    """
    with patch("flip_api.utils.s3_client.boto3.client") as mock_boto:
        boto_instance = MagicMock()
        mock_boto.return_value = boto_instance
        with patch(
            "flip_api.utils.s3_client.get_settings",
            return_value=_settings(),
        ):
            yield S3Client(), boto_instance


def _settings(**overrides):
    """Settings double: production shape (no public endpoint) unless overridden."""
    values = {"AWS_REGION": "us-east-1", "S3_PUBLIC_ENDPOINT_URL": None}
    values.update(overrides)
    return MagicMock(**values)


def test_list_objects_follows_all_pages_and_preserves_request_options(s3_client_with_mock_boto):
    s3, boto = s3_client_with_mock_boto
    boto.list_objects_v2.side_effect = [
        {
            "Contents": [{"Key": "model/"}, {"Key": "model/first.py"}],
            "IsTruncated": True,
            "NextContinuationToken": "page-2",
        },
        {"IsTruncated": True, "NextContinuationToken": "page-3"},
        {"Contents": [{"Key": "model/last.py"}], "IsTruncated": False},
    ]

    assert s3.list_objects("s3://bucket/model/", delimiter="/") == [
        "s3://bucket/model/first.py",
        "s3://bucket/model/last.py",
    ]
    assert boto.list_objects_v2.call_args_list == [
        call(Bucket="bucket", Prefix="model/", Delimiter="/"),
        call(Bucket="bucket", Prefix="model/", Delimiter="/", ContinuationToken="page-2"),
        call(Bucket="bucket", Prefix="model/", Delimiter="/", ContinuationToken="page-3"),
    ]


@pytest.mark.parametrize("token", [None, "", 123])
def test_list_objects_rejects_invalid_continuation_token(s3_client_with_mock_boto, token):
    s3, boto = s3_client_with_mock_boto
    boto.list_objects_v2.return_value = {"IsTruncated": True, "NextContinuationToken": token}

    with pytest.raises(RuntimeError, match="Incomplete S3 listing"):
        s3.list_objects("s3://bucket/model/")

    boto.list_objects_v2.assert_called_once()


def test_list_objects_rejects_repeated_continuation_token(s3_client_with_mock_boto):
    s3, boto = s3_client_with_mock_boto
    boto.list_objects_v2.side_effect = [
        {"IsTruncated": True, "NextContinuationToken": token} for token in ("page-2", "page-3", "page-2")
    ]

    with pytest.raises(RuntimeError, match="Incomplete S3 listing"):
        s3.list_objects("s3://bucket/model/")

    assert boto.list_objects_v2.call_count == 3


def test_list_objects_does_not_return_partial_listing_on_later_page_error(s3_client_with_mock_boto):
    s3, boto = s3_client_with_mock_boto
    boto.list_objects_v2.side_effect = [
        {"Contents": [{"Key": "model/first.py"}], "IsTruncated": True, "NextContinuationToken": "page-2"},
        ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "ListObjectsV2"),
    ]

    with pytest.raises(Exception, match="Error listing objects"):
        s3.list_objects("s3://bucket/model/")


@pytest.mark.parametrize("count", [0, 1, 1000, 1001, 2001])
def test_delete_objects_batches_at_s3_limit(s3_client_with_mock_boto, count):
    s3, boto = s3_client_with_mock_boto
    paths = [f"s3://bucket/model/file{i}.py" for i in range(count)]
    metadata = {"RequestId": "request-id"}
    boto.delete_objects.side_effect = lambda **kwargs: {
        "Deleted": list(kwargs["Delete"]["Objects"]),
        "ResponseMetadata": metadata,
    }

    result = s3.delete_objects(paths)

    assert boto.delete_objects.call_count == (count + 999) // 1000
    batches = [request.kwargs["Delete"]["Objects"] for request in boto.delete_objects.call_args_list]
    assert all(0 < len(batch) <= 1000 for batch in batches)
    if count:
        expected = [{"Key": f"model/file{i}.py"} for i in range(count)]
        assert result["bucket"]["Deleted"] == expected
        assert result["bucket"]["ResponseMetadata"] == metadata
        if count <= 1000:
            assert result["bucket"] == {"Deleted": expected, "ResponseMetadata": metadata}
    else:
        assert result == {}


def test_delete_objects_keeps_errors_from_earlier_batches(s3_client_with_mock_boto, caplog):
    s3, boto = s3_client_with_mock_boto
    paths = [f"s3://bucket/model/file{i}.py" for i in range(1001)] + ["s3://other-bucket/file.py"]
    failure = {"Key": "model/file0.py", "Code": "AccessDenied", "Message": "denied"}
    boto.delete_objects.side_effect = [
        {"Deleted": [{"Key": f"model/file{i}.py"} for i in range(1, 1000)], "Errors": [failure]},
        {"Deleted": [{"Key": "model/file1000.py"}]},
        {"Deleted": [{"Key": "file.py"}]},
    ]

    result = s3.delete_objects(paths)

    assert result["bucket"]["Errors"] == [failure]
    assert len(result["bucket"]["Deleted"]) == 1000
    assert result["other-bucket"] == {"Deleted": [{"Key": "file.py"}]}
    assert "Partial success deleting objects" in caplog.text


def test_client_is_a_vanilla_boto3_client(s3_client_with_mock_boto):
    """Endpoint and credentials come from boto3's own env and chain — never an endpoint_url or key here."""
    with patch("flip_api.utils.s3_client.boto3.client") as mock_boto:
        with patch("flip_api.utils.s3_client.get_settings", return_value=_settings()):
            S3Client()
    mock_boto.assert_called_once_with("s3", region_name="us-east-1")


def test_browser_presigns_use_the_public_endpoint_and_internal_ones_do_not():
    """SigV4 signs the host: a URL the browser or the host opens must be signed for the published port,
    one the fl-api fetches over the docker network for the service name (#1291)."""
    internal, public = MagicMock(name="internal"), MagicMock(name="public")
    with patch("flip_api.utils.s3_client.boto3.client", side_effect=[internal, public]) as mock_boto:
        with patch(
            "flip_api.utils.s3_client.get_settings",
            return_value=_settings(S3_PUBLIC_ENDPOINT_URL="http://localhost:9000"),
        ):
            client = S3Client()
            client.get_presigned_url("s3://bucket/key", audience=PresignAudience.INTERNAL)
            internal.generate_presigned_url.assert_called_once()
            public.generate_presigned_url.assert_not_called()

            client.get_presigned_url("s3://bucket/key", audience=PresignAudience.BROWSER)
            client.get_put_presigned_post("s3://bucket/key", max_bytes=10)
    assert mock_boto.call_args_list[1].kwargs == {"region_name": "us-east-1", "endpoint_url": "http://localhost:9000"}
    public.generate_presigned_url.assert_called_once()
    public.generate_presigned_post.assert_called_once()
    internal.generate_presigned_post.assert_not_called()


def test_presign_audiences_share_one_client_without_a_public_endpoint(s3_client_with_mock_boto):
    """Production: no public endpoint, so both audiences sign against the one client — no second boto3 client."""
    client, boto_instance = s3_client_with_mock_boto
    with patch("flip_api.utils.s3_client.boto3.client") as mock_boto:
        client.get_presigned_url("s3://bucket/key", audience=PresignAudience.BROWSER)
        client.get_presigned_url("s3://bucket/key", audience=PresignAudience.INTERNAL)
        client.get_put_presigned_post("s3://bucket/key", max_bytes=10)
    mock_boto.assert_not_called()
    assert boto_instance.generate_presigned_url.call_count == 2
    boto_instance.generate_presigned_post.assert_called_once()


def test_get_put_presigned_post_passes_size_cap_into_conditions(s3_client_with_mock_boto):
    """The size cap must reach S3 as an explicit ``content-length-range``
    condition. Without this condition the policy is functionally identical
    to the unconstrained ``put_object`` URL we replaced.

    The cap sent to S3 is ``max_bytes + _MULTIPART_OVERHEAD_BUFFER_BYTES``
    because S3 measures the whole encoded request body, not just the file
    part.
    """
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {
        "url": "https://example.s3.amazonaws.com/",
        "fields": {"key": "uploads/123/weights.bin"},
    }

    s3.get_put_presigned_post(
        "s3://example/uploads/123/weights.bin",
        max_bytes=2048,
        content_type="application/octet-stream",
        expiration=600,
    )

    kwargs = boto_instance.generate_presigned_post.call_args.kwargs
    assert kwargs["Bucket"] == "example"
    assert kwargs["Key"] == "uploads/123/weights.bin"
    assert kwargs["ExpiresIn"] == 600
    expected_cap = 2048 + _MULTIPART_OVERHEAD_BUFFER_BYTES
    assert ["content-length-range", 0, expected_cap] in kwargs["Conditions"]
    assert {"Content-Type": "application/octet-stream"} in kwargs["Conditions"]
    assert kwargs["Fields"]["Content-Type"] == "application/octet-stream"


def test_get_put_presigned_post_without_content_type_keeps_size_cap(s3_client_with_mock_boto):
    """A null Content-Type means "any type allowed", but the size cap must
    still be set. The policy without a size cap is the original DoS vector.
    """
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {
        "url": "https://example.s3.amazonaws.com/",
        "fields": {},
    }

    s3.get_put_presigned_post(
        "s3://example/uploads/123/weights.bin",
        max_bytes=4096,
        content_type=None,
    )

    kwargs = boto_instance.generate_presigned_post.call_args.kwargs
    expected_cap = 4096 + _MULTIPART_OVERHEAD_BUFFER_BYTES
    assert ["content-length-range", 0, expected_cap] in kwargs["Conditions"]
    # No Content-Type lock when the caller didn't supply one.
    assert all(not (isinstance(c, dict) and "Content-Type" in c) for c in kwargs["Conditions"])
    assert "Content-Type" not in kwargs["Fields"]


def test_get_put_presigned_post_wraps_boto_clienterror(s3_client_with_mock_boto):
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "nope"}},
        "GeneratePresignedPost",
    )

    with pytest.raises(Exception, match="Unable to create a pre-signed POST policy"):
        s3.get_put_presigned_post(
            "s3://example/uploads/123/weights.bin",
            max_bytes=1024,
        )


def test_get_put_presigned_post_does_not_log_url(caplog, s3_client_with_mock_boto):
    """The success-path log line must not contain the policy URL."""
    caplog.set_level(logging.DEBUG, logger="uvicorn")
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {
        "url": _FAKE_SIGNED_URL,
        "fields": {"key": "uploads/123/weights.bin"},
    }

    s3.get_put_presigned_post(
        "s3://example/uploads/123/weights.bin",
        max_bytes=1024,
    )

    _assert_logs_have_no_presigned_url(caplog.records)


def test_get_put_presigned_post_caps_ttl_at_security_ceiling(s3_client_with_mock_boto):
    """A caller passing a permissive TTL must still get the security ceiling."""
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {"url": "https://example/", "fields": {}}

    s3.get_put_presigned_post(
        "s3://test-bucket/key",
        max_bytes=1024,
        expiration=3600,
    )

    kwargs = boto_instance.generate_presigned_post.call_args.kwargs
    assert kwargs["ExpiresIn"] == MAX_PRESIGNED_URL_TTL_SECONDS


def test_get_put_presigned_post_default_ttl_is_at_most_ceiling(s3_client_with_mock_boto):
    """Default TTL must satisfy the 'TTL <= ceiling' policy requirement."""
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {"url": "https://example/", "fields": {}}

    s3.get_put_presigned_post("s3://test-bucket/key", max_bytes=1024)

    kwargs = boto_instance.generate_presigned_post.call_args.kwargs
    assert kwargs["ExpiresIn"] <= MAX_PRESIGNED_URL_TTL_SECONDS


def test_get_put_presigned_post_logs_warning_when_clamped(caplog, s3_client_with_mock_boto):
    """Over-ceiling callers must leave a warning trail so the silent clamp is auditable."""
    caplog.set_level(logging.WARNING, logger="uvicorn")
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {"url": "https://example/", "fields": {}}

    s3.get_put_presigned_post("s3://test-bucket/key", max_bytes=1024, expiration=3600)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("3600" in r.getMessage() and "1800" in r.getMessage() for r in warnings), (
        f"Expected a clamp warning citing both 3600s and 1800s; got: {[r.getMessage() for r in warnings]}"
    )


def test_get_put_presigned_post_does_not_warn_at_or_below_ceiling(caplog, s3_client_with_mock_boto):
    """A within-policy caller must not trip the warning."""
    caplog.set_level(logging.WARNING, logger="uvicorn")
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {"url": "https://example/", "fields": {}}

    s3.get_put_presigned_post("s3://test-bucket/key", max_bytes=1024, expiration=300)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert not warnings, f"Did not expect a warning for in-policy TTL: {[r.getMessage() for r in warnings]}"


def test_get_put_presigned_post_at_ceiling_passes_through(s3_client_with_mock_boto):
    """Boundary case: an ``expiration`` exactly at the ceiling must round-trip unchanged."""
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_post.return_value = {"url": "https://example/", "fields": {}}

    s3.get_put_presigned_post("s3://test-bucket/key", max_bytes=1024, expiration=MAX_PRESIGNED_URL_TTL_SECONDS)

    kwargs = boto_instance.generate_presigned_post.call_args.kwargs
    assert kwargs["ExpiresIn"] == MAX_PRESIGNED_URL_TTL_SECONDS


def test_max_presigned_url_ttl_is_1800s():
    """Pin the ceiling value itself — moving it requires a security review.

    Shared by both ``get_put_presigned_post`` (upload) and ``get_presigned_url``
    (download): a leaked URL is a capability against the bucket either way.
    """
    assert MAX_PRESIGNED_URL_TTL_SECONDS == 1800


def test_settings_default_ttl_equals_ceiling():
    """Pin PRE_SIGNED_URL_EXPIRATION_SECONDS' default to the ceiling: a higher
    default would be clamped anyway and make every default-configured
    deployment log the clamp warning on each presigned upload/download.
    """
    assert Settings.model_fields["PRE_SIGNED_URL_EXPIRATION_SECONDS"].default == MAX_PRESIGNED_URL_TTL_SECONDS


def test_get_put_presigned_post_does_not_log_url_on_client_error(caplog, s3_client_with_mock_boto):
    """If boto raises ``ClientError``, the error log line must not contain the URL.

    ``ClientError`` from ``generate_presigned_post`` does not carry the URL today,
    but pin the contract so a future boto3 change cannot regress the redaction.
    """
    caplog.set_level(logging.DEBUG, logger="uvicorn")
    s3, boto_instance = s3_client_with_mock_boto
    # Simulate the worst case: an exception whose __str__ contains the URL.
    boto_instance.generate_presigned_post.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": _FAKE_SIGNED_URL}}, "generate_presigned_post"
    )

    with pytest.raises(Exception, match="Unable to create a pre-signed POST policy"):
        s3.get_put_presigned_post("s3://test-bucket/key", max_bytes=1024)

    # The wrapped exception we re-raise has a static message, but the helper
    # also inspects the attached ``exc_info`` — if ``logger.exception`` were
    # ever reintroduced here, the boto ``ClientError`` (whose ``str()``
    # contains ``_FAKE_SIGNED_URL``) would land in the formatted traceback
    # and trip this assertion.
    _assert_logs_have_no_presigned_url(caplog.records)


def test_get_presigned_url_passes_response_content_disposition(s3_client_with_mock_boto):
    """The Content-Disposition override must reach S3 as ResponseContentDisposition
    so the browser saves the file under the right name from a presigned GET.
    """
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_url.return_value = "https://example.s3.amazonaws.com/signed"

    s3.get_presigned_url(
        "s3://example/models/123/weights.bin",
        audience=PresignAudience.BROWSER,
        expiration=600,
        response_content_disposition='attachment; filename="weights.bin"',
    )

    kwargs = boto_instance.generate_presigned_url.call_args.kwargs
    assert kwargs["Params"]["ResponseContentDisposition"] == 'attachment; filename="weights.bin"'
    assert kwargs["Params"]["Bucket"] == "example"
    assert kwargs["Params"]["Key"] == "models/123/weights.bin"
    assert kwargs["ExpiresIn"] == 600


def test_get_presigned_url_omits_response_content_disposition_when_not_given(s3_client_with_mock_boto):
    """A caller that doesn't need a filename override (e.g. the fl-api's bundle fetch) must not
    have the param injected at all.
    """
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_url.return_value = "https://example.s3.amazonaws.com/signed"

    s3.get_presigned_url("s3://example/results/123/metrics.json", audience=PresignAudience.BROWSER)

    kwargs = boto_instance.generate_presigned_url.call_args.kwargs
    assert "ResponseContentDisposition" not in kwargs["Params"]


def test_get_presigned_url_caps_ttl_at_security_ceiling(s3_client_with_mock_boto):
    """A caller passing a permissive TTL must still get the security ceiling."""
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_url.return_value = "https://example.s3.amazonaws.com/signed"

    s3.get_presigned_url("s3://test-bucket/key", audience=PresignAudience.BROWSER, expiration=3600)

    kwargs = boto_instance.generate_presigned_url.call_args.kwargs
    assert kwargs["ExpiresIn"] == MAX_PRESIGNED_URL_TTL_SECONDS


def test_get_presigned_url_default_ttl_is_ceiling_without_warning(caplog, s3_client_with_mock_boto):
    """The function's default TTL must equal the ceiling AND not trip the clamp
    warning — a default-behaving caller is within policy, so warning on it would
    turn the clamp's audit trail into per-call noise.
    """
    caplog.set_level(logging.WARNING, logger="uvicorn")
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_url.return_value = "https://example.s3.amazonaws.com/signed"

    s3.get_presigned_url("s3://test-bucket/key", audience=PresignAudience.BROWSER)

    kwargs = boto_instance.generate_presigned_url.call_args.kwargs
    assert kwargs["ExpiresIn"] == MAX_PRESIGNED_URL_TTL_SECONDS
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert not warnings, f"Default TTL must not warn: {[r.getMessage() for r in warnings]}"


def test_get_presigned_url_at_ceiling_passes_through(s3_client_with_mock_boto):
    """Boundary case: an ``expiration`` exactly at the ceiling must round-trip unchanged."""
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_url.return_value = "https://example.s3.amazonaws.com/signed"

    s3.get_presigned_url(
        "s3://test-bucket/key", audience=PresignAudience.BROWSER, expiration=MAX_PRESIGNED_URL_TTL_SECONDS
    )

    kwargs = boto_instance.generate_presigned_url.call_args.kwargs
    assert kwargs["ExpiresIn"] == MAX_PRESIGNED_URL_TTL_SECONDS


def test_get_presigned_url_logs_warning_when_clamped(caplog, s3_client_with_mock_boto):
    """Over-ceiling callers must leave a warning trail so the silent clamp is auditable."""
    caplog.set_level(logging.WARNING, logger="uvicorn")
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_url.return_value = "https://example.s3.amazonaws.com/signed"

    s3.get_presigned_url("s3://test-bucket/key", audience=PresignAudience.BROWSER, expiration=3600)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("3600" in r.getMessage() and "1800" in r.getMessage() for r in warnings), (
        f"Expected a clamp warning citing both 3600s and 1800s; got: {[r.getMessage() for r in warnings]}"
    )


def test_get_presigned_url_does_not_warn_at_or_below_ceiling(caplog, s3_client_with_mock_boto):
    """A within-policy caller must not trip the warning."""
    caplog.set_level(logging.WARNING, logger="uvicorn")
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.generate_presigned_url.return_value = "https://example.s3.amazonaws.com/signed"

    s3.get_presigned_url("s3://test-bucket/key", audience=PresignAudience.BROWSER, expiration=300)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert not warnings, f"Did not expect a warning for in-policy TTL: {[r.getMessage() for r in warnings]}"


def test_upload_file_parses_path_and_uploads(s3_client_with_mock_boto):
    """upload_file parses the s3:// path and delegates to boto3's managed upload."""
    s3, boto_instance = s3_client_with_mock_boto

    s3.upload_file("/local/base/app/file1.py", "s3://dest-bucket/models/abc/app/file1.py")

    boto_instance.upload_file.assert_called_once_with(
        "/local/base/app/file1.py", "dest-bucket", "models/abc/app/file1.py"
    )


def test_upload_file_wraps_s3_upload_failed_error(s3_client_with_mock_boto):
    """A boto3 S3UploadFailedError (managed-transfer failure) is caught and re-raised wrapped.

    boto3's ``client.upload_file`` raises ``boto3.exceptions.S3UploadFailedError`` (not a botocore
    ClientError) on an S3-side failure such as AccessDenied on the destination bucket; the wrapper
    must still surface it as the tailored "Unable to upload file" error.
    """
    from boto3.exceptions import S3UploadFailedError

    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.upload_file.side_effect = S3UploadFailedError("Failed to upload: AccessDenied")

    with pytest.raises(Exception, match="Unable to upload file /local/f.py to s3://dest-bucket/k"):
        s3.upload_file("/local/f.py", "s3://dest-bucket/k")


# ---------- download_file / copy_object_if_match (#52 scan pipeline) ----------


def test_download_file_uses_managed_transfer(s3_client_with_mock_boto):
    s3, boto_instance = s3_client_with_mock_boto
    s3.download_file("s3://bucket/prefix/weights.pt", "/tmp/weights.pt")
    boto_instance.download_file.assert_called_once_with("bucket", "prefix/weights.pt", "/tmp/weights.pt")


def test_download_file_wraps_failures(s3_client_with_mock_boto):
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.download_file.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "GetObject"
    )
    with pytest.raises(Exception, match="Unable to download file"):
        s3.download_file("s3://bucket/prefix/weights.pt", "/tmp/weights.pt")


def test_copy_object_if_match_pins_the_etag(s3_client_with_mock_boto):
    """The scan pipeline's promote step depends on the ETag reaching S3 as a
    ``CopySourceIfMatch`` condition — without it, a re-uploaded (unscanned)
    object could be promoted on the previous object's verdict."""
    s3, boto_instance = s3_client_with_mock_boto
    s3.copy_object_if_match("s3://bucket/uploaded/k", "s3://bucket/scanned/k", '"etag"')
    boto_instance.copy.assert_called_once_with(
        {"Bucket": "bucket", "Key": "uploaded/k"},
        "bucket",
        "scanned/k",
        ExtraArgs={"CopySourceIfMatch": '"etag"'},
    )


def test_copy_object_if_match_raises_precondition_error(s3_client_with_mock_boto):
    from flip_api.utils.s3_client import S3PreconditionFailedError

    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.copy.side_effect = ClientError(
        {"Error": {"Code": "PreconditionFailed", "Message": "At least one of the pre-conditions..."}},
        "CopyObject",
    )
    with pytest.raises(S3PreconditionFailedError):
        s3.copy_object_if_match("s3://bucket/uploaded/k", "s3://bucket/scanned/k", '"etag"')


def test_copy_object_if_match_wraps_other_failures(s3_client_with_mock_boto):
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.copy.side_effect = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "CopyObject")
    with pytest.raises(Exception, match="Unable to copy object"):
        s3.copy_object_if_match("s3://bucket/uploaded/k", "s3://bucket/scanned/k", '"etag"')


def test_delete_object_if_match_sends_the_precondition(s3_client_with_mock_boto):
    """The quarantine delete must carry IfMatch so S3 evaluates it atomically —
    a read-then-delete would let a re-upload slip in between and be destroyed
    on the previous object's scan verdict."""
    s3, boto_instance = s3_client_with_mock_boto
    s3.delete_object_if_match("s3://bucket/uploaded/k", '"etag"')
    boto_instance.delete_object.assert_called_once_with(Bucket="bucket", Key="uploaded/k", IfMatch='"etag"')


def test_delete_object_if_match_raises_precondition_error(s3_client_with_mock_boto):
    from flip_api.utils.s3_client import S3PreconditionFailedError

    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.delete_object.side_effect = ClientError(
        {"Error": {"Code": "PreconditionFailed", "Message": "..."}}, "DeleteObject"
    )
    with pytest.raises(S3PreconditionFailedError):
        s3.delete_object_if_match("s3://bucket/uploaded/k", '"etag"')


def test_delete_object_if_match_wraps_other_failures(s3_client_with_mock_boto):
    s3, boto_instance = s3_client_with_mock_boto
    boto_instance.delete_object.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "DeleteObject"
    )
    with pytest.raises(Exception, match="Unable to delete object"):
        s3.delete_object_if_match("s3://bucket/uploaded/k", '"etag"')


def test_multipart_upload_is_created_signed_per_part_and_completed_in_part_order(s3_client_with_mock_boto):
    s3, boto = s3_client_with_mock_boto
    boto.create_multipart_upload.return_value = {"UploadId": "upload-1"}
    boto.generate_presigned_url.return_value = _FAKE_SIGNED_URL

    assert s3.create_multipart_upload("s3://bucket/results/model/a.zip") == "upload-1"
    url = s3.get_upload_part_presigned_url(
        "s3://bucket/results/model/a.zip", "upload-1", 2, 123, audience=PresignAudience.INTERNAL, expiration=600
    )
    s3.complete_multipart_upload("s3://bucket/results/model/a.zip", "upload-1", ['"one"', '"two"'])
    s3.abort_multipart_upload("s3://bucket/results/model/a.zip", "upload-1")

    assert url == _FAKE_SIGNED_URL
    boto.create_multipart_upload.assert_called_once_with(Bucket="bucket", Key="results/model/a.zip")
    boto.generate_presigned_url.assert_called_once_with(
        "upload_part",
        Params={
            "Bucket": "bucket",
            "Key": "results/model/a.zip",
            "UploadId": "upload-1",
            "PartNumber": 2,
            "ContentLength": 123,
        },
        ExpiresIn=600,
    )
    boto.complete_multipart_upload.assert_called_once_with(
        Bucket="bucket",
        Key="results/model/a.zip",
        UploadId="upload-1",
        MultipartUpload={"Parts": [{"ETag": '"one"', "PartNumber": 1}, {"ETag": '"two"', "PartNumber": 2}]},
    )
    boto.abort_multipart_upload.assert_called_once_with(Bucket="bucket", Key="results/model/a.zip", UploadId="upload-1")


def test_upload_part_url_signs_the_content_length(monkeypatch):
    """Real botocore: the part's size is a signed header, so the store refuses a body of another size."""
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")  # pragma: allowlist secret
    with patch("flip_api.utils.s3_client.get_settings", return_value=_settings(AWS_REGION="eu-west-2")):
        s3 = S3Client()

    url = s3.get_upload_part_presigned_url(
        "s3://bucket/a.zip", "upload-1", 1, 123, audience=PresignAudience.INTERNAL, expiration=600
    )

    assert "X-Amz-SignedHeaders=content-length%3Bhost" in url


def test_upload_part_url_ttl_is_clamped_to_the_ceiling(s3_client_with_mock_boto):
    s3, boto = s3_client_with_mock_boto

    s3.get_upload_part_presigned_url(
        "s3://bucket/a.zip", "upload-1", 1, 1, audience=PresignAudience.INTERNAL, expiration=10**6
    )

    assert boto.generate_presigned_url.call_args.kwargs["ExpiresIn"] == MAX_PRESIGNED_URL_TTL_SECONDS


def test_abort_multipart_uploads_aborts_every_upload_under_the_prefix(s3_client_with_mock_boto):
    s3, boto = s3_client_with_mock_boto
    boto.get_paginator.return_value.paginate.return_value = [
        {"Uploads": [{"Key": "results/model/a.zip", "UploadId": "1"}]},
        {"Uploads": [{"Key": "results/model/b.zip", "UploadId": "2"}]},
        {},
    ]

    assert s3.abort_multipart_uploads("s3://bucket/results/model/") == 2

    boto.get_paginator.assert_called_once_with("list_multipart_uploads")
    boto.get_paginator.return_value.paginate.assert_called_once_with(Bucket="bucket", Prefix="results/model/")
    assert boto.abort_multipart_upload.call_args_list == [
        call(Bucket="bucket", Key="results/model/a.zip", UploadId="1"),
        call(Bucket="bucket", Key="results/model/b.zip", UploadId="2"),
    ]
