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
"""A Helm trust gets the dashboards a Compose trust gets, and logs labelled the way they query them."""

import hashlib
import json
from pathlib import Path

import pytest
from test_fl_workload_network_render import _docs

CHART = Path(__file__).parents[2]
COMPOSE_DASHBOARDS = CHART.parents[1] / "observability" / "grafana" / "provisioning" / "dashboards"
DASHBOARDS = ("trust-apis", "node-overview", "node-activity")


@pytest.mark.parametrize("name", DASHBOARDS)
def test_the_chart_ships_the_compose_dashboard(name):
    configmap = next(d for d in _docs() if d["metadata"]["name"].endswith("-grafana-dashboards"))
    compose = json.loads((COMPOSE_DASHBOARDS / f"{name}.json").read_text())
    assert json.loads(configmap["data"][f"{name}.json"]) == compose


def test_no_compose_dashboard_is_missing_from_the_chart():
    assert {p.stem for p in COMPOSE_DASHBOARDS.glob("*.json")} == set(DASHBOARDS)


def test_dashboard_uids_are_distinct():
    uids = [json.loads((COMPOSE_DASHBOARDS / f"{name}.json").read_text())["uid"] for name in DASHBOARDS]
    assert len(set(uids)) == len(uids)


def test_alloy_labels_pod_logs_and_unwraps_the_runtime_line():
    """The dashboards select on `service`, and on `api` / `event` from the JSON line."""
    config = (CHART / "config" / "alloy-config.alloy").read_text()
    assert "targets = local.file_match.pod_logs.targets" in config
    assert "targets    = discovery.relabel.k8s_logs.output" in config
    assert "stage.cri {}" in config


def test_a_changed_alloy_config_restarts_alloy():
    alloy = next(d for d in _docs() if d["kind"] == "DaemonSet" and d["metadata"]["name"].endswith("-alloy"))
    config = (CHART / "config" / "alloy-config.alloy").read_bytes()
    assert alloy["spec"]["template"]["metadata"]["annotations"]["checksum/config"] == hashlib.sha256(config).hexdigest()
