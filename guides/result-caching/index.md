# Caching service results

`ivcap_cache` is an **opt-in** decorator for workers whose result is determined
entirely by their validated request and the computation version. It caches
successful results, deduplicates identical requests already in flight **within
one Python process**, and forwards progress events to callers waiting for that
computation. It does not mark a `Service` as pure or enable platform-wide caching.

## Basic usage

Decorate the worker passed to `start_batch_service`:

```python
from typing import Annotated

from pydantic import BaseModel, Field

from ivcap_service import (
    CacheIgnore,
    JobContext,
    Service,
    ServiceContact,
    ivcap_cache,
    start_batch_service,
    with_schema,
)


@with_schema("urn:sd:schema:example.double.request.1")
class Request(BaseModel):
    value: int = Field(description="Value to double")
    trace_id: Annotated[str, CacheIgnore] = Field(
        default="", description="Correlation identifier; does not change the result"
    )


@with_schema("urn:sd:schema:example.double.result.1")
class Result(BaseModel):
    value: int = Field(description="Doubled value")


@ivcap_cache(name="example.double", version="1", maxsize=128, ttl=3600)
def process_job(req: Request, ctxt: JobContext) -> Result:
    """Double a value; the trace ID has no effect on the result."""
    return Result(value=req.value * 2)


service = Service(
    name="Double",
    contact=ServiceContact(name="Example", email="example@example.com"),
)

if __name__ == "__main__":
    start_batch_service(service, process_job)
```

The wrapper preserves the worker's name, docstring, and signature, so the SDK
can still discover its request and result models. It exposes
`process_job.cache_backend`, `process_job.cache_key(request)`, and
`process_job.cache_scope` for inspection. Other runtimes that call the same
`JobContext`-based worker can use the decorator too.

## What happens on a request

| Case | Behaviour |
| --- | --- |
| Cached result | Return a copy without running the worker; emit a `cache` event with `status: hit`. |
| Same key already running | Wait for that computation, forward subsequent progress events to the waiting caller, return a copy of its result; emit `status: joined`. |
| New key | Run the worker and store the successful result. |
| Result exceeds disk capacity | Return it without storing; log a warning and emit `cache` with `status: skipped` and `reason: entry_too_large`. |
| Worker or storage fails | Propagate the exception to the owner and any waiters; do not cache a failed computation. |

The cache event's `options` contain `status`, the SHA-256 `key`, and the
**caller's** `job_id`. A later cache hit does **not** replay progress from an
earlier job. Joining an in-flight computation forwards events emitted *after*
the caller joins, not earlier events. A `cache` event is an event, not part of
the worker's returned `Result`. For an oversized disk entry, the event also
contains `size_bytes` and `max_size_bytes`; the warning includes both sizes
and a shortened key. Waiting callers receive the skipped event as well.

## Cache identity

The default key is SHA-256 of RFC 8785 canonical JSON containing the validated
Pydantic request fields, the worker name (`name=` or the function's qualified
name), `version=`, and the annotated result model's `$schema` URN if present.
Object member order, JSON whitespace, and equivalent number spellings do not
change the key. The key does not include a Python module path or a job ID.

Set a stable `name` to share entries across a worker rename or restart, and
**bump `version`** whenever code, model weights, dependencies, or external data
can change the result for the same request. The default version is empty: the
SDK does not derive one from `Service.version` or the build. Changing the
result schema URN also changes the key. A custom `key=` callable replaces the
entire default key computation, including its version and schema scope; include
those in the custom key if they matter.

The default key uses all Pydantic fields recursively, even fields with default
values. Use `Annotated[FieldType, CacheIgnore]` to omit a field only if it
cannot change the result. For domain-specific normalization, define
`cache_key_payload()` on a request model:

```python
class Request(BaseModel):
    methods: str

    def cache_key_payload(self) -> dict[str, list[str]]:
        return {"methods": sorted(part.strip() for part in self.methods.split(","))}
```

The hook replaces that model's fields in the key. If a request cannot be
represented in canonical JSON (for example, NaN, infinity, or an integer
outside the JCS safe integer range), the decorator **runs the worker without
caching**, logs a warning, and increments `uncacheable` on the supplied
backends. It does not reject the request.

## Backends

### In memory (default)

`@ivcap_cache(maxsize=128, ttl=3600)` uses `InMemoryCacheBackend`. `maxsize`
limits the number of entries; `ttl` is the lifetime in seconds from insertion.
On capacity pressure, least-recently-used entries are evicted. Results are
copied on cache hits, so mutating a returned result cannot modify the entry.
The cache is lost on process restart and is not shared between replicas. Set
`maxsize=0` or `ttl=0` to disable caching with this backend.

### Disk

```python
from ivcap_service import DiskCacheBackend, JobContext, ivcap_cache

# Uses Request and Result from the basic usage example above.

backend = DiskCacheBackend(
    root="/var/cache/my-service/results",
    max_size=128 * 1024 * 1024,
    ttl=24 * 3600,
)

@ivcap_cache(name="example.double", version="2", backend=backend)
def process_job(req: Request, ctxt: JobContext) -> Result:
    return Result(value=req.value * 2)
```

`DiskCacheBackend` stores JSON-serializable results in one file per key and
restores cached dictionaries to the worker's annotated Pydantic result model.
It uses atomic file replacement for writes. Expired or malformed files are
removed on lookup; successful reads update file modification time for LRU
eviction. `max_size` bounds stored bytes. **Unlike the original service-local
implementation, an entry larger than `max_size` is returned but not stored**;
it does not evict all existing entries.
`stats()["oversized"]` counts entries skipped because of the size limit.
The warning and event make repeated recomputation visible to operators and
callers. Disk storage persists across restarts,
but its locks, eviction, and in-flight deduplication are **not safe to share
between multiple processes or replicas**. Use a single writer per cache
directory or implement distributed coordination.

### Custom backend

Implement `CacheBackend` and pass an instance via `backend=`. A backend must
implement `get_or_compute(key, compute, reporter=None)`, `clear()`, and
`stats()`. Its `compute` callback accepts an `EventReporter` and returns the
worker result. A custom backend owns its own capacity and retention policy;
do not pass non-default `maxsize` or `ttl` alongside `backend=`. For
cross-process deduplication, the backend must implement distributed reservation
and waiting; the supplied backends cannot provide it.

`stats()` on the supplied backends includes `hits`, `misses`, `joins`,
`in_flight`, and `uncacheable`, plus backend-specific capacity/size details.
`clear()` removes stored entries; it does not cancel in-flight work. The SDK
does not publish cache statistics through a health endpoint automatically.

## When *not* to cache

Only use result caching when repeating a request is safe. Job-specific
outputs, time, random numbers, mutable artifacts, downstream services, and
side effects can invalidate the assumption that the key determines the result.
Include all result-shaping settings in the request or custom key, or do not
cache. `CacheIgnore` and key normalization are promises that omitted or
normalized inputs **cannot** change the result.

Cache keys identify requests; they **do not authorize access**. If results
are tenant- or caller-specific, include that identity in the key or use
separate backends. Never ignore authorization-relevant inputs. Cache events
contain the key (not the request); the batch SDK may log the validated request
separately. Protect the key, logs, and persistent files according to the
sensitivity of the results. In-flight progress events are forwarded between
callers sharing a key, so only join requests whose callers may see one
another's progress.