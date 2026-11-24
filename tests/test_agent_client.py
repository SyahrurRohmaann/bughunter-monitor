"""Tes klien OpenAI-compatible (TN1.1).

Semua tes memakai ``httpx.MockTransport`` — tidak ada jaringan nyata.
"""

import json

import httpx
import pytest

from controlplane.agent.client import (
    AgentClient,
    ProviderHTTPError,
    ProviderProtocolError,
    ProviderTimeout,
)

BASE = "http://fake.local/v1"


def _client(handler, **kw) -> AgentClient:
    return AgentClient(base_url=BASE, model_id="test-model", api_key="sk-uji-rahasia-123",
                       transport=httpx.MockTransport(handler), **kw)


def test_parses_tool_calls():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        body = json.loads(request.content)
        assert body["model"] == "test-model"
        assert body["tools"], "tools harus dikirim"
        return httpx.Response(200, json={
            "choices": [{"message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "call_1", "type": "function",
                                "function": {"name": "list_areas",
                                             "arguments": '{"x": 1}'}}],
            }, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        })

    result = _client(handler).chat([{"role": "user", "content": "hi"}], [{"type": "function"}])
    assert result.finish_reason == "tool_calls"
    assert result.wants_tools is True
    assert result.tool_calls[0].name == "list_areas"
    assert result.tool_calls[0].arguments == {"x": 1}
    assert result.usage["prompt_tokens"] == 10


def test_plain_text_response_has_no_tool_calls():
    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "selesai"},
                         "finish_reason": "stop"}]})

    result = _client(handler).chat([{"role": "user", "content": "hi"}])
    assert result.content == "selesai"
    assert result.tool_calls == []
    assert result.wants_tools is False


def test_http_error_classified_without_leaking_key():
    def handler(request):
        return httpx.Response(500, json={"error": "boom"})

    with pytest.raises(ProviderHTTPError) as excinfo:
        _client(handler).chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.status == 500
    assert "sk-uji-rahasia-123" not in str(excinfo.value)


def test_timeout_is_classified():
    def handler(request):
        raise httpx.ConnectTimeout("timeout")

    with pytest.raises(ProviderTimeout):
        _client(handler).chat([{"role": "user", "content": "hi"}])


def test_malformed_response_is_protocol_error():
    def handler(request):
        return httpx.Response(200, content=b"bukan json", headers={"content-type": "application/json"})

    with pytest.raises(ProviderProtocolError):
        _client(handler).chat([{"role": "user", "content": "hi"}])


def test_repr_and_str_never_expose_key():
    client = _client(lambda r: httpx.Response(200, json={}))
    assert "sk-uji-rahasia-123" not in repr(client)
    assert "sk-uji-rahasia-123" not in str(client)


def test_invalid_json_arguments_do_not_crash():
    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "finish", "arguments": "{bukan json"}}]},
                "finish_reason": "tool_calls"}]})

    result = _client(handler).chat([{"role": "user", "content": "hi"}])
    # Argumen rusak → dict kosong, bukan exception; loop yang melaporkannya.
    assert result.tool_calls[0].arguments == {}


def test_bearer_header_sent_from_api_key():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"},
                                                      "finish_reason": "stop"}]})

    _client(handler).chat([{"role": "user", "content": "hi"}])
    assert seen["auth"] == "Bearer sk-uji-rahasia-123"
