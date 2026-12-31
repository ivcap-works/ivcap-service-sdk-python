#
# Copyright (c) 2025 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""A library for building services for the IVCAP platform"""

from .aspect_ref import (
    ASPECT_RESOLVER_CONTEXT_KEY,
    ASPECT_URN,
    ASPECT_URN_PREFIX,
    AspectResolver,
    AspectUrn,
    make_aspect_resolver,
    resolve_aspect_refs,
    resolve_json_pointer,
    with_aspect_refs,
)
from .cache import (
    CacheBackend,
    CacheIgnore,
    DiskCacheBackend,
    InMemoryCacheBackend,
    UncacheableRequest,
    ivcap_cache,
)
from .cli import (
    CommonOptions,
    ServiceArgumentParser,
    add_common_arguments,
    resolve_common_options,
)
from .context import otel_instrument, set_context
from .events import (
    BaseEvent,
    EventFactoryF,
    EventReporter,
    GenericErrorEvent,
    GenericEvent,
    create_event_reporter,
    set_event_reporter_factory,
)
from .exceptions import InputError
from .ivcap import (
    OnResultF,
    SidecarReporter,
    get_ivcap_url,
    is_sidecar_delivery_disabled,
    push_result,
    set_result_callback,
    set_sidecar_delivery_disabled,
    verify_result,
)
from .job_file import (
    EXIT_EXECUTION_ERROR,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    JobFileError,
    JobFileOptions,
    add_job_file_arguments,
    run_job_file,
)
from .logger import getLogger, logging_init, service_log_config, set_service_log_config
from .openobserve import init_openobserve_from_env, load_openobserve_config_from_env
from .secret import get_secret
from .service import Service, ServiceContact, ServiceLicense, start_batch_service
from .service_definition import (
    IMAGE_PLACEHOLDER,
    Resources,
    ServiceDefinition,
    create_service_definition,
    find_command,
    find_resources_file,
)
from .tool_definition import (
    ToolDefinition,
    create_tool_definition,
    print_tool_definition,
)
from .types import (
    DEFAULT_LLM_MODEL,
    BinaryResult,
    ErrorCategory,
    ExecutionError,
    IvcapResult,
    JobContext,
    error_from_exception,
    with_schema,
)
from .utils import get_function_return_type, get_input_type
from .version import __version__, get_version

__all__ = [
    "CommonOptions",
    "ServiceArgumentParser",
    "add_common_arguments",
    "resolve_common_options",
    "CacheBackend",
    "CacheIgnore",
    "DiskCacheBackend",
    "InMemoryCacheBackend",
    "UncacheableRequest",
    "ivcap_cache",
    "EXIT_EXECUTION_ERROR",
    "EXIT_INPUT_ERROR",
    "EXIT_OK",
    "JobFileError",
    "JobFileOptions",
    "add_job_file_arguments",
    "run_job_file",
    "ASPECT_RESOLVER_CONTEXT_KEY",
    "ASPECT_URN",
    "AspectUrn",
    "ASPECT_URN_PREFIX",
    "AspectResolver",
    "make_aspect_resolver",
    "resolve_aspect_refs",
    "resolve_json_pointer",
    "with_aspect_refs",
    "BaseEvent",
    "BinaryResult",
    "DEFAULT_LLM_MODEL",
    "EventFactoryF",
    "EventReporter",
    "ExecutionError",
    "ErrorCategory",
    "error_from_exception",
    "GenericErrorEvent",
    "GenericEvent",
    "IMAGE_PLACEHOLDER",
    "InputError",
    "IvcapResult",
    "JobContext",
    "OnResultF",
    "Resources",
    "Service",
    "ServiceContact",
    "ServiceDefinition",
    "ServiceLicense",
    "SidecarReporter",
    "ToolDefinition",
    "__version__",
    "create_event_reporter",
    "create_service_definition",
    "create_tool_definition",
    "find_command",
    "find_resources_file",
    "getLogger",
    "get_function_return_type",
    "get_input_type",
    "get_ivcap_url",
    "get_secret",
    "get_version",
    "is_sidecar_delivery_disabled",
    "logging_init",
    "otel_instrument",
    "print_tool_definition",
    "push_result",
    "service_log_config",
    "set_context",
    "set_event_reporter_factory",
    "set_result_callback",
    "set_service_log_config",
    "set_sidecar_delivery_disabled",
    "start_batch_service",
    "init_openobserve_from_env",
    "load_openobserve_config_from_env",
    "verify_result",
    "with_schema",
]
