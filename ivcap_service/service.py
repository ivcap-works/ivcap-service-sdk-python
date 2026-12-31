#
# Copyright (c) 2025 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#

import argparse
import os
import sys
import time
import traceback
from collections.abc import Callable
from contextlib import contextmanager
from logging import Logger
from typing import Any

import httpx
import requests
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .aspect_ref import ASPECT_RESOLVER_CONTEXT_KEY, make_aspect_resolver
from .context import JobContext, otel_instrument, set_context
from .events import create_event_reporter, set_event_reporter_factory
from .exceptions import InputError
from .ivcap import (
    SidecarReporter,
    get_ivcap_url,
    push_result,
    set_sidecar_delivery_disabled,
    verify_result,
)
from .job_file import JobFileOptions, add_job_file_arguments, run_job_file
from .logger import getLogger
from .openobserve import init_openobserve_from_env, maybe_create_runtime_metrics
from .otel_ids import otel_uuid
from .tool_definition import print_tool_definition  # Import the requests library
from .types import ExecutionError, error_from_exception
from .utils import get_function_return_type, get_input_type
from .version import get_version


def _get_service_id() -> str | None:
    """Best-effort lookup of this service's IVCAP URN.

    Sourced from the `IVCAP_SERVICE_ID` env var (the same variable used
    elsewhere, e.g. in `service_definition.py`, to identify the service).
    """
    return os.getenv("IVCAP_SERVICE_ID")


@contextmanager
def _job_span(job_id: str, service_id: str | None = None):
    """Create a best-effort OpenTelemetry span for a job execution.

    This SDK is usable without telemetry enabled/configured, so span creation
    must never break job execution.
    """

    try:
        from opentelemetry import trace

        tracer = trace.get_tracer("ivcap_service.service")
        span_cm = tracer.start_as_current_span("ivcap.job")
    except Exception:
        # No OTEL installed/configured (or other OTEL issue) => proceed without a span.
        yield None
        return

    # Only the span *setup* is best-effort: exceptions raised by the job body
    # must propagate (a second `yield` inside an `except` would turn them into
    # "generator didn't stop after throw()").
    with span_cm as span:
        try:
            if job_uuid := otel_uuid(job_id, "job"):
                span.set_attribute("ivcap.job_id", job_uuid)
            if service_id:
                if service_uuid := otel_uuid(service_id, "service"):
                    span.set_attribute("ivcap.service_id", service_uuid)
        except Exception:
            pass
        yield span


def _span_set_outcome(
    span: Any,
    *,
    ok: bool,
    error_type: str | None = None,
    error: str | None = None,
):
    """Attach a success/error outcome to a span (best-effort)."""

    if span is None:
        return

    try:
        span.set_attribute("ivcap.ok", ok)
        if error_type is not None:
            span.set_attribute("ivcap.error_type", error_type)
        if error is not None:
            span.set_attribute("ivcap.error", error)
    except Exception:
        # Span implementations should not break job execution.
        return

    try:
        from opentelemetry.trace import Status, StatusCode

        if ok:
            span.set_status(Status(StatusCode.OK))
        else:
            span.set_status(Status(StatusCode.ERROR, description=error or "error"))
    except Exception:
        pass


class ServiceContact(BaseModel):
    name: str = Field(description="name of the contact person")
    email: str = Field(description="email address of the contact person")
    url: str | None = Field(default=None, description="url of the contact person")


class ServiceLicense(BaseModel):
    name: str = Field(description="name of the license")
    url: str | None = Field(default=None, description="url to the license text")


class Service(BaseModel):
    name: str = Field(description="name of the service")
    version: str | None = Field(
        default=os.environ.get("VERSION", "???"), description="version of the service"
    )
    contact: ServiceContact = Field(description="contact details of the service")
    license: ServiceLicense | None = Field(
        default=None, description="license of the service"
    )


# Number of attempt to request a new job before giving up
MAX_REQUEST_JOB_ATTEMPTS = 4


class ServiceContext(BaseModel):
    worker_fn: Callable[..., Any]
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    fn_add_job_context: str | None
    job_context: JobContext | None = None
    logger: Logger

    model_config = ConfigDict(arbitrary_types_allowed=True)


def wait_for_work(svc_ctxt: ServiceContext):
    ivcap_url = get_ivcap_url()
    if ivcap_url is None:
        svc_ctxt.logger.warning("no ivcap url found - cannot request work")
        return
    url = f"{ivcap_url}/next_job"
    logger = svc_ctxt.logger
    logger.info(f"... checking for work at '{url}'")
    runtime_metrics = maybe_create_runtime_metrics()
    service_id = _get_service_id()
    try:
        while True:
            result = None
            job_id = "unknown_job_id"
            try:
                job_start = time.time()
                (response, job_authorization) = fetch_job(url, logger)
                job = response.json()
                schema = job.get("$schema", "")
                if schema.startswith("urn:ivcap:schema.service.batch.done"):
                    logger.info("no more jobs - we are done")
                    sys.exit(0)

                job_id = job.get("id", "unknown_job_id")
                with _job_span(job_id, service_id) as span:
                    try:
                        raw_result = do_job(job, svc_ctxt, job_authorization)
                        result = verify_result(raw_result, job_id, logger)

                        if isinstance(result, ExecutionError):
                            _span_set_outcome(
                                span,
                                ok=False,
                                error_type=result.type,
                                error=result.error,
                            )
                        else:
                            _span_set_outcome(span, ok=True)
                    except Exception as e:
                        # Convert unexpected exceptions into an ExecutionError,
                        # but also record them on the span.
                        logger.warning("job %s failed - %s", job_id, e, exc_info=True)
                        try:
                            if span is not None:
                                span.record_exception(e)
                        except Exception:
                            pass
                        _span_set_outcome(
                            span,
                            ok=False,
                            error_type=type(e).__name__,
                            error=str(e),
                        )
                        result = ExecutionError(
                            error=str(e),
                            type=type(e).__name__,
                            traceback=traceback.format_exc(),
                        )

                    # Record metrics + push result as part of the job span
                    # (so traces include the full job lifecycle).
                    ok = not isinstance(result, ExecutionError)
                    if runtime_metrics is not None:
                        runtime_metrics.record_job(
                            duration_seconds=time.time() - job_start,
                            ok=ok,
                            error_type=result.type
                            if isinstance(result, ExecutionError)
                            else None,
                        )

                    if result is not None:
                        logger.info(f"job {job_id} finished, sending result message")
                        push_result(result, job_id, None)
            except Exception as e:
                # This only captures failures *outside* the per-job span, such as
                # networking/parse errors while fetching the job.
                result = ExecutionError(
                    error=str(e),
                    type=type(e).__name__,
                    traceback=traceback.format_exc(),
                )
                logger.warning(f"job {job_id} failed - {result.error}")
                if runtime_metrics is not None:
                    runtime_metrics.record_job(
                        duration_seconds=time.time() - job_start,
                        ok=False,
                        error_type=type(e).__name__,
                    )
                logger.info(f"job {job_id} finished, sending result message")
                push_result(result, job_id, None)

    except requests.exceptions.RequestException as e:
        logger.warning(f"Error during request: {e}")
    except Exception as e:
        logger.warning(f"Error processing job: {e}")


def fetch_job(url: str, logger: Logger) -> tuple[Any, str | None]:
    wait_time = 1
    attempt = 0
    while attempt < MAX_REQUEST_JOB_ATTEMPTS:
        try:
            response = httpx.get(url)
            response.raise_for_status()
            job_authorization = response.headers.get("authorization")
            return (response, job_authorization)
        except Exception as e:
            attempt += 1
            logger.info(
                f"attempt #{attempt} failed to fetch new job - will try again in {wait_time} sec - {type(e)}: {e}"
            )
            time.sleep(wait_time)
            wait_time *= 2
    logger.info("cannot contact sidecar - bailing out")
    sys.exit(255)


def do_job(job: Any, svc_ctxt: ServiceContext, job_authorization: str | None = None):
    job_id = job.get(
        "id", "unknown_job_id"
    )  # Provide a default value if "id" is missing
    ct = job["in-content-type"]
    if ct != "application/json":
        raise Exception(f"cannot handle content-type '{ct}'")
    jc = job["in-content"]
    logger = svc_ctxt.logger
    reporter = create_event_reporter(job_id=job_id, job_authorization=job_authorization)
    job_context = JobContext(
        job_id=job_id, job_authorization=job_authorization, report=reporter
    )
    svc_ctxt.job_context = job_context
    # Aspect references ('urn:ivcap:aspect:<uuid>#<pointer>') in the request
    # are resolved (for models decorated with 'with_schema' - unless
    # 'aspect_refs=False' - or 'with_aspect_refs') through the job's IVCAP
    # client, which is only created if a reference is found.
    resolver = make_aspect_resolver(lambda: job_context.ivcap)
    try:
        mreq = svc_ctxt.input_model.model_validate(
            jc, context={ASPECT_RESOLVER_CONTEXT_KEY: resolver}
        )
    except ValidationError as ex:
        error = error_from_exception(ex)
        logger.info("%s: invalid request - %s", job_id, error.error)
        return error
    logger.info(f"{job_id}: calling worker with - {mreq}")
    try:
        f = svc_ctxt.worker_fn
        if svc_ctxt.fn_add_job_context is None:
            resp = f(mreq)
        else:
            d = {}
            d[svc_ctxt.fn_add_job_context] = svc_ctxt.job_context
            resp = f(mreq, **d)
        logger.info(f"{job_id}: worker finished with - {resp}")
        if not isinstance(resp, svc_ctxt.output_model):
            logger.warning(
                f"{job_id}: result is of type '{type(resp)}' but expected '{svc_ctxt.output_model}'"
            )

    except InputError as ex:
        logger.info("%s: input error - %s", job_id, ex)
        resp = error_from_exception(ex)
    except BaseException as ex:
        logger.warning(f"{job_id}: failed - '{ex}'")
        resp = error_from_exception(ex)
    return resp


def start_batch_service(
    service_description: Service,
    worker_fn: Callable[..., Any],
    *,
    custom_args: Callable[[argparse.ArgumentParser], argparse.Namespace] | None = None,
    run_opts: dict[str, Any] | None = None,
    with_telemetry: bool | None = None,
):
    """A helper function to start a batch service

    Args:
        service_description (Service): description of the service
        tool_fn (Callable[..., Any]): _description_
        logger (Logger): _description_
        custom_args (Optional[Callable[[argparse.ArgumentParser], argparse.Namespace]], optional): _description_. Defaults to None.
        run_opts (Optional[Dict[str, Any]], optional): _description_. Defaults to None.
        with_telemetry: (Optional[bool]): Tri-state control of OpenTelemetry
            instrumentation for outbound requests/httpx calls.
            - `None` (default) - auto-enable whenever `OTEL_EXPORTER_OTLP_ENDPOINT`
              is configured.
            - `True` - force-enable (warns if no endpoint is configured).
            - `False` - force-disable, even if an endpoint is configured.
            Can be overridden at runtime via the `--with-telemetry` /
            `--without-telemetry` CLI flags, which take precedence over
            this parameter.
    """
    if os.getenv("IS_NEXTFLOW_PROCESS") == "1":
        if len(sys.argv) < 2:
            raise ValueError("IS_NEXTFLOW_PROCESS=1 requires a command to execute")
        # The launched command may call back into this service. Do not re-exec
        # its arguments when it does.
        child_env = os.environ.copy()
        child_env.pop("IS_NEXTFLOW_PROCESS", None)
        os.execvpe(sys.argv[1], sys.argv[1:], child_env)

    logger = getLogger("server")

    parser = argparse.ArgumentParser(description=service_description.name)
    telemetry_group = parser.add_mutually_exclusive_group()
    telemetry_group.add_argument(
        "--with-telemetry",
        action="store_true",
        help=(
            "Force-enable OpenTelemetry instrumentation of outbound "
            "requests/httpx calls. Not usually needed: instrumentation is "
            "already auto-enabled whenever OTEL_EXPORTER_OTLP_ENDPOINT is "
            "configured. Use this to enable it even if no endpoint is set "
            "yet (e.g. testing), or as a warning if none is configured."
        ),
    )
    telemetry_group.add_argument(
        "--without-telemetry",
        action="store_true",
        help=(
            "Force-disable OpenTelemetry instrumentation of outbound "
            "requests/httpx calls, even if OTEL_EXPORTER_OTLP_ENDPOINT is "
            "configured (logs/metrics export via OpenObserve is unaffected)."
        ),
    )
    parser.add_argument(
        "--print-service-description",
        action="store_true",
        help="Print service description to stdout",
    )
    parser.add_argument(
        "--print-tool-description",
        action="store_true",
        help="Print tool description to stdout",
    )
    add_job_file_arguments(parser)
    sidecar_group = parser.add_mutually_exclusive_group()
    sidecar_group.add_argument(
        "--without-sidecar",
        action="store_true",
        help=(
            "Silently drop any attempt to deliver events or results to the "
            "sidecar (no HTTP calls, no retries, no warnings). Useful for "
            "local testing (typically together with --test-file) without a "
            "reachable IVCAP_BASE_URL/sidecar. Can also be set via the "
            "IVCAP_WITHOUT_SIDECAR environment variable."
        ),
    )
    sidecar_group.add_argument(
        "--with-sidecar",
        action="store_true",
        help=(
            "Deliver events and results to the sidecar, even with --request-file "
            "or IVCAP_WITHOUT_SIDECAR set. Requires IVCAP_BASE_URL."
        ),
    )

    if custom_args is not None:
        args = custom_args(parser)
    else:
        args = parser.parse_args()

    if args.print_service_description:
        from .service_definition import print_batch_service_definition

        print_batch_service_definition(service_description, worker_fn)
        sys.exit(0)

    if args.print_tool_description:
        print_tool_definition(worker_fn, name=service_description.name)
        sys.exit(0)

    logger.info(
        f"{service_description.name} - {os.getenv('VERSION')} - v{get_version()}"
    )

    env_without_sidecar = os.getenv("IVCAP_WITHOUT_SIDECAR", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "y",
        "on",
    )
    job_opts = JobFileOptions.from_args(parser, args)
    if args.with_sidecar and get_ivcap_url() is None:
        parser.error("--with-sidecar requires IVCAP_BASE_URL")
    # Explicit CLI preference takes precedence over the environment and local default.
    disable_sidecar = not args.with_sidecar and (
        args.without_sidecar or env_without_sidecar or job_opts.is_plain_request
    )
    set_sidecar_delivery_disabled(disable_sidecar)
    if disable_sidecar:
        logger.info(
            "without-sidecar set - events/results will not be delivered to the sidecar"
        )

    # Optional OpenObserve reporting (logs + metrics) via OTLP/HTTP.
    # This is env-driven and non-breaking if not configured.
    try:
        init_openobserve_from_env(
            logger=logger,
            service_name=service_description.name,
            service_version=service_description.version,
            service_id=_get_service_id(),
        )
    except Exception as e:
        logger.warning("OpenObserve init failed: %s", e)

    set_event_reporter_factory(
        lambda job_id, job_authorization: SidecarReporter(
            job_id, job_authorization or ""
        )
    )
    svc_ctxt = create_service_context(worker_fn, logger)
    # Install the requests/httpx monkey-patches *before* running the job
    # so outbound calls made from inside the worker function (e.g. via
    # `httpx.request()`/`requests.get()`) get the job-id/auth headers
    # and proxy rerouting applied, same as in the real service loop.
    set_context(lambda: svc_ctxt.job_context)
    if job_opts.active:

        def _execute(job: dict[str, Any]):
            job_id = job.get("id", "unknown_job_id")
            with _job_span(job_id, _get_service_id()):
                res = do_job(job, svc_ctxt)
            if (
                not job_opts.is_plain_request or args.with_sidecar
            ) and get_ivcap_url() is not None:
                result = verify_result(res, job_id, logger)
                push_result(result, job_id, None)
            return res

        code = run_job_file(job_opts, _execute)
        if code != 0:
            sys.exit(code)
    else:
        # Resolve the effective tri-state telemetry setting. Precedence:
        # explicit CLI flags > the `with_telemetry` kwarg passed to
        # `start_batch_service()` > auto-detect (None, handled by
        # `otel_instrument()` based on whether an OTLP endpoint is set).
        effective_with_telemetry = with_telemetry
        if getattr(args, "without_telemetry", False):
            effective_with_telemetry = False
        elif getattr(args, "with_telemetry", False):
            effective_with_telemetry = True
        otel_instrument(effective_with_telemetry, None, logger)
        wait_for_work(svc_ctxt)


def create_service_context(
    worker_fn: Callable[..., Any], logger: Logger
) -> ServiceContext:
    input_model, extras = get_input_type(worker_fn)
    if input_model is None:
        logger.warning(
            "worker function '%s' must declare a Pydantic input model as its first argument",
            getattr(worker_fn, "__name__", str(worker_fn)),
        )
        sys.exit(1)
    if len(extras) > 1:
        logger.warning(
            "worker function '%s' has more than one extra paramter - only JobContext is allowed",
            getattr(worker_fn, "__name__", str(worker_fn)),
        )
        sys.exit(1)
    fn_job_context_p = None
    if len(extras) == 1:
        fn_job_context_p = list(extras.keys())[0]
        if extras[fn_job_context_p] != JobContext:
            logger.warning(
                "worker function '%s' can only have 'JobContext' as additional parameter",
                getattr(worker_fn, "__name__", str(worker_fn)),
            )
            sys.exit(1)

    output_model = get_function_return_type(worker_fn)
    if output_model is None:
        logger.warning(
            "worker function '%s' must declare a Pydantic output model as its return type",
            getattr(worker_fn, "__name__", str(worker_fn)),
        )
        sys.exit(1)

    return ServiceContext(
        worker_fn=worker_fn,
        fn_add_job_context=fn_job_context_p,
        input_model=input_model,
        output_model=output_model,
        logger=logger,
    )
