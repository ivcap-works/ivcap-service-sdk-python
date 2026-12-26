#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Normalize IVCAP identifiers for OpenTelemetry attributes."""

from uuid import UUID


def otel_uuid(value: str, kind: str) -> str | None:
    """Return the UUID from a bare ID or matching IVCAP URN, if valid."""
    prefix = f"urn:ivcap:{kind}:"
    if value.startswith(prefix):
        value = value[len(prefix) :]
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None
