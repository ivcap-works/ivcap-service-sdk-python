#
# Copyright (c) 2025 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
import json
import logging
import os
from logging.config import dictConfig
from typing import Any

LOGGING_CONFIG = {}


class SuppressSidecarEventsFilter(logging.Filter):
    """Drop httpx INFO lines for the sidecar event posts (`.../events/<job_id>`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/events/" not in record.getMessage()


def getLogger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def service_log_config():
    return LOGGING_CONFIG


_MERGED_SECTIONS = ("filters", "formatters", "handlers", "loggers")


def _sdk_default_config() -> dict[str, Any]:
    with open(os.path.join(os.path.dirname(__file__), "logging.json")) as file:
        return json.load(file)


def _merge_log_config(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Overlay a service's logging config onto the SDK defaults.

    Named sections (filters, formatters, handlers, loggers) are merged by key,
    with the overlay winning on conflicts, so SDK entries such as the sidecar
    event suppression filter survive a service's own logging config. All other
    keys (root, version, ...) are taken from the overlay when present.
    """
    merged = {**base, **overlay}
    for section in _MERGED_SECTIONS:
        if section in base or section in overlay:
            merged[section] = {**base.get(section, {}), **overlay.get(section, {})}
    return merged


def set_service_log_config(config: Any):
    global LOGGING_CONFIG
    LOGGING_CONFIG = _merge_log_config(_sdk_default_config(), config)
    dictConfig(LOGGING_CONFIG)


def logging_init(cfg_path: str | None = None):
    if not cfg_path:
        script_dir = os.path.dirname(__file__)
        cfg_path = os.path.join(script_dir, "logging.json")

    with open(cfg_path) as file:
        config = json.load(file)
        set_service_log_config(config)
