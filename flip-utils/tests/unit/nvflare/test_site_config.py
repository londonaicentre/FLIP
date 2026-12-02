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

import json
import os
import runpy
import sys

import pytest

from flip.nvflare.site_config import main

RESOURCES = {
    "format_version": 2,
    "client": {"retry_timeout": 30, "note": "costs $5 a day"},
    "components": [
        {"id": "resource_manager", "path": "x", "args": {"num_of_gpus": 0, "mem_per_gpu_in_GiB": 0, "expiry": 300}},
        {"id": "process_launcher", "path": "y", "args": {}},
    ],
}
LOG_CONFIG = {
    "handlers": {"consoleHandler": {"level": "DEBUG"}, "errorFileHandler": {"level": "ERROR"}},
    "loggers": {"root": {"level": "INFO", "handlers": ["consoleHandler"]}},
}
FED_CLIENT = {"servers": [{"service": {"target": "fl.example.org:8002"}}]}
VARIABLES = ("NUM_AVAILABLE_GPUS", "MEMORY_PER_GPU_IN_GIB", "LOG_LEVEL", "FL_EDGE_PORT")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def kit(tmp_path):
    """A client kit as provisioning leaves it."""
    (tmp_path / "local").mkdir()
    (tmp_path / "startup").mkdir()
    (tmp_path / "local" / "resources.json.default").write_text(json.dumps(RESOURCES))
    (tmp_path / "local" / "log_config.json.default").write_text(json.dumps(LOG_CONFIG))
    (tmp_path / "startup" / "fed_client.json").write_text(json.dumps(FED_CLIENT))
    return tmp_path


def _read(kit, name):
    return json.loads((kit / name).read_text())


def _manager(kit):
    return _read(kit, "local/resources.json")["components"][0]["args"]


@pytest.mark.parametrize(("gpus", "expected"), [("0", 0), ("1", 1), ("4", 4)])
def test_the_client_offers_this_deployments_gpus(kit, monkeypatch, gpus, expected):
    # A CPU-only host (count 0) offers 0, so NVFLARE never probes for a GPU it lacks.
    monkeypatch.setenv("NUM_AVAILABLE_GPUS", gpus)
    monkeypatch.setenv("MEMORY_PER_GPU_IN_GIB", "7")

    assert main([str(kit)]) == 0

    assert _manager(kit) == {"num_of_gpus": expected, "mem_per_gpu_in_GiB": 7, "expiry": 300}


def test_only_the_resource_managers_two_values_change(kit, monkeypatch):
    monkeypatch.setenv("NUM_AVAILABLE_GPUS", "2")
    monkeypatch.setenv("MEMORY_PER_GPU_IN_GIB", "23.5")

    assert main([str(kit)]) == 0

    rendered = _read(kit, "local/resources.json")
    assert rendered["components"][0]["args"]["mem_per_gpu_in_GiB"] == 23.5
    rendered["components"][0]["args"].update(num_of_gpus=0, mem_per_gpu_in_GiB=0)
    assert rendered == RESOURCES
    assert _read(kit, "local/resources.json.default") == RESOURCES, "the kit's default is never changed"


@pytest.mark.parametrize("unset", [None, ""])
def test_unset_values_take_the_defaults(kit, monkeypatch, unset, capsys):
    # Compose passes an unset kit variable as an empty string.
    if unset is not None:
        for name in VARIABLES:
            monkeypatch.setenv(name, unset)

    assert main([str(kit)]) == 0

    assert _manager(kit)["num_of_gpus"] == 1
    assert _manager(kit)["mem_per_gpu_in_GiB"] == 16
    assert _read(kit, "local/log_config.json") == LOG_CONFIG
    assert _read(kit, "startup/fed_client.json") == FED_CLIENT
    assert "NUM_AVAILABLE_GPUS=1, MEMORY_PER_GPU_IN_GIB=16" in capsys.readouterr().out


def test_the_log_level_sets_the_root_logger_and_no_handler(kit, monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "debug")

    assert main([str(kit)]) == 0

    rendered = _read(kit, "local/log_config.json")
    assert rendered["loggers"]["root"] == {"level": "DEBUG", "handlers": ["consoleHandler"]}
    assert rendered["handlers"] == LOG_CONFIG["handlers"]


def test_the_server_port_is_set_when_given(kit, monkeypatch, capsys):
    monkeypatch.setenv("FL_EDGE_PORT", "443")

    assert main([str(kit)]) == 0

    assert _read(kit, "startup/fed_client.json")["servers"][0]["service"]["target"] == "fl.example.org:443"
    assert "server port 8002 -> 443" in capsys.readouterr().out


def test_a_server_kit_gets_its_log_config_only(kit, monkeypatch):
    # The fl-server's entrypoint: no fed_client.json, and its resources stay the kit's default.
    (kit / "startup" / "fed_client.json").rename(kit / "startup" / "fed_server.json")
    (kit / "local" / "resources.json.default").unlink()
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("NUM_AVAILABLE_GPUS", "not read")

    assert main([str(kit)]) == 0

    assert _read(kit, "local/log_config.json")["loggers"]["root"]["level"] == "WARNING"
    assert not (kit / "local" / "resources.json").exists()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NUM_AVAILABLE_GPUS", "-1"),
        ("NUM_AVAILABLE_GPUS", "1.5"),
        ("NUM_AVAILABLE_GPUS", "one"),
        ("MEMORY_PER_GPU_IN_GIB", "-7"),
        ("MEMORY_PER_GPU_IN_GIB", "nan"),
        ("MEMORY_PER_GPU_IN_GIB", "inf"),
        ("LOG_LEVEL", "VERBOSE"),
        ("FL_EDGE_PORT", "eighty"),
    ],
)
def test_an_invalid_value_fails_closed_and_names_the_variable(kit, monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)

    assert main([str(kit)]) == 1

    assert name in capsys.readouterr().err


@pytest.mark.parametrize("alias", ["WARN", "FATAL", "NOTSET"])
def test_the_level_names_logging_accepts_are_accepted(kit, monkeypatch, alias):
    # The chart's logLevel is shared with the trust APIs and was passed through unchecked before.
    monkeypatch.setenv("LOG_LEVEL", alias)

    assert main([str(kit)]) == 0

    assert _read(kit, "local/log_config.json")["loggers"]["root"]["level"] == alias


def test_a_client_kit_without_fed_client_json_is_not_taken_for_a_server_kit(kit, capsys):
    (kit / "startup" / "fed_client.json").unlink()
    (kit / "local" / "resources.json").write_text('{"stale": true}')

    assert main([str(kit)]) == 1

    assert "not a FLARE kit" in capsys.readouterr().err
    assert not (kit / "local" / "resources.json").exists()


def test_a_refused_server_port_leaves_no_render(kit, monkeypatch):
    (kit / "startup" / "signature.json").write_text("{}")
    monkeypatch.setenv("FL_EDGE_PORT", "443")

    assert main([str(kit)]) == 1

    assert not (kit / "local" / "resources.json").exists()
    assert not (kit / "local" / "log_config.json").exists()


@pytest.mark.parametrize("missing", ["resources.json.default", "log_config.json.default"])
def test_a_kit_without_a_default_fails_and_names_it(kit, capsys, missing):
    (kit / "local" / missing).unlink()

    assert main([str(kit)]) == 1

    assert missing in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "content"),
    [("resources", {"components": []}), ("resources", {}), ("log_config", {"loggers": {}}), ("log_config", [])],
)
def test_a_default_without_the_field_it_sets_fails(kit, capsys, name, content):
    (kit / "local" / f"{name}.json.default").write_text(json.dumps(content))

    assert main([str(kit)]) == 1

    assert f"{name}.json.default has no" in capsys.readouterr().err


def test_a_failed_render_leaves_no_stale_render_for_the_client(kit, monkeypatch):
    # The client starts only on files present, so a failure must not leave the previous run's.
    for name in ("resources.json", "log_config.json"):
        (kit / "local" / name).write_text('{"stale": true}')
    monkeypatch.setenv("LOG_LEVEL", "VERBOSE")

    assert main([str(kit)]) == 1

    assert not (kit / "local" / "resources.json").exists()
    assert not (kit / "local" / "log_config.json").exists()


def test_a_read_only_rendered_file_is_replaced(kit):
    # A kit staged from a Secret arrives 0400 in a directory the client user owns.
    (kit / "local" / "resources.json").write_text("{}")
    (kit / "local" / "resources.json").chmod(0o400)

    assert main([str(kit)]) == 0

    assert _manager(kit)["num_of_gpus"] == 1
    assert not list((kit / "local").glob("*.tmp"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write to a read-only directory")
def test_an_unwritable_local_dir_fails(kit):
    (kit / "local").chmod(0o555)
    try:
        assert main([str(kit)]) == 1
    finally:
        (kit / "local").chmod(0o755)


@pytest.mark.parametrize("argv", [[], ["a", "b"]])
def test_main_needs_exactly_one_kit(argv, capsys):
    assert main(argv) == 1
    assert "usage:" in capsys.readouterr().err


def test_it_runs_as_the_module_the_init_step_calls(kit, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["site_config", str(kit)])
    monkeypatch.delitem(sys.modules, "flip.nvflare.site_config", raising=False)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("flip.nvflare.site_config", run_name="__main__")
    assert exc.value.code == 0
    assert (kit / "local" / "resources.json").is_file()
