#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Run a single job from the command line (``--test-file`` / ``--request-file``).

This module holds everything that does not depend on *how* a job is executed,
so that ``ivcap_service`` and libraries built on top of it (e.g.
``ivcap_lambda``) share one implementation of the command line contract:

``--test-file PATH|-``
    A complete IVCAP job (``id``, ``in-content-type``, ``in-content``).
``--request-file PATH|-``
    Just the request body, i.e. the JSON the service's input model describes.
    It is wrapped into a job internally.
``--result-file PATH``
    Where to write the result (default: stdout). Written atomically.

The process exit code reports the outcome (see ``EXIT_*``). On any error the
result file (or stdout) holds an ``urn:ivcap:schema.service.error.1`` document.

Typical use inside a ``start_*`` function::

    add_job_file_arguments(parser)
    ...
    opts = JobFileOptions.from_args(parser, args)
    if opts.active:
        sys.exit(run_job_file(opts, lambda job: do_job(job, ctxt)) or None)
"""

import argparse
import json
import os
import sys
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from .types import ErrorCategory, ExecutionError, error_from_exception

EXIT_OK = 0
EXIT_EXECUTION_ERROR = 1
"""The job ran but failed (``ExecutionError``)."""
EXIT_INPUT_ERROR = 2
"""The request was unusable: unreadable/invalid file or failed validation."""

_DEFAULT_TEST_FILE_HELP = "path to job file for testing service, or '-' to read the job from stdin"


class JobFileError(Exception):
    """The job/request file could not be read or is malformed."""

    def __init__(self, message: str, error_type: str = "InvalidRequestFile"):
        super().__init__(message)
        self.error_type = error_type


def add_job_file_arguments(
    parser: argparse.ArgumentParser, *, test_file_help: str | None = None
) -> None:
    """Add ``--test-file``, ``--request-file`` and ``--result-file`` to `parser`."""
    parser.add_argument(
        "--test-file",
        type=str,
        help=test_file_help or _DEFAULT_TEST_FILE_HELP,
    )
    parser.add_argument(
        "--request-file",
        type=str,
        help=(
            "run the service once on a plain request (the JSON for the service's "
            "input model, without the job envelope), or '-' to read it from stdin, "
            "then exit. Events/results are not sent to a sidecar unless "
            "--with-sidecar is set. Exit code: "
            f"{EXIT_OK} ok, {EXIT_EXECUTION_ERROR} execution error, "
            f"{EXIT_INPUT_ERROR} invalid request; errors are reported as JSON "
            "in the result"
        ),
    )
    parser.add_argument(
        "--result-file",
        type=str,
        help=(
            "write the result (or error) JSON to this file instead of stdout; "
            "only valid together with --test-file or --request-file"
        ),
    )


@dataclass(frozen=True)
class JobFileOptions:
    test_file: str | None = None
    request_file: str | None = None
    result_file: str | None = None

    @classmethod
    def from_args(
        cls, parser: argparse.ArgumentParser, args: argparse.Namespace
    ) -> "JobFileOptions":
        """Collect the options from parsed `args`, reporting misuse via `parser.error`."""
        opts = cls(
            test_file=getattr(args, "test_file", None),
            request_file=getattr(args, "request_file", None),
            result_file=getattr(args, "result_file", None),
        )
        if opts.test_file is not None and opts.request_file is not None:
            parser.error("--test-file and --request-file are mutually exclusive")
        if opts.result_file is not None and not opts.active:
            parser.error("--result-file requires --test-file or --request-file")
        return opts

    @property
    def active(self) -> bool:
        """True if a single job should be run instead of starting the service."""
        return self.test_file is not None or self.request_file is not None

    @property
    def is_plain_request(self) -> bool:
        """True for ``--request-file``: local by default unless explicitly overridden."""
        return self.request_file is not None


def _read_json(path: str) -> Any:
    try:
        if path == "-":
            return json.load(sys.stdin)
        with open(path) as f:
            return json.load(f)
    except OSError as ex:
        raise JobFileError(f"cannot read '{path}': {ex.strerror or ex}") from ex
    except json.JSONDecodeError as ex:
        src = "stdin" if path == "-" else f"'{path}'"
        raise JobFileError(f"{src} is not valid JSON: {ex}") from ex


def wrap_request(request: Any, job_id: str | None = None) -> dict[str, Any]:
    """Wrap a plain request body into the job format used by ``--test-file``."""
    return {
        "id": job_id or f"urn:ivcap:job:{uuid.uuid4()}",
        "in-content-type": "application/json",
        "in-content": request,
    }


def load_job(opts: JobFileOptions) -> dict[str, Any]:
    """Return the job described by `opts` (always in full job format)."""
    if opts.request_file is not None:
        return wrap_request(_read_json(opts.request_file))
    if opts.test_file is None:
        raise JobFileError("neither --test-file nor --request-file given")
    job = _read_json(opts.test_file)
    if not isinstance(job, dict):
        raise JobFileError("job file must hold a JSON object")
    for key in ("in-content-type", "in-content"):
        if key not in job:
            raise JobFileError(f"job file is missing '{key}'")
    return job


def exit_code_for(result: Any) -> int:
    """Exit code for a job result: success, execution error or input error."""
    if isinstance(result, ExecutionError):
        if result.category == ErrorCategory.INVALID_REQUEST:
            return EXIT_INPUT_ERROR
        return EXIT_EXECUTION_ERROR
    return EXIT_OK


def _default_render(result: Any) -> str:
    if isinstance(result, BaseModel):
        return result.model_dump_json(indent=2, by_alias=True)
    return json.dumps(result, indent=2)


def write_result(text: str, result_file: str | None) -> None:
    """Write `text` to `result_file` (atomically) or, if None, to stdout."""
    if result_file is None:
        print(text)
        return
    directory = os.path.dirname(os.path.abspath(result_file))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".result-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.write("\n")
        os.replace(tmp, result_file)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def run_job_file(
    opts: JobFileOptions,
    execute: Callable[[dict[str, Any]], Any],
    *,
    render: Callable[[Any], str] | None = None,
) -> int:
    """Run the job given by `opts` and publish the outcome; return the exit code.

    Args:
        opts: what to run and where to put the result
        execute: runs one job (full job format) and returns its result - a
            pydantic model, normally either the output model or an
            ``ExecutionError``. It may raise; that is reported as an error.
        render: turns a result into the text to write (default: JSON by alias)

    Errors never escape as tracebacks: they are written to the result
    destination as ``ExecutionError`` JSON and reflected in the exit code.
    """
    result: Any
    try:
        result = execute(load_job(opts))
    except JobFileError as ex:
        result = ExecutionError(
            error=str(ex),
            type=ex.error_type,
            category=ErrorCategory.INVALID_REQUEST,
        )
    except Exception as ex:
        result = error_from_exception(ex)
    write_result((render or _default_render)(result), opts.result_file)
    return exit_code_for(result)
