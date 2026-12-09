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

"""Which site a Flower ClientApp is, and which slice of a shared dev cohort is its own.

A FLIP Flower app has to answer "which site am I?" in three settings, and the answer must not
require the researcher to edit their app between them:

* **Deployed on FLIP** — the SuperNode container carries ``SUPERNODE_NAME=Trust_1``. The name is
  used only for logging: each trust's data-access-api already serves a disjoint cohort.
* **The local compose stack** (``fl-services/flower``) — same env var, and the name additionally
  selects a partition of the shared dev CSV.
* **The flwr simulator** — no container, so no env var. Flower instead populates
  ``context.node_config`` with ``partition-id`` / ``num-partitions``
  (``flwr.simulation.ray_transport.ray_client_proxy``), the same keys a deployed SuperNode accepts
  via ``--node-config 'partition-id=0 num-partitions=2'``. Flower's own generated ClientApp reads
  ``context.node_config.get("partition-id", ...)``, so this is the framework's intended mechanism
  rather than a simulator special case.

Consulting both sources is what lets one app run unchanged in all three.

Only ``node_config`` is touched, so the ``Context`` type sits behind a ``TYPE_CHECKING`` guard; ``flwr``
itself comes with the ``flower`` extra, which importing ``flip.flower`` requires.

Messages go to Flower's own logger (``flwr.common.logger.log``), as the apps' do: an FL client shows that
logger and no other, so a message sent anywhere else is lost.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable
from logging import WARNING
from typing import TYPE_CHECKING, Any

import pandas as pd
from flwr.common.logger import log

from flip.constants.flip_constants import FlipConstants

if TYPE_CHECKING:  # pragma: no cover - typing only
    from flwr.common import Context

PARTITION_ID_KEY = "partition-id"
NUM_PARTITIONS_KEY = "num-partitions"
UNKNOWN_CLIENT = "unknown_client"
# Cohort columns tried in order when no key column is named.
DEFAULT_KEY_COLUMNS = ("person_id", "accession_id")
# The fallback partition count, reached only on the local compose stack (fl-services/flower): its
# compose files run exactly this many SuperNodes (Trust_1, Trust_2) off one shared CSV and pass no
# --node-config, so nothing else tells a ClientApp the site count. Deliberately NOT the tutorial's
# flip-min-clients — that is a quorum, not a site count. A tutorial declaring 1 would hand the whole
# CSV to both SuperNodes (partition_cohort does not split at <= 1), the silent non-federation it
# exists to prevent; one declaring 3 never starts a round. The simulator cannot drift from this:
# sim-tutorial.sh derives its site count from flip-min-clients and passes it as num-partitions.
# A compose stack running a different number of SuperNodes must say so the same way —
# --node-config 'partition-id=<i> num-partitions=<N>' on each — rather than edit this value.
COMPOSE_STACK_SUPERNODES = 2


def client_identity(context: Context) -> str:
    """Resolve this client's site name identically in simulation and deployment.

    Args:
        context (Context): The Flower ``Context``; only ``node_config`` is read.

    Returns:
        str: ``SUPERNODE_NAME`` when set (deployed and compose-stack runs), otherwise a
        ``site-<n>`` name derived from ``node_config``'s ``partition-id`` (simulator runs, and any
        SuperNode started with ``--node-config``), otherwise ``"unknown_client"``.
    """
    supernode_name = os.getenv("SUPERNODE_NAME")
    if supernode_name:
        return supernode_name

    # Simulation writes these as strings; --node-config parses them as ints. Accept either.
    partition_id = getattr(context, "node_config", {}).get(PARTITION_ID_KEY)
    if partition_id is not None:
        return f"site-{int(partition_id) + 1}"

    return UNKNOWN_CLIENT


def partition_count(context: Context, num_partitions: int | None = None) -> int:
    """How many partitions a shared dev cohort is split into for this run.

    Single source for the count, so a caller reporting on a split cannot disagree with the
    split :func:`partition_cohort` actually performed — including outside ``LOCAL_DEV``, where
    no split happens and a failure message must not claim one did.

    Args:
        context (Context): The Flower ``Context``; only ``node_config`` is read.
        num_partitions (int | None): An explicit override, returned as-is when given under
            ``LOCAL_DEV`` — the same condition under which :func:`partition_cohort` honours it.

    Returns:
        int: 1 outside ``LOCAL_DEV`` (a deployed trust's cohort is never partitioned). Otherwise
        ``num_partitions`` if given, else ``node_config``'s ``num-partitions``, else
        :data:`COMPOSE_STACK_SUPERNODES`.
    """
    if not FlipConstants.LOCAL_DEV:
        return 1
    if num_partitions is not None:
        return num_partitions
    declared = getattr(context, "node_config", {}).get(NUM_PARTITIONS_KEY)
    return int(declared) if declared is not None else COMPOSE_STACK_SUPERNODES


def _partition_index(context: Context, num_partitions: int) -> int | None:
    """This client's 0-based partition index, derived from :func:`client_identity`'s name.

    Deriving it from the resolved name rather than re-reading the two sources keeps one
    precedence rule: were these to disagree, the logged site name and the data slice would
    come from different places.

    Args:
        context (Context): The Flower ``Context``; only ``node_config`` is read.
        num_partitions (int): Number of partitions the cohort is being split into.

    Returns:
        int | None: The index, or ``None`` when neither source identifies this client.
    """
    # "Trust_1", "site-1" and "supernode-1" all mean the first partition.
    match = re.search(r"(\d+)\s*$", client_identity(context))
    return (int(match.group(1)) - 1) % num_partitions if match else None


def partition_cohort(
    dataframe: pd.DataFrame,
    context: Context,
    num_partitions: int | None = None,
    key_column: str | None = None,
) -> pd.DataFrame:
    """Slice a shared LOCAL_DEV cohort into this client's disjoint partition.

    Outside ``LOCAL_DEV`` this returns the cohort untouched: a deployed trust's data-access-api
    already serves that trust its own rows, and partitioning again would silently discard most
    of them. The check lives here rather than in each caller because forgetting it is silent and
    severe — a real trust would train on half its cohort and report plausible metrics.

    Needed because a shared dev cohort reaches every client identically: the simulator runs all
    ClientApps in one process against one ``DEV_DATAFRAME`` / ``DEV_IMAGES_DIR``, and the compose
    stack hands each SuperNode the same CSV. Only the *images* are split there, by each
    SuperNode's own ``net-N`` mount — which one process has no equivalent of.

    Args:
        dataframe (pd.DataFrame): The shared cohort.
        context (Context): The Flower ``Context``, for this client's partition index.
        num_partitions (int | None): How many partitions; see :func:`partition_count` for
            the default.
        key_column (str | None): Column to partition on. Defaults to the first of
            ``person_id`` / ``accession_id`` present.

    Returns:
        pd.DataFrame: This client's rows, index reset — or the input unchanged when not in
        ``LOCAL_DEV`` or when there is only one partition.

    Raises:
        RuntimeError: If the cohort must be split but this client cannot be identified, or no
            key column is present. Returning everything there would hand *every* client the
            whole cohort — a run that trains happily and reports plausible metrics while not
            being federated at all.
    """
    if not FlipConstants.LOCAL_DEV:
        return dataframe

    num_partitions = partition_count(context, num_partitions)
    if num_partitions <= 1:
        return dataframe

    if key_column is None:
        key_column = next((c for c in DEFAULT_KEY_COLUMNS if c in dataframe.columns), None)
    if key_column is None:
        raise RuntimeError(
            f"Cannot split a cohort {num_partitions} ways: none of {list(DEFAULT_KEY_COLUMNS)} is "
            f"a column (found {list(dataframe.columns)}). Pass key_column= to name the column to "
            "partition on."
        )

    index = _partition_index(context, num_partitions)
    if index is None:
        raise RuntimeError(
            f"Cannot tell which of {num_partitions} sites this client is: neither the "
            f"SUPERNODE_NAME environment variable nor node_config's {PARTITION_ID_KEY!r} is set. "
            "Refusing to continue, because handing every client the whole cohort would look "
            "federated without being so. Set SUPERNODE_NAME, or start the SuperNode with "
            "--node-config 'partition-id=<n> num-partitions=<N>', or run under the flwr simulator."
        )

    keys = dataframe[key_column]
    numeric = pd.to_numeric(keys, errors="coerce")
    if not numeric.isna().any():
        # Numeric ids keep the modulo convention the tabular tutorial and the trust loader use,
        # so a cohort splits the same way however it is partitioned.
        buckets = numeric.astype("int64") % num_partitions
    else:
        # Non-numeric ids (accession_id is a string) need a hash that is stable ACROSS PROCESSES.
        # Python's built-in hash() is salted per interpreter, so two ClientApp processes would
        # disagree and the partitions would overlap and lose rows.
        buckets = keys.astype(str).map(
            lambda value: int.from_bytes(hashlib.sha256(value.encode()).digest(), "big") % num_partitions
        )
    return dataframe[buckets == index].reset_index(drop=True)


SPLIT_NAMES = ("train", "val", "test")
# Where cohort_splits keeps a run's split in the ClientApp's context.state.
SPLITS_STATE_KEY = "flip-splits"


def _rank(split_id: str, seed: int) -> str:
    """Where an id falls in the order a split is sliced from: a hash of ``seed:id``.

    Not Python's built-in ``hash()``, which is salted per interpreter and would rank differently in
    ``train()`` and in ``evaluate()`` whenever they run in different processes.
    """
    return hashlib.sha256(f"{seed}:{split_id}".encode()).hexdigest()


def assign_splits(
    accession_ids: Iterable[object],
    val_split: float,
    test_split: float,
    seed: int = 42,
) -> dict[str, str]:
    """Give every accession of a cohort its train / val / test split, before anything is fetched.

    The split is a function of the cohort and the seed alone. Ids are ranked by a hash of
    ``seed:id`` and sliced, so a datalist built from this map keeps every case in its split when
    some other accession fails to fetch in one call and not the next (FLIP#1407). Splitting the
    cases that *survived* a fetch does not have that property: one timeout reorders the rest, and a
    test case can be trained on.

    Ranking, rather than an independent bucket per id, keeps the counts exact
    (``int(fraction * n)``), which a site holding a handful of cases needs for every split to be
    populated. The price is that the counts follow the cohort's size: when an id leaves the cohort
    the boundaries shift, and removing one id can move a test case into validation and up to two
    validation cases into training. :func:`cohort_splits` therefore keeps the first call's
    boundaries for the rest of the run.

    Args:
        accession_ids: The ids to split: accessions, or patients when a patient's studies must stay
            together. Duplicates and order do not matter; each id is compared as ``str``.
        val_split: Validation fraction, ``0 <= val_split``.
        test_split: Test fraction, ``0 <= test_split`` and ``val_split + test_split < 1``.
        seed: Changes the ranking, so a different seed is a different split.

    Returns:
        dict[str, str]: ``str(id)`` to ``"train"``, ``"val"`` or ``"test"``.

    Raises:
        ValueError: If the fractions are negative or leave nothing for training.
    """
    if val_split < 0 or test_split < 0 or val_split + test_split >= 1.0:
        raise ValueError(
            "Invalid split configuration: val_split and test_split must be >= 0 and "
            f"val_split + test_split must be < 1.0 (got val_split={val_split!r}, test_split={test_split!r})"
        )
    ranked = sorted({str(accession_id) for accession_id in accession_ids}, key=lambda split_id: _rank(split_id, seed))
    n_test = int(test_split * len(ranked))
    n_val = int(val_split * len(ranked))
    splits = dict.fromkeys(ranked, "train")
    splits.update(dict.fromkeys(ranked[:n_test], "test"))
    splits.update(dict.fromkeys(ranked[n_test : n_test + n_val], "val"))
    return splits


def accession_key(value: object) -> str:
    """A cohort id as text, as :func:`cohort_splits` keys it.

    ``12`` and ``12.0`` are one id: a NULL elsewhere in the column turns it to floats, and the id
    must not change when that row leaves the cohort.

    Args:
        value: An ``accession_id`` or ``person_id`` cell.

    Returns:
        str: The id as text, an integer-valued float written as the integer.
    """
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def _split_units(rows: pd.DataFrame) -> dict[str, str]:
    """Each accession's split unit: its patient, or the accession itself where it has none.

    The prefix keeps a patient id and an accession id apart. An accession listed under several
    patients goes with the smallest id, so row order does not matter.

    Args:
        rows: The cohort's rows that have an ``accession_id``.

    Returns:
        dict[str, str]: Accession id (as text) to the name of its unit.
    """
    persons = rows["person_id"] if "person_id" in rows.columns else [None] * len(rows)
    patient_of: dict[str, str] = {}
    units: dict[str, str] = {}
    for accession_id, person_id in zip(rows["accession_id"], persons, strict=True):
        accession = accession_key(accession_id)
        units.setdefault(accession, f"accession:{accession}")
        if not pd.isna(person_id):
            patient_of[accession] = min(accession_key(person_id), patient_of.get(accession, accession_key(person_id)))
            units[accession] = f"person:{patient_of[accession]}"
    return units


def cohort_splits(
    dataframe: pd.DataFrame,
    val_split: float,
    test_split: float,
    seed: int = 42,
    context: Context | None = None,
) -> dict[str, str]:
    """Give every accession of a site's cohort its split, by patient, and keep it for the whole run.

    Two things :func:`assign_splits` alone does not give:

    - **Patients, not studies.** Accessions are grouped by ``person_id`` where the cohort has one, so
      one patient's studies never sit on both sides of a split; an accession with no patient is
      placed on its own. The fractions are then fractions of patients.
    - **One split per run.** A ClientApp fetches its cohort again on every round and once more to
      evaluate, and the cohort can shrink in between (a patient opting out drops out of the next
      fetch). Splitting the smaller cohort afresh would move validation cases into training. With
      ``context``, the first call's two boundaries are kept: the rank of its last test patient and
      of its last validation patient. Every later call places a patient by its own rank against
      them, so a patient who leaves is dropped, one who joins is placed, and no other moves.

    The boundaries are kept in ``context.state``, which Flower holds per node for the run (the
    SuperNode between messages, the simulator per simulated node) and in memory. After a SuperNode
    restart they are taken again from the cohort as it stands: the same split if the cohort has not
    changed since the run began, and otherwise one that can differ by the cases :func:`assign_splits`
    names.

    The kept boundaries are taken again when the fractions or the seed differ from the ones they
    were made with. A run therefore keeps one split: an app that splits one cohort two ways has
    neither kept, and a second cohort is placed against the first one's boundaries.

    Args:
        dataframe: The site's cohort; needs ``accession_id``. Rows with no accession id are ignored.
        val_split: Validation fraction, as :func:`assign_splits`.
        test_split: Test fraction, as :func:`assign_splits`.
        seed: As :func:`assign_splits`.
        context: The ClientApp ``Context``. None splits the cohort as it stands, keeping nothing.

    Returns:
        dict[str, str]: Accession id, as text, to ``"train"``, ``"val"`` or ``"test"``. An
        integer-valued float id is keyed as the integer (``"12"``, not ``"12.0"``): look an id up with
        :func:`accession_key`.

    Raises:
        ValueError: If the fractions are negative or leave nothing for training.
    """
    unit_of = _split_units(dataframe[dataframe["accession_id"].notna()])
    made_with = {"val-split": float(val_split), "test-split": float(test_split), "seed": int(seed)}

    kept: dict[str, Any] | None = None
    if context is not None and SPLITS_STATE_KEY in context.state:
        kept = dict(context.state[SPLITS_STATE_KEY])
        if any(kept[key] != value for key, value in made_with.items()):
            log(WARNING, "The run's kept split was made with other fractions or another seed; splitting again.")
            kept = None
    if kept is None:
        split_of_unit = assign_splits(set(unit_of.values()), val_split, test_split, seed=seed)
        kept = dict(made_with)
        for name in ("test", "val"):
            # An empty split's boundary sorts below every rank, so nothing is placed in it.
            kept[f"{name}-cutoff"] = max(
                (_rank(unit, seed) for unit, split in split_of_unit.items() if split == name), default=""
            )
        if context is not None and unit_of:
            from flwr.common import ConfigRecord

            context.state[SPLITS_STATE_KEY] = ConfigRecord(kept)

    def split_of(unit: str) -> str:
        rank = _rank(unit, seed)
        if rank <= kept["test-cutoff"]:
            return "test"
        return "val" if rank <= kept["val-cutoff"] else "train"

    return {accession_id: split_of(unit) for accession_id, unit in unit_of.items()}


def check_splits_are_populated(
    splits: dict[str, int],
    cohort_rows: int,
    client_name: str,
    num_partitions: int | None = None,
) -> None:
    """Fail with the actual cause when a site's cohort is too small to split.

    An empty split does not crash where it happens. The client trains, then returns a metric
    record missing the keys the empty pass could not produce, and Flower rejects the round with
    ``InconsistentMessageReplies`` raised deep inside the strategy — which says nothing about
    cohort size.

    Args:
        splits (dict[str, int]): Split name to row count, e.g. ``{"train": 2, "val": 0}``.
        cohort_rows (int): Rows this client holds after any partitioning.
        client_name (str): This client's site name, for the message.
        num_partitions (int | None): Partitions the shared cohort was split into, if it was.

    Raises:
        ValueError: If any split is empty.
    """
    empty = [name for name, count in splits.items() if count <= 0]
    if not empty:
        return
    detail = ", ".join(f"{name}={count}" for name, count in splits.items())
    partitioned = (
        f" after partitioning a shared cohort {num_partitions} ways" if num_partitions and num_partitions > 1 else ""
    )
    raise ValueError(
        f"{client_name}: split {', '.join(empty)} is empty ({detail}) from {cohort_rows} row(s)"
        f"{partitioned}. The cohort is too small to split this many ways (by patient), or every study of "
        "that split was skipped (see the skipped accessions logged before this) — download more "
        "cases, or reduce the number of sites. Left alone this surfaces much later as Flower's "
        "InconsistentMessageReplies, which does not name the cause."
    )
