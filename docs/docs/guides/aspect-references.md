# Aspect References

A job request can take any of its values from an **aspect** stored on the
platform instead of spelling it out literally. The caller writes a
*reference* to (a part of) the aspect, and the SDK replaces it with the
referenced value before the request reaches your worker function.

This lets callers pass along results of earlier work — configuration,
measurements, outputs of other services — without copying them into every
request, and without your service having to know about aspects at all.

## At a glance

```json
{
  "$schema": "urn:sd:schema:my_service.request.1",
  "depth": "urn:ivcap:aspect:6f1c…#/settings/depth",
  "label": "plain values still work"
}
```

```python
@with_schema("urn:sd:schema:my_service.request.1")
class Request(BaseModel):
    depth: int = Field(gt=0)
    label: str

def process_job(req: Request) -> Result:
    req.depth  # -> the integer stored at /settings/depth in the aspect
```

No change to your service code is needed: references are resolved for every
request model decorated with `@with_schema`.

## Reference syntax

```
urn:ivcap:aspect:<uuid>#<json-pointer>
```

| Reference | Resolves to |
|-----------|-------------|
| `urn:ivcap:aspect:<uuid>#/depth` | the `depth` member of the aspect's content |
| `urn:ivcap:aspect:<uuid>#/items/0/name` | `name` of the first element of `items` |
| `urn:ivcap:aspect:<uuid>#` | the aspect's whole content |
| `urn:ivcap:aspect:<uuid>` | **not resolved** — see [Bare URNs](#bare-urns-and-the-mandatory) |

The part after `#` is a standard [RFC 6901 JSON Pointer](https://www.rfc-editor.org/rfc/rfc6901):

- path segments are separated by `/`, array elements are addressed by index
  (`/items/0`);
- a `/` inside a member name is written `~1`, a `~` is written `~0`
  (`#/a~1b` selects the member `"a/b"`);
- the pointer may be percent-encoded, as usual in URI fragments
  (`#/a%20b` selects `"a b"`).

## How resolution works

1. The SDK receives the job and creates the job context.
2. Before the request model is validated, the raw JSON is scanned. Every
   string of the form `urn:ivcap:aspect:<uuid>#<pointer>` — at any depth,
   including inside lists, dicts and nested models — is replaced by the value
   it points to.
3. The request model is then validated as usual. **All type coercions and
   field constraints apply to the resolved value**: a reference that resolves
   to `-1` for a field declared `Field(gt=0)` fails validation just as a
   literal `-1` would.

Some details:

- Aspects are fetched with the job's IVCAP client (`ctxt.ivcap`), so the same
  credentials apply as for any other platform call made by the job. The client
  is only created if the request contains a reference.
- Each aspect is fetched at most once per job, however many references point
  into it.
- Resolved values are used as they are; references *inside* a resolved value
  are not resolved again.
- The `<uuid>` must be a valid UUID; anything else is rejected before any
  fetch is attempted.
- A reference names one specific aspect record, so a **retracted** aspect is
  still resolved; a warning is logged on the `ivcap.aspect_ref` logger.
- When resolving a whole aspect (`…#`), note that aspects created on the
  platform carry `$schema` and `$entity` members in their content, while
  aspects created by the local client don't.
- A reference to a missing aspect, or a pointer that doesn't match the
  aspect's content, fails the job with a normal request validation error
  (e.g. `cannot resolve aspect '…'` or `JSON pointer '/x': no member 'x'`).

## Fields that hold aspect URNs

Some fields are meant to receive an aspect URN *as a value* — for example a
service that annotates an existing aspect. Declare those fields with the
`AspectUrn` type and they are never resolved:

```python
from ivcap_service import AspectUrn, with_schema

@with_schema("urn:sd:schema:annotator.request.1")
class Request(BaseModel):
    target: AspectUrn = Field(description="Aspect to annotate")
    related: list[AspectUrn] = Field([], description="Further aspects")
    threshold: float = Field(description="Can be given as a reference")
```

`AspectUrn` is a plain `str` for pydantic; it is shorthand for
`Annotated[str, ASPECT_URN]`. It is recognised wherever the type appears:
directly, in `Optional[...]` / `... | None`, in lists, sets, tuples and dict
values, in nested models, and on fields with an alias.

## Bare URNs and the mandatory `#`

Only references containing `#` are resolved. A *bare* aspect URN
(`urn:ivcap:aspect:<uuid>`) in a field that is not declared `AspectUrn` is
left unchanged, and a warning is logged on the `ivcap.aspect_ref` logger, e.g.:

```
'/tags/1': aspect URN 'urn:ivcap:aspect:…' without '#<json-pointer>' is not
resolved - append '#' (whole aspect) or '#/path' to resolve it, or declare
the field as 'AspectUrn' if it is meant to be a URN
```

This catches the most likely mistake — a reference missing its path —
without silently changing values that really are URNs. If the field is not a
string (say an `int`), validation fails as well.

## Opting out

Resolution is enabled by default for models decorated with `@with_schema`.
To switch it off for a model:

```python
@with_schema("urn:sd:schema:my_service.request.1", aspect_refs=False)
class Request(BaseModel):
    ...
```

Models that don't use `@with_schema` can opt in with `@with_aspect_refs`:

```python
from ivcap_service import with_aspect_refs

@with_aspect_refs
class Request(BaseModel):
    ...
```

Result models are usually decorated with `@with_schema` too. That is
harmless: references are only resolved when the SDK validates an incoming
request, never when your code constructs a model.

## Local development and testing

With `--test-file`, requests go through the same code path, so references in
a test request are resolved too. Without a platform URL (`IVCAP_URL` /
`IVCAP_BASE_URL`), `ctxt.ivcap` is a local, file-based client and aspects are
read from `$IVCAP_LOCAL_DIR/aspects/<uuid>.json` (see the `ivcap-client`
documentation for details).

In unit tests, validating a model directly — `Request.model_validate(data)` or
`Request(**data)` — does **not** resolve references; no network access
happens. To test resolution, pass a resolver in the validation context:

```python
from ivcap_service import ASPECT_RESOLVER_CONTEXT_KEY, make_aspect_resolver

aspects = {"urn:ivcap:aspect:1234": {"depth": 3}}
resolver = make_aspect_resolver(None, fetch=lambda _client, urn: aspects[urn])

req = Request.model_validate(
    {"depth": "urn:ivcap:aspect:1234#/depth", "label": "x"},
    context={ASPECT_RESOLVER_CONTEXT_KEY: resolver},
)
assert req.depth == 3
```

`make_aspect_resolver(client, fetch=...)` accepts any `fetch(client, urn)`
function returning the aspect's content; the default fetches it with the IVCAP
client.

## Limitations

- **Published schemas.** The service's JSON schema (e.g. from
  `--print-service-description`) still describes `depth` as an integer. Tools
  that check requests against that schema *before* submitting them would
  reject a reference.
- **Ambiguous unions.** For a field typed as a union of several models
  (`A | B`), the SDK can't tell which model a value is meant for, so it scans
  that value without regard to `AspectUrn` declarations inside `A` or `B`. A
  union with a single model (`Leaf | int | None`) is handled correctly.
- **Synchronous fetching.** Aspects are fetched one after another while the
  request is parsed.

## See also

- [Job Processing](job-processing.md) — request and result models
- [API: Aspect References](../api/aspect-references.md)
