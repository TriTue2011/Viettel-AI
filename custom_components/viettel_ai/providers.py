"""Unified provider interface, multi-key configuration, and failover router."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
import hashlib
import logging
import math
import time
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry

from .api import (
    ModelHubClient,
    PlateDetectionResult,
    ViettelAIAPIError,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIError,
    ViettelAIQuotaError,
    sanitize_secrets,
)
from .const import (
    CONF_KEY_ENABLED,
    CONF_KEY_ID,
    CONF_KEY_LABEL,
    CONF_KEY_VALUE,
    CONF_MODEL_HUB_API_KEY,
    CONF_MODEL_HUB_KEYS,
    CONF_SOURCE_MODE,
    CONF_TOKEN,
    CONF_TRAI_NGHIEM_KEYS,
    DEFAULT_FORMAT,
    DEFAULT_SPEED,
    DEFAULT_TRANSIENT_COOLDOWN_SECONDS,
    DEFAULT_VOICE,
    DEFAULT_WITHOUT_FILTER,
    MAX_TRANSIENT_COOLDOWN_SECONDS,
    OP_ANPR,
    OP_STT,
    OP_TTS,
    RATE_LIMIT_COOLDOWN_SECONDS,
    SOURCE_COOLDOWN_SECONDS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
    VALID_SOURCE_MODES,
)

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")

_ALL_OPERATIONS: tuple[str, ...] = (OP_TTS, OP_STT, OP_ANPR)
_GROUP_DISPLAY_NAMES: dict[str, str] = {
    SOURCE_TRAI_NGHIEM: "Trải nghiệm",
    SOURCE_MODEL_HUB: "Model Hub",
}
_EXPIRY_MESSAGE_KEYWORDS: tuple[str, ...] = (
    "code=expired",
    "hết hạn sử dụng",
    "hết hạn gói",
    "gói hết hạn",
    "tài khoản hết hạn",
    "token hết hạn",
    "api key hết hạn",
    "khoá hết hạn",
    "key hết hạn",
    "token expired",
    "account expired",
    "key expired",
    "subscription expired",
    "plan expired",
)


@dataclass(frozen=True)
class TTSOptions:
    """Normalized TTS synthesis options passed across sources."""

    voice: str = DEFAULT_VOICE
    speed: float = DEFAULT_SPEED
    audio_format: str = DEFAULT_FORMAT
    without_filter: bool = DEFAULT_WITHOUT_FILTER


@dataclass(frozen=True)
class APIKeyConfig:
    """Single configured credential belonging to a provider group."""

    key_id: str
    group: str
    key: str
    label: str = ""
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize into config-entry storage dict."""
        return {
            CONF_KEY_ID: self.key_id,
            CONF_KEY_VALUE: self.key,
            CONF_KEY_LABEL: self.label,
            CONF_KEY_ENABLED: bool(self.enabled),
        }


@dataclass(frozen=True)
class KeyedSource:
    """Runtime source bound to a specific configured key."""

    key_id: str
    group: str
    label: str
    source: ViettelAISource
    enabled: bool = True


def compute_key_id(group: str, key: str) -> str:
    """Return a deterministic 12-hex-char SHA-256 ID without exposing the secret."""
    return hashlib.sha256(f"{group}:{key}".encode("utf-8")).hexdigest()[:12]


def mask_secret(secret: str) -> str:
    """Return a masked display string (e.g. 'abcd…wxyz') for a credential."""
    cleaned = secret.strip() if isinstance(secret, str) else ""
    if not cleaned:
        return ""
    if len(cleaned) > 8:
        return f"{cleaned[:4]}…{cleaned[-4:]}"
    if len(cleaned) > 4:
        return f"{cleaned[:2]}…{cleaned[-2:]}"
    return "****"


def _make_unique_labels(items: Sequence[tuple[str, str, str]]) -> dict[str, str]:
    """Assign non-empty, unique display labels from (key_id, group, raw_label) tuples."""
    group_counts: dict[str, int] = {}
    base_labels: list[tuple[str, str]] = []
    for key_id, group, raw_label in items:
        group_counts[group] = group_counts.get(group, 0) + 1
        cleaned = raw_label.strip() if isinstance(raw_label, str) else ""
        if not cleaned:
            group_name = _GROUP_DISPLAY_NAMES.get(group, group)
            cleaned = f"{group_name} #{group_counts[group]}"
        base_labels.append((key_id, cleaned))

    totals: dict[str, int] = {}
    for _, base in base_labels:
        totals[base] = totals.get(base, 0) + 1

    assigned: dict[str, str] = {}
    used: set[str] = set()
    occurrence: dict[str, int] = {}
    for key_id, base in base_labels:
        if totals[base] == 1 and base not in used:
            candidate = base
        else:
            count = occurrence.get(base, 0) + 1
            candidate = base if count == 1 else f"{base} ({count})"
            while candidate in used:
                count += 1
                candidate = f"{base} ({count})"
            occurrence[base] = count
        assigned[key_id] = candidate
        used.add(candidate)
    return assigned


def assign_effective_labels(keys: Sequence[APIKeyConfig]) -> dict[str, str]:
    """Return a map key_id -> unique, secret-safe display label."""
    return _make_unique_labels([(k.key_id, k.group, k.label) for k in keys])


def _parse_enabled(raw_value: Any) -> bool:
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str):
        lowered = raw_value.strip().lower()
        if lowered in ("false", "0", "no"):
            return False
        return True
    if isinstance(raw_value, int):
        return raw_value != 0
    return True


def normalize_key_list(raw_items: Any, group: str) -> list[dict[str, Any]]:
    """Normalize a raw credential list into deduplicated storage dicts."""
    if not isinstance(raw_items, (list, tuple)):
        return []
    result: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_ids: set[str] = set()
    for item in raw_items:
        if isinstance(item, APIKeyConfig):
            key = item.key.strip()
            label = item.label.strip()
            enabled = bool(item.enabled)
            raw_id = item.key_id.strip()
        elif isinstance(item, dict):
            raw_key = item.get(CONF_KEY_VALUE)
            key = raw_key.strip() if isinstance(raw_key, str) else ""
            raw_label = item.get(CONF_KEY_LABEL)
            label = raw_label.strip() if isinstance(raw_label, str) else ""
            enabled = _parse_enabled(item.get(CONF_KEY_ENABLED, True))
            raw_id_val = item.get(CONF_KEY_ID)
            raw_id = raw_id_val.strip() if isinstance(raw_id_val, str) else ""
        else:
            continue

        if not key or key in seen_keys:
            continue
        seen_keys.add(key)

        key_id = raw_id if raw_id and raw_id not in seen_ids else compute_key_id(group, key)
        if key_id in seen_ids:
            suffix = 1
            while True:
                candidate = compute_key_id(group, f"{key}#{suffix}")
                if candidate not in seen_ids:
                    key_id = candidate
                    break
                suffix += 1
        seen_ids.add(key_id)

        result.append(
            {
                CONF_KEY_ID: key_id,
                CONF_KEY_VALUE: key,
                CONF_KEY_LABEL: label,
                CONF_KEY_ENABLED: enabled,
            }
        )
    return result


def _dict_list_to_configs(raw_items: Any, group: str) -> list[APIKeyConfig]:
    return [
        APIKeyConfig(
            key_id=item[CONF_KEY_ID],
            group=group,
            key=item[CONF_KEY_VALUE],
            label=item[CONF_KEY_LABEL],
            enabled=item[CONF_KEY_ENABLED],
        )
        for item in normalize_key_list(raw_items, group)
    ]


def resolve_default_source_mode(has_trial: bool, has_model_hub: bool) -> str:
    """Return the default source mode given which credentials are configured."""
    if has_trial and has_model_hub:
        return SOURCE_TRAI_NGHIEM_TRUOC
    if has_model_hub:
        return SOURCE_MODEL_HUB
    return SOURCE_TRAI_NGHIEM


def get_effective_keys_and_mode(
    entry: ConfigEntry,
) -> tuple[list[APIKeyConfig], list[APIKeyConfig], str]:
    """Read (trial_keys, model_hub_keys, source_mode) from a v2 or legacy v1 entry."""
    data = entry.data or {}
    options = entry.options or {}

    if CONF_TRAI_NGHIEM_KEYS in data or CONF_MODEL_HUB_KEYS in data:
        trial_keys = _dict_list_to_configs(data.get(CONF_TRAI_NGHIEM_KEYS), SOURCE_TRAI_NGHIEM)
        mh_keys = _dict_list_to_configs(data.get(CONF_MODEL_HUB_KEYS), SOURCE_MODEL_HUB)
    else:
        raw_token = options.get(CONF_TOKEN) if CONF_TOKEN in options else data.get(CONF_TOKEN)
        token = raw_token.strip() if isinstance(raw_token, str) else ""
        raw_mh_key = (
            options.get(CONF_MODEL_HUB_API_KEY)
            if CONF_MODEL_HUB_API_KEY in options
            else data.get(CONF_MODEL_HUB_API_KEY)
        )
        mh_key = raw_mh_key.strip() if isinstance(raw_mh_key, str) else ""

        trial_keys = (
            [
                APIKeyConfig(
                    key_id=compute_key_id(SOURCE_TRAI_NGHIEM, token),
                    group=SOURCE_TRAI_NGHIEM,
                    key=token,
                    label="",
                    enabled=True,
                )
            ]
            if token
            else []
        )
        mh_keys = (
            [
                APIKeyConfig(
                    key_id=compute_key_id(SOURCE_MODEL_HUB, mh_key),
                    group=SOURCE_MODEL_HUB,
                    key=mh_key,
                    label="",
                    enabled=True,
                )
            ]
            if mh_key
            else []
        )

    has_trial = any(k.enabled for k in trial_keys)
    has_mh = any(k.enabled for k in mh_keys)
    raw_mode = options.get(CONF_SOURCE_MODE, data.get(CONF_SOURCE_MODE))
    mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
    if mode not in VALID_SOURCE_MODES:
        mode = resolve_default_source_mode(has_trial, has_mh)
    elif mode == SOURCE_TRAI_NGHIEM and not has_trial and has_mh:
        mode = SOURCE_MODEL_HUB
    elif mode == SOURCE_MODEL_HUB and not has_mh and has_trial:
        mode = SOURCE_TRAI_NGHIEM

    return (trial_keys, mh_keys, mode)


def get_effective_config(entry: ConfigEntry) -> tuple[str, str, str]:
    """Backwards-compatible helper returning first enabled (trial_token, mh_key, mode)."""
    trial_keys, mh_keys, mode = get_effective_keys_and_mode(entry)
    trial_token = next((k.key for k in trial_keys if k.enabled), "")
    mh_key = next((k.key for k in mh_keys if k.enabled), "")
    return (trial_token, mh_key, mode)


def get_all_entry_secrets(entry: ConfigEntry) -> tuple[str, ...]:
    """Return all configured raw secrets (enabled or disabled) for redaction."""
    trial_keys, mh_keys, _ = get_effective_keys_and_mode(entry)
    secrets: list[str] = []
    seen: set[str] = set()
    for item in (*trial_keys, *mh_keys):
        if item.key and item.key not in seen:
            seen.add(item.key)
            secrets.append(item.key)
    data = entry.data or {}
    options = entry.options or {}
    for legacy_key in (CONF_TOKEN, CONF_MODEL_HUB_API_KEY):
        for mapping in (data, options):
            val = mapping.get(legacy_key)
            if isinstance(val, str):
                cleaned = val.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    secrets.append(cleaned)
    return tuple(secrets)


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

    async def detect_plate(
        self,
        image_bytes: bytes,
        filename: str = "plate.jpg",
        content_type: str = "image/jpeg",
    ) -> PlateDetectionResult:
        return await self._client.async_detect_plate(
            image_bytes,
            filename=filename,
            content_type=content_type,
        )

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


def _is_expiry_error_message(message: str) -> bool:
    lowered = message.lower()
    return any(keyword in lowered for keyword in _EXPIRY_MESSAGE_KEYWORDS)


def _normalize_keyed_sources(
    raw_sources: Sequence[KeyedSource] | None,
    single_source: ViettelAISource | None,
    group: str,
) -> list[KeyedSource]:
    items: list[KeyedSource] = []
    if raw_sources is not None:
        items.extend(raw_sources)
    elif single_source is not None:
        items.append(
            KeyedSource(
                key_id=f"{group}_0",
                group=group,
                label="",
                source=single_source,
                enabled=True,
            )
        )
    return items


class SourceRouter:
    """Multi-key provider selector with in-memory cooldown and failover."""

    def __init__(
        self,
        mode: str,
        trai_nghiem: ViettelAISource | None = None,
        model_hub: ViettelAISource | None = None,
        *,
        trai_nghiem_sources: Sequence[KeyedSource] | None = None,
        model_hub_sources: Sequence[KeyedSource] | None = None,
        cooldown_seconds: float = SOURCE_COOLDOWN_SECONDS,
        rate_limit_cooldown_seconds: float = RATE_LIMIT_COOLDOWN_SECONDS,
        transient_cooldown_seconds: float = DEFAULT_TRANSIENT_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        secrets: Iterable[str] = (),
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        trial_list = _normalize_keyed_sources(
            trai_nghiem_sources, trai_nghiem, SOURCE_TRAI_NGHIEM
        )
        mh_list = _normalize_keyed_sources(
            model_hub_sources, model_hub, SOURCE_MODEL_HUB
        )

        # Assign unique, non-empty, secret-safe labels across all configured keys.
        secrets_tuple: tuple[str, ...] = tuple(s for s in secrets if s)
        all_raw = [*trial_list, *mh_list]
        label_map = _make_unique_labels(
            [
                (
                    item.key_id,
                    item.group,
                    sanitize_secrets(item.label, secrets_tuple),
                )
                for item in all_raw
            ]
        )

        self._group_sources: dict[str, list[KeyedSource]] = {
            SOURCE_TRAI_NGHIEM: [
                KeyedSource(
                    key_id=item.key_id,
                    group=SOURCE_TRAI_NGHIEM,
                    label=label_map[item.key_id],
                    source=item.source,
                    enabled=bool(item.enabled),
                )
                for item in trial_list
            ],
            SOURCE_MODEL_HUB: [
                KeyedSource(
                    key_id=item.key_id,
                    group=SOURCE_MODEL_HUB,
                    label=label_map[item.key_id],
                    source=item.source,
                    enabled=bool(item.enabled),
                )
                for item in mh_list
            ],
        }
        self._all_sources: list[KeyedSource] = [
            *self._group_sources[SOURCE_TRAI_NGHIEM],
            *self._group_sources[SOURCE_MODEL_HUB],
        ]

        has_trial = any(item.enabled for item in self._group_sources[SOURCE_TRAI_NGHIEM])
        has_mh = any(item.enabled for item in self._group_sources[SOURCE_MODEL_HUB])
        self._mode = (
            mode
            if mode in VALID_SOURCE_MODES
            else resolve_default_source_mode(has_trial, has_mh)
        )
        self._cooldown_seconds = float(cooldown_seconds)
        self._rate_limit_cooldown_seconds = float(rate_limit_cooldown_seconds)
        self._transient_cooldown_seconds = min(
            MAX_TRANSIENT_COOLDOWN_SECONDS,
            max(0.0, float(transient_cooldown_seconds)),
        )
        self._clock = clock
        self._secrets: tuple[str, ...] = secrets_tuple
        self._on_state_change = on_state_change

        self._last_source: dict[str, str | None] = {op: None for op in _ALL_OPERATIONS}
        self._last_key_label: dict[str, str | None] = {op: None for op in _ALL_OPERATIONS}
        self._last_key_errors: dict[str, dict[str, str | None]] = {
            op: {item.key_id: None for item in self._all_sources}
            for op in _ALL_OPERATIONS
        }
        self._cooldown_until: dict[str, dict[str, float]] = {
            item.key_id: {op: 0.0 for op in _ALL_OPERATIONS}
            for item in self._all_sources
        }

    @property
    def mode(self) -> str:
        """Return configured source selection mode."""
        return self._mode

    @property
    def available_sources(self) -> list[str]:
        """Return names of groups that have at least one enabled key."""
        return [
            group
            for group in (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB)
            if any(item.enabled for item in self._group_sources[group])
        ]

    @property
    def has_anpr_keys(self) -> bool:
        """Return True if at least one enabled Trải nghiệm key is configured for ANPR."""
        return any(
            item.enabled for item in self._group_sources[SOURCE_TRAI_NGHIEM]
        )

    def _candidate_groups(self, operation: str) -> tuple[str, ...]:
        if operation == OP_ANPR:
            return (SOURCE_TRAI_NGHIEM,)
        if self._mode == SOURCE_TRAI_NGHIEM:
            return (SOURCE_TRAI_NGHIEM,)
        if self._mode == SOURCE_MODEL_HUB:
            return (SOURCE_MODEL_HUB,)
        return (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB)

    def _candidate_sources(self, operation: str) -> list[KeyedSource]:
        candidates: list[KeyedSource] = []
        for group in self._candidate_groups(operation):
            candidates.extend(
                item for item in self._group_sources[group] if item.enabled
            )
        return candidates

    def last_source(self, operation: str) -> str | None:
        """Return the group used on the latest successful call for operation."""
        return self._last_source.get(operation)

    def last_key_label(self, operation: str) -> str | None:
        """Return the display label of the key used on the latest successful call."""
        return self._last_key_label.get(operation)

    def last_errors_by_label(self, operation: str) -> dict[str, str | None]:
        """Return a sanitized snapshot of the latest error per configured key label."""
        op_errors = self._last_key_errors.get(operation, {})
        result: dict[str, str | None] = {}
        for item in self._all_sources:
            err = op_errors.get(item.key_id)
            result[item.label] = self._sanitize(err) if err is not None else None
        return result

    def last_errors(self, operation: str) -> dict[str, str | None]:
        """Backwards-compatible snapshot of latest error per provider group."""
        op_errors = self._last_key_errors.get(operation, {})
        snapshot: dict[str, str | None] = {
            SOURCE_TRAI_NGHIEM: None,
            SOURCE_MODEL_HUB: None,
        }
        for group in (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB):
            for item in self._group_sources[group]:
                err = op_errors.get(item.key_id)
                if err is not None:
                    snapshot[group] = self._sanitize(err)
                    break
        return snapshot

    def is_key_in_cooldown(self, key_id: str, operation: str) -> bool:
        """Return True if a specific key is currently resting for operation."""
        return self._clock() < self._cooldown_until.get(key_id, {}).get(operation, 0.0)

    def resting_key_labels(self, operation: str) -> list[str]:
        """Return display labels of enabled candidate keys currently resting."""
        now = self._clock()
        return [
            item.label
            for item in self._candidate_sources(operation)
            if now < self._cooldown_until.get(item.key_id, {}).get(operation, 0.0)
        ]

    def resting_key_count(self, operation: str) -> int:
        """Return the number of enabled candidate keys currently resting."""
        return len(self.resting_key_labels(operation))

    def is_trial_in_cooldown(self, operation: str) -> bool:
        """Return True if all enabled Trải nghiệm keys are resting for operation."""
        enabled_trial = [
            item for item in self._group_sources[SOURCE_TRAI_NGHIEM] if item.enabled
        ]
        if not enabled_trial:
            return False
        now = self._clock()
        return all(
            now < self._cooldown_until.get(item.key_id, {}).get(operation, 0.0)
            for item in enabled_trial
        )

    def _sanitize(self, message: str) -> str:
        return sanitize_secrets(message, self._secrets)

    def _notify(self) -> None:
        if self._on_state_change is not None:
            self._on_state_change()

    def _set_cooldown(
        self,
        key_id: str,
        operations: Iterable[str],
        duration_seconds: float,
    ) -> None:
        if duration_seconds <= 0:
            return
        until = self._clock() + duration_seconds
        key_map = self._cooldown_until.setdefault(
            key_id, {op: 0.0 for op in _ALL_OPERATIONS}
        )
        for op in operations:
            key_map[op] = max(key_map.get(op, 0.0), until)

    def _record_success(self, operation: str, item: KeyedSource) -> None:
        self._last_source[operation] = item.group
        self._last_key_label[operation] = item.label
        key_map = self._cooldown_until.setdefault(
            item.key_id, {op: 0.0 for op in _ALL_OPERATIONS}
        )
        key_map[operation] = 0.0
        self._notify()

    def _record_error(
        self,
        operation: str,
        item: KeyedSource,
        err: BaseException,
        *,
        notify: bool = True,
    ) -> str:
        safe_msg = self._sanitize(str(err))
        self._last_key_errors.setdefault(operation, {})[item.key_id] = safe_msg
        if notify:
            self._notify()
        return safe_msg

    async def tts(self, text: str, opts: TTSOptions) -> bytes:
        """Synthesize text using the selected multi-key policy."""
        return await self._execute(OP_TTS, lambda src: src.tts(text, opts))

    async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
        """Transcribe WAV audio using the selected multi-key policy."""
        return await self._execute(OP_STT, lambda src: src.stt(wav, filename=filename))

    async def detect_plate(
        self,
        image_bytes: bytes,
        filename: str = "plate.jpg",
        content_type: str = "image/jpeg",
    ) -> PlateDetectionResult:
        """Detect license plate across enabled Trải nghiệm keys with failover."""

        async def _call(src: ViettelAISource) -> PlateDetectionResult:
            if not isinstance(src, TraiNghiemSource):
                raise ViettelAIError(
                    "Nhận dạng biển số yêu cầu token gói Trải nghiệm (Viettel AI)"
                )
            return await src.detect_plate(
                image_bytes, filename=filename, content_type=content_type
            )

        return await self._execute(OP_ANPR, _call)

    async def _execute(
        self,
        operation: str,
        fn: Callable[[ViettelAISource], Awaitable[_T]],
    ) -> _T:
        candidates = self._candidate_sources(operation)
        if not candidates:
            if operation == OP_ANPR:
                raise ViettelAIError(
                    "Nhận dạng biển số yêu cầu token gói Trải nghiệm (Viettel AI)"
                )
            raise ViettelAIError("Chưa cấu hình nguồn Viettel AI nào")

        max_attempts = len(candidates)
        attempts = 0
        failures: list[tuple[str, str]] = []
        last_exc: ViettelAIError | None = None

        for item in candidates:
            if attempts >= max_attempts:
                break
            if self.is_key_in_cooldown(item.key_id, operation):
                prev_err = self._last_key_errors.get(operation, {}).get(item.key_id)
                reason = (
                    f"đang tạm nghỉ ({self._sanitize(prev_err)})"
                    if prev_err
                    else "đang tạm nghỉ"
                )
                failures.append((item.label, reason))
                continue

            attempts += 1
            try:
                result = await fn(item.source)
            except ViettelAIAuthError as err:
                safe_msg = self._record_error(operation, item, err, notify=False)
                self._set_cooldown(item.key_id, _ALL_OPERATIONS, self._cooldown_seconds)
                self._notify()
                _LOGGER.warning(
                    "Khoá %s lỗi xác thực/quyền (%s); tạm nghỉ %.0f giây và thử khoá kế tiếp",
                    item.label,
                    safe_msg,
                    self._cooldown_seconds,
                )
                failures.append((item.label, safe_msg))
                last_exc = err
                continue
            except ViettelAIQuotaError as err:
                safe_msg = self._record_error(operation, item, err, notify=False)
                if err.is_rate_limit:
                    if (
                        err.retry_after is not None
                        and math.isfinite(err.retry_after)
                        and err.retry_after > 0
                    ):
                        wait_seconds = min(err.retry_after, self._cooldown_seconds)
                    else:
                        wait_seconds = self._rate_limit_cooldown_seconds
                    self._set_cooldown(item.key_id, (operation,), wait_seconds)
                    _LOGGER.warning(
                        "Khoá %s (%s) bị giới hạn 429 (%s); tạm nghỉ %.0f giây và thử khoá kế tiếp",
                        item.label,
                        operation,
                        safe_msg,
                        wait_seconds,
                    )
                else:
                    target_ops = (
                        _ALL_OPERATIONS
                        if _is_expiry_error_message(safe_msg)
                        else (operation,)
                    )
                    self._set_cooldown(item.key_id, target_ops, self._cooldown_seconds)
                    _LOGGER.warning(
                        "Khoá %s (%s) hết hạn mức/hết hạn (%s); tạm nghỉ %.0f giây và thử khoá kế tiếp",
                        item.label,
                        operation,
                        safe_msg,
                        self._cooldown_seconds,
                    )
                self._notify()
                failures.append((item.label, safe_msg))
                last_exc = err
                continue
            except (ViettelAIConnectionError, ViettelAIAPIError) as err:
                safe_msg = self._record_error(operation, item, err, notify=False)
                if self._transient_cooldown_seconds > 0:
                    self._set_cooldown(
                        item.key_id, (operation,), self._transient_cooldown_seconds
                    )
                self._notify()
                _LOGGER.warning(
                    "Khoá %s (%s) gặp lỗi tạm thời (%s); thử khoá kế tiếp",
                    item.label,
                    operation,
                    safe_msg,
                )
                failures.append((item.label, safe_msg))
                last_exc = err
                continue
            except ViettelAIError as err:
                safe_msg = self._record_error(operation, item, err)
                failures.append((item.label, safe_msg))
                last_exc = err
                continue

            self._record_success(operation, item)
            return result

        detail = "; ".join(f"{label}: {reason}" for label, reason in failures)
        summary = self._sanitize(f"Mọi khoá đều lỗi: {detail}")
        if last_exc is not None and type(last_exc) is not ViettelAIError:
            raise type(last_exc)(
                summary,
                http_status=last_exc.http_status,
                retry_after=last_exc.retry_after,
                is_rate_limit=last_exc.is_rate_limit,
            ) from last_exc
        raise ViettelAIError(summary) from last_exc
