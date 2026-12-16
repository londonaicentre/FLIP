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

# flip-utils

[![PyPI version](https://img.shields.io/pypi/v/flip-utils)](https://pypi.org/project/flip-utils/)
[![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg)](https://www.python.org/downloads/)
[![Documentation Status](https://readthedocs.org/projects/londonaicentreflip/badge/?version=latest)](https://londonaicentreflip.readthedocs.io/en/latest/)
[![License](https://img.shields.io/badge/license-Apache--2.0-green.svg)](https://github.com/londonaicentre/FLIP/blob/main/LICENSE.md)

The Python package a federated-learning app uses to run on [FLIP](https://github.com/londonaicentre/FLIP), the
Federated Learning Interoperability Platform. It is imported as `flip`. At each hospital (Trust) it gives your code
the project's cohort and its images; on the hub it reports the model's progress.

Every FLIP FL image already has it, so an uploaded app imports it and never installs it. Install it on your own
machine to write an app and run it on the local simulator.

![How an app runs on FLIP](https://raw.githubusercontent.com/londonaicentre/FLIP/main/docs/source/assets/fl/flip-app.svg)

## Install

```bash
pip install "flip-utils[nvflare,full]"   # an NVIDIA FLARE app
pip install "flip-utils[flower,full]"    # a Flower app
```

`nvflare` and `flower` bring the FL framework, and `full` the ML stack (PyTorch, MONAI, …). Install the version your
FLIP deployment runs: `__version__` in `flip-utils/flip/__init__.py` at its release tag.

## Use it in your app

```python
from flip import FLIP
from flip.constants import ResourceType
from flip.studies import StudyFetcher

flip = FLIP()
cohort = flip.get_dataframe(project_id, query)  # the project's cohort query, run on the Trust's OMOP database

fetcher = StudyFetcher(flip, project_id, [ResourceType.NIFTI])
for accession_id in cohort["accession_id"]:
    folder = fetcher.fetch(accession_id)  # the study's images from the Trust's XNAT, or None if it has none
    ...
fetcher.check()  # stops the job when too few studies could be fetched
```

FLIP passes your code `project_id` and `query` when it runs the job. Your code calls only the methods that reach the
Trust's data. Status, metrics and results reach the hub through FLIP's server side, never from a client.

| Module | Use it for |
|---|---|
| `flip.FLIP` | The cohort, images, and masks you store back on a scan |
| `flip.studies`, `flip.training` | Fetching studies; skipping batches with no labels or a non-finite loss |
| `flip.nvflare.recipes` | Running a FLARE job on the simulator |
| `flip.flower` | Site identity, cohort splits, model state, local differential privacy, `FlipFedAvg` |
| `flip.export` | Packaging a trained model as a MONAI bundle |
| `flip.xnat`, `flip-xnat` | Uploading labels into a Trust's XNAT before training |

The rest of `flip.nvflare`, and `flip.monai`, run FLIP itself; your app does not import them.

## Run it locally

With `LOCAL_DEV=true`, `FLIP()` reads a CSV (`DEV_DATAFRAME`) and a folder of images (`DEV_IMAGES_DIR`) instead of
the Trust's services, so the same code runs on the simulator. The
[tutorials](https://github.com/londonaicentre/FLIP/tree/main/fl-tutorials) are complete apps to start from.

## Documentation

- [The flip package](https://londonaicentreflip.readthedocs.io/en/latest/working-with-flip-apps/flip-utils-package.html):
  every method and helper, where to call it, and local development
- Writing an app:
  [NVIDIA FLARE](https://londonaicentreflip.readthedocs.io/en/latest/working-with-flip-apps/create-flip-app-from-flare.html)
  or [Flower](https://londonaicentreflip.readthedocs.io/en/latest/working-with-flip-apps/create-flip-app-from-flower.html)
- [API reference](https://londonaicentreflip.readthedocs.io/en/latest/api-reference.html)

To work on the package itself, see
[CONTRIBUTING.md](https://github.com/londonaicentre/FLIP/blob/main/flip-utils/CONTRIBUTING.md).
