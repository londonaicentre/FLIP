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
"""Fetch the spleen evaluation-tutorial checkpoint from Hugging Face.

The images and cohort CSV come from the MSD build (``download_spleen_dataset.py``); the
checkpoint is the one thing the evaluation tutorial needs that the MSD build does not provide.
"""

import argparse
import os
import shutil

from huggingface_hub import hf_hub_download

REPO_ID = "londonaicentre/tutorials-evaluation-3d-seg-model"
# Pinned to a commit, so a later push to the model repo's main cannot change what the tutorial evaluates; the
# evaluation tutorials' .env.app pins the same commit.
REVISION = "b4a2a29288dff7ffd33398cefb9a6211061f0233"  # pragma: allowlist secret
FILE_NAME = "model.safetensors"


def download_spleen_checkpoint(
    cache_dir: str, checkpoint_dir: str, repo_id: str = REPO_ID, revision: str = REVISION
) -> None:
    """Download the evaluation-tutorial checkpoint and place it as ``model.safetensors``.

    Args:
        cache_dir (str): Hugging Face cache directory the checkpoint is fetched into.
        checkpoint_dir (str): Directory the checkpoint is copied into as ``model.safetensors``.
        repo_id (str): Hugging Face model repo to pull from.
        revision (str): Commit, branch or tag of that repo.
    """
    fetched = hf_hub_download(repo_id=repo_id, filename=FILE_NAME, revision=revision, cache_dir=cache_dir)
    os.makedirs(checkpoint_dir, exist_ok=True)
    shutil.copyfile(fetched, os.path.join(checkpoint_dir, FILE_NAME))
    print(f"✅ spleen evaluation checkpoint ready at {os.path.join(checkpoint_dir, FILE_NAME)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache-dir", required=True, help="Hugging Face cache directory to fetch into.")
    parser.add_argument("--checkpoint-dir", required=True, help="directory the checkpoint is copied into.")
    parser.add_argument("--repo-id", default=REPO_ID, help="Hugging Face model repo to pull from.")
    parser.add_argument("--revision", default=REVISION, help="commit, branch or tag of that repo (default: the pin).")
    args = parser.parse_args()
    download_spleen_checkpoint(
        cache_dir=args.cache_dir, checkpoint_dir=args.checkpoint_dir, repo_id=args.repo_id, revision=args.revision
    )
