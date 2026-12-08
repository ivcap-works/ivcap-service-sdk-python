#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
import logging
from typing import Annotated, Any
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel, Field, ValidationError, model_validator

from ivcap_service import (
    ASPECT_RESOLVER_CONTEXT_KEY,
    ASPECT_URN,
    AspectUrn,
    make_aspect_resolver,
    resolve_json_pointer,
    with_aspect_refs,
    with_schema,
)
from ivcap_service.aspect_ref import fetch_aspect_content

A1 = "urn:ivcap:aspect:00000000-0000-0000-0000-000000000001"
A2 = "urn:ivcap:aspect:00000000-0000-0000-0000-000000000002"

STORE: dict[str, Any] = {
    A1: {"depth": 42, "neg": -1, "items": [{"name": "a"}, {"name": "b"}], "a/b": 7},
    A2: {"xs": [1, 2, 3]},
}


def _resolver(calls: list[str] | None = None):
    def fetch(_client, urn):
        if calls is not None:
            calls.append(urn)
        if urn not in STORE:
            raise KeyError(urn)
        return STORE[urn]

    return make_aspect_resolver(lambda: object(), fetch=fetch)


def _ctx(calls=None):
    return {ASPECT_RESOLVER_CONTEXT_KEY: _resolver(calls)}


class Inner(BaseModel):  # deliberately NOT decorated
    xs: list[int]


@with_aspect_refs
class Req(BaseModel):
    """A request"""

    depth: int = Field(gt=0)
    name: str = "x"
    inner: Inner | None = None


def test_resolves_pointer_and_validates():
    r = Req.model_validate_json(f'{{"depth": "{A1}#/depth"}}', context=_ctx())
    assert r.depth == 42


def test_constraints_apply_to_resolved_value():
    with pytest.raises(ValidationError) as e:
        Req.model_validate({"depth": f"{A1}#/neg"}, context=_ctx())
    assert e.value.errors()[0]["type"] == "greater_than"


def test_nested_undecorated_model_and_list_and_whole_aspect():
    r = Req.model_validate(
        {"depth": 1, "inner": {"xs": [f"{A1}#/a~1b", f"{A2}#/xs/2"]}}, context=_ctx()
    )
    assert r.inner is not None and r.inner.xs == [7, 3]
    r = Req.model_validate({"depth": 1, "inner": f"{A2}#"}, context=_ctx())
    assert r.inner is not None and r.inner.xs == [1, 2, 3]


def test_aspect_fetched_once_per_resolver():
    calls: list[str] = []
    Req.model_validate(
        {"depth": f"{A1}#/depth", "name": f"{A1}#/items/1/name"}, context=_ctx(calls)
    )
    assert calls == [A1]


def test_unresolvable_reference_is_validation_error():
    with pytest.raises(ValidationError, match="cannot resolve aspect"):
        Req.model_validate(
            {"depth": "urn:ivcap:aspect:does-not-exist#/depth"}, context=_ctx()
        )
    with pytest.raises(ValidationError, match="no member 'nope'"):
        Req.model_validate({"depth": f"{A1}#/nope"}, context=_ctx())


def test_without_resolver_input_is_untouched():
    with pytest.raises(ValidationError) as e:
        Req.model_validate({"depth": f"{A1}#/depth"})
    assert e.value.errors()[0]["type"] == "int_parsing"
    assert Req(depth=3).depth == 3


def test_decorator_preserves_identity_and_runs_before_own_validators():
    seen = []

    @with_aspect_refs
    class M(BaseModel):
        """doc"""

        v: int

        @model_validator(mode="before")
        @classmethod
        def own(cls, d):
            seen.append(d["v"])
            return d

    assert M.__name__ == "M" and M.__doc__ == "doc"
    assert M.__qualname__.endswith("M")
    assert list(M.model_json_schema()["properties"]) == ["v"]
    M.model_validate({"v": f"{A1}#/depth"}, context=_ctx())
    assert seen == [42]
    assert Req.__doc__ == "A request"


def test_with_schema_aspect_refs():
    @with_schema("urn:sd:schema.test.1", aspect_refs=True)
    class S(BaseModel):
        depth: int

    s = S.model_validate(
        {"$schema": "urn:sd:schema.test.1", "depth": f"{A1}#/depth"}, context=_ctx()
    )
    assert s.depth == 42

    @with_schema("urn:sd:schema.test.1")  # enabled by default
    class Dflt(BaseModel):
        depth: int

    assert Dflt.model_validate({"depth": f"{A1}#/depth"}, context=_ctx()).depth == 42

    @with_schema("urn:sd:schema.test.1", aspect_refs=False)
    class Off(BaseModel):
        ref: str

    p = Off.model_validate({"ref": f"{A1}#/depth"}, context=_ctx())
    assert p.ref == f"{A1}#/depth"  # opted out -> kept as is


def test_resolve_json_pointer_rfc6901():
    doc = {"foo": ["bar", "baz"], "": 0, "a/b": 1, "m~n": 8}
    assert resolve_json_pointer(doc, "") is doc
    assert resolve_json_pointer(doc, "/foo/0") == "bar"
    assert resolve_json_pointer(doc, "/") == 0
    assert resolve_json_pointer(doc, "/a~1b") == 1
    assert resolve_json_pointer(doc, "/m~0n") == 8
    for bad in ["foo", "/foo/01", "/foo/2", "/foo/-", "/foo/0/x"]:
        with pytest.raises(ValueError):
            resolve_json_pointer(doc, bad)


def test_percent_encoded_pointer_in_fragment():
    STORE[A2 + "x"] = {"a b": 5}
    try:
        r = Req.model_validate({"depth": f"{A2}x#/a%20b"}, context=_ctx())
        assert r.depth == 5
    finally:
        del STORE[A2 + "x"]


def test_fetch_aspect_content_uses_local_get_aspect():
    local = MagicMock()
    local.get_aspect.return_value.content = {"v": 1}
    assert fetch_aspect_content(local, A1) == {"v": 1}
    local.get_aspect.assert_called_once_with(A1)


def test_fetch_aspect_content_remote_client(monkeypatch):
    import ivcap_client.aspect as amod

    class Remote:  # no 'get_aspect' -> goes through ivcap_client.aspect.Aspect
        _client = object()

    class Parsed:
        def to_dict(self):
            return {"id": A1, "content": {"v": 2}}

    resp = MagicMock(status_code=200, parsed=Parsed())
    monkeypatch.setattr(amod.aspect_read, "sync_detailed", lambda *a, **k: resp)
    assert fetch_aspect_content(Remote(), A1) == {"v": 2}


def test_do_job_resolves_aspect_refs(monkeypatch):
    from ivcap_service import service as svc

    monkeypatch.setattr(svc, "make_aspect_resolver", lambda _client_f: _resolver())
    received = []

    def worker(req: Req) -> Req:
        received.append(req)
        return req

    ctxt = MagicMock()
    ctxt.input_model = Req
    ctxt.output_model = Req
    ctxt.worker_fn = worker
    ctxt.fn_add_job_context = None
    job = {
        "id": "urn:ivcap:job:1",
        "in-content-type": "application/json",
        "in-content": {"depth": f"{A1}#/depth"},
    }
    svc.do_job(job, ctxt)
    assert received[0].depth == 42


# --- 'AspectUrn' declarations and the mandatory '#' -------------------------


class Leaf(BaseModel):  # NOT decorated
    src: AspectUrn
    v: int


@with_aspect_refs
class Decl(BaseModel):
    source: AspectUrn
    opt_source: AspectUrn | None = None
    sources: list[AspectUrn] = []
    by_name: dict[str, AspectUrn] = {}
    explicit: Annotated[str, ASPECT_URN] = ""
    aliased: AspectUrn = Field("", alias="aliasedSource")
    leaves: list[Leaf] = []
    union_leaf: Leaf | int | None = None
    depth: int = 0


def test_declared_urn_fields_are_never_resolved(caplog):
    ref = f"{A1}#/depth"
    d = Decl.model_validate(
        {
            "source": ref,
            "opt_source": ref,
            "sources": [A1, ref],
            "by_name": {"a": ref},
            "explicit": ref,
            "aliasedSource": ref,
            "leaves": [{"src": ref, "v": ref}],
            "union_leaf": {"src": A1, "v": ref},
            "depth": ref,
        },
        context=_ctx(),
    )
    assert (d.source, d.opt_source, d.explicit, d.aliased) == (ref, ref, ref, ref)
    assert d.sources == [A1, ref] and d.by_name == {"a": ref}
    assert d.leaves[0].src == ref and d.leaves[0].v == 42
    assert isinstance(d.union_leaf, Leaf)
    assert d.union_leaf.src == A1 and d.union_leaf.v == 42
    assert d.depth == 42
    assert not [r for r in caplog.records if r.name == "ivcap.aspect_ref"]


def test_bare_urn_is_not_resolved_and_warns(caplog):
    @with_aspect_refs
    class M(BaseModel):
        name: str
        tags: list[str] = []

    with caplog.at_level(logging.WARNING, logger="ivcap.aspect_ref"):
        m = M.model_validate({"name": A1, "tags": ["x", A2]}, context=_ctx())
    assert m.name == A1 and m.tags == ["x", A2]
    msgs = [r.getMessage() for r in caplog.records if r.name == "ivcap.aspect_ref"]
    assert len(msgs) == 2
    assert msgs[0].startswith("'/name'") and msgs[1].startswith("'/tags/1'")


def test_bare_urn_in_int_field_warns_and_fails_validation(caplog):
    with caplog.at_level(logging.WARNING, logger="ivcap.aspect_ref"):
        with pytest.raises(ValidationError):
            Req.model_validate({"depth": A1}, context=_ctx())
    assert any(r.name == "ivcap.aspect_ref" for r in caplog.records)


def test_hash_alone_selects_whole_aspect():
    @with_aspect_refs
    class M(BaseModel):
        cfg: dict[str, list[int]]

    assert M.model_validate({"cfg": f"{A2}#"}, context=_ctx()).cfg == {"xs": [1, 2, 3]}


def test_nested_decorated_model_is_walked_once(caplog):
    @with_aspect_refs
    class Child(BaseModel):
        name: str

    @with_aspect_refs
    class Parent(BaseModel):
        child: Child

    calls: list[str] = []
    with caplog.at_level(logging.WARNING, logger="ivcap.aspect_ref"):
        p = Parent.model_validate(
            {"child": {"name": f"{A1}#/items/0/name"}, "x": A1}, context=_ctx(calls)
        )
    assert p.child.name == "a" and calls == [A1]
    assert len([r for r in caplog.records if r.name == "ivcap.aspect_ref"]) == 1
