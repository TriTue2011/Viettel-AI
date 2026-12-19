"""Async API client for Viettel AI TTS and STT services."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp

from .audio import describe_payload_structure, extract_stt_text
from .const import (
    API_BASE_URL,
    DEFAULT_FORMAT,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    DEFAULT_VOICES,
    DEFAULT_VOICES_MAP,
    DEFAULT_WITHOUT_FILTER,
    FORMAT_TO_RETURN_OPTION,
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
_STT_SUCCESS_CODES: frozenset[Any] = frozenset(
    {None, 0, 200, "0", "200", "SUCCESS", "success", "OK", "ok"}
)
_VOICE_WRAPPER_KEYS: tuple[str, ...] = ("voices", "data", "response")
_VOICE_CODE_KEYS: tuple[str, ...] = ("code", "voice", "id", "voice_code")
_VOICE_NAME_KEYS: tuple[str, ...] = ("name", "description", "label", "display_name")


class ViettelAIError(Exception):
    """Base exception for Viettel AI API errors."""


class ViettelAIAuthError(ViettelAIError):
    """Authentication or authorization error from Viettel AI."""


class ViettelAIConnectionError(ViettelAIError):
    """Network or timeout error while communicating with Viettel AI."""


class ViettelAIAPIError(ViettelAIError):
    """Unexpected or error response returned by Viettel AI."""


def _sanitize_message(message: str, token: str) -> str:
    """Redact any occurrence of the API token from a string."""
    if token:
        return message.replace(token, "***")
    return message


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


def _format_api_error(
    prefix: str,
    http_status: int | None,
    code: Any,
    message: str | None,
    token: str,
) -> str:
    """Build a readable, token-safe error message."""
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


class ViettelAIClient:
    """Client for Viettel AI Text-to-Speech and Speech-to-Text REST APIs."""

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
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối Viettel AI TTS: {err}", self._token)
            ) from err

        if status in (401, 403):
            decoded_ok, decoded = _try_decode_json(raw)
            code, message = _extract_error_fields(decoded) if decoded_ok else (None, None)
            raise ViettelAIAuthError(
                _format_api_error(
                    "Token Viettel AI không hợp lệ hoặc bị từ chối",
                    status,
                    code,
                    message,
                    self._token,
                )
            )

        looks_like_json = "application/json" in content_type or raw.lstrip().startswith(
            b"{"
        )
        if status >= 400 or looks_like_json:
            decoded_ok, decoded = _try_decode_json(raw)
            if decoded_ok and isinstance(decoded, dict):
                code, message = _extract_error_fields(decoded)
                if code in _AUTH_ERROR_CODES:
                    raise ViettelAIAuthError(
                        _format_api_error(
                            "Token Viettel AI không hợp lệ hoặc bị từ chối",
                            status if status >= 400 else None,
                            code,
                            message,
                            self._token,
                        )
                    )
                raise ViettelAIAPIError(
                    _format_api_error(
                        "Lỗi Viettel AI TTS",
                        status if status >= 400 else None,
                        code,
                        message,
                        self._token,
                    )
                )
            if status >= 400:
                raise ViettelAIAPIError(f"Lỗi Viettel AI TTS (HTTP {status})")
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
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as err:
            raise ViettelAIConnectionError(
                _sanitize_message(f"Lỗi kết nối Viettel AI STT: {err}", self._token)
            ) from err

        if status in (401, 403):
            decoded_ok, decoded = _try_decode_json(raw)
            code, message = _extract_error_fields(decoded) if decoded_ok else (None, None)
            raise ViettelAIAuthError(
                _format_api_error(
                    "Token Viettel AI không hợp lệ hoặc bị từ chối",
                    status,
                    code,
                    message,
                    self._token,
                )
            )

        decoded_ok, payload = _try_decode_json(raw)
        if not decoded_ok:
            raise ViettelAIAPIError(
                f"Phản hồi Viettel AI STT không phải JSON hợp lệ (HTTP {status})"
            )

        if status >= 400:
            code, message = _extract_error_fields(payload)
            if code in _AUTH_ERROR_CODES:
                raise ViettelAIAuthError(
                    _format_api_error(
                        "Token Viettel AI không hợp lệ hoặc bị từ chối",
                        status,
                        code,
                        message,
                        self._token,
                    )
                )
            raise ViettelAIAPIError(
                _format_api_error(
                    "Lỗi Viettel AI STT",
                    status,
                    code,
                    message,
                    self._token,
                )
            )

        if isinstance(payload, dict):
            code, message = _extract_error_fields(payload)
            if code in _AUTH_ERROR_CODES:
                raise ViettelAIAuthError(
                    _format_api_error(
                        "Token Viettel AI không hợp lệ hoặc bị từ chối",
                        None,
                        code,
                        message,
                        self._token,
                    )
                )
            if isinstance(code, bool) or code not in _STT_SUCCESS_CODES:
                raise ViettelAIAPIError(
                    _format_api_error(
                        "Lỗi Viettel AI STT",
                        None,
                        code,
                        message,
                        self._token,
                    )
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
