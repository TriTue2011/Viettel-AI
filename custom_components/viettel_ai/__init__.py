"""The Viettel AI TTS, STT, ANPR & OCR integration."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import io
import logging
import mimetypes
import os
import stat
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .api import ModelHubClient, ViettelAIClient, ViettelAIError, sanitize_secrets
from .const import (
    ANPR_MAX_IMAGE_BYTES,
    ATTR_CAMERA_ENTITY_ID,
    ATTR_ENTRY_ID,
    ATTR_IMAGE_PATH,
    ATTR_OCR_TYPE,
    CONF_MODEL_HUB_API_KEY,
    CONF_MODEL_HUB_KEYS,
    CONF_SOURCE_MODE,
    CONF_TOKEN,
    CONF_TRAI_NGHIEM_KEYS,
    CONFIG_ENTRY_VERSION,
    DEFAULT_VOICES,
    DOMAIN,
    EVENT_PLATE_DETECTED,
    OCR_ALLOWED_DOC_MODELS,
    OCR_DEFAULT_DOC_TYPE,
    OCR_DOC_TYPE_TO_MODEL,
    OCR_MAX_IMAGE_BYTES,
    OCR_MAX_RAW_IMAGE_BYTES,
    OP_TTS,
    PLATFORMS,
    SERVICE_DETECT_PLATE,
    SERVICE_OCR_IMAGE,
    SIGNAL_SOURCE_UPDATE_FMT,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
)
from .providers import (
    KeyedSource,
    ModelHubSource,
    SourceRouter,
    TraiNghiemSource,
    assign_effective_labels,
    get_all_entry_secrets,
    get_effective_keys_and_mode,
)
from .repairs import async_clear_entry_issues, async_sync_group_issues

_LOGGER = logging.getLogger(__name__)

DETECT_PLATE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CAMERA_ENTITY_ID): str,
        vol.Optional(ATTR_IMAGE_PATH): str,
        vol.Optional(ATTR_ENTRY_ID): str,
    }
)

OCR_IMAGE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CAMERA_ENTITY_ID): str,
        vol.Optional(ATTR_IMAGE_PATH): str,
        vol.Optional(ATTR_OCR_TYPE, default=OCR_DEFAULT_DOC_TYPE): str,
        vol.Optional(ATTR_ENTRY_ID): str,
    }
)

_OCR_RESIZE_MAX_DIMS: tuple[int, ...] = (2560, 2048, 1600, 1280, 1024)
_OCR_JPEG_QUALITIES: tuple[int, ...] = (85, 75, 65, 55)


@dataclass
class ViettelAIRuntimeData:
    """Runtime data stored on each Viettel AI config entry."""

    router: SourceRouter
    voices: list[tuple[str, str]]
    trai_nghiem_client: ViettelAIClient | None = None
    model_hub_client: ModelHubClient | None = None
    signal_update: str = ""
    active: bool = True
    background_tasks: set[asyncio.Task[Any]] = field(default_factory=set)

    def track_task(self, task: asyncio.Task[Any]) -> None:
        """Track a background task so it is cancelled when the entry unloads."""
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)

    def deactivate(self) -> None:
        """Mark runtime inactive and cancel any tracked background tasks."""
        self.active = False
        for task in list(self.background_tasks):
            if not task.done():
                task.cancel()


def _verify_open_fd_allowed(
    hass: HomeAssistant,
    fd: int,
    fallback_path: str,
    file_stat: os.stat_result,
) -> str:
    """Verify the already-opened fd resolves inside HA allowlist and matches inode."""
    proc_fd = f"/proc/self/fd/{fd}"
    fd_real: str | None = None
    try:
        candidate = os.path.realpath(proc_fd)
        if candidate and candidate != proc_fd and os.path.isabs(candidate):
            fd_real = candidate
    except OSError:
        fd_real = None

    verified_path = fd_real if fd_real is not None else os.path.realpath(fallback_path)
    if not hass.config.is_allowed_path(verified_path):
        raise PermissionError(
            "Đường dẫn ảnh không nằm trong thư mục được Home Assistant cho phép"
        )
    try:
        path_stat = os.lstat(verified_path)
    except OSError as err:
        raise PermissionError(
            "Không xác minh được tệp ảnh đã mở nằm trong thư mục được phép"
        ) from err
    if (path_stat.st_dev, path_stat.st_ino) != (file_stat.st_dev, file_stat.st_ino):
        raise PermissionError(
            "Tệp ảnh đã thay đổi trong lúc mở và không còn khớp đường dẫn được phép"
        )
    return verified_path


def _resolve_and_read_image(
    hass: HomeAssistant,
    image_path: str,
    max_bytes: int = ANPR_MAX_IMAGE_BYTES,
) -> tuple[str, bytes]:
    """Validate path against allowlist and read image bytes inside the executor."""
    resolved = os.path.realpath(image_path)
    if not hass.config.is_allowed_path(
        image_path
    ) or not hass.config.is_allowed_path(resolved):
        raise PermissionError(
            "Đường dẫn ảnh không nằm trong thư mục được Home Assistant cho phép"
        )
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(resolved, flags)
    except OSError as err:
        raise ValueError(
            f"Không mở được tệp ảnh (không tồn tại hoặc là liên kết không hợp lệ): {err}"
        ) from err
    with os.fdopen(fd, "rb") as image_file:
        st = os.fstat(image_file.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Đường dẫn ảnh không phải là tệp thông thường")
        verified_path = _verify_open_fd_allowed(
            hass, image_file.fileno(), resolved, st
        )
        if st.st_size <= 0:
            raise ValueError("Tệp ảnh rỗng")
        if st.st_size > max_bytes:
            raise ValueError(
                f"Kích thước tệp ảnh vượt giới hạn {max_bytes} byte"
            )
        data = image_file.read(max_bytes + 1)
    if not data:
        raise ValueError("Tệp ảnh rỗng")
    if len(data) > max_bytes:
        raise ValueError(
            f"Kích thước tệp ảnh vượt giới hạn {max_bytes} byte"
        )
    return (verified_path, data)


def prepare_ocr_image(
    image_bytes: bytes,
    content_type: str,
    max_bytes: int = OCR_MAX_IMAGE_BYTES,
) -> tuple[bytes, str]:
    """Ensure OCR image is within max_bytes, resizing with optional Pillow if needed."""
    mime = (
        content_type.strip()
        if isinstance(content_type, str) and content_type.strip()
        else "image/jpeg"
    )
    if len(image_bytes) <= max_bytes:
        return (image_bytes, mime)

    if len(image_bytes) > OCR_MAX_RAW_IMAGE_BYTES:
        raise ValueError(
            f"Kích thước ảnh OCR vượt trần xử lý {OCR_MAX_RAW_IMAGE_BYTES} byte"
        )

    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ValueError(
            f"Kích thước ảnh vượt giới hạn {max_bytes} byte và môi trường không có "
            "thư viện Pillow để thu nhỏ ảnh"
        ) from err

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            transposed = ImageOps.exif_transpose(img)
            rgb = transposed.convert("RGB")
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            seen_sizes: set[tuple[int, int]] = set()
            for max_dim in _OCR_RESIZE_MAX_DIMS:
                candidate = rgb.copy()
                if max(candidate.size) > max_dim:
                    candidate.thumbnail((max_dim, max_dim), resampling)
                if candidate.size in seen_sizes:
                    continue
                seen_sizes.add(candidate.size)
                for quality in _OCR_JPEG_QUALITIES:
                    buf = io.BytesIO()
                    candidate.save(buf, format="JPEG", quality=quality, optimize=True)
                    encoded = buf.getvalue()
                    if len(encoded) <= max_bytes:
                        return (encoded, "image/jpeg")
    except Exception as err:
        raise ValueError(
            f"Không thể thu nhỏ ảnh OCR xuống dưới {max_bytes} byte: {err}"
        ) from err

    raise ValueError(
        f"Không thể thu nhỏ ảnh OCR xuống dưới giới hạn {max_bytes} byte"
    )


def _resolve_ocr_target(raw_kieu: Any) -> str:
    """Resolve OCR kieu into a supported document OCR model name for /ocr."""
    kieu = raw_kieu.strip() if isinstance(raw_kieu, str) else ""
    lowered = kieu.lower()
    if lowered in OCR_DOC_TYPE_TO_MODEL:
        return OCR_DOC_TYPE_TO_MODEL[lowered]
    if lowered in OCR_ALLOWED_DOC_MODELS:
        return lowered
    supported = ", ".join(OCR_DOC_TYPE_TO_MODEL.keys())
    raise HomeAssistantError(
        f"Kiểu OCR không được hỗ trợ: {raw_kieu!r}. Các giá trị hợp lệ: {supported}"
    )


def _loaded_runtimes(hass: HomeAssistant) -> dict[str, ViettelAIRuntimeData]:
    """Return mapping entry_id -> ViettelAIRuntimeData for currently loaded entries."""
    result: dict[str, ViettelAIRuntimeData] = {}
    for entry in hass.config_entries.async_entries(DOMAIN):
        runtime = getattr(entry, "runtime_data", None)
        if isinstance(runtime, ViettelAIRuntimeData):
            result[entry.entry_id] = runtime
    return result


def _find_anpr_runtime(
    hass: HomeAssistant,
    entry_id: str,
) -> tuple[str, ViettelAIRuntimeData]:
    """Find a loaded runtime entry that has enabled Trải nghiệm keys for ANPR."""
    entries = _loaded_runtimes(hass)
    if entry_id:
        runtime = entries.get(entry_id)
        if runtime is None:
            raise HomeAssistantError(
                f"Không tìm thấy cấu hình Viettel AI với entry_id={entry_id!r}"
            )
        if not runtime.router.has_anpr_keys:
            raise HomeAssistantError(
                "Nhận dạng biển số yêu cầu token gói Trải nghiệm (Viettel AI)"
            )
        return (entry_id, runtime)

    for candidate_id, runtime in entries.items():
        if runtime.router.has_anpr_keys:
            return (candidate_id, runtime)

    raise HomeAssistantError(
        "Nhận dạng biển số yêu cầu token gói Trải nghiệm (Viettel AI)"
    )


def _find_ocr_runtime(
    hass: HomeAssistant,
    entry_id: str,
) -> tuple[str, ViettelAIRuntimeData]:
    """Find a loaded runtime entry that has enabled Model Hub keys for OCR."""
    entries = _loaded_runtimes(hass)
    if entry_id:
        runtime = entries.get(entry_id)
        if runtime is None:
            raise HomeAssistantError(
                f"Không tìm thấy cấu hình Viettel AI với entry_id={entry_id!r}"
            )
        if not runtime.router.has_ocr_keys:
            raise HomeAssistantError(
                "Đọc chữ từ ảnh (OCR) yêu cầu API key Model Hub (Viettel AI)"
            )
        return (entry_id, runtime)

    for candidate_id, runtime in entries.items():
        if runtime.router.has_ocr_keys:
            return (candidate_id, runtime)

    raise HomeAssistantError(
        "Đọc chữ từ ảnh (OCR) yêu cầu API key Model Hub (Viettel AI)"
    )


def _get_entry_secrets(hass: HomeAssistant, entry_id: str) -> tuple[str, ...]:
    """Return all configured secrets for a config entry for redaction."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None:
        return ()
    return get_all_entry_secrets(entry)


async def _async_load_service_image(
    hass: HomeAssistant,
    camera_entity_id: str,
    image_path: str,
    secrets: tuple[str, ...],
    *,
    max_file_bytes: int,
    max_camera_bytes: int | None,
    default_filename: str,
) -> tuple[bytes, str, str]:
    """Load image bytes from camera entity or allowlisted file path."""
    if camera_entity_id:
        if not camera_entity_id.startswith("camera."):
            raise HomeAssistantError(
                f"Entity camera không hợp lệ: {camera_entity_id!r}"
            )
        # Import lazily inside the handler to avoid the websocket_api
        # circular import in Home Assistant 2023.7.3.
        from homeassistant.components import camera as ha_camera

        try:
            image = await ha_camera.async_get_image(hass, camera_entity_id)
        except Exception as err:
            safe_err = sanitize_secrets(str(err), secrets)
            _LOGGER.error(
                "Không lấy được ảnh từ camera %s: %s",
                camera_entity_id,
                safe_err,
            )
            raise HomeAssistantError(
                f"Không lấy được ảnh từ camera {camera_entity_id}: {safe_err}"
            ) from err

        image_bytes = getattr(image, "content", b"")
        if not image_bytes:
            raise HomeAssistantError(
                f"Ảnh từ camera {camera_entity_id} bị rỗng"
            )
        if max_camera_bytes is not None and len(image_bytes) > max_camera_bytes:
            raise HomeAssistantError(
                f"Kích thước ảnh từ camera vượt giới hạn {max_camera_bytes} byte"
            )
        content_type = getattr(image, "content_type", None) or "image/jpeg"
        filename = "camera.png" if "png" in content_type.lower() else "camera.jpg"
        return (image_bytes, filename, content_type)

    try:
        resolved, image_bytes = await hass.async_add_executor_job(
            _resolve_and_read_image, hass, image_path, max_file_bytes
        )
    except PermissionError as err:
        raise HomeAssistantError(str(err)) from err
    except (OSError, ValueError) as err:
        safe_err = sanitize_secrets(str(err), secrets)
        raise HomeAssistantError(f"Không đọc được tệp ảnh: {safe_err}") from err
    content_type = mimetypes.guess_type(resolved)[0] or "image/jpeg"
    filename = os.path.basename(resolved) or default_filename
    return (image_bytes, filename, content_type)


def _register_services(hass: HomeAssistant) -> None:
    """Register ANPR and OCR services once for the domain."""
    if not hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE):

        async def _async_handle_detect_plate(call: ServiceCall) -> ServiceResponse:
            raw_camera = call.data.get(ATTR_CAMERA_ENTITY_ID)
            raw_path = call.data.get(ATTR_IMAGE_PATH)
            raw_entry_id = call.data.get(ATTR_ENTRY_ID)

            camera_entity_id = raw_camera.strip() if isinstance(raw_camera, str) else ""
            image_path = raw_path.strip() if isinstance(raw_path, str) else ""
            entry_id = raw_entry_id.strip() if isinstance(raw_entry_id, str) else ""

            if bool(camera_entity_id) == bool(image_path):
                raise HomeAssistantError(
                    "Vui lòng chỉ định chính xác một trong hai tham số: "
                    "camera_entity_id hoặc duong_dan_anh"
                )

            runtime_entry_id, runtime = _find_anpr_runtime(hass, entry_id)
            secrets = _get_entry_secrets(hass, runtime_entry_id)

            image_bytes, filename, content_type = await _async_load_service_image(
                hass,
                camera_entity_id,
                image_path,
                secrets,
                max_file_bytes=ANPR_MAX_IMAGE_BYTES,
                max_camera_bytes=ANPR_MAX_IMAGE_BYTES,
                default_filename="plate.jpg",
            )

            try:
                result = await runtime.router.detect_plate(
                    image_bytes,
                    filename=filename,
                    content_type=content_type,
                )
            except ViettelAIError as err:
                safe_err = sanitize_secrets(str(err), secrets)
                _LOGGER.error("Lỗi Viettel AI ANPR: %s", safe_err)
                raise HomeAssistantError(safe_err) from err

            response: ServiceResponse = {
                "bien_so": result.bien_so,
                "do_tin_cay": result.do_tin_cay,
                "mo_ta": result.mo_ta,
            }
            event_data: dict[str, Any] = {
                "bien_so": result.bien_so,
                "do_tin_cay": result.do_tin_cay,
                "mo_ta": result.mo_ta,
                "camera_entity_id": camera_entity_id or None,
            }
            if image_path:
                event_data[ATTR_IMAGE_PATH] = image_path
            hass.bus.async_fire(EVENT_PLATE_DETECTED, event_data)
            return response

        hass.services.async_register(
            DOMAIN,
            SERVICE_DETECT_PLATE,
            _async_handle_detect_plate,
            schema=DETECT_PLATE_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_OCR_IMAGE):

        async def _async_handle_ocr_image(call: ServiceCall) -> ServiceResponse:
            raw_camera = call.data.get(ATTR_CAMERA_ENTITY_ID)
            raw_path = call.data.get(ATTR_IMAGE_PATH)
            raw_entry_id = call.data.get(ATTR_ENTRY_ID)
            raw_kieu = call.data.get(ATTR_OCR_TYPE, OCR_DEFAULT_DOC_TYPE)

            camera_entity_id = raw_camera.strip() if isinstance(raw_camera, str) else ""
            image_path = raw_path.strip() if isinstance(raw_path, str) else ""
            entry_id = raw_entry_id.strip() if isinstance(raw_entry_id, str) else ""

            if bool(camera_entity_id) == bool(image_path):
                raise HomeAssistantError(
                    "Vui lòng chỉ định chính xác một trong hai tham số: "
                    "camera_entity_id hoặc duong_dan_anh"
                )

            doc_model = _resolve_ocr_target(raw_kieu)
            runtime_entry_id, runtime = _find_ocr_runtime(hass, entry_id)
            secrets = _get_entry_secrets(hass, runtime_entry_id)

            image_bytes, _filename, content_type = await _async_load_service_image(
                hass,
                camera_entity_id,
                image_path,
                secrets,
                max_file_bytes=OCR_MAX_RAW_IMAGE_BYTES,
                max_camera_bytes=OCR_MAX_RAW_IMAGE_BYTES,
                default_filename="ocr.jpg",
            )

            try:
                image_bytes, content_type = await hass.async_add_executor_job(
                    prepare_ocr_image,
                    image_bytes,
                    content_type,
                    OCR_MAX_IMAGE_BYTES,
                )
            except ValueError as err:
                safe_err = sanitize_secrets(str(err), secrets)
                raise HomeAssistantError(safe_err) from err

            try:
                result = await runtime.router.ocr_image(
                    image_bytes,
                    content_type=content_type,
                    doc_model=doc_model,
                    executor_job=hass.async_add_executor_job,
                )
            except ViettelAIError as err:
                safe_err = sanitize_secrets(str(err), secrets)
                _LOGGER.error("Lỗi Viettel AI OCR: %s", safe_err)
                raise HomeAssistantError(safe_err) from err

            return {"trang": list(result.trang)}

        hass.services.async_register(
            DOMAIN,
            SERVICE_OCR_IMAGE,
            _async_handle_ocr_image,
            schema=OCR_IMAGE_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )


def _remove_services_if_unused(hass: HomeAssistant) -> None:
    """Remove domain services when no Viettel AI config entry remains loaded."""
    if _loaded_runtimes(hass):
        return
    hass.services.async_remove(DOMAIN, SERVICE_DETECT_PLATE)
    hass.services.async_remove(DOMAIN, SERVICE_OCR_IMAGE)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate a Viettel AI config entry to the latest schema version."""
    old_version = config_entry.version
    if old_version > CONFIG_ENTRY_VERSION:
        _LOGGER.error(
            "Không hỗ trợ hạ cấp cấu hình Viettel AI từ phiên bản %s về %s",
            old_version,
            CONFIG_ENTRY_VERSION,
        )
        return False

    if old_version == CONFIG_ENTRY_VERSION:
        return True

    trial_keys, mh_keys, mode = get_effective_keys_and_mode(config_entry)

    new_data = dict(config_entry.data or {})
    new_data.pop(CONF_TOKEN, None)
    new_data.pop(CONF_MODEL_HUB_API_KEY, None)
    new_data.pop(CONF_SOURCE_MODE, None)
    new_data[CONF_TRAI_NGHIEM_KEYS] = [k.to_dict() for k in trial_keys]
    new_data[CONF_MODEL_HUB_KEYS] = [k.to_dict() for k in mh_keys]

    new_options = dict(config_entry.options or {})
    new_options.pop(CONF_TOKEN, None)
    new_options.pop(CONF_MODEL_HUB_API_KEY, None)
    new_options[CONF_SOURCE_MODE] = mode

    try:
        hass.config_entries.async_update_entry(
            config_entry,
            data=new_data,
            options=new_options,
            version=CONFIG_ENTRY_VERSION,
        )
    except TypeError:
        config_entry.version = CONFIG_ENTRY_VERSION
        hass.config_entries.async_update_entry(
            config_entry,
            data=new_data,
            options=new_options,
        )

    _LOGGER.info(
        "Đã di trú cấu hình Viettel AI từ phiên bản %s lên %s "
        "(Trải nghiệm: %d khoá, Model Hub: %d khoá)",
        old_version,
        CONFIG_ENTRY_VERSION,
        len(trial_keys),
        len(mh_keys),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Viettel AI from a config entry."""
    trial_keys, mh_keys, source_mode = get_effective_keys_and_mode(entry)
    secrets = get_all_entry_secrets(entry)
    labels = assign_effective_labels([*trial_keys, *mh_keys])
    session = async_get_clientsession(hass)

    trial_sources: list[KeyedSource] = []
    trial_client: ViettelAIClient | None = None
    for key_cfg in trial_keys:
        client = ViettelAIClient(session, key_cfg.key)
        trial_sources.append(
            KeyedSource(
                key_id=key_cfg.key_id,
                group=SOURCE_TRAI_NGHIEM,
                label=labels[key_cfg.key_id],
                source=TraiNghiemSource(client),
                enabled=key_cfg.enabled,
            )
        )
        if key_cfg.enabled and trial_client is None:
            trial_client = client

    mh_sources: list[KeyedSource] = []
    model_hub_client: ModelHubClient | None = None
    for key_cfg in mh_keys:
        client = ModelHubClient(session, key_cfg.key)
        set_exec = getattr(client, "set_executor_job", None)
        if callable(set_exec):
            set_exec(hass.async_add_executor_job)
        mh_sources.append(
            KeyedSource(
                key_id=key_cfg.key_id,
                group=SOURCE_MODEL_HUB,
                label=labels[key_cfg.key_id],
                source=ModelHubSource(client),
                enabled=key_cfg.enabled,
            )
        )
        if key_cfg.enabled and model_hub_client is None:
            model_hub_client = client

    signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
    setup_complete = {"value": False}
    runtime_ref: list[ViettelAIRuntimeData] = []

    def _is_entry_active() -> bool:
        if runtime_ref and not runtime_ref[0].active:
            return False
        if not setup_complete["value"]:
            return True
        if not runtime_ref:
            return False
        current = runtime_ref[0]
        if getattr(entry, "runtime_data", None) is not current:
            return False
        return hass.config_entries.async_get_entry(entry.entry_id) is entry

    def _on_state_change() -> None:
        if not _is_entry_active():
            return
        async_dispatcher_send(hass, signal)
        async_sync_group_issues(hass, entry, router)

    def _on_auth_failure() -> None:
        if not setup_complete["value"] or not _is_entry_active():
            return
        start_reauth = getattr(entry, "async_start_reauth", None)
        if callable(start_reauth):
            start_reauth(hass)

    router = SourceRouter(
        mode=source_mode,
        trai_nghiem_sources=trial_sources,
        model_hub_sources=mh_sources,
        secrets=secrets,
        on_state_change=_on_state_change,
        on_auth_failure=_on_auth_failure,
    )

    validation_status = await router.async_validate_for_setup()
    async_sync_group_issues(hass, entry, router)
    if validation_status == "no_keys":
        raise ConfigEntryAuthFailed(
            "Chưa có khoá Viettel AI nào đang bật. Vui lòng cấu hình lại."
        )
    if validation_status == "auth_failed":
        raise ConfigEntryAuthFailed(
            router.latest_error_summary()
            or "Mọi khoá Viettel AI đều lỗi xác thực (401/403). Vui lòng nhập lại."
        )
    if validation_status == "cannot_connect":
        raise ConfigEntryNotReady(
            router.latest_error_summary()
            or "Không thể kết nối đến máy chủ Viettel AI."
        )

    trial_client_for_voices: ViettelAIClient | None = None
    for item in trial_sources:
        if (
            item.enabled
            and not router.is_key_in_cooldown(item.key_id, OP_TTS)
            and isinstance(item.source, TraiNghiemSource)
        ):
            trial_client_for_voices = item.source._client
            break
    if trial_client_for_voices is None:
        trial_client_for_voices = trial_client

    voices = (
        await trial_client_for_voices.async_get_voices()
        if trial_client_for_voices is not None
        else list(DEFAULT_VOICES)
    )

    runtime = ViettelAIRuntimeData(
        router=router,
        voices=voices,
        trai_nghiem_client=trial_client_for_voices,
        model_hub_client=model_hub_client,
        signal_update=signal,
    )
    runtime_ref.append(runtime)
    entry.runtime_data = runtime

    _register_services(hass)

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        runtime.deactivate()
        entry.runtime_data = None
        async_clear_entry_issues(hass, entry.entry_id)
        _remove_services_if_unused(hass)
        raise

    setup_complete["value"] = True
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Viettel AI config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        runtime = getattr(entry, "runtime_data", None)
        if isinstance(runtime, ViettelAIRuntimeData):
            runtime.deactivate()
        entry.runtime_data = None
        async_clear_entry_issues(hass, entry.entry_id)
        _remove_services_if_unused(hass)
    return unload_ok
