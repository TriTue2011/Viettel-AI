"""The Viettel AI TTS & STT integration."""
from __future__ import annotations

from dataclasses import dataclass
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
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .api import ModelHubClient, ViettelAIClient, ViettelAIError, sanitize_secrets
from .const import (
    ANPR_MAX_IMAGE_BYTES,
    ATTR_CAMERA_ENTITY_ID,
    ATTR_ENTRY_ID,
    ATTR_IMAGE_PATH,
    DEFAULT_VOICES,
    DOMAIN,
    EVENT_PLATE_DETECTED,
    PLATFORMS,
    SERVICE_DETECT_PLATE,
    SIGNAL_SOURCE_UPDATE_FMT,
)
from .providers import (
    ModelHubSource,
    SourceRouter,
    TraiNghiemSource,
    get_effective_config,
)

_LOGGER = logging.getLogger(__name__)

DETECT_PLATE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CAMERA_ENTITY_ID): str,
        vol.Optional(ATTR_IMAGE_PATH): str,
        vol.Optional(ATTR_ENTRY_ID): str,
    }
)


@dataclass
class ViettelAIRuntimeData:
    """Runtime data stored per Viettel AI config entry."""

    router: SourceRouter
    voices: list[tuple[str, str]]
    trai_nghiem_client: ViettelAIClient | None = None
    model_hub_client: ModelHubClient | None = None
    signal_update: str = ""


def _read_allowed_image_file(path: str) -> bytes:
    """Read a regular image file safely without following a final symlink."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as err:
        raise ValueError(
            f"Không mở được tệp ảnh (không tồn tại hoặc là liên kết không hợp lệ): {err}"
        ) from err
    with os.fdopen(fd, "rb") as image_file:
        st = os.fstat(image_file.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Đường dẫn ảnh không phải là tệp thông thường")
        if st.st_size <= 0:
            raise ValueError("Tệp ảnh rỗng")
        if st.st_size > ANPR_MAX_IMAGE_BYTES:
            raise ValueError(
                f"Kích thước tệp ảnh vượt giới hạn {ANPR_MAX_IMAGE_BYTES} byte"
            )
        data = image_file.read(ANPR_MAX_IMAGE_BYTES + 1)
    if not data:
        raise ValueError("Tệp ảnh rỗng")
    if len(data) > ANPR_MAX_IMAGE_BYTES:
        raise ValueError(
            f"Kích thước tệp ảnh vượt giới hạn {ANPR_MAX_IMAGE_BYTES} byte"
        )
    return data


def _resolve_and_read_image(
    hass: HomeAssistant,
    image_path: str,
) -> tuple[str, bytes]:
    """Validate path against allowlist and read image bytes inside the executor."""
    resolved = os.path.realpath(image_path)
    if not hass.config.is_allowed_path(
        image_path
    ) or not hass.config.is_allowed_path(resolved):
        raise PermissionError(
            "Đường dẫn ảnh không nằm trong thư mục được Home Assistant cho phép"
        )
    return (resolved, _read_allowed_image_file(resolved))


def _find_anpr_runtime(
    hass: HomeAssistant,
    entry_id: str,
) -> tuple[str, ViettelAIRuntimeData]:
    """Find a loaded runtime entry that has a Trải nghiệm client for ANPR."""
    entries: dict[str, ViettelAIRuntimeData] = hass.data.get(DOMAIN, {})
    if entry_id:
        runtime = entries.get(entry_id)
        if runtime is None:
            raise HomeAssistantError(
                f"Không tìm thấy cấu hình Viettel AI với entry_id={entry_id!r}"
            )
        if runtime.trai_nghiem_client is None:
            raise HomeAssistantError(
                "Nhận dạng biển số yêu cầu token gói Trải nghiệm (Viettel AI)"
            )
        return (entry_id, runtime)

    for candidate_id, runtime in entries.items():
        if runtime.trai_nghiem_client is not None:
            return (candidate_id, runtime)

    raise HomeAssistantError(
        "Nhận dạng biển số yêu cầu token gói Trải nghiệm (Viettel AI)"
    )


def _get_entry_secrets(hass: HomeAssistant, entry_id: str) -> tuple[str, ...]:
    """Return non-empty configured secrets for a config entry."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None:
        return ()
    trial_token, model_hub_key, _ = get_effective_config(entry)
    return tuple(s for s in (trial_token, model_hub_key) if s)


def _register_detect_plate_service(hass: HomeAssistant) -> None:
    """Register the ANPR service once for the domain."""
    if hass.services.has_service(DOMAIN, SERVICE_DETECT_PLATE):
        return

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
        trial_client = runtime.trai_nghiem_client
        assert trial_client is not None
        secrets = _get_entry_secrets(hass, runtime_entry_id)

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
            if len(image_bytes) > ANPR_MAX_IMAGE_BYTES:
                raise HomeAssistantError(
                    f"Kích thước ảnh từ camera vượt giới hạn {ANPR_MAX_IMAGE_BYTES} byte"
                )
            content_type = getattr(image, "content_type", None) or "image/jpeg"
            filename = (
                "camera.png" if "png" in content_type.lower() else "camera.jpg"
            )
        else:
            try:
                resolved, image_bytes = await hass.async_add_executor_job(
                    _resolve_and_read_image, hass, image_path
                )
            except PermissionError as err:
                raise HomeAssistantError(str(err)) from err
            except (OSError, ValueError) as err:
                safe_err = sanitize_secrets(str(err), secrets)
                raise HomeAssistantError(
                    f"Không đọc được tệp ảnh: {safe_err}"
                ) from err
            content_type = mimetypes.guess_type(resolved)[0] or "image/jpeg"
            filename = os.path.basename(resolved) or "plate.jpg"

        try:
            result = await trial_client.async_detect_plate(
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


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry when options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Viettel AI from a config entry."""
    trial_token, model_hub_key, source_mode = get_effective_config(entry)
    session = async_get_clientsession(hass)

    trial_client = ViettelAIClient(session, trial_token) if trial_token else None
    trial_source = TraiNghiemSource(trial_client) if trial_client else None
    model_hub_client = (
        ModelHubClient(session, model_hub_key) if model_hub_key else None
    )
    model_hub_source = ModelHubSource(model_hub_client) if model_hub_client else None

    voices = (
        await trial_client.async_get_voices()
        if trial_client is not None
        else list(DEFAULT_VOICES)
    )
    signal = SIGNAL_SOURCE_UPDATE_FMT.format(entry_id=entry.entry_id)
    router = SourceRouter(
        mode=source_mode,
        trai_nghiem=trial_source,
        model_hub=model_hub_source,
        secrets=(trial_token, model_hub_key),
        on_state_change=lambda: async_dispatcher_send(hass, signal),
    )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = ViettelAIRuntimeData(
        router=router,
        voices=voices,
        trai_nghiem_client=trial_client,
        model_hub_client=model_hub_client,
        signal_update=signal,
    )

    _register_detect_plate_service(hass)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        domain_data = hass.data.get(DOMAIN, {})
        domain_data.pop(entry.entry_id, None)
        if not domain_data:
            hass.services.async_remove(DOMAIN, SERVICE_DETECT_PLATE)
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Viettel AI config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        domain_data = hass.data.get(DOMAIN, {})
        domain_data.pop(entry.entry_id, None)
        if not domain_data:
            hass.services.async_remove(DOMAIN, SERVICE_DETECT_PLATE)
    return unload_ok
