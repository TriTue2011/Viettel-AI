"""Constants for the Viettel AI TTS & STT integration."""
from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "viettel_ai"
PLATFORMS: list[Platform] = [
    Platform.TTS,
    Platform.STT,
    Platform.SENSOR,
    Platform.BUTTON,
]

# API endpoints — gói Trải nghiệm
API_BASE_URL = "https://viettelai.vn"
TTS_ENDPOINT = "/tts/speech_synthesis"
TTS_VOICES_ENDPOINT = "/tts/voices"
STT_ENDPOINT = "/asr/recognize"

# API endpoints & models — Model Hub (OpenAI-compatible)
MODEL_HUB_BASE_URL = "https://viettelai.vn/model-as-a-service/v1"
MODEL_HUB_TTS_ENDPOINT = "/audio/speech"
MODEL_HUB_STT_ENDPOINT = "/audio/transcriptions"
MODEL_HUB_OCR_ENDPOINT = "/ocr"
MODEL_HUB_TTS_MODEL = "vai-tts"
MODEL_HUB_STT_MODEL = "vai-stt"

# OCR (đọc chữ từ ảnh / giấy tờ — Model Hub)
OCR_TIMEOUT_SECONDS = 60
OCR_MAX_IMAGE_BYTES = 8 * 1024 * 1024
OCR_MAX_RAW_IMAGE_BYTES = 32 * 1024 * 1024
SERVICE_OCR_IMAGE = "doc_chu_tu_anh"
ATTR_OCR_TYPE = "kieu"
OCR_DOC_TYPE_TO_MODEL: dict[str, str] = {
    "dang_kiem": "car_inspection",
    "dang_ky_xe": "car_registration",
    "cccd": "id_card",
    "ho_chieu": "passport",
    "giay_phep_lai_xe": "driver_license",
    "hoa_don": "invoice",
}
OCR_DEFAULT_DOC_TYPE = "dang_kiem"
OCR_ALLOWED_DOC_MODELS: frozenset[str] = frozenset(OCR_DOC_TYPE_TO_MODEL.values())

# Package expiry warning threshold (days) when API explicitly returns expiry
EXPIRY_WARNING_DAYS = 14

# ANPR (nhận dạng biển số xe — gói Trải nghiệm)
ANPR_ENDPOINT = "/plate/detect_plate"
ANPR_TIMEOUT_SECONDS = 30
ANPR_MAX_IMAGE_BYTES = 20 * 1024 * 1024
SERVICE_DETECT_PLATE = "nhan_dang_bien_so"
EVENT_PLATE_DETECTED = "viettel_ai_bien_so"
ATTR_CAMERA_ENTITY_ID = "camera_entity_id"
ATTR_IMAGE_PATH = "duong_dan_anh"
ATTR_ENTRY_ID = "entry_id"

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
CONF_MODEL_HUB_API_KEY = "model_hub_api_key"
CONF_TRAI_NGHIEM_KEYS = "trai_nghiem_keys"
CONF_MODEL_HUB_KEYS = "model_hub_keys"
CONF_KEY_ID = "id"
CONF_KEY_VALUE = "key"
CONF_KEY_LABEL = "label"
CONF_KEY_ENABLED = "enabled"
CONF_KEY_TYPE = "key_type"
CONF_ADD_ANOTHER = "add_another"
CONF_MOVE_DIRECTION = "direction"
CONF_SOURCE_MODE = "source_mode"
CONF_VOICE = "voice"
CONF_SPEED = "speed"
CONF_FORMAT = "format"
CONF_WITHOUT_FILTER = "without_filter"
CONFIG_ENTRY_VERSION = 2

# Source modes & failover cooldown
SOURCE_TRAI_NGHIEM = "trai_nghiem"
SOURCE_MODEL_HUB = "model_hub"
SOURCE_TRAI_NGHIEM_TRUOC = "trai_nghiem_truoc"
VALID_SOURCE_MODES: tuple[str, ...] = (
    SOURCE_TRAI_NGHIEM,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM_TRUOC,
)
SOURCE_COOLDOWN_SECONDS = 3600.0
RATE_LIMIT_COOLDOWN_SECONDS = 60.0
MAX_TRANSIENT_COOLDOWN_SECONDS = 60.0
DEFAULT_TRANSIENT_COOLDOWN_SECONDS = 0.0

# Operations & dispatcher signal
OP_TTS = "tts"
OP_STT = "stt"
OP_ANPR = "anpr"
OP_OCR = "ocr"
SIGNAL_SOURCE_UPDATE_FMT = f"{DOMAIN}_source_update_{{entry_id}}"

# Audio format mapping for Viettel AI `tts_return_option`
FORMAT_WAV = "wav"
FORMAT_MP3 = "mp3"
FORMAT_TO_RETURN_OPTION: dict[str, int] = {
    FORMAT_WAV: 2,
    FORMAT_MP3: 3,
}

# Language and option defaults / bounds
DEFAULT_LANGUAGE = "vi"
SUPPORTED_LANGUAGES: list[str] = [DEFAULT_LANGUAGE, "vi-VN"]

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
