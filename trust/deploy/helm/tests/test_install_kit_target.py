# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""``make install-kit`` (FLIP#2300): a kit downloaded from the FLIP UI, installed for a Kubernetes trust.

Dry runs only: ``make -n`` still enters the nested makes, so the output shows which step would receive
the FL files. That the files install_kit.py writes are a kit the chart takes is tested beside it
(trust/deploy/scripts/tests/test_install_kit.py).
"""

import subprocess
from pathlib import Path

CHART_DIR = Path(__file__).resolve().parents[1]
ARGS = ("FILE=Makefile", "KIT=ZZNOKIT", "HUB=stag", "KUBE_CONTEXT=test")


def make(*args: str, dry: bool = True) -> str:
    cmd = ["make", *(["-n"] if dry else []), "install-kit", *args]
    result = subprocess.run(cmd, cwd=CHART_DIR, capture_output=True, text=True, timeout=120)
    return result.stdout + result.stderr


def test_the_fl_files_go_to_a_private_folder_and_then_onto_the_node():
    out = make(*ARGS)
    assert "--fl-kit-out" in out
    assert "build/ui-kit-ZZNOKIT" in out
    assert "--no-next-step" in out
    # stage-kit is the step reached: it refuses the kit file a dry run never wrote.
    assert "stage-kit KIT=ZZNOKIT HUB=stag" in out
    assert "KIT=ZZNOKIT names no kit file" in out
    assert "kit_secret.py" not in out


def test_kit_source_secret_writes_the_kit_secret_instead():
    out = make(*ARGS, "KIT_SOURCE=secret")
    assert "kit_secret.py --kit-src" in out
    assert "ui-kit-ZZNOKIT/net-1" in out
    assert "stage-to-node.sh" not in out


def test_the_folder_is_removed_however_the_install_ends():
    assert "trap 'rm -rf" in make(*ARGS)


def test_a_running_trusts_fl_clients_are_restarted_by_their_own_target():
    """Live check for FLIP#2300: a running client's mounts of a re-staged kit folder are empty."""
    cmd = ["make", "-n", "restart-fl-clients", "KUBE_CONTEXT=test"]
    out = subprocess.run(cmd, cwd=CHART_DIR, capture_output=True, text=True, timeout=120).stdout
    assert "rollout restart deployment" in out
    assert "app.kubernetes.io/component=fl-client,app.kubernetes.io/instance=" in out
    recipe = (CHART_DIR / "Makefile").read_text().split("\ninstall-kit:", 1)[1].split("\n\n", 1)[0]
    assert "make restart-fl-clients" in recipe, "install-kit names it as the next step"


def test_missing_arguments_are_refused_before_anything_is_decrypted():
    for args in (ARGS[1:], (ARGS[0], *ARGS[2:]), (*ARGS[:2], ARGS[3]), ARGS[:3], (*ARGS, "KIT_SOURCE=s3")):
        out = make(*args, dry=False)
        assert "❌" in out, args
        assert "install_kit.py" not in out, args
