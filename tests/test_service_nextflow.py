#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Nextflow process handoff at batch service startup."""

import os
import subprocess
import sys

import pytest

from ivcap_service.service import start_batch_service


def test_nextflow_handoff_execs_original_arguments_before_parsing(monkeypatch):
    command = (
        "bash /workspace/run/work/0e/f9/.command.run 2>&1 "
        "| tee /workspace/run/work/0e/f9/.command.log"
    )
    argv = ["batch_service.py", "/bin/bash", "-ue", "-c", command]
    monkeypatch.setenv("IS_NEXTFLOW_PROCESS", "1")
    monkeypatch.setattr(sys, "argv", argv)

    class ExecCalled(Exception):
        pass

    def fake_execvpe(file, args, env):
        assert file == "/bin/bash"
        assert args == argv[1:]
        assert "IS_NEXTFLOW_PROCESS" not in env
        assert os.environ["IS_NEXTFLOW_PROCESS"] == "1"
        raise ExecCalled

    monkeypatch.setattr(os, "execvpe", fake_execvpe)
    with pytest.raises(ExecCalled):
        start_batch_service(None, None)


def test_nextflow_handoff_requires_command(monkeypatch):
    monkeypatch.setenv("IS_NEXTFLOW_PROCESS", "1")
    monkeypatch.setattr(sys, "argv", ["batch_service.py"])
    with pytest.raises(ValueError, match="requires a command"):
        start_batch_service(None, None)


def test_nextflow_handoff_replaces_process_and_preserves_exit_code():
    child = (
        "import os, sys; "
        "print(sys.argv[1]); "
        "print(os.getenv('IS_NEXTFLOW_PROCESS', 'unset')); "
        "sys.exit(7)"
    )
    env = os.environ.copy()
    env["IS_NEXTFLOW_PROCESS"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from ivcap_service.service import start_batch_service; start_batch_service(None, None)",
            sys.executable,
            "-c",
            child,
            "callback argument",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 7, result.stderr
    assert result.stdout.splitlines() == ["callback argument", "unset"]
