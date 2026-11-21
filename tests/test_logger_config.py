#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
import logging

from ivcap_service.logger import (
    SuppressSidecarEventsFilter,
    _merge_log_config,
    _sdk_default_config,
    set_service_log_config,
)


def test_sidecar_events_filter_drops_only_events_messages():
    f = SuppressSidecarEventsFilter()
    events = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        'HTTP Request: POST http://ivcap.local/events/abc "HTTP/1.1 200 OK"',
        None,
        None,
    )
    other = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        'HTTP Request: GET http://ivcap.local/next_job "HTTP/1.1 200 OK"',
        None,
        None,
    )
    assert f.filter(events) is False
    assert f.filter(other) is True


def test_merge_keeps_sdk_filters_and_loggers_when_service_overrides():
    base = {
        "filters": {"sdk_f": {"()": "x.Sdk"}},
        "loggers": {"httpx": {"level": "INFO", "filters": ["sdk_f"]}},
        "root": {"level": "INFO"},
    }
    overlay = {
        "filters": {"svc_f": {"()": "x.Svc"}},
        "loggers": {"app": {"level": "DEBUG"}},
        "root": {"level": "WARNING"},
    }
    merged = _merge_log_config(base, overlay)
    assert set(merged["filters"]) == {"sdk_f", "svc_f"}
    assert set(merged["loggers"]) == {"httpx", "app"}
    assert merged["root"] == {"level": "WARNING"}


def test_service_config_keeps_sidecar_filter_attached_to_httpx():
    service_cfg = {"version": 1, "loggers": {"app": {"level": "DEBUG"}}}
    set_service_log_config(service_cfg)
    httpx_logger = logging.getLogger("httpx")
    assert any(isinstance(f, SuppressSidecarEventsFilter) for f in httpx_logger.filters)
    assert "httpx" in _sdk_default_config()["loggers"]
