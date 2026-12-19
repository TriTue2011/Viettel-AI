"""Diagnostic sensor platform showing active Viettel AI TTS/STT source."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import thiet_bi_viettel
from .const import (
    DOMAIN,
    OP_ANPR,
    OP_STT,
    OP_TTS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
)

if TYPE_CHECKING:
    from . import ViettelAIRuntimeData


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Viettel AI source status sensors from a config entry."""
    runtime: ViettelAIRuntimeData = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities(
        [
            ViettelAISourceSensor(
                config_entry=config_entry,
                runtime=runtime,
                operation=OP_TTS,
                name="Viettel AI Nguồn TTS",
                unique_id_suffix="nguon_tts",
                icon="mdi:account-voice",
            ),
            ViettelAISourceSensor(
                config_entry=config_entry,
                runtime=runtime,
                operation=OP_STT,
                name="Viettel AI Nguồn STT",
                unique_id_suffix="nguon_stt",
                icon="mdi:microphone",
            ),
            ViettelAISourceSensor(
                config_entry=config_entry,
                runtime=runtime,
                operation=OP_ANPR,
                name="Viettel AI Nguồn Biển số",
                unique_id_suffix="nguon_bien_so",
                icon="mdi:car-info",
            ),
        ]
    )


class ViettelAISourceSensor(SensorEntity):
    """Sensor reporting which source handled the latest TTS/STT/ANPR request."""

    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(
        self,
        *,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
        operation: str,
        name: str,
        unique_id_suffix: str,
        icon: str,
    ) -> None:
        """Initialize the Viettel AI source sensor."""
        self._config_entry = config_entry
        self._runtime = runtime
        self._operation = operation
        self._attr_name = name
        self._attr_unique_id = f"{config_entry.entry_id}_{unique_id_suffix}"
        self._attr_device_info = thiet_bi_viettel(config_entry.entry_id)
        self._attr_icon = icon

    @property
    def native_value(self) -> str | None:
        """Return the source used on the latest successful call."""
        return self._runtime.router.last_source(self._operation)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return routing mode, active key label, resting keys, and sanitized errors."""
        router = self._runtime.router
        errors = router.last_errors(self._operation)
        return {
            "che_do": router.mode,
            "khoa_gan_nhat": router.last_key_label(self._operation),
            "so_khoa_dang_nghi": router.resting_key_count(self._operation),
            "khoa_dang_nghi": router.resting_key_labels(self._operation),
            "loi_theo_khoa": router.last_errors_by_label(self._operation),
            "loi_trai_nghiem": errors.get(SOURCE_TRAI_NGHIEM),
            "loi_model_hub": errors.get(SOURCE_MODEL_HUB),
            "trai_nghiem_dang_nghi": router.is_trial_in_cooldown(self._operation),
            "nguon_kha_dung": router.available_sources,
        }

    async def async_added_to_hass(self) -> None:
        """Subscribe to router state update signals."""
        if self._runtime.signal_update:
            unsub = async_dispatcher_connect(
                self.hass,
                self._runtime.signal_update,
                self._handle_update,
            )
            self.async_on_remove(unsub)

    @callback
    def _handle_update(self) -> None:
        """Refresh entity state when the router reports a change."""
        self.async_write_ha_state()
