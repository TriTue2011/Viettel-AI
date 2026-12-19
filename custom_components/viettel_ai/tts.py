"""Text-to-Speech entity platform for the Viettel AI integration."""
from __future__ import annotations

from collections.abc import Mapping
import logging
import math
from typing import TYPE_CHECKING, Any

from homeassistant.components.tts import TextToSpeechEntity, TtsAudioType, Voice
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import ViettelAIError
from .audio import concat_mp3, concat_wav, split_text_for_tts
from .entity import thiet_bi_viettel
from .const import (
    CONF_FORMAT,
    CONF_SPEED,
    CONF_VOICE,
    CONF_WITHOUT_FILTER,
    DEFAULT_FORMAT,
    DEFAULT_LANGUAGE,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    DEFAULT_WITHOUT_FILTER,
    DOMAIN,
    FORMAT_MP3,
    FORMAT_WAV,
    MAX_SPEED,
    MIN_SPEED,
    SUPPORTED_LANGUAGES,
    TTS_MAX_CHARS,
)
from .providers import TTSOptions

if TYPE_CHECKING:
    from . import ViettelAIRuntimeData

_LOGGER = logging.getLogger(__name__)


def _parse_voice(raw_voice: Any) -> str:
    """Validate and normalize the TTS voice option."""
    if not isinstance(raw_voice, str) or not raw_voice.strip():
        raise HomeAssistantError("Giọng đọc không hợp lệ hoặc bị để trống")
    return raw_voice.strip()


def _parse_speed(raw_speed: Any) -> float:
    """Validate and normalize the TTS speech speed option."""
    if isinstance(raw_speed, bool):
        raise HomeAssistantError(
            "Tốc độ đọc không hợp lệ: không chấp nhận giá trị boolean"
        )
    try:
        speed = float(raw_speed)
    except (TypeError, ValueError) as err:
        raise HomeAssistantError(f"Tốc độ đọc không hợp lệ: {raw_speed!r}") from err

    if not math.isfinite(speed) or speed < MIN_SPEED or speed > MAX_SPEED:
        raise HomeAssistantError(
            f"Tốc độ đọc phải nằm trong khoảng [{MIN_SPEED}, {MAX_SPEED}]"
        )
    return round(speed, 2)


def _parse_format(raw_format: Any) -> str:
    """Validate and normalize the TTS audio format option."""
    audio_format = str(raw_format).strip().lower()
    if audio_format not in (FORMAT_MP3, FORMAT_WAV):
        raise HomeAssistantError(
            f"Định dạng âm thanh không được hỗ trợ: {audio_format!r}"
        )
    return audio_format


def _parse_without_filter(raw_value: Any) -> bool:
    """Validate and normalize the TTS without_filter option."""
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, int):
        if raw_value in (0, 1):
            return bool(raw_value)
        raise HomeAssistantError(
            f"Giá trị without_filter không hợp lệ: {raw_value!r}"
        )
    if isinstance(raw_value, str):
        normalized = raw_value.strip().lower()
        if normalized in ("true", "1", "yes"):
            return True
        if normalized in ("false", "0", "no"):
            return False
        raise HomeAssistantError(
            f"Giá trị without_filter không hợp lệ: {raw_value!r}"
        )
    raise HomeAssistantError(f"Giá trị without_filter không hợp lệ: {raw_value!r}")


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Viettel AI TTS entity from a config entry."""
    runtime: ViettelAIRuntimeData = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([ViettelAITTSEntity(config_entry, runtime)])


class ViettelAITTSEntity(TextToSpeechEntity):
    """Viettel AI Text-to-Speech entity."""

    _attr_name = "Viettel AI TTS"

    def __init__(
        self,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
    ) -> None:
        """Initialize the Viettel AI TTS entity."""
        self._config_entry = config_entry
        self._runtime = runtime
        self._attr_unique_id = f"{config_entry.entry_id}_tts"
        self._attr_device_info = thiet_bi_viettel(config_entry.entry_id)

    @property
    def supported_languages(self) -> list[str]:
        """Return a list of supported languages."""
        return list(SUPPORTED_LANGUAGES)

    @property
    def default_language(self) -> str:
        """Return the default language."""
        return DEFAULT_LANGUAGE

    @property
    def supported_options(self) -> list[str]:
        """Return a list of supported TTS options."""
        return [CONF_VOICE, CONF_SPEED, CONF_FORMAT, CONF_WITHOUT_FILTER]

    @property
    def default_options(self) -> Mapping[str, Any]:
        """Return the default options sourced from the config entry."""
        entry_options = self._config_entry.options
        return {
            CONF_VOICE: entry_options.get(CONF_VOICE, DEFAULT_VOICE),
            CONF_SPEED: entry_options.get(CONF_SPEED, DEFAULT_SPEED),
            CONF_FORMAT: entry_options.get(CONF_FORMAT, DEFAULT_FORMAT),
            CONF_WITHOUT_FILTER: entry_options.get(
                CONF_WITHOUT_FILTER, DEFAULT_WITHOUT_FILTER
            ),
        }

    @callback
    def async_get_supported_voices(self, language: str) -> list[Voice] | None:
        """Return supported Vietnamese voices for the given language."""
        if not language or language.lower().replace("_", "-").split("-")[0] != "vi":
            return None
        # Xếp theo vùng như trang Viettel: Miền Bắc → Miền Trung → Miền Nam (giữ thứ tự gốc trong mỗi vùng).
        def _vung(item: tuple[str, str]) -> int:
            ten = item[1].lower()
            return 0 if "bắc" in ten else 1 if "trung" in ten else 2 if "nam" in ten.split("—")[-1] else 3

        return [
            Voice(voice_id=code, name=name)
            for code, name in sorted(self._runtime.voices, key=_vung)
        ]

    async def async_get_tts_audio(
        self,
        message: str,
        language: str,
        options: dict[str, Any],
    ) -> TtsAudioType:
        """Synthesize TTS audio from text via Viettel AI."""
        effective = {**self.default_options, **(options or {})}

        if not isinstance(message, str):
            raise HomeAssistantError("Nội dung văn bản không được để trống")
        chunks = split_text_for_tts(message, TTS_MAX_CHARS)
        if not chunks:
            raise HomeAssistantError("Nội dung văn bản không được để trống")

        voice = _parse_voice(effective.get(CONF_VOICE))
        speed = _parse_speed(effective.get(CONF_SPEED))
        audio_format = _parse_format(effective.get(CONF_FORMAT))
        without_filter = _parse_without_filter(effective.get(CONF_WITHOUT_FILTER))

        audio_chunks: list[bytes] = []
        try:
            for chunk in chunks:
                audio_data = await self._runtime.router.tts(
                    chunk,
                    TTSOptions(
                        voice=voice,
                        speed=speed,
                        audio_format=audio_format,
                        without_filter=without_filter,
                    ),
                )
                audio_chunks.append(audio_data)
        except ViettelAIError as err:
            _LOGGER.error("Lỗi Viettel AI TTS: %s", err)
            raise HomeAssistantError(str(err)) from err

        if len(audio_chunks) == 1:
            combined = audio_chunks[0]
        elif audio_format == FORMAT_MP3:
            combined = concat_mp3(audio_chunks)
        else:
            try:
                combined = concat_wav(audio_chunks)
            except ValueError as err:
                raise HomeAssistantError(
                    f"Không thể nối các đoạn WAV: {err}"
                ) from err

        return (audio_format, combined)
