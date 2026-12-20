"""Tests for Viettel AI OCR API client, SourceRouter failover, and HA service."""
from __future__ import annotations

import base64
import builtins
import io
import logging
import os
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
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
    OCRResult,
    ViettelAIAPIError,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIError,
    ViettelAIQuotaError,
)
from custom_components.viettel_ai.const import (  # noqa: E402
    ATTR_CAMERA_ENTITY_ID,
    ATTR_ENTRY_ID,
    ATTR_IMAGE_PATH,
    ATTR_OCR_TYPE,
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
    OCR_DEFAULT_DOC_TYPE,
    OCR_DOC_TYPE_TO_MODEL,
    OCR_MAX_IMAGE_BYTES,
    OCR_TIMEOUT_SECONDS,
    OP_OCR,
    SERVICE_OCR_IMAGE,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
)
from custom_components.viettel_ai.providers import (  # noqa: E402
    KeyedSource,
    ModelHubSource,
    SourceRouter,
    TraiNghiemSource,
)

OCR_TRIAL_TOKEN = "OCR_SECRET_TRIAL_TOKEN_AAAA"
OCR_HUB_KEY_1 = "OCR_SECRET_HUB_KEY_1_BBBB"
OCR_HUB_KEY_2 = "OCR_SECRET_HUB_KEY_2_CCCC"

FAKE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00\x48\xff\xd9"
FAKE_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake"


def _patch_clients(monkeypatch, client_session, fake_server) -> None:
    monkeypatch.setattr(
        integration, "async_get_clientsession", lambda hass: client_session
    )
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


def _make_model_hub_entry(
    entry_id: str = "entry-ocr-mh-001",
    api_key: str = VALID_MODEL_HUB_KEY,
) -> FakeConfigEntry:
    return FakeConfigEntry(
        entry_id=entry_id,
        data={CONF_MODEL_HUB_API_KEY: api_key},
        options={
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            "voice": DEFAULT_VOICE,
            "speed": DEFAULT_SPEED,
            "format": DEFAULT_FORMAT,
            "without_filter": DEFAULT_WITHOUT_FILTER,
        },
    )


def _make_trial_entry(
    entry_id: str = "entry-ocr-trial-001",
    token: str = VALID_TEST_TOKEN,
) -> FakeConfigEntry:
    return FakeConfigEntry(
        entry_id=entry_id,
        data={CONF_TOKEN: token},
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            "voice": DEFAULT_VOICE,
            "speed": DEFAULT_SPEED,
            "format": DEFAULT_FORMAT,
            "without_filter": DEFAULT_WITHOUT_FILTER,
        },
    )


def _make_v2_multi_key_entry(
    entry_id: str = "entry-ocr-v2-001",
    *,
    trial_token: str = OCR_TRIAL_TOKEN,
    hub_key_1: str = OCR_HUB_KEY_1,
    hub_key_2: str = OCR_HUB_KEY_2,
) -> FakeConfigEntry:
    return FakeConfigEntry(
        entry_id=entry_id,
        version=CONFIG_ENTRY_VERSION,
        data={
            CONF_TRAI_NGHIEM_KEYS: [
                {
                    CONF_KEY_ID: "trial_1_id",
                    CONF_KEY_VALUE: trial_token,
                    CONF_KEY_LABEL: "trial 1",
                    CONF_KEY_ENABLED: True,
                },
            ],
            CONF_MODEL_HUB_KEYS: [
                {
                    CONF_KEY_ID: "hub_1_id",
                    CONF_KEY_VALUE: hub_key_1,
                    CONF_KEY_LABEL: "hub 1",
                    CONF_KEY_ENABLED: True,
                },
                {
                    CONF_KEY_ID: "hub_2_id",
                    CONF_KEY_VALUE: hub_key_2,
                    CONF_KEY_LABEL: "hub 2",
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


def _make_real_png_bytes(width: int, height: int, *, compress_level: int = 0) -> bytes:
    """Create a real valid PNG buffer using Pillow."""
    from PIL import Image

    img = Image.new("RGB", (width, height), color=(120, 150, 180))
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=compress_level)
    return buf.getvalue()


def _make_camera_image(
    content: bytes = FAKE_JPEG_BYTES,
    content_type: str = "image/jpeg",
):
    return type(
        "FakeImage",
        (),
        {"content": content, "content_type": content_type},
    )()


# ---------------------------------------------------------------------------
# 1. ModelHubClient.async_ocr_document
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ocr_document_request_format_timeout_and_result(
    fake_viettel_server, client_session, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    captured_timeouts: list[aiohttp.ClientTimeout | None] = []
    orig_post = client_session.post

    def _spy_post(*args, **kwargs):
        captured_timeouts.append(kwargs.get("timeout"))
        return orig_post(*args, **kwargs)

    monkeypatch.setattr(client_session, "post", _spy_post)

    client = ModelHubClient(
        client_session,
        VALID_MODEL_HUB_KEY,
        base_url=fake_viettel_server.model_hub_base_url,
    )
    assert VALID_MODEL_HUB_KEY not in repr(client)

    result = await client.async_ocr_document(
        FAKE_PNG_BYTES,
        model="car_inspection",
        content_type="image/png",
    )

    assert isinstance(result, OCRResult)
    assert result == OCRResult(
        trang=[
            "# Trang 1\nBiển số: 30A-123.45",
            "# Trang 2\nHạn đăng kiểm: 2027-06-01",
        ]
    )

    assert len(captured_timeouts) == 1
    assert isinstance(captured_timeouts[0], aiohttp.ClientTimeout)
    assert captured_timeouts[0].total == OCR_TIMEOUT_SECONDS == 60

    assert len(fake_viettel_server.requests) == 1
    req = fake_viettel_server.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/model-as-a-service/v1/ocr"
    assert req["headers"]["Authorization"] == f"Bearer {VALID_MODEL_HUB_KEY}"
    assert req["headers"]["Accept"] == "application/json"

    expected_b64 = base64.b64encode(FAKE_PNG_BYTES).decode("ascii")
    assert req["json"] == {
        "model": "car_inspection",
        "document": {
            "type": "image_url",
            "image_url": f"data:image/png;base64,{expected_b64}",
        },
    }
    _assert_no_secrets(caplog.text, VALID_MODEL_HUB_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        [],
        {"pages": None},
        {"pages": "not-a-list"},
        {"pages": {"markdown": "sai kieu"}},
    ],
)
async def test_ocr_document_rejects_missing_or_invalid_pages(
    fake_viettel_server, client_session, caplog, bad_payload
):
    caplog.set_level(logging.DEBUG)
    fake_viettel_server.model_hub_ocr_payload = bad_payload
    client = ModelHubClient(
        client_session,
        VALID_MODEL_HUB_KEY,
        base_url=fake_viettel_server.model_hub_base_url,
    )

    with pytest.raises(ViettelAIAPIError) as exc_info:
        await client.async_ocr_document(
            FAKE_PNG_BYTES, model="car_inspection", content_type="image/png"
        )

    _assert_no_secrets(str(exc_info.value), VALID_MODEL_HUB_KEY)
    _assert_no_secrets(caplog.text, VALID_MODEL_HUB_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected_exc"),
    [
        (401, ViettelAIAuthError),
        (429, ViettelAIQuotaError),
        (500, ViettelAIAPIError),
    ],
)
async def test_ocr_document_http_errors_redact_secret(
    fake_viettel_server, client_session, status, expected_exc
):
    async def _handler(_request, _body):
        return web.json_response(
            {"error": {"message": f"Denied Bearer {VALID_MODEL_HUB_KEY}"}},
            status=status,
        )

    fake_viettel_server.model_hub_ocr_handler = _handler
    client = ModelHubClient(
        client_session,
        VALID_MODEL_HUB_KEY,
        base_url=fake_viettel_server.model_hub_base_url,
    )

    with pytest.raises(expected_exc) as exc_info:
        await client.async_ocr_document(
            FAKE_PNG_BYTES, model="car_inspection", content_type="image/png"
        )

    _assert_no_secrets(str(exc_info.value), VALID_MODEL_HUB_KEY)


@pytest.mark.asyncio
async def test_ocr_document_non_json_and_connection_error_redact_secrets(
    fake_viettel_server, client_session, monkeypatch
):
    async def _non_json(_request, _body):
        return web.Response(
            text=f"oops {VALID_MODEL_HUB_KEY} Bearer {VALID_MODEL_HUB_KEY}",
            status=502,
            content_type="text/plain",
        )

    fake_viettel_server.model_hub_ocr_handler = _non_json
    client = ModelHubClient(
        client_session,
        VALID_MODEL_HUB_KEY,
        base_url=fake_viettel_server.model_hub_base_url,
    )
    with pytest.raises(ViettelAIAPIError) as exc_info:
        await client.async_ocr_document(
            FAKE_PNG_BYTES, model="car_inspection", content_type="image/png"
        )
    assert exc_info.value.http_status == 502
    _assert_no_secrets(str(exc_info.value), VALID_MODEL_HUB_KEY)

    def _boom(*_args, **_kwargs):
        raise aiohttp.ClientConnectionError(
            f"failed for Bearer {VALID_MODEL_HUB_KEY}"
        )

    monkeypatch.setattr(client_session, "post", _boom)
    with pytest.raises(ViettelAIConnectionError) as conn_exc:
        await client.async_ocr_document(
            FAKE_PNG_BYTES, model="car_inspection", content_type="image/png"
        )
    _assert_no_secrets(str(conn_exc.value), VALID_MODEL_HUB_KEY)


# ---------------------------------------------------------------------------
# 2. SourceRouter OCR routing & multi-key failover
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_status", [401, 429])
async def test_router_ocr_failover_skips_trai_nghiem(
    fake_viettel_server, client_session, caplog, fail_status
):
    caplog.set_level(logging.DEBUG)
    fake_viettel_server.valid_tokens = {OCR_TRIAL_TOKEN}
    fake_viettel_server.valid_model_hub_keys = {OCR_HUB_KEY_2}

    async def _ocr_handler(request, _body):
        auth = request.headers.get("Authorization", "")
        if auth == f"Bearer {OCR_HUB_KEY_1}":
            return web.json_response(
                {
                    "error": {
                        "message": f"Fail {fail_status} for {OCR_HUB_KEY_1}",
                        "code": "rate_limit_exceeded"
                        if fail_status == 429
                        else "invalid_api_key",
                    }
                },
                status=fail_status,
            )
        return web.json_response(
            fake_viettel_server.model_hub_ocr_payload, status=200
        )

    fake_viettel_server.model_hub_ocr_handler = _ocr_handler

    trial_client = ViettelAIClient(
        client_session, OCR_TRIAL_TOKEN, base_url=fake_viettel_server.base_url
    )
    mh_client_1 = ModelHubClient(
        client_session,
        OCR_HUB_KEY_1,
        base_url=fake_viettel_server.model_hub_base_url,
    )
    mh_client_2 = ModelHubClient(
        client_session,
        OCR_HUB_KEY_2,
        base_url=fake_viettel_server.model_hub_base_url,
    )

    router = SourceRouter(
        mode=SOURCE_TRAI_NGHIEM_TRUOC,
        trai_nghiem_sources=[
            KeyedSource(
                key_id="t1",
                group=SOURCE_TRAI_NGHIEM,
                label="trial 1",
                source=TraiNghiemSource(trial_client),
            )
        ],
        model_hub_sources=[
            KeyedSource(
                key_id="h1",
                group=SOURCE_MODEL_HUB,
                label="hub 1",
                source=ModelHubSource(mh_client_1),
            ),
            KeyedSource(
                key_id="h2",
                group=SOURCE_MODEL_HUB,
                label="hub 2",
                source=ModelHubSource(mh_client_2),
            ),
        ],
        secrets=(OCR_TRIAL_TOKEN, OCR_HUB_KEY_1, OCR_HUB_KEY_2),
    )

    assert router.has_ocr_keys is True
    result = await router.ocr_image(
        FAKE_JPEG_BYTES,
        content_type="image/jpeg",
        doc_model="car_inspection",
    )

    assert result.trang == [
        "# Trang 1\nBiển số: 30A-123.45",
        "# Trang 2\nHạn đăng kiểm: 2027-06-01",
    ]
    assert router.last_source(OP_OCR) == SOURCE_MODEL_HUB
    assert router.last_key_label(OP_OCR) == "hub 2"
    assert router.is_key_in_cooldown("h1", OP_OCR) is True
    assert router.is_key_in_cooldown("h2", OP_OCR) is False

    paths = [r["path"] for r in fake_viettel_server.requests]
    assert paths == [
        "/model-as-a-service/v1/ocr",
        "/model-as-a-service/v1/ocr",
    ]
    assert (
        fake_viettel_server.requests[0]["headers"]["Authorization"]
        == f"Bearer {OCR_HUB_KEY_1}"
    )
    assert (
        fake_viettel_server.requests[1]["headers"]["Authorization"]
        == f"Bearer {OCR_HUB_KEY_2}"
    )
    _assert_no_secrets(caplog.text, OCR_TRIAL_TOKEN, OCR_HUB_KEY_1, OCR_HUB_KEY_2)


@pytest.mark.asyncio
async def test_router_ocr_without_model_hub_key_raises():
    router = SourceRouter(
        mode=SOURCE_TRAI_NGHIEM,
        trai_nghiem_sources=[
            KeyedSource(
                key_id="t1",
                group=SOURCE_TRAI_NGHIEM,
                label="trial 1",
                source=TraiNghiemSource(AsyncMock()),
            )
        ],
    )
    assert router.has_ocr_keys is False
    with pytest.raises(ViettelAIError, match="Model Hub"):
        await router.ocr_image(FAKE_JPEG_BYTES, doc_model="car_inspection")


@pytest.mark.asyncio
async def test_router_ocr_empty_doc_model_raises():
    router = SourceRouter(
        mode=SOURCE_MODEL_HUB,
        model_hub_sources=[
            KeyedSource(
                key_id="h1",
                group=SOURCE_MODEL_HUB,
                label="hub 1",
                source=ModelHubSource(AsyncMock()),
            )
        ],
    )
    assert router.has_ocr_keys is True
    with pytest.raises(ViettelAIError):
        await router.ocr_image(FAKE_JPEG_BYTES, doc_model="")


# ---------------------------------------------------------------------------
# 3. Service viettel_ai.doc_chu_tu_anh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_service_registered_with_supports_response_only(
    fake_viettel_server, client_session, monkeypatch
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    entry = _make_model_hub_entry()
    hass = FakeHass([entry])

    assert await integration.async_setup_entry(hass, entry) is True
    assert hass.services.has_service(DOMAIN, SERVICE_OCR_IMAGE) is True
    reg = hass.services.get_registration(DOMAIN, SERVICE_OCR_IMAGE)
    assert reg is not None
    assert reg["supports_response"] == SupportsResponse.ONLY

    assert await integration.async_unload_entry(hass, entry) is True
    assert hass.services.has_service(DOMAIN, SERVICE_OCR_IMAGE) is False


@pytest.mark.asyncio
async def test_service_camera_default_document_ocr(
    fake_viettel_server, client_session, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    entry = _make_model_hub_entry()
    hass = FakeHass([entry])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    mock_get_image = AsyncMock(
        return_value=_make_camera_image(FAKE_JPEG_BYTES, "image/jpeg")
    )
    monkeypatch.setattr(ha_camera, "async_get_image", mock_get_image)

    resp = await hass.services.async_call(
        DOMAIN,
        SERVICE_OCR_IMAGE,
        {ATTR_CAMERA_ENTITY_ID: "camera.gate"},
        blocking=True,
        return_response=True,
    )

    assert resp == {
        "trang": [
            "# Trang 1\nBiển số: 30A-123.45",
            "# Trang 2\nHạn đăng kiểm: 2027-06-01",
        ]
    }
    mock_get_image.assert_awaited_once_with(hass, "camera.gate")

    assert len(fake_viettel_server.requests) == 1
    req = fake_viettel_server.requests[0]
    assert req["path"] == "/model-as-a-service/v1/ocr"
    assert OCR_DEFAULT_DOC_TYPE == "dang_kiem"
    assert req["json"]["model"] == OCR_DOC_TYPE_TO_MODEL[OCR_DEFAULT_DOC_TYPE]
    _assert_no_secrets(str(resp), VALID_MODEL_HUB_KEY)
    _assert_no_secrets(caplog.text, VALID_MODEL_HUB_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kieu", "expected_model"),
    [
        *OCR_DOC_TYPE_TO_MODEL.items(),
        ("car_inspection", "car_inspection"),
    ],
)
async def test_service_file_document_ocr_models(
    fake_viettel_server, client_session, monkeypatch, tmp_path, kieu, expected_model
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    img_path = tmp_path / "doc.png"
    img_path.write_bytes(FAKE_PNG_BYTES)

    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(tmp_path)])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    resp = await hass.services.async_call(
        DOMAIN,
        SERVICE_OCR_IMAGE,
        {ATTR_IMAGE_PATH: str(img_path), ATTR_OCR_TYPE: kieu},
        blocking=True,
        return_response=True,
    )

    assert resp == {
        "trang": [
            "# Trang 1\nBiển số: 30A-123.45",
            "# Trang 2\nHạn đăng kiểm: 2027-06-01",
        ]
    }
    assert len(fake_viettel_server.requests) == 1
    req = fake_viettel_server.requests[0]
    assert req["path"] == "/model-as-a-service/v1/ocr"
    expected_b64 = base64.b64encode(FAKE_PNG_BYTES).decode("ascii")
    assert req["json"] == {
        "model": expected_model,
        "document": {
            "type": "image_url",
            "image_url": f"data:image/png;base64,{expected_b64}",
        },
    }
    _assert_no_secrets(str(resp), VALID_MODEL_HUB_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "service_data",
    [
        {},
        {
            ATTR_CAMERA_ENTITY_ID: "camera.gate",
            ATTR_IMAGE_PATH: "/tmp/a.jpg",
        },
        {ATTR_CAMERA_ENTITY_ID: "sensor.front_door"},
        {ATTR_CAMERA_ENTITY_ID: "camera.gate", ATTR_OCR_TYPE: "chung"},
        {ATTR_CAMERA_ENTITY_ID: "camera.gate", ATTR_OCR_TYPE: ""},
        {ATTR_CAMERA_ENTITY_ID: "camera.gate", ATTR_OCR_TYPE: "khong_hop_le"},
        {ATTR_CAMERA_ENTITY_ID: "camera.gate", ATTR_OCR_TYPE: "../evil"},
    ],
)
async def test_service_rejects_invalid_inputs(
    fake_viettel_server, client_session, monkeypatch, service_data
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    entry = _make_model_hub_entry()
    hass = FakeHass([entry])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            service_data,
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_service_rejects_chung_and_invalid_kieu_with_clear_error(
    fake_viettel_server, client_session, monkeypatch
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    entry = _make_model_hub_entry()
    hass = FakeHass([entry])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            {ATTR_CAMERA_ENTITY_ID: "camera.gate", ATTR_OCR_TYPE: "chung"},
            blocking=True,
            return_response=True,
        )

    err_msg = str(exc_info.value)
    assert "chung" in err_msg
    for valid_doc_type in OCR_DOC_TYPE_TO_MODEL:
        assert valid_doc_type in err_msg
    assert fake_viettel_server.requests == []

    for bad_kieu in (None, "", "chung"):
        with pytest.raises(HomeAssistantError) as target_exc:
            integration._resolve_ocr_target(bad_kieu)
        target_msg = str(target_exc.value)
        for valid_doc_type in OCR_DOC_TYPE_TO_MODEL:
            assert valid_doc_type in target_msg


@pytest.mark.asyncio
async def test_service_rejects_trial_only_entry(
    fake_viettel_server, client_session, monkeypatch
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    entry = _make_trial_entry()
    hass = FakeHass([entry])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError, match="Model Hub") as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            {ATTR_CAMERA_ENTITY_ID: "camera.gate"},
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []
    _assert_no_secrets(str(exc_info.value), VALID_TEST_TOKEN)


@pytest.mark.asyncio
async def test_service_blocks_path_outside_allowlist_and_symlink_escape(
    fake_viettel_server, client_session, monkeypatch, tmp_path
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    allowed_dir = tmp_path / "allowed"
    outside_dir = tmp_path / "outside"
    allowed_dir.mkdir()
    outside_dir.mkdir()

    secret_file = outside_dir / "secret.jpg"
    secret_file.write_bytes(FAKE_JPEG_BYTES)

    escape_link = allowed_dir / "escape.jpg"
    os.symlink(secret_file, escape_link)

    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(allowed_dir)])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    for bad_path in (str(secret_file), str(escape_link)):
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_OCR_IMAGE,
                {ATTR_IMAGE_PATH: bad_path},
                blocking=True,
                return_response=True,
            )

    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_service_resizes_real_oversized_png_over_8mib_with_pillow(
    fake_viettel_server, client_session, monkeypatch, tmp_path
):
    # Uncompressed 1750x1750 RGB PNG is ~9.19 MiB (> 8 MiB) and builds rapidly.
    large_png = _make_real_png_bytes(1750, 1750, compress_level=0)
    assert len(large_png) > OCR_MAX_IMAGE_BYTES

    img_path = tmp_path / "large.png"
    img_path.write_bytes(large_png)

    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(tmp_path)])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    resp = await hass.services.async_call(
        DOMAIN,
        SERVICE_OCR_IMAGE,
        {ATTR_IMAGE_PATH: str(img_path), ATTR_OCR_TYPE: "dang_kiem"},
        blocking=True,
        return_response=True,
    )

    assert resp == {
        "trang": [
            "# Trang 1\nBiển số: 30A-123.45",
            "# Trang 2\nHạn đăng kiểm: 2027-06-01",
        ]
    }
    assert len(fake_viettel_server.requests) == 1
    data_url = fake_viettel_server.requests[0]["json"]["document"]["image_url"]
    assert data_url.startswith("data:image/jpeg;base64,")
    encoded = base64.b64decode(data_url.split(",", 1)[1])
    assert encoded.startswith(b"\xff\xd8")
    assert len(encoded) <= OCR_MAX_IMAGE_BYTES


def test_prepare_ocr_image_resizes_with_lowered_max_bytes():
    png_bytes = _make_real_png_bytes(1200, 900, compress_level=0)
    assert len(png_bytes) > 50_000

    out_bytes, out_mime = integration.prepare_ocr_image(
        png_bytes, "image/png", max_bytes=50_000
    )
    assert out_mime == "image/jpeg"
    assert len(out_bytes) <= 50_000
    assert out_bytes.startswith(b"\xff\xd8")


@pytest.mark.asyncio
async def test_service_rejects_image_exceeding_max_raw_bytes(
    fake_viettel_server, client_session, monkeypatch, tmp_path
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    monkeypatch.setattr(integration, "OCR_MAX_RAW_IMAGE_BYTES", 1024)
    monkeypatch.setattr(integration, "OCR_MAX_IMAGE_BYTES", 512)

    img_path = tmp_path / "too_big.jpg"
    img_path.write_bytes(b"\xff\xd8" + b"\x00" * 2048)

    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(tmp_path)])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            {ATTR_IMAGE_PATH: str(img_path)},
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_service_rejects_oversized_image_when_pillow_missing(
    fake_viettel_server, client_session, monkeypatch, tmp_path
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    monkeypatch.setattr(integration, "OCR_MAX_IMAGE_BYTES", 512)
    monkeypatch.setattr(integration, "OCR_MAX_RAW_IMAGE_BYTES", 1024 * 1024)

    img_bytes = _make_real_png_bytes(400, 400, compress_level=0)
    assert len(img_bytes) > 512
    img_path = tmp_path / "needs_pillow.png"
    img_path.write_bytes(img_bytes)

    real_import = builtins.__import__

    def _no_pil_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("No module named 'PIL'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _no_pil_import)

    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(tmp_path)])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError, match="Pillow"):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            {ATTR_IMAGE_PATH: str(img_path)},
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_service_rejects_corrupted_oversized_image(
    fake_viettel_server, client_session, monkeypatch, tmp_path
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    monkeypatch.setattr(integration, "OCR_MAX_IMAGE_BYTES", 512)
    monkeypatch.setattr(integration, "OCR_MAX_RAW_IMAGE_BYTES", 1024 * 1024)

    img_path = tmp_path / "corrupt.jpg"
    img_path.write_bytes(b"NOT_A_VALID_IMAGE_" * 100)

    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(tmp_path)])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            {ATTR_IMAGE_PATH: str(img_path)},
            blocking=True,
            return_response=True,
        )

    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_status", [401, 429])
async def test_service_multi_key_model_hub_failover_and_no_secret_leak(
    fake_viettel_server, client_session, monkeypatch, caplog, fail_status
):
    caplog.set_level(logging.DEBUG)
    fake_viettel_server.valid_tokens = {OCR_TRIAL_TOKEN}
    fake_viettel_server.valid_model_hub_keys = {OCR_HUB_KEY_2}

    async def _ocr_handler(request, _body):
        auth = request.headers.get("Authorization", "")
        if auth == f"Bearer {OCR_HUB_KEY_1}":
            return web.json_response(
                {
                    "error": {
                        "message": (
                            f"Key {OCR_HUB_KEY_1} Bearer {OCR_HUB_KEY_1} "
                            f"failed ({fail_status})"
                        ),
                        "code": "rate_limit_exceeded"
                        if fail_status == 429
                        else "invalid_api_key",
                    }
                },
                status=fail_status,
            )
        return web.json_response(
            fake_viettel_server.model_hub_ocr_payload, status=200
        )

    fake_viettel_server.model_hub_ocr_handler = _ocr_handler
    _patch_clients(monkeypatch, client_session, fake_viettel_server)

    entry = _make_v2_multi_key_entry()
    hass = FakeHass([entry])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    mock_get_image = AsyncMock(
        return_value=_make_camera_image(FAKE_PNG_BYTES, "image/png")
    )
    monkeypatch.setattr(ha_camera, "async_get_image", mock_get_image)

    resp = await hass.services.async_call(
        DOMAIN,
        SERVICE_OCR_IMAGE,
        {
            ATTR_CAMERA_ENTITY_ID: "camera.doc",
            ATTR_OCR_TYPE: "dang_kiem",
            ATTR_ENTRY_ID: entry.entry_id,
        },
        blocking=True,
        return_response=True,
    )

    assert resp == {
        "trang": [
            "# Trang 1\nBiển số: 30A-123.45",
            "# Trang 2\nHạn đăng kiểm: 2027-06-01",
        ]
    }
    assert len(fake_viettel_server.requests) == 2
    assert all(
        r["path"] == "/model-as-a-service/v1/ocr" for r in fake_viettel_server.requests
    )
    assert (
        fake_viettel_server.requests[0]["headers"]["Authorization"]
        == f"Bearer {OCR_HUB_KEY_1}"
    )
    assert (
        fake_viettel_server.requests[1]["headers"]["Authorization"]
        == f"Bearer {OCR_HUB_KEY_2}"
    )
    _assert_no_secrets(str(resp), OCR_TRIAL_TOKEN, OCR_HUB_KEY_1, OCR_HUB_KEY_2)
    _assert_no_secrets(caplog.text, OCR_TRIAL_TOKEN, OCR_HUB_KEY_1, OCR_HUB_KEY_2)


@pytest.mark.asyncio
async def test_service_all_model_hub_keys_fail_redacts_secrets(
    fake_viettel_server, client_session, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    fake_viettel_server.valid_tokens = {OCR_TRIAL_TOKEN}
    fake_viettel_server.valid_model_hub_keys = set()

    async def _ocr_handler(request, _body):
        auth = request.headers.get("Authorization", "")
        return web.json_response(
            {
                "error": {
                    "message": (
                        f"Rejected {auth} {OCR_HUB_KEY_1} {OCR_HUB_KEY_2} "
                        f"{OCR_TRIAL_TOKEN}"
                    ),
                    "code": "invalid_api_key",
                }
            },
            status=401,
        )

    fake_viettel_server.model_hub_ocr_handler = _ocr_handler
    _patch_clients(monkeypatch, client_session, fake_viettel_server)

    entry = _make_v2_multi_key_entry()
    hass = FakeHass([entry])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    mock_get_image = AsyncMock(
        return_value=_make_camera_image(FAKE_JPEG_BYTES, "image/jpeg")
    )
    monkeypatch.setattr(ha_camera, "async_get_image", mock_get_image)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            {ATTR_CAMERA_ENTITY_ID: "camera.doc"},
            blocking=True,
            return_response=True,
        )

    _assert_no_secrets(
        str(exc_info.value), OCR_TRIAL_TOKEN, OCR_HUB_KEY_1, OCR_HUB_KEY_2
    )
    _assert_no_secrets(caplog.text, OCR_TRIAL_TOKEN, OCR_HUB_KEY_1, OCR_HUB_KEY_2)


@pytest.mark.asyncio
async def test_ocr_document_missing_pages_log_omits_raw_json_field_names(
    fake_viettel_server, client_session, caplog
):
    async def _handler(_request, _body):
        return web.json_response(
            {"SECRET_ECHO_KEY_XYZ": "val", "raw_internal_field": 123},
            status=200,
        )

    fake_viettel_server.model_hub_ocr_handler = _handler
    client = ModelHubClient(
        client_session,
        VALID_MODEL_HUB_KEY,
        base_url=fake_viettel_server.model_hub_base_url,
    )

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ViettelAIAPIError):
            await client.async_ocr_document(FAKE_JPEG_BYTES, model="car_inspection")

    assert "dict(fields=2)" in caplog.text
    assert "SECRET_ECHO_KEY_XYZ" not in caplog.text
    assert "raw_internal_field" not in caplog.text
    assert "val" not in caplog.text


@pytest.mark.asyncio
async def test_service_ocr_encodes_payload_in_executor_job_and_posts_bytes(
    fake_viettel_server, client_session, monkeypatch, tmp_path
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
    img_path = tmp_path / "doc.jpg"
    img_path.write_bytes(FAKE_JPEG_BYTES)

    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(tmp_path)])

    executor_targets: list[object] = []
    real_executor_job = hass.async_add_executor_job

    async def _spy_executor_job(target, *args):
        executor_targets.append(target)
        return await real_executor_job(target, *args)

    monkeypatch.setattr(hass, "async_add_executor_job", _spy_executor_job)

    ocr_post_calls: list[dict[str, object]] = []
    real_post = client_session.post

    def _spy_post(url, *args, **kwargs):
        if "/ocr" in str(url):
            ocr_post_calls.append(dict(kwargs))
        return real_post(url, *args, **kwargs)

    monkeypatch.setattr(client_session, "post", _spy_post)

    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    resp = await hass.services.async_call(
        DOMAIN,
        SERVICE_OCR_IMAGE,
        {ATTR_IMAGE_PATH: str(img_path)},
        blocking=True,
        return_response=True,
    )

    assert resp == {
        "trang": [
            "# Trang 1\nBiển số: 30A-123.45",
            "# Trang 2\nHạn đăng kiểm: 2027-06-01",
        ]
    }
    target_names = [getattr(t, "__name__", None) for t in executor_targets]
    assert "_encode_ocr_document_payload" in target_names

    assert len(ocr_post_calls) == 1
    post_kwargs = ocr_post_calls[0]
    assert isinstance(post_kwargs.get("data"), bytes)
    assert "json" not in post_kwargs
    headers = post_kwargs.get("headers") or {}
    lower_headers = {str(k).lower(): str(v) for k, v in headers.items()}
    assert lower_headers.get("content-type") == "application/json"


@pytest.mark.asyncio
async def test_service_blocks_toctou_parent_dir_symlink_swap(
    fake_viettel_server, client_session, monkeypatch, tmp_path
):
    _patch_clients(monkeypatch, client_session, fake_viettel_server)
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

    entry = _make_model_hub_entry()
    hass = FakeHass([entry], allowed_paths=[str(allowed_dir)])
    assert await integration.async_setup_entry(hass, entry) is True
    fake_viettel_server.requests.clear()

    sent_payloads: list[bytes] = []
    real_post = client_session.post

    def _spy_post(url, *args, **kwargs):
        data = kwargs.get("data")
        if isinstance(data, (bytes, bytearray)):
            sent_payloads.append(bytes(data))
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
            SERVICE_OCR_IMAGE,
            {ATTR_IMAGE_PATH: str(allowed_file)},
            blocking=True,
            return_response=True,
        )

    assert swapped["done"] is True
    assert fake_viettel_server.requests == []
    assert sent_payloads == []
    assert secret_bytes not in b"".join(sent_payloads)
    assert base64.b64encode(secret_bytes) not in b"".join(sent_payloads)
