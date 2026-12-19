"""Config flow for the Viettel AI TTS & STT integration."""
from __future__ import annotations

import hashlib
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
    SPEED_STEP,
    VALID_SOURCE_MODES,
)
from .providers import get_effective_config, resolve_default_source_mode

_LOGGER = logging.getLogger(__name__)

_SOURCE_MODE_OPTIONS: tuple[tuple[str, str], ...] = (
    (SOURCE_TRAI_NGHIEM_TRUOC, "Gói Trải nghiệm trước (tự chuyển Model Hub)"),
    (SOURCE_TRAI_NGHIEM, "Chỉ gói Trải nghiệm"),
    (SOURCE_MODEL_HUB, "Chỉ Model Hub"),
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


def _compute_unique_id(token: str, model_hub_key: str) -> str:
    """Compute a 16-hex-char SHA-256 unique_id without exposing raw secrets."""
    if token and model_hub_key:
        seed = f"{token}:{model_hub_key}"
    elif model_hub_key:
        seed = f"mh:{model_hub_key}"
    else:
        seed = token
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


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


async def _async_validate_credentials(
    hass: Any,
    token: str,
    model_hub_key: str,
    errors: dict[str, str],
    secrets: tuple[str, ...],
) -> None:
    """Validate provided credentials via short TTS calls without logging secrets."""
    session = async_get_clientsession(hass)

    if token:
        client = ViettelAIClient(session, token)
        try:
            await client.async_validate_token()
        except ViettelAIAuthError:
            errors[CONF_TOKEN] = "invalid_auth"
        except ViettelAIQuotaError:
            errors[CONF_TOKEN] = "quota_exceeded"
        except ViettelAIConnectionError:
            errors["base"] = "cannot_connect"
        except ViettelAIError as err:
            _LOGGER.error(
                "Lỗi khi kiểm tra token gói Trải nghiệm Viettel AI: %s",
                sanitize_secrets(str(err), secrets),
            )
            errors["base"] = "unknown"
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception(
                "Lỗi không xác định khi kiểm tra token gói Trải nghiệm Viettel AI"
            )
            errors["base"] = "unknown"

    if model_hub_key and not errors:
        mh_client = ModelHubClient(session, model_hub_key)
        try:
            await mh_client.async_validate_api_key()
        except ViettelAIAuthError:
            errors[CONF_MODEL_HUB_API_KEY] = "invalid_auth"
        except ViettelAIQuotaError:
            errors[CONF_MODEL_HUB_API_KEY] = "quota_exceeded"
        except ViettelAIConnectionError:
            errors["base"] = "cannot_connect"
        except ViettelAIError as err:
            _LOGGER.error(
                "Lỗi khi kiểm tra API key Model Hub Viettel AI: %s",
                sanitize_secrets(str(err), secrets),
            )
            errors["base"] = "unknown"
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception(
                "Lỗi không xác định khi kiểm tra API key Model Hub Viettel AI"
            )
            errors["base"] = "unknown"


class ViettelAIConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Viettel AI."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step where the user configures API credentials."""
        errors: dict[str, str] = {}
        user_schema = vol.Schema(
            {
                vol.Optional(CONF_TOKEN, default=""): _build_password_selector(),
                vol.Optional(
                    CONF_MODEL_HUB_API_KEY, default=""
                ): _build_password_selector(),
                vol.Optional(
                    CONF_SOURCE_MODE, default=SOURCE_TRAI_NGHIEM_TRUOC
                ): _build_source_mode_selector(),
            }
        )

        if user_input is not None:
            raw_token = user_input.get(CONF_TOKEN)
            token = raw_token.strip() if isinstance(raw_token, str) else ""
            raw_mh_key = user_input.get(CONF_MODEL_HUB_API_KEY)
            model_hub_key = raw_mh_key.strip() if isinstance(raw_mh_key, str) else ""
            secrets = (token, model_hub_key)

            if not token and not model_hub_key:
                errors["base"] = "no_api_key"
            else:
                raw_mode = user_input.get(CONF_SOURCE_MODE)
                requested_mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
                effective_mode = _validate_source_mode(
                    requested_mode,
                    bool(token),
                    bool(model_hub_key),
                    errors,
                )

                if not errors:
                    unique_id = _compute_unique_id(token, model_hub_key)
                    await self.async_set_unique_id(unique_id)
                    self._abort_if_unique_id_configured()

                    await _async_validate_credentials(
                        self.hass,
                        token,
                        model_hub_key,
                        errors,
                        secrets,
                    )

                if not errors:
                    data: dict[str, Any] = {}
                    if token:
                        data[CONF_TOKEN] = token
                    if model_hub_key:
                        data[CONF_MODEL_HUB_API_KEY] = model_hub_key

                    return self.async_create_entry(
                        title="Viettel AI",
                        data=data,
                        options={
                            CONF_SOURCE_MODE: effective_mode,
                            CONF_VOICE: DEFAULT_VOICE,
                            CONF_SPEED: DEFAULT_SPEED,
                            CONF_FORMAT: DEFAULT_FORMAT,
                            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=user_schema,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ViettelAIOptionsFlow:
        """Return the options flow handler."""
        return ViettelAIOptionsFlow()


class ViettelAIOptionsFlow(config_entries.OptionsFlow):
    """Handle options for the Viettel AI integration."""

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

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage Viettel AI credentials, source mode, and TTS options."""
        entry = self._get_config_entry()
        current: dict[str, Any] = dict(entry.options) if entry is not None else {}
        if entry is not None:
            current_token, current_mh_key, current_mode = get_effective_config(entry)
        else:
            current_token, current_mh_key, current_mode = (
                "",
                "",
                SOURCE_TRAI_NGHIEM_TRUOC,
            )

        voices: list[tuple[str, str]] = list(DEFAULT_VOICES)
        if entry is not None and getattr(self, "hass", None) is not None:
            runtime = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
            runtime_voices = getattr(runtime, "voices", None)
            if isinstance(runtime_voices, list) and runtime_voices:
                voices = list(runtime_voices)

        voice_codes = {code for code, _ in voices}
        raw_default_voice = str(current.get(CONF_VOICE, DEFAULT_VOICE)).strip()
        if raw_default_voice in voice_codes:
            default_voice = raw_default_voice
        elif DEFAULT_VOICE in voice_codes:
            default_voice = DEFAULT_VOICE
        else:
            default_voice = voices[0][0]

        default_speed = _normalize_speed(current.get(CONF_SPEED, DEFAULT_SPEED))
        raw_default_format = (
            str(current.get(CONF_FORMAT, DEFAULT_FORMAT)).strip().lower()
        )
        default_format = (
            raw_default_format
            if raw_default_format in (FORMAT_MP3, FORMAT_WAV)
            else DEFAULT_FORMAT
        )
        default_without_filter = _parse_bool(
            current.get(CONF_WITHOUT_FILTER, DEFAULT_WITHOUT_FILTER),
            DEFAULT_WITHOUT_FILTER,
        )

        options_schema = vol.Schema(
            {
                vol.Optional(
                    CONF_TOKEN, default=current_token
                ): _build_password_selector(),
                vol.Optional(
                    CONF_MODEL_HUB_API_KEY, default=current_mh_key
                ): _build_password_selector(),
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

            if CONF_TOKEN in user_input:
                raw_token = user_input.get(CONF_TOKEN)
                new_token = raw_token.strip() if isinstance(raw_token, str) else ""
            else:
                new_token = current_token

            if CONF_MODEL_HUB_API_KEY in user_input:
                raw_mh_key = user_input.get(CONF_MODEL_HUB_API_KEY)
                new_mh_key = raw_mh_key.strip() if isinstance(raw_mh_key, str) else ""
            else:
                new_mh_key = current_mh_key

            secrets = (current_token, current_mh_key, new_token, new_mh_key)

            if not new_token and not new_mh_key:
                errors["base"] = "no_api_key"
            else:
                if CONF_SOURCE_MODE in user_input:
                    raw_mode = user_input.get(CONF_SOURCE_MODE)
                    requested_mode = (
                        raw_mode.strip() if isinstance(raw_mode, str) else ""
                    )
                else:
                    requested_mode = current_mode
                    if (
                        requested_mode not in VALID_SOURCE_MODES
                        or (requested_mode == SOURCE_TRAI_NGHIEM and not new_token)
                        or (
                            requested_mode == SOURCE_MODEL_HUB and not new_mh_key
                        )
                    ):
                        requested_mode = resolve_default_source_mode(
                            bool(new_token), bool(new_mh_key)
                        )

                effective_mode = _validate_source_mode(
                    requested_mode,
                    bool(new_token),
                    bool(new_mh_key),
                    errors,
                )

                if not errors:
                    token_to_validate = (
                        new_token if new_token and new_token != current_token else ""
                    )
                    mh_key_to_validate = (
                        new_mh_key
                        if new_mh_key and new_mh_key != current_mh_key
                        else ""
                    )
                    if token_to_validate or mh_key_to_validate:
                        await _async_validate_credentials(
                            self.hass,
                            token_to_validate,
                            mh_key_to_validate,
                            errors,
                            secrets,
                        )

            if errors:
                return self.async_show_form(
                    step_id="init",
                    data_schema=options_schema,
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
            if CONF_TOKEN in user_input or CONF_TOKEN in current:
                new_options[CONF_TOKEN] = new_token
            if CONF_MODEL_HUB_API_KEY in user_input or CONF_MODEL_HUB_API_KEY in current:
                new_options[CONF_MODEL_HUB_API_KEY] = new_mh_key

            return self.async_create_entry(
                title="",
                data=new_options,
            )

        return self.async_show_form(
            step_id="init",
            data_schema=options_schema,
        )
