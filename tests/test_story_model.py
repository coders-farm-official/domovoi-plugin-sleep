"""Storytime asks the house's Q&A model the way the house's own answers do:
the house's keep_alive and context window, so a story neither unloads the
model early nor reloads it at another window (reported 2026-12-03: after
a story the model came back at a 32k window, and voice turns waited for it)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from domovoi_plugin_sleep import stories


class FakeResp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeOllama:
    def __init__(self, loaded=None):
        self.posts: list[dict] = []
        self.gets: list[str] = []
        self.loaded = loaded or []

    async def get(self, url):
        self.gets.append(url)
        return FakeResp({"models": self.loaded})

    async def post(self, url, json):
        assert url == "http://127.0.0.1:11434/api/generate"
        self.posts.append(json)
        return FakeResp({"response": " Once upon a time. "})


def _sdk(ollama: FakeOllama, **shared):
    """``core_config`` raises AttributeError for a setting the core doesn't
    share, as the real view does."""
    @asynccontextmanager
    async def client(timeout=None):
        yield ollama

    cfg = SimpleNamespace(ollama_url="http://127.0.0.1:11434/", ollama_model="llama3.2", **shared)
    return SimpleNamespace(core_config=cfg, http=SimpleNamespace(client=client))


async def _ask(sdk) -> dict:
    assert await stories.generate(sdk, "a fox", max_tokens=50) == "Once upon a time."
    (body,) = sdk.http_ollama.posts
    return body


def _with(ollama, **shared):
    sdk = _sdk(ollama, **shared)
    sdk.http_ollama = ollama
    return sdk


@pytest.mark.asyncio
async def test_the_houses_keep_alive_and_context_window_are_sent():
    body = await _ask(_with(FakeOllama(), ollama_keep_alive="24h", ollama_num_ctx=8192))
    assert body["keep_alive"] == "24h"
    assert body["options"]["num_ctx"] == 8192
    assert body["options"]["num_predict"] == 50
    assert body["model"] == "llama3.2"


@pytest.mark.asyncio
async def test_no_ten_minute_keep_alive_any_more():
    body = await _ask(_with(FakeOllama(), ollama_keep_alive="24h", ollama_num_ctx=0))
    assert body["keep_alive"] != "10m"


@pytest.mark.asyncio
async def test_unset_settings_go_out_as_the_core_sends_them():
    """num_ctx 0 = not sent; a blank keep_alive = not sent; a bare number
    is a number of seconds."""
    body = await _ask(_with(FakeOllama(), ollama_keep_alive="", ollama_num_ctx=0))
    assert "keep_alive" not in body and "num_ctx" not in body["options"]
    body = await _ask(_with(FakeOllama(), ollama_keep_alive="-1", ollama_num_ctx="4096"))
    assert body["keep_alive"] == -1 and body["options"]["num_ctx"] == 4096


@pytest.mark.asyncio
async def test_a_core_that_doesnt_share_them_keeps_the_loaded_window():
    """Older cores: the core's default keep_alive, and the window the model
    is loaded with now (so asking doesn't reload it)."""
    ollama = FakeOllama(loaded=[
        {"name": "qwen3:8b", "context_length": 32768},
        {"name": "llama3.2:latest", "context_length": 8192},
    ])
    body = await _ask(_with(ollama))
    assert body["keep_alive"] == "24h"
    assert body["options"]["num_ctx"] == 8192
    assert ollama.gets == ["http://127.0.0.1:11434/api/ps"]


@pytest.mark.asyncio
async def test_a_model_not_loaded_on_an_older_core_sends_no_window():
    body = await _ask(_with(FakeOllama(loaded=[{"name": "qwen3:8b", "context_length": 32768}])))
    assert "num_ctx" not in body["options"]
