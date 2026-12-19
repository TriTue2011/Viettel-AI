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
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIError,
)
from .const import (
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
    SPEED_STEP,
)

_LOGGER = logging.getLogger(__name__)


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


class ViettelAIConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Viettel AI."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step where the user enters their API token."""
        errors: dict[str, str] = {}
        user_schema = vol.Schema(
            {
                vol.Required(CONF_TOKEN): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                )
            }
        )

        if user_input is not None:
            raw_token = user_input.get(CONF_TOKEN)
            token = raw_token.strip() if isinstance(raw_token, str) else ""
            if not token:
                errors["base"] = "invalid_auth"
            else:
                unique_id = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()

                client = ViettelAIClient(async_get_clientsession(self.hass), token)
                try:
                    await client.async_validate_token()
                except ViettelAIAuthError:
                    errors["base"] = "invalid_auth"
                except ViettelAIConnectionError:
                    errors["base"] = "cannot_connect"
                except ViettelAIError as err:
                    _LOGGER.error(
                        "Lỗi khi kiểm tra token Viettel AI: %s",
                        str(err).replace(token, "***"),
                    )
                    errors["base"] = "unknown"
                except Exception:  # pylint: disable=broad-except
                    _LOGGER.exception(
                        "Lỗi không xác định khi kiểm tra token Viettel AI"
                    )
                    errors["base"] = "unknown"
                else:
                    return self.async_create_entry(
                        title="Viettel AI",
                        data={CONF_TOKEN: token},
                        options={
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
        """Manage Viettel AI TTS options."""
        entry = self._get_config_entry()
        current: dict[str, Any] = dict(entry.options) if entry is not None else {}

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

        if user_input is not None:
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

            return self.async_create_entry(
                title="",
                data={
                    CONF_VOICE: voice,
                    CONF_SPEED: speed,
                    CONF_FORMAT: audio_format,
                    CONF_WITHOUT_FILTER: without_filter,
                },
            )

        options_schema = vol.Schema(
            {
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

        return self.async_show_form(
            step_id="init",
            data_schema=options_schema,
        )
