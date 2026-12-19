"""Thiết bị dùng chung cho các thực thể Viettel AI."""
from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType

try:  # HA ≥ 2023.9
    from homeassistant.helpers.device_registry import DeviceInfo
except ImportError:  # HA cũ (bộ test cục bộ dùng 2023.7)
    from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN


def thiet_bi_viettel(entry_id: str) -> DeviceInfo:
    """Một thiết bị dịch vụ «Viettel AI» gom TTS, STT và các cảm biến (không để «Không có nhóm»)."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name="Viettel AI",
        manufacturer="Viettel",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://viettelai.vn/dashboard/service",
    )
