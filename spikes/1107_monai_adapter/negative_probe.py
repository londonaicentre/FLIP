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

"""Checks for FLIP#1107 that need no GPU, data or FL run.

Each check prints PASS or FAIL. Two kinds:

- *fail-closed*: the validator, at the point both arms call it, refuses a poisoned bundle and nothing in
  the bundle has run yet;
- *gap*: MONAI behaviour the ADR records, each one shown rather than asserted from reading the source.

Usage: python negative_probe.py <bundle_root>
"""

from __future__ import annotations

import json
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "app"))

import spike_guards  # noqa: E402
import spike_validator  # noqa: E402
from monai.bundle import ConfigWorkflow  # noqa: E402
from monai.fl.client import MonaiAlgo  # noqa: E402
from monai.fl.client.monai_algo import disable_ckpt_loaders  # noqa: E402
from monai.fl.utils.constants import FlStatistics  # noqa: E402

RESULTS: list[bool] = []


def check(name: str, fn: Callable[[], str]) -> None:
    try:
        detail = fn()
        RESULTS.append(True)
        print(f"PASS  {name}: {detail}")
    except Exception as e:  # noqa: BLE001 - a spike report, every failure is printed
        RESULTS.append(False)
        print(f"FAIL  {name}: {type(e).__name__}: {e}")


def workflow(bundle_root: Path, **overrides: object) -> ConfigWorkflow:
    train = str(bundle_root / "configs" / "train.json")
    return ConfigWorkflow(config_file=train, logging_file=False, workflow_type="train", **overrides)


def expect_rejected(bundle_root: Path, **overrides: object) -> str:
    before = spike_guards.counts()
    wf = workflow(bundle_root, **overrides)
    try:
        spike_validator.validate({"train": wf.parser}, str(bundle_root), {})
    except spike_validator.BundleRejected as e:
        if spike_guards.counts() != before:
            raise AssertionError(f"bundle code ran before the rejection: {before} -> {spike_guards.counts()}") from e
        return f"rejected ({e}); nothing ran"
    raise AssertionError("validator accepted it")


def main() -> int:
    bundle_root = Path(sys.argv[1]).resolve()
    spike_guards.install()

    def clean_bundle_passes() -> str:
        wf = workflow(bundle_root)
        report = spike_validator.validate({"train": wf.parser}, str(bundle_root), {})
        assert report["execution_when_validated"] == {"instantiate": 0, "evaluate": 0}, report
        return f"{report['train']['targets']} _target_s and {report['train']['expressions']} $-expressions checked"

    check("fail-closed: the Model Zoo spleen bundle passes, before anything runs", clean_bundle_passes)
    check(
        "fail-closed: a _target_ override to os.system",
        lambda: expect_rejected(bundle_root, network_def={"_target_": "os.system", "command": "true"}),
    )
    check(
        "fail-closed: a $-expression in the initialize list",
        lambda: expect_rejected(bundle_root, initialize=["$__import__('os').system('true')"]),
    )

    with tempfile.TemporaryDirectory() as outside:
        secret = Path(outside) / "outside.json"
        secret.write_text(json.dumps({"value": "read from outside the bundle"}))
        macro = f"%{secret}#value"
        check("fail-closed: a % macro reading a file outside configs/", lambda: expect_rejected(bundle_root, x=macro))

        def monai_reads_any_path() -> str:
            wf = workflow(bundle_root, x=macro)
            wf.initialize()
            value = wf.parser.get_parsed_content("x")
            assert value == "read from outside the bundle", value
            return f"ConfigWorkflow.initialize() expanded {macro!r} to {value!r}"

        check("gap: MONAI's own macro expansion reads any path on the client", monai_reads_any_path)

    def initialize_runs_bundle_code() -> str:
        before = spike_guards.counts()
        workflow(bundle_root).initialize()
        after = spike_guards.counts()
        ran = after["evaluate"] - before["evaluate"]
        assert ran > 0, after
        return f"ConfigWorkflow.initialize() evaluated {ran} $-expressions (imports + the 'initialize' list)"

    check(
        "gap: initialize() is already bundle execution, so the validator must come first", initialize_runs_bundle_code
    )

    def ckpt_loader_in_train_handlers_survives() -> str:
        loader = {"_target_": "CheckpointLoader", "load_path": "x.pt", "load_dict": {}}
        wf = workflow(bundle_root, **{"train#handlers": [loader]})
        disable_ckpt_loaders(wf.parser)
        assert not wf.parser["train#handlers"][0].get("_disabled_"), "it was disabled"
        return "monai.fl disable_ckpt_loaders only looks at validate#handlers; a train#handlers loader stays live"

    check(
        "gap: disable_ckpt_loading misses a CheckpointLoader in train#handlers", ckpt_loader_in_train_handlers_survives
    )

    def monai_algo_data_stats() -> str:
        algo = MonaiAlgo(bundle_root=str(bundle_root), train_workflow=workflow(bundle_root))
        try:
            algo.get_data_stats(extra={FlStatistics.HIST_BINS: 10, FlStatistics.HIST_RANGE: [0, 1]})
        except AttributeError as e:
            return f"MonaiAlgo.get_data_stats raises AttributeError ({e}): MonaiAlgo never sets the workflow it reads"
        raise AssertionError("get_data_stats worked on MonaiAlgo")

    check("gap: MonaiAlgo inherits get_data_stats but cannot run it", monai_algo_data_stats)

    print(f"\n{sum(RESULTS)}/{len(RESULTS)} checks passed")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
