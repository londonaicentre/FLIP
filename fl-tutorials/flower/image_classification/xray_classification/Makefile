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

# `make prediction-figure WEIGHTS=<best_FL_global_model.pt>` redraws the README figure and prints how the
# weights do on the test split of every simulated site, from the dataset `make -C fl-tutorials
# download-xray-data` leaves.
#
# FIGURE_ACCESSIONS are the first two radiographs with effusion, with edema and with neither, in accession
# order, in the test split of the simulator's first site. The split depends only on the cohort and the
# number of sites, so they are test radiographs for any two-site simulator run on this dataset.
DATA_ROOT ?= ../../../data/xrays_mini_300
FIGURE_ACCESSIONS ?= FAK21959309 FAK47055171 FAK04886532 FAK07006255 FAK12935812 FAK27285205
SITES ?= 2
FIGURE_PYTHON ?= uv run --project ../../../../flip-utils --extra flower --extra full --with matplotlib python

.PHONY: prediction-figure help
prediction-figure: ## Redraw docs/radiographs_and_predictions.png from a run's weights (WEIGHTS=<best_FL_global_model.pt>)
	@[ -n "$(WEIGHTS)" ] || { echo "❌ Set WEIGHTS=<the best_FL_global_model.pt of a simulator run>"; exit 2; }
	LOCAL_DEV=true $(FIGURE_PYTHON) docs/make_prediction_figure.py --weights "$(abspath $(WEIGHTS))" \
		--dataframe "$(abspath $(DATA_ROOT))/dataframe.csv" --images-dir "$(abspath $(DATA_ROOT))/accession-resources" \
		--sites $(SITES) $(foreach id,$(FIGURE_ACCESSIONS),--accession $(id))

help: ## List this tutorial's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-24s %s\n", $$1, $$2}'
