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

"""A half-loaded DICOM vocabulary can be reloaded (FLIP#1190 review).

``load_dicom_vocab`` decides "already loaded" on one scaffolding concept, and that concept is
committed before the concepts and relationships it precedes. A run killed in between therefore
leaves a database that reports itself loaded while holding an incomplete vocabulary, and every
later run skips straight past it. ``FORCE_DICOM_VOCAB=1`` is the way back on every path that seeds OMOP.
"""

from pathlib import Path

TRUST = Path(__file__).resolve().parents[3]


def test_the_seed_procedure_honours_the_variable():
    """The one procedure every path runs: without this none of them can reach --force."""
    script = (TRUST / "seed_trust.sh").read_text()
    assert '[ "${FORCE_DICOM_VOCAB:-}" = "1" ] && mode=--force' in script
    assert 'load_dicom_vocab --vocab-dir "${vocab}" "${mode}"' in script


def test_prepare_omop_forwards_the_variable():
    assert "-e FORCE_DICOM_VOCAB=$(FORCE_DICOM_VOCAB)" in (TRUST / "Makefile").read_text()
