# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Fetch a pretrained network a tutorial needs and stage it as a plain file.

FL apps never download at run time (FLIP#1206 — see the user guide's *Model Files* section for
why). So the download happens HERE, on a developer machine, once, and the result is a file the
tutorial ships beside its code through the ordinary scanned upload.

Today that is MedicalNet (ResNet-50, with ResNet-10 as the lighter option), the 3-D
perceptual-loss backbone of the autoencoder tutorial, which loads it from beside its code, the
published brain MRI autoencoder the latent diffusion tutorial freezes, and the raw Ark+ checkpoint
the three Ark+ tutorials convert host-side. Add an entry to ``CHECKPOINTS`` for the next network.

Every entry pins the checkpoint's full sha256, and a file is checked against all of it: a fresh
download before it is renamed into place, and a file already in ``--out`` before it is reused. A
tampered or truncated file is refused rather than staged. ``--check FILE`` holds a copy obtained
some other way to the same digest, before anything loads it. The staged name carries the first
eight hex chars in torch.hub's ``<arch>-<hex>.<ext>`` form, so an app can match a checkpoint against
its own name; that short form is a label, not the check.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from torch.hub import download_url_to_file

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Checkpoint:
    url: str
    #: The file's full sha256 (64 lowercase hex chars), which every staged file is checked against.
    sha256: str
    #: Filename to stage under, when the published name carries no hash. The staged name always
    #: ends up in torch.hub's ``<arch>-<first 8 sha256 hex>.<ext>`` form, so an app can check a
    #: checkpoint against its own name without consulting anything else.
    stage_as: str | None = None

    def __post_init__(self) -> None:
        if not _SHA256_HEX.fullmatch(self.sha256):
            raise ValueError(f"{self.url}: sha256 must be the full 64-char lowercase hex digest, got {self.sha256!r}")

    @property
    def filename(self) -> str:
        return self.stage_as or self.url.rsplit("/", 1)[-1]

    @property
    def hash_prefix(self) -> str:
        """The sha256 prefix torch.hub's naming carries (``name-<hex>.pth``): a label, not the check."""
        return self.sha256[:8]


CHECKPOINTS: dict[str, Checkpoint] = {
    # MedicalNet (Chen, Ma and Zheng, arXiv:1904.00625; Tencent, MIT licence), the 3-D perceptual
    # backbone the autoencoder tutorial ships (ResNet-50; ResNet-10 the lighter option). Published
    # on the Hugging Face hub without a hash in the filename, so the digest is pinned here and the
    # file is staged under the hash-named form the app verifies against. Fetched by plain URL
    # rather than `hf_hub_download` to keep this tool's one download path (and its hash check).
    "medicalnet_resnet10": Checkpoint(
        "https://huggingface.co/TencentMedicalNet/MedicalNet-Resnet10/resolve/main/resnet_10_23dataset.pth",
        sha256="afa8055f3e47f4a18239495d92a7abc587902c69c31c743de2b2784653b72605",  # pragma: allowlist secret
        stage_as="medicalnet_resnet10_23datasets-afa8055f.pth",
    ),
    "medicalnet_resnet50": Checkpoint(
        "https://huggingface.co/TencentMedicalNet/MedicalNet-Resnet50/resolve/main/resnet_50_23dataset.pth",
        sha256="ff48a62219073fb977fd3f4ddfb8dc1367f0ec156c8d6f6c37e205bd683a246e",  # pragma: allowlist secret
        stage_as="medicalnet_resnet50_23datasets-ff48a622.pth",
    ),
    # The brain MRI autoencoder (v3.1) we trained with the autoencoder tutorial, which the latent diffusion
    # tutorial freezes (`make prepare-checkpoint`). Its model card is in the same repository.
    "brain_mri_autoencoder": Checkpoint(
        "https://huggingface.co/londonaicentre/tutorials-brain-mri-latent-diffusion/resolve/main/autoencoder/v3.1/autoencoder.safetensors",
        sha256="84a3ece437de82b03aea6a35e0bea27273f925647a84f09cb758ab2402d6cf45",  # pragma: allowlist secret
        stage_as="brain_mri_autoencoder_v3.1-84a3ece4.safetensors",
    ),
    # Ark+, the Swin-Large chest X-ray foundation model the three Ark+ tutorials start from, published
    # by its authors on Dropbox. Each tutorial's `make prepare-checkpoint` checks it here (`--check`),
    # then converts it host-side into the backbone `.pt` the app uploads.
    "arkplus_ark6_swinlarge768": Checkpoint(
        "https://www.dropbox.com/scl/fo/joycn8m93nvlrc8yjme40/ABBtPc5oaalYZ7kzmERpjhU/Ark%2B_Nature/"
        "Ark6_swinLarge768_ep50.pth.tar?rlkey=p3lphqvtgmiphw1n0u039jpjn&dl=1",
        sha256="8b06c9c9c8febd3a6a3106ae070ab7cab34b7b10f69c1bff1c3627994e79764e",  # pragma: allowlist secret
        stage_as="Ark6_swinLarge768_ep50-8b06c9c9.pth",
    ),
}


def verify(path: Path, sha256: str) -> None:
    """Raise unless ``path``'s sha256 is exactly ``sha256``, the full digest."""
    with path.open("rb") as f:  # streamed: some checkpoints are several GB
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != sha256:
        raise RuntimeError(f"{path} has sha256 {digest}, expected {sha256}")


def stage(arch: str, out_dir: Path) -> Path:
    """Put ``arch``'s checkpoint at ``out_dir/<its torchvision filename>``, downloading if needed."""
    spec = CHECKPOINTS[arch]
    target = out_dir / spec.filename
    if target.is_file():
        verify(target, spec.sha256)
        return target
    out_dir.mkdir(parents=True, exist_ok=True)
    # Download to a sibling and rename into place, so an interrupted fetch never leaves a
    # partial file under the final name for the next run (or `make`) to trust.
    partial = target.with_name(target.name + ".part")
    download_url_to_file(spec.url, str(partial), hash_prefix=spec.hash_prefix, progress=False)
    # torch.hub checks only the prefix, so the full digest is checked here before the rename.
    try:
        verify(partial, spec.sha256)
    except RuntimeError:
        partial.unlink()
        raise
    os.replace(partial, target)
    return target


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("arch", choices=sorted(CHECKPOINTS), help="which checkpoint to stage")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--out", type=Path, help="directory to drop the checkpoint into")
    target.add_argument("--check", type=Path, metavar="FILE", help="check FILE against the pinned sha256 instead")
    args = parser.parse_args(argv)
    if args.check:
        verify(args.check, CHECKPOINTS[args.arch].sha256)
        print(f"✅ {args.check} matches {args.arch}'s pinned sha256")
    else:
        print(f"✅ {args.arch} → {stage(args.arch, args.out)}")


if __name__ == "__main__":
    main()
