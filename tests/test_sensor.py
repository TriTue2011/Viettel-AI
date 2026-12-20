"""Tests for Viettel AI source status sensor platform."""
from __future__ import annotations

import logging
from typing import Any
from unittest.mock import MagicMock, patch

import aiohttp
from aiohttp import web
from homeassistant.components.sensor import SensorStateClass
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity import EntityCategory
import pytest

from custom_components.viettel_ai import ViettelAIRuntimeData
from custom_components.viettel_ai.api import (
    ModelHubClient,
    ViettelAIClient,
    ViettelAIError,
)
from custom_components.viettel_ai.const import (
    DEFAULT_VOICES,
    DOMAIN,
    OP_TTS,
    RATE_LIMIT_COOLDOWN_SECONDS,
    SIGNAL_SOURCE_UPDATE_FMT,
    SOURCE_COOLDOWN_SECONDS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
)
from custom_components.viettel_ai.providers import (
    KeyedSource,
    ModelHubSource,
    SourceRouter,
    TraiNghiemSource,
    TTSOptions,
)
from custom_components.viettel_ai.sensor import (
    ViettelAILastErrorSensor,
    ViettelAIRestingKeysSensor,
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

FAKE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00\x48\xff\xd9"
TOKEN_ACC_CHINH = "TRIAL_SECRET_ACC_CHINH_11111"
TOKEN_ACC_VO = "TRIAL_SECRET_ACC_VO_22222"
KEY_HUB_1 = "MODEL_HUB_SECRET_HUB_1_33333"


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
) -> dict[str, Any]:
    entry.runtime_data = ViettelAIRuntimeData(
        router=router,
        voices=list(DEFAULT_VOICES),
        signal_update=signal,
    )
    added: list[Any] = []
    await async_setup_entry(hass, entry, added.extend)
    return {sensor.unique_id: sensor for sensor in added}


def _make_multi_key_router(
    client_session: aiohttp.ClientSession,
    fake_viettel_server: FakeViettelServer,
    hass: FakeHass,
    signal: str,
    clock: _FakeClock | None = None,
) -> SourceRouter:
    trial_sources = [
        KeyedSource(
            key_id="tn_1",
            group=SOURCE_TRAI_NGHIEM,
            label="Acc chính",
            source=TraiNghiemSource(
                ViettelAIClient(
                    client_session,
                    TOKEN_ACC_CHINH,
                    base_url=fake_viettel_server.base_url,
                )
            ),
        ),
        KeyedSource(
            key_id="tn_2",
            group=SOURCE_TRAI_NGHIEM,
            label="Acc vợ",
            source=TraiNghiemSource(
                ViettelAIClient(
                    client_session,
                    TOKEN_ACC_VO,
                    base_url=fake_viettel_server.base_url,
                )
            ),
        ),
    ]
    mh_sources = [
        KeyedSource(
            key_id="mh_1",
            group=SOURCE_MODEL_HUB,
            label="Hub 1",
            source=ModelHubSource(
                ModelHubClient(
                    client_session,
                    KEY_HUB_1,
                    base_url=fake_viettel_server.model_hub_base_url,
                )
            ),
        ),
    ]
    kwargs: dict[str, Any] = {
        "mode": SOURCE_TRAI_NGHIEM_TRUOC,
        "trai_nghiem_sources": trial_sources,
        "model_hub_sources": mh_sources,
        "secrets": (TOKEN_ACC_CHINH, TOKEN_ACC_VO, KEY_HUB_1),
        "on_state_change": lambda: async_dispatcher_send(hass, signal),
    }
    if clock is not None:
        kwargs["clock"] = clock
    return SourceRouter(**kwargs)


class TestViettelAISourceSensor:
    """Tests for sensor setup, metadata, live updates, multi-key state, and redaction."""

    async def test_setup_entry_creates_all_six_diagnostic_sensors(self) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-001")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(MagicMock()),
            model_hub=ModelHubSource(MagicMock()),
        )

        sensors = await _setup_sensor_entities(hass, entry, router, signal)

        expected_keys = (
            "nguon_tts",
            "nguon_stt",
            "nguon_bien_so",
            "nguon_ocr",
            "so_khoa_dang_nghi",
            "loi_gan_nhat",
        )
        assert len(sensors) == 6
        assert DOMAIN not in hass.data

        for suffix in expected_keys:
            uid = f"{entry.entry_id}_{suffix}"
            assert uid in sensors
            sensor = sensors[uid]
            assert sensor.unique_id == uid
            assert sensor.has_entity_name is True
            assert sensor.translation_key == suffix
            assert sensor.entity_category == EntityCategory.DIAGNOSTIC
            assert sensor.should_poll is False
            assert sensor.device_info["identifiers"] == {(DOMAIN, entry.entry_id)}
            assert sensor.device_info["entry_type"] == DeviceEntryType.SERVICE

        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]
        stt_sensor = sensors[f"{entry.entry_id}_nguon_stt"]
        anpr_sensor = sensors[f"{entry.entry_id}_nguon_bien_so"]
        ocr_sensor = sensors[f"{entry.entry_id}_nguon_ocr"]
        resting_sensor = sensors[f"{entry.entry_id}_so_khoa_dang_nghi"]
        last_error_sensor = sensors[f"{entry.entry_id}_loi_gan_nhat"]

        for sensor in (tts_sensor, stt_sensor, anpr_sensor, ocr_sensor):
            assert isinstance(sensor, ViettelAISourceSensor)
            assert sensor.native_value is None

        assert isinstance(resting_sensor, ViettelAIRestingKeysSensor)
        assert resting_sensor.state_class == SensorStateClass.MEASUREMENT
        assert resting_sensor.native_value == 0
        assert resting_sensor.extra_state_attributes == {
            "khoa_dang_nghi": [],
            "theo_tac_vu": {"tts": 0, "stt": 0, "anpr": 0, "ocr": 0},
            "tong_khoa_bat": 2,
        }

        assert isinstance(last_error_sensor, ViettelAILastErrorSensor)
        assert last_error_sensor.native_value is None
        assert last_error_sensor.extra_state_attributes == {
            "loi_theo_khoa": {
                "Trải nghiệm #1": None,
                "Model Hub #1": None,
            },
            "ket_qua_kiem_tra": {},
        }

        expected_initial_attrs = {
            "che_do": SOURCE_TRAI_NGHIEM_TRUOC,
            "khoa_gan_nhat": None,
            "so_khoa_dang_nghi": 0,
            "khoa_dang_nghi": [],
            "loi_theo_khoa": {
                "Trải nghiệm #1": None,
                "Model Hub #1": None,
            },
            "loi_trai_nghiem": None,
            "loi_model_hub": None,
            "trai_nghiem_dang_nghi": False,
            "nguon_kha_dung": [SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB],
        }
        assert tts_sensor.extra_state_attributes == expected_initial_attrs
        assert stt_sensor.extra_state_attributes == expected_initial_attrs
        assert anpr_sensor.extra_state_attributes == expected_initial_attrs
        assert ocr_sensor.extra_state_attributes == expected_initial_attrs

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
            "khoa_gan_nhat": "Trải nghiệm #1",
            "so_khoa_dang_nghi": 0,
            "khoa_dang_nghi": [],
            "loi_theo_khoa": {
                "Trải nghiệm #1": None,
                "Model Hub #1": None,
            },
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
        assert attrs["khoa_gan_nhat"] == "Model Hub #1"
        assert attrs["so_khoa_dang_nghi"] == 1
        assert attrs["khoa_dang_nghi"] == ["Trải nghiệm #1"]
        assert attrs["loi_theo_khoa"]["Trải nghiệm #1"] is not None
        assert attrs["loi_theo_khoa"]["Model Hub #1"] is None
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
        recover_attrs = tts_sensor.extra_state_attributes
        assert recover_attrs["khoa_gan_nhat"] == "Trải nghiệm #1"
        assert recover_attrs["so_khoa_dang_nghi"] == 0
        assert recover_attrs["khoa_dang_nghi"] == []
        assert recover_attrs["trai_nghiem_dang_nghi"] is False

    async def test_multi_key_failover_attributes_and_60s_recovery(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-multi")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        clock = _FakeClock()

        key_status: dict[str, int] = {
            TOKEN_ACC_CHINH: 200,
            TOKEN_ACC_VO: 200,
        }

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            token = body.get("token", "")
            status = key_status.get(token, 401)
            if status == 401:
                return web.json_response(
                    {"code": 401, "vi_message": "Token không hợp lệ"},
                    status=401,
                )
            if status == 429:
                return web.json_response(
                    {"code": 429, "vi_message": "Quá giới hạn tốc độ"},
                    status=429,
                )
            return web.Response(
                body=make_mp3_frame(b"trial-ok"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        fake_viettel_server.valid_model_hub_keys = {KEY_HUB_1}

        router = _make_multi_key_router(
            client_session, fake_viettel_server, hass, signal, clock=clock
        )
        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]
        tts_sensor.hass = hass
        write_mock = MagicMock()
        tts_sensor.async_write_ha_state = write_mock  # type: ignore[method-assign]
        await tts_sensor.async_added_to_hass()

        # Lượt 1: thành công trên "Acc chính"
        await router.tts("lượt 1", TTSOptions())
        assert tts_sensor.native_value == SOURCE_TRAI_NGHIEM
        attrs1 = tts_sensor.extra_state_attributes
        assert attrs1["che_do"] == SOURCE_TRAI_NGHIEM_TRUOC
        assert attrs1["khoa_gan_nhat"] == "Acc chính"
        assert attrs1["so_khoa_dang_nghi"] == 0
        assert attrs1["khoa_dang_nghi"] == []
        assert attrs1["loi_theo_khoa"] == {
            "Acc chính": None,
            "Acc vợ": None,
            "Hub 1": None,
        }
        assert attrs1["loi_trai_nghiem"] is None
        assert attrs1["loi_model_hub"] is None
        assert attrs1["trai_nghiem_dang_nghi"] is False
        assert attrs1["nguon_kha_dung"] == [SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB]

        # Lượt 2: "Acc chính" bị 401 -> tự chuyển sang "Acc vợ" trong cùng lượt
        key_status[TOKEN_ACC_CHINH] = 401
        await router.tts("lượt 2", TTSOptions())
        assert tts_sensor.native_value == SOURCE_TRAI_NGHIEM
        attrs2 = tts_sensor.extra_state_attributes
        assert attrs2["khoa_gan_nhat"] == "Acc vợ"
        assert attrs2["so_khoa_dang_nghi"] == 1
        assert attrs2["khoa_dang_nghi"] == ["Acc chính"]
        assert attrs2["loi_theo_khoa"]["Acc chính"] is not None
        assert attrs2["loi_theo_khoa"]["Acc vợ"] is None
        assert attrs2["loi_theo_khoa"]["Hub 1"] is None
        assert attrs2["loi_trai_nghiem"] is not None
        assert attrs2["loi_model_hub"] is None
        assert attrs2["trai_nghiem_dang_nghi"] is False

        # Lượt 3: "Acc vợ" bị 429 -> tự chuyển sang "Hub 1"
        key_status[TOKEN_ACC_VO] = 429
        await router.tts("lượt 3", TTSOptions())
        assert tts_sensor.native_value == SOURCE_MODEL_HUB
        attrs3 = tts_sensor.extra_state_attributes
        assert attrs3["khoa_gan_nhat"] == "Hub 1"
        assert attrs3["so_khoa_dang_nghi"] == 2
        assert attrs3["khoa_dang_nghi"] == ["Acc chính", "Acc vợ"]
        assert attrs3["loi_theo_khoa"]["Acc chính"] is not None
        assert attrs3["loi_theo_khoa"]["Acc vợ"] is not None
        assert attrs3["loi_theo_khoa"]["Hub 1"] is None
        assert attrs3["trai_nghiem_dang_nghi"] is True

        # Hết thời gian nghỉ 60 s cho "Acc vợ" -> hồi phục về "Acc vợ"
        key_status[TOKEN_ACC_VO] = 200
        clock.advance(RATE_LIMIT_COOLDOWN_SECONDS)
        await router.tts("lượt 4", TTSOptions())
        assert tts_sensor.native_value == SOURCE_TRAI_NGHIEM
        attrs4 = tts_sensor.extra_state_attributes
        assert attrs4["khoa_gan_nhat"] == "Acc vợ"
        assert attrs4["so_khoa_dang_nghi"] == 1
        assert attrs4["khoa_dang_nghi"] == ["Acc chính"]
        assert attrs4["trai_nghiem_dang_nghi"] is False

    async def test_anpr_sensor_updates_on_detect_plate(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-anpr")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        clock = _FakeClock()

        anpr_status = {
            TOKEN_ACC_CHINH: 200,
            TOKEN_ACC_VO: 200,
        }

        async def _anpr_handler(
            _req: web.Request, parts: dict[str, dict[str, Any]]
        ) -> web.Response:
            token = parts.get("token", {}).get("data", b"").decode("utf-8")
            status = anpr_status.get(token, 401)
            if status == 429:
                return web.json_response(
                    {"code": 429, "vi_message": "Quá giới hạn ANPR"},
                    status=429,
                )
            if status != 200:
                return web.json_response(
                    {"code": status, "vi_message": "Token ANPR lỗi"},
                    status=status,
                )
            return web.json_response(fake_viettel_server.anpr_response_payload, status=200)

        fake_viettel_server.anpr_handler = _anpr_handler
        router = _make_multi_key_router(
            client_session, fake_viettel_server, hass, signal, clock=clock
        )
        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        anpr_sensor = sensors[f"{entry.entry_id}_nguon_bien_so"]
        anpr_sensor.hass = hass
        write_mock = MagicMock()
        anpr_sensor.async_write_ha_state = write_mock  # type: ignore[method-assign]
        await anpr_sensor.async_added_to_hass()

        assert anpr_sensor.native_value is None

        # Lượt 1: thành công trên "Acc chính"
        result = await router.detect_plate(FAKE_JPEG_BYTES)
        assert result.bien_so == "30A-123.45"
        assert write_mock.call_count >= 1
        assert anpr_sensor.native_value == SOURCE_TRAI_NGHIEM
        attrs1 = anpr_sensor.extra_state_attributes
        assert attrs1["khoa_gan_nhat"] == "Acc chính"
        assert attrs1["so_khoa_dang_nghi"] == 0
        assert attrs1["khoa_dang_nghi"] == []
        assert attrs1["trai_nghiem_dang_nghi"] is False

        # Lượt 2: "Acc chính" bị 429 -> chuyển sang "Acc vợ"
        calls_before = write_mock.call_count
        anpr_status[TOKEN_ACC_CHINH] = 429
        result2 = await router.detect_plate(FAKE_JPEG_BYTES)
        assert result2.bien_so == "30A-123.45"
        assert write_mock.call_count > calls_before
        assert anpr_sensor.native_value == SOURCE_TRAI_NGHIEM
        attrs2 = anpr_sensor.extra_state_attributes
        assert attrs2["khoa_gan_nhat"] == "Acc vợ"
        assert attrs2["so_khoa_dang_nghi"] == 1
        assert attrs2["khoa_dang_nghi"] == ["Acc chính"]
        assert attrs2["loi_theo_khoa"]["Acc chính"] is not None
        assert attrs2["trai_nghiem_dang_nghi"] is False

    async def test_sensor_attributes_errors_and_logs_redact_all_three_secrets(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-secret")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)

        leaked_fragment = (
            f"t1={TOKEN_ACC_CHINH} Bearer {TOKEN_ACC_CHINH} "
            f"t2={TOKEN_ACC_VO} Bearer {TOKEN_ACC_VO} "
            f"mh={KEY_HUB_1} Bearer {KEY_HUB_1}"
        )

        async def _trial_leak(_req: web.Request, body: dict[str, Any]) -> web.Response:
            token = body.get("token", "")
            status = 403 if token == TOKEN_ACC_CHINH else 429
            return web.json_response(
                {"code": status, "vi_message": f"Leaked {leaked_fragment}"},
                status=status,
            )

        async def _mh_leak(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": f"Leaked {leaked_fragment}",
                        "type": "rate_limit_error",
                        "code": "rate_limit_exceeded",
                    }
                },
                status=429,
            )

        fake_viettel_server.tts_handler = _trial_leak
        fake_viettel_server.model_hub_tts_handler = _mh_leak

        router = _make_multi_key_router(
            client_session, fake_viettel_server, hass, signal
        )
        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]
        tts_sensor.hass = hass
        tts_sensor.async_write_ha_state = MagicMock()  # type: ignore[method-assign]
        await tts_sensor.async_added_to_hass()

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIError) as exc_info:
                await router.tts("lộ khoá", TTSOptions())

        err_text = str(exc_info.value)
        attrs = tts_sensor.extra_state_attributes
        all_secrets = (TOKEN_ACC_CHINH, TOKEN_ACC_VO, KEY_HUB_1)

        assert "Mọi khoá đều lỗi" in err_text
        assert attrs["loi_theo_khoa"]["Acc chính"] is not None
        assert attrs["loi_theo_khoa"]["Acc vợ"] is not None
        assert attrs["loi_theo_khoa"]["Hub 1"] is not None
        assert attrs["loi_trai_nghiem"] is not None
        assert attrs["loi_model_hub"] is not None

        _assert_no_secrets(str(tts_sensor.native_value), *all_secrets)
        _assert_no_secrets(repr(attrs), *all_secrets)
        _assert_no_secrets(err_text, *all_secrets)
        _assert_no_secrets(caplog.text, *all_secrets)

        assert "Bearer ***" in str(attrs["loi_theo_khoa"]["Acc chính"])
        assert "Bearer ***" in str(attrs["loi_theo_khoa"]["Acc vợ"])
        assert "Bearer ***" in str(attrs["loi_theo_khoa"]["Hub 1"])
        assert "Bearer ***" in err_text

    async def test_ocr_sensor_updates_on_ocr_image(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-ocr")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        fake_viettel_server.valid_model_hub_keys = {KEY_HUB_1}

        router = _make_multi_key_router(
            client_session, fake_viettel_server, hass, signal
        )
        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        ocr_sensor = sensors[f"{entry.entry_id}_nguon_ocr"]
        ocr_sensor.hass = hass
        write_mock = MagicMock()
        ocr_sensor.async_write_ha_state = write_mock  # type: ignore[method-assign]
        await ocr_sensor.async_added_to_hass()

        assert ocr_sensor.native_value is None
        result = await router.ocr_image(FAKE_JPEG_BYTES, doc_model="car_inspection")
        assert result.trang == [
            "# Trang 1\nBiển số: 30A-123.45",
            "# Trang 2\nHạn đăng kiểm: 2027-06-01",
        ]
        assert write_mock.call_count >= 1
        assert ocr_sensor.native_value == SOURCE_MODEL_HUB
        assert ocr_sensor.extra_state_attributes["khoa_gan_nhat"] == "Hub 1"
        assert ocr_sensor.extra_state_attributes["so_khoa_dang_nghi"] == 0

    async def test_resting_keys_and_last_error_sensors(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-diag")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        clock = _FakeClock()

        long_secret_msg = f"Lỗi rất dài token={TOKEN_ACC_CHINH} " + ("x" * 350)

        async def _trial_handler(_req: web.Request, body: dict[str, Any]) -> web.Response:
            token = body.get("token", "")
            if token == TOKEN_ACC_CHINH:
                return web.json_response(
                    {"code": 401, "vi_message": long_secret_msg},
                    status=401,
                )
            return web.Response(
                body=make_mp3_frame(b"backup-ok"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_handler
        router = _make_multi_key_router(
            client_session, fake_viettel_server, hass, signal, clock=clock
        )
        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        resting_sensor = sensors[f"{entry.entry_id}_so_khoa_dang_nghi"]
        last_error_sensor = sensors[f"{entry.entry_id}_loi_gan_nhat"]

        for sensor in (resting_sensor, last_error_sensor):
            sensor.hass = hass
            sensor.async_write_ha_state = MagicMock()  # type: ignore[method-assign]
            await sensor.async_added_to_hass()

        assert resting_sensor.state_class == SensorStateClass.MEASUREMENT
        assert resting_sensor.native_value == 0
        assert last_error_sensor.native_value is None

        # Acc chính hits 401 (resting across ops), failover succeeds on Acc vợ
        await router.tts("thử nghiệm", TTSOptions())

        assert resting_sensor.native_value == 1
        assert resting_sensor.extra_state_attributes == {
            "khoa_dang_nghi": ["Acc chính"],
            "theo_tac_vu": {"tts": 1, "stt": 1, "anpr": 1, "ocr": 0},
            "tong_khoa_bat": 3,
        }

        err_val = last_error_sensor.native_value
        assert isinstance(err_val, str)
        assert len(err_val) == 255
        assert err_val.endswith("…")
        _assert_no_secrets(err_val, TOKEN_ACC_CHINH, TOKEN_ACC_VO, KEY_HUB_1)
        err_attrs = last_error_sensor.extra_state_attributes
        assert err_attrs["loi_theo_khoa"]["Acc chính"] is not None
        assert err_attrs["loi_theo_khoa"]["Acc vợ"] is None
        assert err_attrs["loi_theo_khoa"]["Hub 1"] is None
        assert err_attrs["ket_qua_kiem_tra"] == {}
        _assert_no_secrets(repr(err_attrs), TOKEN_ACC_CHINH, TOKEN_ACC_VO, KEY_HUB_1)

        # After cooldown expires, resting count returns to 0
        clock.advance(SOURCE_COOLDOWN_SECONDS)
        assert resting_sensor.native_value == 0
        assert resting_sensor.extra_state_attributes["khoa_dang_nghi"] == []

    async def test_resting_and_source_sensors_auto_refresh_when_cooldown_expires(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-timer")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        clock = _FakeClock()

        retry_after_by_token = {
            TOKEN_ACC_CHINH: "10",
            TOKEN_ACC_VO: "25",
        }

        async def _trial_handler(_req: web.Request, body: dict[str, Any]) -> web.Response:
            token = body.get("token", "")
            retry_after = retry_after_by_token[token]
            return web.json_response(
                {"code": 429, "vi_message": "Quá giới hạn tốc độ"},
                status=429,
                headers={"Retry-After": retry_after},
            )

        fake_viettel_server.tts_handler = _trial_handler
        fake_viettel_server.valid_model_hub_keys = {KEY_HUB_1}

        router = _make_multi_key_router(
            client_session, fake_viettel_server, hass, signal, clock=clock
        )
        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        resting_sensor = sensors[f"{entry.entry_id}_so_khoa_dang_nghi"]
        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]
        assert isinstance(resting_sensor, ViettelAIRestingKeysSensor)
        assert isinstance(tts_sensor, ViettelAISourceSensor)
        assert tts_sensor._operation == OP_TTS

        resting_write = MagicMock()
        tts_write = MagicMock()
        resting_sensor.hass = hass
        tts_sensor.hass = hass
        resting_sensor.async_write_ha_state = resting_write  # type: ignore[method-assign]
        tts_sensor.async_write_ha_state = tts_write  # type: ignore[method-assign]

        scheduled: list[dict[str, Any]] = []

        def _fake_call_later(_hass: Any, delay: float, action: Any) -> MagicMock:
            cancel = MagicMock()
            scheduled.append(
                {
                    "owner": getattr(action, "__self__", None),
                    "delay": float(delay),
                    "action": action,
                    "cancel": cancel,
                }
            )
            return cancel

        def _timers_for(sensor: Any) -> list[dict[str, Any]]:
            return [item for item in scheduled if item["owner"] is sensor]

        with patch(
            "custom_components.viettel_ai.sensor.async_call_later",
            side_effect=_fake_call_later,
        ):
            await resting_sensor.async_added_to_hass()
            await tts_sensor.async_added_to_hass()
            assert scheduled == []

            # Trigger 10s cooldown on Acc chính and 25s cooldown on Acc vợ; Hub 1 succeeds
            await router.tts("lượt 1", TTSOptions())

            assert resting_sensor.native_value == 2
            assert tts_sensor.extra_state_attributes["so_khoa_dang_nghi"] == 2
            resting_timer_1 = _timers_for(resting_sensor)[-1]
            tts_timer_1 = _timers_for(tts_sensor)[-1]
            assert resting_timer_1["delay"] == pytest.approx(10.0)
            assert tts_timer_1["delay"] == pytest.approx(10.0)
            resting_timer_1["cancel"].assert_not_called()
            tts_timer_1["cancel"].assert_not_called()

            requests_after_call = len(fake_viettel_server.requests)
            resting_writes_before_1 = resting_write.call_count
            tts_writes_before_1 = tts_write.call_count

            # Advance 10s and invoke timer callbacks directly (no new API call)
            clock.advance(10.0)
            resting_timer_1["action"](None)
            tts_timer_1["action"](None)

            assert len(fake_viettel_server.requests) == requests_after_call
            assert resting_write.call_count == resting_writes_before_1 + 1
            assert tts_write.call_count == tts_writes_before_1 + 1
            assert resting_sensor.native_value == 1
            assert tts_sensor.extra_state_attributes["so_khoa_dang_nghi"] == 1
            assert tts_sensor.extra_state_attributes["khoa_dang_nghi"] == ["Acc vợ"]

            resting_timer_2 = _timers_for(resting_sensor)[-1]
            tts_timer_2 = _timers_for(tts_sensor)[-1]
            assert resting_timer_2 is not resting_timer_1
            assert tts_timer_2 is not tts_timer_1
            assert resting_timer_2["delay"] == pytest.approx(15.0)
            assert tts_timer_2["delay"] == pytest.approx(15.0)
            resting_timer_2["cancel"].assert_not_called()
            tts_timer_2["cancel"].assert_not_called()

            resting_writes_before_2 = resting_write.call_count
            tts_writes_before_2 = tts_write.call_count
            resting_count_before_2 = len(_timers_for(resting_sensor))
            tts_count_before_2 = len(_timers_for(tts_sensor))

            # Advance 15s and invoke new callbacks -> all resting keys cleared, no new timer
            clock.advance(15.0)
            resting_timer_2["action"](None)
            tts_timer_2["action"](None)

            assert len(fake_viettel_server.requests) == requests_after_call
            assert resting_write.call_count == resting_writes_before_2 + 1
            assert tts_write.call_count == tts_writes_before_2 + 1
            assert resting_sensor.native_value == 0
            assert tts_sensor.extra_state_attributes["so_khoa_dang_nghi"] == 0
            assert tts_sensor.extra_state_attributes["khoa_dang_nghi"] == []
            assert len(_timers_for(resting_sensor)) == resting_count_before_2
            assert len(_timers_for(tts_sensor)) == tts_count_before_2

    async def test_cooldown_timer_cancelled_on_entity_remove(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        entry = FakeConfigEntry(entry_id="entry-sensor-cancel")
        hass = FakeHass([entry])
        signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
        clock = _FakeClock()

        async def _trial_handler(_req: web.Request, body: dict[str, Any]) -> web.Response:
            if body.get("token") == TOKEN_ACC_CHINH:
                return web.json_response(
                    {"code": 429, "vi_message": "Quá giới hạn tốc độ"},
                    status=429,
                    headers={"Retry-After": "10"},
                )
            return web.Response(
                body=make_mp3_frame(b"backup-ok"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_handler
        router = _make_multi_key_router(
            client_session, fake_viettel_server, hass, signal, clock=clock
        )
        sensors = await _setup_sensor_entities(hass, entry, router, signal)
        resting_sensor = sensors[f"{entry.entry_id}_so_khoa_dang_nghi"]
        tts_sensor = sensors[f"{entry.entry_id}_nguon_tts"]

        for sensor in (resting_sensor, tts_sensor):
            sensor.hass = hass
            sensor.async_write_ha_state = MagicMock()  # type: ignore[method-assign]

        scheduled: list[dict[str, Any]] = []

        def _fake_call_later(_hass: Any, delay: float, action: Any) -> MagicMock:
            cancel = MagicMock()
            scheduled.append(
                {
                    "owner": getattr(action, "__self__", None),
                    "delay": float(delay),
                    "cancel": cancel,
                }
            )
            return cancel

        with patch(
            "custom_components.viettel_ai.sensor.async_call_later",
            side_effect=_fake_call_later,
        ):
            await resting_sensor.async_added_to_hass()
            await tts_sensor.async_added_to_hass()
            await router.tts("gây cooldown", TTSOptions())

            resting_timer = [item for item in scheduled if item["owner"] is resting_sensor][-1]
            tts_timer = [item for item in scheduled if item["owner"] is tts_sensor][-1]
            assert resting_timer["delay"] == pytest.approx(10.0)
            assert tts_timer["delay"] == pytest.approx(10.0)
            resting_timer["cancel"].assert_not_called()
            tts_timer["cancel"].assert_not_called()

            await resting_sensor.async_remove()
            await tts_sensor.async_remove()

            resting_timer["cancel"].assert_called_once()
            tts_timer["cancel"].assert_called_once()
