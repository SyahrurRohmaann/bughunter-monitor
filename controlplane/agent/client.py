"""Klien API OpenAI-compatible untuk agent runtime (TN1.1).

Kontrak:

- ``POST {base_url}/chat/completions`` dengan ``messages`` + ``tools``.
- API key dibaca dari file ``api_key_ref`` lewat :mod:`controlplane.secrets`.
  Key **tidak pernah** masuk log, repr, atau pesan exception.
- ``GET {base_url}/models`` dipakai N0 (``api/routers/providers.py``); modul ini
  tidak menduplikasi parsing katalog.
- Transport injectable supaya tes tidak menyentuh jaringan sama sekali.

Klasifikasi error (semua subclass :class:`ProviderError`):

===========================  ===============================================
``ProviderTimeout``          timeout/sambungan putus
``ProviderHTTPError``        respons non-2xx (status + kelas, tanpa body/key)
``ProviderProtocolError``    JSON/struktur respons tidak sesuai kontrak
===========================  ===============================================

Pesan error hanya memuat status/kelas — **tidak** body provider, karena body
bisa memantulkan header ``Authorization``.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

import httpx

from controlplane.secrets import SecretWriteError, read_key_path

__all__ = [
    "ProviderError",
    "ProviderTimeout",
    "ProviderHTTPError",
    "ProviderProtocolError",
    "ToolCall",
    "ChatResult",
    "AgentClient",
]

DEFAULT_TIMEOUT_S = float(os.environ.get("CP_MODEL_TIMEOUT_S", "120"))
DEFAULT_RETRIES = int(os.environ.get("CP_MODEL_RETRIES", "3"))


def _retryable(err: ProviderError) -> bool:
    """429/5xx/timeout layak dicoba ulang; 4xx lain tidak (error permanen)."""
    if isinstance(err, ProviderHTTPError):
        return err.status == 429 or err.status >= 500
    return isinstance(err, ProviderTimeout)


class ProviderError(RuntimeError):
    """Kesalahan memanggil provider. Pesan tidak pernah memuat API key."""


class ProviderTimeout(ProviderError):
    """Timeout atau sambungan gagal."""


class ProviderHTTPError(ProviderError):
    """Provider mengembalikan status non-2xx."""

    def __init__(self, status: int):
        super().__init__(f"provider mengembalikan HTTP {status}")
        self.status = status


class ProviderProtocolError(ProviderError):
    """Respons tidak sesuai kontrak (JSON rusak / field wajib hilang)."""


@dataclass(frozen=True)
class ToolCall:
    """Satu ``tool_call`` dari model."""

    id: str
    name: str
    arguments: dict = field(default_factory=dict)
    raw_arguments: str = ""


@dataclass(frozen=True)
class ChatResult:
    """Hasil satu putaran model."""

    content: str | None
    tool_calls: list[ToolCall]
    finish_reason: str
    usage: dict = field(default_factory=dict)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


def _parse_tool_call(raw: object) -> ToolCall | None:
    """Parse satu tool_call; return None bila bentuknya tidak sesuai."""
    if not isinstance(raw, dict):
        return None
    call_id = raw.get("id")
    fn = raw.get("function")
    if not isinstance(fn, dict):
        return None
    name = fn.get("name")
    if not isinstance(call_id, str) or not call_id:
        return None
    if not isinstance(name, str) or not name:
        return None
    raw_args = fn.get("arguments")
    if raw_args is None:
        raw_args = "{}"
    if not isinstance(raw_args, str):
        # Sebagian provider mengirim objek, bukan string JSON.
        args = raw_args if isinstance(raw_args, dict) else {}
        return ToolCall(id=call_id, name=name, arguments=args,
                        raw_arguments=json.dumps(args, ensure_ascii=False))
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError:
        # Argumen bukan JSON: biarkan loop melaporkannya sebagai error tool,
        # jangan crash seluruh run.
        args = {}
    if not isinstance(args, dict):
        args = {}
    return ToolCall(id=call_id, name=name, arguments=args, raw_arguments=raw_args)


class AgentClient:
    """Klien satu provider/model. Satu instance per run.

    Args:
        base_url: akar API, mis. ``http://127.0.0.1:20128/v1``.
        model_id: id model.
        api_key: key mentah. Disimpan di memori; ``repr`` menyembunyikannya.
        api_key_ref: alternatif — path file ``0600`` yang dibaca saat dibutuhkan.
        transport: seam untuk tes (``httpx.MockTransport``).
        timeout_s: batas waktu per panggilan.
    """

    def __init__(self, *, base_url: str, model_id: str,
                 api_key: str | None = None, api_key_ref: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 timeout_s: float | None = None,
                 api_mode: str = "chat_completions"):
        if not base_url:
            raise ValueError("base_url kosong")
        if not model_id:
            raise ValueError("model_id kosong")
        self.base_url = base_url.rstrip("/")
        self.model_id = model_id
        self.api_mode = api_mode
        self._api_key = api_key
        self._api_key_ref = api_key_ref
        self._transport = transport
        self.timeout_s = DEFAULT_TIMEOUT_S if timeout_s is None else float(timeout_s)

    # --- rahasia -------------------------------------------------------------

    def __repr__(self) -> str:  # noqa: D105 - sengaja tidak menampilkan key
        return (f"AgentClient(base_url={self.base_url!r}, model_id={self.model_id!r}, "
                f"api_key=<redacted>)")

    def __str__(self) -> str:
        return self.__repr__()

    def _key(self) -> str:
        """Ambil key dari memori atau dari file ref. Tidak pernah di-log."""
        if self._api_key:
            return self._api_key
        if self._api_key_ref:
            try:
                return read_key_path(self._api_key_ref)
            except SecretWriteError as exc:
                raise ProviderError("api_key_ref tidak bisa dibaca") from exc
        raise ProviderError("provider tidak punya api_key/api_key_ref")

    # --- HTTP ----------------------------------------------------------------

    def _client(self) -> httpx.Client:
        kwargs: dict = {"timeout": self.timeout_s}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             *, temperature: float | None = None,
             tool_choice: str | None = "auto") -> ChatResult:
        """Satu putaran: kirim transkrip + tools, terima langkah berikutnya."""
        body: dict = {"model": self.model_id, "messages": messages}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        if temperature is not None:
            body["temperature"] = temperature

        headers = {
            "Authorization": f"Bearer {self._key()}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"
        attempts = DEFAULT_RETRIES if DEFAULT_RETRIES > 0 else 1
        for attempt in range(attempts):
            started = time.monotonic()
            try:
                with self._client() as client:
                    resp = client.post(url, json=body, headers=headers)
            except httpx.TimeoutException:
                err: ProviderError = ProviderTimeout("timeout memanggil provider")
            except httpx.HTTPError as exc:
                # Kelas exception saja — pesan httpx bisa memuat URL/header.
                err = ProviderTimeout(
                    f"gagal terhubung ke provider ({exc.__class__.__name__})")
            else:
                latency_ms = int((time.monotonic() - started) * 1000)
                if 200 <= resp.status_code < 300:
                    try:
                        payload = _decode_payload(resp)
                    except (json.JSONDecodeError, ValueError):
                        raise ProviderProtocolError("respons provider bukan JSON") from None
                    result = self._parse_chat(payload)
                    # usage dilengkapi latency agar pemanggil bisa mencatat usage_counters.
                    usage = dict(result.usage)
                    usage.setdefault("latency_ms", latency_ms)
                    return ChatResult(content=result.content, tool_calls=result.tool_calls,
                                      finish_reason=result.finish_reason, usage=usage)
                err = ProviderHTTPError(resp.status_code)

            if attempt + 1 >= attempts or not _retryable(err):
                raise err
            time.sleep(min(2 ** attempt, 8))

    @staticmethod
    def _parse_chat(payload: object) -> ChatResult:
        if not isinstance(payload, dict):
            raise ProviderProtocolError("respons provider bukan objek JSON")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderProtocolError("respons provider tanpa choices")
        first = choices[0]
        if not isinstance(first, dict):
            raise ProviderProtocolError("choices[0] bukan objek")
        message = first.get("message")
        if not isinstance(message, dict):
            raise ProviderProtocolError("choices[0].message tidak ada")

        content = message.get("content")
        if content is not None and not isinstance(content, str):
            content = str(content)

        raw_calls = message.get("tool_calls")
        calls: list[ToolCall] = []
        if isinstance(raw_calls, list):
            for raw in raw_calls:
                parsed = _parse_tool_call(raw)
                if parsed is not None:
                    calls.append(parsed)

        finish = first.get("finish_reason")
        if not isinstance(finish, str) or not finish:
            finish = "tool_calls" if calls else "stop"

        usage_raw = payload.get("usage")
        usage = usage_raw if isinstance(usage_raw, dict) else {}
        return ChatResult(content=content, tool_calls=calls,
                          finish_reason=finish, usage=usage)


def _decode_payload(resp: httpx.Response) -> dict:
    """Parse body chat: JSON biasa ATAU stream SSE yang dicampur `data: [DONE]`.

    Sebagian gateway (mis. 9router) membalas body JSON utuh dengan trailing
    `data: [DONE]` dan `content-type: text/event-stream`, sehingga
    ``resp.json()`` gagal pada byte ekor. Tanpa toleransi ini setiap panggilan
    model jadi ProviderProtocolError (worker exit 30 -> quarantined).
    """
    text = resp.text.strip()
    try:
        return resp.json()
    except ValueError:
        pass
    # Kasus 1: seluruh body berupa event SSE (tiap baris data: ...). Rangkum
    # delta/message content; tool_calls dari event terakhir yang membawanya.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines and all(ln.startswith("data:") for ln in lines):
        return _decode_sse_events(lines)
    # Kasus 2: JSON utuh diikuti marker (`...}data: [DONE]`). Ambil objek JSON
    # terdepan yang diseimbangkan kurung kurawalnya.
    start, depth, in_str, esc = -1, 0, False, False
    for i, ch in enumerate(text):
        if start < 0:
            if ch == "{":
                start, depth = i, 1
            continue
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = json.loads(text[start:i + 1])
                if isinstance(candidate, dict):
                    return candidate
    raise ValueError("tidak ada JSON/SSE yang bisa diuraikan")


def _decode_sse_events(lines: list[str]) -> dict:
    """Gabungkan event SSE chat-completion menjadi satu payload chat non-stream."""
    chunks: list[str] = []
    message: dict | None = None
    tool_calls: list = []
    finish = "stop"
    usage: dict = {}
    for line in lines:
        body = line[5:].strip()
        if not body or body == "[DONE]":
            continue
        try:
            evt = json.loads(body)
        except ValueError:
            continue
        if not isinstance(evt, dict):
            continue
        if isinstance(evt.get("usage"), dict):
            usage = evt["usage"]
        for choice in evt.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or choice.get("message") or {}
            if not isinstance(delta, dict):
                continue
            if isinstance(delta.get("content"), str):
                chunks.append(delta["content"])
            if isinstance(delta.get("tool_calls"), list) and delta["tool_calls"]:
                tool_calls = delta["tool_calls"]
            if delta.get("role"):
                message = {"role": delta["role"]}
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
    if not chunks and not tool_calls and message is None:
        raise ValueError("event SSE tanpa content")
    msg: dict = {"role": (message or {}).get("role", "assistant"),
                 "content": "".join(chunks) if chunks else None}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    payload: dict = {"choices": [{"message": msg, "finish_reason": finish}]}
    if usage:
        payload["usage"] = usage
    return payload


# Alias historis: sebagian dokumen menyebut `list_models_client`.
def model_catalog_url(base_url: str) -> str:
    """URL katalog model — dipakai N0; disediakan di sini untuk pemanggil agent."""
    return f"{base_url.rstrip('/')}/models"
