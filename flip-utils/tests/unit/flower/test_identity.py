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

"""Tests for flip.flower.identity.

The flwr package is not a runtime dependency of flip-utils; the module under test references
Flower types behind a ``TYPE_CHECKING`` guard and touches only ``node_config``. These tests
therefore use a plain stand-in rather than importing ``flwr``.
"""

from types import SimpleNamespace

import pandas as pd
import pytest

from flip.flower import identity
from flip.flower.identity import (
    COMPOSE_STACK_SUPERNODES,
    SPLITS_STATE_KEY,
    UNKNOWN_CLIENT,
    assign_splits,
    check_splits_are_populated,
    client_identity,
    cohort_splits,
    partition_cohort,
    partition_count,
    splits_file,
)


def _context(node_config: dict | None = None) -> SimpleNamespace:
    """A stand-in Flower Context carrying only the attribute the helper reads."""
    return SimpleNamespace(node_config=node_config if node_config is not None else {})


def test_supernode_name_wins_when_set(monkeypatch: pytest.MonkeyPatch):
    """Deployed and compose-stack runs: the container's own name is the most meaningful."""
    monkeypatch.setenv("SUPERNODE_NAME", "Trust_1")
    assert client_identity(_context({"partition-id": "0"})) == "Trust_1"


def test_partition_id_is_used_when_no_env(monkeypatch: pytest.MonkeyPatch):
    """Simulator runs: no container, so identity comes from node_config."""
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    assert client_identity(_context({"partition-id": "0"})) == "site-1"
    assert client_identity(_context({"partition-id": "1"})) == "site-2"


def test_partition_id_accepts_int_and_str(monkeypatch: pytest.MonkeyPatch):
    """The simulator writes str(partition_id); --node-config parses it as an int."""
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    assert client_identity(_context({"partition-id": 1})) == "site-2"
    assert client_identity(_context({"partition-id": "1"})) == "site-2"


def test_empty_supernode_name_falls_through(monkeypatch: pytest.MonkeyPatch):
    """An exported-but-empty env var must not shadow a usable node_config."""
    monkeypatch.setenv("SUPERNODE_NAME", "")
    assert client_identity(_context({"partition-id": "0"})) == "site-1"


def test_unresolvable_identity_is_unknown(monkeypatch: pytest.MonkeyPatch):
    """client_identity is a pure name resolver; refusing to guess is partition_cohort's job."""
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    assert client_identity(_context()) == UNKNOWN_CLIENT
    assert client_identity(SimpleNamespace()) == UNKNOWN_CLIENT


def test_partition_count_prefers_explicit_then_node_config_then_the_compose_stack():
    assert partition_count(_context({"num-partitions": "4"}), 3) == 3
    assert partition_count(_context({"num-partitions": "4"})) == 4
    assert partition_count(_context()) == COMPOSE_STACK_SUPERNODES == 2


def test_partition_count_is_one_outside_local_dev(monkeypatch: pytest.MonkeyPatch):
    """A deployed trust's cohort is never split, so a guard reporting on it must not say it was.

    check_splits_are_populated appends "after partitioning a shared cohort N ways" for any N > 1;
    fed the compose-stack fallback on a real trust, an empty val split would blame a partition
    that never happened.
    """
    monkeypatch.setattr(identity, "FlipConstants", SimpleNamespace(LOCAL_DEV=False))
    assert partition_count(_context({"num-partitions": "4"}), 3) == 1
    assert partition_count(_context({"num-partitions": "4"})) == 1
    assert partition_count(_context()) == 1


def _cohort(n: int, column: str = "accession_id") -> pd.DataFrame:
    if column == "accession_id":
        return pd.DataFrame({column: [f"subject_{i}" for i in range(n)]})
    return pd.DataFrame({column: list(range(n))})


def test_partitions_are_disjoint_and_covering(monkeypatch: pytest.MonkeyPatch):
    """Every row lands in exactly one partition — the property the whole helper exists for."""
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    cohort = _cohort(40)
    parts = [partition_cohort(cohort, _context({"partition-id": str(i), "num-partitions": "2"})) for i in (0, 1)]
    seen = pd.concat(parts).accession_id.tolist()
    assert sorted(seen) == sorted(cohort.accession_id.tolist())
    assert not set(parts[0].accession_id) & set(parts[1].accession_id)


def test_string_keys_partition_stably_across_processes(monkeypatch: pytest.MonkeyPatch):
    """accession_id is a string, and Python's hash() is salted per interpreter.

    Two ClientApp processes using hash() would disagree about who owns a row, so partitions
    would overlap and lose data. The bucket must be a fixed function of the id.
    """
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    ctx = _context({"partition-id": "0", "num-partitions": "2"})
    first = partition_cohort(_cohort(40), ctx).accession_id.tolist()
    assert first == partition_cohort(_cohort(40), ctx).accession_id.tolist()
    assert first, "partition 0 should not be empty for 40 rows"


def test_numeric_keys_keep_the_modulo_convention(monkeypatch: pytest.MonkeyPatch):
    """person_id keeps `id % n`, matching the tabular tutorial and the trust loader's split."""
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    part = partition_cohort(_cohort(10, "person_id"), _context({"partition-id": "1", "num-partitions": "2"}))
    assert part.person_id.tolist() == [1, 3, 5, 7, 9]


def test_supernode_name_selects_the_same_partition_as_node_config(monkeypatch: pytest.MonkeyPatch):
    """The compose stack and the simulator must agree, or a cohort splits differently per runtime."""
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    by_config = partition_cohort(_cohort(20), _context({"partition-id": "0", "num-partitions": "2"}))
    monkeypatch.setenv("SUPERNODE_NAME", "Trust_1")
    by_env = partition_cohort(_cohort(20), _context({}), num_partitions=2)
    assert by_env.accession_id.tolist() == by_config.accession_id.tolist()


def test_single_partition_returns_the_cohort_unchanged(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    cohort = _cohort(5)
    assert partition_cohort(cohort, _context({"partition-id": "0", "num-partitions": "1"})) is cohort


def test_partitioning_is_skipped_entirely_outside_local_dev(monkeypatch: pytest.MonkeyPatch):
    """A deployed trust's data-access-api already serves it a disjoint cohort.

    Partitioning again would silently discard most of it, so the gate lives in the helper
    rather than being a contract every researcher's app has to remember.
    """
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    monkeypatch.setattr(identity, "FlipConstants", SimpleNamespace(LOCAL_DEV=False))
    cohort = _cohort(40)
    assert partition_cohort(cohort, _context({"partition-id": "0", "num-partitions": "2"})) is cohort


def test_unidentifiable_client_raises_rather_than_returning_everything(monkeypatch: pytest.MonkeyPatch):
    """Never silently hand one client the entire cohort.

    Returning the frame unchanged here would make every client train on all the data, and the
    run would look federated while not being so.
    """
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    with pytest.raises(RuntimeError, match="Cannot tell which of 2 sites"):
        partition_cohort(_cohort(4), _context({"num-partitions": "2"}))


def test_missing_key_column_raises_when_it_would_partition(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SUPERNODE_NAME", raising=False)
    with pytest.raises(RuntimeError, match="Cannot split a cohort 2 ways"):
        partition_cohort(pd.DataFrame({"other": [1, 2]}), _context({"partition-id": "0", "num-partitions": "2"}))


def test_populated_splits_pass_silently():
    check_splits_are_populated({"train": 3, "val": 1}, cohort_rows=5, client_name="site-1")


def test_empty_split_names_the_real_cause():
    """Flower would otherwise surface this as InconsistentMessageReplies, which says nothing."""
    with pytest.raises(ValueError, match="split val is empty"):
        check_splits_are_populated({"train": 2, "val": 0}, cohort_rows=3, client_name="site-1", num_partitions=2)


def test_message_mentions_partitioning_only_when_partitioned():
    with pytest.raises(ValueError, match="split val is empty") as partitioned:
        check_splits_are_populated({"val": 0}, cohort_rows=3, client_name="site-1", num_partitions=2)
    assert "partitioning a shared cohort 2 ways" in str(partitioned.value)
    with pytest.raises(ValueError, match="split val is empty") as whole:
        check_splits_are_populated({"val": 0}, cohort_rows=3, client_name="site-1")
    assert "partitioning" not in str(whole.value)


def _ids(count: int) -> list[str]:
    return [f"acc{i}" for i in range(count)]


def _members(splits: dict[str, str], name: str) -> set[str]:
    return {accession_id for accession_id, split in splits.items() if split == name}


def test_assign_splits_covers_the_cohort_with_exact_counts():
    """Every id gets exactly one split, and the counts are exactly int(fraction * n)."""
    splits = assign_splits(_ids(23), val_split=0.2, test_split=0.3)

    assert set(splits) == set(_ids(23))
    assert set(splits.values()) == {"train", "val", "test"}
    assert len(_members(splits, "test")) == int(0.3 * 23)
    assert len(_members(splits, "val")) == int(0.2 * 23)
    assert len(_members(splits, "train")) == 23 - int(0.3 * 23) - int(0.2 * 23)


def test_assign_splits_is_pinned_across_processes():
    """A known mapping: built-in hash() is salted per interpreter and would not reproduce this."""
    splits = assign_splits(_ids(10), val_split=0.2, test_split=0.2)

    assert _members(splits, "test") == {"acc0", "acc2"}
    assert _members(splits, "val") == {"acc3", "acc9"}


def test_assign_splits_ignores_order_duplicates_and_id_type():
    """One row per series, or a reordered dataframe, is the same cohort and so the same split."""
    reference = assign_splits(_ids(12), val_split=0.25, test_split=0.25)

    assert assign_splits(list(reversed(_ids(12))) + _ids(12), val_split=0.25, test_split=0.25) == reference
    assert assign_splits(pd.Series(_ids(12)), val_split=0.25, test_split=0.25) == reference
    assert set(assign_splits([101, 102, 103], val_split=0.0, test_split=0.0)) == {"101", "102", "103"}


def test_assign_splits_changes_with_the_seed():
    default = assign_splits(_ids(10), val_split=0.2, test_split=0.2)
    other = assign_splits(_ids(10), val_split=0.2, test_split=0.2, seed=7)

    assert _members(other, "test") == {"acc6", "acc8"}
    assert other != default


def test_assign_splits_without_fractions_is_all_train():
    assert set(assign_splits(_ids(5), val_split=0.0, test_split=0.0).values()) == {"train"}
    assert assign_splits([], val_split=0.2, test_split=0.2) == {}


@pytest.mark.parametrize(("val_split", "test_split"), [(0.5, 0.5), (0.8, 0.3), (-0.1, 0.2), (0.2, -0.1)])
def test_assign_splits_refuses_fractions_that_leave_no_training_set(val_split: float, test_split: float):
    with pytest.raises(ValueError, match="Invalid split configuration"):
        assign_splits(_ids(10), val_split=val_split, test_split=test_split)


def _run_context() -> SimpleNamespace:
    """A ClientApp Context as far as cohort_splits reads it: ``state`` is a mapping of records."""
    return SimpleNamespace(state={})


def _moved(before: dict[str, str], after: dict[str, str]) -> dict[str, tuple[str, str]]:
    return {key: (before[key], split) for key, split in after.items() if before[key] != split}


def test_a_shrinking_cohort_moves_cases_when_nothing_is_kept():
    """Why cohort_splits keeps the run's split: the counts follow the cohort's size."""
    cohort = pd.DataFrame({"accession_id": _ids(60)})

    moved = _moved(cohort_splits(cohort, 0.2, 0.2), cohort_splits(cohort.iloc[1:], 0.2, 0.2))

    assert ("val", "train") in moved.values()


@pytest.mark.parametrize("size", [10, 20, 60])
def test_cohort_splits_keeps_the_runs_split_when_the_cohort_shrinks(size: int):
    """Each round fetches the cohort again and an opt-out drops out of it: nobody else may move."""
    cohort = pd.DataFrame({"accession_id": _ids(size)})
    context = _run_context()
    first = cohort_splits(cohort, 0.2, 0.2, context=context)

    for dropped in range(size):
        later = cohort_splits(cohort.drop(index=dropped), 0.2, 0.2, context=context)
        assert set(later) == set(first) - {f"acc{dropped}"}
        assert _moved(first, later) == {}


def test_cohort_splits_state_is_a_flower_config_record():
    """What is kept must be storable in a real Context's state, not only in the stand-in."""
    from flwr.common import ConfigRecord, Context, RecordDict

    context = Context(run_id=1, node_id=1, node_config={}, state=RecordDict(), run_config={})
    first = cohort_splits(pd.DataFrame({"accession_id": _ids(10)}), 0.2, 0.2, context=context)

    assert isinstance(context.state[SPLITS_STATE_KEY], ConfigRecord)
    assert cohort_splits(pd.DataFrame({"accession_id": _ids(9)}), 0.2, 0.2, context=context) == {
        key: split for key, split in first.items() if key != "acc9"
    }


def test_cohort_splits_keeps_a_patients_studies_together():
    """Ten patients with three studies each: no patient has studies in two splits."""
    cohort = pd.DataFrame({"accession_id": _ids(30), "person_id": [index // 3 for index in range(30)]})

    splits = cohort_splits(cohort, 0.2, 0.3)

    per_patient = cohort.assign(split=cohort["accession_id"].map(splits)).groupby("person_id")["split"].nunique()
    assert (per_patient == 1).all()
    # The fractions are of patients: 3 test and 2 validation patients, three studies each.
    assert len(_members(splits, "test")) == 9
    assert len(_members(splits, "val")) == 6


def test_cohort_splits_places_a_study_without_a_patient_by_its_accession():
    """A NULL person_id turns the column to floats; the patients keep their unit when that row leaves."""
    cohort = pd.DataFrame({"accession_id": _ids(12), "person_id": [None, *range(1, 12)]})
    context = _run_context()

    first = cohort_splits(cohort, 0.25, 0.25, context=context)
    later = cohort_splits(cohort.iloc[1:].astype({"person_id": "int64"}), 0.25, 0.25, context=context)

    assert set(first) == set(_ids(12))
    assert _moved(first, later) == {}


def test_cohort_splits_ignores_rows_without_an_accession_and_repeated_rows():
    cohort = pd.DataFrame({"accession_id": ["a", "a", None, "b"], "person_id": [1, 1, 2, 3]})

    assert set(cohort_splits(cohort, 0.0, 0.0)) == {"a", "b"}


def test_cohort_splits_splits_again_for_other_fractions_or_another_cohort():
    """The kept split answers for one cohort and one configuration only."""
    context = _run_context()
    first = cohort_splits(pd.DataFrame({"accession_id": _ids(10)}), 0.2, 0.2, context=context)

    assert set(cohort_splits(pd.DataFrame({"accession_id": _ids(10)}), 0.0, 0.0, context=context).values()) == {"train"}
    cohort_splits(pd.DataFrame({"accession_id": _ids(10)}), 0.2, 0.2, context=context)
    other = cohort_splits(pd.DataFrame({"accession_id": [f"other{i}" for i in range(10)]}), 0.2, 0.2, context=context)
    assert len(_members(other, "test")) == 2
    assert len(first) == 10


def test_a_patient_the_kept_split_does_not_know_joins_training_and_moves_nobody():
    """A cohort that grows mid-run must not be split again: that would move test cases into training."""
    context = _run_context()
    first = cohort_splits(pd.DataFrame({"accession_id": _ids(20)}), 0.2, 0.2, context=context)

    grown = cohort_splits(pd.DataFrame({"accession_id": _ids(23)}), 0.2, 0.2, context=context)
    again = cohort_splits(pd.DataFrame({"accession_id": _ids(23)}), 0.2, 0.2, context=context)

    assert _moved(first, {key: grown[key] for key in first}) == {}
    assert {grown[key] for key in ("acc20", "acc21", "acc22")} == {"train"}
    assert again == grown


def test_an_accession_on_several_rows_follows_its_patient_whatever_the_row_order():
    """One row per series, one of them without a patient: the study still follows its patient."""
    rows = pd.DataFrame({"accession_id": ["a", "a", "b", *_ids(20)], "person_id": [None, 7, 7, *range(100, 120)]})

    assert cohort_splits(rows, 0.3, 0.3) == cohort_splits(rows.iloc[::-1], 0.3, 0.3)
    for seed in range(20):
        splits = cohort_splits(rows, 0.3, 0.3, seed=seed)
        assert splits["a"] == splits["b"]


def test_patients_who_share_an_accession_are_split_together():
    """X names patients 1 and 2, Y names patient 2: one unit, or patient 2 would sit in two splits."""
    rows = pd.DataFrame({"accession_id": ["X", "X", "Y", *_ids(20)], "person_id": [1, 2, 2, *range(100, 120)]})

    for seed in range(20):
        splits = cohort_splits(rows, 0.3, 0.3, seed=seed)
        assert splits["X"] == splits["Y"]


def test_a_known_accession_keeps_its_split_when_one_of_its_patients_leaves():
    """The kept split is per accession: losing the row that named its unit moves nothing."""
    rows = pd.DataFrame({"accession_id": ["X", "X", *_ids(40)], "person_id": [3, 99, *range(100, 140)]})
    context = _run_context()
    first = cohort_splits(rows, 0.3, 0.3, context=context)

    later = cohort_splits(rows.iloc[1:], 0.3, 0.3, context=context)

    assert _moved(first, later) == {}


def test_a_new_study_of_a_known_patient_joins_that_patients_split():
    rows = pd.DataFrame({"accession_id": _ids(40), "person_id": range(40)})
    context = _run_context()
    first = cohort_splits(rows, 0.3, 0.3, context=context)
    patient = int(next(iter(_members(first, "test"))).removeprefix("acc"))

    grown = pd.concat([rows, pd.DataFrame({"accession_id": ["new"], "person_id": [patient]})], ignore_index=True)

    assert cohort_splits(grown, 0.3, 0.3, context=context)["new"] == "test"


def test_numeric_accessions_keep_their_split_when_a_null_row_leaves():
    """A NULL accession turns the column to floats: 101.0 and 101 are one study."""
    rows = pd.DataFrame({"accession_id": [None, *range(100, 160)]})
    context = _run_context()
    first = cohort_splits(rows, 0.2, 0.2, context=context)

    later = cohort_splits(rows.iloc[1:].astype({"accession_id": "int64"}), 0.2, 0.2, context=context)

    assert set(first) == {str(number) for number in range(100, 160)}
    assert _moved(first, later) == {}


def test_the_kept_split_holds_no_id_as_such(tmp_path):
    store = tmp_path / "run-1.json"
    rows = pd.DataFrame({"accession_id": ["ACC-SECRET-1", "ACC-SECRET-2"], "person_id": [555001, 555002]})

    cohort_splits(rows, 0.0, 0.0, context=_run_context(), store=store)

    assert "SECRET" not in store.read_text()
    assert "555" not in store.read_text()


def test_the_split_survives_a_supernode_restart(tmp_path):
    """The SuperNode keeps context.state in memory: after a restart the split comes back from its file."""
    store = tmp_path / "splits" / "run-7.json"
    cohort = pd.DataFrame({"accession_id": _ids(60)})
    first = cohort_splits(cohort, 0.2, 0.2, context=_run_context(), store=store)

    restarted = _run_context()
    later = cohort_splits(cohort.iloc[1:], 0.2, 0.2, context=restarted, store=store)

    assert _moved(first, later) == {}
    assert SPLITS_STATE_KEY in restarted.state
    assert sorted(path.name for path in store.parent.iterdir()) == ["run-7.json"]


def test_an_unreadable_or_unwritable_split_file_is_not_fatal(tmp_path):
    broken = tmp_path / "run-1.json"
    broken.write_text("{not json")
    assert (
        len(cohort_splits(pd.DataFrame({"accession_id": _ids(10)}), 0.2, 0.2, context=_run_context(), store=broken))
        == 10
    )

    blocked = tmp_path / "a-file"
    blocked.write_text("")
    unwritable = blocked / "splits" / "run-2.json"
    assert (
        len(cohort_splits(pd.DataFrame({"accession_id": _ids(10)}), 0.2, 0.2, context=_run_context(), store=unwritable))
        == 10
    )


def test_old_runs_split_files_are_removed_when_a_new_one_is_written(tmp_path):
    import os
    import time

    old, recent = tmp_path / "run-1.json", tmp_path / "run-2.json"
    for path in (old, recent):
        path.write_text("{}")
    long_ago = time.time() - (identity.SPLITS_KEEP_DAYS + 1) * 86400
    os.utime(old, (long_ago, long_ago))

    cohort_splits(
        pd.DataFrame({"accession_id": _ids(4)}), 0.0, 0.0, context=_run_context(), store=tmp_path / "run-3.json"
    )

    assert sorted(path.name for path in tmp_path.iterdir()) == ["run-2.json", "run-3.json"]


def test_reading_a_split_back_marks_its_file_as_in_use(tmp_path):
    """A run longer than the clean-up age must not lose its file to another run's clean-up."""
    import os
    import time

    store = tmp_path / "run-1.json"
    cohort = pd.DataFrame({"accession_id": _ids(10)})
    cohort_splits(cohort, 0.2, 0.2, context=_run_context(), store=store)
    long_ago = time.time() - (identity.SPLITS_KEEP_DAYS + 1) * 86400
    os.utime(store, (long_ago, long_ago))

    cohort_splits(cohort, 0.2, 0.2, context=_run_context(), store=store)

    assert store.stat().st_mtime > long_ago + 86400


def test_split_messages_go_to_the_flwr_logger(tmp_path, caplog: pytest.LogCaptureFixture):
    """An FL client shows Flower's logger only: a read-back or a failed write must be on it."""
    import logging

    store = tmp_path / "run-1.json"
    cohort = pd.DataFrame({"accession_id": _ids(10)})
    cohort_splits(cohort, 0.2, 0.2, context=_run_context(), store=store)

    with caplog.at_level(logging.INFO, logger="flwr"):
        cohort_splits(cohort, 0.2, 0.2, context=_run_context(), store=store)
        cohort_splits(cohort, 0.2, 0.2, context=_run_context(), store=store / "run-2.json")

    by_logger = {record.name for record in caplog.records}
    assert by_logger == {"flwr"}
    assert "read back" in caplog.text
    assert "kept in memory only" in caplog.text


def test_splits_file_is_on_the_nets_images_slice_only_when_deployed(monkeypatch: pytest.MonkeyPatch):
    context = SimpleNamespace(state={}, run_id=42)
    monkeypatch.setattr(identity, "FlipConstants", SimpleNamespace(LOCAL_DEV=True, IMAGES_DIR="/data", NET_ID="net-1"))
    assert splits_file(context) is None

    monkeypatch.setattr(identity, "FlipConstants", SimpleNamespace(LOCAL_DEV=False, IMAGES_DIR="/data", NET_ID="net-1"))
    assert str(splits_file(context)) == "/data/net-1/splits/run-42.json"
    assert splits_file(_run_context()) is None
    assert splits_file(None) is None
