<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

# FLIP#1107 adapter spike

Throwaway code that measures the two candidate shapes for the MONAI bundle adapter. The decision it supports is
[ADR-0006](../../docs/adr/0006-monai-bundle-adapter-client-api-monaialgo.md). Neither arm is production code: the
adapter itself is FLIP#1108.

- **Arm A** (`app/arm_a_client.py`): a FLIP-owned round loop that drives `monai.bundle.ConfigWorkflow` directly.
- **Arm B** (`app/arm_b_client.py`): the NVFLARE Client API plus `monai.fl.client.MonaiAlgo`, after NVFLARE's
  `examples/advanced/monai/spleen_ct_segmentation/job_fedavg/client.py` (2.9.1).

Both arms train the Model Zoo `spleen_ct_segmentation` bundle unchanged, under `FlipFedAvgRecipe` in SimEnv (two
sites, disjoint MSD Task09 cases). They share the overrides, the validator stand-in (`app/spike_validator.py`) and
the probes (`app/spike_guards.py`, `app/egress_probe.py`), so the only difference between them is the client script.

## Running it

```bash
make fetch-bundle      # once: Model Zoo spleen bundle into fl-tutorials/data/monai_bundles/
make probe-negative    # seconds, no GPU: a poisoned bundle is refused before anything runs, plus MONAI gaps
make run-a run-b       # one SimEnv run per arm (GPU; NUM_ROUNDS=2 N_CLIENTS=2 by default)
make check             # both arms' probe reports
make measure           # adapter lines of code and the MONAI API each arm touches
```

In a worktree, point `DATA_DIR` at a checkout whose `fl-tutorials/data/` holds the bundle and `Task09_Spleen`
(`make -C fl-tutorials download-spleen-data`).

The Makefile adds `pytorch-ignite` (MONAI's engines) and `tensorboard` (the bundle's TensorBoard handler) with `uv run
--with`, because `flip-utils` locks neither. The ADR covers what this means for the `fl-base` image.
