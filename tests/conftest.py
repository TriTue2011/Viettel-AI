"""Shared pytest fixtures and Home Assistant test shims for viettel_ai."""
from __future__ import annotations

from dataclasses import dataclass, field
import io
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock
import wave

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest_asyncio

# HA 2023.7.3 in the local test environment imports mutagen inside
# homeassistant.components.tts and hits a circular import if stt/tts is
# imported before persistent_notification. Provide minimal stubs only when
# mutagen is unavailable so the suite runs cleanly without external deps.
if "mutagen" not in sys.modules:
    try:
        import mutagen  # noqa: F401
    except ModuleNotFoundError:
        _mutagen = types.ModuleType("mutagen")
        _mutagen_id3 = types.ModuleType("mutagen.id3")
        _mutagen_id3.ID3 = object
        _mutagen_id3.TextFrame = object
        sys.modules["mutagen"] = _mutagen
        sys.modules["mutagen.id3"] = _mutagen_id3

import homeassistant.components.persistent_notification  # noqa: E402, F401
import homeassistant.components.stt  # noqa: E402, F401
import homeassistant.components.tts  # noqa: E402, F401

VALID_TEST_TOKEN = "TEST_SECRET_TOKEN_12345"


def make_wav_bytes(
    pcm_data: bytes = b"\x00\x01" * 160,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
) -> bytes:
    """Build a valid RIFF/WAVE byte buffer from raw PCM samples."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(sample_width)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_data)
    return buf.getvalue()


def make_mp3_frame(payload: bytes = b"\xaa" * 16) -> bytes:
    """Build a minimal fake MP3 frame buffer for concatenation assertions."""
    return b"\xff\xfb\x90\x00" + payload


def make_id3v2_tag(body: bytes = b"TIT2\x00\x00\x00\x01\x00\x00\x00") -> bytes:
    """Build an ID3v2.3 header + body with a valid syncsafe 28-bit size."""
    size = len(body)
    syncsafe = bytes(
        [
            (size >> 21) & 0x7F,
            (size >> 14) & 0x7F,
            (size >> 7) & 0x7F,
            size & 0x7F,
        ]
    )
    return b"ID3\x03\x00\x00" + syncsafe + body


def make_id3v1_tag(title: bytes = b"ViettelTest") -> bytes:
    """Build a 128-byte ID3v1 trailer."""
    payload = (b"TAG" + title).ljust(128, b"\x00")
    return payload[:128]


@dataclass
class FakeViettelServer:
    """In-memory fake Viettel AI API server backed by aiohttp TestServer."""

    server: TestServer
    valid_token: str = VALID_TEST_TOKEN
    requests: list[dict[str, Any]] = field(default_factory=list)
    tts_handler: Any = None
    voices_handler: Any = None
    stt_handler: Any = None
    tts_request_id: str = "req-test-001"
    stt_response_payload: dict[str, Any] = field(
        default_factory=lambda: {
            "code": 200,
            "message": "success",
            "response": {"result": "xin chào việt nam"},
        }
    )
    voices_payload: Any = field(
        default_factory=lambda: [
            {"code": "hn-quynhanh", "name": "Quỳnh Anh — Nữ miền Bắc"},
            {"code": "hcm-diemmy", "name": "Diễm My — Nữ miền Nam"},
        ]
    )

    @property
    def base_url(self) -> str:
        return str(self.server.make_url("")).rstrip("/")

    async def handle_tts(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "headers": dict(request.headers),
                "json": body,
            }
        )
        if self.tts_handler is not None:
            return await self.tts_handler(request, body)

        if body.get("token") != self.valid_token:
            return web.json_response(
                {
                    "code": 401,
                    "vi_message": "Token không hợp lệ",
                    "en_message": "Invalid token",
                },
                status=401,
            )

        tts_option = body.get("tts_return_option")
        if tts_option == 2:
            # Vary PCM payload deterministically by text length/content for concat checks
            pcm = (body.get("text", "a").encode("utf-8")[:16].ljust(16, b"\x00")) * 2
            audio = make_wav_bytes(pcm_data=pcm)
            content_type = "audio/wav"
        else:
            audio = make_mp3_frame(body.get("text", "a").encode("utf-8")[:16])
            content_type = "audio/mpeg"

        return web.Response(
            body=audio,
            status=200,
            headers={
                "Content-Type": content_type,
                "request_id": self.tts_request_id,
            },
        )

    async def handle_voices(self, request: web.Request) -> web.StreamResponse:
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "headers": dict(request.headers),
            }
        )
        if self.voices_handler is not None:
            return await self.voices_handler(request)
        return web.json_response(self.voices_payload, status=200)

    async def handle_stt(self, request: web.Request) -> web.StreamResponse:
        reader = await request.multipart()
        parts: dict[str, dict[str, Any]] = {}
        async for part in reader:
            data = await part.read()
            parts[part.name or ""] = {
                "filename": part.filename,
                "content_type": part.headers.get("Content-Type"),
                "data": data,
            }
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "headers": dict(request.headers),
                "multipart": parts,
            }
        )
        if self.stt_handler is not None:
            return await self.stt_handler(request, parts)

        token_part = parts.get("token", {})
        token_val = token_part.get("data", b"").decode("utf-8")
        if token_val != self.valid_token:
            return web.json_response(
                {
                    "code": 401,
                    "message": "Invalid token",
                },
                status=401,
            )
        return web.json_response(self.stt_response_payload, status=200)


@pytest_asyncio.fixture
async def fake_viettel_server():
    """Yield a running local FakeViettelServer."""
    holder: dict[str, FakeViettelServer] = {}

    async def _tts(request: web.Request) -> web.StreamResponse:
        return await holder["srv"].handle_tts(request)

    async def _voices(request: web.Request) -> web.StreamResponse:
        return await holder["srv"].handle_voices(request)

    async def _stt(request: web.Request) -> web.StreamResponse:
        return await holder["srv"].handle_stt(request)

    app = web.Application()
    app.router.add_post("/tts/speech_synthesis", _tts)
    app.router.add_get("/tts/voices", _voices)
    app.router.add_post("/asr/recognize", _stt)

    async with TestServer(app) as server:
        srv = FakeViettelServer(server=server)
        holder["srv"] = srv
        yield srv


@pytest_asyncio.fixture
async def client_session():
    """Yield an aiohttp.ClientSession closed after the test."""
    async with aiohttp.ClientSession() as session:
        yield session


class FakeConfigEntry:
    """Lightweight ConfigEntry double for unit/integration tests."""

    def __init__(
        self,
        *,
        entry_id: str = "entry-viettel-001",
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        title: str = "Viettel AI",
        unique_id: str | None = None,
        domain: str = "viettel_ai",
    ) -> None:
        self.entry_id = entry_id
        self.domain = domain
        self.title = title
        self.unique_id = unique_id
        self.data = dict(data or {})
        self.options = dict(options or {})
        self.update_listeners: list[Any] = []
        self.unload_callbacks: list[Any] = []

    def add_update_listener(self, listener: Any) -> Any:
        self.update_listeners.append(listener)

        def _remove() -> None:
            if listener in self.update_listeners:
                self.update_listeners.remove(listener)

        return _remove

    def async_on_unload(self, func: Any) -> None:
        self.unload_callbacks.append(func)


class FakeConfigEntriesManager:
    """Minimal config_entries manager supporting setup/unload/options tests."""

    def __init__(self, entries: list[FakeConfigEntry] | None = None) -> None:
        self._entries: dict[str, FakeConfigEntry] = {
            e.entry_id: e for e in (entries or [])
        }
        self.async_forward_entry_setups = AsyncMock(return_value=True)
        self.async_unload_platforms = AsyncMock(return_value=True)
        self.async_reload = AsyncMock(return_value=True)

    def add(self, entry: FakeConfigEntry) -> None:
        self._entries[entry.entry_id] = entry

    def async_get_entry(self, entry_id: str) -> FakeConfigEntry | None:
        return self._entries.get(entry_id)

    def async_entries(self, domain: str | None = None) -> list[FakeConfigEntry]:
        if domain is None:
            return list(self._entries.values())
        return [e for e in self._entries.values() if e.domain == domain]


class FakeHass:
    """Minimal HomeAssistant double for testing lifecycle and flows."""

    def __init__(self, entries: list[FakeConfigEntry] | None = None) -> None:
        self.data: dict[str, Any] = {}
        self.config_entries = FakeConfigEntriesManager(entries)
        self.states = MagicMock()
