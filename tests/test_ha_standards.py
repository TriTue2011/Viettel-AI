"""Tests verifying Home Assistant 2026.12 and HACS standards for viettel_ai."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from homeassistant import config_entries
from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity import EntityCategory
import pytest
import yaml

import custom_components.viettel_ai as integration
from custom_components.viettel_ai import config_flow
from custom_components.viettel_ai.api import (
    ModelHubClient,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIQuotaError,
)
from custom_components.viettel_ai.button import (
    ViettelAICheckKeysButton,
    async_setup_entry as async_setup_button_entry,
)
from custom_components.viettel_ai.const import (
    CONF_FORMAT,
    CONF_KEY_ENABLED,
    CONF_KEY_ID,
    CONF_KEY_LABEL,
    CONF_KEY_TYPE,
    CONF_KEY_VALUE,
    CONF_MODEL_HUB_API_KEY,
    CONF_MODEL_HUB_KEYS,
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
    DEFAULT_WITHOUT_FILTER,
    DOMAIN,
    FORMAT_WAV,
    OP_ANPR,
    OP_OCR,
    OP_STT,
    OP_TTS,
    PLATFORMS,
    SERVICE_DETECT_PLATE,
    SERVICE_OCR_IMAGE,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
)
from custom_components.viettel_ai.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.viettel_ai.providers import (
    KeyedSource,
    ModelHubSource,
    SourceRouter,
    TTSOptions,
    TraiNghiemSource,
    ViettelAISource,
    compute_key_id,
    mask_secret,
)
from custom_components.viettel_ai.repairs import (
    async_clear_entry_issues,
    async_sync_group_issues,
    issue_id_all_keys_failed,
    issue_id_package_expiring,
)

from .conftest import (
    FakeConfigEntry,
    FakeHass,
    FakeViettelServer,
    VALID_MODEL_HUB_KEY,
    VALID_TEST_TOKEN,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / "viettel_ai"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

TRIAL_KEY_1 = "SECRET_TRIAL_ONE_11111111"
TRIAL_KEY_2 = "SECRET_TRIAL_TWO_22222222"
TRIAL_KEY_NEW = "SECRET_TRIAL_NEW_33333333"
MH_KEY_1 = "SECRET_MH_ONE_44444444"
MH_KEY_2 = "SECRET_MH_TWO_55555555"
MH_KEY_NEW = "SECRET_MH_NEW_66666666"
LEGACY_V1_TOKEN = "SECRET_LEGACY_V1_TOKEN_77777"
LEGACY_V1_MH_KEY = "SECRET_LEGACY_V1_MH_88888"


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
    entry_id: str = "entry-std-001",
    title: str = "Viettel AI",
    trial_keys: list[dict[str, Any]] | None = None,
    mh_keys: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
    data_extra: dict[str, Any] | None = None,
) -> FakeConfigEntry:
    data: dict[str, Any] = {
        CONF_TRAI_NGHIEM_KEYS: list(trial_keys or []),
        CONF_MODEL_HUB_KEYS: list(mh_keys or []),
    }
    if data_extra:
        data.update(data_extra)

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
        title=title,
        version=CONFIG_ENTRY_VERSION,
        data=data,
        options=default_options,
    )


def _make_config_flow(
    hass: FakeHass,
    *,
    context: dict[str, Any] | None = None,
) -> config_flow.ViettelAIConfigFlow:
    if not hasattr(hass.config_entries, "flow"):
        hass.config_entries.flow = SimpleNamespace(  # type: ignore[attr-defined]
            async_progress_by_handler=lambda *args, **kwargs: []
        )
    flow = config_flow.ViettelAIConfigFlow()
    flow.hass = hass  # type: ignore[assignment]
    flow.context = dict(context or {})
    return flow


class _StubSource(ViettelAISource):
    """Configurable stub provider source for router/repairs/button tests."""

    def __init__(
        self,
        name: str,
        *,
        validate_error: BaseException | None = None,
        tts_error: BaseException | None = None,
        expiry: datetime | None = None,
    ) -> None:
        self.name = name
        self.validate_error = validate_error
        self.tts_error = tts_error
        self.expiry = expiry
        self.validate_calls = 0

    @property
    def last_expiry(self) -> datetime | None:
        return self.expiry

    async def tts(self, text: str, opts: TTSOptions) -> bytes:
        _ = (text, opts)
        if self.tts_error is not None:
            raise self.tts_error
        return b"\xff\xfb\x90\x00test"

    async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
        _ = (wav, filename)
        return "xin chào"

    async def validate(self) -> None:
        self.validate_calls += 1
        if self.validate_error is not None:
            raise self.validate_error


def _collect_key_structure(obj: Any, prefix: str = "") -> set[str]:
    """Recursively collect JSON key paths for schema parity checks."""
    paths: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            full = f"{prefix}.{key}" if prefix else str(key)
            paths.add(full)
            paths.update(_collect_key_structure(value, full))
    return paths


def _assert_no_secrets_in_text(text: str, secrets: tuple[str, ...]) -> None:
    for secret in secrets:
        assert secret not in text, f"Secret leaked in output: {mask_secret(secret)}"


# ---------------------------------------------------------------------------
# 1. Startup validation (async_setup_entry)
# ---------------------------------------------------------------------------


async def test_setup_entry_no_enabled_keys_raises_auth_failed() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, enabled=False)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, enabled=False)],
    )
    hass = FakeHass([entry])

    with patch(
        "custom_components.viettel_ai.async_get_clientsession",
        return_value=MagicMock(),
    ):
        with pytest.raises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(hass, entry)

    assert entry.runtime_data is None
    entry.async_start_reauth.assert_not_called()


async def test_setup_entry_all_keys_401_creates_repair_and_raises_auth_failed() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1)],
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(side_effect=ViettelAIAuthError("401 invalid", http_status=401)),
        ),
        patch.object(
            ModelHubClient,
            "async_validate_api_key",
            new=AsyncMock(side_effect=ViettelAIAuthError("403 forbidden", http_status=403)),
        ),
    ):
        with pytest.raises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(hass, entry)

    assert entry.runtime_data is None
    entry.async_start_reauth.assert_not_called()
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is not None
    )
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_MODEL_HUB)
        )
        is not None
    )


async def test_setup_entry_all_keys_connection_error_raises_not_ready() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(side_effect=ViettelAIConnectionError("timeout")),
        ),
    ):
        with pytest.raises(ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)

    assert entry.runtime_data is None
    entry.async_start_reauth.assert_not_called()


async def test_setup_entry_first_key_401_second_valid_succeeds() -> None:
    entry = _make_v2_entry(
        trial_keys=[
            _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="Bad"),
            _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_2, label="Good"),
        ],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])

    async def _validate_side_effect(self: ViettelAIClient) -> None:
        if self._token == TRIAL_KEY_1:
            raise ViettelAIAuthError("401 unauthorized", http_status=401)

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=_validate_side_effect,
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        result = await integration.async_setup_entry(hass, entry)

    assert result is True
    assert isinstance(entry.runtime_data, integration.ViettelAIRuntimeData)
    assert entry.runtime_data.router.last_key_label(OP_TTS) == "Good"
    entry.async_start_reauth.assert_not_called()
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is None
    )


async def test_setup_entry_all_keys_quota_429_succeeds_with_repair_issue() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(
                side_effect=ViettelAIQuotaError(
                    "429 Too Many Requests", http_status=429, is_rate_limit=True
                )
            ),
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        result = await integration.async_setup_entry(hass, entry)

    assert result is True
    assert isinstance(entry.runtime_data, integration.ViettelAIRuntimeData)
    entry.async_start_reauth.assert_not_called()
    issue = hass.issue_registry.async_get_issue(
        DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
    )
    assert issue is not None
    assert issue["severity"] == ir.IssueSeverity.ERROR


async def test_runtime_all_keys_401_after_setup_triggers_start_reauth() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
        patch.object(
            ViettelAIClient,
            "async_synthesize",
            new=AsyncMock(side_effect=ViettelAIAuthError("401 revoked", http_status=401)),
        ),
    ):
        assert await integration.async_setup_entry(hass, entry) is True
        entry.async_start_reauth.assert_not_called()

        with pytest.raises(ViettelAIAuthError):
            await entry.runtime_data.router.tts("xin chào", TTSOptions())

    entry.async_start_reauth.assert_called_once_with(hass)


# ---------------------------------------------------------------------------
# 2. Reauth flow (async_step_reauth & async_step_reauth_confirm)
# ---------------------------------------------------------------------------


async def test_reauth_invalid_key_returns_invalid_auth_without_updating(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="Main")],
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    with caplog.at_level(logging.DEBUG):
        step = await flow.async_step_reauth(entry.data)
        assert step["type"] == "form"
        assert step["step_id"] == "reauth_confirm"

        with (
            patch(
                "custom_components.viettel_ai.config_flow.async_get_clientsession",
                return_value=MagicMock(),
            ),
            patch.object(
                ViettelAIClient,
                "async_validate_token",
                new=AsyncMock(side_effect=ViettelAIAuthError(f"bad {TRIAL_KEY_NEW}")),
            ),
        ):
            result = await flow.async_step_reauth_confirm(
                {
                    CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                    CONF_KEY_VALUE: TRIAL_KEY_NEW,
                    CONF_KEY_LABEL: "New Key",
                }
            )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_KEY_VALUE: "invalid_auth"}
    assert entry.data[CONF_TRAI_NGHIEM_KEYS][0][CONF_KEY_VALUE] == TRIAL_KEY_1
    hass.config_entries.async_reload.assert_not_awaited()
    assert hass.config_entries.reload_calls == []
    _assert_no_secrets_in_text(caplog.text, (TRIAL_KEY_1, TRIAL_KEY_NEW))
    _assert_no_secrets_in_text(
        json.dumps(result.get("errors", {})), (TRIAL_KEY_1, TRIAL_KEY_NEW)
    )
    _assert_no_secrets_in_text(
        json.dumps(result.get("description_placeholders", {})),
        (TRIAL_KEY_1, TRIAL_KEY_NEW),
    )


async def test_reauth_valid_new_key_promotes_saves_v2_clears_issue_and_reloads(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="Old")],
        data_extra={CONF_TOKEN: LEGACY_V1_TOKEN, CONF_MODEL_HUB_API_KEY: LEGACY_V1_MH_KEY},
    )
    hass = FakeHass([entry])
    hass.issue_registry.async_get_or_create(
        DOMAIN,
        issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM),
        severity=ir.IssueSeverity.ERROR,
        translation_key="all_keys_failed",
    )
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    with (
        caplog.at_level(logging.DEBUG),
        patch(
            "custom_components.viettel_ai.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
    ):
        await flow.async_step_reauth(entry.data)
        result = await flow.async_step_reauth_confirm(
            {
                CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                CONF_KEY_VALUE: TRIAL_KEY_NEW,
                CONF_KEY_LABEL: "Fresh",
            }
        )

    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert CONF_TOKEN not in entry.data
    assert CONF_MODEL_HUB_API_KEY not in entry.data
    stored = entry.data[CONF_TRAI_NGHIEM_KEYS]
    assert stored[0][CONF_KEY_VALUE] == TRIAL_KEY_NEW
    assert stored[0][CONF_KEY_ENABLED] is True
    assert stored[0][CONF_KEY_LABEL] == "Fresh"
    assert stored[1][CONF_KEY_VALUE] == TRIAL_KEY_1
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is None
    )
    assert hass.config_entries.reload_calls == [entry.entry_id]
    _assert_no_secrets_in_text(
        caplog.text, (TRIAL_KEY_1, TRIAL_KEY_NEW, LEGACY_V1_TOKEN, LEGACY_V1_MH_KEY)
    )


async def test_reauth_existing_disabled_key_same_group_reenables_and_moves_top() -> None:
    entry = _make_v2_entry(
        trial_keys=[
            _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="First", enabled=True),
            _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_2, label="Second", enabled=False),
        ],
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    with (
        patch(
            "custom_components.viettel_ai.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
    ):
        await flow.async_step_reauth(entry.data)
        result = await flow.async_step_reauth_confirm(
            {
                CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                CONF_KEY_VALUE: TRIAL_KEY_2,
                CONF_KEY_LABEL: "",
            }
        )

    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    stored = entry.data[CONF_TRAI_NGHIEM_KEYS]
    assert [item[CONF_KEY_VALUE] for item in stored] == [TRIAL_KEY_2, TRIAL_KEY_1]
    assert stored[0][CONF_KEY_ENABLED] is True
    assert stored[0][CONF_KEY_LABEL] == "Second"


async def test_reauth_duplicate_key_other_group_returns_duplicate_key() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1)],
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    await flow.async_step_reauth(entry.data)
    result = await flow.async_step_reauth_confirm(
        {
            CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
            CONF_KEY_VALUE: MH_KEY_1,
            CONF_KEY_LABEL: "Dup",
        }
    )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_KEY_VALUE: "duplicate_key"}
    _assert_no_secrets_in_text(
        json.dumps(result.get("description_placeholders", {})), (TRIAL_KEY_1, MH_KEY_1)
    )


async def test_reauth_empty_key_returns_empty_key_error() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    await flow.async_step_reauth(entry.data)
    result = await flow.async_step_reauth_confirm(
        {
            CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
            CONF_KEY_VALUE: "   ",
            CONF_KEY_LABEL: "",
        }
    )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_KEY_VALUE: "empty_key"}


# ---------------------------------------------------------------------------
# 3. Reconfigure flow (async_step_reconfigure)
# ---------------------------------------------------------------------------


async def test_reconfigure_mode_only_preserves_keys_and_tts_options() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="T1")],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, label="M1")],
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            CONF_VOICE: "hcm-diemmy",
            CONF_SPEED: 1.1,
            CONF_FORMAT: FORMAT_WAV,
            CONF_WITHOUT_FILTER: True,
        },
    )
    hass = FakeHass([entry])
    hass.issue_registry.async_get_or_create(
        DOMAIN,
        issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM),
        severity=ir.IssueSeverity.ERROR,
        translation_key="all_keys_failed",
    )
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    result = await flow.async_step_reconfigure(
        {
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
            CONF_KEY_VALUE: "",
            CONF_KEY_LABEL: "",
        }
    )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_TRAI_NGHIEM_KEYS][0][CONF_KEY_VALUE] == TRIAL_KEY_1
    assert entry.data[CONF_MODEL_HUB_KEYS][0][CONF_KEY_VALUE] == MH_KEY_1
    assert entry.options[CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    assert entry.options[CONF_VOICE] == "hcm-diemmy"
    assert entry.options[CONF_SPEED] == 1.1
    assert entry.options[CONF_FORMAT] == FORMAT_WAV
    assert entry.options[CONF_WITHOUT_FILTER] is True
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is None
    )
    assert hass.config_entries.reload_calls == [entry.entry_id]


async def test_reconfigure_add_valid_key_and_change_mode() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="T1")],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    with (
        patch(
            "custom_components.viettel_ai.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ModelHubClient,
            "async_validate_api_key",
            new=AsyncMock(return_value=None),
        ),
    ):
        result = await flow.async_step_reconfigure(
            {
                CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
                CONF_KEY_TYPE: SOURCE_MODEL_HUB,
                CONF_KEY_VALUE: MH_KEY_NEW,
                CONF_KEY_LABEL: "MH Primary",
            }
        )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.options[CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    assert entry.data[CONF_MODEL_HUB_KEYS][0][CONF_KEY_VALUE] == MH_KEY_NEW
    assert entry.data[CONF_MODEL_HUB_KEYS][0][CONF_KEY_LABEL] == "MH Primary"
    assert hass.config_entries.reload_calls == [entry.entry_id]


async def test_reconfigure_invalid_new_key_returns_invalid_auth() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    with (
        patch(
            "custom_components.viettel_ai.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(side_effect=ViettelAIAuthError("401 bad", http_status=401)),
        ),
    ):
        result = await flow.async_step_reconfigure(
            {
                CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
                CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                CONF_KEY_VALUE: TRIAL_KEY_NEW,
                CONF_KEY_LABEL: "Bad",
            }
        )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_KEY_VALUE: "invalid_auth"}
    hass.config_entries.async_reload.assert_not_awaited()
    assert hass.config_entries.reload_calls == []


async def test_reconfigure_mode_without_enabled_key_returns_source_not_configured() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, enabled=False)],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    result = await flow.async_step_reconfigure(
        {
            CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            CONF_KEY_TYPE: SOURCE_MODEL_HUB,
            CONF_KEY_VALUE: "",
            CONF_KEY_LABEL: "",
        }
    )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_SOURCE_MODE: "source_not_configured"}


async def test_reconfigure_no_enabled_keys_returns_no_api_key() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, enabled=False)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, enabled=False)],
    )
    hass = FakeHass([entry])
    flow = _make_config_flow(hass, context={"entry_id": entry.entry_id})

    result = await flow.async_step_reconfigure(
        {
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
            CONF_KEY_VALUE: "",
            CONF_KEY_LABEL: "",
        }
    )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "no_api_key"}


# ---------------------------------------------------------------------------
# 4. Diagnostics (diagnostics.py)
# ---------------------------------------------------------------------------


async def test_diagnostics_redacts_all_secrets_and_includes_operations() -> None:
    entry = _make_v2_entry(
        title=f"Viettel AI {TRIAL_KEY_1}",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label=f"Acc {TRIAL_KEY_1}")],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, label="MH Main")],
        data_extra={CONF_TOKEN: LEGACY_V1_TOKEN, "Authorization": f"Bearer {MH_KEY_1}"},
        options={
            CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            CONF_MODEL_HUB_API_KEY: LEGACY_V1_MH_KEY,
        },
    )
    trial_src = _StubSource(
        SOURCE_TRAI_NGHIEM,
        validate_error=ViettelAIAuthError(
            f"Denied token={TRIAL_KEY_1} header=Bearer ULTRA_BEARER_SECRET_XYZ",
            http_status=401,
        ),
    )
    mh_src = _StubSource(SOURCE_MODEL_HUB)
    router = SourceRouter(
        mode=SOURCE_TRAI_NGHIEM_TRUOC,
        trai_nghiem_sources=[
            KeyedSource("t1", SOURCE_TRAI_NGHIEM, "T1", trial_src, enabled=True)
        ],
        model_hub_sources=[
            KeyedSource("m1", SOURCE_MODEL_HUB, "M1", mh_src, enabled=True)
        ],
        secrets=(TRIAL_KEY_1, MH_KEY_1, LEGACY_V1_TOKEN, LEGACY_V1_MH_KEY),
    )
    await router.async_check_all_keys()
    entry.runtime_data = integration.ViettelAIRuntimeData(
        router=router,
        voices=[("hn-quynhanh", "Quỳnh Anh")],
    )
    hass = FakeHass([entry])

    diag = await async_get_config_entry_diagnostics(hass, entry)

    assert "config_entry" in diag
    assert "keys" in diag
    assert "runtime" in diag
    assert set(diag["runtime"]["operations"].keys()) == {OP_TTS, OP_STT, OP_ANPR, OP_OCR}
    assert len(diag["keys"]) == 2
    assert diag["keys"][0]["masked_key"] == mask_secret(TRIAL_KEY_1)
    assert diag["keys"][1]["masked_key"] == mask_secret(MH_KEY_1)

    serialized = json.dumps(diag, ensure_ascii=False)
    _assert_no_secrets_in_text(
        serialized,
        (
            TRIAL_KEY_1,
            MH_KEY_1,
            LEGACY_V1_TOKEN,
            LEGACY_V1_MH_KEY,
            "ULTRA_BEARER_SECRET_XYZ",
        ),
    )
    assert "Bearer ***" in serialized


async def test_diagnostics_works_when_runtime_data_is_none() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
    )
    entry.runtime_data = None
    hass = FakeHass([entry])

    diag = await async_get_config_entry_diagnostics(hass, entry)

    assert diag["config_entry"]["entry_id"] == entry.entry_id
    assert diag["runtime"] is None
    assert len(diag["keys"]) == 1
    _assert_no_secrets_in_text(json.dumps(diag), (TRIAL_KEY_1,))


# ---------------------------------------------------------------------------
# 5. Repairs (repairs.py)
# ---------------------------------------------------------------------------


async def test_repairs_all_keys_failed_creates_and_clears_on_recovery() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
    )
    hass = FakeHass([entry])
    src = _StubSource(
        SOURCE_TRAI_NGHIEM,
        validate_error=ViettelAIAuthError("401 failed", http_status=401),
    )
    router = SourceRouter(
        mode=SOURCE_TRAI_NGHIEM,
        trai_nghiem_sources=[
            KeyedSource("t1", SOURCE_TRAI_NGHIEM, "T1", src, enabled=True)
        ],
    )

    await router.async_check_all_keys()
    async_sync_group_issues(hass, entry, router)
    issue_id = issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
    issue = hass.issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue["severity"] == ir.IssueSeverity.ERROR

    # Key recovers
    src.validate_error = None
    await router.async_check_all_keys()
    async_sync_group_issues(hass, entry, router)
    assert hass.issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_repairs_does_not_guess_expiry_date_without_api_header() -> None:
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN)],
    )
    hass = FakeHass([entry])
    src = _StubSource(SOURCE_TRAI_NGHIEM, expiry=None)
    router = SourceRouter(
        mode=SOURCE_TRAI_NGHIEM,
        trai_nghiem_sources=[
            KeyedSource("t1", SOURCE_TRAI_NGHIEM, "T1", src, enabled=True)
        ],
    )

    # Even right before 2027-01-19, no expiry warning may be fabricated.
    async_sync_group_issues(
        hass,
        entry,
        router,
        now=datetime(2027, 1, 15, tzinfo=timezone.utc),
    )
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_package_expiring(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is None
    )
    assert not any("2027-01-19" in json.dumps(v) for v in hass.issue_registry.issues.values())


async def test_repairs_package_expiring_from_x_token_expires_at_header(
    fake_viettel_server: FakeViettelServer,
    client_session: Any,
) -> None:
    now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    near_expiry = now + timedelta(days=10)
    far_expiry = now + timedelta(days=30)
    current_header: dict[str, str | None] = {
        "value": near_expiry.strftime("%Y-%m-%dT%H:%M:%SZ")
    }

    async def _tts_handler(request: web.Request, body: dict[str, Any]) -> web.StreamResponse:
        _ = (request, body)
        headers = {"Content-Type": "audio/mpeg"}
        if current_header["value"] is not None:
            headers["X-Token-Expires-At"] = current_header["value"]
        return web.Response(body=b"\xff\xfb\x90\x00ok", status=200, headers=headers)

    fake_viettel_server.tts_handler = _tts_handler
    client = ViettelAIClient(
        client_session, VALID_TEST_TOKEN, base_url=fake_viettel_server.base_url
    )
    entry = _make_v2_entry(
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, VALID_TEST_TOKEN)],
    )
    hass = FakeHass([entry])
    router = SourceRouter(
        mode=SOURCE_TRAI_NGHIEM,
        trai_nghiem_sources=[
            KeyedSource("t1", SOURCE_TRAI_NGHIEM, "T1", TraiNghiemSource(client), enabled=True)
        ],
    )
    exp_id = issue_id_package_expiring(entry.entry_id, SOURCE_TRAI_NGHIEM)

    # <= 14 days → WARNING with exact expiry_date
    await router.async_check_all_keys()
    async_sync_group_issues(hass, entry, router, now=now)
    issue = hass.issue_registry.async_get_issue(DOMAIN, exp_id)
    assert issue is not None
    assert issue["severity"] == ir.IssueSeverity.WARNING
    assert issue["translation_placeholders"]["expiry_date"] == near_expiry.strftime(
        "%Y-%m-%d"
    )

    # > 14 days → issue removed
    current_header["value"] = far_expiry.strftime("%Y-%m-%dT%H:%M:%SZ")
    await router.async_check_all_keys()
    async_sync_group_issues(hass, entry, router, now=now)
    assert hass.issue_registry.async_get_issue(DOMAIN, exp_id) is None

    # No header → issue stays removed
    current_header["value"] = None
    client._last_expiry = None
    async_sync_group_issues(hass, entry, router, now=now)
    assert hass.issue_registry.async_get_issue(DOMAIN, exp_id) is None


async def test_repairs_clear_entry_issues_removes_only_target_entry() -> None:
    hass = FakeHass()
    target_id = "entry-clear-a"
    other_id = "entry-keep-b"
    for eid in (target_id, other_id):
        for group in (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB):
            hass.issue_registry.async_get_or_create(
                DOMAIN, issue_id_all_keys_failed(eid, group), severity=ir.IssueSeverity.ERROR
            )
            hass.issue_registry.async_get_or_create(
                DOMAIN, issue_id_package_expiring(eid, group), severity=ir.IssueSeverity.WARNING
            )

    async_clear_entry_issues(hass, target_id)

    for group in (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB):
        assert (
            hass.issue_registry.async_get_issue(
                DOMAIN, issue_id_all_keys_failed(target_id, group)
            )
            is None
        )
        assert (
            hass.issue_registry.async_get_issue(
                DOMAIN, issue_id_package_expiring(target_id, group)
            )
            is None
        )
        assert (
            hass.issue_registry.async_get_issue(
                DOMAIN, issue_id_all_keys_failed(other_id, group)
            )
            is not None
        )
        assert (
            hass.issue_registry.async_get_issue(
                DOMAIN, issue_id_package_expiring(other_id, group)
            )
            is not None
        )


# ---------------------------------------------------------------------------
# 6. Button «Kiểm tra khoá» (button.py)
# ---------------------------------------------------------------------------


async def test_button_entity_metadata_and_press_behavior() -> None:
    entry = _make_v2_entry(
        entry_id="entry-btn-001",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="T1")],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, label="M1")],
    )
    hass = FakeHass([entry])
    trial_src = _StubSource(SOURCE_TRAI_NGHIEM)
    mh_src = _StubSource(
        SOURCE_MODEL_HUB,
        validate_error=ViettelAIAuthError("401 bad mh", http_status=401),
    )

    def _on_state_change() -> None:
        async_sync_group_issues(hass, entry, router)

    def _on_auth_failure() -> None:
        entry.async_start_reauth(hass)

    router = SourceRouter(
        mode=SOURCE_TRAI_NGHIEM_TRUOC,
        trai_nghiem_sources=[
            KeyedSource("t1", SOURCE_TRAI_NGHIEM, "T1", trial_src, enabled=True)
        ],
        model_hub_sources=[
            KeyedSource("m1", SOURCE_MODEL_HUB, "M1", mh_src, enabled=True)
        ],
        on_state_change=_on_state_change,
        on_auth_failure=_on_auth_failure,
    )
    # Pre-put T1 in cooldown so we verify press clears cooldown on recovery
    router._set_cooldown("t1", (OP_TTS,), 300.0)
    assert router.is_key_in_cooldown("t1", OP_TTS) is True

    entry.runtime_data = integration.ViettelAIRuntimeData(
        router=router,
        voices=[("hn-quynhanh", "Quỳnh Anh")],
    )

    added: list[Any] = []
    await async_setup_button_entry(hass, entry, lambda ents: added.extend(ents))
    assert len(added) == 1
    button = added[0]
    assert isinstance(button, ViettelAICheckKeysButton)
    assert button.has_entity_name is True
    assert button.translation_key == "kiem_tra_khoa"
    assert button.unique_id == f"{entry.entry_id}_kiem_tra_khoa"
    assert button.entity_category == EntityCategory.DIAGNOSTIC

    # Press #1: T1 healthy (clears cooldown), M1 fails 401 (sets cooldown + repair)
    await button.async_press()
    assert trial_src.validate_calls == 1
    assert mh_src.validate_calls == 1
    assert router.is_key_in_cooldown("t1", OP_TTS) is False
    assert router.is_key_in_cooldown("m1", OP_TTS) is True
    assert router.last_check_results["T1"]["ok"] is True
    assert router.last_check_results["M1"]["ok"] is False
    assert router.last_check_results["M1"]["status"] == "auth_error"
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_MODEL_HUB)
        )
        is not None
    )
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is None
    )
    entry.async_start_reauth.assert_not_called()

    # Press #2: both fail 401 → triggers entry.async_start_reauth(hass)
    trial_src.validate_error = ViettelAIAuthError("401 bad trial", http_status=401)
    await button.async_press()
    assert router.last_check_results["T1"]["status"] == "auth_error"
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is not None
    )
    entry.async_start_reauth.assert_called_once_with(hass)


# ---------------------------------------------------------------------------
# 7. Clean unload (async_unload_entry)
# ---------------------------------------------------------------------------


async def test_unload_last_entry_cleans_platforms_runtime_issues_and_services() -> None:
    entry = _make_v2_entry(
        entry_id="entry-unload-1",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1)],
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        assert await integration.async_setup_entry(hass, entry) is True

    hass.issue_registry.async_get_or_create(
        DOMAIN,
        issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM),
        severity=ir.IssueSeverity.ERROR,
    )
    assert hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE) is True
    assert hass.services.has_service(DOMAIN, SERVICE_OCR_IMAGE) is True

    assert await integration.async_unload_entry(hass, entry) is True

    hass.config_entries.async_unload_platforms.assert_awaited_once_with(entry, PLATFORMS)
    assert set(PLATFORMS) == {
        Platform.TTS,
        Platform.STT,
        Platform.SENSOR,
        Platform.BUTTON,
    }
    assert entry.runtime_data is None
    assert (
        hass.issue_registry.async_get_issue(
            DOMAIN, issue_id_all_keys_failed(entry.entry_id, SOURCE_TRAI_NGHIEM)
        )
        is None
    )
    assert hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE) is False
    assert hass.services.has_service(DOMAIN, SERVICE_OCR_IMAGE) is False


async def test_unload_keeps_services_while_another_entry_remains_loaded() -> None:
    entry1 = _make_v2_entry(
        entry_id="entry-keep-1",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1)],
    )
    entry2 = _make_v2_entry(
        entry_id="entry-keep-2",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_2)],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_2)],
    )
    hass = FakeHass([entry1, entry2])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        assert await integration.async_setup_entry(hass, entry1) is True
        assert await integration.async_setup_entry(hass, entry2) is True

    assert await integration.async_unload_entry(hass, entry1) is True
    assert entry1.runtime_data is None
    assert entry2.runtime_data is not None
    assert hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE) is True
    assert hass.services.has_service(DOMAIN, SERVICE_OCR_IMAGE) is True

    assert await integration.async_unload_entry(hass, entry2) is True
    assert hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE) is False
    assert hass.services.has_service(DOMAIN, SERVICE_OCR_IMAGE) is False


# ---------------------------------------------------------------------------
# 8. HA & HACS standard metadata / assets / translations
# ---------------------------------------------------------------------------


def test_removed_unsupported_platforms_do_not_exist() -> None:
    assert not (COMPONENT_DIR / "conversation.py").exists()
    assert not (COMPONENT_DIR / "ai_task.py").exists()


def test_manifest_json_standards() -> None:
    manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == DOMAIN
    assert manifest["documentation"] == "https://github.com/TriTue2011/Viettel-AI"
    assert manifest["issue_tracker"] == "https://github.com/TriTue2011/Viettel-AI/issues"
    assert manifest["requirements"] == []
    assert manifest["version"] == "1.1.0"


def test_hacs_json_standards() -> None:
    hacs = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert isinstance(hacs.get("name"), str) and hacs["name"]
    assert isinstance(hacs.get("homeassistant"), str) and hacs["homeassistant"]


def test_brand_png_assets_valid() -> None:
    for filename in ("icon.png", "logo.png"):
        path = COMPONENT_DIR / "brand" / filename
        assert path.is_file(), f"Missing {path}"
        header = path.read_bytes()[:8]
        assert header == PNG_SIGNATURE, f"{filename} does not have a valid PNG header"


def test_icons_json_covers_all_entities_and_services() -> None:
    icons = json.loads((COMPONENT_DIR / "icons.json").read_text(encoding="utf-8"))
    entity_icons = icons["entity"]
    assert "tts" in entity_icons["tts"]
    assert "stt" in entity_icons["stt"]
    assert set(entity_icons["sensor"].keys()) == {
        "nguon_tts",
        "nguon_stt",
        "nguon_bien_so",
        "nguon_ocr",
        "so_khoa_dang_nghi",
        "loi_gan_nhat",
    }
    assert "kiem_tra_khoa" in entity_icons["button"]
    assert set(icons["services"].keys()) == {
        SERVICE_DETECT_PLATE,
        SERVICE_OCR_IMAGE,
    }


def test_services_yaml_covers_both_services() -> None:
    services = yaml.safe_load((COMPONENT_DIR / "services.yaml").read_text(encoding="utf-8"))
    assert isinstance(services, dict)
    assert SERVICE_DETECT_PLATE in services
    assert SERVICE_OCR_IMAGE in services


def test_translations_and_strings_have_matching_key_structure() -> None:
    strings = json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))
    en = json.loads(
        (COMPONENT_DIR / "translations" / "en.json").read_text(encoding="utf-8")
    )
    vi = json.loads(
        (COMPONENT_DIR / "translations" / "vi.json").read_text(encoding="utf-8")
    )

    strings_keys = _collect_key_structure(strings)
    en_keys = _collect_key_structure(en)
    vi_keys = _collect_key_structure(vi)

    assert strings_keys == en_keys, (
        f"strings.json vs en.json mismatch: "
        f"only_strings={strings_keys - en_keys}, only_en={en_keys - strings_keys}"
    )
    assert strings_keys == vi_keys, (
        f"strings.json vs vi.json mismatch: "
        f"only_strings={strings_keys - vi_keys}, only_vi={vi_keys - strings_keys}"
    )


# ---------------------------------------------------------------------------
# 9. Regression tests for HA 2026.2.3 compatibility, reauth, reload & unload
# ---------------------------------------------------------------------------

SOURCE_RECONFIGURE = getattr(config_entries, "SOURCE_RECONFIGURE", "reconfigure")


@contextmanager
def _setup_real_flow_manager(hass: FakeHass):
    """Attach a real ConfigEntriesFlowManager wired to an HA 2026-style flow."""
    spies: dict[str, list[Any]] = {
        "get_reauth_entry": [],
        "get_reconfigure_entry": [],
        "async_update_reload_and_abort": [],
    }
    orig_core_update = getattr(
        config_entries.ConfigFlow, "async_update_reload_and_abort", None
    )

    def _ha2026_update_reload_and_abort(
        self: Any,
        entry: Any,
        *,
        unique_id: Any = config_entries.UNDEFINED,
        title: Any = config_entries.UNDEFINED,
        data: Any = config_entries.UNDEFINED,
        data_updates: Any = config_entries.UNDEFINED,
        options: Any = config_entries.UNDEFINED,
        reason: str = "reauth_successful",
        reload_even_if_entry_is_unchanged: bool = True,
    ) -> Any:
        spies["async_update_reload_and_abort"].append(
            {
                "entry_id": entry.entry_id,
                "reason": reason,
                "has_data": data is not config_entries.UNDEFINED,
                "has_options": options is not config_entries.UNDEFINED,
            }
        )
        if orig_core_update is not None:
            return orig_core_update(
                self,
                entry,
                unique_id=unique_id,
                title=title,
                data=data,
                data_updates=data_updates,
                options=options,
                reason=reason,
                reload_even_if_entry_is_unchanged=reload_even_if_entry_is_unchanged,
            )
        update_kwargs: dict[str, Any] = {}
        if unique_id is not config_entries.UNDEFINED:
            update_kwargs["unique_id"] = unique_id
        if title is not config_entries.UNDEFINED:
            update_kwargs["title"] = title
        if data is not config_entries.UNDEFINED:
            update_kwargs["data"] = data
        elif data_updates is not config_entries.UNDEFINED:
            merged = dict(entry.data)
            merged.update(data_updates)
            update_kwargs["data"] = merged
        if options is not config_entries.UNDEFINED:
            update_kwargs["options"] = options
        changed = (
            self.hass.config_entries.async_update_entry(entry, **update_kwargs)
            if update_kwargs
            else False
        )
        if changed or reload_even_if_entry_is_unchanged:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason=reason)

    class _HA2026StyleFlow(config_flow.ViettelAIConfigFlow):
        """Simulate HA 2026.2.3 ConfigFlow contract (read-only _reauth_entry_id)."""

        @property
        def _reauth_entry_id(self) -> str:
            return self.context["entry_id"]

        def _get_reauth_entry(self) -> Any:
            entry_id = self.context["entry_id"]
            spies["get_reauth_entry"].append(entry_id)
            return self.hass.config_entries.async_get_known_entry(entry_id)

        def _get_reconfigure_entry(self) -> Any:
            entry_id = self.context["entry_id"]
            spies["get_reconfigure_entry"].append(entry_id)
            return self.hass.config_entries.async_get_known_entry(entry_id)

        async_update_reload_and_abort = _ha2026_update_reload_and_abort

    had_flow = hasattr(hass.config_entries, "flow")
    prev_flow = getattr(hass.config_entries, "flow", None)
    hass.config_entries.flow = config_entries.ConfigEntriesFlowManager(  # type: ignore[attr-defined]
        hass, hass.config_entries, {}
    )
    try:
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(
                    config_entries,
                    "_load_integration",
                    new=AsyncMock(return_value=None),
                )
            )
            stack.enter_context(
                patch.dict(
                    config_entries.HANDLERS,
                    {DOMAIN: _HA2026StyleFlow},
                    clear=False,
                )
            )
            stack.enter_context(
                patch.object(
                    config_entries.persistent_notification,
                    "async_create",
                    new=MagicMock(),
                )
            )
            stack.enter_context(
                patch.object(
                    config_entries.persistent_notification,
                    "async_dismiss",
                    new=MagicMock(),
                )
            )
            stack.enter_context(
                patch.object(
                    config_entries.ConfigFlow,
                    "async_update_reload_and_abort",
                    new=_ha2026_update_reload_and_abort,
                    create=True,
                )
            )
            yield spies
    finally:
        if had_flow:
            hass.config_entries.flow = prev_flow  # type: ignore[attr-defined]
        elif hasattr(hass.config_entries, "flow"):
            delattr(hass.config_entries, "flow")


async def test_flow_init_user_reauth_reconfigure_with_readonly_reauth_entry_id() -> None:
    entry = _make_v2_entry(
        entry_id="entry-ro-reauth-1",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="T1")],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, label="M1")],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC},
    )
    hass = FakeHass([entry])

    with (
        _setup_real_flow_manager(hass) as spies,
        patch(
            "custom_components.viettel_ai.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
    ):
        # 1) user flow end-to-end
        user_res = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_USER},
        )
        assert user_res["type"] == "form"
        assert user_res["step_id"] == "user"
        user_res = await hass.config_entries.flow.async_configure(
            user_res["flow_id"],
            {CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM},
        )
        assert user_res["step_id"] == "add_key"
        user_res = await hass.config_entries.flow.async_configure(
            user_res["flow_id"],
            {CONF_KEY_VALUE: TRIAL_KEY_2, CONF_KEY_LABEL: "User Added"},
        )
        assert user_res["step_id"] == "more"
        user_res = await hass.config_entries.flow.async_configure(
            user_res["flow_id"],
            {CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
        )
        assert user_res["type"] == "create_entry"

        # 2) reauth flow end-to-end
        reauth_res = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id},
            data=entry.data,
        )
        assert reauth_res["type"] == "form"
        assert reauth_res["step_id"] == "reauth_confirm"
        reauth_res = await hass.config_entries.flow.async_configure(
            reauth_res["flow_id"],
            {
                CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                CONF_KEY_VALUE: TRIAL_KEY_NEW,
                CONF_KEY_LABEL: "Reauth New",
            },
        )
        assert reauth_res["type"] == "abort"
        assert reauth_res["reason"] == "reauth_successful"

        # 3) reconfigure flow end-to-end
        reconf_res = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )
        assert reconf_res["type"] == "form"
        assert reconf_res["step_id"] == "reconfigure"
        reconf_res = await hass.config_entries.flow.async_configure(
            reconf_res["flow_id"],
            {
                CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
                CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                CONF_KEY_VALUE: "",
                CONF_KEY_LABEL: "",
            },
        )
        assert reconf_res["type"] == "abort"
        assert reconf_res["reason"] == "reconfigure_successful"

    assert entry.entry_id in spies["get_reauth_entry"]
    assert entry.entry_id in spies["get_reconfigure_entry"]
    assert [call["reason"] for call in spies["async_update_reload_and_abort"]] == [
        "reauth_successful",
        "reconfigure_successful",
    ]


async def test_reauth_pinned_mode_cross_group_key_updates_mode_and_reloads_ok() -> None:
    async def _trial_validator(self: ViettelAIClient) -> None:
        if self._token == TRIAL_KEY_1:
            raise ViettelAIAuthError("401 expired trial", http_status=401)

    async def _mh_validator(self: ModelHubClient) -> None:
        if self._api_key in (MH_KEY_1, MH_KEY_2):
            raise ViettelAIAuthError("401 invalid mh", http_status=401)

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch(
            "custom_components.viettel_ai.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(ViettelAIClient, "async_validate_token", new=_trial_validator),
        patch.object(ModelHubClient, "async_validate_api_key", new=_mh_validator),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        # Case A: pinned Trial (401) -> reauth with valid Model Hub key
        entry_a = _make_v2_entry(
            entry_id="entry-cross-a",
            trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="Bad Trial")],
            options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
        )
        hass_a = FakeHass([entry_a])
        with _setup_real_flow_manager(hass_a):
            res = await hass_a.config_entries.flow.async_init(
                DOMAIN,
                context={
                    "source": config_entries.SOURCE_REAUTH,
                    "entry_id": entry_a.entry_id,
                },
                data=entry_a.data,
            )
            res = await hass_a.config_entries.flow.async_configure(
                res["flow_id"],
                {
                    CONF_KEY_TYPE: SOURCE_MODEL_HUB,
                    CONF_KEY_VALUE: MH_KEY_NEW,
                    CONF_KEY_LABEL: "Good MH",
                },
            )
        assert res["type"] == "abort"
        assert res["reason"] == "reauth_successful"
        assert entry_a.options[CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
        assert await integration.async_setup_entry(hass_a, entry_a) is True

        # Case B: pinned Model Hub (401) -> reauth with valid Trial key
        entry_b = _make_v2_entry(
            entry_id="entry-cross-b",
            mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, label="Bad MH")],
            options={CONF_SOURCE_MODE: SOURCE_MODEL_HUB},
        )
        hass_b = FakeHass([entry_b])
        with _setup_real_flow_manager(hass_b):
            res = await hass_b.config_entries.flow.async_init(
                DOMAIN,
                context={
                    "source": config_entries.SOURCE_REAUTH,
                    "entry_id": entry_b.entry_id,
                },
                data=entry_b.data,
            )
            res = await hass_b.config_entries.flow.async_configure(
                res["flow_id"],
                {
                    CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                    CONF_KEY_VALUE: TRIAL_KEY_NEW,
                    CONF_KEY_LABEL: "Good Trial",
                },
            )
        assert res["type"] == "abort"
        assert res["reason"] == "reauth_successful"
        assert entry_b.options[CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM
        assert await integration.async_setup_entry(hass_b, entry_b) is True

        # Case C: pinned Trial -> reauth with invalid Model Hub key (401)
        entry_c = _make_v2_entry(
            entry_id="entry-cross-c",
            trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="Bad Trial")],
            options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
        )
        hass_c = FakeHass([entry_c])
        with _setup_real_flow_manager(hass_c):
            res = await hass_c.config_entries.flow.async_init(
                DOMAIN,
                context={
                    "source": config_entries.SOURCE_REAUTH,
                    "entry_id": entry_c.entry_id,
                },
                data=entry_c.data,
            )
            res = await hass_c.config_entries.flow.async_configure(
                res["flow_id"],
                {
                    CONF_KEY_TYPE: SOURCE_MODEL_HUB,
                    CONF_KEY_VALUE: MH_KEY_2,
                    CONF_KEY_LABEL: "Bad MH",
                },
            )
        assert res["type"] == "form"
        assert res["step_id"] == "reauth_confirm"
        assert res["errors"] == {CONF_KEY_VALUE: "invalid_auth"}
        assert entry_c.options[CONF_SOURCE_MODE] == SOURCE_TRAI_NGHIEM
        assert hass_c.config_entries.reload_calls == []


async def test_reauth_and_reconfigure_reload_loaded_entry_exactly_once() -> None:
    entry = _make_v2_entry(
        entry_id="entry-single-reload",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="T1")],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, label="M1")],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC},
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch(
            "custom_components.viettel_ai.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        assert await integration.async_setup_entry(hass, entry) is True
        assert entry.update_listeners == []

        with _setup_real_flow_manager(hass):
            hass.config_entries.reload_calls.clear()
            hass.config_entries.update_entry_changes.clear()
            reauth_res = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={
                    "source": config_entries.SOURCE_REAUTH,
                    "entry_id": entry.entry_id,
                },
                data=entry.data,
            )
            reauth_res = await hass.config_entries.flow.async_configure(
                reauth_res["flow_id"],
                {
                    CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                    CONF_KEY_VALUE: TRIAL_KEY_NEW,
                    CONF_KEY_LABEL: "New T",
                },
            )
            assert reauth_res["type"] == "abort"
            assert reauth_res["reason"] == "reauth_successful"
            assert hass.config_entries.reload_count(entry.entry_id) == 1
            assert len(hass.config_entries.update_entry_changes) == 1

            hass.config_entries.reload_calls.clear()
            hass.config_entries.update_entry_changes.clear()
            reconf_res = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
            )
            reconf_res = await hass.config_entries.flow.async_configure(
                reconf_res["flow_id"],
                {
                    CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
                    CONF_KEY_TYPE: SOURCE_TRAI_NGHIEM,
                    CONF_KEY_VALUE: "",
                    CONF_KEY_LABEL: "",
                },
            )
            assert reconf_res["type"] == "abort"
            assert reconf_res["reason"] == "reconfigure_successful"
            assert hass.config_entries.reload_count(entry.entry_id) == 1
            assert len(hass.config_entries.update_entry_changes) == 1


async def test_options_flow_data_and_options_single_update_and_reload() -> None:
    trial_key_dict = _make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="Only Trial")
    entry = _make_v2_entry(
        entry_id="entry-opt-single-reload",
        trial_keys=[trial_key_dict],
        mh_keys=[_make_key_dict(SOURCE_MODEL_HUB, MH_KEY_1, label="MH Fallback")],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        assert await integration.async_setup_entry(hass, entry) is True
        assert entry.update_listeners == []

    hass.config_entries.reload_calls.clear()
    hass.config_entries.update_entry_changes.clear()
    options_mgr = config_entries.OptionsFlowManager(hass)
    with (
        patch.object(
            config_entries, "_load_integration", new=AsyncMock(return_value=None)
        ),
        patch.dict(
            config_entries.HANDLERS,
            {DOMAIN: config_flow.ViettelAIConfigFlow},
            clear=False,
        ),
    ):
        init_res = await options_mgr.async_init(entry.entry_id)
        assert init_res["type"] == "menu"
        menu_res = await options_mgr.async_configure(
            init_res["flow_id"],
            {"next_step_id": "remove_key"},
        )
        assert menu_res["type"] == "form"
        assert menu_res["step_id"] == "remove_key"
        final_res = await options_mgr.async_configure(
            menu_res["flow_id"],
            {CONF_KEY_ID: trial_key_dict[CONF_KEY_ID]},
        )

    assert final_res["type"] == "create_entry"
    assert entry.data[CONF_TRAI_NGHIEM_KEYS] == []
    assert entry.options[CONF_SOURCE_MODE] == SOURCE_MODEL_HUB
    assert len(hass.config_entries.update_entry_changes) == 1
    assert hass.config_entries.reload_count(entry.entry_id) == 1


async def test_unload_cancels_inflight_key_check_and_blocks_stale_issue_and_reauth() -> None:
    entry = _make_v2_entry(
        entry_id="entry-unload-race",
        trial_keys=[_make_key_dict(SOURCE_TRAI_NGHIEM, TRIAL_KEY_1, label="T1")],
        options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
    )
    hass = FakeHass([entry])

    with (
        patch(
            "custom_components.viettel_ai.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            ViettelAIClient,
            "async_validate_token",
            new=AsyncMock(return_value=None),
        ),
        patch.object(
            ViettelAIClient,
            "async_get_voices",
            new=AsyncMock(return_value=[("hn-quynhanh", "Quỳnh Anh")]),
        ),
    ):
        assert await integration.async_setup_entry(hass, entry) is True

    old_runtime = entry.runtime_data
    old_router = old_runtime.router
    button = ViettelAICheckKeysButton(entry, old_runtime)

    both_started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def _slow_401_validate(self: ViettelAIClient) -> None:
        nonlocal calls
        calls += 1
        if calls >= 2:
            both_started.set()
        await release.wait()
        raise ViettelAIAuthError("401 revoked", http_status=401)

    with patch.object(
        ViettelAIClient,
        "async_validate_token",
        new=_slow_401_validate,
    ):
        button_task = asyncio.create_task(button.async_press())
        check_task = asyncio.create_task(old_router.async_check_all_keys())
        await asyncio.wait_for(both_started.wait(), timeout=2.0)

        assert await integration.async_unload_entry(hass, entry) is True

        # Tracked button task must be cancelled and finish cleanly before release is set
        await asyncio.wait_for(button_task, timeout=2.0)

        # Let the untracked direct router check finish with 401 after unload
        release.set()
        await asyncio.wait_for(check_task, timeout=2.0)

    assert calls == 2
    assert old_runtime.active is False
    assert hass.issue_registry.issues == {}
    entry.async_start_reauth.assert_not_called()
