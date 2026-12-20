"""Config flow for the Viettel AI TTS & STT integration."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import inspect
import json
import logging
import math
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    ModelHubClient,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIError,
    ViettelAIQuotaError,
    sanitize_secrets,
)
from .const import (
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
    SPEED_STEP,
    VALID_SOURCE_MODES,
)
from .providers import (
    APIKeyConfig,
    assign_effective_labels,
    compute_key_id,
    get_all_entry_secrets,
    get_effective_keys_and_mode,
    mask_secret,
    normalize_key_list,
    resolve_default_source_mode,
)
from .repairs import async_clear_entry_issues

_LOGGER = logging.getLogger(__name__)

_GROUP_DISPLAY_NAMES: dict[str, str] = {
    SOURCE_TRAI_NGHIEM: "Trải nghiệm",
    SOURCE_MODEL_HUB: "Model Hub",
}

_KEY_TYPE_OPTIONS: tuple[tuple[str, str], ...] = (
    (SOURCE_TRAI_NGHIEM, "Gói Trải nghiệm"),
    (SOURCE_MODEL_HUB, "Model Hub"),
)

_SOURCE_MODE_OPTIONS: tuple[tuple[str, str], ...] = (
    (SOURCE_TRAI_NGHIEM_TRUOC, "Gói Trải nghiệm trước (tự chuyển Model Hub)"),
    (SOURCE_TRAI_NGHIEM, "Chỉ gói Trải nghiệm"),
    (SOURCE_MODEL_HUB, "Chỉ Model Hub"),
)

_DIRECTION_OPTIONS: tuple[tuple[str, str], ...] = (
    ("up", "Lên trên"),
    ("down", "Xuống dưới"),
    ("top", "Lên đầu"),
    ("bottom", "Xuống cuối"),
)

_VALID_KEY_TYPES: tuple[str, ...] = (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB)


def _format_keys_summary(
    trial_keys: list[APIKeyConfig], mh_keys: list[APIKeyConfig]
) -> str:
    """Format a secret-safe summary of configured keys."""
    all_keys = [*trial_keys, *mh_keys]
    if not all_keys:
        return "Chưa có khoá nào."

    label_map = assign_effective_labels(all_keys)
    lines: list[str] = []
    for item in all_keys:
        group_name = _GROUP_DISPLAY_NAMES.get(item.group, item.group)
        effective_label = label_map.get(item.key_id, group_name)
        status = "bật" if item.enabled else "tắt"
        lines.append(
            f"- [{group_name}] {effective_label} ({mask_secret(item.key)}) — {status}"
        )
    return "\n".join(lines)


def _compute_unique_id_from_keys(
    trial_keys: list[APIKeyConfig], mh_keys: list[APIKeyConfig]
) -> str:
    """Compute a 16-hex-char SHA-256 unique_id without exposing raw secrets."""
    payload = [
        (
            SOURCE_TRAI_NGHIEM,
            sorted(item.key.strip() for item in trial_keys if item.key.strip()),
        ),
        (
            SOURCE_MODEL_HUB,
            sorted(item.key.strip() for item in mh_keys if item.key.strip()),
        ),
    ]
    seed = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _has_duplicate_key(
    key: str, trial_keys: list[APIKeyConfig], mh_keys: list[APIKeyConfig]
) -> bool:
    """Return True if the stripped key already exists in either key group."""
    cleaned = key.strip()
    if not cleaned:
        return False
    return any(item.key.strip() == cleaned for item in (*trial_keys, *mh_keys))


def _build_key_type_selector() -> selector.SelectSelector:
    """Build the dropdown selector for choosing a credential group."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[
                selector.SelectOptionDict(value=value, label=label)
                for value, label in _KEY_TYPE_OPTIONS
            ],
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _build_source_mode_selector() -> selector.SelectSelector:
    """Build the dropdown selector for choosing the API source mode."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[
                selector.SelectOptionDict(value=value, label=label)
                for value, label in _SOURCE_MODE_OPTIONS
            ],
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _build_password_selector() -> selector.TextSelector:
    """Build a masked password text selector for API credentials."""
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )


def _build_text_selector() -> selector.TextSelector:
    """Build a plain text selector for optional key labels."""
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
    )


def _build_direction_selector() -> selector.SelectSelector:
    """Build the dropdown selector for reordering keys."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[
                selector.SelectOptionDict(value=value, label=label)
                for value, label in _DIRECTION_OPTIONS
            ],
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _build_key_picker_selector(
    trial_keys: list[APIKeyConfig],
    mh_keys: list[APIKeyConfig],
    *,
    label_map: dict[str, str] | None = None,
) -> selector.SelectSelector:
    """Build a dropdown selector listing keys by key_id with masked labels."""
    all_keys = [*trial_keys, *mh_keys]
    effective_labels = (
        label_map if label_map is not None else assign_effective_labels(all_keys)
    )
    options: list[selector.SelectOptionDict] = []
    for item in all_keys:
        group_name = _GROUP_DISPLAY_NAMES.get(item.group, item.group)
        effective_label = effective_labels.get(item.key_id, group_name)
        status = "Bật" if item.enabled else "Tắt"
        options.append(
            selector.SelectOptionDict(
                value=item.key_id,
                label=f"[{group_name}] {effective_label} ({mask_secret(item.key)}) — {status}",
            )
        )
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _move_key_in_list(
    items: list[APIKeyConfig], key_id: str, direction: str
) -> list[APIKeyConfig]:
    """Return a new list with the matching key moved in the given direction."""
    result = list(items)
    if len(result) < 2:
        return result

    idx = next((i for i, item in enumerate(result) if item.key_id == key_id), -1)
    if idx < 0:
        return result

    target = result.pop(idx)
    if direction == "up":
        new_idx = max(0, idx - 1)
    elif direction == "down":
        new_idx = min(len(result), idx + 1)
    elif direction == "top":
        new_idx = 0
    elif direction == "bottom":
        new_idx = len(result)
    else:
        new_idx = idx

    result.insert(new_idx, target)
    return result


def _normalize_speed(raw_speed: Any) -> float:
    """Convert and clamp TTS speed to valid bounds, falling back on invalid values."""
    if isinstance(raw_speed, bool):
        return DEFAULT_SPEED
    try:
        speed = float(raw_speed)
    except (TypeError, ValueError):
        return DEFAULT_SPEED
    if not math.isfinite(speed):
        return DEFAULT_SPEED
    return max(MIN_SPEED, min(MAX_SPEED, round(speed, 2)))


def _parse_bool(raw_value: Any, default: bool = DEFAULT_WITHOUT_FILTER) -> bool:
    """Parse boolean option values safely without treating 'false'/'0' as True."""
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str):
        normalized = raw_value.strip().lower()
        if normalized in ("true", "1", "yes"):
            return True
        if normalized in ("false", "0", "no"):
            return False
        return default
    if isinstance(raw_value, int):
        return raw_value != 0 if raw_value in (0, 1) else default
    return default


def _validate_source_mode(
    requested_mode: str,
    has_token: bool,
    has_model_hub_key: bool,
    errors: dict[str, str],
) -> str:
    """Validate requested source mode and return the normalized effective mode."""
    if requested_mode == SOURCE_TRAI_NGHIEM and not has_token:
        errors[CONF_SOURCE_MODE] = "source_not_configured"
        return requested_mode
    if requested_mode == SOURCE_MODEL_HUB and not has_model_hub_key:
        errors[CONF_SOURCE_MODE] = "source_not_configured"
        return requested_mode
    if (
        requested_mode == SOURCE_TRAI_NGHIEM_TRUOC
        or not requested_mode
        or requested_mode not in VALID_SOURCE_MODES
    ):
        return resolve_default_source_mode(has_token, has_model_hub_key)
    return requested_mode


def _normalize_options_after_key_change(
    options: dict[str, Any],
    trial_keys: list[APIKeyConfig],
    mh_keys: list[APIKeyConfig],
) -> dict[str, Any]:
    """Preserve TTS options and adjust source_mode if a pinned group has no enabled key."""
    has_trial = any(item.enabled for item in trial_keys)
    has_mh = any(item.enabled for item in mh_keys)

    raw_mode = options.get(CONF_SOURCE_MODE)
    mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
    if mode not in VALID_SOURCE_MODES:
        mode = resolve_default_source_mode(has_trial, has_mh)
    elif mode == SOURCE_TRAI_NGHIEM and not has_trial and has_mh:
        mode = SOURCE_MODEL_HUB
    elif mode == SOURCE_MODEL_HUB and not has_mh and has_trial:
        mode = SOURCE_TRAI_NGHIEM

    raw_voice = options.get(CONF_VOICE, DEFAULT_VOICE)
    voice = raw_voice.strip() if isinstance(raw_voice, str) else ""
    if not voice:
        voice = DEFAULT_VOICE

    speed = _normalize_speed(options.get(CONF_SPEED, DEFAULT_SPEED))

    raw_format = options.get(CONF_FORMAT, DEFAULT_FORMAT)
    audio_format = raw_format.strip().lower() if isinstance(raw_format, str) else ""
    if audio_format not in (FORMAT_MP3, FORMAT_WAV):
        audio_format = DEFAULT_FORMAT

    without_filter = _parse_bool(
        options.get(CONF_WITHOUT_FILTER, DEFAULT_WITHOUT_FILTER),
        DEFAULT_WITHOUT_FILTER,
    )

    return {
        CONF_SOURCE_MODE: mode,
        CONF_VOICE: voice,
        CONF_SPEED: speed,
        CONF_FORMAT: audio_format,
        CONF_WITHOUT_FILTER: without_filter,
    }


def _build_v2_data(
    entry: config_entries.ConfigEntry,
    trial_keys: list[APIKeyConfig],
    mh_keys: list[APIKeyConfig],
) -> dict[str, Any]:
    """Build normalized v2 entry.data dict without legacy v1 single-key fields."""
    new_data: dict[str, Any] = dict(entry.data) if entry.data else {}
    new_data.pop(CONF_TOKEN, None)
    new_data.pop(CONF_MODEL_HUB_API_KEY, None)
    new_data[CONF_TRAI_NGHIEM_KEYS] = normalize_key_list(
        trial_keys, SOURCE_TRAI_NGHIEM
    )
    new_data[CONF_MODEL_HUB_KEYS] = normalize_key_list(mh_keys, SOURCE_MODEL_HUB)
    return new_data


async def _async_reload_entry(hass: Any, entry_id: str) -> None:
    """Reload a config entry once, preferring async_schedule_reload when available."""
    schedule_reload = getattr(hass.config_entries, "async_schedule_reload", None)
    if callable(schedule_reload):
        schedule_reload(entry_id)
        return
    await hass.config_entries.async_reload(entry_id)


async def _async_save_entry_and_reload(
    hass: Any,
    entry: config_entries.ConfigEntry | None,
    *,
    data: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
) -> bool:
    """Persist entry data and/or options in one update and reload once if changed."""
    if hass is None or entry is None:
        return False
    update_kwargs: dict[str, Any] = {}
    if data is not None:
        update_kwargs["data"] = data
    if options is not None:
        update_kwargs["options"] = options
    if not update_kwargs:
        return False
    changed = hass.config_entries.async_update_entry(entry, **update_kwargs)
    if changed:
        await _async_reload_entry(hass, entry.entry_id)
    return bool(changed)


async def _async_validate_single_key(
    hass: Any,
    key_type: str,
    key_value: str,
    secrets: tuple[str, ...],
    errors: dict[str, str],
) -> None:
    """Validate a single API key via a short TTS call without logging secrets."""
    session = async_get_clientsession(hass)
    all_secrets = (*secrets, key_value)
    group_name = _GROUP_DISPLAY_NAMES.get(key_type, key_type)

    try:
        if key_type == SOURCE_TRAI_NGHIEM:
            await ViettelAIClient(session, key_value).async_validate_token()
        else:
            await ModelHubClient(session, key_value).async_validate_api_key()
    except ViettelAIAuthError:
        errors[CONF_KEY_VALUE] = "invalid_auth"
    except ViettelAIQuotaError:
        errors[CONF_KEY_VALUE] = "quota_exceeded"
    except ViettelAIConnectionError:
        errors["base"] = "cannot_connect"
    except ViettelAIError as err:
        _LOGGER.error(
            "Lỗi khi kiểm tra khoá %s Viettel AI: %s",
            group_name,
            sanitize_secrets(str(err), all_secrets),
        )
        errors["base"] = "unknown"
    except Exception:  # pylint: disable=broad-except
        _LOGGER.exception("Lỗi không xác định khi kiểm tra khoá %s Viettel AI", group_name)
        errors["base"] = "unknown"


class ViettelAIConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a multi-step config flow for Viettel AI."""

    VERSION = CONFIG_ENTRY_VERSION

    def __init__(self) -> None:
        """Initialize temporary multi-key flow state."""
        super().__init__()
        self._trial_keys: list[APIKeyConfig] = []
        self._mh_keys: list[APIKeyConfig] = []
        self._pending_key_type: str = SOURCE_TRAI_NGHIEM

    def _get_entry_from_context(
        self,
        *,
        getter_name: str,
    ) -> config_entries.ConfigEntry | None:
        """Retrieve target config entry via core ConfigFlow helper or legacy fallback."""
        getter = getattr(self, getter_name, None)
        if callable(getter):
            try:
                entry = getter()
            except (
                KeyError,
                ValueError,
                AssertionError,
                LookupError,
                config_entries.UnknownEntry,
            ):
                entry = None
            if entry is not None:
                return entry

        entry_id = (
            self.context.get("entry_id")
            if isinstance(self.context, Mapping)
            else None
        )
        if not entry_id or getattr(self, "hass", None) is None:
            return None
        return self.hass.config_entries.async_get_entry(entry_id)

    def _get_reauth_target_entry(self) -> config_entries.ConfigEntry | None:
        """Return the config entry targeted by the active reauth flow."""
        return self._get_entry_from_context(
            getter_name="_get_reauth_entry",
        )

    def _get_reconfigure_target_entry(self) -> config_entries.ConfigEntry | None:
        """Return the config entry targeted by the active reconfigure flow."""
        return self._get_entry_from_context(
            getter_name="_get_reconfigure_entry",
        )

    async def _async_update_reload_and_abort(
        self,
        entry: config_entries.ConfigEntry,
        *,
        data: dict[str, Any],
        options: dict[str, Any] | None = None,
        reason: str,
    ) -> FlowResult:
        """Update config entry, reload it, and abort consistently across HA versions."""
        core_helper = getattr(super(), "async_update_reload_and_abort", None)
        if callable(core_helper):
            kwargs: dict[str, Any] = {"data": data, "reason": reason}
            if options is not None:
                kwargs["options"] = options
            result = core_helper(entry, **kwargs)
            if inspect.isawaitable(result):
                return await result
            return result

        update_kwargs: dict[str, Any] = {"data": data}
        if options is not None:
            update_kwargs["options"] = options
        self.hass.config_entries.async_update_entry(entry, **update_kwargs)
        await _async_reload_entry(self.hass, entry.entry_id)
        return self.async_abort(reason=reason)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Select which credential group to add next."""
        if user_input is not None:
            raw_type = user_input.get(CONF_KEY_TYPE)
            key_type = raw_type.strip() if isinstance(raw_type, str) else ""
            self._pending_key_type = (
                key_type if key_type in _VALID_KEY_TYPES else SOURCE_TRAI_NGHIEM
            )
            return await self.async_step_add_key()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_KEY_TYPE, default=self._pending_key_type
                ): _build_key_type_selector(),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            description_placeholders={
                "keys_summary": _format_keys_summary(self._trial_keys, self._mh_keys)
            },
        )

    async def async_step_add_key(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Prompt for a single API key and optional label, then validate it."""
        key_type = (
            self._pending_key_type
            if self._pending_key_type in _VALID_KEY_TYPES
            else SOURCE_TRAI_NGHIEM
        )
        key_type_name = _GROUP_DISPLAY_NAMES.get(key_type, key_type)
        errors: dict[str, str] = {}

        if user_input is not None:
            raw_val = user_input.get(CONF_KEY_VALUE)
            key_val = raw_val.strip() if isinstance(raw_val, str) else ""
            raw_label = user_input.get(CONF_KEY_LABEL)
            label = raw_label.strip() if isinstance(raw_label, str) else ""

            if not key_val:
                errors[CONF_KEY_VALUE] = "empty_key"
            elif _has_duplicate_key(key_val, self._trial_keys, self._mh_keys):
                errors[CONF_KEY_VALUE] = "duplicate_key"
            else:
                secrets = tuple(
                    item.key for item in (*self._trial_keys, *self._mh_keys)
                ) + (key_val,)
                await _async_validate_single_key(
                    self.hass, key_type, key_val, secrets, errors
                )

            if not errors:
                new_key = APIKeyConfig(
                    key_id=compute_key_id(key_type, key_val),
                    group=key_type,
                    key=key_val,
                    label=label,
                    enabled=True,
                )
                if key_type == SOURCE_TRAI_NGHIEM:
                    self._trial_keys.append(new_key)
                else:
                    self._mh_keys.append(new_key)
                return await self.async_step_more()

        schema = vol.Schema(
            {
                vol.Required(CONF_KEY_VALUE, default=""): _build_password_selector(),
                vol.Optional(CONF_KEY_LABEL, default=""): _build_text_selector(),
            }
        )
        return self.async_show_form(
            step_id="add_key",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "key_type_name": key_type_name,
                "keys_summary": _format_keys_summary(self._trial_keys, self._mh_keys),
            },
        )

    async def async_step_more(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask whether to add another key or finish setup with a source mode."""
        has_trial = bool(self._trial_keys)
        has_mh = bool(self._mh_keys)
        default_mode = resolve_default_source_mode(has_trial, has_mh)
        errors: dict[str, str] = {}

        if user_input is not None:
            add_another = _parse_bool(user_input.get(CONF_ADD_ANOTHER, False), False)
            if add_another:
                return await self.async_step_user()

            raw_mode = user_input.get(CONF_SOURCE_MODE)
            requested_mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
            effective_mode = _validate_source_mode(
                requested_mode, has_trial, has_mh, errors
            )
            if not errors:
                unique_id = _compute_unique_id_from_keys(
                    self._trial_keys, self._mh_keys
                )
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title="Viettel AI",
                    data={
                        CONF_TRAI_NGHIEM_KEYS: [
                            item.to_dict() for item in self._trial_keys
                        ],
                        CONF_MODEL_HUB_KEYS: [
                            item.to_dict() for item in self._mh_keys
                        ],
                    },
                    options={
                        CONF_SOURCE_MODE: effective_mode,
                        CONF_VOICE: DEFAULT_VOICE,
                        CONF_SPEED: DEFAULT_SPEED,
                        CONF_FORMAT: DEFAULT_FORMAT,
                        CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
                    },
                )

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ADD_ANOTHER, default=False
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_SOURCE_MODE, default=default_mode
                ): _build_source_mode_selector(),
            }
        )
        return self.async_show_form(
            step_id="more",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "keys_summary": _format_keys_summary(self._trial_keys, self._mh_keys)
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> FlowResult:
        """Handle reauthentication when configured credentials fail."""
        _ = entry_data
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Prompt for a valid credential to reauthenticate an existing entry."""
        entry = self._get_reauth_target_entry()
        if entry is None:
            return self.async_abort(reason="unknown")

        raw_trial, raw_mh, mode = get_effective_keys_and_mode(entry)
        trial_keys = list(raw_trial)
        mh_keys = list(raw_mh)
        default_key_type = (
            SOURCE_MODEL_HUB
            if mode == SOURCE_MODEL_HUB or (not trial_keys and mh_keys)
            else SOURCE_TRAI_NGHIEM
        )
        selected_key_type = default_key_type
        errors: dict[str, str] = {}

        if user_input is not None:
            raw_type = user_input.get(CONF_KEY_TYPE)
            key_type = raw_type.strip() if isinstance(raw_type, str) else ""
            if key_type not in _VALID_KEY_TYPES:
                key_type = default_key_type
            selected_key_type = key_type

            raw_val = user_input.get(CONF_KEY_VALUE)
            key_val = raw_val.strip() if isinstance(raw_val, str) else ""
            raw_label = user_input.get(CONF_KEY_LABEL)
            label = raw_label.strip() if isinstance(raw_label, str) else ""

            same_group = (
                trial_keys if key_type == SOURCE_TRAI_NGHIEM else mh_keys
            )
            other_group = (
                mh_keys if key_type == SOURCE_TRAI_NGHIEM else trial_keys
            )

            if not key_val:
                errors[CONF_KEY_VALUE] = "empty_key"
            elif any(item.key.strip() == key_val for item in other_group):
                errors[CONF_KEY_VALUE] = "duplicate_key"
            else:
                secrets = (*get_all_entry_secrets(entry), key_val)
                await _async_validate_single_key(
                    self.hass, key_type, key_val, secrets, errors
                )

            if not errors:
                existing = next(
                    (item for item in same_group if item.key.strip() == key_val),
                    None,
                )
                if existing is not None:
                    updated_key = APIKeyConfig(
                        key_id=existing.key_id,
                        group=key_type,
                        key=key_val,
                        label=label if label else existing.label,
                        enabled=True,
                    )
                    updated_group = [
                        updated_key,
                        *(
                            item
                            for item in same_group
                            if item.key_id != existing.key_id
                        ),
                    ]
                else:
                    new_key = APIKeyConfig(
                        key_id=compute_key_id(key_type, key_val),
                        group=key_type,
                        key=key_val,
                        label=label,
                        enabled=True,
                    )
                    updated_group = [new_key, *same_group]

                if key_type == SOURCE_TRAI_NGHIEM:
                    trial_keys = updated_group
                else:
                    mh_keys = updated_group

                raw_options = dict(entry.options) if entry.options else {}
                new_options = _normalize_options_after_key_change(
                    raw_options, trial_keys, mh_keys
                )
                if (
                    new_options.get(CONF_SOURCE_MODE)
                    in (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB)
                    and new_options[CONF_SOURCE_MODE] != key_type
                ):
                    new_options[CONF_SOURCE_MODE] = key_type
                new_data = _build_v2_data(entry, trial_keys, mh_keys)
                async_clear_entry_issues(self.hass, entry.entry_id)
                return await self._async_update_reload_and_abort(
                    entry,
                    data=new_data,
                    options=new_options,
                    reason="reauth_successful",
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_KEY_TYPE, default=selected_key_type
                ): _build_key_type_selector(),
                vol.Required(CONF_KEY_VALUE, default=""): _build_password_selector(),
                vol.Optional(CONF_KEY_LABEL, default=""): _build_text_selector(),
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "keys_summary": _format_keys_summary(trial_keys, mh_keys)
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Reconfigure source mode and optionally add a new validated key."""
        entry = self._get_reconfigure_target_entry()
        if entry is None:
            return self.async_abort(reason="unknown")

        raw_trial, raw_mh, current_mode = get_effective_keys_and_mode(entry)
        trial_keys = list(raw_trial)
        mh_keys = list(raw_mh)
        raw_options = dict(entry.options) if entry.options else {}
        selected_mode = current_mode
        selected_key_type = SOURCE_TRAI_NGHIEM
        errors: dict[str, str] = {}

        if user_input is not None:
            raw_mode = user_input.get(CONF_SOURCE_MODE)
            requested_mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
            if requested_mode in VALID_SOURCE_MODES:
                selected_mode = requested_mode

            raw_type = user_input.get(CONF_KEY_TYPE)
            key_type = raw_type.strip() if isinstance(raw_type, str) else ""
            if key_type not in _VALID_KEY_TYPES:
                key_type = SOURCE_TRAI_NGHIEM
            selected_key_type = key_type

            raw_val = user_input.get(CONF_KEY_VALUE)
            key_val = raw_val.strip() if isinstance(raw_val, str) else ""
            raw_label = user_input.get(CONF_KEY_LABEL)
            label = raw_label.strip() if isinstance(raw_label, str) else ""

            candidate_trial = list(trial_keys)
            candidate_mh = list(mh_keys)
            if key_val:
                if _has_duplicate_key(key_val, trial_keys, mh_keys):
                    errors[CONF_KEY_VALUE] = "duplicate_key"
                else:
                    secrets = (*get_all_entry_secrets(entry), key_val)
                    await _async_validate_single_key(
                        self.hass, key_type, key_val, secrets, errors
                    )
                    if not errors:
                        new_key = APIKeyConfig(
                            key_id=compute_key_id(key_type, key_val),
                            group=key_type,
                            key=key_val,
                            label=label,
                            enabled=True,
                        )
                        if key_type == SOURCE_TRAI_NGHIEM:
                            candidate_trial.insert(0, new_key)
                        else:
                            candidate_mh.insert(0, new_key)

            effective_mode = requested_mode
            if not errors:
                has_trial = any(item.enabled for item in candidate_trial)
                has_mh = any(item.enabled for item in candidate_mh)
                if not has_trial and not has_mh:
                    errors["base"] = "no_api_key"
                else:
                    effective_mode = _validate_source_mode(
                        requested_mode, has_trial, has_mh, errors
                    )

            if not errors:
                new_data = _build_v2_data(entry, candidate_trial, candidate_mh)
                new_options = _normalize_options_after_key_change(
                    raw_options, candidate_trial, candidate_mh
                )
                new_options[CONF_SOURCE_MODE] = effective_mode
                async_clear_entry_issues(self.hass, entry.entry_id)
                return await self._async_update_reload_and_abort(
                    entry,
                    data=new_data,
                    options=new_options,
                    reason="reconfigure_successful",
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SOURCE_MODE, default=selected_mode
                ): _build_source_mode_selector(),
                vol.Optional(
                    CONF_KEY_TYPE, default=selected_key_type
                ): _build_key_type_selector(),
                vol.Optional(CONF_KEY_VALUE, default=""): _build_password_selector(),
                vol.Optional(CONF_KEY_LABEL, default=""): _build_text_selector(),
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "keys_summary": _format_keys_summary(trial_keys, mh_keys)
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ViettelAIOptionsFlow:
        """Return the options flow handler."""
        return ViettelAIOptionsFlow()


class ViettelAIOptionsFlow(config_entries.OptionsFlow):
    """Handle multi-key management and TTS options for Viettel AI."""

    def __init__(self) -> None:
        """Initialize temporary options flow selection state."""
        super().__init__()
        self._selected_key_id: str = ""

    def _get_config_entry(self) -> config_entries.ConfigEntry | None:
        """Retrieve the associated config entry across HA versions."""
        try:
            entry = getattr(self, "config_entry", None)
        except AttributeError:
            entry = None

        if (
            entry is None
            and getattr(self, "hass", None) is not None
            and getattr(self, "handler", None) is not None
        ):
            entry = self.hass.config_entries.async_get_entry(self.handler)
        return entry

    def _load_state(
        self,
    ) -> tuple[
        config_entries.ConfigEntry | None,
        list[APIKeyConfig],
        list[APIKeyConfig],
        str,
        dict[str, Any],
    ]:
        """Load current entry, normalized key lists, effective mode, and base options."""
        entry = self._get_config_entry()
        raw_options: dict[str, Any] = (
            dict(entry.options) if entry is not None and entry.options else {}
        )
        if entry is not None:
            trial_keys, mh_keys, mode = get_effective_keys_and_mode(entry)
        else:
            trial_keys, mh_keys, mode = [], [], SOURCE_TRAI_NGHIEM_TRUOC

        raw_voice = raw_options.get(CONF_VOICE, DEFAULT_VOICE)
        voice = raw_voice.strip() if isinstance(raw_voice, str) else ""
        if not voice:
            voice = DEFAULT_VOICE

        speed = _normalize_speed(raw_options.get(CONF_SPEED, DEFAULT_SPEED))

        raw_format = raw_options.get(CONF_FORMAT, DEFAULT_FORMAT)
        audio_format = (
            raw_format.strip().lower() if isinstance(raw_format, str) else ""
        )
        if audio_format not in (FORMAT_MP3, FORMAT_WAV):
            audio_format = DEFAULT_FORMAT

        without_filter = _parse_bool(
            raw_options.get(CONF_WITHOUT_FILTER, DEFAULT_WITHOUT_FILTER),
            DEFAULT_WITHOUT_FILTER,
        )

        base_options: dict[str, Any] = {
            CONF_SOURCE_MODE: mode,
            CONF_VOICE: voice,
            CONF_SPEED: speed,
            CONF_FORMAT: audio_format,
            CONF_WITHOUT_FILTER: without_filter,
        }
        return (entry, list(trial_keys), list(mh_keys), mode, base_options)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show the options menu for managing keys and TTS settings."""
        _, trial_keys, mh_keys, _, _ = self._load_state()
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "add_key",
                "edit_key",
                "reorder_keys",
                "remove_key",
                "settings",
            ],
            description_placeholders={
                "keys_summary": _format_keys_summary(trial_keys, mh_keys)
            },
        )

    async def async_step_add_key(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Add and validate a new API key in either group."""
        entry, trial_keys, mh_keys, _, base_options = self._load_state()
        errors: dict[str, str] = {}

        if user_input is not None:
            raw_type = user_input.get(CONF_KEY_TYPE)
            key_type = raw_type.strip() if isinstance(raw_type, str) else ""
            if key_type not in _VALID_KEY_TYPES:
                key_type = SOURCE_TRAI_NGHIEM

            raw_val = user_input.get(CONF_KEY_VALUE)
            key_val = raw_val.strip() if isinstance(raw_val, str) else ""
            raw_label = user_input.get(CONF_KEY_LABEL)
            label = raw_label.strip() if isinstance(raw_label, str) else ""

            if not key_val:
                errors[CONF_KEY_VALUE] = "empty_key"
            elif _has_duplicate_key(key_val, trial_keys, mh_keys):
                errors[CONF_KEY_VALUE] = "duplicate_key"
            else:
                secrets = tuple(item.key for item in (*trial_keys, *mh_keys)) + (
                    key_val,
                )
                await _async_validate_single_key(
                    self.hass, key_type, key_val, secrets, errors
                )

            if not errors:
                new_key = APIKeyConfig(
                    key_id=compute_key_id(key_type, key_val),
                    group=key_type,
                    key=key_val,
                    label=label,
                    enabled=True,
                )
                if key_type == SOURCE_TRAI_NGHIEM:
                    trial_keys.append(new_key)
                else:
                    mh_keys.append(new_key)

                new_options = _normalize_options_after_key_change(
                    base_options, trial_keys, mh_keys
                )
                await _async_save_entry_and_reload(
                    self.hass,
                    entry,
                    data=(
                        _build_v2_data(entry, trial_keys, mh_keys)
                        if entry is not None
                        else None
                    ),
                    options=new_options,
                )
                return self.async_create_entry(title="", data=new_options)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_KEY_TYPE, default=SOURCE_TRAI_NGHIEM
                ): _build_key_type_selector(),
                vol.Required(CONF_KEY_VALUE, default=""): _build_password_selector(),
                vol.Optional(CONF_KEY_LABEL, default=""): _build_text_selector(),
            }
        )
        return self.async_show_form(
            step_id="add_key",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "keys_summary": _format_keys_summary(trial_keys, mh_keys)
            },
        )

    async def async_step_edit_key(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Select a configured key to edit its label or enabled status."""
        _, trial_keys, mh_keys, _, _ = self._load_state()
        all_keys = [*trial_keys, *mh_keys]
        if not all_keys:
            return self.async_show_form(
                step_id="edit_key",
                data_schema=vol.Schema({}),
                errors={"base": "no_api_key"},
                description_placeholders={
                    "keys_summary": _format_keys_summary(trial_keys, mh_keys)
                },
            )

        errors: dict[str, str] = {}
        if user_input is not None:
            raw_id = user_input.get(CONF_KEY_ID)
            selected_id = raw_id.strip() if isinstance(raw_id, str) else ""
            if any(item.key_id == selected_id for item in all_keys):
                self._selected_key_id = selected_id
                return await self.async_step_edit_key_detail()
            errors[CONF_KEY_ID] = "unknown"

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_KEY_ID, default=all_keys[0].key_id
                ): _build_key_picker_selector(trial_keys, mh_keys),
            }
        )
        return self.async_show_form(
            step_id="edit_key",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "keys_summary": _format_keys_summary(trial_keys, mh_keys)
            },
        )

    async def async_step_edit_key_detail(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Edit the label and enabled state of the selected key without API calls."""
        entry, trial_keys, mh_keys, _, base_options = self._load_state()
        target = next(
            (
                item
                for item in (*trial_keys, *mh_keys)
                if item.key_id == self._selected_key_id
            ),
            None,
        )
        if target is None:
            return await self.async_step_edit_key()

        if user_input is not None:
            raw_label = user_input.get(CONF_KEY_LABEL, target.label)
            new_label = raw_label.strip() if isinstance(raw_label, str) else ""
            new_enabled = _parse_bool(
                user_input.get(CONF_KEY_ENABLED, target.enabled), target.enabled
            )

            updated = APIKeyConfig(
                key_id=target.key_id,
                group=target.group,
                key=target.key,
                label=new_label,
                enabled=new_enabled,
            )
            new_trial = [
                updated if item.key_id == target.key_id else item
                for item in trial_keys
            ]
            new_mh = [
                updated if item.key_id == target.key_id else item for item in mh_keys
            ]

            new_options = _normalize_options_after_key_change(
                base_options, new_trial, new_mh
            )
            await _async_save_entry_and_reload(
                self.hass,
                entry,
                data=(
                    _build_v2_data(entry, new_trial, new_mh)
                    if entry is not None
                    else None
                ),
                options=new_options,
            )
            return self.async_create_entry(title="", data=new_options)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_KEY_LABEL, default=target.label
                ): _build_text_selector(),
                vol.Required(
                    CONF_KEY_ENABLED, default=target.enabled
                ): selector.BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="edit_key_detail",
            data_schema=schema,
            description_placeholders={
                "masked_key": mask_secret(target.key),
                "key_type_name": _GROUP_DISPLAY_NAMES.get(target.group, target.group),
            },
        )

    async def async_step_reorder_keys(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Reorder keys within a group that has at least two keys."""
        entry, trial_keys, mh_keys, _, base_options = self._load_state()
        eligible_trial = trial_keys if len(trial_keys) >= 2 else []
        eligible_mh = mh_keys if len(mh_keys) >= 2 else []
        eligible_all = [*eligible_trial, *eligible_mh]

        if not eligible_all:
            return self.async_show_form(
                step_id="reorder_keys",
                data_schema=vol.Schema({}),
                errors={"base": "not_enough_keys"},
                description_placeholders={
                    "keys_summary": _format_keys_summary(trial_keys, mh_keys)
                },
            )

        errors: dict[str, str] = {}
        if user_input is not None:
            raw_id = user_input.get(CONF_KEY_ID)
            selected_id = raw_id.strip() if isinstance(raw_id, str) else ""
            raw_dir = user_input.get(CONF_MOVE_DIRECTION)
            direction = raw_dir.strip() if isinstance(raw_dir, str) else ""

            if any(item.key_id == selected_id for item in eligible_trial):
                trial_keys = _move_key_in_list(trial_keys, selected_id, direction)
            elif any(item.key_id == selected_id for item in eligible_mh):
                mh_keys = _move_key_in_list(mh_keys, selected_id, direction)
            else:
                errors[CONF_KEY_ID] = "unknown"

            if not errors:
                new_options = _normalize_options_after_key_change(
                    base_options, trial_keys, mh_keys
                )
                await _async_save_entry_and_reload(
                    self.hass,
                    entry,
                    data=(
                        _build_v2_data(entry, trial_keys, mh_keys)
                        if entry is not None
                        else None
                    ),
                    options=new_options,
                )
                return self.async_create_entry(title="", data=new_options)

        label_map = assign_effective_labels([*trial_keys, *mh_keys])
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_KEY_ID, default=eligible_all[0].key_id
                ): _build_key_picker_selector(
                    eligible_trial, eligible_mh, label_map=label_map
                ),
                vol.Required(
                    CONF_MOVE_DIRECTION, default="up"
                ): _build_direction_selector(),
            }
        )
        return self.async_show_form(
            step_id="reorder_keys",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "keys_summary": _format_keys_summary(trial_keys, mh_keys)
            },
        )

    async def async_step_remove_key(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Remove a configured key while ensuring at least one key remains."""
        entry, trial_keys, mh_keys, _, base_options = self._load_state()
        all_keys = [*trial_keys, *mh_keys]
        if not all_keys:
            return self.async_show_form(
                step_id="remove_key",
                data_schema=vol.Schema({}),
                errors={"base": "no_api_key"},
                description_placeholders={
                    "keys_summary": _format_keys_summary(trial_keys, mh_keys)
                },
            )

        errors: dict[str, str] = {}
        if user_input is not None:
            if len(all_keys) <= 1:
                errors["base"] = "no_api_key"
            else:
                raw_id = user_input.get(CONF_KEY_ID)
                selected_id = raw_id.strip() if isinstance(raw_id, str) else ""
                new_trial = [item for item in trial_keys if item.key_id != selected_id]
                new_mh = [item for item in mh_keys if item.key_id != selected_id]
                if len(new_trial) + len(new_mh) == len(all_keys):
                    errors[CONF_KEY_ID] = "unknown"
                else:
                    new_options = _normalize_options_after_key_change(
                        base_options, new_trial, new_mh
                    )
                    await _async_save_entry_and_reload(
                        self.hass,
                        entry,
                        data=(
                            _build_v2_data(entry, new_trial, new_mh)
                            if entry is not None
                            else None
                        ),
                        options=new_options,
                    )
                    return self.async_create_entry(title="", data=new_options)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_KEY_ID, default=all_keys[0].key_id
                ): _build_key_picker_selector(trial_keys, mh_keys),
            }
        )
        return self.async_show_form(
            step_id="remove_key",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "keys_summary": _format_keys_summary(trial_keys, mh_keys)
            },
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Update source selection mode and default TTS options."""
        entry, trial_keys, mh_keys, current_mode, base_options = self._load_state()
        has_trial = any(item.enabled for item in trial_keys)
        has_mh = any(item.enabled for item in mh_keys)

        voices: list[tuple[str, str]] = list(DEFAULT_VOICES)
        if entry is not None:
            runtime = getattr(entry, "runtime_data", None)
            runtime_voices = getattr(runtime, "voices", None)
            if isinstance(runtime_voices, list) and runtime_voices:
                voices = list(runtime_voices)

        voice_codes = {code for code, _ in voices}
        raw_default_voice = str(base_options.get(CONF_VOICE, DEFAULT_VOICE)).strip()
        if raw_default_voice in voice_codes:
            default_voice = raw_default_voice
        elif DEFAULT_VOICE in voice_codes:
            default_voice = DEFAULT_VOICE
        else:
            default_voice = voices[0][0]

        default_speed = _normalize_speed(base_options.get(CONF_SPEED, DEFAULT_SPEED))
        default_format = str(base_options.get(CONF_FORMAT, DEFAULT_FORMAT))
        default_without_filter = _parse_bool(
            base_options.get(CONF_WITHOUT_FILTER, DEFAULT_WITHOUT_FILTER),
            DEFAULT_WITHOUT_FILTER,
        )

        settings_schema = vol.Schema(
            {
                vol.Required(
                    CONF_SOURCE_MODE, default=current_mode
                ): _build_source_mode_selector(),
                vol.Required(CONF_VOICE, default=default_voice): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=code, label=label)
                            for code, label in voices
                        ],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_SPEED, default=default_speed): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=MIN_SPEED,
                        max=MAX_SPEED,
                        step=SPEED_STEP,
                        mode=selector.NumberSelectorMode.SLIDER,
                    )
                ),
                vol.Required(
                    CONF_FORMAT, default=default_format
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=FORMAT_MP3, label="MP3"),
                            selector.SelectOptionDict(value=FORMAT_WAV, label="WAV"),
                        ],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_WITHOUT_FILTER, default=default_without_filter
                ): selector.BooleanSelector(),
            }
        )

        if user_input is not None:
            errors: dict[str, str] = {}

            if CONF_SOURCE_MODE in user_input:
                raw_mode = user_input.get(CONF_SOURCE_MODE)
                requested_mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
            else:
                requested_mode = current_mode
                if (
                    requested_mode not in VALID_SOURCE_MODES
                    or (requested_mode == SOURCE_TRAI_NGHIEM and not has_trial)
                    or (requested_mode == SOURCE_MODEL_HUB and not has_mh)
                ):
                    requested_mode = resolve_default_source_mode(has_trial, has_mh)

            effective_mode = _validate_source_mode(
                requested_mode, has_trial, has_mh, errors
            )
            if errors:
                return self.async_show_form(
                    step_id="settings",
                    data_schema=settings_schema,
                    errors=errors,
                )

            raw_voice = user_input.get(CONF_VOICE, default_voice)
            voice = raw_voice.strip() if isinstance(raw_voice, str) else ""
            if not voice or voice not in voice_codes:
                voice = default_voice

            speed = _normalize_speed(user_input.get(CONF_SPEED, DEFAULT_SPEED))

            raw_format = user_input.get(CONF_FORMAT, DEFAULT_FORMAT)
            audio_format = (
                raw_format.strip().lower() if isinstance(raw_format, str) else ""
            )
            if audio_format not in (FORMAT_MP3, FORMAT_WAV):
                audio_format = DEFAULT_FORMAT

            without_filter = _parse_bool(
                user_input.get(CONF_WITHOUT_FILTER, DEFAULT_WITHOUT_FILTER),
                DEFAULT_WITHOUT_FILTER,
            )

            new_options: dict[str, Any] = {
                CONF_SOURCE_MODE: effective_mode,
                CONF_VOICE: voice,
                CONF_SPEED: speed,
                CONF_FORMAT: audio_format,
                CONF_WITHOUT_FILTER: without_filter,
            }
            await _async_save_entry_and_reload(
                self.hass,
                entry,
                options=new_options,
            )
            return self.async_create_entry(title="", data=new_options)

        return self.async_show_form(
            step_id="settings",
            data_schema=settings_schema,
        )
