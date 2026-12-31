#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Shared CLI contract for batch and lambda runtimes."""

import pytest

from ivcap_service import (
    Service,
    ServiceArgumentParser,
    ServiceContact,
    add_common_arguments,
    is_sidecar_delivery_disabled,
    resolve_common_options,
    set_sidecar_delivery_disabled,
)
from ivcap_service.service import start_batch_service
from ivcap_service.version import get_version


@pytest.fixture(autouse=True)
def _reset_sidecar():
    set_sidecar_delivery_disabled(False)
    yield
    set_sidecar_delivery_disabled(False)


def _parser():
    parser = ServiceArgumentParser(
        service_name="Test Lambda",
        service_version="1.2.3",
        runtime_name="ivcap-lambda",
        runtime_version="0.8.21",
    )
    add_common_arguments(parser, without_sidecar_aliases=("--test-without-sidecar",))
    return parser


def test_unknown_flag_reports_service_and_both_sdk_versions(capsys, monkeypatch):
    monkeypatch.delenv("VERSION", raising=False)
    parser = _parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--not-a-flag"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "Test Lambda - service v1.2.3" in err
    assert "ivcap-lambda v0.8.21" in err
    assert f"ivcap-service v{get_version()}" in err
    assert "unrecognized arguments: --not-a-flag" in err


def test_version_env_overrides_declared_service_version(capsys, monkeypatch):
    monkeypatch.setenv("VERSION", "2.3.4")
    parser = _parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--not-a-flag"])
    assert "service v2.3.4" in capsys.readouterr().err


@pytest.mark.parametrize("env_disabled", [False, True])
def test_explicit_sidecar_overrides_request_and_env(monkeypatch, env_disabled):
    monkeypatch.setenv("IVCAP_BASE_URL", "http://ivcap.local")
    if env_disabled:
        monkeypatch.setenv("IVCAP_WITHOUT_SIDECAR", "1")
    else:
        monkeypatch.delenv("IVCAP_WITHOUT_SIDECAR", raising=False)
    parser = _parser()
    args = parser.parse_args(["--request-file", "req.json", "--with-sidecar"])
    opts = resolve_common_options(parser, args)
    assert opts.job_file.is_plain_request
    assert not opts.sidecar_disabled
    assert opts.deliver_result
    assert not is_sidecar_delivery_disabled()


def test_plain_request_disables_sidecar_by_default(monkeypatch):
    monkeypatch.setenv("IVCAP_BASE_URL", "http://ivcap.local")
    monkeypatch.delenv("IVCAP_WITHOUT_SIDECAR", raising=False)
    parser = _parser()
    opts = resolve_common_options(parser, parser.parse_args(["--request-file", "x"]))
    assert opts.sidecar_disabled
    assert not opts.deliver_result
    assert is_sidecar_delivery_disabled()


def test_sidecar_alias_and_telemetry_flags(monkeypatch):
    monkeypatch.setenv("IVCAP_BASE_URL", "http://ivcap.local")
    parser = _parser()
    opts = resolve_common_options(
        parser, parser.parse_args(["--test-without-sidecar", "--without-telemetry"])
    )
    assert opts.sidecar_disabled
    assert opts.with_telemetry is False


def test_missing_sidecar_url_reports_versions(capsys, monkeypatch):
    monkeypatch.delenv("IVCAP_BASE_URL", raising=False)
    parser = _parser()
    with pytest.raises(SystemExit):
        resolve_common_options(parser, parser.parse_args(["--with-sidecar"]))
    err = capsys.readouterr().err
    assert "service v" in err
    assert f"ivcap-service v{get_version()}" in err
    assert "--with-sidecar requires IVCAP_BASE_URL" in err


def test_batch_parser_error_reports_versions(monkeypatch, capsys):
    monkeypatch.delenv("VERSION", raising=False)
    monkeypatch.setattr("sys.argv", ["batch_service.py", "--unknown-flag"])
    service = Service(
        name="Batch Test",
        version="4.5.6",
        contact=ServiceContact(name="Test", email="test@example.com"),
    )
    with pytest.raises(SystemExit) as exc:
        start_batch_service(service, lambda: None)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "Batch Test - service v4.5.6" in err
    assert f"ivcap-service v{get_version()}" in err
    assert "unrecognized arguments: --unknown-flag" in err
