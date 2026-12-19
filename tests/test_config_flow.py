"""Tests for Viettel AI v2 multi-key config flow, options flow, migration, and lifecycle."""
from __future__ import annotations

import hashlib
import json
import logging
from types import SimpleNamespace
from typing import Any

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
    CONF_ADD_ANOTHER,
    CONF_FORMAT,
    CONF_KEY_ENABLED,
    CONF_KEY_ID,
    CONF_KEY_LABEL,
    CONF_KEY_TYPE,
    CONF_KEY_VALUE,
    CONF_MODEL_HUB_API_KEY,
    CONF_MODEL_HUB_KEYS,
    CONF_MOVE_DIRECTION,
    CONF_SOURCE_MODE,
    CONF_SPEED,
    CONF_TOKEN,
    CONF_TRAI_NGHIEM_KEYS,
    CONF_VOICE,
    CONF_WITHOUT_FILTER,
    CONFIG_ENTRY_VERSION,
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
from custom_components.viettel_ai.providers import (
    SourceRouter,
    compute_key_id,
    mask_secret,
)

from .conftest import (
    FakeConfigEntriesManager,
    FakeConfigEntry,
    FakeHass,
    VALID_MODEL_HUB_KEY,
    VALID_TEST_TOKEN,
)

TRIAL_TOKEN_2 = "TEST_SECRET_TOKEN_SECOND_99999"
TRIAL_TOKEN_3 = "TEST_SECRET_TOKEN_THIRD_88888"
LEGACY_TOKEN_OVERRIDE = "TEST_SECRET_LEGACY_OVERRIDE_11111"
LEGACY_MH_OVERRIDE = "TEST_SECRET_LEGACY_MH_OVERRIDE_22222"


def _make_key_dict(
    group: str,
    key: str,
    label: str = "",
    enabled: bool = True,
) -> dict[str, Any]:
    return {
        CONF_KEY_ID: compute_key_id(group, key),
        CONF_KEY_VALUE: key,
        CONF_KEY_LABEL: label,
        CONF_KEY_ENABLED: enabled,
    }


def _make_v2_entry(
    *,
    trial_keys: list[dict[str, Any]] | None = None,
    mh_keys: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
    entry_id: str = "entry-viettel-v2",
) -> FakeConfigEntry:
    default_options: dict[str, Any] = {
        CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
        CONF_VOICE: DEFAULT_VOICE,
        CONF_SPEED: DEFAULT_SPEED,
        CONF_FORMAT: DEFAULT_FORMAT,
        CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
    }
    if options is not None:
        default_options.update(options)
    return FakeConfigEntry(
        entry_id=entry_id,
        version=CONFIG_ENTRY_VERSION,
        data={
            CONF_TRAI_NGHIEM_KEYS: list(trial_keys or []),
            CONF_MODEL_HUB_KEYS: list(mh_keys or []),
        },
        options=default_options,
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


def _make_options_flow(
    hass: FakeHass, entry: FakeConfigEntry
) -> config_flow.ViettelAIOptionsFlow:
    options_flow = config_flow.ViettelAIConfigFlow.async_get_options_flow(entry)
    assert isinstance(options_flow, config_flow.ViettelAIOptionsFlow)
    options_flow.hass = hass
    options_flow.handler = entry.entry_id
    return options_flow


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


def _extract_selector_options(schema, field_name: str) -> list[dict[str, str]]:
    field_selector = _get_field_selector(schema, field_name)
    assert isinstance(field_selector, selector.SelectSelector)
    return field_selector.config["options"]


def _expected_unique_id(trial_keys: list[str], mh_keys: list[str]) -> str:
    payload = [
        (SOURCE_TRAI_NGHIEM, sorted(k.strip() for k in trial_keys if k.strip())),
        (SOURCE_MODEL_HUB, sorted(k.strip() for k in mh_keys if k.strip())),
    ]
    seed = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _assert_no_secrets(text: str, *secrets: str) -> None:
    for secret in secrets:
        assert secret not in text


# ---------------------------------------------------------------------------
# 1. Multi-step ConfigFlow (ViettelAIConfigFlow)
# ---------------------------------------------------------------------------


def test_config_flow_version_is_v2():
    assert config_flow.ViettelAIConfigFlow.VERSION == CONFIG_ENTRY_VERSION == 2


@pytest.mark.asyncio
async def test_config_flow_step_user_and_add_key_selectors():
    hass = FakeHass()
    flow = _make_config_flow(hass)

    user_result = await flow.async_step_user(None)
    assert user_result["type"] == "form"
    assert user_result["step_id"] == "user"
    key_type_opts = _extract_selector_options(user_result["data_schema"], CONF_KEY_TYPE)
    assert [o["value"] for o in key_type_opts] == [
        SOURCE_TRAI_NGHIEM,
        SOURCE_MODEL_HUB,
    ]

    add_result = await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    assert add_result["type"] == "form"
    assert add_result["step_id"] == "add_key"

    key_val_sel = _get_field_selector(add_result["data_schema"], CONF_KEY_VALUE)
    assert isinstance(key_val_sel, selector.TextSelector)
    assert key_val_sel.config["type"] == selector.TextSelectorType.PASSWORD

    label_sel = _get_field_selector(add_result["data_schema"], CONF_KEY_LABEL)
    assert isinstance(label_sel, selector.TextSelector)
    assert label_sel.config["type"] == selector.TextSelectorType.TEXT


@pytest.mark.asyncio
async def test_config_flow_single_trial_key_creates_v2_entry(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    # Step 1: user -> pick Trải nghiệm
    step_add = await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    assert step_add["type"] == "form"
    assert step_add["step_id"] == "add_key"

    # Step 2: add_key -> validates via short TTS, advances to more
    step_more = await flow.async_step_add_key(
        {CONF_KEY_VALUE: VALID_TEST_TOKEN, CONF_KEY_LABEL: "acc chính"}
    )
    assert step_more["type"] == "form"
    assert step_more["step_id"] == "more"
    summary = step_more["description_placeholders"]["keys_summary"]
    assert mask_secret(VALID_TEST_TOKEN) in summary
    assert "acc chính" in summary
    _assert_no_secrets(summary, VALID_TEST_TOKEN)

    assert len(fake_viettel_server.requests) == 1
    req = fake_viettel_server.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/tts/speech_synthesis"
    assert req["json"]["text"] == VALIDATION_TEXT
    assert req["json"]["token"] == VALID_TEST_TOKEN

    # Step 3: more -> add_another=False -> create v2 entry
    created = await flow.async_step_more(
        {CONF_ADD_ANOTHER: False, CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM}
    )
    assert created["type"] == "create_entry"
    assert created["data"] == {
        CONF_TRAI_NGHIEM_KEYS: [
            _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "acc chính", True)
        ],
        CONF_MODEL_HUB_KEYS: [],
    }
    assert created["options"] == {
        CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
        CONF_VOICE: DEFAULT_VOICE,
        CONF_SPEED: DEFAULT_SPEED,
        CONF_FORMAT: DEFAULT_FORMAT,
        CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
    }
    expected_uid = _expected_unique_id([VALID_TEST_TOKEN], [])
    assert flow.unique_id == expected_uid
    assert len(flow.unique_id) == 16
    int(flow.unique_id, 16)
    _assert_no_secrets(flow.unique_id, VALID_TEST_TOKEN)
    _assert_no_secrets(caplog.text, VALID_TEST_TOKEN)


@pytest.mark.asyncio
async def test_config_flow_multiple_keys_loop_preserves_order_and_hides_secrets(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    fake_viettel_server.valid_tokens = {VALID_TEST_TOKEN, TRIAL_TOKEN_2}
    fake_viettel_server.valid_model_hub_keys = {VALID_MODEL_HUB_KEY}
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    # Key 1: Trải nghiệm #1
    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    more_1 = await flow.async_step_add_key(
        {CONF_KEY_VALUE: VALID_TEST_TOKEN, CONF_KEY_LABEL: "Acc 1"}
    )
    assert more_1["step_id"] == "more"
    assert mask_secret(VALID_TEST_TOKEN) in more_1["description_placeholders"]["keys_summary"]
    _assert_no_secrets(more_1["description_placeholders"]["keys_summary"], VALID_TEST_TOKEN)

    # Loop back -> Key 2: Trải nghiệm #2
    user_2 = await flow.async_step_more({CONF_ADD_ANOTHER: True})
    assert user_2["step_id"] == "user"
    add_2 = await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    assert add_2["step_id"] == "add_key"
    more_2 = await flow.async_step_add_key(
        {CONF_KEY_VALUE: TRIAL_TOKEN_2, CONF_KEY_LABEL: "Acc 2"}
    )
    assert more_2["step_id"] == "more"
    summary_2 = more_2["description_placeholders"]["keys_summary"]
    assert mask_secret(VALID_TEST_TOKEN) in summary_2
    assert mask_secret(TRIAL_TOKEN_2) in summary_2
    _assert_no_secrets(summary_2, VALID_TEST_TOKEN, TRIAL_TOKEN_2)

    # Loop back -> Key 3: Model Hub #1
    user_3 = await flow.async_step_more({CONF_ADD_ANOTHER: True})
    assert user_3["step_id"] == "user"
    add_3 = await flow.async_step_user({CONF_KEY_TYPE: SOURCE_MODEL_HUB})
    assert add_3["step_id"] == "add_key"
    more_3 = await flow.async_step_add_key(
        {CONF_KEY_VALUE: VALID_MODEL_HUB_KEY, CONF_KEY_LABEL: "Hub chính"}
    )
    assert more_3["step_id"] == "more"
    summary_3 = more_3["description_placeholders"]["keys_summary"]
    for secret in (VALID_TEST_TOKEN, TRIAL_TOKEN_2, VALID_MODEL_HUB_KEY):
        assert mask_secret(secret) in summary_3
    _assert_no_secrets(summary_3, VALID_TEST_TOKEN, TRIAL_TOKEN_2, VALID_MODEL_HUB_KEY)

    # Finish -> defaults to SOURCE_TRAI_NGHIEM_TRUOC
    created = await flow.async_step_more(
        {CONF_ADD_ANOTHER: False, CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC}
    )
    assert created["type"] == "create_entry"
    assert created["options"][CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM_TRUOC
    assert created["data"] == {
        CONF_TRAI_NGHIEM_KEYS: [
            _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Acc 1", True),
            _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_TOKEN_2, "Acc 2", True),
        ],
        CONF_MODEL_HUB_KEYS: [
            _make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "Hub chính", True),
        ],
    }

    expected_uid = _expected_unique_id(
        [VALID_TEST_TOKEN, TRIAL_TOKEN_2], [VALID_MODEL_HUB_KEY]
    )
    assert flow.unique_id == expected_uid
    assert len(flow.unique_id) == 16
    int(flow.unique_id, 16)
    _assert_no_secrets(
        flow.unique_id, VALID_TEST_TOKEN, TRIAL_TOKEN_2, VALID_MODEL_HUB_KEY
    )
    _assert_no_secrets(
        caplog.text, VALID_TEST_TOKEN, TRIAL_TOKEN_2, VALID_MODEL_HUB_KEY
    )
    assert [r["path"] for r in fake_viettel_server.requests] == [
        "/tts/speech_synthesis",
        "/tts/speech_synthesis",
        "/model-as-a-service/v1/audio/speech",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_key", ["", "   ", "\t\n"])
async def test_config_flow_empty_key_skips_api(
    monkeypatch, fake_viettel_server, client_session, raw_key
):
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    result = await flow.async_step_add_key({CONF_KEY_VALUE: raw_key})

    assert result["type"] == "form"
    assert result["step_id"] == "add_key"
    assert result["errors"] == {CONF_KEY_VALUE: "empty_key"}
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_config_flow_duplicate_key_same_and_cross_group_skips_api(
    monkeypatch, fake_viettel_server, client_session
):
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    # Add first Trải nghiệm key
    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    more = await flow.async_step_add_key({CONF_KEY_VALUE: VALID_TEST_TOKEN})
    assert more["step_id"] == "more"
    assert len(fake_viettel_server.requests) == 1

    # Duplicate in same group (with leading/trailing whitespace)
    await flow.async_step_more({CONF_ADD_ANOTHER: True})
    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    dup_same = await flow.async_step_add_key(
        {CONF_KEY_VALUE: f"  {VALID_TEST_TOKEN}  "}
    )
    assert dup_same["type"] == "form"
    assert dup_same["errors"] == {CONF_KEY_VALUE: "duplicate_key"}
    assert len(fake_viettel_server.requests) == 1

    # Duplicate across groups (Model Hub with Trải nghiệm token + whitespace)
    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_MODEL_HUB})
    dup_cross = await flow.async_step_add_key(
        {CONF_KEY_VALUE: f" {VALID_TEST_TOKEN}\t"}
    )
    assert dup_cross["type"] == "form"
    assert dup_cross["errors"] == {CONF_KEY_VALUE: "duplicate_key"}
    assert len(fake_viettel_server.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_config_flow_auth_error_statuses(
    monkeypatch, fake_viettel_server, client_session, caplog, status
):
    caplog.set_level(logging.DEBUG)

    async def _auth_fail(request, body):
        return web.json_response(
            {"code": status, "vi_message": f"Từ chối token {body.get('token')}"},
            status=status,
        )

    fake_viettel_server.tts_handler = _auth_fail
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    result = await flow.async_step_add_key({CONF_KEY_VALUE: VALID_TEST_TOKEN})

    assert result["type"] == "form"
    assert result["errors"] == {CONF_KEY_VALUE: "invalid_auth"}
    _assert_no_secrets(caplog.text, VALID_TEST_TOKEN)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "err_code", "err_type", "expected_error"),
    [
        (401, "invalid_api_key", "authentication_error", "invalid_auth"),
        (403, "forbidden", "permission_error", "invalid_auth"),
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

    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_MODEL_HUB})
    result = await flow.async_step_add_key({CONF_KEY_VALUE: VALID_MODEL_HUB_KEY})

    assert result["type"] == "form"
    assert result["errors"] == {CONF_KEY_VALUE: expected_error}
    _assert_no_secrets(caplog.text, VALID_MODEL_HUB_KEY)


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

    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    result = await flow.async_step_add_key({CONF_KEY_VALUE: VALID_TEST_TOKEN})

    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}
    _assert_no_secrets(caplog.text, VALID_TEST_TOKEN)


@pytest.mark.asyncio
async def test_config_flow_server_500_unknown(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)

    async def _server_error(request, body):
        return web.json_response(
            {"code": 500, "message": f"Internal error for {body.get('token')}"},
            status=500,
        )

    fake_viettel_server.tts_handler = _server_error
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    await flow.async_step_user({CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM})
    result = await flow.async_step_add_key({CONF_KEY_VALUE: VALID_TEST_TOKEN})

    assert result["type"] == "form"
    assert result["errors"] == {"base": "unknown"}
    _assert_no_secrets(caplog.text, VALID_TEST_TOKEN)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("added_type", "added_key", "requested_mode"),
    [
        (SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, SOURCE_MODEL_HUB),
        (SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, SOURCE_TRAI_NGHIEM),
    ],
)
async def test_config_flow_more_source_not_configured(
    monkeypatch,
    fake_viettel_server,
    client_session,
    added_type,
    added_key,
    requested_mode,
):
    hass = FakeHass()
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    flow = _make_config_flow(hass)

    await flow.async_step_user({CONF_KEY_TYPE: added_type})
    await flow.async_step_add_key({CONF_KEY_VALUE: added_key})
    result = await flow.async_step_more(
        {CONF_ADD_ANOTHER: False, CONF_SOURCE_MODE: requested_mode}
    )

    assert result["type"] == "form"
    assert result["step_id"] == "more"
    assert result["errors"][CONF_SOURCE_MODE] == "source_not_configured"


# ---------------------------------------------------------------------------
# 2. OptionsFlow (ViettelAIOptionsFlow)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_options_flow_init_shows_menu_with_masked_summary():
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Chính")],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "Dự phòng")],
    )
    hass = FakeHass([entry])
    options_flow = _make_options_flow(hass, entry)

    result = await options_flow.async_step_init(None)

    assert result["type"] == "menu"
    assert result["step_id"] == "init"
    assert result["menu_options"] == [
        "add_key",
        "edit_key",
        "reorder_keys",
        "remove_key",
        "settings",
    ]
    summary = result["description_placeholders"]["keys_summary"]
    assert mask_secret(VALID_TEST_TOKEN) in summary
    assert mask_secret(VALID_MODEL_HUB_KEY) in summary
    _assert_no_secrets(summary, VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)


@pytest.mark.asyncio
async def test_options_flow_add_key_saves_to_data_and_not_options(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    fake_viettel_server.valid_tokens = {VALID_TEST_TOKEN, TRIAL_TOKEN_2}
    fake_viettel_server.valid_model_hub_keys = {VALID_MODEL_HUB_KEY}
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Acc 1")],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    options_flow = _make_options_flow(hass, entry)

    # Reject empty key without API call
    empty_res = await options_flow.async_step_add_key(
        {CONF_KEY_TYPE: SOURCE_MODEL_HUB, CONF_KEY_VALUE: "   "}
    )
    assert empty_res["type"] == "form"
    assert empty_res["errors"] == {CONF_KEY_VALUE: "empty_key"}
    assert fake_viettel_server.requests == []

    # Reject duplicate key (cross-group with whitespace) without API call
    dup_res = await options_flow.async_step_add_key(
        {CONF_KEY_TYPE: SOURCE_MODEL_HUB, CONF_KEY_VALUE: f" {VALID_TEST_TOKEN} "}
    )
    assert dup_res["type"] == "form"
    assert dup_res["errors"] == {CONF_KEY_VALUE: "duplicate_key"}
    assert fake_viettel_server.requests == []

    # Add valid Model Hub key
    mh_res = await options_flow.async_step_add_key(
        {
            CONF_KEY_TYPE: SOURCE_MODEL_HUB,
            CONF_KEY_VALUE: VALID_MODEL_HUB_KEY,
            CONF_KEY_LABEL: "Hub 1",
        }
    )
    assert mh_res["type"] == "create_entry"
    assert [r["path"] for r in fake_viettel_server.requests] == [
        "/model-as-a-service/v1/audio/speech"
    ]
    assert len(entry.data[CONF_TRAI_NGHIEM_KEYS]) == 1
    assert entry.data[CONF_MODEL_HUB_KEYS] == [
        _make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "Hub 1", True)
    ]
    assert set(mh_res["data"].keys()) == {
        CONF_SOURCE_MODE,
        CONF_VOICE,
        CONF_SPEED,
        CONF_FORMAT,
        CONF_WITHOUT_FILTER,
    }
    _assert_no_secrets(str(mh_res["data"]), VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)

    # Add second Trải nghiệm key
    trial_res = await options_flow.async_step_add_key(
        {
            CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
            CONF_KEY_VALUE: TRIAL_TOKEN_2,
            CONF_KEY_LABEL: "Acc 2",
        }
    )
    assert trial_res["type"] == "create_entry"
    assert [r["path"] for r in fake_viettel_server.requests] == [
        "/model-as-a-service/v1/audio/speech",
        "/tts/speech_synthesis",
    ]
    assert [k[CONF_KEY_VALUE] for k in entry.data[CONF_TRAI_NGHIEM_KEYS]] == [
        VALID_TEST_TOKEN,
        TRIAL_TOKEN_2,
    ]
    assert set(trial_res["data"].keys()) == {
        CONF_SOURCE_MODE,
        CONF_VOICE,
        CONF_SPEED,
        CONF_FORMAT,
        CONF_WITHOUT_FILTER,
    }
    _assert_no_secrets(
        caplog.text, VALID_TEST_TOKEN, TRIAL_TOKEN_2, VALID_MODEL_HUB_KEY
    )


@pytest.mark.asyncio
async def test_options_flow_edit_key_and_auto_normalize_source_mode(
    monkeypatch, fake_viettel_server, client_session
):
    trial_id = compute_key_id(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN)
    mh_id = compute_key_id(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY)
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Cũ", True)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "Hub", True)],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])
    _patch_clients_to_server(monkeypatch, config_flow, client_session, fake_viettel_server)
    options_flow = _make_options_flow(hass, entry)

    # Picker uses key_id as value and masked secret in label
    picker_res = await options_flow.async_step_edit_key(None)
    assert picker_res["type"] == "form"
    assert picker_res["step_id"] == "edit_key"
    picker_opts = _extract_selector_options(picker_res["data_schema"], CONF_KEY_ID)
    assert [o["value"] for o in picker_opts] == [trial_id, mh_id]
    for opt in picker_opts:
        _assert_no_secrets(opt["value"], VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)
        _assert_no_secrets(opt["label"], VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)
    assert mask_secret(VALID_TEST_TOKEN) in picker_opts[0]["label"]
    assert mask_secret(VALID_MODEL_HUB_KEY) in picker_opts[1]["label"]

    # Choose trial key -> edit_key_detail
    detail_res = await options_flow.async_step_edit_key({CONF_KEY_ID: trial_id})
    assert detail_res["type"] == "form"
    assert detail_res["step_id"] == "edit_key_detail"
    assert detail_res["description_placeholders"]["masked_key"] == mask_secret(
        VALID_TEST_TOKEN
    )
    _assert_no_secrets(str(detail_res["description_placeholders"]), VALID_TEST_TOKEN)

    # Rename and disable the last enabled Trải nghiệm key -> source_mode switches to model_hub
    saved = await options_flow.async_step_edit_key_detail(
        {CONF_KEY_LABEL: "Acc mới", CONF_KEY_ENABLED: False}
    )
    assert saved["type"] == "create_entry"
    assert fake_viettel_server.requests == []
    assert entry.data[CONF_TRAI_NGHIEM_KEYS] == [
        _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Acc mới", False)
    ]
    assert saved["data"][CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    assert set(saved["data"].keys()) == {
        CONF_SOURCE_MODE,
        CONF_VOICE,
        CONF_SPEED,
        CONF_FORMAT,
        CONF_WITHOUT_FILTER,
    }

    # Re-enable trial key and verify reverse normalization when pinned to model_hub
    entry.options[CONF_SOURCE_MODE] = SOURCE_MODEL_HUB
    options_flow_2 = _make_options_flow(hass, entry)
    await options_flow_2.async_step_edit_key({CONF_KEY_ID: trial_id})
    await options_flow_2.async_step_edit_key_detail(
        {CONF_KEY_LABEL: "Acc bật lại", CONF_KEY_ENABLED: True}
    )
    assert entry.data[CONF_TRAI_NGHIEM_KEYS][0][CONF_KEY_ENABLED] is True

    options_flow_3 = _make_options_flow(hass, entry)
    await options_flow_3.async_step_edit_key({CONF_KEY_ID: mh_id})
    saved_mh_off = await options_flow_3.async_step_edit_key_detail(
        {CONF_KEY_LABEL: "Hub tắt", CONF_KEY_ENABLED: False}
    )
    assert saved_mh_off["data"][CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_options_flow_reorder_keys_not_enough_keys():
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "T1")],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "M1")],
    )
    hass = FakeHass([entry])
    options_flow = _make_options_flow(hass, entry)

    result = await options_flow.async_step_reorder_keys(None)
    assert result["type"] == "form"
    assert result["step_id"] == "reorder_keys"
    assert result["errors"] == {"base": "not_enough_keys"}


@pytest.mark.asyncio
async def test_options_flow_reorder_keys_directions():
    k1 = _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "K1")
    k2 = _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_TOKEN_2, "K2")
    k3 = _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_TOKEN_3, "K3")
    entry = _make_v2_entry(trial_keys=[k1, k2, k3])
    hass = FakeHass([entry])

    def _order() -> list[str]:
        return [item[CONF_KEY_LABEL] for item in entry.data[CONF_TRAI_NGHIEM_KEYS]]

    # up: K2 moves from index 1 -> 0 -> [K2, K1, K3]
    flow = _make_options_flow(hass, entry)
    res_up = await flow.async_step_reorder_keys(
        {CONF_KEY_ID: k2[CONF_KEY_ID], CONF_MOVE_DIRECTION: "up"}
    )
    assert res_up["type"] == "create_entry"
    assert _order() == ["K2", "K1", "K3"]

    # down: K2 moves from index 0 -> 1 -> [K1, K2, K3]
    flow = _make_options_flow(hass, entry)
    res_down = await flow.async_step_reorder_keys(
        {CONF_KEY_ID: k2[CONF_KEY_ID], CONF_MOVE_DIRECTION: "down"}
    )
    assert res_down["type"] == "create_entry"
    assert _order() == ["K1", "K2", "K3"]

    # top: K3 moves from index 2 -> 0 -> [K3, K1, K2]
    flow = _make_options_flow(hass, entry)
    res_top = await flow.async_step_reorder_keys(
        {CONF_KEY_ID: k3[CONF_KEY_ID], CONF_MOVE_DIRECTION: "top"}
    )
    assert res_top["type"] == "create_entry"
    assert _order() == ["K3", "K1", "K2"]

    # bottom: K3 moves from index 0 -> 2 -> [K1, K2, K3]
    flow = _make_options_flow(hass, entry)
    res_bottom = await flow.async_step_reorder_keys(
        {CONF_KEY_ID: k3[CONF_KEY_ID], CONF_MOVE_DIRECTION: "bottom"}
    )
    assert res_bottom["type"] == "create_entry"
    assert _order() == ["K1", "K2", "K3"]


@pytest.mark.asyncio
async def test_options_flow_remove_key_last_key_error_and_source_normalization():
    # Only 1 key -> cannot remove
    only_key = _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Duy nhất")
    single_entry = _make_v2_entry(
        trial_keys=[only_key],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    single_hass = FakeHass([single_entry])
    single_flow = _make_options_flow(single_hass, single_entry)

    err_res = await single_flow.async_step_remove_key(
        {CONF_KEY_ID: only_key[CONF_KEY_ID]}
    )
    assert err_res["type"] == "form"
    assert err_res["errors"] == {"base": "no_api_key"}
    assert len(single_entry.data[CONF_TRAI_NGHIEM_KEYS]) == 1

    # Multiple keys -> removing last key of pinned group normalizes source_mode
    trial_key = _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Trial")
    mh_key = _make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "Hub")
    entry = _make_v2_entry(
        trial_keys=[trial_key],
        mh_keys=[mh_key],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])
    flow = _make_options_flow(hass, entry)

    res = await flow.async_step_remove_key({CONF_KEY_ID: trial_key[CONF_KEY_ID]})
    assert res["type"] == "create_entry"
    assert entry.data[CONF_TRAI_NGHIEM_KEYS] == []
    assert entry.data[CONF_MODEL_HUB_KEYS] == [mh_key]
    assert res["data"][CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    assert set(res["data"].keys()) == {
        CONF_SOURCE_MODE,
        CONF_VOICE,
        CONF_SPEED,
        CONF_FORMAT,
        CONF_WITHOUT_FILTER,
    }


@pytest.mark.asyncio
async def test_options_flow_settings_voices_normalization_and_validation():
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Trial")],
        mh_keys=[],
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: "hcm-diemmy",
            CONF_SPEED: 1.1,
            CONF_FORMAT: FORMAT_WAV,
            CONF_WITHOUT_FILTER: True,
        },
    )
    hass = FakeHass([entry])
    options_flow = _make_options_flow(hass, entry)

    # Fallback to DEFAULT_VOICES when runtime data is absent
    fallback_result = await options_flow.async_step_settings(None)
    assert fallback_result["type"] == "form"
    assert fallback_result["step_id"] == "settings"
    fallback_options = _extract_selector_options(
        fallback_result["data_schema"], CONF_VOICE
    )
    assert [(o["value"], o["label"]) for o in fallback_options] == list(DEFAULT_VOICES)

    # Uses runtime.voices when available
    custom_voices = [("custom-a", "Giọng A"), ("custom-b", "Giọng B")]
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = integration.ViettelAIRuntimeData(
        router=SourceRouter(mode=SOURCE_TRAI_NGHIEM),
        voices=custom_voices,
    )
    runtime_result = await options_flow.async_step_settings(None)
    assert runtime_result["type"] == "form"
    runtime_options = _extract_selector_options(
        runtime_result["data_schema"], CONF_VOICE
    )
    assert [(o["value"], o["label"]) for o in runtime_options] == custom_voices

    # Selecting unconfigured source_mode -> source_not_configured
    invalid_mode = await options_flow.async_step_settings(
        {
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            CONF_VOICE: "custom-a",
            CONF_SPEED: 1.0,
            CONF_FORMAT: FORMAT_MP3,
            CONF_WITHOUT_FILTER: False,
        }
    )
    assert invalid_mode["type"] == "form"
    assert invalid_mode["errors"][CONF_SOURCE_MODE] == "source_not_configured"

    # Valid submit & normalization checks (speed clamp, bool speed, invalid format)
    valid_res = await options_flow.async_step_settings(
        {
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: "custom-b",
            CONF_SPEED: 1.1,
            CONF_FORMAT: FORMAT_WAV,
            CONF_WITHOUT_FILTER: True,
        }
    )
    assert valid_res["type"] == "create_entry"
    assert valid_res["data"] == {
        CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
        CONF_VOICE: "custom-b",
        CONF_SPEED: 1.1,
        CONF_FORMAT: FORMAT_WAV,
        CONF_WITHOUT_FILTER: True,
    }
    _assert_no_secrets(str(valid_res["data"]), VALID_TEST_TOKEN)

    high_speed = await options_flow.async_step_settings(
        {
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: "custom-a",
            CONF_SPEED: 2.5,
            CONF_FORMAT: "ogg",
            CONF_WITHOUT_FILTER: "false",
        }
    )
    assert high_speed["data"][CONF_SPEED] == MAX_SPEED
    assert high_speed["data"][CONF_FORMAT] == DEFAULT_FORMAT
    assert high_speed["data"][CONF_WITHOUT_FILTER] is False

    low_speed = await options_flow.async_step_settings(
        {
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: "custom-a",
            CONF_SPEED: 0.2,
            CONF_FORMAT: "INVALID",
            CONF_WITHOUT_FILTER: "true",
        }
    )
    assert low_speed["data"][CONF_SPEED] == MIN_SPEED
    assert low_speed["data"][CONF_FORMAT] == DEFAULT_FORMAT
    assert low_speed["data"][CONF_WITHOUT_FILTER] is True

    bool_speed = await options_flow.async_step_settings(
        {
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            CONF_VOICE: "custom-a",
            CONF_SPEED: True,
            CONF_FORMAT: FORMAT_MP3,
            CONF_WITHOUT_FILTER: False,
        }
    )
    assert bool_speed["data"][CONF_SPEED] == DEFAULT_SPEED


# ---------------------------------------------------------------------------
# 3. Entry Migration (async_migrate_entry)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_migrate_v1_single_trial_token(caplog):
    caplog.set_level(logging.DEBUG)
    entry = FakeConfigEntry(
        version=1,
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={CONF_VOICE: "hcm-diemmy"},
    )
    hass = FakeHass([entry])

    assert await integration.async_migrate_entry(hass, entry) is True
    assert entry.version == CONFIG_ENTRY_VERSION
    assert CONF_TOKEN not in entry.data
    assert CONF_TOKEN not in entry.options
    assert entry.data[CONF_TRAI_NGHIEM_KEYS] == [
        _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "", True)
    ]
    assert entry.data[CONF_MODEL_HUB_KEYS] == []
    assert entry.options[CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM
    assert entry.options[CONF_VOICE] == "hcm-diemmy"
    _assert_no_secrets(caplog.text, VALID_TEST_TOKEN)


@pytest.mark.asyncio
async def test_migrate_v1_single_model_hub_key(caplog):
    caplog.set_level(logging.DEBUG)
    entry = FakeConfigEntry(
        version=1,
        data={CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY},
        options={},
    )
    hass = FakeHass([entry])

    assert await integration.async_migrate_entry(hass, entry) is True
    assert entry.version == CONFIG_ENTRY_VERSION
    assert CONF_MODEL_HUB_API_KEY not in entry.data
    assert CONF_MODEL_HUB_API_KEY not in entry.options
    assert entry.data[CONF_TRAI_NGHIEM_KEYS] == []
    assert entry.data[CONF_MODEL_HUB_KEYS] == [
        _make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "", True)
    ]
    assert entry.options[CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    _assert_no_secrets(caplog.text, VALID_MODEL_HUB_KEY)


@pytest.mark.asyncio
async def test_migrate_v1_both_keys_with_options_override(caplog):
    caplog.set_level(logging.DEBUG)
    entry = FakeConfigEntry(
        version=1,
        data={
            CONF_TOKEN: VALID_TEST_TOKEN,
            CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
        },
        options={
            CONF_TOKEN: LEGACY_TOKEN_OVERRIDE,
            CONF_MODEL_HUB_API_KEY: LEGACY_MH_OVERRIDE,
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            CONF_VOICE: "hue-maingoc",
            CONF_SPEED: 1.2,
            CONF_FORMAT: FORMAT_WAV,
            CONF_WITHOUT_FILTER: True,
        },
    )
    hass = FakeHass([entry])

    assert await integration.async_migrate_entry(hass, entry) is True
    assert entry.version == CONFIG_ENTRY_VERSION
    assert entry.data == {
        CONF_TRAI_NGHIEM_KEYS: [
            _make_key_dict(SOURCE_TRAI_NGHIEM, LEGACY_TOKEN_OVERRIDE, "", True)
        ],
        CONF_MODEL_HUB_KEYS: [
            _make_key_dict(SOURCE_MODEL_HUB, LEGACY_MH_OVERRIDE, "", True)
        ],
    }
    assert entry.options == {
        CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
        CONF_VOICE: "hue-maingoc",
        CONF_SPEED: 1.2,
        CONF_FORMAT: FORMAT_WAV,
        CONF_WITHOUT_FILTER: True,
    }
    _assert_no_secrets(
        caplog.text,
        VALID_TEST_TOKEN,
        VALID_MODEL_HUB_KEY,
        LEGACY_TOKEN_OVERRIDE,
        LEGACY_MH_OVERRIDE,
    )


@pytest.mark.asyncio
async def test_migrate_v1_ha_2023_7_3_no_version_kwarg_fallback(caplog):
    caplog.set_level(logging.DEBUG)

    class _LegacyConfigEntriesManager(FakeConfigEntriesManager):
        def async_update_entry(  # type: ignore[override]
            self,
            entry: FakeConfigEntry,
            *,
            unique_id: str | None | object = ...,
            title: str | object = ...,
            data: dict[str, Any] | object = ...,
            options: dict[str, Any] | object = ...,
        ) -> bool:
            return super().async_update_entry(
                entry,
                unique_id=unique_id,
                title=title,
                data=data,
                options=options,
            )

    entry = FakeConfigEntry(
        version=1,
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options={},
    )
    hass = FakeHass()
    hass.config_entries = _LegacyConfigEntriesManager([entry])

    assert await integration.async_migrate_entry(hass, entry) is True
    assert entry.version == CONFIG_ENTRY_VERSION
    assert entry.data[CONF_TRAI_NGHIEM_KEYS] == [
        _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "", True)
    ]
    assert CONF_TOKEN not in entry.data
    assert entry.options[CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM
    _assert_no_secrets(caplog.text, VALID_TEST_TOKEN)


@pytest.mark.asyncio
async def test_migrate_v2_idempotent():
    original_data = {
        CONF_TRAI_NGHIEM_KEYS: [
            _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Chính", True)
        ],
        CONF_MODEL_HUB_KEYS: [],
    }
    original_options = {
        CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
        CONF_VOICE: DEFAULT_VOICE,
        CONF_SPEED: DEFAULT_SPEED,
        CONF_FORMAT: DEFAULT_FORMAT,
        CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
    }
    entry = FakeConfigEntry(
        version=CONFIG_ENTRY_VERSION,
        data=dict(original_data),
        options=dict(original_options),
    )
    hass = FakeHass([entry])

    assert await integration.async_migrate_entry(hass, entry) is True
    assert entry.version == CONFIG_ENTRY_VERSION
    assert entry.data == original_data
    assert entry.options == original_options


@pytest.mark.asyncio
async def test_migrate_v3_downgrade_rejected():
    entry = FakeConfigEntry(version=3, data={}, options={})
    hass = FakeHass([entry])

    assert await integration.async_migrate_entry(hass, entry) is False
    assert entry.version == 3


# ---------------------------------------------------------------------------
# 4. Lifecycle (async_setup_entry / async_unload_entry)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_integration_setup_and_unload_lifecycle_v2_multi_key(
    monkeypatch, fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entry = _make_v2_entry(
        trial_keys=[
            _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_TOKEN_2, "Tắt", False),
            _make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN, "Bật đầu tiên", True),
        ],
        mh_keys=[
            _make_key_dict(SOURCE_MODEL_HUB, VALID_MODEL_HUB_KEY, "Hub", True),
        ],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC},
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
    assert isinstance(runtime.model_hub_client, ModelHubClient)
    # First enabled trial token is selected for trial_client/voices loading
    assert runtime.trai_nghiem_client._token == VALID_TEST_TOKEN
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
    _assert_no_secrets(
        caplog.text, VALID_TEST_TOKEN, TRIAL_TOKEN_2, VALID_MODEL_HUB_KEY
    )
