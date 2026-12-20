"""Text-to-Speech entity platform for the Viettel AI integration."""
from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass
import logging
import math
import re
from typing import TYPE_CHECKING, Any

from homeassistant.components.tts import TextToSpeechEntity, TtsAudioType, Voice

try:
    from homeassistant.components.tts import TTSAudioRequest, TTSAudioResponse
except ImportError:

    @dataclass
    class TTSAudioRequest:
        """Fallback TTS streaming request for older Home Assistant versions."""

        language: str
        options: dict[str, Any]
        message_gen: AsyncGenerator[str, None]

    @dataclass
    class TTSAudioResponse:
        """Fallback TTS streaming response for older Home Assistant versions."""

        extension: str
        data_gen: AsyncGenerator[bytes, None]

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import ViettelAIError
from .audio import (
    concat_mp3,
    concat_wav,
    split_text_for_tts,
    strip_mp3_tags_for_stream,
)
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
    FORMAT_MP3,
    FORMAT_WAV,
    MAX_SPEED,
    MIN_SPEED,
    SUPPORTED_LANGUAGES,
    TTS_MAX_CHARS,
)
from .entity import ViettelAIEntity
from .providers import TTSOptions

if TYPE_CHECKING:
    from . import ViettelAIRuntimeData

_LOGGER = logging.getLogger(__name__)
# Dấu chấm là ranh giới câu khi ký tự kế không phải chữ số, hoặc khi nằm cuối bộ đệm ngay sau một chữ (đọc sớm câu
# đầu). Cuối bộ đệm mà đứng sau chữ số/khoảng trắng («36.», « .») thì đợi fragment kế — có thể là số thập phân.
_STREAM_SENTENCE_BOUNDARY_RE = re.compile(r"\.(?=[^\d])|(?<=[^\d\s])\.$|[!?…\n]")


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
    runtime: ViettelAIRuntimeData = config_entry.runtime_data
    async_add_entities([ViettelAITTSEntity(config_entry, runtime)])


class ViettelAITTSEntity(TextToSpeechEntity, ViettelAIEntity):
    """Viettel AI Text-to-Speech entity."""

    _attr_has_entity_name = True
    _attr_translation_key = "tts"

    def __init__(
        self,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
    ) -> None:
        """Initialize the Viettel AI TTS entity."""
        ViettelAIEntity.__init__(self, config_entry.entry_id)
        self._config_entry = config_entry
        self._runtime = runtime
        self._attr_unique_id = f"{config_entry.entry_id}_tts"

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

    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        """Stream synthesized TTS audio from an async text generator."""
        effective = {**self.default_options, **(request.options or {})}
        voice = _parse_voice(effective.get(CONF_VOICE))
        speed = _parse_speed(effective.get(CONF_SPEED))
        audio_format = _parse_format(effective.get(CONF_FORMAT))
        without_filter = _parse_without_filter(effective.get(CONF_WITHOUT_FILTER))
        tts_options = TTSOptions(
            voice=voice,
            speed=speed,
            audio_format=audio_format,
            without_filter=without_filter,
        )

        async def _synthesize(chunk: str) -> bytes:
            try:
                return await self._runtime.router.tts(chunk, tts_options)
            except ViettelAIError as err:
                _LOGGER.error("Lỗi Viettel AI TTS: %s", err)
                raise HomeAssistantError(str(err)) from err

        async def _data_gen() -> AsyncGenerator[bytes, None]:
            if audio_format == FORMAT_MP3:
                buffer = ""
                has_text = False
                is_first = True

                async def _emit_text_chunks(text: str) -> AsyncGenerator[bytes, None]:
                    nonlocal has_text, is_first
                    for chunk in split_text_for_tts(text, TTS_MAX_CHARS):
                        has_text = True
                        audio_data = await _synthesize(chunk)
                        processed = strip_mp3_tags_for_stream(
                            audio_data, is_first=is_first
                        )
                        if processed:
                            is_first = False
                            yield processed

                async for fragment in request.message_gen:
                    if not isinstance(fragment, str):
                        raise HomeAssistantError("Nội dung văn bản không được để trống")
                    if not fragment:
                        continue
                    buffer += fragment

                    matches = list(_STREAM_SENTENCE_BOUNDARY_RE.finditer(buffer))
                    if matches:
                        split_idx = matches[-1].end()
                        complete = buffer[:split_idx]
                        buffer = buffer[split_idx:]
                        async for out in _emit_text_chunks(complete):
                            yield out
                    elif len(buffer) > TTS_MAX_CHARS:
                        pending_chunks = split_text_for_tts(buffer, TTS_MAX_CHARS)
                        if len(pending_chunks) > 1:
                            # Giữ nguyên phần đuôi GỐC của bộ đệm (kể cả khoảng trắng cuối): chunk đã bị strip
                            # nên gán thẳng sẽ dính chữ với fragment kế («xin » + «chào» ⇒ «xinchào»).
                            tail_at = buffer.rfind(pending_chunks[-1])
                            buffer = buffer[tail_at:] if tail_at >= 0 else pending_chunks[-1]
                            for chunk in pending_chunks[:-1]:
                                has_text = True
                                audio_data = await _synthesize(chunk)
                                processed = strip_mp3_tags_for_stream(
                                    audio_data, is_first=is_first
                                )
                                if processed:
                                    is_first = False
                                    yield processed
                        elif pending_chunks:
                            pass  # một chunk: giữ nguyên bộ đệm gốc (không strip)
                        else:
                            buffer = ""

                if buffer:
                    async for out in _emit_text_chunks(buffer):
                        yield out

                if not has_text:
                    raise HomeAssistantError("Nội dung văn bản không được để trống")
                return

            parts: list[str] = []
            async for fragment in request.message_gen:
                if not isinstance(fragment, str):
                    raise HomeAssistantError("Nội dung văn bản không được để trống")
                parts.append(fragment)

            chunks = split_text_for_tts("".join(parts), TTS_MAX_CHARS)
            if not chunks:
                raise HomeAssistantError("Nội dung văn bản không được để trống")

            audio_chunks = [await _synthesize(chunk) for chunk in chunks]
            if len(audio_chunks) == 1:
                yield audio_chunks[0]
                return
            try:
                yield concat_wav(audio_chunks)
            except ValueError as err:
                raise HomeAssistantError(
                    f"Không thể nối các đoạn WAV: {err}"
                ) from err

        return TTSAudioResponse(audio_format, _data_gen())
