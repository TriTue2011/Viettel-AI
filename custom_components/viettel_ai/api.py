"""Async API clients for Viettel AI (Trải nghiệm, Model Hub, and ANPR)."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import base64
import json
import logging
import math
import re
from typing import Any

import aiohttp

from .audio import describe_payload_structure, extract_stt_text
from .const import (
    ANPR_ENDPOINT,
    ANPR_TIMEOUT_SECONDS,
    API_BASE_URL,
    DEFAULT_FORMAT,
    DEFAULT_LANGUAGE,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    DEFAULT_VOICES,
    DEFAULT_VOICES_MAP,
    DEFAULT_WITHOUT_FILTER,
    FORMAT_MP3,
    FORMAT_TO_RETURN_OPTION,
    FORMAT_WAV,
    MODEL_HUB_BASE_URL,
    MODEL_HUB_OCR_ENDPOINT,
    MODEL_HUB_STT_ENDPOINT,
    MODEL_HUB_STT_MODEL,
    MODEL_HUB_TTS_ENDPOINT,
    MODEL_HUB_TTS_MODEL,
    OCR_TIMEOUT_SECONDS,
    SOURCE_COOLDOWN_SECONDS,
    STT_ENDPOINT,
    STT_TIMEOUT_SECONDS,
    TTS_ENDPOINT,
    TTS_TIMEOUT_SECONDS,
    TTS_VOICES_ENDPOINT,
    VALIDATION_TEXT,
    VOICES_TIMEOUT_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

_AUTH_ERROR_CODES: frozenset[Any] = frozenset({401, 403, "401", "403"})
_OPENAI_AUTH_CODES: frozenset[str] = frozenset(
    {
        "invalid_api_key",
        "authentication_error",
        "permission_error",
        "permission_denied",
        "unauthorized",
        "forbidden",
    }
)
_QUOTA_ERROR_CODES: frozenset[str] = frozenset(
    {
        "402",
        "429",
        "insufficient_quota",
        "quota_exceeded",
        "limit_exceeded",
        "rate_limit_exceeded",
        "billing_hard_limit_reached",
        "expired",
    }
)
_QUOTA_ERROR_TYPES: frozenset[str] = frozenset(
    {
        "insufficient_quota",
        "rate_limit_error",
    }
)
_QUOTA_MESSAGE_KEYWORDS: tuple[str, ...] = (
    "hết hạn mức",
    "vượt hạn mức",
    "vượt quá hạn mức",
    "hết lượt",
    "hết quota",
    "hết hạn sử dụng",
    "hết hạn gói",
    "tài khoản hết hạn",
    "token hết hạn",
    "hết tiền",
    "hết số dư",
    "quota",
    "rate limit",
    "too many requests",
    "insufficient quota",
    "insufficient credit",
    "insufficient balance",
    "limit exceeded",
    "token expired",
    "account expired",
    "key expired",
    "subscription expired",
    "plan expired",
    "out of credit",
    "payment required",
)
_STT_SUCCESS_CODES: frozenset[Any] = frozenset(
    {None, 0, 200, "0", "200", "SUCCESS", "success", "OK", "ok"}
)
_VOICE_WRAPPER_KEYS: tuple[str, ...] = ("voices", "data", "response")
_VOICE_CODE_KEYS: tuple[str, ...] = ("code", "voice", "id", "voice_code")
_VOICE_NAME_KEYS: tuple[str, ...] = ("name", "description", "label", "display_name")
_BEARER_RE = re.compile(r"(?i)Bearer\s+\S+")


class ViettelAIError(Exception):
    """Base exception for Viettel AI API errors."""

    def __init__(
        self,
        message: str = "",
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        is_rate_limit: bool = False,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.retry_after = retry_after
        self.is_rate_limit = is_rate_limit


class ViettelAIAuthError(ViettelAIError):
    """Authentication or authorization error from Viettel AI."""


class ViettelAIConnectionError(ViettelAIError):
    """Network or timeout error while communicating with Viettel AI."""


class ViettelAIAPIError(ViettelAIError):
    """Unexpected or error response returned by Viettel AI."""


class ViettelAIQuotaError(ViettelAIAPIError):
    """Quota exhausted, rate-limited, or expired account error from Viettel AI."""


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into positive seconds."""
    if not isinstance(header_value, str):
        return None
    cleaned = header_value.strip()
    if not cleaned:
        return None
    try:
        seconds = float(cleaned)
    except ValueError:
        try:
            retry_dt = parsedate_to_datetime(cleaned)
        except (TypeError, ValueError, IndexError):
            return None
        if retry_dt is None:
            return None
        if retry_dt.tzinfo is None:
            retry_dt = retry_dt.replace(tzinfo=timezone.utc)
        delta = (retry_dt - datetime.now(timezone.utc)).total_seconds()
        if not math.isfinite(delta) or delta <= 0:
            return None
        return min(float(delta), SOURCE_COOLDOWN_SECONDS)
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return min(seconds, SOURCE_COOLDOWN_SECONDS)


@dataclass(frozen=True)
class PlateDetectionResult:
    """Structured result returned by Viettel AI ANPR."""

    bien_so: str
    do_tin_cay: float | None
    mo_ta: str
    request_id: str | None = None
    response_code: Any = None


@dataclass(frozen=True)
class OCRResult:
    """Structured result returned by Viettel AI document OCR (/ocr)."""

    trang: list[str]


_EXPIRY_HEADER_NAMES: tuple[str, ...] = (
    "X-Token-Expires-At",
    "X-Package-Expires-At",
    "X-Subscription-Expires-At",
    "X-Expires-At",
    "X-Expired-At",
)
_EXPIRY_BODY_KEYS: tuple[str, ...] = (
    "expires_at",
    "expired_at",
    "expiry_date",
    "expiration_date",
    "package_expires_at",
    "token_expires_at",
)


def _parse_expiry_value(raw_value: Any) -> datetime | None:
    """Parse an ISO-8601, HTTP-date, or Unix timestamp into an aware UTC datetime."""
    if isinstance(raw_value, bool) or raw_value is None:
        return None
    if isinstance(raw_value, (int, float)):
        ts = float(raw_value)
        if not math.isfinite(ts) or ts <= 0:
            return None
        # Handle millisecond epoch timestamps gracefully
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(raw_value, str):
        cleaned = raw_value.strip()
        if not cleaned:
            return None
        if cleaned.isascii() and cleaned.isdigit():
            return _parse_expiry_value(float(cleaned))
        iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        try:
            parsed = datetime.fromisoformat(iso_candidate)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            pass
        try:
            parsed_http = parsedate_to_datetime(cleaned)
            if parsed_http is None:
                return None
            if parsed_http.tzinfo is None:
                parsed_http = parsed_http.replace(tzinfo=timezone.utc)
            return parsed_http.astimezone(timezone.utc)
        except (TypeError, ValueError, IndexError):
            return None
    return None


def _extract_expiry_datetime(
    headers: Mapping[str, str] | None = None,
    payload: Any = None,
) -> datetime | None:
    """Extract package/token expiry datetime ONLY when explicitly returned by the API."""
    if headers:
        lower_headers = {str(k).lower(): v for k, v in headers.items()}
        for name in _EXPIRY_HEADER_NAMES:
            val = lower_headers.get(name.lower())
            if val:
                parsed = _parse_expiry_value(val)
                if parsed is not None:
                    return parsed
    if isinstance(payload, dict):
        for key in _EXPIRY_BODY_KEYS:
            if key in payload:
                parsed = _parse_expiry_value(payload.get(key))
                if parsed is not None:
                    return parsed
        for nested_key in ("meta", "metadata", "usage", "subscription", "account"):
            nested = payload.get(nested_key)
            if isinstance(nested, dict):
                for key in _EXPIRY_BODY_KEYS:
                    if key in nested:
                        parsed = _parse_expiry_value(nested.get(key))
                        if parsed is not None:
                            return parsed
    return None


def _extract_ocr_pages(payload: Any) -> list[str] | None:
    """Extract list of markdown strings from a Viettel Model Hub /ocr response."""
    if not isinstance(payload, dict):
        return None
    pages = payload.get("pages")
    if not isinstance(pages, list):
        return None
    extracted: list[str] = []
    for page in pages:
        if isinstance(page, dict):
            md = page.get("markdown")
            if isinstance(md, str):
                extracted.append(md)
            elif md is not None:
                extracted.append(str(md))
            else:
                extracted.append("")
        elif isinstance(page, str):
            extracted.append(page)
    if pages and not extracted:
        return None
    return extracted


def _describe_payload_summary(payload: Any) -> str:
    """Summarize a payload's type and field/item count without logging raw key names."""
    if isinstance(payload, dict):
        return f"dict(fields={len(payload)})"
    if isinstance(payload, list):
        return f"list(len={len(payload)})"
    return type(payload).__name__


def _serialize_json_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize a JSON payload to UTF-8 bytes off the event loop."""
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _encode_ocr_document_payload(
    image_bytes: bytes,
    model: str,
    content_type: str,
) -> bytes:
    """Base64-encode an OCR image and serialize the JSON request body."""
    mime = (
        content_type.strip()
        if isinstance(content_type, str) and content_type.strip()
        else "image/jpeg"
    )
    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{mime};base64,{b64}"
    payload: dict[str, Any] = {
        "model": model,
        "document": {
            "type": "image_url",
            "image_url": data_url,
        },
    }
    return _serialize_json_bytes(payload)


def sanitize_secrets(message: str, secrets: Iterable[str] = ()) -> str:
    """Redact configured secrets (longest first) and Bearer tokens from a string."""
    result = message
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        result = result.replace(secret, "***")
    return _BEARER_RE.sub("Bearer ***", result)


def _sanitize_message(message: str, token: str) -> str:
    """Redact any occurrence of the API token or Bearer token from a string."""
    return sanitize_secrets(message, (token,))


def _try_decode_json(raw: bytes) -> tuple[bool, Any]:
    """Decode UTF-8 JSON bytes without raising."""
    if not raw:
        return (False, None)
    try:
        return (True, json.loads(raw.decode("utf-8", errors="replace")))
    except ValueError:
        return (False, None)


def _extract_error_fields(payload: Any) -> tuple[Any, str | None]:
    """Extract (code, message) from a decoded JSON error dictionary."""
    if not isinstance(payload, dict):
        return (None, None)

    code = payload.get("code")
    for key in ("vi_message", "en_message", "message"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return (code, val.strip())
    return (code, None)


def _extract_openai_error_fields(payload: Any) -> tuple[Any, str | None, str | None]:
    """Extract (code, message, error_type) from OpenAI-style or Viettel JSON errors."""
    if not isinstance(payload, dict):
        return (None, None, None)

    err = payload.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        err_type = err.get("type")
        type_str = err_type.strip() if isinstance(err_type, str) and err_type.strip() else None
        raw_msg = err.get("message")
        msg_str = raw_msg.strip() if isinstance(raw_msg, str) and raw_msg.strip() else None
        return (code, msg_str, type_str)
    if isinstance(err, str) and err.strip():
        return (payload.get("code"), err.strip(), None)

    code, msg_str = _extract_error_fields(payload)
    return (code, msg_str, None)


def _is_auth_error(
    http_status: int | None,
    code: Any,
    error_type: str | None = None,
) -> bool:
    """Return True if status/code/type denotes an authentication/authorization error."""
    if http_status in (401, 403):
        return True
    if code in _AUTH_ERROR_CODES:
        return True
    if isinstance(code, str) and code.strip().lower() in _OPENAI_AUTH_CODES:
        return True
    if isinstance(error_type, str) and error_type.strip().lower() in _OPENAI_AUTH_CODES:
        return True
    return False


def _is_quota_or_expiry_error(
    http_status: int | None,
    code: Any,
    message: str | None,
    error_type: str | None = None,
) -> bool:
    """Return True if status, code, type, or message denotes quota/rate/expiry failure."""
    if http_status in (402, 429):
        return True
    if code is not None and not isinstance(code, bool):
        if str(code).strip().lower() in _QUOTA_ERROR_CODES:
            return True
    if isinstance(error_type, str) and error_type.strip().lower() in _QUOTA_ERROR_TYPES:
        return True
    if isinstance(message, str) and message:
        lowered = message.lower()
        if any(keyword in lowered for keyword in _QUOTA_MESSAGE_KEYWORDS):
            return True
    return False


def _format_api_error(
    prefix: str,
    http_status: int | None,
    code: Any,
    message: str | None,
    token: str,
) -> str:
    """Build a readable, secret-safe error message."""
    details: list[str] = []
    if http_status is not None:
        details.append(f"HTTP {http_status}")
    if code is not None:
        details.append(f"code={code}")
    header = f"{prefix} ({', '.join(details)})" if details else prefix
    if message:
        return _sanitize_message(f"{header}: {message}", token)
    return _sanitize_message(header, token)


def _first_non_empty_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    """Return the first non-empty stripped string value among candidate keys."""
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _parse_confidence(raw_value: Any) -> float | None:
    """Convert an ANPR confidence value to float when valid."""
    if isinstance(raw_value, bool) or raw_value is None:
        return None
    if isinstance(raw_value, (int, float)):
        val = float(raw_value)
        return val if math.isfinite(val) else None
    if isinstance(raw_value, str):
        cleaned = raw_value.strip()
        if not cleaned:
            return None
        try:
            val = float(cleaned)
        except ValueError:
            return None
        return val if math.isfinite(val) else None
    return None


def _parse_voices_payload(payload: Any) -> list[tuple[str, str]]:
    """Parse flexible Viettel AI voices payloads into deduplicated (code, name) tuples."""
    current = payload
    for _ in range(3):
        if not isinstance(current, dict):
            break
        unwrapped = False
        for key in _VOICE_WRAPPER_KEYS:
            if key in current and isinstance(current[key], (list, dict)):
                current = current[key]
                unwrapped = True
                break
        if not unwrapped:
            break

    parsed: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(code: str, name: str | None) -> None:
        cleaned_code = code.strip()
        if not cleaned_code or cleaned_code in seen:
            return
        seen.add(cleaned_code)
        cleaned_name = (
            name.strip()
            if isinstance(name, str) and name.strip()
            else DEFAULT_VOICES_MAP.get(cleaned_code, cleaned_code)
        )
        parsed.append((cleaned_code, cleaned_name))

    if isinstance(current, list):
        for item in current:
            if isinstance(item, dict):
                code = _first_non_empty_str(item, _VOICE_CODE_KEYS)
                if code:
                    name = _first_non_empty_str(item, _VOICE_NAME_KEYS)
                    # 19/12 chủ máy «có giọng miền nam nhưng sao tôi không thấy»: tên API chỉ là «Diễm My chất lượng
                    # cao», vùng miền nằm ở «description» ⇒ ghép vào để danh sách giọng trong HA thấy được Bắc/Trung/Nam.
                    desc = item.get("description")
                    if name and isinstance(desc, str) and desc.strip() and desc.strip() not in name:
                        name = f"{name.strip()} — {desc.strip()}"
                    _add(code, name)
            elif isinstance(item, str):
                _add(item, None)
    elif isinstance(current, dict):
        # Ignore HTTP 200 error envelopes such as {"code": 401, "message": "..."}
        # instead of treating error keys as fake voice entries.
        if "code" in current:
            code = current.get("code")
            if isinstance(code, bool) or code not in _STT_SUCCESS_CODES:
                return []
        if any(key in current for key in ("vi_message", "en_message", "message")):
            return []
        for raw_code, raw_name in current.items():
            if isinstance(raw_code, str):
                _add(raw_code, raw_name if isinstance(raw_name, str) else None)

    return parsed


def _build_classified_error(
    *,
    service_label: str,
    http_status: int | None,
    code: Any,
    message: str | None,
    secret: str,
    error_type: str | None = None,
    auth_prefix: str = "Token Viettel AI không hợp lệ hoặc bị từ chối",
    retry_after: float | None = None,
) -> ViettelAIError:
    """Classify an API error into Auth, Quota, or generic API error."""
    code_str = (
        str(code).strip().lower()
        if code is not None and not isinstance(code, bool)
        else ""
    )
    err_type_str = error_type.strip().lower() if isinstance(error_type, str) else ""
    is_rate_limit = (
        http_status == 429
        or code_str in ("429", "rate_limit_exceeded")
        or err_type_str == "rate_limit_error"
    )
    if _is_auth_error(http_status, code, error_type):
        return ViettelAIAuthError(
            _format_api_error(auth_prefix, http_status, code, message, secret),
            http_status=http_status,
            retry_after=retry_after,
            is_rate_limit=False,
        )
    if _is_quota_or_expiry_error(http_status, code, message, error_type):
        return ViettelAIQuotaError(
            _format_api_error(
                f"Hết hạn mức hoặc giới hạn {service_label}",
                http_status,
                code,
                message,
                secret,
            ),
            http_status=http_status,
            retry_after=retry_after,
            is_rate_limit=is_rate_limit,
        )
    return ViettelAIAPIError(
        _format_api_error(f"Lỗi {service_label}", http_status, code, message, secret),
        http_status=http_status,
        retry_after=retry_after,
        is_rate_limit=False,
    )


class ViettelAIClient:
    """Client for Viettel AI (gói Trải nghiệm) TTS, STT, and ANPR REST APIs."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        base_url: str = API_BASE_URL,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._token = token
        self._base_url = base_url.rstrip("/")
        self.last_expiry: datetime | None = None

    def __repr__(self) -> str:
        """Return a safe representation with the token redacted."""
        return f"ViettelAIClient(base_url={self._base_url!r}, token='***')"

    async def async_synthesize(
        self,
        text: str,
        voice: str,
        speed: float,
        audio_format: str,
        without_filter: bool,
    ) -> bytes:
        """Synthesize speech audio bytes from text via Viettel AI TTS."""
        if audio_format not in FORMAT_TO_RETURN_OPTION:
            raise ValueError(f"Unsupported audio format: {audio_format!r}")

        url = f"{self._base_url}{TTS_ENDPOINT}"
        payload = {
            "text": text,
            "voice": voice,
            "speed": speed,
            "tts_return_option": FORMAT_TO_RETURN_OPTION[audio_format],
            "token": self._token,
            "without_filter": bool(without_filter),
        }
        headers = {"accept": "*/*"}
        timeout = aiohttp.ClientTimeout(total=TTS_TIMEOUT_SECONDS)

        try:
            async with self._session.post(
                url,
                headers=headers,
                json=payload,
                timeout=timeout,
            ) as resp:
                raw = await resp.read()
                status = resp.status
                content_type = resp.headers.get("Content-Type", "").lower()
                request_id = resp.headers.get("request_id")
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                expiry = _extract_expiry_datetime(resp.headers)
                if expiry is not None:
                    self.last_expiry = expiry
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối Viettel AI TTS: {err}", self._token)
            ) from err

        if status in (401, 403, 402, 429):
            decoded_ok, decoded = _try_decode_json(raw)
            code, message = _extract_error_fields(decoded) if decoded_ok else (None, None)
            raise _build_classified_error(
                service_label="Viettel AI TTS",
                http_status=status,
                code=code,
                message=message,
                secret=self._token,
                retry_after=retry_after,
            )

        looks_like_json = "application/json" in content_type or raw.lstrip().startswith(
            b"{"
        )
        if status >= 400 or looks_like_json:
            decoded_ok, decoded = _try_decode_json(raw)
            if decoded_ok and isinstance(decoded, dict):
                code, message = _extract_error_fields(decoded)
                raise _build_classified_error(
                    service_label="Viettel AI TTS",
                    http_status=status if status >= 400 else None,
                    code=code,
                    message=message,
                    secret=self._token,
                    retry_after=retry_after,
                )
            if status >= 400:
                raise ViettelAIAPIError(
                    f"Lỗi Viettel AI TTS (HTTP {status})",
                    http_status=status,
                    retry_after=retry_after,
                )
            if "application/json" in content_type:
                raise ViettelAIAPIError(
                    "Viettel AI TTS trả về phản hồi JSON không hợp lệ"
                )

        if not raw:
            raise ViettelAIAPIError("Viettel AI TTS trả về dữ liệu âm thanh rỗng")

        if request_id:
            _LOGGER.debug(
                "Viettel AI TTS thành công (request_id=%s)",
                _sanitize_message(str(request_id), self._token),
            )
        return raw

    async def async_validate_token(self) -> None:
        """Validate the configured API token using a short synthesis request."""
        await self.async_synthesize(
            text=VALIDATION_TEXT,
            voice=DEFAULT_VOICE,
            speed=DEFAULT_SPEED,
            audio_format=DEFAULT_FORMAT,
            without_filter=DEFAULT_WITHOUT_FILTER,
        )

    async def async_get_voices(self) -> list[tuple[str, str]]:
        """Fetch available TTS voices, falling back to built-in defaults on failure."""
        url = f"{self._base_url}{TTS_VOICES_ENDPOINT}"
        timeout = aiohttp.ClientTimeout(total=VOICES_TIMEOUT_SECONDS)

        try:
            async with self._session.get(url, timeout=timeout) as resp:
                status = resp.status
                raw = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            _LOGGER.warning(
                "Không lấy được danh sách giọng Viettel AI (%s); dùng danh sách mặc định",
                _sanitize_message(str(err), self._token),
            )
            return list(DEFAULT_VOICES)

        if status != 200:
            _LOGGER.warning(
                "API danh sách giọng Viettel AI trả về HTTP %s; dùng danh sách mặc định",
                status,
            )
            return list(DEFAULT_VOICES)

        decoded_ok, payload = _try_decode_json(raw)
        if not decoded_ok:
            _LOGGER.warning(
                "Phản hồi danh sách giọng Viettel AI không phải JSON hợp lệ; dùng danh sách mặc định"
            )
            return list(DEFAULT_VOICES)

        voices = _parse_voices_payload(payload)
        if not voices:
            _LOGGER.warning(
                "Danh sách giọng Viettel AI rỗng; dùng danh sách mặc định"
            )
            return list(DEFAULT_VOICES)

        return voices

    async def async_recognize(
        self,
        wav_bytes: bytes,
        filename: str = "audio.wav",
    ) -> str:
        """Transcribe WAV audio bytes to Vietnamese text via Viettel AI STT."""
        url = f"{self._base_url}{STT_ENDPOINT}"
        form = aiohttp.FormData()
        form.add_field(
            "file",
            wav_bytes,
            filename=filename,
            content_type="audio/wav",
        )
        form.add_field("token", self._token)
        headers = {"accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=STT_TIMEOUT_SECONDS)

        try:
            async with self._session.post(
                url,
                data=form,
                headers=headers,
                timeout=timeout,
            ) as resp:
                raw = await resp.read()
                status = resp.status
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                expiry = _extract_expiry_datetime(resp.headers)
                if expiry is not None:
                    self.last_expiry = expiry
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối Viettel AI STT: {err}", self._token)
            ) from err

        if status in (401, 403, 402, 429):
            decoded_ok, decoded = _try_decode_json(raw)
            code, message = _extract_error_fields(decoded) if decoded_ok else (None, None)
            raise _build_classified_error(
                service_label="Viettel AI STT",
                http_status=status,
                code=code,
                message=message,
                secret=self._token,
                retry_after=retry_after,
            )

        decoded_ok, payload = _try_decode_json(raw)
        if not decoded_ok:
            raise ViettelAIAPIError(
                f"Phản hồi Viettel AI STT không phải JSON hợp lệ (HTTP {status})",
                http_status=status if status >= 400 else None,
                retry_after=retry_after,
            )

        body_expiry = _extract_expiry_datetime(payload=payload)
        if body_expiry is not None:
            self.last_expiry = body_expiry

        if status >= 400:
            code, message = _extract_error_fields(payload)
            raise _build_classified_error(
                service_label="Viettel AI STT",
                http_status=status,
                code=code,
                message=message,
                secret=self._token,
                retry_after=retry_after,
            )

        if isinstance(payload, dict):
            code, message = _extract_error_fields(payload)
            if _is_auth_error(None, code) or (
                isinstance(code, bool) or code not in _STT_SUCCESS_CODES
            ):
                raise _build_classified_error(
                    service_label="Viettel AI STT",
                    http_status=None,
                    code=code,
                    message=message,
                    secret=self._token,
                    retry_after=retry_after,
                )

        text = extract_stt_text(payload)
        if text is None:
            _LOGGER.warning(
                "Không tìm thấy văn bản trong phản hồi Viettel AI STT; cấu trúc khóa: %s",
                describe_payload_structure(payload),
            )
            raise ViettelAIAPIError(
                "Không đọc được kết quả nhận dạng giọng nói từ phản hồi Viettel AI"
            )

        return text

    async def async_detect_plate(
        self,
        image_bytes: bytes,
        filename: str = "plate.jpg",
        content_type: str = "image/jpeg",
    ) -> PlateDetectionResult:
        """Detect license plate number from an image via Viettel AI ANPR."""
        url = f"{self._base_url}{ANPR_ENDPOINT}"
        form = aiohttp.FormData()
        form.add_field(
            "file",
            image_bytes,
            filename=filename,
            content_type=content_type,
        )
        form.add_field("token", self._token)
        headers = {"accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=ANPR_TIMEOUT_SECONDS)

        try:
            async with self._session.post(
                url,
                data=form,
                headers=headers,
                timeout=timeout,
            ) as resp:
                raw = await resp.read()
                status = resp.status
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối Viettel AI ANPR: {err}", self._token)
            ) from err

        if status in (401, 403, 402, 429):
            decoded_ok, decoded = _try_decode_json(raw)
            code, message = _extract_error_fields(decoded) if decoded_ok else (None, None)
            raise _build_classified_error(
                service_label="Viettel AI ANPR",
                http_status=status,
                code=code,
                message=message,
                secret=self._token,
                retry_after=retry_after,
            )

        decoded_ok, payload = _try_decode_json(raw)
        if not decoded_ok:
            raise ViettelAIAPIError(
                f"Phản hồi Viettel AI ANPR không phải JSON hợp lệ (HTTP {status})",
                http_status=status if status >= 400 else None,
                retry_after=retry_after,
            )

        if status >= 400:
            code, message = _extract_error_fields(payload)
            if status == 500:
                # Đo thật 19/12: ảnh chỉ có biển (không thấy xe) hoặc không có biển ⇒ Viettel trả 500 chung chung.
                message = (
                    "Không nhận ra xe/biển số trong ảnh — ảnh cần thấy rõ cả xe và biển số "
                    f"({message or 'Internal Server Error'})"
                )
            raise _build_classified_error(
                service_label="Viettel AI ANPR",
                http_status=status,
                code=code,
                message=message,
                secret=self._token,
                retry_after=retry_after,
            )

        if not isinstance(payload, dict):
            _LOGGER.warning(
                "Phản hồi Viettel AI ANPR không phải đối tượng JSON; cấu trúc: %s",
                describe_payload_structure(payload),
            )
            raise ViettelAIAPIError(
                "Phản hồi Viettel AI ANPR không đúng định dạng mong đợi"
            )

        if "code" in payload:
            code, message = _extract_error_fields(payload)
            if isinstance(code, bool) or code not in _STT_SUCCESS_CODES:
                raise _build_classified_error(
                    service_label="Viettel AI ANPR",
                    http_status=None,
                    code=code,
                    message=message,
                    secret=self._token,
                    retry_after=retry_after,
                )

        if "number" not in payload:
            response_code = payload.get("response_code")
            _, message = _extract_error_fields(payload)
            if (
                response_code is not None
                and (isinstance(response_code, bool) or response_code not in _STT_SUCCESS_CODES)
            ) or message:
                raise _build_classified_error(
                    service_label="Viettel AI ANPR",
                    http_status=None,
                    code=response_code,
                    message=message,
                    secret=self._token,
                    retry_after=retry_after,
                )
            _LOGGER.warning(
                "Không tìm thấy trường 'number' trong phản hồi Viettel AI ANPR; cấu trúc khóa: %s",
                describe_payload_structure(payload),
            )
            raise ViettelAIAPIError(
                "Không đọc được kết quả nhận dạng biển số từ phản hồi Viettel AI"
            )

        raw_number = payload.get("number")
        bien_so = "" if raw_number is None else str(raw_number).strip()
        do_tin_cay = _parse_confidence(payload.get("confident"))
        raw_desc = payload.get("description")
        mo_ta = "" if raw_desc is None else str(raw_desc).strip()
        raw_req_id = payload.get("request_id")
        req_id = (
            _sanitize_message(str(raw_req_id), self._token)
            if raw_req_id is not None
            else None
        )
        return PlateDetectionResult(
            bien_so=bien_so,
            do_tin_cay=do_tin_cay,
            mo_ta=mo_ta,
            request_id=req_id,
            response_code=payload.get("response_code"),
        )


class ModelHubClient:
    """OpenAI-compatible client for Viettel AI Model Hub TTS & STT APIs."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        base_url: str = MODEL_HUB_BASE_URL,
        *,
        executor_job: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        """Initialize the Model Hub client."""
        self._session = session
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._executor_job = executor_job
        self._strip_extra_tts_params = False
        self._logged_extra_params_fallback = False
        self.last_expiry: datetime | None = None

    def set_executor_job(
        self, executor_job: Callable[..., Awaitable[Any]] | None
    ) -> None:
        """Configure the Home Assistant executor runner for CPU-bound OCR encoding."""
        self._executor_job = executor_job

    def __repr__(self) -> str:
        """Return a safe representation with the API key redacted."""
        return f"ModelHubClient(base_url={self._base_url!r}, api_key='***')"

    def _auth_headers(self, accept: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": accept,
        }

    async def _post_tts(
        self,
        url: str,
        payload: dict[str, Any],
    ) -> tuple[int, bytes, str, float | None]:
        """Execute one Model Hub TTS HTTP request and return (status, raw, content_type, retry_after)."""
        timeout = aiohttp.ClientTimeout(total=TTS_TIMEOUT_SECONDS)
        try:
            async with self._session.post(
                url,
                headers=self._auth_headers("*/*"),
                json=payload,
                timeout=timeout,
            ) as resp:
                raw = await resp.read()
                expiry = _extract_expiry_datetime(resp.headers)
                if expiry is not None:
                    self.last_expiry = expiry
                return (
                    resp.status,
                    raw,
                    resp.headers.get("Content-Type", "").lower(),
                    _parse_retry_after(resp.headers.get("Retry-After")),
                )
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối Model Hub TTS: {err}", self._api_key)
            ) from err

    def _handle_tts_error_response(
        self,
        status: int,
        raw: bytes,
        content_type: str,
        retry_after: float | None = None,
    ) -> None:
        """Inspect non-audio or error TTS response and raise a classified error."""
        decoded_ok, decoded = _try_decode_json(raw)
        if decoded_ok and isinstance(decoded, dict):
            code, message, err_type = _extract_openai_error_fields(decoded)
            raise _build_classified_error(
                service_label="Model Hub TTS",
                http_status=status if status >= 400 else None,
                code=code,
                message=message,
                secret=self._api_key,
                error_type=err_type,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )
        if status in (401, 403, 402, 429):
            raise _build_classified_error(
                service_label="Model Hub TTS",
                http_status=status,
                code=None,
                message=None,
                secret=self._api_key,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )
        if status >= 400:
            raise ViettelAIAPIError(
                f"Lỗi Model Hub TTS (HTTP {status})",
                http_status=status,
                retry_after=retry_after,
            )
        if "application/json" in content_type:
            raise ViettelAIAPIError("Model Hub TTS trả về phản hồi JSON không hợp lệ")

    async def async_synthesize(
        self,
        text: str,
        audio_format: str = DEFAULT_FORMAT,
        voice: str = DEFAULT_VOICE,
        speed: float = DEFAULT_SPEED,
    ) -> bytes:
        """Synthesize speech audio bytes via Model Hub /audio/speech."""
        if audio_format not in (FORMAT_MP3, FORMAT_WAV):
            raise ValueError(f"Unsupported audio format: {audio_format!r}")

        url = f"{self._base_url}{MODEL_HUB_TTS_ENDPOINT}"
        base_payload: dict[str, Any] = {
            "model": MODEL_HUB_TTS_MODEL,
            "input": text,
            "response_format": audio_format,
            # Đo thật 19/12: thiếu «voice» thì Model Hub trả HTTP 500 «Request is missing required parameters» ⇒ luôn gửi.
            "voice": voice.strip() if isinstance(voice, str) and voice.strip() else DEFAULT_VOICE,
        }
        payload = dict(base_payload)
        sent_extra = False
        if not self._strip_extra_tts_params:
            if (
                not isinstance(speed, bool)
                and isinstance(speed, (int, float))
                and math.isfinite(float(speed))
                and not math.isclose(float(speed), DEFAULT_SPEED, abs_tol=1e-6)
            ):
                payload["speed"] = float(speed)
                sent_extra = True

        status, raw, content_type, retry_after = await self._post_tts(url, payload)

        if sent_extra and status == 400:
            decoded_ok, decoded = _try_decode_json(raw)
            code, message, err_type = (
                _extract_openai_error_fields(decoded) if decoded_ok else (None, None, None)
            )
            if not _is_auth_error(status, code, err_type) and not _is_quota_or_expiry_error(
                status, code, message, err_type
            ):
                retry_status, retry_raw, retry_ct, retry_ra = await self._post_tts(
                    url, base_payload
                )
                retry_looks_json = (
                    "application/json" in retry_ct
                    or retry_raw.lstrip().startswith(b"{")
                )
                if retry_status < 400 and not retry_looks_json and retry_raw:
                    self._strip_extra_tts_params = True
                    if not self._logged_extra_params_fallback:
                        self._logged_extra_params_fallback = True
                        _LOGGER.warning(
                            "Model Hub TTS từ chối tham số voice/speed; tự động gửi lại không kèm các tham số này từ nay về sau"
                        )
                    return retry_raw
                status, raw, content_type, retry_after = (
                    retry_status,
                    retry_raw,
                    retry_ct,
                    retry_ra,
                )

        looks_like_json = "application/json" in content_type or raw.lstrip().startswith(
            b"{"
        )
        if status >= 400 or looks_like_json:
            self._handle_tts_error_response(
                status, raw, content_type, retry_after=retry_after
            )

        if not raw:
            raise ViettelAIAPIError("Model Hub TTS trả về dữ liệu âm thanh rỗng")

        return raw

    async def async_validate_api_key(self) -> None:
        """Validate the configured Model Hub API key using a short TTS request."""
        await self.async_synthesize(
            text=VALIDATION_TEXT,
            audio_format=DEFAULT_FORMAT,
        )

    async def async_recognize(
        self,
        wav_bytes: bytes,
        filename: str = "audio.wav",
    ) -> str:
        """Transcribe WAV audio bytes to Vietnamese text via Model Hub /audio/transcriptions."""
        url = f"{self._base_url}{MODEL_HUB_STT_ENDPOINT}"
        form = aiohttp.FormData()
        form.add_field("model", MODEL_HUB_STT_MODEL)
        form.add_field(
            "file",
            wav_bytes,
            filename=filename,
            content_type="audio/wav",
        )
        form.add_field("language", DEFAULT_LANGUAGE)
        timeout = aiohttp.ClientTimeout(total=STT_TIMEOUT_SECONDS)

        try:
            async with self._session.post(
                url,
                data=form,
                headers=self._auth_headers("application/json"),
                timeout=timeout,
            ) as resp:
                raw = await resp.read()
                status = resp.status
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối Model Hub STT: {err}", self._api_key)
            ) from err

        if status in (401, 403, 402, 429):
            decoded_ok, decoded = _try_decode_json(raw)
            code, message, err_type = (
                _extract_openai_error_fields(decoded) if decoded_ok else (None, None, None)
            )
            raise _build_classified_error(
                service_label="Model Hub STT",
                http_status=status,
                code=code,
                message=message,
                secret=self._api_key,
                error_type=err_type,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )

        decoded_ok, payload = _try_decode_json(raw)
        if not decoded_ok:
            raise ViettelAIAPIError(
                f"Phản hồi Model Hub STT không phải JSON hợp lệ (HTTP {status})",
                http_status=status if status >= 400 else None,
                retry_after=retry_after,
            )

        if status >= 400:
            code, message, err_type = _extract_openai_error_fields(payload)
            raise _build_classified_error(
                service_label="Model Hub STT",
                http_status=status,
                code=code,
                message=message,
                secret=self._api_key,
                error_type=err_type,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )

        if isinstance(payload, dict) and "error" in payload and payload.get("error"):
            code, message, err_type = _extract_openai_error_fields(payload)
            raise _build_classified_error(
                service_label="Model Hub STT",
                http_status=None,
                code=code,
                message=message,
                secret=self._api_key,
                error_type=err_type,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )

        if isinstance(payload, dict) and isinstance(payload.get("text"), str):
            return payload["text"].strip()

        text = extract_stt_text(payload)
        if text is None:
            _LOGGER.warning(
                "Không tìm thấy văn bản trong phản hồi Model Hub STT; cấu trúc khóa: %s",
                describe_payload_structure(payload),
            )
            raise ViettelAIAPIError(
                "Không đọc được kết quả nhận dạng giọng nói từ phản hồi Model Hub"
            )

        return text

    async def _post_ocr_json(
        self,
        url: str,
        payload: dict[str, Any] | bytes,
        service_label: str,
        *,
        executor_job: Callable[..., Awaitable[Any]] | None = None,
    ) -> Any:
        """POST JSON payload to a Model Hub OCR endpoint and return decoded JSON."""
        if isinstance(payload, (bytes, bytearray)):
            body_bytes = bytes(payload)
        else:
            run_in_executor = (
                executor_job if executor_job is not None else self._executor_job
            )
            if run_in_executor is not None:
                body_bytes = await run_in_executor(_serialize_json_bytes, payload)
            else:
                body_bytes = await asyncio.to_thread(_serialize_json_bytes, payload)
        headers = {
            **self._auth_headers("application/json"),
            "Content-Type": "application/json",
        }
        timeout = aiohttp.ClientTimeout(total=OCR_TIMEOUT_SECONDS)
        try:
            async with self._session.post(
                url,
                headers=headers,
                data=body_bytes,
                timeout=timeout,
            ) as resp:
                raw = await resp.read()
                status = resp.status
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                expiry = _extract_expiry_datetime(resp.headers)
                if expiry is not None:
                    self.last_expiry = expiry
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối {service_label}: {err}", self._api_key)
            ) from err

        if status in (401, 403, 402, 429):
            decoded_ok, decoded = _try_decode_json(raw)
            if decoded_ok:
                body_expiry = _extract_expiry_datetime(payload=decoded)
                if body_expiry is not None:
                    self.last_expiry = body_expiry
            code, message, err_type = (
                _extract_openai_error_fields(decoded)
                if decoded_ok
                else (None, None, None)
            )
            raise _build_classified_error(
                service_label=service_label,
                http_status=status,
                code=code,
                message=message,
                secret=self._api_key,
                error_type=err_type,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )

        decoded_ok, decoded = _try_decode_json(raw)
        if not decoded_ok:
            raise ViettelAIAPIError(
                f"Phản hồi {service_label} không phải JSON hợp lệ (HTTP {status})",
                http_status=status if status >= 400 else None,
                retry_after=retry_after,
            )

        body_expiry = _extract_expiry_datetime(payload=decoded)
        if body_expiry is not None:
            self.last_expiry = body_expiry

        if status >= 400:
            code, message, err_type = _extract_openai_error_fields(decoded)
            raise _build_classified_error(
                service_label=service_label,
                http_status=status,
                code=code,
                message=message,
                secret=self._api_key,
                error_type=err_type,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )

        if isinstance(decoded, dict) and decoded.get("error"):
            code, message, err_type = _extract_openai_error_fields(decoded)
            raise _build_classified_error(
                service_label=service_label,
                http_status=None,
                code=code,
                message=message,
                secret=self._api_key,
                error_type=err_type,
                auth_prefix="API key Model Hub không hợp lệ hoặc bị từ chối",
                retry_after=retry_after,
            )

        return decoded

    async def async_ocr_document(
        self,
        image_bytes: bytes,
        model: str,
        content_type: str = "image/jpeg",
        *,
        executor_job: Callable[..., Awaitable[Any]] | None = None,
    ) -> OCRResult:
        """Extract structured markdown pages from a document image via /ocr."""
        run_in_executor = (
            executor_job if executor_job is not None else self._executor_job
        )
        if run_in_executor is not None:
            body_bytes = await run_in_executor(
                _encode_ocr_document_payload,
                image_bytes,
                model,
                content_type,
            )
        else:
            body_bytes = await asyncio.to_thread(
                _encode_ocr_document_payload,
                image_bytes,
                model,
                content_type,
            )
        url = f"{self._base_url}{MODEL_HUB_OCR_ENDPOINT}"
        decoded = await self._post_ocr_json(
            url,
            body_bytes,
            "Model Hub OCR giấy tờ",
            executor_job=run_in_executor,
        )
        pages = _extract_ocr_pages(decoded)
        if pages is None:
            _LOGGER.warning(
                "Không tìm thấy trường 'pages' trong phản hồi Model Hub OCR; tóm tắt: %s",
                _describe_payload_summary(decoded),
            )
            raise ViettelAIAPIError(
                "Không đọc được các trang OCR từ phản hồi Model Hub"
            )
        return OCRResult(trang=pages)
