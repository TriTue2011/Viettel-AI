"""Unified provider interface and failover router for Viettel AI sources."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
import logging
import time
from typing import TypeVar

from homeassistant.config_entries import ConfigEntry

from .api import (
    ModelHubClient,
    ViettelAIAPIError,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIError,
    ViettelAIQuotaError,
    sanitize_secrets,
)
from .const import (
    CONF_MODEL_HUB_API_KEY,
    CONF_SOURCE_MODE,
    CONF_TOKEN,
    DEFAULT_FORMAT,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    DEFAULT_WITHOUT_FILTER,
    OP_STT,
    OP_TTS,
    SOURCE_COOLDOWN_SECONDS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
    VALID_SOURCE_MODES,
)

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")


@dataclass(frozen=True)
class TTSOptions:
    """Normalized TTS synthesis options passed across sources."""

    voice: str = DEFAULT_VOICE
    speed: float = DEFAULT_SPEED
    audio_format: str = DEFAULT_FORMAT
    without_filter: bool = DEFAULT_WITHOUT_FILTER


def resolve_default_source_mode(has_trial: bool, has_model_hub: bool) -> str:
    """Return the default source mode given which credentials are configured."""
    if has_trial and has_model_hub:
        return SOURCE_TRAI_NGHIEM_TRUOC
    if has_model_hub:
        return SOURCE_MODEL_HUB
    return SOURCE_TRAI_NGHIEM


def get_effective_config(entry: ConfigEntry) -> tuple[str, str, str]:
    """Read (trial_token, model_hub_api_key, source_mode) from a config entry."""
    data = entry.data or {}
    options = entry.options or {}

    if CONF_TOKEN in options:
        raw_token = options.get(CONF_TOKEN)
    else:
        raw_token = data.get(CONF_TOKEN)
    trial_token = raw_token.strip() if isinstance(raw_token, str) else ""

    if CONF_MODEL_HUB_API_KEY in options:
        raw_mh_key = options.get(CONF_MODEL_HUB_API_KEY)
    else:
        raw_mh_key = data.get(CONF_MODEL_HUB_API_KEY)
    model_hub_key = raw_mh_key.strip() if isinstance(raw_mh_key, str) else ""

    has_trial = bool(trial_token)
    has_mh = bool(model_hub_key)
    raw_mode = options.get(CONF_SOURCE_MODE, data.get(CONF_SOURCE_MODE))
    mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
    if mode not in VALID_SOURCE_MODES:
        mode = resolve_default_source_mode(has_trial, has_mh)
    elif mode == SOURCE_TRAI_NGHIEM and not has_trial and has_mh:
        mode = SOURCE_MODEL_HUB
    elif mode == SOURCE_MODEL_HUB and not has_mh and has_trial:
        mode = SOURCE_TRAI_NGHIEM

    return (trial_token, model_hub_key, mode)


class ViettelAISource(ABC):
    """Common interface for TTS/STT providers."""

    name: str

    @abstractmethod
    async def tts(self, text: str, opts: TTSOptions) -> bytes:
        """Synthesize speech audio bytes from text."""

    @abstractmethod
    async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
        """Transcribe WAV audio bytes to Vietnamese text."""

    @abstractmethod
    async def validate(self) -> None:
        """Validate provider credentials with a short TTS request."""


class TraiNghiemSource(ViettelAISource):
    """Provider backed by Viettel AI gói Trải nghiệm."""

    name = SOURCE_TRAI_NGHIEM

    def __init__(self, client: ViettelAIClient) -> None:
        self._client = client

    async def tts(self, text: str, opts: TTSOptions) -> bytes:
        return await self._client.async_synthesize(
            text=text,
            voice=opts.voice,
            speed=opts.speed,
            audio_format=opts.audio_format,
            without_filter=opts.without_filter,
        )

    async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
        return await self._client.async_recognize(wav, filename=filename)

    async def validate(self) -> None:
        await self._client.async_validate_token()


class ModelHubSource(ViettelAISource):
    """Provider backed by Viettel AI Model Hub (OpenAI-compatible)."""

    name = SOURCE_MODEL_HUB

    def __init__(self, client: ModelHubClient) -> None:
        self._client = client

    async def tts(self, text: str, opts: TTSOptions) -> bytes:
        return await self._client.async_synthesize(
            text=text,
            audio_format=opts.audio_format,
            voice=opts.voice,
            speed=opts.speed,
        )

    async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
        return await self._client.async_recognize(wav, filename=filename)

    async def validate(self) -> None:
        await self._client.async_validate_api_key()


class SourceRouter:
    """Selects between Trải nghiệm and Model Hub with cooldown-based failover."""

    def __init__(
        self,
        mode: str,
        trai_nghiem: ViettelAISource | None = None,
        model_hub: ViettelAISource | None = None,
        *,
        cooldown_seconds: float = SOURCE_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        secrets: Iterable[str] = (),
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        self._mode = mode if mode in VALID_SOURCE_MODES else resolve_default_source_mode(
            trai_nghiem is not None, model_hub is not None
        )
        self._sources: dict[str, ViettelAISource | None] = {
            SOURCE_TRAI_NGHIEM: trai_nghiem,
            SOURCE_MODEL_HUB: model_hub,
        }
        self._cooldown_seconds = float(cooldown_seconds)
        self._clock = clock
        self._secrets: tuple[str, ...] = tuple(s for s in secrets if s)
        self._on_state_change = on_state_change

        self._last_source: dict[str, str | None] = {OP_TTS: None, OP_STT: None}
        self._last_errors: dict[str, dict[str, str | None]] = {
            OP_TTS: {SOURCE_TRAI_NGHIEM: None, SOURCE_MODEL_HUB: None},
            OP_STT: {SOURCE_TRAI_NGHIEM: None, SOURCE_MODEL_HUB: None},
        }
        self._cooldown_until: dict[str, float] = {OP_TTS: 0.0, OP_STT: 0.0}

    @property
    def mode(self) -> str:
        """Return configured source selection mode."""
        return self._mode

    @property
    def available_sources(self) -> list[str]:
        """Return names of configured sources."""
        return [name for name, src in self._sources.items() if src is not None]

    def last_source(self, operation: str) -> str | None:
        """Return the source used on the latest successful call for operation."""
        return self._last_source.get(operation)

    def last_errors(self, operation: str) -> dict[str, str | None]:
        """Return a sanitized snapshot of the latest error per source."""
        raw = self._last_errors.get(
            operation, {SOURCE_TRAI_NGHIEM: None, SOURCE_MODEL_HUB: None}
        )
        return {
            name: self._sanitize(err) if err is not None else None
            for name, err in raw.items()
        }

    def is_trial_in_cooldown(self, operation: str) -> bool:
        """Return True if nguồn Trải nghiệm is temporarily resting for operation."""
        return self._clock() < self._cooldown_until.get(operation, 0.0)

    def _sanitize(self, message: str) -> str:
        return sanitize_secrets(message, self._secrets)

    def _notify(self) -> None:
        if self._on_state_change is not None:
            self._on_state_change()

    def _record_success(self, operation: str, source_name: str) -> None:
        self._last_source[operation] = source_name
        if source_name == SOURCE_TRAI_NGHIEM:
            self._cooldown_until[operation] = 0.0
        self._notify()

    def _record_error(self, operation: str, source_name: str, err: BaseException) -> str:
        safe_msg = self._sanitize(str(err))
        self._last_errors.setdefault(
            operation, {SOURCE_TRAI_NGHIEM: None, SOURCE_MODEL_HUB: None}
        )[source_name] = safe_msg
        self._notify()
        return safe_msg

    async def tts(self, text: str, opts: TTSOptions) -> bytes:
        """Synthesize text using the selected source policy."""
        return await self._execute(OP_TTS, lambda src: src.tts(text, opts))

    async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
        """Transcribe WAV audio using the selected source policy."""
        return await self._execute(OP_STT, lambda src: src.stt(wav, filename=filename))

    async def _call_single(
        self,
        operation: str,
        source_name: str,
        fn: Callable[[ViettelAISource], Awaitable[_T]],
    ) -> _T:
        source = self._sources.get(source_name)
        if source is None:
            raise ViettelAIError(f"Nguồn Viettel AI {source_name!r} chưa được cấu hình")
        try:
            result = await fn(source)
        except ViettelAIError as err:
            safe_msg = self._record_error(operation, source_name, err)
            if type(err) is not ViettelAIError:
                raise type(err)(safe_msg) from err
            raise ViettelAIError(safe_msg) from err
        self._record_success(operation, source_name)
        return result

    async def _execute(
        self,
        operation: str,
        fn: Callable[[ViettelAISource], Awaitable[_T]],
    ) -> _T:
        if self._mode == SOURCE_TRAI_NGHIEM:
            return await self._call_single(operation, SOURCE_TRAI_NGHIEM, fn)
        if self._mode == SOURCE_MODEL_HUB:
            return await self._call_single(operation, SOURCE_MODEL_HUB, fn)

        trial = self._sources.get(SOURCE_TRAI_NGHIEM)
        hub = self._sources.get(SOURCE_MODEL_HUB)
        if trial is None and hub is None:
            raise ViettelAIError("Chưa cấu hình nguồn Viettel AI nào")
        if trial is None:
            return await self._call_single(operation, SOURCE_MODEL_HUB, fn)
        if hub is None:
            return await self._call_single(operation, SOURCE_TRAI_NGHIEM, fn)

        if self.is_trial_in_cooldown(operation):
            return await self._call_single(operation, SOURCE_MODEL_HUB, fn)

        try:
            result = await fn(trial)
        except ViettelAIAuthError as err:
            safe_msg = self._record_error(operation, SOURCE_TRAI_NGHIEM, err)
            cooldown_until = self._clock() + self._cooldown_seconds
            self._cooldown_until[OP_TTS] = cooldown_until
            self._cooldown_until[OP_STT] = cooldown_until
            self._notify()
            _LOGGER.warning(
                "Nguồn Trải nghiệm lỗi xác thực/quyền (%s); tạm nghỉ %.0f giây và chuyển sang Model Hub",
                safe_msg,
                self._cooldown_seconds,
            )
            return await self._call_single(operation, SOURCE_MODEL_HUB, fn)
        except ViettelAIQuotaError as err:
            safe_msg = self._record_error(operation, SOURCE_TRAI_NGHIEM, err)
            self._cooldown_until[operation] = self._clock() + self._cooldown_seconds
            self._notify()
            _LOGGER.warning(
                "Nguồn Trải nghiệm %s hết hạn mức/hết hạn (%s); tạm nghỉ %.0f giây và chuyển sang Model Hub",
                operation,
                safe_msg,
                self._cooldown_seconds,
            )
            return await self._call_single(operation, SOURCE_MODEL_HUB, fn)
        except (ViettelAIConnectionError, ViettelAIAPIError) as err:
            safe_msg = self._record_error(operation, SOURCE_TRAI_NGHIEM, err)
            _LOGGER.warning(
                "Nguồn Trải nghiệm %s gặp lỗi tạm thời (%s); thử Model Hub cho lượt này (không đặt nghỉ)",
                operation,
                safe_msg,
            )
            return await self._call_single(operation, SOURCE_MODEL_HUB, fn)

        self._record_success(operation, SOURCE_TRAI_NGHIEM)
        return result
