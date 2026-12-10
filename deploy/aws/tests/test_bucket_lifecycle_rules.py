# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Static guard: no hub bucket keeps superseded data for ever (FLIP#2460).

Every hub bucket but the access-logs one is versioned, so a replaced or deleted object keeps its
previous version until a lifecycle rule expires it. The buckets built by ``modules/flip_s3_bucket``
opt in with ``noncurrent_version_expiration_days``, whose default of 0 adds no rule; the UI and
AI Centre buckets declare the rule themselves. The FL results bucket is the exception: its versions
are deleted only with MFA, and an expiry would turn a plain delete into a permanent one. The
access-logs bucket is unversioned and only needs
the abort rule for incomplete multipart uploads beside its expiry.
"""

import re
from pathlib import Path

import pytest
from tf_source import hcl_block, strip_comments

AWS_ROOT = Path(__file__).resolve().parent.parent
MODULE_SOURCE = "./modules/flip_s3_bucket"


def _source(file: str) -> str:
    return strip_comments((AWS_ROOT / file).read_text())


def _bucket_module_calls() -> list[str]:
    source = _source("services.tf")
    names = re.findall(r'^module "([^"]+)" \{', source, re.MULTILINE)
    return [name for name in names if f'"{MODULE_SOURCE}"' in hcl_block(source, f'module "{name}"')]


KEEPS_EVERY_VERSION = {"flip_fl_results_bucket"}


def test_every_bucket_module_call_expires_noncurrent_versions() -> None:
    """Each flip_s3_bucket call passes a positive day count, bar the bucket that keeps every version."""
    calls = _bucket_module_calls()
    assert calls, "found no flip_s3_bucket module calls in services.tf — the regex has drifted from the HCL"
    assert KEEPS_EVERY_VERSION <= set(calls)
    for name in set(calls) - KEEPS_EVERY_VERSION:
        body = hcl_block(_source("services.tf"), f'module "{name}"')
        assert re.search(r"^\s*noncurrent_version_expiration_days\s*=\s*[1-9]\d*\s*$", body, re.MULTILINE), (
            f"module.{name} must set noncurrent_version_expiration_days to a positive number (FLIP#2460)"
        )


@pytest.mark.parametrize(
    ("file", "header"),
    [
        ("services.tf", 'resource "aws_s3_bucket_lifecycle_configuration" "aicentre_bucket"'),
        ("cloudfront.tf", 'resource "aws_s3_bucket_lifecycle_configuration" "flip_ui"'),
    ],
)
def test_directly_declared_bucket_expires_noncurrent_versions(file: str, header: str) -> None:
    """The buckets declared outside the module carry the expiry rule themselves."""
    body = hcl_block(_source(file), header)
    assert re.search(r"noncurrent_version_expiration\s*\{\s*noncurrent_days\s*=\s*[1-9]\d*", body), (
        f"{header} in {file} must expire noncurrent versions (FLIP#2460)"
    )


def test_access_logs_bucket_aborts_incomplete_multipart_uploads() -> None:
    """The access-logs bucket has the abort rule the other buckets get from the module."""
    body = hcl_block(_source("s3_logging.tf"), 'resource "aws_s3_bucket_lifecycle_configuration" "flip_access_logs"')
    assert re.search(r"abort_incomplete_multipart_upload\s*\{\s*days_after_initiation\s*=\s*\d+", body)


def test_fl_results_bucket_keeps_every_version() -> None:
    """Results are irreplaceable and MFA-gated: no expiry, so a delete marker never becomes a loss."""
    body = hcl_block(_source("services.tf"), 'module "flip_fl_results_bucket"')
    assert re.search(r"^\s*mfa_delete_protection\s*=\s*true\s*$", body, re.MULTILINE)
    assert "noncurrent_version_expiration_days" not in body
