"""Tests for Viettel AI source status sensor platform."""
from __future__ import annotations

import logging
from typing import Any
from unittest.mock import MagicMock

import aiohttp
from aiohttp import web
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import slugify
import pytest

from custom_components.viettel_ai import ViettelAIRuntimeData
from custom_components.viettel_ai.api import ModelHubClient, ViettelAIClient
from custom_components.viettel_ai.const import (
    DEFAULT_VOICES,
    DOMAIN,
    OP_STT,
    OP_TTS,
    SIGNAL_SOURCE_UPDATE_FMT,
    SOURCE_COOLDOWN_SECONDS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
)
from custom_components.viettel_ai.providers import (
    ModelHubSource,
    SourceRouter,
    TraiNghiemSource,
    TTSOptions,
)
from custom_components.viettel_ai.sensor import (
    ViettelAISourceSensor,
    async_setup_entry,
)
from tests.conftest import (
    VALID_MODEL_HUB_KEY,
    VALID_TEST_TOKEN,
    FakeConfigEntry,
    FakeHass,
    FakeViettelServer,
    make_mp3_frame,
)


class _FakeClock:
    def __init__(self, start: float = 2000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _assert_no_secrets(text: str, *secrets: str) -> None:
    for secret in secrets:
        assert secret not in text
        assert f"Bearer {secret}" not in text


async def _setup_sensor_entities(
    hass: FakeHass,
    entry: FakeConfigEntry,
    router: SourceRouter,
    signal: str,
) -> dict[str, ViettelAISourceSensor]:
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = ViettelAIRuntimeData(
        router=router,
        voices=list(DEFAULT_VOICES),
        signal_update=signal,
    )
    added: list[ViettelAISourceSensor] = []
    await async_setup_entry(hass, entry, added.extend)
    return {sensor.unique_id: sensor for sensor in added}


class TestViettelAISourceSensor:
    """Tests for sensor setup, metadata, live updates, and secret redaction."""

    async def test_setup_entry_creates_tts_and_stt_sensors(self) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-001")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(MagicMock()),
            model_hub=ModelHubSource(MagicMock()),
        )

        sensors = await _setup_sensor_entities(hass, entry, router, signal)

        assert len(sensors) == 2
        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]
        stt_sensor = sensors[f"{entry.entry_id}_nguon_stt"]

        assert isinstance(tts_sensor, ViettelAISourceSensor)
        assert isinstance(stt_sensor, ViettelAISourceSensor)

        assert tts_sensor.name == "Viettel AI Nguồn TTS"
        assert stt_sensor.name == "Viettel AI Nguồn STT"
        assert slugify(tts_sensor.name) == "viettel_ai_nguon_tts"
        assert slugify(stt_sensor.name) == "viettel_ai_nguon_stt"

        assert tts_sensor.should_poll is False
        assert stt_sensor.should_poll is False

        assert tts_sensor.native_value is None
        assert stt_sensor.native_value is None

        assert tts_sensor.extra_state_attributes == {
            "che_do": SOURCE_TRAI_NGHIEM_TRUOC,
            "loi_trai_nghiem": None,
            "loi_model_hub": None,
            "trai_nghiem_dang_nghi": False,
            "nguon_kha_dung": [SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB],
        }

    async def test_lifecycle_updates_via_dispatcher_and_recovers_after_cooldown(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-live")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        clock = _FakeClock()

        trial_state = {"mode": "ok"}

        async def _trial_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            if trial_state["mode"] == "403":
                return web.json_response(
                    {"code": 403, "vi_message": "Bị từ chối"},
                    status=403,
                )
            return web.Response(
                body=make_mp3_frame(b"trial"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts

        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(
                ViettelAIClient(
                    client_session, VALID_TEST_TOKEN, base_url=fake_viettel_server.base_url
                )
            ),
            model_hub=ModelHubSource(
                ModelHubClient(
                    client_session,
                    VALID_MODEL_HUB_KEY,
                    base_url=fake_viettel_server.model_hub_base_url,
                )
            ),
            clock=clock,
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
            on_state_change=lambda: async_dispatcher_send(hass, signal),
        )

        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]
        tts_sensor.hass = hass
        write_mock = MagicMock()
        tts_sensor.async_write_ha_state = write_mock  # type: ignore[method-assign]
        await tts_sensor.async_added_to_hass()

        # 1. Trải nghiệm succeeds
        await router.tts("chào lần 1", TTSOptions())
        assert write_mock.call_count >= 1
        assert tts_sensor.native_value == SOURCE_TRAI_NGHIEM
        assert tts_sensor.extra_state_attributes == {
            "che_do": SOURCE_TRAI_NGHIEM_TRUOC,
            "loi_trai_nghiem": None,
            "loi_model_hub": None,
            "trai_nghiem_dang_nghi": False,
            "nguon_kha_dung": [SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB],
        }

        # 2. Trải nghiệm returns 403 -> fallback Model Hub + cooldown
        calls_before_fallback = write_mock.call_count
        trial_state["mode"] = "403"
        await router.tts("chào lần 2", TTSOptions())
        assert write_mock.call_count > calls_before_fallback
        assert tts_sensor.native_value == SOURCE_MODEL_HUB
        attrs = tts_sensor.extra_state_attributes
        assert attrs["che_do"] == SOURCE_TRAI_NGHIEM_TRUOC
        assert attrs["loi_trai_nghiem"] is not None
        assert attrs["loi_model_hub"] is None
        assert attrs["trai_nghiem_dang_nghi"] is True
        assert attrs["nguon_kha_dung"] == [SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB]

        # 3. After 1 hour cooldown -> Trải nghiệm recovers
        calls_before_recover = write_mock.call_count
        trial_state["mode"] = "ok"
        clock.advance(SOURCE_COOLDOWN_SECONDS)
        await router.tts("chào lần 3", TTSOptions())
        assert write_mock.call_count > calls_before_recover
        assert tts_sensor.native_value == SOURCE_TRAI_NGHIEM
        assert tts_sensor.extra_state_attributes["trai_nghiem_dang_nghi"] is False

    async def test_sensor_attributes_and_logs_redact_both_secrets(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-secret")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)

        async def _trial_leak(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "code": 403,
                    "vi_message": (
                        f"Leaked trial={VALID_TEST_TOKEN} "
                        f"hub={VALID_MODEL_HUB_KEY} "
                        f"Bearer {VALID_MODEL_HUB_KEY}"
                    ),
                },
                status=403,
            )

        async def _mh_leak(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": (
                            f"Leaked hub={VALID_MODEL_HUB_KEY} "
                            f"trial={VALID_TEST_TOKEN} "
                            f"Bearer {VALID_TEST_TOKEN}"
                        ),
                        "type": "rate_limit_error",
                        "code": "rate_limit_exceeded",
                    }
                },
                status=429,
            )

        fake_viettel_server.tts_handler = _trial_leak
        fake_viettel_server.model_hub_tts_handler = _mh_leak

        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(
                ViettelAIClient(
                    client_session, VALID_TEST_TOKEN, base_url=fake_viettel_server.base_url
                )
            ),
            model_hub=ModelHubSource(
                ModelHubClient(
                    client_session,
                    VALID_MODEL_HUB_KEY,
                    base_url=fake_viettel_server.model_hub_base_url,
                )
            ),
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
            on_state_change=lambda: async_dispatcher_send(hass, signal),
        )

        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]
        tts_sensor.hass = hass
        tts_sensor.async_write_ha_state = MagicMock()  # type: ignore[method-assign]
        await tts_sensor.async_added_to_hass()

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(Exception):
                await router.tts("lộ khoá", TTSOptions())

        attrs = tts_sensor.extra_state_attributes
        assert attrs["loi_trai_nghiem"] is not None
        assert attrs["loi_model_hub"] is not None
        _assert_no_secrets(repr(attrs), VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)
        _assert_no_secrets(caplog.text, VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)
        assert "Bearer ***" in str(attrs["loi_trai_nghiem"])
        assert "Bearer ***" in str(attrs["loi_model_hub"])
