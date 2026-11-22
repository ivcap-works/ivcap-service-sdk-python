#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""
Dataset worker function (used for the 'dataset' section of a 'test-batch'
Request).

Returns the content of a named file that is expected to be available on the
server under '${DATASET_DIR}/<name>'. 'DATASET_DIR' is read from the
environment and defaults to '/dataset'.
"""

import mimetypes
import os
import stat
from pathlib import Path

from pydantic import BaseModel, Field

from ivcap_service import JobContext

DEFAULT_DATASET_DIR = "/dataset"


class DatasetTester(BaseModel):
    name: str = Field(description="Name of the file within the dataset directory")


class FileInfo(BaseModel):
    name: str = Field(..., description="name of the file")
    type: str = Field(
        ...,
        description="MIME type guessed from the file name, 'application/octet-stream' if unknown",
    )
    size: int = Field(..., description="size of the file in bytes")
    mode: str = Field(..., description="permission bits in octal, e.g. '0644'")
    permissions: str = Field(..., description="symbolic permissions, e.g. '-rw-r--r--'")


class DatasetResult(BaseModel):
    name: str = Field(..., description="name of the file that was read")
    content: str = Field(..., description="content of the file")
    files: list[FileInfo] = Field(
        ...,
        description="top-level files of the dataset directory, sorted by name, with their stats",
    )


def dataset_dir() -> Path:
    """Return the resolved dataset directory ('DATASET_DIR' or the default)."""
    return Path(os.environ.get("DATASET_DIR", DEFAULT_DATASET_DIR)).resolve()


def dataset_path(name: str) -> Path:
    """Resolve 'name' inside the dataset directory, rejecting paths that escape it."""
    base = dataset_dir()
    path = (base / name).resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"dataset name '{name}' is outside the dataset directory")
    return path


def file_info(path: Path) -> FileInfo:
    """Return the name, MIME type, size and permissions of the file at 'path'."""
    st = path.stat()
    return FileInfo(
        name=path.name,
        type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        size=st.st_size,
        mode=f"{stat.S_IMODE(st.st_mode):04o}",
        permissions=stat.filemode(st.st_mode),
    )


def list_top_level_files() -> list[FileInfo]:
    """Return the stats of the regular files directly inside the dataset directory, sorted by name."""
    return [file_info(p) for p in sorted(dataset_dir().iterdir()) if p.is_file()]


def get_dataset(req: DatasetTester, ctxt: JobContext) -> DatasetResult:
    """
    Returns the content of the file 'req.name' from the dataset directory, together
    with the names of all top-level files in that directory.

    :param req: DatasetTester object containing the name of the file to read.
    :return: a DatasetResult with the file name, its content and the top-level file names.
    """
    with ctxt.report.step("dataset", message=f"reading {req.name}"):
        content = dataset_path(req.name).read_text()
        files = list_top_level_files()
    return DatasetResult(name=req.name, content=content, files=files)
