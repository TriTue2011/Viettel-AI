"""Shared pytest fixtures and Home Assistant test shims for viettel_ai."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import asyncio
import io
import os
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock
import wave

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.config_entries import UNDEFINED, UnknownEntry
from homeassistant.core import ServiceCall, SupportsResponse
from homeassistant.helpers import issue_registry as ir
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
VALID_MODEL_HUB_KEY = "TEST_SECRET_MODEL_HUB_KEY_67890"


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
    """In-memory fake Viettel AI API server (Trải nghiệm, Model Hub, ANPR)."""

    server: TestServer
    valid_token: str = VALID_TEST_TOKEN
    valid_model_hub_key: str = VALID_MODEL_HUB_KEY
    valid_tokens: set[str] | None = None
    valid_model_hub_keys: set[str] | None = None
    requests: list[dict[str, Any]] = field(default_factory=list)
    tts_handler: Any = None
    voices_handler: Any = None
    stt_handler: Any = None
    model_hub_tts_handler: Any = None
    model_hub_stt_handler: Any = None
    model_hub_ocr_handler: Any = None
    anpr_handler: Any = None
    tts_request_id: str = "req-test-001"
    stt_response_payload: dict[str, Any] = field(
        default_factory=lambda: {
            "code": 200,
            "message": "success",
            "response": {"result": "xin chào việt nam"},
        }
    )
    model_hub_stt_payload: dict[str, Any] = field(
        default_factory=lambda: {"text": "xin chào từ model hub"}
    )
    model_hub_ocr_payload: dict[str, Any] = field(
        default_factory=lambda: {
            "pages": [
                {"markdown": "# Trang 1\nBiển số: 30A-123.45"},
                {"markdown": "# Trang 2\nHạn đăng kiểm: 2027-06-01"},
            ]
        }
    )
    anpr_response_payload: dict[str, Any] = field(
        default_factory=lambda: {
            "number": "30A-123.45",
            "confident": 0.98,
            "description": "Biển trắng ô tô",
            "request_id": "anpr-req-001",
            "response_code": 200,
            "model": "plate-v1",
            "start_time": 100.0,
            "end_time": 100.2,
            "elapsed_time": 0.2,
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

    @property
    def model_hub_base_url(self) -> str:
        return f"{self.base_url}/model-as-a-service/v1"

    def _is_valid_token(self, token: str | None) -> bool:
        if self.valid_tokens is not None:
            return token in self.valid_tokens
        return token == self.valid_token

    def _is_valid_bearer(self, request: web.Request) -> bool:
        auth = request.headers.get("Authorization", "")
        if self.valid_model_hub_keys is not None:
            return any(auth == f"Bearer {k}" for k in self.valid_model_hub_keys)
        return auth == f"Bearer {self.valid_model_hub_key}"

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

        if not self._is_valid_token(body.get("token")):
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
        if not self._is_valid_token(token_val):
            return web.json_response(
                {
                    "code": 401,
                    "message": "Invalid token",
                },
                status=401,
            )
        return web.json_response(self.stt_response_payload, status=200)

    async def handle_model_hub_tts(self, request: web.Request) -> web.StreamResponse:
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
        if self.model_hub_tts_handler is not None:
            return await self.model_hub_tts_handler(request, body)

        if not self._is_valid_bearer(request):
            return web.json_response(
                {
                    "error": {
                        "message": "Invalid API key",
                        "type": "authentication_error",
                        "code": "invalid_api_key",
                    }
                },
                status=401,
            )

        if body.get("response_format") == "wav":
            pcm = (body.get("input", "a").encode("utf-8")[:16].ljust(16, b"\x00")) * 2
            audio = make_wav_bytes(pcm_data=pcm)
            content_type = "audio/wav"
        else:
            audio = make_mp3_frame(body.get("input", "a").encode("utf-8")[:16])
            content_type = "audio/mpeg"

        return web.Response(
            body=audio,
            status=200,
            headers={"Content-Type": content_type},
        )

    async def handle_model_hub_stt(self, request: web.Request) -> web.StreamResponse:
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
        if self.model_hub_stt_handler is not None:
            return await self.model_hub_stt_handler(request, parts)

        if not self._is_valid_bearer(request):
            return web.json_response(
                {
                    "error": {
                        "message": "Invalid API key",
                        "type": "authentication_error",
                        "code": "invalid_api_key",
                    }
                },
                status=401,
            )
        return web.json_response(self.model_hub_stt_payload, status=200)

    async def handle_model_hub_ocr(self, request: web.Request) -> web.StreamResponse:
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
        if self.model_hub_ocr_handler is not None:
            return await self.model_hub_ocr_handler(request, body)

        if not self._is_valid_bearer(request):
            return web.json_response(
                {
                    "error": {
                        "message": "Invalid API key",
                        "type": "authentication_error",
                        "code": "invalid_api_key",
                    }
                },
                status=401,
            )
        return web.json_response(self.model_hub_ocr_payload, status=200)

    async def handle_anpr(self, request: web.Request) -> web.StreamResponse:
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
        if self.anpr_handler is not None:
            return await self.anpr_handler(request, parts)

        token_part = parts.get("token", {})
        token_val = token_part.get("data", b"").decode("utf-8")
        if not self._is_valid_token(token_val):
            return web.json_response(
                {
                    "code": 401,
                    "vi_message": "Token không hợp lệ",
                    "en_message": "Invalid token",
                },
                status=401,
            )
        return web.json_response(self.anpr_response_payload, status=200)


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

    async def _mh_tts(request: web.Request) -> web.StreamResponse:
        return await holder["srv"].handle_model_hub_tts(request)

    async def _mh_stt(request: web.Request) -> web.StreamResponse:
        return await holder["srv"].handle_model_hub_stt(request)

    async def _mh_ocr(request: web.Request) -> web.StreamResponse:
        return await holder["srv"].handle_model_hub_ocr(request)

    async def _anpr(request: web.Request) -> web.StreamResponse:
        return await holder["srv"].handle_anpr(request)

    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_post("/tts/speech_synthesis", _tts)
    app.router.add_get("/tts/voices", _voices)
    app.router.add_post("/asr/recognize", _stt)
    app.router.add_post("/model-as-a-service/v1/audio/speech", _mh_tts)
    app.router.add_post("/model-as-a-service/v1/audio/transcriptions", _mh_stt)
    app.router.add_post("/model-as-a-service/v1/ocr", _mh_ocr)
    app.router.add_post("/plate/detect_plate", _anpr)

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
        version: int = 2,
    ) -> None:
        self.entry_id = entry_id
        self.domain = domain
        self.title = title
        self.unique_id = unique_id
        self.version = version
        self.data = dict(data or {})
        self.options = dict(options or {})
        self.runtime_data: Any = None
        self.async_start_reauth = MagicMock()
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
    """Minimal config_entries manager supporting setup/unload/options/flow tests."""

    def __init__(
        self,
        entries: list[FakeConfigEntry] | None = None,
        *,
        hass: FakeHass | None = None,
    ) -> None:
        self._hass = hass
        self._entries: dict[str, FakeConfigEntry] = {
            e.entry_id: e for e in (entries or [])
        }
        self.reload_calls: list[str] = []
        self.update_entry_changes: list[str] = []
        self.async_forward_entry_setups = AsyncMock(return_value=True)
        self.async_unload_platforms = AsyncMock(return_value=True)
        self.async_reload = AsyncMock(side_effect=self._record_reload)
        self.async_schedule_reload = MagicMock(side_effect=self._record_schedule_reload)

    async def _record_reload(self, entry_id: str) -> bool:
        self.reload_calls.append(entry_id)
        return True

    def _record_schedule_reload(self, entry_id: str) -> None:
        self.reload_calls.append(entry_id)

    def reload_count(self, entry_id: str | None = None) -> int:
        if entry_id is None:
            return len(self.reload_calls)
        return sum(1 for item in self.reload_calls if item == entry_id)

    def add(self, entry: FakeConfigEntry) -> None:
        self._entries[entry.entry_id] = entry

    async def async_add(self, entry: FakeConfigEntry) -> None:
        self._entries[entry.entry_id] = entry

    async def async_remove(self, entry_id: str) -> dict[str, bool]:
        self._entries.pop(entry_id, None)
        return {"require_restart": False}

    def async_get_entry(self, entry_id: str) -> FakeConfigEntry | None:
        return self._entries.get(entry_id)

    def async_get_known_entry(self, entry_id: str) -> FakeConfigEntry:
        entry = self._entries.get(entry_id)
        if entry is None:
            raise UnknownEntry(entry_id)
        return entry

    def async_entries(self, domain: str | None = None) -> list[FakeConfigEntry]:
        if domain is None:
            return list(self._entries.values())
        return [e for e in self._entries.values() if e.domain == domain]

    def async_update_entry(
        self,
        entry: FakeConfigEntry,
        *,
        unique_id: str | None | object = ...,
        title: str | object = ...,
        data: dict[str, Any] | object = ...,
        options: dict[str, Any] | object = ...,
        version: int | object = ...,
        minor_version: int | object = ...,
    ) -> bool:
        changed = False
        if (
            unique_id is not ...
            and unique_id is not UNDEFINED
            and entry.unique_id != unique_id
        ):
            entry.unique_id = unique_id  # type: ignore[assignment]
            changed = True
        if title is not ... and title is not UNDEFINED and entry.title != title:
            entry.title = title  # type: ignore[assignment]
            changed = True
        if data is not ... and data is not UNDEFINED:
            new_data = dict(data)  # type: ignore[arg-type]
            if entry.data != new_data:
                entry.data = new_data
                changed = True
        if options is not ... and options is not UNDEFINED:
            new_options = dict(options)  # type: ignore[arg-type]
            if entry.options != new_options:
                entry.options = new_options
                changed = True
        if version is not ... and version is not UNDEFINED and entry.version != version:
            entry.version = version  # type: ignore[assignment]
            changed = True
        if (
            minor_version is not ...
            and minor_version is not UNDEFINED
            and getattr(entry, "minor_version", None) != minor_version
        ):
            entry.minor_version = minor_version  # type: ignore[attr-defined]
            changed = True
        if not changed:
            return False
        self.update_entry_changes.append(entry.entry_id)
        if self._hass is not None and entry.update_listeners:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                for listener in list(entry.update_listeners):
                    self._hass.async_create_task(
                        listener(self._hass, entry),
                        name=f"config entry update listener {entry.entry_id}",
                    )
        return True


class FakeServiceRegistry:
    """Minimal Home Assistant service registry double."""

    def __init__(self) -> None:
        self._services: dict[tuple[str, str], dict[str, Any]] = {}

    def async_register(
        self,
        domain: str,
        service: str,
        service_func: Callable[..., Any],
        schema: Any = None,
        supports_response: SupportsResponse = SupportsResponse.NONE,
    ) -> None:
        self._services[(domain, service)] = {
            "func": service_func,
            "schema": schema,
            "supports_response": supports_response,
        }

    def async_remove(self, domain: str, service: str) -> None:
        self._services.pop((domain, service), None)

    def has_service(self, domain: str, service: str) -> bool:
        return (domain, service) in self._services

    def get_registration(self, domain: str, service: str) -> dict[str, Any] | None:
        return self._services.get((domain, service))

    async def async_call(
        self,
        domain: str,
        service: str,
        service_data: dict[str, Any] | None = None,
        *,
        blocking: bool = False,
        return_response: bool = False,
    ) -> Any:
        entry = self._services.get((domain, service))
        if entry is None:
            raise KeyError(f"Service {domain}.{service} not registered")
        schema = entry["schema"]
        data = dict(service_data or {})
        if schema is not None:
            data = schema(data)
        supports = entry["supports_response"]
        if return_response and supports == SupportsResponse.NONE:
            raise ValueError(f"Service {domain}.{service} does not support responses")
        call = ServiceCall(
            domain,
            service,
            data,
            return_response=return_response,
        )
        return await entry["func"](call)


class FakeEventBus:
    """Minimal event bus double capturing fired events."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def async_fire(self, event_type: str, event_data: dict[str, Any] | None = None) -> None:
        self.events.append((event_type, dict(event_data or {})))


class FakeConfig:
    """Minimal hass.config double supporting is_allowed_path."""

    def __init__(self, allowed_paths: list[str] | None = None) -> None:
        self.allowed_paths: list[str] = [
            os.path.realpath(p) for p in (allowed_paths or [])
        ]

    def is_allowed_path(self, path: str) -> bool:
        if not self.allowed_paths:
            return False
        real_target = os.path.realpath(path)
        for allowed in self.allowed_paths:
            try:
                if os.path.commonpath([allowed, real_target]) == allowed:
                    return True
            except ValueError:
                continue
        return False


class FakeIssueRegistry:
    """Minimal Home Assistant IssueRegistry double for Repairs tests."""

    def __init__(self) -> None:
        self.issues: dict[tuple[str, str], dict[str, Any]] = {}

    def async_get_or_create(
        self,
        domain: str,
        issue_id: str,
        *,
        breaks_in_ha_version: str | None = None,
        data: dict[str, str | int | float | None] | None = None,
        is_fixable: bool = False,
        is_persistent: bool = False,
        issue_domain: str | None = None,
        learn_more_url: str | None = None,
        severity: Any = None,
        translation_key: str = "",
        translation_placeholders: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "domain": domain,
            "issue_id": issue_id,
            "breaks_in_ha_version": breaks_in_ha_version,
            "data": data,
            "is_fixable": is_fixable,
            "is_persistent": is_persistent,
            "issue_domain": issue_domain,
            "learn_more_url": learn_more_url,
            "severity": severity,
            "translation_key": translation_key,
            "translation_placeholders": dict(translation_placeholders or {}),
        }
        self.issues[(domain, issue_id)] = entry
        return entry

    def async_delete(self, domain: str, issue_id: str) -> None:
        self.issues.pop((domain, issue_id), None)

    def async_get_issue(self, domain: str, issue_id: str) -> dict[str, Any] | None:
        return self.issues.get((domain, issue_id))


class FakeHass:
    """Minimal HomeAssistant double for testing lifecycle, services, sensors, and flows."""

    def __init__(
        self,
        entries: list[FakeConfigEntry] | None = None,
        *,
        allowed_paths: list[str] | None = None,
    ) -> None:
        self.issue_registry = FakeIssueRegistry()
        self.data: dict[str, Any] = {ir.DATA_REGISTRY: self.issue_registry}
        self.config_entries = FakeConfigEntriesManager(entries, hass=self)
        self.states = MagicMock()
        self.services = FakeServiceRegistry()
        self.bus = FakeEventBus()
        self.config = FakeConfig(allowed_paths)

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.get_event_loop()

    def async_create_task(
        self,
        target: Any,
        name: str | None = None,
    ) -> asyncio.Task[Any]:
        return asyncio.create_task(target, name=name)

    async def async_add_executor_job(self, target: Callable[..., Any], *args: Any) -> Any:
        return target(*args)

    def async_run_hass_job(self, hassjob: Any, *args: Any) -> Any:
        target = getattr(hassjob, "target", hassjob)
        return target(*args)
