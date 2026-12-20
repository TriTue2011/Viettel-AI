"""Tests for Viettel AI ANPR API client and Home Assistant service."""
from __future__ import annotations

import logging
import os
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
from homeassistant.const import Platform
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
import pytest

# Import conftest first so persistent_notification is loaded before camera
# (avoids circular import in Home Assistant 2023.7.3).
from .conftest import (
    FakeConfigEntry,
    FakeHass,
    VALID_MODEL_HUB_KEY,
    VALID_TEST_TOKEN,
)

from homeassistant.components import camera as ha_camera  # noqa: E402

import custom_components.viettel_ai as integration  # noqa: E402
from custom_components.viettel_ai.api import (  # noqa: E402
    ModelHubClient,
    PlateDetectionResult,
    ViettelAIAPIError,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIQuotaError,
)
from custom_components.viettel_ai.const import (  # noqa: E402
    ATTR_CAMERA_ENTITY_ID,
    ATTR_ENTRY_ID,
    ATTR_IMAGE_PATH,
    CONF_KEY_ENABLED,
    CONF_KEY_ID,
    CONF_KEY_LABEL,
    CONF_KEY_VALUE,
    CONF_MODEL_HUB_API_KEY,
    CONF_MODEL_HUB_KEYS,
    CONF_SOURCE_MODE,
    CONF_TOKEN,
    CONF_TRAI_NGHIEM_KEYS,
    CONFIG_ENTRY_VERSION,
    DEFAULT_FORMAT,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    DEFAULT_WITHOUT_FILTER,
    DOMAIN,
    EVENT_PLATE_DETECTED,
    SERVICE_DETECT_PLATE,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
)

ANPR_TOKEN_1 = "ANPR_SECRET_ACC_1_AAAA"
ANPR_TOKEN_2 = "ANPR_SECRET_ACC_2_BBBB"
ANPR_HUB_KEY_1 = "ANPR_SECRET_HUB_1_CCCC"

FAKE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00\x48\xff\xd9"
FAKE_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake"


def _patch_clients(monkeypatch, client_session, fake_server) -> None:
    monkeypatch.setattr(integration, "async_get_clientsession", lambda hass: client_session)
    monkeypatch.setattr(
        integration,
        "ViettelAIClient",
        lambda session, token: ViettelAIClient(
            session, token, base_url=fake_server.base_url
        ),
    )
    monkeypatch.setattr(
        integration,
        "ModelHubClient",
        lambda session, api_key: ModelHubClient(
            session, api_key, base_url=fake_server.model_hub_base_url
        ),
    )


def _make_trial_entry(entry_id: str = "entry-anpr-001") -> FakeConfigEntry:
    return FakeConfigEntry(
        entry_id=entry_id,
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            "voice": DEFAULT_VOICE,
            "speed": DEFAULT_SPEED,
            "format": DEFAULT_FORMAT,
            "without_filter": DEFAULT_WITHOUT_FILTER,
        },
    )


def _make_model_hub_entry(entry_id: str = "entry-mh-001") -> FakeConfigEntry:
    return FakeConfigEntry(
        entry_id=entry_id,
        data={CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY},
        options={
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            "voice": DEFAULT_VOICE,
            "speed": DEFAULT_SPEED,
            "format": DEFAULT_FORMAT,
            "without_filter": DEFAULT_WITHOUT_FILTER,
        },
    )


def _make_v2_multi_key_entry(
    entry_id: str = "entry-anpr-v2-001",
    *,
    token_1: str = ANPR_TOKEN_1,
    token_2: str = ANPR_TOKEN_2,
    hub_key: str = ANPR_HUB_KEY_1,
) -> FakeConfigEntry:
    return FakeConfigEntry(
        entry_id=entry_id,
        version=CONFIG_ENTRY_VERSION,
        data={
            CONF_TRAI_NGHIEM_KEYS: [
                {
                    CONF_KEY_ID: "acc_1_id",
                    CONF_KEY_VALUE: token_1,
                    CONF_KEY_LABEL: "acc 1",
                    CONF_KEY_ENABLED: True,
                },
                {
                    CONF_KEY_ID: "acc_2_id",
                    CONF_KEY_VALUE: token_2,
                    CONF_KEY_LABEL: "acc 2",
                    CONF_KEY_ENABLED: True,
                },
            ],
            CONF_MODEL_HUB_KEYS: [
                {
                    CONF_KEY_ID: "hub_1_id",
                    CONF_KEY_VALUE: hub_key,
                    CONF_KEY_LABEL: "hub 1",
                    CONF_KEY_ENABLED: True,
                },
            ],
        },
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            "voice": DEFAULT_VOICE,
            "speed": DEFAULT_SPEED,
            "format": DEFAULT_FORMAT,
            "without_filter": DEFAULT_WITHOUT_FILTER,
        },
    )


def _assert_no_secrets(text: str, *secrets: str) -> None:
    for secret in secrets:
        assert secret not in text
        assert f"Bearer {secret}" not in text


@pytest.mark.asyncio
async def test_detect_plate_multipart_and_parses_result(
    fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    client = ViettelAIClient(
        client_session, VALID_TEST_TOKEN, base_url=fake_viettel_server.base_url
    )

    result = await client.async_detect_plate(
        FAKE_JPEG_BYTES,
        filename="front_gate.jpg",
        content_type="image/jpeg",
    )

    assert isinstance(result, PlateDetectionResult)
    assert result.bien_so == "30A-123.45"
    assert result.do_tin_cay == 0.98
    assert result.mo_ta == "Biển trắng ô tô"
    assert result.request_id == "anpr-req-001"
    assert result.response_code == 200

    assert len(fake_viettel_server.requests) == 1
    req = fake_viettel_server.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/plate/detect_plate"
    parts = req["multipart"]
    assert parts["token"]["data"].decode("utf-8") == VALID_TEST_TOKEN
    assert parts["file"]["filename"] == "front_gate.jpg"
    assert parts["file"]["content_type"] == "image/jpeg"
    assert parts["file"]["data"] == FAKE_JPEG_BYTES
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "payload", "expected_exc"),
    [
        (
            400,
            {
                "code": 400,
                "vi_message": f"Ảnh không hợp lệ {VALID_TEST_TOKEN}",
                "en_message": "Invalid image",
            },
            ViettelAIAPIError,
        ),
        (
            401,
            {
                "code": 401,
                "vi_message": f"Token sai {VALID_TEST_TOKEN}",
                "en_message": "Unauthorized",
            },
            ViettelAIAuthError,
        ),
        (
            403,
            {
                "code": 403,
                "vi_message": f"Không có quyền {VALID_TEST_TOKEN}",
                "en_message": "Forbidden",
            },
            ViettelAIAuthError,
        ),
        (
            402,
            {
                "code": 402,
                "vi_message": f"Hết tiền {VALID_TEST_TOKEN}",
                "en_message": "Payment required",
            },
            ViettelAIQuotaError,
        ),
        (
            429,
            {
                "code": 429,
                "vi_message": f"Quá giới hạn {VALID_TEST_TOKEN}",
                "en_message": "Too many requests",
            },
            ViettelAIQuotaError,
        ),
        (
            500,
            {
                "code": 500,
                "vi_message": f"Lỗi nội bộ {VALID_TEST_TOKEN}",
                "en_message": "Internal server error",
            },
            ViettelAIAPIError,
        ),
        (
            200,
            {
                "code": 401,
                "vi_message": f"Từ chối HTTP 200 {VALID_TEST_TOKEN}",
                "en_message": "Invalid token",
            },
            ViettelAIAuthError,
        ),
        (
            200,
            {
                "code": 429,
                "vi_message": f"Hết quota {VALID_TEST_TOKEN}",
                "en_message": "Quota exceeded",
            },
            ViettelAIQuotaError,
        ),
        (
            200,
            {
                "code": 500,
                "vi_message": f"Lỗi xử lý {VALID_TEST_TOKEN}",
                "en_message": "Processing failed",
            },
            ViettelAIAPIError,
        ),
    ],
)
async def test_detect_plate_http_and_json_errors_no_token_leak(
    fake_viettel_server, client_session, caplog, status, payload, expected_exc
):
    caplog.set_level(logging.DEBUG)

    async def _error_handler(request, parts):
        return web.json_response(payload, status=status)

    fake_viettel_server.anpr_handler = _error_handler
    client = ViettelAIClient(
        client_session, VALID_TEST_TOKEN, base_url=fake_viettel_server.base_url
    )

    with pytest.raises(expected_exc) as exc_info:
        await client.async_detect_plate(FAKE_JPEG_BYTES)

    assert VALID_TEST_TOKEN not in str(exc_info.value)
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_detect_plate_missing_number_logs_structure_without_token(
    fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.WARNING)
    fake_viettel_server.anpr_response_payload = {
        "unexpected_plate_key": {"foo": "bar"},
        "token": VALID_TEST_TOKEN,
    }
    client = ViettelAIClient(
        client_session, VALID_TEST_TOKEN, base_url=fake_viettel_server.base_url
    )

    with pytest.raises(ViettelAIAPIError):
        await client.async_detect_plate(FAKE_JPEG_BYTES)

    assert "unexpected_plate_key" in caplog.text
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_detect_plate_connection_error_sanitized(client_session, monkeypatch):
    def _failing_post(*args, **kwargs):
        raise aiohttp.ClientConnectionError(
            f"connection refused token={VALID_TEST_TOKEN} Authorization: Bearer {VALID_TEST_TOKEN}"
        )

    monkeypatch.setattr(client_session, "post", _failing_post)
    client = ViettelAIClient(client_session, VALID_TEST_TOKEN, base_url="http://127.0.0.1:9")

    with pytest.raises(ViettelAIConnectionError) as exc_info:
        await client.async_detect_plate(FAKE_JPEG_BYTES)

    assert VALID_TEST_TOKEN not in str(exc_info.value)


@pytest.mark.asyncio
async def test_service_registration_and_unload_multiple_entries(
    monkeypatch, fake_viettel_server, client_session
):
    entry1 = _make_trial_entry("entry-1")
    entry2 = _make_trial_entry("entry-2")
    hass = FakeHass([entry1, entry2])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)

    assert await integration.async_setup_entry(hass, entry1) is True
    reg = hass.services.get_registration(DOMAIN, SERVICE_DETECT_PLATE)
    assert reg is not None
    assert reg["supports_response"] == SupportsResponse.OPTIONAL

    assert await integration.async_setup_entry(hass, entry2) is True
    assert hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE) is True

    # Unload first entry: service must remain registered because entry2 is active
    assert await integration.async_unload_entry(hass, entry1) is True
    assert hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE) is True

    # Unload last entry: service must be removed
    assert await integration.async_unload_entry(hass, entry2) is True
    assert hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE) is False
    hass.config_entries.async_forward_entry_setups.assert_any_await(
        entry1, [Platform.TTS, Platform.STT, Platform.SENSOR, Platform.BUTTON]
    )


@pytest.mark.asyncio
async def test_service_detect_plate_from_camera_returns_response_and_fires_event(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entry = _make_trial_entry()
    hass = FakeHass([entry])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True

    mock_get_image = AsyncMock(
        return_value=ha_camera.Image(content_type="image/jpeg", content=FAKE_JPEG_BYTES)
    )
    monkeypatch.setattr(ha_camera, "async_get_image", mock_get_image)

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_DETECT_PLATE,
        {ATTR_CAMERA_ENTITY_ID: "camera.cong_truoc"},
        blocking=True,
        return_response=True,
    )

    mock_get_image.assert_awaited_once_with(hass, "camera.cong_truoc")
    assert response == {
        "bien_so": "30A-123.45",
        "do_tin_cay": 0.98,
        "mo_ta": "Biển trắng ô tô",
    }

    anpr_requests = [
        r for r in fake_viettel_server.requests if r["path"] == "/plate/detect_plate"
    ]
    assert len(anpr_requests) == 1
    assert anpr_requests[0]["multipart"]["file"]["data"] == FAKE_JPEG_BYTES
    assert anpr_requests[0]["multipart"]["file"]["content_type"] == "image/jpeg"
    assert anpr_requests[0]["multipart"]["token"]["data"].decode("utf-8") == VALID_TEST_TOKEN

    assert len(hass.bus.events) == 1
    event_type, event_data = hass.bus.events[0]
    assert event_type == EVENT_PLATE_DETECTED
    assert event_data["camera_entity_id"] == "camera.cong_truoc"
    assert event_data["bien_so"] == "30A-123.45"
    assert event_data["do_tin_cay"] == 0.98
    assert event_data["mo_ta"] == "Biển trắng ô tô"
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_service_detect_plate_from_allowed_path(
    monkeypatch, fake_viettel_server, client_session, tmp_path, caplog
):
    caplog.set_level(logging.DEBUG)
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    image_file = allowed_dir / "xe_vao.png"
    image_file.write_bytes(FAKE_PNG_BYTES)

    entry = _make_trial_entry()
    hass = FakeHass([entry], allowed_paths=[str(allowed_dir)])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_DETECT_PLATE,
        {ATTR_IMAGE_PATH: str(image_file)},
        blocking=True,
        return_response=True,
    )

    assert response == {
        "bien_so": "30A-123.45",
        "do_tin_cay": 0.98,
        "mo_ta": "Biển trắng ô tô",
    }

    anpr_requests = [
        r for r in fake_viettel_server.requests if r["path"] == "/plate/detect_plate"
    ]
    assert len(anpr_requests) == 1
    assert anpr_requests[0]["multipart"]["file"]["data"] == FAKE_PNG_BYTES
    assert anpr_requests[0]["multipart"]["file"]["filename"] == "xe_vao.png"
    assert anpr_requests[0]["multipart"]["file"]["content_type"] == "image/png"

    assert len(hass.bus.events) == 1
    event_type, event_data = hass.bus.events[0]
    assert event_type == EVENT_PLATE_DETECTED
    assert event_data["bien_so"] == "30A-123.45"
    assert event_data[ATTR_IMAGE_PATH] == str(image_file)
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_service_blocks_path_outside_allowed_dirs(
    monkeypatch, fake_viettel_server, client_session, tmp_path
):
    allowed_dir = tmp_path / "allowed"
    outside_dir = tmp_path / "outside"
    allowed_dir.mkdir()
    outside_dir.mkdir()
    secret_file = outside_dir / "private.jpg"
    secret_file.write_bytes(FAKE_JPEG_BYTES)

    entry = _make_trial_entry()
    hass = FakeHass([entry], allowed_paths=[str(allowed_dir)])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            {ATTR_IMAGE_PATH: str(secret_file)},
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []
    assert hass.bus.events == []


@pytest.mark.asyncio
async def test_service_blocks_symlink_escaping_allowed_dir(
    monkeypatch, fake_viettel_server, client_session, tmp_path
):
    allowed_dir = tmp_path / "allowed"
    outside_dir = tmp_path / "outside"
    allowed_dir.mkdir()
    outside_dir.mkdir()
    target_file = outside_dir / "secret.jpg"
    target_file.write_bytes(FAKE_JPEG_BYTES)
    symlink_path = allowed_dir / "escape.jpg"
    os.symlink(target_file, symlink_path)

    entry = _make_trial_entry()
    hass = FakeHass([entry], allowed_paths=[str(allowed_dir)])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            {ATTR_IMAGE_PATH: str(symlink_path)},
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []
    assert hass.bus.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 500])
async def test_service_api_errors_raise_ha_error_without_token_leak(
    monkeypatch, fake_viettel_server, client_session, caplog, status
):
    caplog.set_level(logging.DEBUG)

    async def _fail_handler(request, parts):
        return web.json_response(
            {
                "code": status,
                "vi_message": f"Lỗi ANPR {status} với token {VALID_TEST_TOKEN}",
            },
            status=status,
        )

    fake_viettel_server.anpr_handler = _fail_handler
    entry = _make_trial_entry()
    hass = FakeHass([entry])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True

    monkeypatch.setattr(
        ha_camera,
        "async_get_image",
        AsyncMock(
            return_value=ha_camera.Image(
                content_type="image/jpeg", content=FAKE_JPEG_BYTES
            )
        ),
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            {ATTR_CAMERA_ENTITY_ID: "camera.san"},
            blocking=True,
            return_response=True,
        )

    assert VALID_TEST_TOKEN not in str(exc_info.value)
    assert VALID_TEST_TOKEN not in caplog.text
    assert hass.bus.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "service_data",
    [
        {},
        {
            ATTR_CAMERA_ENTITY_ID: "camera.cong",
            ATTR_IMAGE_PATH: "/tmp/plate.jpg",
        },
        {ATTR_CAMERA_ENTITY_ID: "sensor.khong_phai_camera"},
    ],
)
async def test_service_invalid_arguments_raise_ha_error(
    monkeypatch, fake_viettel_server, client_session, tmp_path, service_data
):
    entry = _make_trial_entry()
    hass = FakeHass([entry], allowed_paths=[str(tmp_path)])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            service_data,
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_service_requires_trai_nghiem_token_not_only_model_hub(
    monkeypatch, fake_viettel_server, client_session
):
    mh_entry = _make_model_hub_entry()
    hass = FakeHass([mh_entry])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, mh_entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            {
                ATTR_CAMERA_ENTITY_ID: "camera.cong",
                ATTR_ENTRY_ID: mh_entry.entry_id,
            },
            blocking=True,
            return_response=True,
        )

    assert "Trải nghiệm" in str(exc_info.value)
    assert VALID_MODEL_HUB_KEY not in str(exc_info.value)
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_kind", ["401", "429", "network"])
async def test_service_anpr_v2_multi_token_failover_same_call(
    monkeypatch, fake_viettel_server, client_session, caplog, failure_kind
):
    caplog.set_level(logging.DEBUG)
    leaked_fragment = (
        f"t1={ANPR_TOKEN_1} Bearer {ANPR_TOKEN_1} "
        f"t2={ANPR_TOKEN_2} Bearer {ANPR_TOKEN_2} "
        f"hub={ANPR_HUB_KEY_1} Bearer {ANPR_HUB_KEY_1}"
    )

    async def _anpr_handler(request, parts):
        token = parts.get("token", {}).get("data", b"").decode("utf-8")
        if token == ANPR_TOKEN_1 and failure_kind in ("401", "429"):
            status = int(failure_kind)
            return web.json_response(
                {"code": status, "vi_message": f"Lỗi token 1: {leaked_fragment}"},
                status=status,
            )
        if token == ANPR_TOKEN_2:
            return web.json_response(fake_viettel_server.anpr_response_payload, status=200)
        return web.json_response({"code": 401, "vi_message": "Unexpected token"}, status=401)

    fake_viettel_server.valid_tokens = {ANPR_TOKEN_1, ANPR_TOKEN_2}
    fake_viettel_server.valid_model_hub_keys = {ANPR_HUB_KEY_1}
    fake_viettel_server.anpr_handler = _anpr_handler

    entry = _make_v2_multi_key_entry()
    hass = FakeHass([entry])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    if failure_kind == "network":
        real_post = client_session.post
        network_state = {"failed": False}

        def _post_with_first_anpr_error(url, *args, **kwargs):
            if "/plate/detect_plate" in str(url) and not network_state["failed"]:
                network_state["failed"] = True
                raise aiohttp.ClientConnectionError(f"Connection reset {leaked_fragment}")
            return real_post(url, *args, **kwargs)

        monkeypatch.setattr(client_session, "post", _post_with_first_anpr_error)

    monkeypatch.setattr(
        ha_camera,
        "async_get_image",
        AsyncMock(
            return_value=ha_camera.Image(
                content_type="image/jpeg", content=FAKE_JPEG_BYTES
            )
        ),
    )

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_DETECT_PLATE,
        {ATTR_CAMERA_ENTITY_ID: "camera.cong_chinh"},
        blocking=True,
        return_response=True,
    )

    assert response == {
        "bien_so": "30A-123.45",
        "do_tin_cay": 0.98,
        "mo_ta": "Biển trắng ô tô",
    }

    # Model Hub must never be called for ANPR.
    mh_requests = [
        r for r in fake_viettel_server.requests if r["path"].startswith("/model-as-a-service")
    ]
    assert mh_requests == []

    anpr_requests = [
        r for r in fake_viettel_server.requests if r["path"] == "/plate/detect_plate"
    ]
    if failure_kind == "network":
        assert len(anpr_requests) == 1
        assert anpr_requests[0]["multipart"]["token"]["data"].decode("utf-8") == ANPR_TOKEN_2
    else:
        assert len(anpr_requests) == 2
        assert anpr_requests[0]["multipart"]["token"]["data"].decode("utf-8") == ANPR_TOKEN_1
        assert anpr_requests[1]["multipart"]["token"]["data"].decode("utf-8") == ANPR_TOKEN_2

    assert len(hass.bus.events) == 1
    event_type, event_data = hass.bus.events[0]
    assert event_type == EVENT_PLATE_DETECTED
    assert event_data["bien_so"] == "30A-123.45"
    assert event_data["camera_entity_id"] == "camera.cong_chinh"

    all_secrets = (ANPR_TOKEN_1, ANPR_TOKEN_2, ANPR_HUB_KEY_1)
    _assert_no_secrets(repr(response), *all_secrets)
    _assert_no_secrets(repr(event_data), *all_secrets)
    _assert_no_secrets(caplog.text, *all_secrets)


@pytest.mark.asyncio
async def test_service_anpr_v2_all_trial_tokens_fail_raises_summary_no_leak(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    leaked_fragment = (
        f"t1={ANPR_TOKEN_1} Bearer {ANPR_TOKEN_1} "
        f"t2={ANPR_TOKEN_2} Bearer {ANPR_TOKEN_2} "
        f"hub={ANPR_HUB_KEY_1} Bearer {ANPR_HUB_KEY_1}"
    )

    async def _anpr_all_fail(request, parts):
        token = parts.get("token", {}).get("data", b"").decode("utf-8")
        status = 401 if token == ANPR_TOKEN_1 else 429
        return web.json_response(
            {"code": status, "vi_message": f"Lỗi ANPR {status}: {leaked_fragment}"},
            status=status,
        )

    fake_viettel_server.valid_tokens = {ANPR_TOKEN_1, ANPR_TOKEN_2}
    fake_viettel_server.valid_model_hub_keys = {ANPR_HUB_KEY_1}
    fake_viettel_server.anpr_handler = _anpr_all_fail

    entry = _make_v2_multi_key_entry()
    hass = FakeHass([entry])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    monkeypatch.setattr(
        ha_camera,
        "async_get_image",
        AsyncMock(
            return_value=ha_camera.Image(
                content_type="image/jpeg", content=FAKE_JPEG_BYTES
            )
        ),
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            {ATTR_CAMERA_ENTITY_ID: "camera.cong_phu"},
            blocking=True,
            return_response=True,
        )

    err_text = str(exc_info.value)
    assert "Mọi khoá đều lỗi" in err_text
    assert "acc 1" in err_text
    assert "acc 2" in err_text

    # Model Hub must never be called and no plate event should fire.
    mh_requests = [
        r for r in fake_viettel_server.requests if r["path"].startswith("/model-as-a-service")
    ]
    assert mh_requests == []
    assert hass.bus.events == []

    all_secrets = (ANPR_TOKEN_1, ANPR_TOKEN_2, ANPR_HUB_KEY_1)
    _assert_no_secrets(err_text, *all_secrets)
    _assert_no_secrets(caplog.text, *all_secrets)
    assert "Bearer ***" in err_text


@pytest.mark.asyncio
async def test_service_blocks_toctou_parent_dir_symlink_swap(
    monkeypatch, fake_viettel_server, client_session, tmp_path
):
    allowed_dir = tmp_path / "allowed"
    sub_dir = allowed_dir / "sub"
    sub_orig = allowed_dir / "sub_orig"
    outside_dir = tmp_path / "outside"
    sub_dir.mkdir(parents=True)
    outside_dir.mkdir()

    allowed_file = sub_dir / "pic.jpg"
    allowed_file.write_bytes(FAKE_JPEG_BYTES)
    secret_bytes = b"OUTSIDE_SECRET_IMAGE_BYTES"
    outside_file = outside_dir / "pic.jpg"
    outside_file.write_bytes(secret_bytes)

    entry = _make_trial_entry()
    hass = FakeHass([entry], allowed_paths=[str(allowed_dir)])
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    sent_calls: list[dict[str, object]] = []
    real_post = client_session.post

    def _spy_post(url, *args, **kwargs):
        sent_calls.append(dict(kwargs))
        return real_post(url, *args, **kwargs)

    monkeypatch.setattr(client_session, "post", _spy_post)

    target_norm = os.path.normpath(str(allowed_file))
    target_real = os.path.normpath(os.path.realpath(str(allowed_file)))
    real_os_open = os.open
    swapped = {"done": False}

    def _swapping_open(path, flags, *args, **kwargs):
        if not swapped["done"]:
            try:
                path_str = os.fspath(path)
            except TypeError:
                path_str = None
            if isinstance(path_str, bytes):
                path_str = os.fsdecode(path_str)
            if isinstance(path_str, str):
                norm = os.path.normpath(path_str)
                if norm in (target_norm, target_real):
                    swapped["done"] = True
                    os.rename(sub_dir, sub_orig)
                    os.symlink(outside_dir, sub_dir)
        return real_os_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", _swapping_open)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            {ATTR_IMAGE_PATH: str(allowed_file)},
            blocking=True,
            return_response=True,
        )

    assert swapped["done"] is True
    assert fake_viettel_server.requests == []
    assert sent_calls == []
    assert hass.bus.events == []
    assert secret_bytes.decode("ascii") not in repr(sent_calls)
