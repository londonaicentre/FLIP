#!/usr/bin/env bash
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
#
# `make prepare-checkpoint` of the three FLARE Ark+ tutorials (arkplus_fine_tuning and the two
# arkplus_*_evaluation apps): host-side, never run by an FL app.
#
# Foundation model, every tutorial: a no-op if PROCESSED_CHECKPOINT exists. Otherwise RAW_CHECKPOINT (the
# raw Ark+ checkpoint) is checked against the sha256 fetch_weights.py lists for ARKPLUS_ARCH, then
# the tutorial's own process_tools/preprocess_checkpoints.py writes PROCESSED_CHECKPOINT. That runs in
# the tutorial-local `uv run` (its pyproject.toml: torch + timm, no FLARE), so this runs from the
# tutorial directory, as make does.
#
# Fine-tuned model, multimodel evaluation only (--finetuned): a no-op if FINETUNED_DEST exists;
# else FINETUNED_CHECKPOINT, a URL (downloaded) or a local file (copied), else DEFAULT_FINETUNED_URL.
# FINETUNED_DEST is a .safetensors file, so a source that is not one (a run's FL_global_model.pt, say)
# is converted, with flip-utils' save_safetensors after a weights-only load (FLIP#2547). Either way the
# file is built beside FINETUNED_DEST and moved into place, so an interrupted run leaves nothing that
# the next one would take for a finished checkpoint.
#
# Environment, from the tutorial's Makefile: APP_DIR, PROCESSED_CHECKPOINT, RAW_CHECKPOINT (may be
# empty), UV_RUN (the flip-utils `uv run`), FETCH_WEIGHTS, ARKPLUS_ARCH; with --finetuned also
# FINETUNED_DEST, FINETUNED_CHECKPOINT (may be empty) and DEFAULT_FINETUNED_URL. The step is an argument,
# not the presence of FINETUNED_DEST, which make exports to every recipe when given on its command line.

set -e

: "${APP_DIR:?}" "${PROCESSED_CHECKPOINT:?}" "${UV_RUN:?}" "${FETCH_WEIGHTS:?}" "${ARKPLUS_ARCH:?}"

if [ -f "$PROCESSED_CHECKPOINT" ]; then
	echo "✅ Processed Ark+ checkpoint found."
elif [ -z "$RAW_CHECKPOINT" ]; then
	echo "❌ RAW_CHECKPOINT is not set, and no processed checkpoint exists yet."
	echo ""
	echo "Point RAW_CHECKPOINT at the Ark+ foundation model checkpoint"
	echo "(Ark6_swinLarge768_ep50.pth.tar). An app-relative path is fine, e.g."
	echo "set RAW_CHECKPOINT=../../../data/weights/Ark6_swinLarge768_ep50-8b06c9c9.pth in .env.app."
	echo ""
	echo "Don't have the file? Fetch it with: make download-raw-checkpoint"
	echo "Or request access: https://forms.gle/qkoDGXNiKRPTDdCe8"
	exit 1
elif [ ! -f "$RAW_CHECKPOINT" ]; then
	echo "❌ Raw Ark+ checkpoint not found at: $RAW_CHECKPOINT"
	echo ""
	echo "Fetch it automatically with: make download-raw-checkpoint, which stages it at"
	echo "fl-tutorials/data/weights/Ark6_swinLarge768_ep50-8b06c9c9.pth (the default RAW_CHECKPOINT in .env.app),"
	echo "then drop the RAW_CHECKPOINT override or point it there."
	echo "Or request access to Ark6_swinLarge768_ep50.pth.tar: https://forms.gle/qkoDGXNiKRPTDdCe8"
	exit 1
else
	# UV_RUN is a command line: split into words, as make expanded it.
	# shellcheck disable=SC2086
	$UV_RUN python "$FETCH_WEIGHTS" "$ARKPLUS_ARCH" --check "$RAW_CHECKPOINT" || exit 1
	echo "Processing raw checkpoint..."
	uv run python "$APP_DIR/process_tools/preprocess_checkpoints.py" \
		--entry "$RAW_CHECKPOINT" "$PROCESSED_CHECKPOINT" arkplus_pretrained
fi

[ "${1:-}" = --finetuned ] || exit 0
: "${FINETUNED_DEST:?}"

if [ -f "$FINETUNED_DEST" ]; then
	echo "✅ Finetuned checkpoint found."
	exit 0
fi
source="${FINETUNED_CHECKPOINT:-${DEFAULT_FINETUNED_URL:?}}"
fetched="$(mktemp "${FINETUNED_DEST%.*}.XXXXXX")"
trap 'rm -f "$fetched" "$fetched.safetensors"' EXIT
case "$source" in
	http*)
		echo "Downloading finetuned checkpoint from $source..."
		curl -fL "$source" -o "$fetched";;
	*)
		echo "Copying finetuned checkpoint from $source..."
		cp "$source" "$fetched";;
esac
# The name says the format; a URL's query (?download=true, as Hugging Face's download links add) is not part of it.
case "${source%%\?*}" in
	*.safetensors) mv "$fetched" "$FINETUNED_DEST" ;;
	*)
		echo "Converting it to $FINETUNED_DEST..."
		# shellcheck disable=SC2086
		$UV_RUN python -c 'import sys; from flip.export.checkpoint import load_checkpoint, save_safetensors; save_safetensors(load_checkpoint(sys.argv[1]), sys.argv[2])' \
			"$fetched" "$fetched.safetensors"
		mv "$fetched.safetensors" "$FINETUNED_DEST";;
esac
