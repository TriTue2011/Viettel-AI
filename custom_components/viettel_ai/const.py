"""Constants for the Viettel AI TTS & STT integration."""
from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "viettel_ai"
PLATFORMS: list[Platform] = [Platform.TTS, Platform.STT]

# API endpoints
API_BASE_URL = "https://viettelai.vn"
TTS_ENDPOINT = "/tts/speech_synthesis"
TTS_VOICES_ENDPOINT = "/tts/voices"
STT_ENDPOINT = "/asr/recognize"

# Timeouts (seconds)
TTS_TIMEOUT_SECONDS = 30
STT_TIMEOUT_SECONDS = 60
VOICES_TIMEOUT_SECONDS = 10

# Text splitting threshold for long TTS messages (characters per request).
# Keeps each Viettel AI synthesis call well within server limits while
# preserving natural sentence boundaries.
TTS_MAX_CHARS = 500

# Upper guard on buffered STT audio stream size (25 MiB) to avoid unbounded memory use.
STT_MAX_AUDIO_BYTES = 25 * 1024 * 1024

# Configuration and option keys
CONF_TOKEN = "token"
CONF_VOICE = "voice"
CONF_SPEED = "speed"
CONF_FORMAT = "format"
CONF_WITHOUT_FILTER = "without_filter"

# Audio format mapping for Viettel AI `tts_return_option`
FORMAT_WAV = "wav"
FORMAT_MP3 = "mp3"
FORMAT_TO_RETURN_OPTION: dict[str, int] = {
    FORMAT_WAV: 2,
    FORMAT_MP3: 3,
}

# Language and option defaults / bounds
DEFAULT_LANGUAGE = "vi"
SUPPORTED_LANGUAGES: list[str] = [DEFAULT_LANGUAGE]

DEFAULT_VOICE = "hn-quynhanh"
DEFAULT_SPEED = 1.0
MIN_SPEED = 0.8
MAX_SPEED = 1.2
SPEED_STEP = 0.1
DEFAULT_FORMAT = FORMAT_MP3
DEFAULT_WITHOUT_FILTER = False

# Short Vietnamese phrase used to verify API token during config flow
VALIDATION_TEXT = "xin chào"

# Built-in fallback list of Viettel AI voices: (voice_code, display_name)
DEFAULT_VOICES: tuple[tuple[str, str], ...] = (
    ("hn-quynhanh", "Quỳnh Anh — Nữ miền Bắc"),
    ("hcm-diemmy", "Diễm My — Nữ miền Nam"),
    ("hue-maingoc", "Mai Ngọc — Nữ miền Trung"),
    ("hn-phuongtrang", "Phương Trang — Nữ miền Bắc"),
    ("hn-thaochi", "Thảo Chi — Nữ miền Bắc"),
    ("hn-thanhha", "Thanh Hà — Nữ miền Bắc"),
    ("hcm-phuongly", "Phương Ly — Nữ miền Nam"),
    ("hcm-thuydung", "Thùy Dung — Nữ miền Nam"),
    ("hn-thanhtung", "Thanh Tùng — Nam miền Bắc"),
    ("hue-baoquoc", "Bảo Quốc — Nam miền Trung"),
    ("hcm-minhquan", "Minh Quân — Nam miền Nam"),
    ("hn-thanhphuong", "Thanh Phương — Nữ miền Bắc"),
    ("hn-namkhanh", "Nam Khánh — Nam miền Bắc"),
    ("hn-leyen", "Lê Yến — Nữ miền Nam"),
    ("hn-tienquan", "Tiến Quân — Nam miền Bắc"),
    ("hcm-thuyduyen", "Thùy Duyên — Nữ miền Nam"),
)
DEFAULT_VOICES_MAP: dict[str, str] = dict(DEFAULT_VOICES)
