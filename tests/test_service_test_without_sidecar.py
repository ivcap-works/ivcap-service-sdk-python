#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""End-to-end test for the `--without-sidecar` CLI flag."""

import json

import pytest
from pydantic import BaseModel, Field

import ivcap_service.ivcap as ivcap_mod
from ivcap_service.ivcap import (
    is_sidecar_delivery_disabled,
    set_sidecar_delivery_disabled,
)
from ivcap_service.service import Service, ServiceContact, start_batch_service
from ivcap_service.types import JobContext


@pytest.fixture(autouse=True)
def _reset_sidecar_disabled_flag():
    set_sidecar_delivery_disabled(False)
    yield
    set_sidecar_delivery_disabled(False)


class Req(BaseModel):
    value: str = Field(description="input value")


class Res(BaseModel):
    value: str = Field(description="output value")


def _worker(req: Req, ctxt: JobContext) -> Res:
    ctxt.report.step_started("noop", message="starting")
    ctxt.report.step_finished("noop", message="done")
    return Res(value=req.value.upper())


@pytest.mark.parametrize("env_value", ["1", "true", "YES"])
def test_without_sidecar_env_disables_delivery(
    tmp_path, monkeypatch: pytest.MonkeyPatch, env_value: str
):
    """IVCAP_WITHOUT_SIDECAR must have the same effect as --without-sidecar."""

    monkeypatch.setenv("IVCAP_BASE_URL", "http://ivcap.local")
    monkeypatch.setenv("IVCAP_WITHOUT_SIDECAR", env_value)

    job_file = tmp_path / "job.json"
    job_file.write_text(
        json.dumps(
            {
                "id": "urn:ivcap:job:test-2",
                "in-content-type": "application/json",
                "in-content": {"value": "hello"},
            }
        )
    )

    monkeypatch.setattr(
        ivcap_mod.httpx,
        "post",
        lambda *a, **kw: pytest.fail("httpx.post should not have been called"),
    )
    monkeypatch.setattr("sys.argv", ["batch_service.py", "--test-file", str(job_file)])

    service = Service(
        name="Test Service",
        contact=ServiceContact(name="Test", email="test@example.com"),
    )

    start_batch_service(service, _worker)

    assert is_sidecar_delivery_disabled() is True


def test_without_sidecar_flag_disables_delivery(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    """Running with --test-file --without-sidecar must never attempt any
    HTTP call to the sidecar, even though IVCAP_BASE_URL is configured."""

    monkeypatch.setenv("IVCAP_BASE_URL", "http://ivcap.local")

    job_file = tmp_path / "job.json"
    job_file.write_text(
        json.dumps(
            {
                "id": "urn:ivcap:job:test-1",
                "in-content-type": "application/json",
                "in-content": {"value": "hello"},
            }
        )
    )

    called = False

    def _fake_post(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("httpx.post should not have been called")

    monkeypatch.setattr(ivcap_mod.httpx, "post", _fake_post)

    monkeypatch.setattr(
        "sys.argv",
        [
            "batch_service.py",
            "--test-file",
            str(job_file),
            "--without-sidecar",
        ],
    )

    service = Service(
        name="Test Service",
        contact=ServiceContact(name="Test", email="test@example.com"),
    )

    # `--test-file` mode runs the job once, prints the result and returns
    # normally (no sys.exit()).
    start_batch_service(service, _worker)

    assert called is False
    assert is_sidecar_delivery_disabled() is True


@pytest.mark.parametrize("file_flag", ["--request-file", "--test-file"])
@pytest.mark.parametrize("disable_env", [False, True])
def test_with_sidecar_delivers_events_and_result(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys, file_flag, disable_env
):
    monkeypatch.setenv("IVCAP_BASE_URL", "http://ivcap.local")
    if disable_env:
        monkeypatch.setenv("IVCAP_WITHOUT_SIDECAR", "1")
    else:
        monkeypatch.delenv("IVCAP_WITHOUT_SIDECAR", raising=False)
    job_file = tmp_path / "job.json"
    content = {"value": "hello"}
    if file_flag == "--test-file":
        content = {
            "id": "urn:ivcap:job:test-1",
            "in-content-type": "application/json",
            "in-content": content,
        }
    job_file.write_text(json.dumps(content))
    posts = []

    class Response:
        def raise_for_status(self):
            pass

    def fake_post(*args, **kwargs):
        posts.append(kwargs)
        return Response()

    monkeypatch.setattr(ivcap_mod.httpx, "post", fake_post)
    monkeypatch.setattr(
        "sys.argv", ["batch_service.py", file_flag, str(job_file), "--with-sidecar"]
    )
    service = Service(
        name="Test Service",
        contact=ServiceContact(name="Test", email="test@example.com"),
    )
    start_batch_service(service, _worker)

    assert is_sidecar_delivery_disabled() is False
    assert len(posts) == 3  # two step events and the result
    assert "/events/" in posts[0]["url"]
    assert "/events/" in posts[1]["url"]
    assert "/results/" in posts[2]["url"]
    assert posts[2]["content"] == '{"value":"HELLO"}'
    assert json.loads(capsys.readouterr().out)["value"] == "HELLO"


def test_with_sidecar_requires_url(tmp_path, monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.delenv("IVCAP_BASE_URL", raising=False)
    monkeypatch.setattr(
        "sys.argv",
        [
            "batch_service.py",
            "--request-file",
            str(tmp_path / "req.json"),
            "--with-sidecar",
        ],
    )
    service = Service(
        name="Test Service",
        contact=ServiceContact(name="Test", email="test@example.com"),
    )
    with pytest.raises(SystemExit) as exc:
        start_batch_service(service, _worker)
    assert exc.value.code == 2
    assert "--with-sidecar requires IVCAP_BASE_URL" in capsys.readouterr().err


def test_sidecar_flags_are_mutually_exclusive(monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.setattr(
        "sys.argv", ["batch_service.py", "--with-sidecar", "--without-sidecar"]
    )
    service = Service(
        name="Test Service",
        contact=ServiceContact(name="Test", email="test@example.com"),
    )
    with pytest.raises(SystemExit) as exc:
        start_batch_service(service, _worker)
    assert exc.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err
