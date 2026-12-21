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

# Upstream design note for MONAI: a config validator hook in `monai.fl` and bundle loading

A proposal for MONAI, written for the FLIP#1107 spike
(see [ADR-0006](../0006-monai-bundle-adapter-client-api-monaialgo.md)).
It follows Holger Roth's suggestion of 2026-10-21. Line numbers are MONAI 1.6.1.

## Problem

A federated client that runs a bundle provisioned by the server has nowhere to check the bundle before
it runs. `MonaiAlgo.initialize()` builds each `ConfigWorkflow` and calls `initialize()` on it in the
same method (`monai/fl/client/monai_algo.py:500–538`). That call already evaluates the bundle's
`$import`s and its `initialize` list. It then instantiates the trainer and evaluator, and it parses and
instantiates the filter configs with no workflow at all (`:546`). `MonaiAlgoStats.initialize()` follows
the same pattern (`:194–200`). The module's own warning (GHSA-x6pr-233j-x5cw) describes the risk. A
platform that wants to allowlist `_target_`s and restrict `$`-expressions has to rebuild the workflows
itself and pass them in. FLIP does this today, and it works, but every platform has to rediscover it
and keep it in step with `MonaiAlgo`'s own construction (logging file, run name, overrides).

## Proposal

1. **A `config_validator` argument** on `MonaiAlgo` and `MonaiAlgoStats`:
   `Callable[[ConfigParser, str], None]`, given the parser and a role (`"train"`, `"evaluate"`,
   `"filters"`, `"stats"`). It raises to refuse the bundle.
2. **Call it at every point where a config becomes a parser, before any `initialize()`,
   `get_parsed_content()` or instantiation:**
   - right after `self.train_workflow = ConfigWorkflow(...)` (`:500`) and
     `self.eval_workflow = ConfigWorkflow(...)` (`:525`);
   - on pre-built `train_workflow` / `eval_workflow` before their first `initialize()` (`:508`, `:533`);
   - after `self.filter_parser.read_config(...)` (`:546`);
   - after `self.workflow = ConfigWorkflow(...)` in `MonaiAlgoStats` (`:194`).
3. **What the validator receives is what will run.** It gets the merged config: all config files plus
   overrides, with `%` macros already expanded. The natural place is a new
   `ConfigParser.resolve_macros(allowed_root: PathLike | None)`, which does what `_do_resolve` does today
   but refuses macro paths outside `allowed_root`. `parse()` then has nothing left to expand, so the
   checked content and the executed content are the same object. After validation, `MonaiAlgo` should
   change only ids it names and documents (`bundle_root`, `max_epochs`, `_disabled_` on checkpoint
   loaders).
4. **Restrict macro file reads** (`monai/bundle/config_parser.py:560`). `ConfigParser.load_config_file`
   should take a path relative to the bundle's `configs/`, not to the process's working directory. With
   an `allowed_root`, a macro that leaves it is an error, not a read.
5. **Two small fixes found on the way:**
   - `disable_ckpt_loaders` (`:98`) should cover every handler list, not only `validate#handlers`;
   - `MonaiAlgo.__init__` should set `self.workflow` (or override `get_data_stats`), so the inherited
     `get_data_stats` stops raising `AttributeError`.

## What FLIP would change once it lands

The adapter stops building the workflows. It passes `config_validator=seal_analyser` and the overrides
through `train_kwargs` / `eval_kwargs`, and goes back to the upstream example's shape. The spike's
[`negative_probe.py`](https://github.com/londonaicentre/FLIP/tree/spike/1107-monai-adapter/spikes/1107_monai_adapter/negative_probe.py) already exercises every case the hook must refuse, so it can become a MONAI test.
