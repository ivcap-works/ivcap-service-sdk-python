#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Command-line options shared by batch and lambda service runtimes."""

import argparse
import os
import sys
from dataclasses import dataclass

from .ivcap import get_ivcap_url, set_sidecar_delivery_disabled
from .job_file import JobFileOptions, add_job_file_arguments
from .version import get_version


class ServiceArgumentParser(argparse.ArgumentParser):
    """Show service/runtime versions before CLI errors, including unknown flags."""

    def __init__(
        self,
        *,
        service_name: str,
        service_version: str | None = None,
        runtime_name: str | None = None,
        runtime_version: str | None = None,
        **kwargs,
    ):
        super().__init__(description=service_name, **kwargs)
        self.service_version = os.getenv("VERSION") or service_version or "???"
        self.runtime_name = runtime_name
        self.runtime_version = runtime_version

    def error(self, message: str) -> None:
        runtime = (
            f"{self.runtime_name} v{self.runtime_version} | "
            if self.runtime_name and self.runtime_version
            else ""
        )
        self.print_usage(sys.stderr)
        self.exit(
            2,
            f"{self.prog}: {self.description} - service v{self.service_version} - "
            f"{runtime}ivcap-service v{get_version()}: error: {message}\n",
        )
        super().error(message)


def add_common_arguments(
    parser: argparse.ArgumentParser,
    *,
    test_file_help: str | None = None,
    without_sidecar_aliases: tuple[str, ...] = (),
) -> None:
    """Install shared telemetry, job-file and sidecar options on a runtime parser.

    Runtimes can supply their own options before or after calling this function.
    ``without_sidecar_aliases`` preserves any runtime-specific legacy spellings.
    """
    telemetry_group = parser.add_mutually_exclusive_group()
    telemetry_group.add_argument(
        "--with-telemetry",
        action="store_true",
        help="Force-enable OpenTelemetry instrumentation of outbound requests/httpx calls.",
    )
    telemetry_group.add_argument(
        "--without-telemetry",
        action="store_true",
        help="Force-disable OpenTelemetry instrumentation of outbound requests/httpx calls.",
    )
    add_job_file_arguments(parser, test_file_help=test_file_help)
    sidecar_group = parser.add_mutually_exclusive_group()
    sidecar_group.add_argument(
        "--without-sidecar",
        *without_sidecar_aliases,
        dest="without_sidecar",
        action="store_true",
        help="Skip event/result delivery to the sidecar (also set by IVCAP_WITHOUT_SIDECAR).",
    )
    sidecar_group.add_argument(
        "--with-sidecar",
        action="store_true",
        help="Deliver events/results even with --request-file or IVCAP_WITHOUT_SIDECAR; requires IVCAP_BASE_URL.",
    )


@dataclass(frozen=True)
class CommonOptions:
    job_file: JobFileOptions
    with_telemetry: bool | None
    sidecar_disabled: bool
    deliver_result: bool


def resolve_common_options(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    *,
    with_telemetry: bool | None = None,
) -> CommonOptions:
    """Validate shared options and apply the sidecar delivery setting.

    ``deliver_result`` says whether a one-shot job should push its result to
    the sidecar. Runtimes remain responsible for invoking ``push_result`` after
    execution; the shared job-file helper handles local output independently.
    """
    job_file = JobFileOptions.from_args(parser, args)
    sidecar_url = get_ivcap_url()
    if args.with_sidecar and sidecar_url is None:
        parser.error("--with-sidecar requires IVCAP_BASE_URL")
    env_disabled = os.getenv("IVCAP_WITHOUT_SIDECAR", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "y",
        "on",
    )
    disabled = not args.with_sidecar and (
        args.without_sidecar or env_disabled or job_file.is_plain_request
    )
    set_sidecar_delivery_disabled(disabled)
    telemetry = with_telemetry
    if args.without_telemetry:
        telemetry = False
    elif args.with_telemetry:
        telemetry = True
    return CommonOptions(
        job_file=job_file,
        with_telemetry=telemetry,
        sidecar_disabled=disabled,
        deliver_result=sidecar_url is not None
        and (not job_file.is_plain_request or args.with_sidecar),
    )
