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
from custom_components.viettel_ai import config_flow
from custom_components.viettel_ai.api import (
    ModelHubClient,
    ViettelAIClient,
    ViettelAIConnectionError,
)
from custom_components.viettel_ai.const import (
    CONF_FORMAT,
    CONF_MODEL_HUB_API_KEY,
    CONF_SOURCE_MODE,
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
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
    VALIDATION_TEXT,
)
from custom_components.viettel_ai.providers import SourceRouter

from .conftest import (
    FakeConfigEntry,
    FakeHass,
    VALID_MODEL_HUB_KEY,
    VALID_TEST_TOKEN,
)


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


def _patch_clients_to_server(
    monkeypatch, module, client_session, fake_server
) -> None:
    monkeypatch.setattr(module, "async_get_clientsession", lambda hass: client_session)
    monkeypatch.setattr(
        module,
        "ViettelAIClient",
        lambda session, token: ViettelAIClient(
            session, token, base_url=fake_server.base_url
        ),
    )
    monkeypatch.setattr(
        module,
        "ModelHubClient",
        lambda session, api_key: ModelHubClient(
            session, api_key, base_url=fake_server.model_hub_base_url
        ),
    )


def _get_field_selector(schema, field_name: str):
    for key in schema.schema:
        if str(key) == field_name:
            return schema.schema[key]
    raise AssertionError(f"Field {field_name!r} not found in schema")


def _extract_selector_options(schema, field_name: str = CONF_VOICE) -> list[dict[str, str]]:
    field_selector = _get_field_selector(schema, field_name)
    assert isinstance(field_selector, selector.SelectSelector)
    return field_selector.config["options"]


@pytest.mark.asyncio
async def test_config_flow_show_form():
    hass = FakeHass()
    flow = _make_config_flow(hass)

    result = await flow.async_step_user(None)

    assert result["type"] == "form"
    assert result["step_id"] == "user"
    schema = result["data_schema"]

    token_selector = _get_field_selector(schema, CONF_TOKEN)
    assert isinstance(token_selector, selector.TextSelector)
    assert token_selector.config["type"] == selector.TextSelectorType.PASSWORD

    mh_selector = _get_field_selector(schema, CONF_MODEL_HUB_API_KEY)
    assert isinstance(mh_selector, selector.TextSelector)
    assert mh_selector.config["type"] == selector.TextSelectorType.PASSWORD

    mode_selector = _get_field_selector(schema, CONF_SOURCE_MODE)
    assert isinstance(mode_selector, selector.SelectSelector)
    mode_values = [o["value"] for o in mode_selector.config["options"]]
    assert set(mode_values) == {
        SOURCE_TRAI_NGHIEM_TRUOC,
        SOURCE_TRAI_NGHIEM,
        SOURCE_MODEL_HUB,
    }


@pytest.mark.asyncio
async def test_config_flow_valid_token_creates_entry(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    result = await flow.async_step_user({CONF_TOKEN: VALID_TEST_TOKEN})

    assert result["type"] == "create_entry"
    assert result["data"] == {CONF_TOKEN: VALID_TEST_TOKEN}
    assert result["options"] == {
        CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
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
async def test_config_flow_model_hub_only_creates_entry(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    result = await flow.async_step_user(
        {CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY}
    )

    assert result["type"] == "create_entry"
    assert result["data"] == {CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY}
    assert result["options"][CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    assert VALID_MODEL_HUB_KEY not in flow.unique_id
    expected_uid = hashlib.sha256(
        f"mh:{VALID_MODEL_HUB_KEY}".encode("utf-8")
    ).hexdigest()[:16]
    assert flow.unique_id == expected_uid

    assert len(fake_viettel_server.requests) == 1
    req = fake_viettel_server.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/model-as-a-service/v1/audio/speech"
    assert req["headers"]["Authorization"] == f"Bearer {VALID_MODEL_HUB_KEY}"
    assert req["json"]["input"] == VALIDATION_TEXT
    assert VALID_MODEL_HUB_KEY not in caplog.text


@pytest.mark.asyncio
async def test_config_flow_both_keys_validates_both_and_defaults_failover(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    result = await flow.async_step_user(
        {
            CONF_TOKEN: VALID_TEST_TOKEN,
            CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
        }
    )

    assert result["type"] == "create_entry"
    assert result["data"] == {
        CONF_TOKEN: VALID_TEST_TOKEN,
        CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
    }
    assert result["options"][CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM_TRUOC
    assert VALID_TEST_TOKEN not in flow.unique_id
    assert VALID_MODEL_HUB_KEY not in flow.unique_id

    paths = [r["path"] for r in fake_viettel_server.requests]
    assert paths == ["/tts/speech_synthesis", "/model-as-a-service/v1/audio/speech"]
    assert VALID_TEST_TOKEN not in caplog.text
    assert VALID_MODEL_HUB_KEY not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_input",
    [
        {},
        {CONF_TOKEN: "", CONF_MODEL_HUB_API_KEY: ""},
        {CONF_TOKEN: "   ", CONF_MODEL_HUB_API_KEY: "   "},
    ],
)
async def test_config_flow_empty_credentials(
    monkeypatch, fake_viettel_server, client_session, user_input
):
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    result = await flow.async_step_user(user_input)

    assert result["type"] == "form"
    assert result["errors"] == {"base": "no_api_key"}
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_input",
    [
        {
            CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
        },
        {
            CONF_TOKEN: VALID_TEST_TOKEN,
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
        },
    ],
)
async def test_config_flow_source_not_configured(
    monkeypatch, fake_viettel_server, client_session, user_input
):
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    result = await flow.async_step_user(user_input)

    assert result["type"] == "form"
    assert result["errors"][CONF_SOURCE_MODE] == "source_not_configured"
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
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    result = await flow.async_step_user({CONF_TOKEN: VALID_TEST_TOKEN})

    assert result["type"] == "form"
    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "err_code", "err_type", "expected_error"),
    [
        (401, "invalid_api_key", "authentication_error", "invalid_auth"),
        (429, "rate_limit_exceeded", "rate_limit_error", "quota_exceeded"),
    ],
)
async def test_config_flow_model_hub_auth_and_quota_errors(
    monkeypatch,
    fake_viettel_server,
    client_session,
    caplog,
    status,
    err_code,
    err_type,
    expected_error,
):
    caplog.set_level(logging.DEBUG)

    async def _mh_fail(request, body):
        return web.json_response(
            {
                "error": {
                    "message": f"Model Hub error for {VALID_MODEL_HUB_KEY}",
                    "type": err_type,
                    "code": err_code,
                }
            },
            status=status,
        )

    fake_viettel_server.model_hub_tts_handler = _mh_fail
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    result = await flow.async_step_user(
        {CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY}
    )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_MODEL_HUB_API_KEY: expected_error}
    assert VALID_MODEL_HUB_KEY not in caplog.text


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
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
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
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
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
        router=SourceRouter(mode=SOURCE_TRAI_NGHIEM),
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
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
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
        CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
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
        CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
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
async def test_options_flow_add_model_hub_key_validates_only_new_key(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entry = FakeConfigEntry(
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        },
    )
    hass = FakeHass([entry])
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    options_flow = config_flow.ViettelAIConfigFlow.async_get_options_flow(entry)
    options_flow.hass = hass
    options_flow.handler = entry.entry_id

    result = await options_flow.async_step_init(
        {
            CONF_TOKEN: VALID_TEST_TOKEN,
            CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        }
    )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_MODEL_HUB_API_KEY] == VALID_MODEL_HUB_KEY
    assert result["data"][CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM_TRUOC
    # Only Model Hub validation call should happen; Trải nghiệm token was unchanged
    assert [r["path"] for r in fake_viettel_server.requests] == [
        "/model-as-a-service/v1/audio/speech"
    ]
    assert VALID_TEST_TOKEN not in caplog.text
    assert VALID_MODEL_HUB_KEY not in caplog.text


@pytest.mark.asyncio
async def test_options_flow_unchanged_keys_skip_api_and_clear_both_errors(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entry = FakeConfigEntry(
        data={
            CONF_TOKEN: VALID_TEST_TOKEN,
            CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
        },
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        },
    )
    hass = FakeHass([entry])
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    options_flow = config_flow.ViettelAIConfigFlow.async_get_options_flow(entry)
    options_flow.hass = hass
    options_flow.handler = entry.entry_id

    # Keeping both keys unchanged -> NO API calls, mode switch valid
    unchanged_result = await options_flow.async_step_init(
        {
            CONF_TOKEN: VALID_TEST_TOKEN,
            CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        }
    )
    assert unchanged_result["type"] == "create_entry"
    assert unchanged_result["data"][CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    assert fake_viettel_server.requests == []

    # Switching to unconfigured source -> source_not_configured error
    invalid_mode = await options_flow.async_step_init(
        {
            CONF_TOKEN: "",
            CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        }
    )
    assert invalid_mode["type"] == "form"
    assert invalid_mode["errors"][CONF_SOURCE_MODE] == "source_not_configured"
    assert fake_viettel_server.requests == []

    # Clearing both keys -> base no_api_key error
    cleared_result = await options_flow.async_step_init(
        {
            CONF_TOKEN: "",
            CONF_MODEL_HUB_API_KEY: "",
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        }
    )
    assert cleared_result["type"] == "form"
    assert cleared_result["errors"]["base"] == "no_api_key"
    assert fake_viettel_server.requests == []
    assert VALID_TEST_TOKEN not in caplog.text
    assert VALID_MODEL_HUB_KEY not in caplog.text


@pytest.mark.asyncio
async def test_integration_setup_and_unload_lifecycle(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entry = FakeConfigEntry(
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        },
    )
    hass = FakeHass([entry])
    _patch_clients_to_server(monkeypatch, integration, client_session, fake_viettel_server)

    assert await integration.async_setup_entry(hass, entry) is True

    assert any(
        req["method"] == "GET" and req["path"] == "/tts/voices"
        for req in fake_viettel_server.requests
    )
    runtime = hass.data[DOMAIN][entry.entry_id]
    assert isinstance(runtime, integration.ViettelAIRuntimeData)
    assert isinstance(runtime.router, SourceRouter)
    assert isinstance(runtime.trai_nghiem_client, ViettelAIClient)
    assert runtime.voices == [
        ("hn-quynhanh", "Quỳnh Anh — Nữ miền Bắc"),
        ("hcm-diemmy", "Diễm My — Nữ miền Nam"),
    ]
    assert len(entry.update_listeners) == 1
    assert len(entry.unload_callbacks) == 1
    hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
        entry, [Platform.TTS, Platform.STT, Platform.SENSOR]
    )

    # Trigger update listener -> reloads entry
    await entry.update_listeners[0](hass, entry)
    hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)

    assert await integration.async_unload_entry(hass, entry) is True
    hass.config_entries.async_unload_platforms.assert_awaited_once_with(
        entry, [Platform.TTS, Platform.STT, Platform.SENSOR]
    )
    assert entry.entry_id not in hass.data[DOMAIN]
    assert VALID_TEST_TOKEN not in caplog.text
