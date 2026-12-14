# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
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
"""Unit tests for xnat_seg_upload's --series-description: a prostate session's three scans all carry the
same label, which is on the T2W grid, so only the T2W scan may be converted."""

from pathlib import Path
from typing import Any

import pytest
import requests

from tests import xnat_seg_upload

# A PI-CAI session as XNAT lists it. The ADC map comes first, as it can: the scan order is not the grid's.
SCANS = [
    {"ID": "2", "URI": "/data/experiments/E1/scans/2", "type": "ADC Map", "series_description": "ADC Map"},
    {"ID": "1", "URI": "/data/experiments/E1/scans/1", "type": "T2 Weighted", "series_description": "T2 Weighted"},
    {"ID": "3", "URI": "/data/experiments/E1/scans/3", "type": "High B-Value DWI", "series_description": ""},
]


class FakeResponse:
    def __init__(self, payload: Any = None, content: bytes = b"") -> None:
        self._payload = payload
        self.content = content

    def raise_for_status(self) -> None:
        pass

    def json(self) -> Any:
        return self._payload


class FakeXnat(requests.Session):
    def get(self, url: str | bytes, **kwargs: Any) -> Any:
        if str(url).endswith("/scans?format=json"):
            return FakeResponse({"ResultSet": {"Result": SCANS}})
        return FakeResponse(content=b"label")


@pytest.fixture
def converted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stub every XNAT and dcmqi step but the scan choice; return the scan URIs whose series were downloaded."""
    downloaded: list[str] = []

    def download(xnat: requests.Session, xnat_url: str, scan_uri: str, dicom_dir: Path) -> int:
        downloaded.append(scan_uri)
        return 20

    monkeypatch.setattr(xnat_seg_upload, "existing_collections", lambda *a: [])
    monkeypatch.setattr(xnat_seg_upload, "_label_file", lambda *a: "label_input_1.nii.gz")
    monkeypatch.setattr(xnat_seg_upload, "_download_series", download)
    monkeypatch.setattr(xnat_seg_upload, "_run_dcmqi", lambda *a: None)
    monkeypatch.setattr(xnat_seg_upload, "_upload_collection", lambda *a: "SEG_1")
    return downloaded


def _process(series_description: str | None) -> bool:
    argv = ["--flip-project-id", "p"]
    if series_description:
        argv += ["--series-description", series_description]
    args = xnat_seg_upload.parse_args(argv)
    experiment = {"ID": "E1", "label": "10000_1000000"}
    return xnat_seg_upload.process_experiment(FakeXnat(), "http://xnat", "P1", experiment, args)


def test_the_seg_is_built_from_the_named_series(converted: list[str]) -> None:
    assert _process("T2 Weighted") is True
    assert converted == ["/data/experiments/E1/scans/1"]


def test_the_scan_type_matches_when_the_series_description_column_is_empty(converted: list[str]) -> None:
    assert _process("High B-Value DWI") is True
    assert converted == ["/data/experiments/E1/scans/3"]


def test_without_a_filter_the_first_labelled_scan_is_used(converted: list[str]) -> None:
    assert _process(None) is True
    assert converted == ["/data/experiments/E1/scans/2"]


def test_a_session_without_the_series_is_skipped(converted: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert _process("Sagittal T2") is False
    assert converted == []
    assert "no label_*.nii.gz in any 'Sagittal T2' scan" in capsys.readouterr().out
