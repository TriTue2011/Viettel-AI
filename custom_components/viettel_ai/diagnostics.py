"""Diagnostics support for the Viettel AI integration."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import sanitize_secrets
from .const import (
    CONF_KEY_VALUE,
    CONF_MODEL_HUB_API_KEY,
    CONF_TOKEN,
    OP_ANPR,
    OP_OCR,
    OP_STT,
    OP_TTS,
)
from .providers import (
    assign_effective_labels,
    get_all_entry_secrets,
    get_effective_keys_and_mode,
    mask_secret,
)

TO_REDACT = {
    "token",
    "model_hub_api_key",
    "key",
    "api_key",
    "authorization",
    "Authorization",
    CONF_TOKEN,
    CONF_MODEL_HUB_API_KEY,
    CONF_KEY_VALUE,
}

_OPERATIONS: tuple[str, ...] = (OP_TTS, OP_STT, OP_ANPR, OP_OCR)


def _sanitize_nested(value: Any, secrets: tuple[str, ...]) -> Any:
    """Recursively sanitize secrets and Bearer tokens from nested structures."""
    if isinstance(value, str):
        return sanitize_secrets(value, secrets)
    if isinstance(value, dict):
        return {
            (sanitize_secrets(k, secrets) if isinstance(k, str) else k): _sanitize_nested(
                v, secrets
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_nested(item, secrets) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_nested(item, secrets) for item in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for a Viettel AI config entry."""
    trial_keys, mh_keys, _mode = get_effective_keys_and_mode(entry)
    all_keys = [*trial_keys, *mh_keys]
    secrets = get_all_entry_secrets(entry)
    labels = assign_effective_labels(all_keys)

    keys_info: list[dict[str, Any]] = [
        {
            "group": key_cfg.group,
            "label": sanitize_secrets(labels[key_cfg.key_id], secrets),
            "masked_key": mask_secret(key_cfg.key),
            "enabled": bool(key_cfg.enabled),
            "key_id": key_cfg.key_id,
        }
        for key_cfg in all_keys
    ]

    runtime = getattr(entry, "runtime_data", None)
    runtime_info: dict[str, Any] | None = None
    if runtime is not None:
        router = runtime.router
        operations_info: dict[str, dict[str, Any]] = {
            op: {
                "last_source": router.last_source(op),
                "last_key_label": router.last_key_label(op),
                "resting_count": router.resting_key_count(op),
                "resting_keys": router.resting_key_labels(op),
                "errors_by_label": router.last_errors_by_label(op),
            }
            for op in _OPERATIONS
        }
        runtime_info = async_redact_data(
            {
                "mode": router.mode,
                "available_sources": router.available_sources,
                "enabled_key_count": router.enabled_key_count(),
                "resting_key_count": router.total_resting_key_count(),
                "resting_keys": router.all_resting_key_labels(),
                "latest_error": router.latest_error_summary(),
                "last_check_results": router.last_check_results,
                "voices_count": len(runtime.voices),
                "operations": operations_info,
            },
            TO_REDACT,
        )

    title = (
        sanitize_secrets(entry.title, secrets)
        if isinstance(entry.title, str)
        else entry.title
    )

    return _sanitize_nested(
        {
            "config_entry": {
                "entry_id": entry.entry_id,
                "version": entry.version,
                "title": title,
                "data": async_redact_data(dict(entry.data or {}), TO_REDACT),
                "options": async_redact_data(dict(entry.options or {}), TO_REDACT),
            },
            "keys": keys_info,
            "runtime": runtime_info,
        },
        secrets,
    )
