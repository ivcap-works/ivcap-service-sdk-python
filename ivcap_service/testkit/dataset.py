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

import os
from pathlib import Path

from pydantic import BaseModel, Field

from ivcap_service import JobContext

DEFAULT_DATASET_DIR = "/dataset"


class DatasetTester(BaseModel):
    name: str = Field(description="Name of the file within the dataset directory")


class DatasetResult(BaseModel):
    name: str = Field(..., description="name of the file that was read")
    content: str = Field(..., description="content of the file")


def dataset_path(name: str) -> Path:
    """Resolve 'name' inside the dataset directory, rejecting paths that escape it."""
    base = Path(os.environ.get("DATASET_DIR", DEFAULT_DATASET_DIR)).resolve()
    path = (base / name).resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"dataset name '{name}' is outside the dataset directory")
    return path


def get_dataset(req: DatasetTester, ctxt: JobContext) -> DatasetResult:
    """
    Returns the content of the file 'req.name' from the dataset directory.

    :param req: DatasetTester object containing the name of the file to read.
    :return: a DatasetResult with the file name and its content.
    """
    with ctxt.report.step("dataset", message=f"reading {req.name}"):
        content = dataset_path(req.name).read_text()
    return DatasetResult(name=req.name, content=content)
