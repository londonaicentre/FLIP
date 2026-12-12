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

"""Check the probe reports both SimEnv runs wrote, and print what each arm did per round.

Usage: python check_reports.py <run_dir> [--num_rounds 2] [--n_clients 2]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def check_arm(run_dir: Path, arm: str, num_rounds: int, n_clients: int) -> list[str]:
    problems: list[str] = []
    reports = sorted((run_dir / arm / "reports").glob(f"{arm}_site-*.json"))
    if len(reports) != n_clients:
        return [f"{arm}: {len(reports)} site reports, expected {n_clients}"]
    for path in reports:
        r = json.loads(path.read_text())
        site = r["site"]
        v = r["validation"]
        if v["execution_when_validated"] != {"instantiate": 0, "evaluate": 0}:
            problems.append(f"{arm}/{site}: bundle code ran before validation: {v['execution_when_validated']}")
        if not (v["train"]["overrides_seen"] and v["eval"]["overrides_seen"]):
            problems.append(f"{arm}/{site}: validator did not see FLIP's overrides")
        if not v["eval"]["checkpoint_loaders_seen"]:
            problems.append(f"{arm}/{site}: validator did not see evaluate.json merged in")
        if not (v["train"]["trainer_seen"] and v["eval"]["trainer_seen"]):
            problems.append(f"{arm}/{site}: validator did not see train.json")
        if r["network_events"]:
            problems.append(f"{arm}/{site}: outbound network: {r['network_events']}")
        unsafe = [e for e in r["torch_loads"] if e["weights_only"] is False]
        if unsafe:
            problems.append(f"{arm}/{site}: torch.load without weights_only: {unsafe}")
        trained = [x for x in r.get("rounds", []) if x["round"] != "final"]
        if len(trained) != num_rounds or not any(x["round"] == "final" for x in r.get("rounds", [])):
            problems.append(f"{arm}/{site}: {len(trained)} train rounds (expected {num_rounds}) or no final evaluation")
        print(f"\n{arm} {site}")
        print(f"  executed by initialize(): {r['execution_after_initialize']}")
        print(f"  ids changed after validation: {r['drift_after_initialize']}")
        print(f"  torch.load calls: {len(r['torch_loads'])}  outbound network attempts: {len(r['network_events'])}")
        for x in r.get("rounds", []):
            print(f"  round {x['round']}: " + ", ".join(f"{k}={v}" for k, v in x.items() if k != "round"))

    egress = run_dir / arm / "reports" / "egress.jsonl"
    entries = [json.loads(line) for line in egress.read_text().splitlines()] if egress.exists() else []
    train = [e for e in entries if e["task"] == "train" or (e["task"] is None and e["data_kind"] != "METRICS")]
    if len(train) != num_rounds * n_clients:
        problems.append(f"{arm}: egress probe saw {len(train)} train results, expected {num_rounds * n_clients}")
    if any("NUM_STEPS_CURRENT_ROUND" not in e["meta"] or "flip_stage" not in e["meta"] for e in train):
        problems.append(f"{arm}: a train result left without NUM_STEPS_CURRENT_ROUND / flip_stage in dxo.meta")
    if train:
        print(f"  dxo.meta keys leaving a site on train: {sorted(train[0]['meta'])} ({train[0]['data_kind']})")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--num_rounds", type=int, default=2)
    parser.add_argument("--n_clients", type=int, default=2)
    args = parser.parse_args()
    problems = [p for arm in ("arm_a", "arm_b") for p in check_arm(args.run_dir, arm, args.num_rounds, args.n_clients)]
    print()
    for p in problems:
        print(f"FAIL  {p}")
    print("all probe checks passed" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
