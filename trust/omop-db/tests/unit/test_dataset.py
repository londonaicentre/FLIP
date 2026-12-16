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
"""Unit tests for canonical dataset building, fetching, and per-trust splitting."""

import hashlib
import io
import json
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import pytest

from omop_db_tools.dataset import (
    CANONICAL_TABLES,
    CHECKOUT_MANIFEST,
    SOURCE_TRUST_COLUMN,
    build_canonical,
    canonical_table_url,
    fetch_canonical,
    main,
    split_for_trust,
)


def _canonical_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4, 5, 6],
            "year_of_birth": [1980, 1981, 1982, 1983, 1984, 1985],
            SOURCE_TRUST_COLUMN: [1, 1, 1, 2, 2, 2],
        }
    )


class TestCanonicalTablesOrder:
    """The list is FK-safe for inserts as written and for deletes reversed (FLIP#1100).

    Pins what a spike against a constrained, vocab-loaded trust database showed: with
    procedure_occurrence listed before visit_occurrence, the first DELETE of a clean fails with
    fpk_procedure_occurrence_visit_occurrence_id. The edges asserted here are the ones in the CDM
    5.4 constraints among the mock-data tables.
    """

    @pytest.mark.parametrize(
        ("referencing", "referenced"),
        [
            ("visit_occurrence", "person"),
            ("procedure_occurrence", "person"),
            ("procedure_occurrence", "visit_occurrence"),
            ("image_occurrence", "person"),
            ("image_occurrence", "visit_occurrence"),
            ("image_occurrence", "procedure_occurrence"),
            ("image_feature", "person"),
            ("image_feature", "image_occurrence"),
            ("measurement", "person"),
            ("measurement", "visit_occurrence"),
            ("observation", "person"),
            ("observation", "visit_occurrence"),
        ],
    )
    def test_referenced_table_is_inserted_first(self, referencing, referenced):
        assert CANONICAL_TABLES.index(referenced) < CANONICAL_TABLES.index(referencing)


class TestSplitForTrust:
    def test_default_mode_is_source_trust(self):
        df = _canonical_frame()

        pd.testing.assert_frame_equal(
            split_for_trust(df, num_trusts=2, trust_index=1),
            split_for_trust(df, num_trusts=2, trust_index=1, mode="source_trust"),
        )

    def test_source_trust_reproduces_source_membership(self):
        df = _canonical_frame()
        trust_1 = split_for_trust(df, num_trusts=2, trust_index=1, mode="source_trust")
        trust_2 = split_for_trust(df, num_trusts=2, trust_index=2, mode="source_trust")

        assert sorted(trust_1["person_id"]) == [1, 2, 3]
        assert sorted(trust_2["person_id"]) == [4, 5, 6]

    def test_provenance_column_dropped(self):
        df = _canonical_frame()
        for mode in ["source_trust", "modulo"]:
            part = split_for_trust(df, num_trusts=2, trust_index=1, mode=mode)
            assert SOURCE_TRUST_COLUMN not in part.columns

    def test_modulo_partitions_every_row_exactly_once(self):
        df = _canonical_frame()
        num_trusts = 3
        slices = [split_for_trust(df, num_trusts, index, mode="modulo") for index in range(1, num_trusts + 1)]

        all_person_ids = sorted(pid for part in slices for pid in part["person_id"])
        assert all_person_ids == sorted(df["person_id"])

    def test_modulo_is_deterministic(self):
        df = _canonical_frame()
        first = split_for_trust(df, num_trusts=2, trust_index=1, mode="modulo")
        second = split_for_trust(df, num_trusts=2, trust_index=1, mode="modulo")
        pd.testing.assert_frame_equal(first, second)

    def test_dependent_table_follows_person_partition(self):
        persons = _canonical_frame()
        dependents = pd.DataFrame(
            {
                "visit_occurrence_id": range(12),
                "person_id": [1, 2, 3, 4, 5, 6] * 2,
                SOURCE_TRUST_COLUMN: [1, 1, 1, 2, 2, 2] * 2,
            }
        )
        for mode in ["source_trust", "modulo"]:
            person_part = split_for_trust(persons, num_trusts=2, trust_index=1, mode=mode)
            dependent_part = split_for_trust(dependents, num_trusts=2, trust_index=1, mode=mode)
            assert set(dependent_part["person_id"]) == set(person_part["person_id"])

    def test_empty_frame_passes_through(self):
        df = pd.DataFrame(columns=["person_id", SOURCE_TRUST_COLUMN])
        part = split_for_trust(df, num_trusts=2, trust_index=1, mode="source_trust")
        assert part.empty
        assert SOURCE_TRUST_COLUMN not in part.columns

    @pytest.mark.parametrize(
        ("num_trusts", "trust_index"),
        [(0, 1), (2, 0), (2, 3), (-1, 1)],
    )
    def test_invalid_indices_rejected(self, num_trusts, trust_index):
        with pytest.raises(ValueError, match="must be"):
            split_for_trust(_canonical_frame(), num_trusts, trust_index, mode="modulo")

    def test_unknown_mode_rejected(self):
        with pytest.raises(ValueError, match="Unknown partition mode"):
            split_for_trust(_canonical_frame(), 2, 1, mode="random")

    def test_source_trust_without_provenance_column_rejected(self):
        df = _canonical_frame().drop(columns=[SOURCE_TRUST_COLUMN])
        with pytest.raises(ValueError, match=SOURCE_TRUST_COLUMN):
            split_for_trust(df, 2, 1, mode="source_trust")

    def test_source_trust_with_mismatched_trust_count_rejected(self):
        with pytest.raises(ValueError, match="use mode='modulo'"):
            split_for_trust(_canonical_frame(), num_trusts=3, trust_index=1, mode="source_trust")

    def test_source_trust_with_gapped_source_values_rejected(self):
        df = _canonical_frame()
        df[SOURCE_TRUST_COLUMN] = [1, 1, 1, 3, 3, 3]
        with pytest.raises(ValueError, match="contiguous"):
            split_for_trust(df, num_trusts=2, trust_index=1, mode="source_trust")

    def test_surplus_sources_wait_for_a_future_trust(self, capsys):
        """One center per trust: a third center is written as source 3 and loaded by nobody on a two-trust stack."""
        df = _canonical_frame()
        df[SOURCE_TRUST_COLUMN] = [1, 1, 2, 2, 3, 3]
        first = split_for_trust(df, num_trusts=2, trust_index=1)
        second = split_for_trust(df, num_trusts=2, trust_index=2)
        assert list(first["person_id"]) == [1, 2]
        assert list(second["person_id"]) == [3, 4]
        assert "sources 3..3 wait for a future trust" in capsys.readouterr().out
        # And a third trust, once it exists, gets exactly the surplus.
        assert list(split_for_trust(df, num_trusts=3, trust_index=3)["person_id"]) == [5, 6]

    def test_a_trust_with_no_rows_is_still_rejected(self):
        df = _canonical_frame()
        df[SOURCE_TRUST_COLUMN] = [1, 1, 1, 1, 1, 1]
        with pytest.raises(ValueError, match="every trust must have rows"):
            split_for_trust(df, num_trusts=2, trust_index=2)

    def test_nan_person_id_rejected(self):
        df = _canonical_frame()
        df.loc[0, "person_id"] = None
        for mode in ["source_trust", "modulo"]:
            with pytest.raises(ValueError, match="missing values"):
                split_for_trust(df, 2, 1, mode=mode)

    def test_modulo_without_person_id_rejected(self):
        df = pd.DataFrame({"concept_id": [1, 2]})
        with pytest.raises(ValueError, match="person_id"):
            split_for_trust(df, 2, 1, mode="modulo")


class TestBuildCanonical:
    def _write_trust_dirs(self, root: Path) -> list[Path]:
        trust_dirs = []
        for trust_number, person_ids in [(1, [1, 2]), (2, [3, 4])]:
            trust_dir = root / f"trust_{trust_number}"
            project_dir = trust_dir / "cxr_project"
            project_dir.mkdir(parents=True)
            pd.DataFrame({"person_id": person_ids, "year_of_birth": [1980, 1990]}).to_csv(
                project_dir / "person.csv", index=False
            )
            pd.DataFrame({"visit_occurrence_id": person_ids, "person_id": person_ids}).to_csv(
                project_dir / "visit_occurrence.csv", index=False
            )
            pd.DataFrame(
                {
                    "image_occurrence_id": person_ids,
                    "person_id": person_ids,
                    "procedure_occurrence_id": person_ids,
                    "visit_occurrence_id": person_ids,
                }
            ).to_csv(project_dir / "image_occurrence.csv", index=False)
            pd.DataFrame({"image_feature_id": person_ids, "person_id": person_ids}).to_csv(
                project_dir / "image_feature.csv", index=False
            )
            pd.DataFrame({"procedure_occurrence_id": person_ids, "person_id": person_ids}).to_csv(
                project_dir / "procedure_occurrence.csv", index=False
            )
            trust_dirs.append(trust_dir)
        return trust_dirs

    def test_build_adds_provenance_and_roundtrips_via_source_trust_split(self, tmp_path):
        trust_dirs = self._write_trust_dirs(tmp_path)
        dest = tmp_path / "canonical"

        build_canonical(trust_dirs, dest, projects=["cxr_project"])

        merged = pd.read_csv(dest / "cxr_project" / "person.csv")
        assert sorted(merged[SOURCE_TRUST_COLUMN].unique()) == [1, 2]
        assert len(merged) == 4

        trust_1 = split_for_trust(merged, num_trusts=2, trust_index=1, mode="source_trust")
        original_trust_1 = pd.read_csv(trust_dirs[0] / "cxr_project" / "person.csv")
        pd.testing.assert_frame_equal(trust_1, original_trust_1)

    def test_optional_tables_may_be_absent(self, tmp_path):
        trust_dirs = self._write_trust_dirs(tmp_path)
        dest = tmp_path / "canonical"

        build_canonical(trust_dirs, dest, projects=["cxr_project"])

        assert not (dest / "cxr_project" / "measurement.csv").exists()
        assert not (dest / "cxr_project" / "observation.csv").exists()

    def test_missing_required_table_rejected(self, tmp_path):
        trust_dirs = self._write_trust_dirs(tmp_path)
        (trust_dirs[0] / "cxr_project" / "person.csv").unlink()
        (trust_dirs[1] / "cxr_project" / "person.csv").unlink()

        with pytest.raises(FileNotFoundError, match="person"):
            build_canonical(trust_dirs, tmp_path / "canonical", projects=["cxr_project"])

    def test_nonexistent_trust_dir_rejected(self, tmp_path):
        trust_dirs = self._write_trust_dirs(tmp_path)
        with pytest.raises(FileNotFoundError, match="does not exist"):
            build_canonical([trust_dirs[0], tmp_path / "trsut_2"], tmp_path / "canonical")

    def test_all_digit_accession_ids_keep_their_leading_zeros(self, tmp_path):
        """An AccessionNumber is text: "017355643737" read as a number no longer matches its DICOM (FLIP#2084)."""
        trust_dirs = self._write_trust_dirs(tmp_path)
        image = trust_dirs[0] / "cxr_project" / "image_occurrence.csv"
        frame = pd.read_csv(image)
        frame["accession_id"] = ["017355643737", "100000001001"]
        frame.to_csv(image, index=False)
        other = trust_dirs[1] / "cxr_project" / "image_occurrence.csv"
        pd.read_csv(other).assign(accession_id=["000047445493", "999999631315"]).to_csv(other, index=False)

        build_canonical(trust_dirs, tmp_path / "canonical", projects=["cxr_project"])

        merged = (tmp_path / "canonical" / "cxr_project" / "image_occurrence.csv").read_text()
        assert "017355643737" in merged
        assert "000047445493" in merged

    def test_float_values_are_copied_exactly(self, tmp_path):
        """pandas' default float parser is not exact: it read "2.9999999763973397" back as "2.99999997639734"."""
        trust_dirs = self._write_trust_dirs(tmp_path)
        values = {1: ["2.9999999763973397", "3.5999999292060556"], 2: ["3.9407343917483044", "0.1"]}
        for trust_number, trust_dir in enumerate(trust_dirs, start=1):
            rows = "\n".join(f"{i},{v}" for i, v in enumerate(values[trust_number], start=trust_number * 10))
            (trust_dir / "cxr_project" / "measurement.csv").write_text(f"measurement_id,value_as_number\n{rows}\n")

        build_canonical(trust_dirs, tmp_path / "canonical", projects=["cxr_project"])

        merged = (tmp_path / "canonical" / "cxr_project" / "measurement.csv").read_text()
        for value in values[1] + values[2]:
            assert f",{value}," in merged

    def test_table_missing_from_one_source_rejected(self, tmp_path):
        trust_dirs = self._write_trust_dirs(tmp_path)
        (trust_dirs[1] / "cxr_project" / "person.csv").unlink()

        with pytest.raises(FileNotFoundError, match="silently dropped"):
            build_canonical(trust_dirs, tmp_path / "canonical", projects=["cxr_project"])


@contextmanager
def _fake_response(body: bytes):
    yield io.BytesIO(body)


def _fake_urlopen(responses: dict[str, bytes]):
    """Build an urlopen stub serving canned bodies; unknown URLs get a 404."""

    def opener(url, timeout=0):
        for fragment, body in responses.items():
            if fragment in url:
                return _fake_response(body)
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

    return opener


class TestFetchCanonical:
    """The fetch itself, at revisions the checkout manifest does not pin (TestManifest covers the pin)."""

    CSV = b"person_id,source_trust\n1,1\n"

    @pytest.fixture(autouse=True)
    def unpinned(self, monkeypatch):
        monkeypatch.setenv("TRUST_DATA_UNPINNED", "1")

    def test_url_is_revision_then_unversioned_path(self):
        """The version is the revision the URL resolves at, never a directory in the path."""
        assert canonical_table_url("20260729", "cxr_project", "person") == (
            "https://huggingface.co/datasets/londonaicentre/trust-data/resolve/20260729/omop-csv/cxr_project/person.csv"
        )
        assert canonical_table_url("main", "spleen_project", "measurement", repo="org/other").startswith(
            "https://huggingface.co/datasets/org/other/resolve/main/omop-csv/spleen_project/"
        )

    def test_fetches_every_table_at_the_given_revision(self, tmp_path, monkeypatch):
        seen: list[str] = []

        def opener(url, timeout=0):
            seen.append(url)
            return _fake_response(self.CSV)

        monkeypatch.setattr(urllib.request, "urlopen", opener)

        fetch_canonical("20260901", tmp_path, projects=["spleen_project"])

        assert seen == [canonical_table_url("20260901", "spleen_project", t) for t in CANONICAL_TABLES]

    def test_optional_404_skipped_required_fetched(self, tmp_path, monkeypatch):
        required = ["person", "procedure_occurrence", "visit_occurrence", "image_occurrence", "image_feature"]
        served = {f"/{table}.csv": self.CSV for table in required}
        monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen(served))

        fetch_canonical("v1", tmp_path, projects=["cxr_project"])

        assert (tmp_path / "cxr_project" / "person.csv").read_bytes() == self.CSV
        assert not (tmp_path / "cxr_project" / "measurement.csv").exists()
        assert not (tmp_path / "cxr_project" / "observation.csv").exists()

    def test_required_404_raises_with_revision_hint(self, tmp_path, monkeypatch):
        monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen({}))

        with pytest.raises(RuntimeError, match="revision 'v9'"):
            fetch_canonical("v9", tmp_path, projects=["cxr_project"])

    def test_non_404_error_on_optional_table_raises(self, tmp_path, monkeypatch):
        def opener(url, timeout=0):
            if "/measurement.csv" in url:
                raise urllib.error.HTTPError(url, 500, "Server Error", None, None)
            return _fake_response(self.CSV)

        monkeypatch.setattr(urllib.request, "urlopen", opener)

        with pytest.raises(RuntimeError, match="HTTP 500"):
            fetch_canonical("v1", tmp_path, projects=["cxr_project"])

    def test_html_response_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            urllib.request, "urlopen", lambda url, timeout=0: _fake_response(b"<!doctype html><html></html>")
        )

        with pytest.raises(RuntimeError, match="HTML, not CSV"):
            fetch_canonical("v1", tmp_path, projects=["cxr_project"])


class TestMain:
    def test_build_merges_the_named_projects(self, tmp_path):
        trust_dirs = TestBuildCanonical()._write_trust_dirs(tmp_path)
        dest = tmp_path / "canonical"

        main(["build", "--trust-dirs", *map(str, trust_dirs), "--dest", str(dest), "--projects", "cxr_project"])

        merged = pd.read_csv(dest / "cxr_project" / "person.csv")
        assert merged[SOURCE_TRUST_COLUMN].tolist() == [1, 1, 2, 2]

    def test_fetch_uses_the_given_revision_and_repo(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRUST_DATA_UNPINNED", "1")
        seen: list[str] = []

        def opener(url, timeout=0):
            seen.append(url)
            return _fake_response(TestFetchCanonical.CSV)

        monkeypatch.setattr(urllib.request, "urlopen", opener)

        main(["fetch", "--revision", "v7", "--dest", str(tmp_path), "--projects", "cxr_project", "--repo", "org/other"])

        assert seen[0] == canonical_table_url("v7", "cxr_project", "person", repo="org/other")
        assert (tmp_path / "cxr_project" / "person.csv").read_bytes() == TestFetchCanonical.CSV

    def test_a_command_is_required(self):
        with pytest.raises(SystemExit):
            main([])


class TestManifest:
    """A fetch at the pinned version resolves at the manifest's commit and refuses bytes it does not pin."""

    CSV = b"person_id,source_trust\n1,1\n"
    COMMIT = "c" * 40

    def _manifest(self, body: bytes = CSV, project: str = "spleen_project") -> dict:
        digest = hashlib.sha256(body).hexdigest()
        tables = [t for t in CANONICAL_TABLES if t != "observation"]
        return {
            "version": "20261125",
            "commit": self.COMMIT,
            "sha256": {f"omop-csv/{project}/{t}.csv": digest for t in tables},
        }

    def test_the_pinned_version_is_fetched_at_its_commit(self, tmp_path, monkeypatch):
        seen: list[str] = []

        def opener(url, timeout=0):
            seen.append(url)
            if "/observation.csv" in url:
                raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
            return _fake_response(self.CSV)

        monkeypatch.setattr(urllib.request, "urlopen", opener)
        fetch_canonical("20261125", tmp_path, projects=["spleen_project"], manifest=self._manifest())

        assert all(f"/resolve/{self.COMMIT}/" in url for url in seen)
        assert (tmp_path / "spleen_project" / "person.csv").read_bytes() == self.CSV

    def test_bytes_the_manifest_does_not_pin_are_refused_before_they_are_written(self, tmp_path, monkeypatch):
        monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=0: _fake_response(b"person_id\n666\n"))

        with pytest.raises(RuntimeError, match="is not the pinned"):
            fetch_canonical("20261125", tmp_path, projects=["spleen_project"], manifest=self._manifest())
        assert not (tmp_path / "spleen_project" / "person.csv").exists()

    def test_an_optional_table_the_manifest_pins_must_be_there(self, tmp_path, monkeypatch):
        """A 404 skips an optional table only when the pinned version has none."""
        monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen({"/person.csv": self.CSV}))

        with pytest.raises(RuntimeError, match="HTTP 404"):
            fetch_canonical("20261125", tmp_path, projects=["spleen_project"], manifest=self._manifest())

    def test_another_revision_is_refused_unless_asked_for(self, tmp_path, monkeypatch):
        """A pin that does not match the manifest must not quietly turn every check off."""
        monkeypatch.delenv("TRUST_DATA_UNPINNED", raising=False)
        monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=0: pytest.fail("must not fetch"))

        with pytest.raises(RuntimeError, match="TRUST_DATA_UNPINNED=1"):
            fetch_canonical("20261201", tmp_path, projects=["spleen_project"], manifest=self._manifest())

    def test_another_revision_asked_for_is_fetched_at_it_unchecked(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("TRUST_DATA_UNPINNED", "1")
        seen: list[str] = []

        def opener(url, timeout=0):
            seen.append(url)
            return _fake_response(b"anything\n")

        monkeypatch.setattr(urllib.request, "urlopen", opener)
        fetch_canonical("main", tmp_path, projects=["spleen_project"], manifest=self._manifest())

        assert all("/resolve/main/" in url for url in seen)
        assert (tmp_path / "spleen_project" / "person.csv").read_bytes() == b"anything\n"
        assert "not checked" in capsys.readouterr().out

    def test_verify_refuses_a_file_the_manifest_does_not_list(self, tmp_path, monkeypatch):
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps(self._manifest()))
        monkeypatch.setenv("TRUST_DATA_MANIFEST", str(manifest))
        file = tmp_path / "x.zip"
        file.write_bytes(self.CSV)

        with pytest.raises(RuntimeError, match="not in the dataset manifest"):
            main(["verify", "--revision", "20261125", "--path-in-repo", "omop-vocab/x.zip", str(file)])

    def test_verify_at_another_revision_fails_unless_asked_for(self, tmp_path, monkeypatch):
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps(self._manifest()))
        monkeypatch.setenv("TRUST_DATA_MANIFEST", str(manifest))
        monkeypatch.delenv("TRUST_DATA_UNPINNED", raising=False)
        file = tmp_path / "x.csv"
        file.write_bytes(b"x")

        with pytest.raises(RuntimeError, match="not the pinned version"):
            main(["verify", "--revision", "main", "--path-in-repo", "omop-csv/spleen_project/person.csv", str(file)])

    def test_verify_checks_a_downloaded_file(self, tmp_path, monkeypatch):
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps(self._manifest()))
        monkeypatch.setenv("TRUST_DATA_MANIFEST", str(manifest))
        good, bad = tmp_path / "good.csv", tmp_path / "bad.csv"
        good.write_bytes(self.CSV)
        bad.write_bytes(b"x")
        args = ["verify", "--revision", "20261125", "--path-in-repo", "omop-csv/spleen_project/person.csv"]

        main([*args, str(good)])
        with pytest.raises(RuntimeError, match="is not the pinned"):
            main([*args, str(bad)])

    def test_the_checkout_manifest_pins_the_version_trusts_seed(self):
        """A .data_version bump without its manifest (publish_trust_data.py writes both) fails here."""
        manifest = json.loads(CHECKOUT_MANIFEST.read_text())
        assert manifest["version"] == (CHECKOUT_MANIFEST.parent / ".data_version").read_text().strip()
        assert len(manifest["commit"]) == 40
        assert all(path.startswith(("omop-csv/", "omop-vocab/", "dicom/")) for path in manifest["sha256"])
