#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
import pytest

from ivcap_service.otel_ids import otel_uuid


@pytest.mark.parametrize("kind", ["job", "service"])
def test_otel_uuid_accepts_uuid_and_matching_urn(kind):
    uuid = "eb22f1f3-b208-4fc3-984e-95c88bf30a8a"
    assert otel_uuid(uuid, kind) == uuid
    assert otel_uuid(f"urn:ivcap:{kind}:{uuid}", kind) == uuid


@pytest.mark.parametrize(
    "value",
    [
        "job-123",
        "urn:ivcap:job:not-a-uuid",
        "urn:ivcap:service:eb22f1f3-b208-4fc3-984e-95c88bf30a8a",
    ],
)
def test_otel_uuid_rejects_invalid_or_other_kind(value):
    assert otel_uuid(value, "job") is None
