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


def set_service_log_config(config: Any):
    global LOGGING_CONFIG
    LOGGING_CONFIG = config
    dictConfig(LOGGING_CONFIG)


def logging_init(cfg_path: str | None = None):
    if not cfg_path:
        script_dir = os.path.dirname(__file__)
        cfg_path = os.path.join(script_dir, "logging.json")

    with open(cfg_path) as file:
        config = json.load(file)
        set_service_log_config(config)
