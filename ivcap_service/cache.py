#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Opt-in, request-level result caching for pure IVCAP workers.

The default backend is process-local. Cache keys omit job identity but include
the worker name, an explicit computation version, and the result schema.
Only use this decorator when all observable results depend solely on the key.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import inspect
import json
import logging
import os
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Generic, NamedTuple, Protocol, TypeVar, cast, get_type_hints

import pydantic_core
import rfc8785
from pydantic import BaseModel

from .events import BaseEvent, EventReporter, GenericEvent
from .types import JobContext

logger = logging.getLogger(__name__)
R = TypeVar("R")


class _CacheIgnore:
    """Metadata marker for fields excluded from the cache key."""

    def __repr__(self) -> str:
        return "CacheIgnore"


CacheIgnore = _CacheIgnore()


class UncacheableRequest(ValueError):
    """A request cannot be represented as an RFC 8785 cache key."""


def _payload(value: Any) -> Any:
    if isinstance(value, BaseModel):
        hook = getattr(value, "cache_key_payload", None)
        if callable(hook):
            return _payload(hook())
        return {
            name: _payload(getattr(value, name))
            for name, field in type(value).model_fields.items()
            if CacheIgnore not in field.metadata
        }
    if isinstance(value, dict):
        return {str(k): _payload(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_payload(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_payload(v) for v in value), key=rfc8785.dumps)
    return pydantic_core.to_jsonable_python(value)


def _schema_uri(model_cls: Any) -> str:
    if not (isinstance(model_cls, type) and issubclass(model_cls, BaseModel)):
        return ""
    for field in model_cls.model_fields.values():
        if field.alias == "$schema" and isinstance(field.default, str):
            return field.default
    return ""


def _canonical_request(
    request: BaseModel, *, tool: str = "", version: str = "", result_schema: str = ""
) -> bytes:
    """Canonical JSON bytes for a request and its computation scope."""
    try:
        return rfc8785.dumps(
            {
                "tool": tool,
                "version": version,
                "result_schema": result_schema,
                "request": _payload(request),
            }
        )
    except (rfc8785.CanonicalizationError, ValueError, TypeError, OverflowError) as exc:
        raise UncacheableRequest(str(exc)) from exc


def _request_key(
    request: BaseModel, *, tool: str = "", version: str = "", result_schema: str = ""
) -> str:
    return hashlib.sha256(
        _canonical_request(
            request, tool=tool, version=version, result_schema=result_schema
        )
    ).hexdigest()


def _copy(value: R) -> R:
    return (
        cast(R, cast(BaseModel, value).model_copy(deep=True))
        if isinstance(value, BaseModel)
        else copy.deepcopy(value)
    )


class CacheBackend(Protocol[R]):
    """Storage and same-process in-flight deduplication interface."""

    def get_or_compute(
        self,
        key: str,
        compute: Callable[[EventReporter], R],
        reporter: EventReporter | None = None,
    ) -> R: ...

    def clear(self) -> None: ...

    def stats(self) -> dict[str, Any]: ...


class _Flight:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None
        self.reporters: list[EventReporter] = []


class _FanOutReporter(EventReporter):
    def __init__(self, flight: _Flight, lock: threading.Lock, job_id: str) -> None:
        super().__init__(job_id, None)
        self._flight = flight
        self._lock = lock

    def _send(self, event: BaseEvent) -> None:
        with self._lock:
            targets = list(self._flight.reporters)
        for target in targets:
            try:
                target.emit(event)
            except Exception:
                logger.exception("cache: forwarding event to %s failed", target.job_id)


_MISS = object()


class _OversizedEntry(NamedTuple):
    size_bytes: int
    max_size_bytes: int


class _CacheCoordinator(Generic[R]):
    """Share synchronization and reporting across storage implementations.

    Subclasses implement ``_lookup``, ``_store`` and ``clear``. The lookup and
    store hooks run under the coordinator lock; do not acquire it again.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_flight: dict[str, _Flight] = {}
        self._hits = self._misses = self._joins = self._uncacheable = (
            self._oversized
        ) = 0

    @property
    def enabled(self) -> bool:
        return True

    def get_or_compute(
        self,
        key: str,
        compute: Callable[[EventReporter], R],
        reporter: EventReporter | None = None,
    ) -> R:
        if not self.enabled:
            return compute(
                reporter if reporter is not None else EventReporter(key, None)
            )
        with self._lock:
            value = self._lookup(key)
            if value is not _MISS:
                self._hits += 1
                flight, owner = None, False
            else:
                flight = self._in_flight.get(key)
                owner = flight is None
                if owner:
                    flight = self._in_flight[key] = _Flight()
                    self._misses += 1
                else:
                    self._joins += 1
                if reporter is not None:
                    assert flight is not None
                    flight.reporters.append(reporter)

        if flight is None:
            self._report(reporter, "hit", key)
            return _copy(cast(R, value))
        if not owner:
            self._report(reporter, "joined", key)
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return _copy(cast(R, flight.value))

        try:
            value = compute(
                _FanOutReporter(
                    flight, self._lock, reporter.job_id if reporter else key[:16]
                )
            )
            stored = _copy(value)
            with self._lock:
                skipped = self._store(key, stored)
                flight.value = stored
                if skipped is not None:
                    self._oversized += 1
            if skipped is not None:
                logger.warning(
                    "cache entry %s not stored: %d bytes exceeds max_size %d bytes",
                    key[:16],
                    skipped.size_bytes,
                    skipped.max_size_bytes,
                )
                with self._lock:
                    targets = list(flight.reporters)
                for target in targets:
                    self._report(
                        target,
                        "skipped",
                        key,
                        reason="entry_too_large",
                        size_bytes=skipped.size_bytes,
                        max_size_bytes=skipped.max_size_bytes,
                    )
            return value
        except BaseException as exc:
            with self._lock:
                flight.error = exc
            raise
        finally:
            # Publish completion while holding the lock: no new caller can
            # observe an unfinished flight after it is removed.
            with self._lock:
                flight.done.set()
                del self._in_flight[key]
                flight.reporters.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._stats(),
                "in_flight": len(self._in_flight),
                "hits": self._hits,
                "misses": self._misses,
                "joins": self._joins,
                "uncacheable": self._uncacheable,
                "oversized": self._oversized,
            }

    def count_uncacheable(self) -> None:
        with self._lock:
            self._uncacheable += 1

    @staticmethod
    def _report(
        reporter: EventReporter | None, status: str, key: str, **details: Any
    ) -> None:
        if reporter is not None:
            try:
                reporter.emit(
                    GenericEvent(
                        name="cache",
                        options={
                            "status": status,
                            "key": key,
                            "job_id": reporter.job_id,
                            **details,
                        },
                    )
                )
            except Exception:
                logger.exception("cache: reporting %s failed", status)

    def _lookup(self, key: str) -> Any:
        raise NotImplementedError

    def _store(self, key: str, value: Any) -> _OversizedEntry | None:
        raise NotImplementedError

    def _stats(self) -> dict[str, Any]:
        return {"enabled": self.enabled}

    def clear(self) -> None:
        raise NotImplementedError


class InMemoryCacheBackend(_CacheCoordinator[R]):
    """Process-local LRU results with a time-to-live measured from insertion."""

    def __init__(
        self,
        maxsize: int = 64,
        ttl: float = 24 * 3600,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self.maxsize = max(0, int(maxsize))
        self.ttl = float(ttl)
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, Any]] = OrderedDict()

    @property
    def enabled(self) -> bool:
        return self.maxsize > 0 and self.ttl > 0

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def _stats(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "entries": len(self._entries),
            "maxsize": self.maxsize,
            "ttl_s": self.ttl,
        }

    def _lookup(self, key: str) -> Any:
        entry = self._entries.get(key)
        if entry is None:
            return _MISS
        expires_at, value = entry
        if expires_at <= self._clock():
            del self._entries[key]
            return _MISS
        self._entries.move_to_end(key)
        return value

    def _store(self, key: str, value: Any) -> _OversizedEntry | None:
        self._entries[key] = (self._clock() + self.ttl, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self.maxsize:
            self._entries.popitem(last=False)


class DiskCacheBackend(_CacheCoordinator[R]):
    """JSON disk storage with atomic writes and byte-bounded LRU eviction.

    Coordination is process-local; use a separate backend for cross-process
    locking if multiple workers share the same directory. Values must be JSON
    serializable. Model results are restored by the decorator on a cache hit.
    """

    def __init__(self, root: str | Path, max_size: int, ttl: float = 24 * 3600) -> None:
        super().__init__()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_size = max(0, int(max_size))
        self.ttl = float(ttl)

    @property
    def enabled(self) -> bool:
        return self.max_size > 0 and self.ttl > 0

    def _path(self, key: str) -> Path:
        # A custom key must never be able to escape the cache directory.
        return self.root / f"{hashlib.sha256(key.encode()).hexdigest()}.json"

    def clear(self) -> None:
        with self._lock:
            for path in self.root.glob("*.json"):
                path.unlink(missing_ok=True)

    def _stats(self) -> dict[str, Any]:
        files = list(self.root.glob("*.json"))
        return {
            "enabled": self.enabled,
            "entries": len(files),
            "ttl_s": self.ttl,
            "backend": "disk",
            "max_size": self.max_size,
            "size": sum(p.stat().st_size for p in files if p.exists()),
            "path": str(self.root),
        }

    def _lookup(self, key: str) -> Any:
        path = self._path(key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["expires_at"] <= time.time():
                path.unlink(missing_ok=True)
                return _MISS
            value = data["value"]
            path.touch()
            return value
        except FileNotFoundError:
            return _MISS
        except (ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            return _MISS

    def make_room(self, size: int) -> None:
        """Remove oldest entries until a new entry of ``size`` bytes fits."""
        files = list(self.root.glob("*.json"))
        total = sum(p.stat().st_size for p in files if p.exists())
        for path in sorted(files, key=lambda p: p.stat().st_mtime if p.exists() else 0):
            if total + size <= self.max_size:
                break
            try:
                total -= path.stat().st_size
                path.unlink()
            except FileNotFoundError:
                pass

    def _store(self, key: str, value: Any) -> _OversizedEntry | None:
        encoded = json.dumps(
            {
                "expires_at": time.time() + self.ttl,
                "value": pydantic_core.to_jsonable_python(value),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        if len(encoded) > self.max_size:
            return _OversizedEntry(len(encoded), self.max_size)
        self.make_room(len(encoded))
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".cache-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(encoded)
            os.replace(tmp, self._path(key))
        finally:
            Path(tmp).unlink(missing_ok=True)


def ivcap_cache(
    *,
    version: str = "",
    name: str | None = None,
    key: Callable[[BaseModel], str] | None = None,
    maxsize: int = 64,
    ttl: float = 24 * 3600,
    backend: CacheBackend[R] | None = None,
) -> Callable[[Callable[..., R]], Callable[..., R]]:
    """Cache a pure worker by its validated request.

    Supply a stable ``name`` and change ``version`` whenever computation or
    external inputs change. CacheIgnore fields must not affect the result.
    The default backend is local to the decorated function and process.
    """
    if backend is not None and (maxsize != 64 or ttl != 24 * 3600):
        raise TypeError(
            "pass either backend=... or maxsize/ttl for the default backend, not both"
        )
    storage = (
        backend
        if backend is not None
        else InMemoryCacheBackend(maxsize=maxsize, ttl=ttl)
    )

    def decorator(fn: Callable[..., R]) -> Callable[..., R]:
        hints = get_type_hints(fn)
        params = list(inspect.signature(fn).parameters)
        if not params:
            raise TypeError(f"{fn.__name__}: expected the request as first parameter")
        jctx_param = next((p for p in params[1:] if hints.get(p) is JobContext), None)
        scope = {
            "tool": name or fn.__qualname__,
            "version": version,
            "result_schema": _schema_uri(hints.get("return")),
        }
        make_key = key or (lambda req: _request_key(req, **scope))
        return_model = hints.get("return")

        @functools.wraps(fn)
        def wrapper(req: BaseModel, *args: Any, **kwargs: Any) -> R:
            bound = inspect.signature(fn).bind(req, *args, **kwargs)
            jctx = (
                cast(JobContext | None, bound.arguments.get(jctx_param))
                if jctx_param
                else None
            )
            caller = jctx.report if jctx is not None else None

            def compute(events: EventReporter) -> R:
                if jctx is not None and jctx_param is not None:
                    bound.arguments[jctx_param] = jctx.model_copy(
                        update={"report": events}
                    )
                return fn(*bound.args, **bound.kwargs)

            try:
                cache_key = make_key(req)
            except UncacheableRequest as exc:
                logger.warning("cache: %s request not cached - %s", fn.__name__, exc)
                count = getattr(storage, "count_uncacheable", None)
                if callable(count):
                    count()
                return fn(req, *args, **kwargs)
            value = storage.get_or_compute(cache_key, compute, caller)
            if (
                isinstance(return_model, type)
                and issubclass(return_model, BaseModel)
                and not isinstance(value, return_model)
            ):
                return cast(R, return_model.model_validate(value))
            return value

        wrapper.cache_backend = storage  # type: ignore[attr-defined]
        wrapper.cache_key = make_key  # type: ignore[attr-defined]
        wrapper.cache_scope = dict(scope)  # type: ignore[attr-defined]
        return wrapper

    return decorator


__all__ = [
    "CacheBackend",
    "CacheIgnore",
    "DiskCacheBackend",
    "InMemoryCacheBackend",
    "UncacheableRequest",
    "ivcap_cache",
]
