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

import logging
import sys

from log_config.formatter import JSONFormatter, request_context
from log_config.middleware import LoggingMiddleware

_configured = False


def configure_logging(
    api_name: str,
    level: str = "INFO",
) -> None:
    """Configure structured JSON logging for a FLIP API service.

    Args:
        api_name: The name of the API (e.g. "trust-api", "imaging-api").
        level: Log level string (e.g. "DEBUG", "INFO"). Set via LOG_LEVEL env var. DEBUG reaches
            the API's own package (``api_name`` with underscores) and this one; libraries stay at INFO.
    """
    global _configured
    if _configured:
        return
    _configured = True

    requested = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    # A level below INFO applies to this API's own loggers only. On the root it would also switch
    # on every library's debug output (httpcore prints response headers, urllib3 full URLs), which
    # nobody here vets and which changes with a dependency upgrade (FLIP-SR-050).
    root.setLevel(max(requested, logging.INFO))
    if requested < logging.INFO:
        for name in (api_name.replace("-", "_"), "log_config"):
            logging.getLogger(name).setLevel(requested)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter(api_name=api_name))

    root.handlers.clear()
    root.addHandler(handler)

    # Suppress noisy loggers
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Return a logger with the given name."""
    return logging.getLogger(name)


__all__ = [
    "configure_logging",
    "get_logger",
    "JSONFormatter",
    "LoggingMiddleware",
    "request_context",
]
