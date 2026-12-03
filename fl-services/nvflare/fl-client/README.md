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

# Federated Learning Client

> See also: [Federated Learning Server](../fl-server/README.md) and the [FLARE services overview](../README.md).

The client runs on the [FL base image](../fl-base/README.md), which installs the Python packages needed by the
base application and by user-uploaded applications. These dependencies are baked into the image: a job cannot add
its own dependencies on the FLARE backend. The Flower SuperNodes do the same: the ClientApp runs in the image's environment, with no per-run
`uv sync`. See the [Flower services README](../../flower/README.md).

## GPU resource management

The resources allocated to the FL client are configured in a resources.json file.

They are set by `NUM_AVAILABLE_GPUS` and `MEMORY_PER_GPU_IN_GIB` on the `fl-client-init` step (Compose) or
`flClient.gpu` (Helm), not on the client container, which no longer writes them. The one-shot
`fl-client-init` step (`fl-client/init.sh`, baked in as `/opt/flip/fl-client-init.sh`) writes `resources.json`,
`log_config.json` and the site privacy policy into the kit's `local/` before the client starts; the client mounts
`local/` and `startup/` read-only and refuses to start on a missing or stale render (FLIP#1570).

`python -m flip.nvflare.site_config <kit>` is the one program that applies a deployment's values to a kit: it reads
the kit's `resources.json.default` and `log_config.json.default`, sets the GPU count and memory and the log level
(`LOG_LEVEL`: the kit's `FL_LOG_LEVEL` on Compose, `logLevel` on Helm), writes `resources.json` and
`log_config.json`, and sets the FL server port in `startup/fed_client.json` when `FL_EDGE_PORT` is given. The
fl-server's entrypoint runs it too, for its log level. An invalid value stops the step.
