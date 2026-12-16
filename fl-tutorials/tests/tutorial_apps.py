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

"""The tutorial apps under test, and how to reach their transform chains.

Tutorial apps are loose scripts, not packages: an app's ``app_files/`` directory is copied whole
into a job and imported flat, so nothing here is importable by dotted name. Each entry is loaded
from its file path under a unique module name, which also keeps the three same-named
``data_utils`` modules from colliding in ``sys.modules``.

**Scope.** Only apps that read 2-D DICOM through MONAI's ``LoadImaged`` belong here. The spleen
tutorials, and the two ``brain_mri_ldm_*`` tutorials since they were
retargeted onto the 3-D brain-MRI cohort, load NIfTI through ``Orientationd``/``Spacingd``, where the
axis-order correction these tests pin would be actively wrong — they are deliberately absent. Those
chains take their axis order from the image's own affine, which is the guarantee a DICOM pixel array
cannot give. ``xray_diffusion`` stays registered: it is still the 2-D chest-X-ray tutorial, reading
``xray_classification``'s chain through a copy, so the same orientation guarantees must hold for it.

**No MONAI at import.** Most of the suite imports this module only for ``TUTORIALS_ROOT``,
``load_module`` or ``app_package``, and ``conftest.py`` imports it for every test. MONAI imports torch,
so it is imported inside the functions that build or inspect a transform chain, and a test that never
does stays runnable without torch (``test_tutorial_apps_imports.py`` holds that).
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import inspect
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import monai.transforms as mt

TUTORIALS_ROOT = Path(__file__).resolve().parents[1]


def load_module(module_name: str, path: Path) -> ModuleType:
    """Import a loose tutorial script from its file path under ``module_name``.

    The apps are not packages, so this is the one way to reach them; the unique dotted name keeps
    same-named modules (three ``data_utils``, several ``models``) from colliding in ``sys.modules``.

    Returns:
        ModuleType: The imported (or already cached) module.

    Raises:
        ImportError: If the module cannot be loaded from its path.
    """
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    # Register before executing so a module that imports itself indirectly still resolves.
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        # Never leave a half-initialised module reachable from the cache: the first caller
        # fails loudly, but a later caller would silently get whatever fraction executed.
        del sys.modules[module_name]
        raise
    return module


def _non_resampling_transforms() -> tuple[type, ...]:
    """Transforms that only rearrange axes/containers without resampling.

    The loader prefix is every leading transform of this kind; the first transform outside the set
    ends it. See get_loader_prefix for why the boundary is drawn here.
    """
    import monai.transforms as mt

    return (mt.LoadImaged, mt.EnsureChannelFirstd, mt.EnsureTyped, mt.Lambdad)


@contextlib.contextmanager
def app_package(tutorial_dir: Path) -> Iterator[None]:
    """Make a Flower tutorial's code importable under the ``app`` package name it ships as.

    Every Flower tutorial ships its code as a package called ``app``, so whichever one is imported first
    would otherwise be served to the next test; this displaces any cached ``app*`` modules while the
    tutorial is in use and restores them afterwards.
    """
    displaced = {name: module for name, module in sys.modules.items() if name == "app" or name.startswith("app.")}
    for name in displaced:
        del sys.modules[name]
    sys.path.insert(0, str(tutorial_dir))
    try:
        yield
    finally:
        for name in [name for name in sys.modules if name == "app" or name.startswith("app.")]:
            del sys.modules[name]
        sys.modules.update(displaced)
        with contextlib.suppress(ValueError):
            sys.path.remove(str(tutorial_dir))


@contextlib.contextmanager
def flower_client_app(tutorial_dir: Path) -> Iterator[ModuleType]:
    """Import a Flower tutorial's ``app.client_app`` inside :func:`app_package`."""
    with app_package(tutorial_dir):
        yield importlib.import_module("app.client_app")


def simulated_site_context(partition_id: int, num_partitions: int = 2) -> SimpleNamespace:
    """A ClientApp ``Context`` the way the flwr simulator shapes it: node_config values are strings."""
    return SimpleNamespace(
        run_config={}, node_config={"partition-id": str(partition_id), "num-partitions": str(num_partitions)}
    )


@dataclass(frozen=True)
class TutorialApp:
    """One tutorial app whose transform chain reads DICOM through MONAI."""

    app_id: str
    backend: str
    module_path: str
    factory: str = "get_xray_transforms"

    @property
    def path(self) -> Path:
        return TUTORIALS_ROOT / self.module_path

    def load_module(self) -> ModuleType:
        """Import the app module from its file path under a unique name.

        Returns:
            ModuleType: The imported module.

        Raises:
            ImportError: If the module cannot be loaded from its path.
        """
        return load_module(f"fl_tutorials_under_test.{self.app_id}", self.path)

    @property
    def has_training_chain(self) -> bool:
        """Whether the app's factory distinguishes a training chain from a validation one.

        The evaluation apps expose a single inference chain — ``get_xray_transforms(input_size)``
        with no ``is_validation`` — because they never train.

        The sniff is on the literal parameter name, so it refuses any other boolean switch: a
        renamed switch would otherwise misclassify the app as inference-only, its "validation"
        tests would run the factory's *default* chain (the training one, ``is_validation=False``
        everywhere), and the determinism test would degrade to a flake instead of a failure.
        """
        factory = getattr(self.load_module(), self.factory)
        parameters = inspect.signature(factory).parameters
        if "is_validation" in parameters:
            return True
        unrecognised = [name for name, parameter in parameters.items() if isinstance(parameter.default, bool)]
        assert not unrecognised, (
            f"{self.app_id}'s factory takes boolean switch(es) {unrecognised} this harness does not "
            "understand; it selects chains by the literal name 'is_validation' — rename the switch "
            "back, or teach TutorialApp the new shape"
        )
        return False

    def transforms(self, is_validation: bool = True) -> mt.Compose:
        """Return the app's composed transform chain.

        Args:
            is_validation (bool): Passed through to the app's factory where it takes one. Defaults
                to ``True`` so the chain is deterministic — a training chain appends a
                ``RandAffined``. Ignored by the inference-only evaluation apps.

        Returns:
            mt.Compose: The app's own chain, not a reconstruction of it.
        """
        factory = getattr(self.load_module(), self.factory)
        if self.has_training_chain:
            return factory(is_validation=is_validation)
        return factory()


# Every app on the MONAI LoadImaged DICOM path, both backends. Adding a sixth app that loads
# DICOM this way means adding it here — that is the intended maintenance burden.
DICOM_APPS: tuple[TutorialApp, ...] = (
    TutorialApp(
        app_id="nvflare_xray_classification",
        backend="nvflare",
        module_path="nvflare/image_classification/xray_classification/app_files/transforms.py",
    ),
    TutorialApp(
        app_id="nvflare_arkplus_fine_tuning",
        backend="nvflare",
        module_path="nvflare/image_classification/arkplus_fine_tuning/app_files/data_utils.py",
    ),
    TutorialApp(
        app_id="nvflare_arkplus_baseline_evaluation",
        backend="nvflare",
        module_path="nvflare/image_evaluation/arkplus_baseline_classification_evaluation/app_files/data_utils.py",
    ),
    TutorialApp(
        app_id="nvflare_arkplus_multimodel_evaluation",
        backend="nvflare",
        module_path="nvflare/image_evaluation/arkplus_multimodel_classification_evaluation/app_files/data_utils.py",
    ),
    TutorialApp(
        app_id="flower_xray_classification",
        backend="flower",
        module_path="flower/image_classification/xray_classification/app/transforms.py",
    ),
    TutorialApp(
        app_id="nvflare_diffusion_model",
        backend="nvflare",
        module_path="nvflare/image_generation/xray_diffusion/app_files/transforms.py",
    ),
)

# A duplicated app_id would be silently green: both entries would resolve to the first one's
# cached module (load_module keys sys.modules on app_id), so one app would go entirely untested
# while pytest de-duplicates the colliding fixture ids. Fail at import instead.
assert len({app.app_id for app in DICOM_APPS}) == len(DICOM_APPS), "DICOM_APPS app_ids must be unique"
assert len({app.module_path for app in DICOM_APPS}) == len(DICOM_APPS), "DICOM_APPS module_paths must be unique"


def find_load_transform(chain: mt.Compose) -> mt.LoadImaged:
    """Return the single ``LoadImaged`` in a chain.

    Args:
        chain (mt.Compose): A composed transform chain.

    Returns:
        mt.LoadImaged: The chain's loader.

    Raises:
        AssertionError: If the chain does not contain exactly one loader.
    """
    import monai.transforms as mt

    loaders = [t for t in chain.transforms if isinstance(t, mt.LoadImaged)]
    assert len(loaders) == 1, f"expected exactly one LoadImaged in the chain, found {len(loaders)}"
    return loaders[0]


def get_loader_prefix(chain: mt.Compose) -> mt.Compose:
    """Return the leading transforms of ``chain`` that run before anything resamples the image.

    Comparing the *whole* chain against ``PixelData`` is not implementable: the chain's output is
    resized, rescaled and (for the Ark+ apps) ImageNet-normalised float32 with three channels,
    while the reference is a 2-D uint16 array. Cutting the chain at the first resampling transform
    leaves a prefix whose output is still the loaded pixels — comparable bit-for-bit, and the part
    of the chain that decides orientation.

    Args:
        chain (mt.Compose): A composed transform chain.

    Returns:
        mt.Compose: The prefix, itself composed.

    Raises:
        AssertionError: If the chain is entirely prefix, i.e. nothing resamples. That would mean
            the boundary this function assumes no longer exists, and the caller's comparison would
            silently be against something other than a loader prefix.
    """
    import monai.transforms as mt

    non_resampling = _non_resampling_transforms()
    prefix = []
    for transform in chain.transforms:
        if not isinstance(transform, non_resampling):
            break
        prefix.append(transform)
    else:  # pragma: no cover - defensive; every app chain resizes
        raise AssertionError("no resampling transform found: the chain is not shaped as expected")

    assert prefix, "chain does not begin with a loader"
    return mt.Compose(prefix)
