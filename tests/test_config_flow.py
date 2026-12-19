"""Tests for Viettel AI config flow, options flow, and integration lifecycle."""
from __future__ import annotations

import hashlib
import logging
from types import SimpleNamespace

from aiohttp import web
from homeassistant import config_entries
from homeassistant.const import Platform
from homeassistant.helpers import selector
import pytest

import custom_components.viettel_ai as integration
from custom_components.viettel_ai.api import (
    ViettelAIClient,
    ViettelAIConnectionError,
)
from custom_components.viettel_ai import config_flow
from custom_components.viettel_ai.const import (
    CONF_FORMAT,
    CONF_SPEED,
    CONF_TOKEN,
    CONF_VOICE,
    CONF_WITHOUT_FILTER,
    DEFAULT_FORMAT,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    DEFAULT_VOICES,
    DEFAULT_WITHOUT_FILTER,
    DOMAIN,
    FORMAT_MP3,
    FORMAT_WAV,
    MAX_SPEED,
    MIN_SPEED,
    VALIDATION_TEXT,
)

from .conftest import FakeConfigEntry, FakeHass, VALID_TEST_TOKEN


def _make_config_flow(hass: FakeHass) -> config_flow.ViettelAIConfigFlow:
    if not hasattr(hass.config_entries, "flow"):
        hass.config_entries.flow = SimpleNamespace(  # type: ignore[attr-defined]
            async_progress_by_handler=lambda *args, **kwargs: []
        )
    flow = config_flow.ViettelAIConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "test-flow-001"
    flow.context = {"source": config_entries.SOURCE_USER}
    return flow


def _patch_client_to_server(monkeypatch, module, client_session, base_url: str) -> None:
    monkeypatch.setattr(module, "async_get_clientsession", lambda hass: client_session)
    monkeypatch.setattr(
        module,
        "ViettelAIClient",
        lambda session, token: ViettelAIClient(session, token, base_url=base_url),
    )


def _extract_selector_options(schema) -> list[dict[str, str]]:
    for key in schema.schema:
        if str(key) == CONF_VOICE:
            field_selector = schema.schema[key]
            assert isinstance(field_selector, selector.SelectSelector)
            return field_selector.config["options"]
    raise AssertionError(f"Field {CONF_VOICE!r} not found in schema")


@pytest.mark.asyncio
async def test_config_flow_show_form():
    hass = FakeHass()
    flow = _make_config_flow(hass)

    result = await flow.async_step_user(None)

    assert result["type"] == "form"
    assert result["step_id"] == "user"
    schema = result["data_schema"]
    token_selector = schema.schema[CONF_TOKEN]
    assert isinstance(token_selector, selector.TextSelector)
    assert token_selector.config["type"] == selector.TextSelectorType.PASSWORD


@pytest.mark.asyncio
async def test_config_flow_valid_token_creates_entry(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    hass = FakeHass()
    _patch_client_to_server(
        monkeypatch, config_flow, client_session, fake_viettel_server.base_url
    )
    flow = _make_config_flow(hass)

    result = await flow.async_step_user({CONF_TOKEN: VALID_TEST_TOKEN})

    assert result["type"] == "create_entry"
    assert result["data"] == {CONF_TOKEN: VALID_TEST_TOKEN}
    assert result["options"] == {
        CONF_VOICE: DEFAULT_VOICE,
        CONF_SPEED: DEFAULT_SPEED,
        CONF_FORMAT: DEFAULT_FORMAT,
        CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
    }
    expected_uid = hashlib.sha256(VALID_TEST_TOKEN.encode("utf-8")).hexdigest()[:16]
    assert flow.unique_id == expected_uid
    assert VALID_TEST_TOKEN not in flow.unique_id

    assert len(fake_viettel_server.requests) == 1
    req = fake_viettel_server.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/tts/speech_synthesis"
    assert req["json"]["text"] == VALIDATION_TEXT
    assert req["json"]["token"] == VALID_TEST_TOKEN
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_token", ["", "   "])
async def test_config_flow_empty_token(
    monkeypatch, fake_viettel_server, client_session, bad_token
):
    hass = FakeHass()
    _patch_client_to_server(
        monkeypatch, config_flow, client_session, fake_viettel_server.base_url
    )
    flow = _make_config_flow(hass)

    result = await flow.async_step_user({CONF_TOKEN: bad_token})

    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_auth"}
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_config_flow_auth_error_statuses(
    monkeypatch, fake_viettel_server, client_session, caplog, status
):
    caplog.set_level(logging.DEBUG)

    async def _auth_fail(request, body):
        return web.json_response(
            {
                "code": status,
                "vi_message": f"Từ chối token {body.get('token')}",
            },
            status=status,
        )

    fake_viettel_server.tts_handler = _auth_fail
    hass = FakeHass()
    _patch_client_to_server(
        monkeypatch, config_flow, client_session, fake_viettel_server.base_url
    )
    flow = _make_config_flow(hass)

    result = await flow.async_step_user({CONF_TOKEN: VALID_TEST_TOKEN})

    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_auth"}
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_config_flow_cannot_connect(monkeypatch, client_session, caplog):
    caplog.set_level(logging.DEBUG)

    class _FailingClient:
        def __init__(self, session, token):
            self._token = token

        async def async_validate_token(self):
            raise ViettelAIConnectionError(f"network down for {self._token}")

    monkeypatch.setattr(config_flow, "async_get_clientsession", lambda hass: client_session)
    monkeypatch.setattr(config_flow, "ViettelAIClient", _FailingClient)

    hass = FakeHass()
    flow = _make_config_flow(hass)

    result = await flow.async_step_user({CONF_TOKEN: VALID_TEST_TOKEN})

    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_config_flow_server_500_unknown(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)

    async def _server_error(request, body):
        return web.json_response(
            {
                "code": 500,
                "message": f"Internal error for {body.get('token')}",
            },
            status=500,
        )

    fake_viettel_server.tts_handler = _server_error
    hass = FakeHass()
    _patch_client_to_server(
        monkeypatch, config_flow, client_session, fake_viettel_server.base_url
    )
    flow = _make_config_flow(hass)

    result = await flow.async_step_user({CONF_TOKEN: VALID_TEST_TOKEN})

    assert result["type"] == "form"
    assert result["errors"] == {"base": "unknown"}
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_options_flow_form_uses_runtime_voices_and_fallback():
    entry = FakeConfigEntry(
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={
            CONF_VOICE: "hcm-diemmy",
            CONF_SPEED: 1.1,
            CONF_FORMAT: FORMAT_WAV,
            CONF_WITHOUT_FILTER: True,
        },
    )
    options_flow = config_flow.ViettelAIConfigFlow.async_get_options_flow(entry)
    assert isinstance(options_flow, config_flow.ViettelAIOptionsFlow)

    hass = FakeHass([entry])
    options_flow.hass = hass
    options_flow.handler = entry.entry_id

    # Fallback to DEFAULT_VOICES when runtime data is absent
    fallback_result = await options_flow.async_step_init(None)
    assert fallback_result["type"] == "form"
    assert fallback_result["step_id"] == "init"
    fallback_options = _extract_selector_options(fallback_result["data_schema"])
    assert [(o["value"], o["label"]) for o in fallback_options] == list(DEFAULT_VOICES)

    # Uses runtime.voices when available
    custom_voices = [("custom-a", "Giọng A"), ("custom-b", "Giọng B")]
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = integration.ViettelAIRuntimeData(
        client=None,  # type: ignore[arg-type]
        voices=custom_voices,
    )
    runtime_result = await options_flow.async_step_init(None)
    assert runtime_result["type"] == "form"
    runtime_options = _extract_selector_options(runtime_result["data_schema"])
    assert [(o["value"], o["label"]) for o in runtime_options] == custom_voices


@pytest.mark.asyncio
async def test_options_flow_submit_valid_and_normalized_values():
    entry = FakeConfigEntry(
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: FORMAT_MP3,
            CONF_WITHOUT_FILTER: False,
        },
    )
    hass = FakeHass([entry])
    options_flow = config_flow.ViettelAIConfigFlow.async_get_options_flow(entry)
    options_flow.hass = hass
    options_flow.handler = entry.entry_id

    valid_result = await options_flow.async_step_init(
        {
            CONF_VOICE: "hcm-diemmy",
            CONF_SPEED: 1.1,
            CONF_FORMAT: FORMAT_WAV,
            CONF_WITHOUT_FILTER: True,
        }
    )
    assert valid_result["type"] == "create_entry"
    assert valid_result["data"] == {
        CONF_VOICE: "hcm-diemmy",
        CONF_SPEED: 1.1,
        CONF_FORMAT: FORMAT_WAV,
        CONF_WITHOUT_FILTER: True,
    }

    high_speed = await options_flow.async_step_init(
        {
            CONF_VOICE: "hn-quynhanh",
            CONF_SPEED: 2.5,
            CONF_FORMAT: "ogg",
            CONF_WITHOUT_FILTER: False,
        }
    )
    assert high_speed["data"] == {
        CONF_VOICE: "hn-quynhanh",
        CONF_SPEED: MAX_SPEED,
        CONF_FORMAT: DEFAULT_FORMAT,
        CONF_WITHOUT_FILTER: False,
    }

    low_speed = await options_flow.async_step_init(
        {
            CONF_VOICE: "hn-quynhanh",
            CONF_SPEED: 0.2,
            CONF_FORMAT: "INVALID",
            CONF_WITHOUT_FILTER: True,
        }
    )
    assert low_speed["data"][CONF_SPEED] == MIN_SPEED
    assert low_speed["data"][CONF_FORMAT] == DEFAULT_FORMAT

    bool_speed = await options_flow.async_step_init(
        {
            CONF_VOICE: "hn-quynhanh",
            CONF_SPEED: True,
            CONF_FORMAT: FORMAT_MP3,
            CONF_WITHOUT_FILTER: False,
        }
    )
    assert bool_speed["data"][CONF_SPEED] == DEFAULT_SPEED


@pytest.mark.asyncio
async def test_integration_setup_and_unload_lifecycle(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entry = FakeConfigEntry(
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        },
    )
    hass = FakeHass([entry])
    _patch_client_to_server(
        monkeypatch, integration, client_session, fake_viettel_server.base_url
    )

    assert await integration.async_setup_entry(hass, entry) is True

    assert any(
        req["method"] == "GET" and req["path"] == "/tts/voices"
        for req in fake_viettel_server.requests
    )
    runtime = hass.data[DOMAIN][entry.entry_id]
    assert isinstance(runtime, integration.ViettelAIRuntimeData)
    assert isinstance(runtime.client, ViettelAIClient)
    assert runtime.voices == [
        ("hn-quynhanh", "Quỳnh Anh — Nữ miền Bắc"),
        ("hcm-diemmy", "Diễm My — Nữ miền Nam"),
    ]
    assert len(entry.update_listeners) == 1
    assert len(entry.unload_callbacks) == 1
    hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
        entry, [Platform.TTS, Platform.STT]
    )

    # Trigger update listener -> reloads entry
    await entry.update_listeners[0](hass, entry)
    hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)

    assert await integration.async_unload_entry(hass, entry) is True
    hass.config_entries.async_unload_platforms.assert_awaited_once_with(
        entry, [Platform.TTS, Platform.STT]
    )
    assert entry.entry_id not in hass.data[DOMAIN]
    assert VALID_TEST_TOKEN not in caplog.text
