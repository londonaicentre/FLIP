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

# `make prediction-figure WEIGHTS=<best_FL_global_model.pt>` redraws the README figure and prints the
# Dice of each test scan, from the dataset `make -C fl-tutorials download-spleen-data NUM_CASES=41` leaves.
#
# The scans below are the test split of the run the committed figure is from (README, "Expected
# performance"), and FIGURE_ACCESSION is the one of them with the median Dice. They are that run's: another
# run splits its own cohort, so for other weights pass the scans that run kept back.
DATA_ROOT ?= ../../../data/spleen
FIGURE_ACCESSION ?= subject_41
TEST_ACCESSIONS ?= subject_3 subject_9 subject_10 subject_17 subject_25 subject_28 subject_41 subject_44 \
	subject_52 subject_61 subject_63
FIGURE_PYTHON ?= uv run --project ../../../../flip-utils --extra flower --extra full --with matplotlib python

.PHONY: prediction-figure help
prediction-figure: ## Redraw docs/ct_reference_and_prediction.png from a run's weights (WEIGHTS=<best_FL_global_model.pt>)
	@[ -n "$(WEIGHTS)" ] || { echo "❌ Set WEIGHTS=<the best_FL_global_model.pt of a run>"; exit 2; }
	$(FIGURE_PYTHON) docs/make_prediction_figure.py --weights "$(abspath $(WEIGHTS))" \
		--dataframe "$(abspath $(DATA_ROOT))/dataframe.csv" --images-dir "$(abspath $(DATA_ROOT))/images" \
		--accession $(FIGURE_ACCESSION) $(foreach id,$(TEST_ACCESSIONS),--test-accession $(id))

help: ## List this tutorial's targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-24s %s\n", $$1, $$2}'
