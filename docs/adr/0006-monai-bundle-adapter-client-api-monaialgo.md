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

# The MONAI bundle adapter is the NVFLARE Client API driving `MonaiAlgo`, over workflows FLIP builds and validates first

The adapter that trains a MONAI bundle on FLIP (FLIP#1108) is a Client API script that hands each
round to `monai.fl.client.MonaiAlgo` (`evaluate`, `train`, `get_weights`), as in NVFLARE's own
`examples/advanced/monai/spleen_ct_segmentation/job_fedavg/client.py`. One thing differs from that
example. FLIP constructs the two `ConfigWorkflow`s itself (train, and train + evaluate), runs the seal
analyser's checks on their merged configs, and only then passes them to `MonaiAlgo` through its public
`train_workflow` / `eval_workflow` arguments. Nothing in the bundle has run before that check returns.

This was settled by the FLIP#1107 spike. Its exit criteria were written before it ran and revised on
2026-10-21 after review by Holger Roth:
- fewest adapter lines;
- fewest MONAI-internal APIs touched;
- least round-management logic for FLIP to own;
- the gaps in `MonaiAlgo`, each marked upstream-fixable or structural.

Both arms trained the Model Zoo `spleen_ct_segmentation` bundle (v0.6.2, unchanged, no `.py`) under
`FlipFedAvgRecipe` in SimEnv: two sites, two rounds, disjoint MSD Task09 cases. Both completed. The code
and the probes are kept off `develop`, at the tag
[`spike/1107-monai-adapter`](https://github.com/londonaicentre/FLIP/tree/spike/1107-monai-adapter/spikes/1107_monai_adapter).
Check out the tag and run `make -C spikes/1107_monai_adapter run-a run-b check measure` to reproduce the numbers.

## What the spike measured

| Criterion | A: FLIP loop over `ConfigWorkflow` | B: Client API + `MonaiAlgo` |
|---|---|---|
| Adapter logical lines (no comments, docstrings, imports or probes) | 45 | **28** |
| MONAI API touched | `ConfigWorkflow`, its `parser`, and the ignite engines' `network` and `state.{epoch, iteration, max_epochs, metrics}` | **`MonaiAlgo`, `ExchangeObject`, `ExtraItems`, `FlStatistics`: public `monai.fl`** |
| Round management FLIP owns | disabling checkpoint loaders; loading global weights into two networks; resuming the engine by bumping `max_epochs`; counting steps; the weight diff; reading metrics; finalizing | **converting `ExchangeObject` to `FLModel` (tensors to numpy) and two `meta` keys** |
| Bundle code run before the validator returned | 0 | 0 |
| Config ids changed between validation and execution | `validate#handlers#0#_disabled_` | that, plus `bundle_root` and `train#trainer#max_epochs` (set by `MonaiAlgo`) |
| `torch.load` calls on the client / outbound connections | 0 / 0 | 0 / 0 |
| `$`-expressions evaluated by `initialize()` | 23 | 31: `MonaiAlgo` initializes each workflow twice |

B wins on every criterion that discriminates. The validator, the offline run and the egress slot work
the same in both arms, because both build the workflows themselves. So the governance questions don't
favour either shape. Building the workflows in FLIP is what makes them work, not the choice of A or B.

## The governance hooks

- **Validation before execution.** `ConfigWorkflow.__init__` reads the config files and applies the
  overrides without evaluating anything. `initialize()` is where bundle code first runs: it evaluates the
  `$import`s and the bundle's own `initialize` list (`set_determinism` here). So the validator goes
  between the two, on `workflow.parser`. It receives each workflow's merged config (train, evaluate and
  FLIP's overrides): the spike checked all three were present. The spike also counted every
  `ConfigComponent.instantiate` and `ConfigExpression.evaluate` per client thread: both were 0 when the
  validator returned. A poisoned `_target_`, a `$__import__` expression and a `%` macro pointing outside
  `configs/` were all refused with nothing run ([`negative_probe.py`](https://github.com/londonaicentre/FLIP/tree/spike/1107-monai-adapter/spikes/1107_monai_adapter/negative_probe.py)).
- **The validator must expand `%` macros itself.** MONAI expands them inside `parse()`, after this
  point, and its expansion reads any path, resolved against the process's working directory. The spike
  showed a client reading a JSON file from `/tmp` through a macro. The analyser (FLIP#1114) has to
  expand macros, reading only under the bundle's `configs/`, so that it checks the same content MONAI
  will run.
- **What changes after validation is FLIP's own doing**, and it is listed above: disabling the
  `CheckpointLoader`, and under B, `MonaiAlgo` setting `bundle_root` and `max_epochs`. The executed
  config is the checked config plus those ids. The adapter should assert that set rather than trust it.
- **Offline, with safe loading.** With `disable_ckpt_loading` on, the client never called `torch.load`;
  the global weights arrive over the Client API. No outbound connection was attempted, and a guard
  refused any non-loopback connection for the whole run. `MonaiAlgo`'s own `torch.load` (best and final
  checkpoints) passes `weights_only=True`.
- **Statistics leave through a filter FLIP controls.** On every train result, `dxo.meta` carried
  `NUM_STEPS_CURRENT_ROUND`, the `flip_stage` placeholder and `initial_metrics` past `PercentilePrivacy`
  into a client `TASK_RESULT` filter. So whatever the adapter puts on `FLModel.meta` reaches the slot
  where `StatsPrivacy` (FLIP#1117) and `StagePercentilePrivacy` will run. `data_stats` is the exception:
  see the gaps below.

## Gaps in `MonaiAlgo` (MONAI 1.6.1)

| Gap | Kind | Workaround in FLIP until fixed |
|---|---|---|
| No validator hook: `initialize()` builds and runs the workflows in one call (`monai_algo.py:500–538`), and `MonaiAlgoStats.initialize()` likewise (`:194–200`); the filter configs are parsed and instantiated with no hook at all (`:546`) | upstream-fixable | Build the workflows and pass them in (what B does); FLIP never passes `config_filters_filename` |
| `disable_ckpt_loaders` disables only `validate#handlers` (`:98`); a `CheckpointLoader` in `train#handlers` stays live | upstream-fixable | The seal analyser rejects a `CheckpointLoader` anywhere else |
| `MonaiAlgo.get_data_stats` raises `AttributeError`: it is inherited from `MonaiAlgoStats`, which reads `self.workflow`, and `MonaiAlgo.__init__` never sets it | upstream-fixable | `data_stats` waits for the fix or a separate `MonaiAlgoStats` over FLIP's workflow; `data_count`/`fail_count` come from FLIP's datalist report (FLIP#1106), not from MONAI |
| `initialize()` initializes each workflow twice, so the bundle's `initialize` list runs twice, and the first run comes before checkpoint loaders are disabled | upstream-fixable | Harmless once the validator has run first |
| `%` macro expansion reads any path (`config_parser.py:560`) | upstream-fixable (MONAI `ConfigParser`, not `MonaiAlgo`) | The analyser rejects macros that leave `configs/` |
| Only `SupervisedTrainer` / `SupervisedEvaluator` are accepted (`:516`) | structural | Governance profile `monai-flip-v0.1` requires them; GAN or custom-engine bundles are out of scope |

Only the last gap is structural, and it narrows the bundle classes FLIP accepts to the ones profile v0.1
targets. The first and fifth are the hook Holger Roth proposed; the upstream design note is
`docs/adr/notes/monai-config-validator-hook.md`.

## Considered options

- **A: a FLIP-owned round loop over `ConfigWorkflow`.** Rejected. It meets the governance hooks exactly
  as well as B, because they live in workflow construction, not in the loop. But it is about 60% more adapter
  code, and that code reimplements what `MonaiAlgo` already does and MONAI maintains: resuming an ignite
  engine across rounds, loading weights into the trainer's and the evaluator's networks, disabling
  checkpoint loaders. It also relies on ignite's resume-by-`max_epochs` behaviour, which `MonaiAlgo`
  hides.
- **B as in the upstream example, letting `MonaiAlgo` build the workflows.** Rejected for now. There is
  no point at which to validate. It becomes the shape to move to once the upstream hook lands, which
  saves the few lines that build the workflows.
- **B with an `ExchangeObject` to `DXO` executor** (the shape #1107 first described). Superseded by the
  2026-10-21 revision. The Client API already carries the round, `NUM_STEPS_CURRENT_ROUND` and FLIP's
  `meta`, so there is no side channel to pay for.

## Consequences

Each of these applies whichever arm is chosen. The spike hit them before either arm could train.

- **`fl-base` cannot run a stock Model Zoo training bundle today.** `flip-utils` locks neither
  `pytorch-ignite` (MONAI's engines and `MonaiAlgo` import it) nor `tensorboard` (the bundle's
  `TensorBoardStatsHandler`). The dependency satisfiability check (FLIP#1104, decision 3) would reject
  the reference bundle. FLIP#1108 adds `pytorch-ignite` to the `full` extra, subject to the 72-hour
  cooldown. `tensorboard` is a choice: lock it, or have the analyser require bundles to disable their
  TensorBoard handlers. FLIP's metrics already leave through `FlipAnalyticsBridge`.
- **The hub instantiates the bundle's network.** `FlipFedAvgRecipe` builds its persistor and model locator
  from `models.get_model`, and a pure-config bundle has no `models.py`. FLIP#1108 needs a bundle-aware
  persistor that parses `network_def` from the bundle, and only from a sealed bundle (ADR-0004). The spike
  used a shim.
- **FLIP sets `logging_file=False` itself.** `MonaiAlgo` defaults to not applying the bundle's
  `logging.conf`, because `fileConfig` `eval`s it (GHSA-wvpx-5qmp-46g3). Building the workflows in FLIP
  bypasses that default, so the adapter must pass it explicitly.
- **FLIP overrides `ckpt_dir` and `output_dir`.** Left alone, the bundle's `CheckpointSaver` and
  TensorBoard handler write under `bundle_root`, which is the shared, sealed bundle.
- **Python 3.14 breaks inverting bundles.** On 3.14 the default start method is `forkserver`. DataLoader
  workers then rebuild the transforms at new addresses, and `Invertd`, which matches transforms by `id()`,
  fails on the spleen bundle's `evaluate.json`. The FL images are on 3.13 (`fork`), where it works.
  Moving `fl-base` to 3.14 needs either `multiprocessing_context="fork"` on bundle DataLoaders or a MONAI
  fix. The spike runs on 3.13 for this reason.
- **The overlay's `Exchange` model (`flip/monai/overlay.py`, marked draft until this ADR) can be
  settled.**
  - `weights` should be `weight_diff` only, because `FlipFedAvgRecipe` aggregates `WEIGHT_DIFF` and
    `MonaiAlgo` sends diffs by default.
  - `statistics` keeps `data_count` and `fail_count`, which come from FLIP's datalist report.
  - `data_stats` stays unavailable until the `get_data_stats` gap is fixed and `StatsPrivacy` (FLIP#1117)
    exists.
- **`FlipMetaKey.STAGE` is the only new meta key.** The spike sent a `flip_stage` placeholder.
  `CURRENT_ROUND` and `NUM_STEPS_CURRENT_ROUND` already reach the filters, as with every hand-written
  FLIP app.
