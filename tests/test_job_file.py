#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Tests for --request-file / --result-file and the shared job_file helpers."""

import argparse
import json

import pytest
from pydantic import BaseModel, Field

from ivcap_service.ivcap import set_sidecar_delivery_disabled
from ivcap_service.job_file import (
    EXIT_EXECUTION_ERROR,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    JobFileOptions,
    add_job_file_arguments,
    run_job_file,
    wrap_request,
)
from ivcap_service.service import Service, ServiceContact, start_batch_service
from ivcap_service.types import ExecutionError, JobContext


@pytest.fixture(autouse=True)
def _reset_sidecar_flag():
    set_sidecar_delivery_disabled(False)
    yield
    set_sidecar_delivery_disabled(False)


class Req(BaseModel):
    value: str = Field(description="input value")


class Res(BaseModel):
    value: str = Field(description="output value")


def _worker(req: Req, ctxt: JobContext) -> Res:
    if req.value == "boom":
        raise RuntimeError("kaboom")
    return Res(value=req.value.upper())


def _run(monkeypatch, *argv):
    monkeypatch.delenv("IVCAP_BASE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["svc.py", *argv])
    service = Service(
        name="Test Service",
        contact=ServiceContact(name="Test", email="test@example.com"),
    )
    start_batch_service(service, _worker)


def _write(tmp_path, content, name="req.json"):
    p = tmp_path / name
    p.write_text(content if isinstance(content, str) else json.dumps(content))
    return str(p)


def test_request_file_result_to_stdout(tmp_path, monkeypatch, capsys):
    req = _write(tmp_path, {"value": "hi"})
    _run(monkeypatch, "--request-file", req)
    assert json.loads(capsys.readouterr().out)["value"] == "HI"


def test_request_file_result_file(tmp_path, monkeypatch, capsys):
    req = _write(tmp_path, {"value": "hi"})
    out = tmp_path / "result.json"
    _run(monkeypatch, "--request-file", req, "--result-file", str(out))
    assert json.loads(out.read_text())["value"] == "HI"
    assert capsys.readouterr().out == ""
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".result-")] == []


def test_request_file_from_stdin(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO('{"value": "stdin"}'))
    _run(monkeypatch, "--request-file", "-")
    assert json.loads(capsys.readouterr().out)["value"] == "STDIN"


def test_execution_error_exit_1_with_error_json(tmp_path, monkeypatch, capsys):
    req = _write(tmp_path, {"value": "boom"})
    out = tmp_path / "result.json"
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "--request-file", req, "--result-file", str(out))
    assert exc.value.code == EXIT_EXECUTION_ERROR
    err = json.loads(out.read_text())
    assert err["$schema"] == "urn:ivcap:schema.service.error.1"
    assert err["error"] == "kaboom"


def test_invalid_request_exit_2_names_parameter(tmp_path, monkeypatch, capsys):
    req = _write(tmp_path, {"nope": 1})
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "--request-file", req)
    assert exc.value.code == EXIT_INPUT_ERROR
    assert json.loads(capsys.readouterr().out)["parameter"] == "value"


@pytest.mark.parametrize("content", ["{not json", None])
def test_unreadable_request_file_exit_2(tmp_path, monkeypatch, capsys, content):
    path = str(tmp_path / "missing.json") if content is None else _write(tmp_path, content)
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "--request-file", path)
    assert exc.value.code == EXIT_INPUT_ERROR
    assert json.loads(capsys.readouterr().out)["type"] == "InvalidRequestFile"


def test_test_file_still_works_and_honours_result_file(tmp_path, monkeypatch):
    job = _write(tmp_path, wrap_request({"value": "job"}, "urn:ivcap:job:t"), "job.json")
    out = tmp_path / "result.json"
    _run(monkeypatch, "--test-file", job, "--result-file", str(out))
    assert json.loads(out.read_text())["value"] == "JOB"


def test_test_file_missing_key_is_reported_not_raised(tmp_path, monkeypatch, capsys):
    job = _write(tmp_path, {"id": "x"}, "job.json")
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "--test-file", job)
    assert exc.value.code == EXIT_INPUT_ERROR
    assert "in-content-type" in json.loads(capsys.readouterr().out)["error"]


def test_request_file_does_not_contact_sidecar_by_default(tmp_path, monkeypatch):
    import ivcap_service.ivcap as ivcap_mod

    monkeypatch.setattr(
        ivcap_mod.httpx, "post", lambda *a, **k: pytest.fail("sidecar contacted")
    )
    req = _write(tmp_path, {"value": "hi"})
    monkeypatch.setenv("IVCAP_BASE_URL", "http://ivcap.local")
    monkeypatch.setattr("sys.argv", ["svc.py", "--request-file", req])
    start_batch_service(
        Service(name="T", contact=ServiceContact(name="T", email="t@example.com")),
        _worker,
    )


def test_mutually_exclusive_and_result_file_needs_input(tmp_path, monkeypatch):
    parser = argparse.ArgumentParser()
    add_job_file_arguments(parser)
    with pytest.raises(SystemExit):
        JobFileOptions.from_args(
            parser, parser.parse_args(["--test-file", "a", "--request-file", "b"])
        )
    with pytest.raises(SystemExit):
        JobFileOptions.from_args(parser, parser.parse_args(["--result-file", "r"]))


def test_run_job_file_reports_exceptions_as_execution_error(tmp_path, capsys):
    req = _write(tmp_path, {"value": "x"})

    def boom(job):
        raise KeyError("bad")

    code = run_job_file(JobFileOptions(request_file=req), boom)
    assert code == EXIT_EXECUTION_ERROR
    assert json.loads(capsys.readouterr().out)["type"] == "KeyError"
    assert run_job_file(
        JobFileOptions(request_file=req), lambda j: ExecutionError(error="e", type="T")
    ) == EXIT_EXECUTION_ERROR
    assert run_job_file(JobFileOptions(request_file=req), lambda j: Res(value="ok")) == EXIT_OK
