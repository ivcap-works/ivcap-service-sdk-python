#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from ivcap_service.testkit.dataset import (
    DatasetTester,
    get_dataset,
    list_top_level_files,
)


def _ctxt():
    report = SimpleNamespace(step=lambda *args, **kwargs: nullcontext())
    return SimpleNamespace(report=report)


@pytest.fixture
def dataset_dir(tmp_path, monkeypatch):
    (tmp_path / "b.txt").write_text("bee")
    (tmp_path / "a.txt").write_text("ay")
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "nested.txt").write_text("nested")
    monkeypatch.setenv("DATASET_DIR", str(tmp_path))
    return tmp_path


def test_list_top_level_files_sorted_and_excludes_directories(dataset_dir):
    assert [f.name for f in list_top_level_files()] == ["a.txt", "b.txt"]


def test_list_top_level_files_reports_stats(dataset_dir):
    os.chmod(dataset_dir / "b.txt", 0o640)

    files = {f.name: f for f in list_top_level_files()}

    assert files["a.txt"].type == "text/plain"
    assert files["a.txt"].size == 2
    assert files["b.txt"].size == 3
    assert files["b.txt"].mode == "0640"
    assert files["b.txt"].permissions == "-rw-r-----"


def test_list_top_level_files_unknown_type_is_octet_stream(dataset_dir):
    (dataset_dir / "data.unknownext").write_bytes(b"\x00\x01")

    files = {f.name: f for f in list_top_level_files()}

    assert files["data.unknownext"].type == "application/octet-stream"


def test_get_dataset_returns_content_and_top_level_files(dataset_dir):
    result = get_dataset(DatasetTester(name="a.txt"), _ctxt())

    assert result.name == "a.txt"
    assert result.content == "ay"
    assert [f.name for f in result.files] == ["a.txt", "b.txt"]
