#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
import json
import logging

import pytest
from pydantic import BaseModel

from ivcap_service import ExecutionError, InputError
from ivcap_service.service import create_service_context, do_job


class DummySpan:
    def __init__(self):
        self.attributes = {}

    def set_attribute(self, k, v):
        self.attributes[k] = v

    def record_exception(self, exc):
        pass

    def set_status(self, status):
        pass


class DummySpanCM:
    def __init__(self, span: DummySpan):
        self.span = span

    def __enter__(self):
        return self.span

    def __exit__(self, exc_type, exc, tb):
        return False


class DummyTracer:
    def __init__(self, span: DummySpan):
        self.span = span

    def start_as_current_span(self, name: str):
        return DummySpanCM(self.span)


def test_job_span_tags_job_id_and_service_id(monkeypatch: pytest.MonkeyPatch):
    """`_job_span()` should tag the span with both `ivcap.job_id` and, when
    available, `ivcap.service_id` (sourced from `IVCAP_SERVICE_ID`)."""

    from ivcap_service import service

    span = DummySpan()
    tracer = DummyTracer(span)

    monkeypatch.setitem(
        __import__("sys").modules,
        "opentelemetry",
        type(
            "otel",
            (),
            {"trace": type("trace", (), {"get_tracer": lambda name: tracer})},
        )(),
    )

    job_uuid = "eb22f1f3-b208-4fc3-984e-95c88bf30a8a"
    service_uuid = "3678e5f1-8fb7-5ad6-b65b-8bd8c23c0948"
    with service._job_span(
        f"urn:ivcap:job:{job_uuid}", f"urn:ivcap:service:{service_uuid}"
    ) as s:
        assert s is span

    assert span.attributes["ivcap.job_id"] == job_uuid
    assert span.attributes["ivcap.service_id"] == service_uuid


def test_job_span_without_service_id(monkeypatch: pytest.MonkeyPatch):
    """When no service_id is available, only job_id should be tagged."""

    from ivcap_service import service

    span = DummySpan()
    tracer = DummyTracer(span)

    monkeypatch.setitem(
        __import__("sys").modules,
        "opentelemetry",
        type(
            "otel",
            (),
            {"trace": type("trace", (), {"get_tracer": lambda name: tracer})},
        )(),
    )

    job_uuid = "eb22f1f3-b208-4fc3-984e-95c88bf30a8a"
    with service._job_span(job_uuid) as s:
        assert s is span

    assert span.attributes["ivcap.job_id"] == job_uuid
    assert "ivcap.service_id" not in span.attributes


def test_get_service_id_reads_env(monkeypatch: pytest.MonkeyPatch):
    from ivcap_service.service import _get_service_id

    monkeypatch.delenv("IVCAP_SERVICE_ID", raising=False)
    assert _get_service_id() is None

    monkeypatch.setenv("IVCAP_SERVICE_ID", "urn:ivcap:service:xyz")
    assert _get_service_id() == "urn:ivcap:service:xyz"


@pytest.mark.parametrize(
    ("error_type", "parameter"),
    [(InputError, None), (InputError, "dataset"), (ValueError, None)],
)
def test_do_job_distinguishes_input_errors(error_type, parameter, caplog):
    class Request(BaseModel):
        dataset: str

    def worker(req: Request) -> Request:
        message = f"Unknown dataset: {req.dataset}"
        if parameter is not None:
            raise InputError(message, parameter=parameter)
        raise error_type(message)

    logger = logging.getLogger(__name__)
    ctxt = create_service_context(worker, logger)
    job = {
        "id": "job-123",
        "in-content-type": "application/json",
        "in-content": {"dataset": "example"},
    }
    with caplog.at_level(logging.INFO, logger=logger.name):
        result = do_job(job, ctxt)

    assert isinstance(result, ExecutionError)
    assert result.error == "Unknown dataset: example"
    assert result.type == error_type.__name__
    payload = json.loads(result.model_dump_json(by_alias=True))
    if parameter is None:
        assert "parameter" not in payload
    else:
        assert payload["parameter"] == parameter
    failure_log = caplog.records[-1]
    if error_type is InputError:
        assert result.traceback is None
        assert failure_log.levelno == logging.INFO
        assert "input error" in failure_log.getMessage()
        assert failure_log.exc_info is None
    else:
        assert "ValueError: Unknown dataset: example" in result.traceback
        assert failure_log.levelno == logging.WARNING
