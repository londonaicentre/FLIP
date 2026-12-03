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
#

"""The shared ``log_config`` library: which loggers ``LOG_LEVEL`` reaches (FLIP-SR-050)."""

import logging

import log_config
import pytest

LIBRARIES = ("httpcore.http11", "urllib3.connectionpool", "multipart.multipart")
OWN = ("trust_api.utils.http", "log_config.middleware")


@pytest.fixture
def configure(monkeypatch):
    """Run ``configure_logging`` as a fresh process would, and put the loggers back afterwards."""
    root = logging.getLogger()
    touched = [root, *(logging.getLogger(name) for name in ("trust_api", "log_config", "uvicorn.access"))]
    saved = [(lg, lg.level) for lg in touched]
    handlers = root.handlers[:]
    monkeypatch.setattr(log_config, "_configured", False)
    # The app's own import already configured logging at the environment's LOG_LEVEL (DEBUG in the CI
    # container), so clear what it set: a fresh process starts with every logger at NOTSET.
    for lg in touched[1:]:
        lg.setLevel(logging.NOTSET)

    def _configure(level: str) -> None:
        log_config.configure_logging(api_name="trust-api", level=level)

    yield _configure
    for lg, level in saved:
        lg.setLevel(level)
    root.handlers[:] = handlers


def test_debug_reaches_the_apis_own_loggers_and_no_librarys(configure):
    configure("DEBUG")
    for name in OWN:
        assert logging.getLogger(name).isEnabledFor(logging.DEBUG), name
    for name in LIBRARIES:
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG), name
        assert logging.getLogger(name).isEnabledFor(logging.INFO), name


@pytest.mark.parametrize("level", ["INFO", "WARNING", "ERROR"])
def test_info_and_quieter_apply_to_everything(configure, level):
    configure(level)
    for name in OWN + LIBRARIES:
        assert logging.getLogger(name).getEffectiveLevel() == getattr(logging, level), name


@pytest.mark.parametrize("level", ["NOTSET", "5", "TRACE", ""])
def test_a_level_that_is_not_a_named_one_logs_at_info(configure, level):
    configure(level)
    for name in OWN + LIBRARIES:
        assert logging.getLogger(name).getEffectiveLevel() == logging.INFO, name
