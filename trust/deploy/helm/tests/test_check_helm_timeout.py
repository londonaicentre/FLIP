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

"""The deploy's HELM_TIMEOUT against the xnat-db dump hook's own ceiling (FLIP#2071).

The check reads the same values files the Makefile passes to helm, so what is pinned here is that it
finds `xnat.db.migrateDump.timeoutSeconds` through the nesting a values file really has, that a later
file wins, and that the chart's own default is what it assumes when nothing names the key.
"""

import importlib.util
import sys
from pathlib import Path

CHART_DIR = Path(__file__).resolve().parents[1]
MODULE = CHART_DIR / "scripts" / "check_helm_timeout.py"

_spec = importlib.util.spec_from_file_location("check_helm_timeout", MODULE)
assert _spec is not None
assert _spec.loader is not None
subject = importlib.util.module_from_spec(_spec)
sys.modules["check_helm_timeout"] = subject
_spec.loader.exec_module(subject)

VALUES = CHART_DIR / "values.yaml"


def _values(tmp_path: Path, body: str) -> str:
    path = tmp_path / "values.yaml"
    path.write_text(body, encoding="utf-8")
    return str(path)


def test_the_chart_defaults_need_more_than_helm_s_own_five_minutes():
    """1800 s of hook + 300 s of Job allowance + 180 s of pulls: helm's default 5m is nowhere near."""
    assert subject.main(["--helm-timeout", "5m", "--values", str(VALUES)]) == 1
    assert subject.main(["--helm-timeout", "30m", "--values", str(VALUES)]) == 1
    assert subject.main(["--helm-timeout", "45m", "--values", str(VALUES)]) == 0


def test_a_raised_hook_timeout_raises_what_helm_needs(tmp_path):
    raised = _values(tmp_path, "xnat:\n  db:\n    migrateDump:\n      timeoutSeconds: 3600\n")
    assert subject.main(["--helm-timeout", "45m", "--values", raised]) == 1
    assert subject.main(["--helm-timeout", "70m", "--values", raised]) == 0


def test_a_later_file_wins(tmp_path):
    """The Makefile passes values.yaml, then the per-trust override: the override is what helm renders."""
    base = _values(tmp_path, "xnat:\n  db:\n    migrateDump:\n      timeoutSeconds: 600\n")
    override = tmp_path / "k8s-trust-GSTT.yaml"
    override.write_text("xnat:\n  db:\n    migrateDump:\n      timeoutSeconds: 3000\n", encoding="utf-8")
    assert subject.main(["--helm-timeout", "30m", "--values", base]) == 0
    assert subject.main(["--helm-timeout", "30m", "--values", base, "--values", str(override)]) == 1


def test_a_trust_without_the_hook_passes_at_any_timeout(tmp_path):
    off = _values(tmp_path, "xnat:\n  enabled: false\n")
    assert subject.main(["--helm-timeout", "1m", "--values", off]) == 0
    disabled = _values(tmp_path, "xnat:\n  db:\n    migrateDump:\n      enabled: false\n")
    assert subject.main(["--helm-timeout", "1m", "--values", disabled]) == 0


def test_a_duration_that_helm_would_reject_is_named(tmp_path):
    assert subject.main(["--helm-timeout", "half an hour", "--values", str(VALUES)]) == 1


def test_durations_are_read_the_way_helm_reads_them():
    assert subject.seconds("1800") == 1800
    assert subject.seconds("1800s") == 1800
    assert subject.seconds("30m") == 1800
    assert subject.seconds("1h30m") == 5400
    assert subject.seconds("1h") == 3600
    assert subject.seconds("1.5m") == 90
    assert subject.seconds("") is None
    assert subject.seconds("soon") is None


def test_the_makefile_runs_it_before_a_deploy():
    """preflight is what every deploy and upgrade passes through; a check nobody calls is decoration."""
    makefile = (CHART_DIR / "Makefile").read_text(encoding="utf-8")
    preflight = makefile.split("\npreflight:", 1)[1].split("\n\n", 1)[0]
    assert "scripts/check_helm_timeout.py" in preflight
    assert "--helm-timeout" in preflight
