"""Speech-to-Text entity platform for the Viettel AI integration."""
from __future__ import annotations

from collections.abc import AsyncIterable
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResult,
    SpeechResultState,
    SpeechToTextEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import ViettelAIError
from .audio import pcm_to_wav
from .const import STT_MAX_AUDIO_BYTES, SUPPORTED_LANGUAGES
from .entity import ViettelAIEntity

if TYPE_CHECKING:
    from . import ViettelAIRuntimeData

_LOGGER = logging.getLogger(__name__)


def _enum_int(value: Any) -> int:
    """Convert an enum or raw integer metadata value to int."""
    if hasattr(value, "value"):
        return int(value.value)
    return int(value)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Viettel AI STT entity from a config entry."""
    runtime: ViettelAIRuntimeData = config_entry.runtime_data
    async_add_entities([ViettelAISTTEntity(config_entry, runtime)])


class ViettelAISTTEntity(SpeechToTextEntity, ViettelAIEntity):
    """Viettel AI Speech-to-Text entity."""

    _attr_has_entity_name = True
    _attr_translation_key = "stt"

    def __init__(
        self,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
    ) -> None:
        """Initialize the Viettel AI STT entity."""
        ViettelAIEntity.__init__(self, config_entry.entry_id)
        self._config_entry = config_entry
        self._runtime = runtime
        self._attr_unique_id = f"{config_entry.entry_id}_stt"

    @property
    def supported_languages(self) -> list[str]:
        """Return a list of supported languages."""
        return list(SUPPORTED_LANGUAGES)

    @property
    def supported_formats(self) -> list[AudioFormats]:
        """Return a list of supported audio formats."""
        return [AudioFormats.WAV]

    @property
    def supported_codecs(self) -> list[AudioCodecs]:
        """Return a list of supported audio codecs."""
        return [AudioCodecs.PCM]

    @property
    def supported_bit_rates(self) -> list[AudioBitRates]:
        """Return a list of supported bit rates."""
        return [AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[AudioSampleRates]:
        """Return a list of supported sample rates."""
        return [AudioSampleRates.SAMPLERATE_16000]

    @property
    def supported_channels(self) -> list[AudioChannels]:
        """Return a list of supported audio channels."""
        return [AudioChannels.CHANNEL_MONO]

    async def async_process_audio_stream(
        self,
        metadata: SpeechMetadata,
        stream: AsyncIterable[bytes],
    ) -> SpeechResult:
        """Process an audio stream and transcribe it via Viettel AI STT."""
        buf = bytearray()
        async for chunk in stream:
            if not chunk:
                continue
            if len(buf) + len(chunk) > STT_MAX_AUDIO_BYTES:
                _LOGGER.error(
                    "Dữ liệu âm thanh STT vượt giới hạn %s byte",
                    STT_MAX_AUDIO_BYTES,
                )
                return SpeechResult(None, SpeechResultState.ERROR)
            buf.extend(chunk)

        if not buf:
            _LOGGER.warning("Luồng âm thanh STT rỗng")
            return SpeechResult(None, SpeechResultState.ERROR)

        raw_audio = bytes(buf)
        del buf
        if (
            len(raw_audio) >= 12
            and raw_audio[:4] == b"RIFF"
            and raw_audio[8:12] == b"WAVE"
        ):
            wav_bytes = raw_audio
        else:
            try:
                sample_rate = _enum_int(metadata.sample_rate)
                channels = _enum_int(metadata.channel)
                sample_width = _enum_int(metadata.bit_rate) // 8
                wav_bytes = pcm_to_wav(
                    raw_audio,
                    sample_rate=sample_rate,
                    channels=channels,
                    sample_width=sample_width,
                )
            except (ValueError, TypeError) as err:
                _LOGGER.error("Không thể chuyển đổi PCM sang WAV cho STT: %s", err)
                return SpeechResult(None, SpeechResultState.ERROR)
            del raw_audio

        try:
            text = await self._runtime.router.stt(wav_bytes)
        except ViettelAIError as err:
            _LOGGER.error("Lỗi Viettel AI STT: %s", err)
            return SpeechResult(None, SpeechResultState.ERROR)

        return SpeechResult(text, SpeechResultState.SUCCESS)
