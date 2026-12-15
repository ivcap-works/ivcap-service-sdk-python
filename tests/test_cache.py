#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Request-key, backend, in-flight and batch-worker caching tests."""

import inspect
import json
import logging
import os
import threading
from typing import Annotated, Any

import pytest
from pydantic import BaseModel

from ivcap_service import (
    CacheIgnore,
    DiskCacheBackend,
    EventReporter,
    GenericEvent,
    InMemoryCacheBackend,
    JobContext,
    UncacheableRequest,
    ivcap_cache,
    with_schema,
)
from ivcap_service.cache import _canonical_request, _request_key
from ivcap_service.service import create_service_context, do_job
from ivcap_service.utils import get_input_type


class Item(BaseModel):
    id: str
    text: str
    note: Annotated[str, CacheIgnore] = ""


class Req(BaseModel):
    items: list[Item]
    method: str = "a"
    options: dict[str, int] = {}
    trace_id: Annotated[str, CacheIgnore] = ""


def req(**kw):
    return Req(items=[Item(id="1", text="x")], **kw)


class Recorder(EventReporter):
    def __init__(self, job_id="job"):
        super().__init__(job_id, None)
        self.events = []

    def _send(self, event):
        self.events.append((event.name, getattr(event, "options", None)))


def test_request_key_ignores_fields_but_not_changes_to_inputs_or_scope():
    base = _request_key(req(), tool="x", version="1")
    assert len(base) == 64
    noted = Req(items=[Item(id="1", text="x", note="n")], trace_id="t")
    assert _request_key(noted, tool="x", version="1") == base
    assert _request_key(req(method="b"), tool="x", version="1") != base
    assert _request_key(req(), tool="x", version="2") != base
    assert _request_key(req(), tool="y", version="1") != base
    assert _request_key(req(), tool="x", version="1", result_schema="urn:r") != base
    a = Req.model_validate_json(
        '{"items":[{"id":"1","text":"x"}],"options":{"a":1,"b":2}}'
    )
    b = Req.model_validate_json(
        '{"options":{"b":2,"a":1},"items":[{"text":"x","id":"1"}]}'
    )
    assert _request_key(a) == _request_key(b)


def test_key_hook_and_class_location_do_not_affect_request_key():
    class Normalised(BaseModel):
        method: str

        def cache_key_payload(self):
            return {"methods": sorted(m.strip() for m in self.method.split(","))}

    assert _request_key(Normalised(method="b, a")) == _request_key(
        Normalised(method="a,b")
    )

    class Moved(BaseModel):
        items: list[Item]
        method: str = "a"
        options: dict[str, int] = {}

    assert _request_key(Moved(items=[Item(id="1", text="x")])) == _request_key(req())


def test_rfc8785_vector_and_invalid_numbers():
    class Vec(BaseModel):
        items: list[Item]
        ratio: float
        tiny: float

    scope = {
        "tool": "vec_tool",
        "version": "2",
        "result_schema": "urn:example:result.1",
    }
    value = Vec(
        items=[Item(id="1", text="Größe", note="ignored")], ratio=1.0, tiny=1e-7
    )
    expected = '{"request":{"items":[{"id":"1","text":"Größe"}],"ratio":1,"tiny":1e-7},"result_schema":"urn:example:result.1","tool":"vec_tool","version":"2"}'
    assert _canonical_request(value, **scope) == expected.encode()
    assert (
        _request_key(value, **scope)
        == "08221f99ca135e726cbb4037305ec3bd70620eac7acc1b9157e21a117f926668"
    )

    class Big(BaseModel):
        n: int
        x: float = 0

    for bad in (Big(n=2**60), Big(n=1, x=float("nan"))):
        with pytest.raises(UncacheableRequest):
            _request_key(bad)


def test_memory_backend_ttl_lru_copies_failures_and_events():
    now = [0.0]
    cache = InMemoryCacheBackend(maxsize=2, ttl=10, clock=lambda: now[0])
    first = cache.get_or_compute("a", lambda events: {"x": [1]})
    first["x"].append(2)
    rec = Recorder()
    assert cache.get_or_compute("a", lambda events: None, rec) == {"x": [1]}
    assert rec.events == [("cache", {"status": "hit", "key": "a", "job_id": "job"})]
    cache.get_or_compute("b", lambda events: 2)
    cache.get_or_compute("c", lambda events: 3)
    assert cache.stats()["entries"] == 2
    now[0] = 10
    assert cache.get_or_compute("c", lambda events: 4) == 4
    calls = []

    def boom(events):
        calls.append(1)
        raise RuntimeError("bad")

    for _ in range(2):
        with pytest.raises(RuntimeError):
            cache.get_or_compute("failure", boom)
    assert len(calls) == 2
    disabled = InMemoryCacheBackend(maxsize=0)
    assert disabled.get_or_compute("x", lambda events: 1) == 1
    assert disabled.get_or_compute("x", lambda events: 2) == 2


@pytest.mark.parametrize("failure", [False, True])
def test_inflight_waiters_receive_result_error_and_progress(failure):
    cache = InMemoryCacheBackend()
    started, release = threading.Event(), threading.Event()
    records = [Recorder("job-1"), Recorder("job-2")]
    results: list[Any] = [None, None]
    errors: list[Exception | None] = [None, None]
    calls = []

    def compute(events):
        calls.append(1)
        started.set()
        assert release.wait(5)
        events.emit(GenericEvent(name="progress", options={"step": 1}))
        if failure:
            raise RuntimeError("bad")
        return {"answer": 42}

    def call(i):
        try:
            results[i] = cache.get_or_compute("key", compute, records[i])
        except Exception as exc:
            errors[i] = exc

    owner = threading.Thread(target=call, args=(0,))
    joiner = threading.Thread(target=call, args=(1,))
    owner.start()
    assert started.wait(5)
    joiner.start()
    for _ in range(500):
        if cache.stats()["joins"] == 1:
            break
        threading.Event().wait(0.01)
    assert cache.stats()["joins"] == 1
    release.set()
    owner.join(5)
    joiner.join(5)
    assert not owner.is_alive() and not joiner.is_alive()
    assert len(calls) == 1 and cache.stats()["in_flight"] == 0
    assert [event[0] for event in records[0].events] == ["progress"]
    assert [event[0] for event in records[1].events] == ["cache", "progress"]
    if failure:
        assert all(isinstance(exc, RuntimeError) for exc in errors)
        assert cache.get_or_compute("key", lambda events: "fresh") == "fresh"
    else:
        assert results == [{"answer": 42}, {"answer": 42}]


def test_disk_backend_round_trip_ttl_eviction_and_oversize(tmp_path, caplog):
    cache = DiskCacheBackend(tmp_path, max_size=160, ttl=60)
    value = cache.get_or_compute("old", lambda events: {"x": [1], "s": "é"})
    value["x"].append(2)
    assert cache.get_or_compute("old", lambda events: None) == {"x": [1], "s": "é"}
    assert cache.stats()["entries"] == 1
    rec = Recorder("big-job")
    assert cache.get_or_compute("big", lambda events: {"x": "x" * 200}, rec) == {
        "x": "x" * 200
    }
    assert cache.stats()["entries"] == 1  # Oversized results are not stored.
    assert cache.stats()["oversized"] == 1
    assert len(rec.events) == 1
    event_name, options = rec.events[0]
    assert event_name == "cache"
    assert options["status"] == "skipped" and options["reason"] == "entry_too_large"
    assert options["key"] == "big" and options["job_id"] == "big-job"
    assert options["size_bytes"] > 160 and options["max_size_bytes"] == 160
    assert "not stored" in caplog.text and "exceeds max_size 160 bytes" in caplog.text
    cache._path("stale").write_text('{"expires_at":0,"value":1}')
    assert cache.get_or_compute("stale", lambda events: 2) == 2
    assert json.loads(cache._path("stale").read_text())["value"] == 2
    cache.clear()
    assert cache.stats()["entries"] == 0
    assert not list(tmp_path.glob("*.tmp"))


def test_disk_backend_evicts_least_recent_file(tmp_path):
    cache = DiskCacheBackend(tmp_path, max_size=175, ttl=60)
    for key in ("old", "newer"):
        cache.get_or_compute(key, lambda events: {"v": "x" * 20})
    os.utime(cache._path("old"), (100, 100))
    os.utime(cache._path("newer"), (200, 200))
    assert cache.get_or_compute("old", lambda events: None) == {"v": "x" * 20}
    cache.get_or_compute("fresh", lambda events: {"v": "z" * 20})
    assert cache._path("old").exists() and cache._path("fresh").exists()
    assert not cache._path("newer").exists()
    assert cache.stats()["size"] <= cache.max_size


def test_oversized_inflight_request_reports_skip_to_joiner(tmp_path):
    cache = DiskCacheBackend(tmp_path, max_size=80)
    started, release = threading.Event(), threading.Event()
    reporters = [Recorder("owner"), Recorder("joiner")]
    results = [None, None]

    def compute(events):
        started.set()
        assert release.wait(5)
        return {"data": "x" * 200}

    def call(i):
        results[i] = cache.get_or_compute("big", compute, reporters[i])

    owner = threading.Thread(target=call, args=(0,))
    joiner = threading.Thread(target=call, args=(1,))
    owner.start()
    assert started.wait(5)
    joiner.start()
    for _ in range(500):
        if cache.stats()["joins"] == 1:
            break
        threading.Event().wait(0.01)
    assert cache.stats()["joins"] == 1
    release.set()
    owner.join(5)
    joiner.join(5)
    assert not owner.is_alive() and not joiner.is_alive()
    assert results == [{"data": "x" * 200}] * 2
    assert [options["status"] for _, options in reporters[0].events] == ["skipped"]
    assert [options["status"] for _, options in reporters[1].events] == [
        "joined",
        "skipped",
    ]
    assert cache.stats()["oversized"] == 1


def test_custom_backend_protocol_receives_request_key_and_reporter():
    class SpyBackend:
        def __init__(self):
            self.keys = []

        def get_or_compute(self, key, compute, reporter=None):
            self.keys.append(key)
            return compute(reporter or Recorder("spy"))

        def clear(self):
            self.keys.clear()

        def stats(self):
            return {"calls": len(self.keys)}

    spy = SpyBackend()

    @ivcap_cache(name="spy", version="1", backend=spy)
    def worker(request: Req) -> str:
        return request.method

    assert worker(req()) == "a"
    assert spy.keys == [worker.cache_key(req())]
    assert worker.cache_backend is spy


def test_decorator_preserves_signature_context_result_model_and_batch_path():
    @with_schema("urn:test:result.1")
    class Result(BaseModel):
        value: str

    calls = []

    @ivcap_cache(name="service", version="1")
    def worker(request: Req, ctxt: JobContext) -> Result:
        calls.append(ctxt.job_id)
        ctxt.report.emit(GenericEvent(name="working", options={}))
        return Result(value=request.method)

    assert list(inspect.signature(worker).parameters) == ["request", "ctxt"]
    assert get_input_type(worker) == (Req, {"ctxt": JobContext})
    assert worker.cache_scope["result_schema"] == "urn:test:result.1"
    reporter = Recorder("j1")
    assert worker(req(), ctxt=JobContext(job_id="j1", report=reporter)).value == "a"
    reporter2 = Recorder("j2")
    assert (
        worker(req(trace_id="ignored"), JobContext(job_id="j2", report=reporter2)).value
        == "a"
    )
    assert calls == ["j1"]
    assert reporter.events == [("working", {})]
    assert reporter2.events[0][0] == "cache"


def test_uncacheable_runs_uncached_and_version_separates_shared_backend():
    class Big(BaseModel):
        n: int

    shared = InMemoryCacheBackend()
    calls = []

    def build(version):
        @ivcap_cache(name="service", version=version, backend=shared)
        def worker(request: Big) -> int:
            calls.append(version)
            return request.n

        return worker

    first, second = build("1"), build("2")
    assert first(Big(n=1)) == second(Big(n=1)) == 1
    assert first(Big(n=1)) == 1 and calls == ["1", "2"]
    assert first(Big(n=2**60)) == first(Big(n=2**60)) == 2**60
    assert shared.stats()["uncacheable"] == 2
    with pytest.raises(TypeError):
        ivcap_cache(backend=shared, maxsize=1)


def test_decorated_worker_runs_in_batch_service_context():
    class Input(BaseModel):
        value: int

    class Output(BaseModel):
        value: int

    calls = []

    @ivcap_cache(name="batch.double", version="1")
    def double(request: Input, ctxt: JobContext) -> Output:
        calls.append(ctxt.job_id)
        return Output(value=request.value * 2)

    context = create_service_context(double, logging.getLogger("test.cache"))
    for job_id in ("job-1", "job-2"):
        assert do_job(
            {
                "id": job_id,
                "in-content-type": "application/json",
                "in-content": {"value": 3},
            },
            context,
        ) == Output(value=6)
    assert calls == ["job-1"]


def test_disk_backend_restores_model_on_hit_across_decorators(tmp_path):
    class Input(BaseModel):
        value: int

    class Output(BaseModel):
        value: int

    @ivcap_cache(
        name="test.disk", version="1", backend=DiskCacheBackend(tmp_path, 1000)
    )
    def first(request: Input) -> Output:
        return Output(value=request.value)

    @ivcap_cache(
        name="test.disk", version="1", backend=DiskCacheBackend(tmp_path, 1000)
    )
    def second(request: Input) -> Output:
        raise AssertionError("should use disk cache")

    assert first(Input(value=4)) == second(Input(value=4)) == Output(value=4)
