#
# Copyright (c) 2026 Commonwealth Scientific and Industrial Research Organisation (CSIRO). All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file. See the AUTHORS file for names of contributors.
#
"""Errors and responses for rerouted external calls must refer to the
original URL, not the sidecar/proxy address used on the wire."""

import asyncio

import httpx
import pytest
import requests

PROXY_URL = "http://127.0.0.1:8888"
EXTERNAL_URL = "https://booq.org/some/path"


@pytest.fixture
def rerouted(monkeypatch):
    """Route external calls through a fake proxy and install the SDK patches.

    monkeypatch restores the original `send` methods after each test.
    """
    import ivcap_service.context as context_mod

    monkeypatch.setattr(context_mod, "ivcap_proxy_url", PROXY_URL)
    monkeypatch.setattr(httpx.Client, "send", httpx.Client.send)
    monkeypatch.setattr(httpx.AsyncClient, "send", httpx.AsyncClient.send)
    monkeypatch.setattr(requests.Session, "send", requests.Session.send)
    context_mod.set_context(lambda: None)
    return context_mod


def _redirect_handler(request: httpx.Request) -> httpx.Response:
    # The proxy answers with a permanent redirect to the external location.
    assert str(request.url).startswith(PROXY_URL)
    return httpx.Response(308, headers={"Location": "https://booq.org/post"})


def test_httpx_error_message_refers_to_original_url(rerouted):
    client = httpx.Client(transport=httpx.MockTransport(_redirect_handler))

    response = client.get(EXTERNAL_URL)

    assert str(response.url) == EXTERNAL_URL
    with pytest.raises(httpx.HTTPStatusError) as exc:
        response.raise_for_status()
    message = str(exc.value)
    assert f"for url '{EXTERNAL_URL}'" in message
    assert PROXY_URL not in message


def test_httpx_async_error_message_refers_to_original_url(rerouted):
    async def _run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(_redirect_handler))
        return await client.get(EXTERNAL_URL)

    response = asyncio.run(_run())

    assert str(response.url) == EXTERNAL_URL
    with pytest.raises(httpx.HTTPStatusError) as exc:
        response.raise_for_status()
    assert PROXY_URL not in str(exc.value)


def test_requests_response_url_refers_to_original_url(rerouted):
    class _ProxyAdapter(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):
            _redirect_handler(httpx.Request("GET", request.url))
            response = requests.Response()
            response.status_code = 308
            response.headers["Location"] = "https://booq.org/post"
            response.request = request
            return response

        def close(self):
            pass

    session = requests.Session()
    # The URL is rerouted to the (http) proxy before the adapter is selected.
    session.mount("http://", _ProxyAdapter())

    response = session.get(EXTERNAL_URL, allow_redirects=False)

    assert response.url == EXTERNAL_URL
    assert response.request.url == EXTERNAL_URL
