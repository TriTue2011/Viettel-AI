"""Diagnostic sensor platform showing active Viettel AI sources and health."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import (
    OP_ANPR,
    OP_OCR,
    OP_STT,
    OP_TTS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
)
from .entity import ViettelAIEntity

if TYPE_CHECKING:
    from . import ViettelAIRuntimeData

_MAX_STATE_LENGTH = 255


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Viettel AI diagnostic sensors from a config entry."""
    runtime: ViettelAIRuntimeData = config_entry.runtime_data
    async_add_entities(
        [
            ViettelAISourceSensor(
                config_entry=config_entry,
                runtime=runtime,
                operation=OP_TTS,
                unique_id_suffix="nguon_tts",
                translation_key="nguon_tts",
                icon="mdi:account-voice",
            ),
            ViettelAISourceSensor(
                config_entry=config_entry,
                runtime=runtime,
                operation=OP_STT,
                unique_id_suffix="nguon_stt",
                translation_key="nguon_stt",
                icon="mdi:microphone",
            ),
            ViettelAISourceSensor(
                config_entry=config_entry,
                runtime=runtime,
                operation=OP_ANPR,
                unique_id_suffix="nguon_bien_so",
                translation_key="nguon_bien_so",
                icon="mdi:car-info",
            ),
            ViettelAISourceSensor(
                config_entry=config_entry,
                runtime=runtime,
                operation=OP_OCR,
                unique_id_suffix="nguon_ocr",
                translation_key="nguon_ocr",
                icon="mdi:text-recognition",
            ),
            ViettelAIRestingKeysSensor(
                config_entry=config_entry,
                runtime=runtime,
            ),
            ViettelAILastErrorSensor(
                config_entry=config_entry,
                runtime=runtime,
            ),
        ]
    )


class _ViettelAIDiagnosticSensor(SensorEntity, ViettelAIEntity):
    """Base diagnostic sensor subscribed to router state updates."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        *,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
        unique_id_suffix: str,
        translation_key: str,
        icon: str,
    ) -> None:
        """Initialize shared diagnostic sensor attributes."""
        ViettelAIEntity.__init__(self, config_entry.entry_id)
        self._config_entry = config_entry
        self._runtime = runtime
        self._attr_unique_id = f"{config_entry.entry_id}_{unique_id_suffix}"
        self._attr_translation_key = translation_key
        self._attr_icon = icon
        self._unsub_cooldown_timer: CALLBACK_TYPE | None = None

    def _next_cooldown_delay(self) -> float | None:
        """Return seconds until the next cooldown expiry affecting this sensor."""
        return None

    @callback
    def _cancel_cooldown_timer(self) -> None:
        """Cancel any pending cooldown expiry refresh callback."""
        if self._unsub_cooldown_timer is not None:
            unsub = self._unsub_cooldown_timer
            self._unsub_cooldown_timer = None
            unsub()

    @callback
    def _schedule_cooldown_refresh(self, *, min_delay: float = 0.0) -> None:
        """Schedule a state refresh for the earliest active cooldown expiry."""
        self._cancel_cooldown_timer()
        delay = self._next_cooldown_delay()
        if delay is None:
            return
        hass = getattr(self, "hass", None)
        if hass is None or getattr(hass, "loop", None) is None:
            return
        self._unsub_cooldown_timer = async_call_later(
            hass,
            max(delay, min_delay),
            self._handle_cooldown_expired,
        )

    @callback
    def _handle_cooldown_expired(self, _now: Any) -> None:
        """Refresh entity state once a key cooldown expires."""
        self._unsub_cooldown_timer = None
        self.async_write_ha_state()
        self._schedule_cooldown_refresh(min_delay=0.01)

    async def async_added_to_hass(self) -> None:
        """Subscribe to router state update signals."""
        if self._runtime.signal_update:
            unsub = async_dispatcher_connect(
                self.hass,
                self._runtime.signal_update,
                self._handle_update,
            )
            self.async_on_remove(unsub)
        self.async_on_remove(self._cancel_cooldown_timer)
        self._schedule_cooldown_refresh()

    @callback
    def _handle_update(self) -> None:
        """Refresh entity state when the router reports a change."""
        self._schedule_cooldown_refresh()
        self.async_write_ha_state()


class ViettelAISourceSensor(_ViettelAIDiagnosticSensor):
    """Sensor reporting which source handled the latest TTS/STT/ANPR/OCR request."""

    def __init__(
        self,
        *,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
        operation: str,
        unique_id_suffix: str,
        translation_key: str,
        icon: str,
    ) -> None:
        """Initialize the Viettel AI source sensor."""
        super().__init__(
            config_entry=config_entry,
            runtime=runtime,
            unique_id_suffix=unique_id_suffix,
            translation_key=translation_key,
            icon=icon,
        )
        self._operation = operation

    def _next_cooldown_delay(self) -> float | None:
        """Return seconds until the next cooldown expiry for this operation."""
        return self._runtime.router.next_cooldown_expiry_delay(self._operation)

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


class ViettelAIRestingKeysSensor(_ViettelAIDiagnosticSensor):
    """Sensor reporting the number of enabled keys currently in cooldown."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        *,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
    ) -> None:
        """Initialize the resting keys count sensor."""
        super().__init__(
            config_entry=config_entry,
            runtime=runtime,
            unique_id_suffix="so_khoa_dang_nghi",
            translation_key="so_khoa_dang_nghi",
            icon="mdi:timer-sand",
        )

    def _next_cooldown_delay(self) -> float | None:
        """Return seconds until the next cooldown expiry across all enabled keys."""
        return self._runtime.router.next_cooldown_expiry_delay()

    @property
    def native_value(self) -> int:
        """Return the number of unique enabled keys currently resting."""
        return self._runtime.router.total_resting_key_count()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return resting key labels, per-operation counts, and total enabled keys."""
        router = self._runtime.router
        return {
            "khoa_dang_nghi": router.all_resting_key_labels(),
            "theo_tac_vu": router.resting_counts_by_operation(),
            "tong_khoa_bat": router.enabled_key_count(),
        }


class ViettelAILastErrorSensor(_ViettelAIDiagnosticSensor):
    """Sensor reporting the latest sanitized error summary across all keys."""

    def __init__(
        self,
        *,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
    ) -> None:
        """Initialize the latest error sensor."""
        super().__init__(
            config_entry=config_entry,
            runtime=runtime,
            unique_id_suffix="loi_gan_nhat",
            translation_key="loi_gan_nhat",
            icon="mdi:alert-circle-outline",
        )

    @property
    def native_value(self) -> str | None:
        """Return the latest sanitized error summary truncated to 255 characters."""
        text = self._runtime.router.latest_error_summary()
        if not text:
            return None
        if len(text) > _MAX_STATE_LENGTH:
            return f"{text[: _MAX_STATE_LENGTH - 1]}…"
        return text

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return latest errors by key label and last manual key check results."""
        router = self._runtime.router
        return {
            "loi_theo_khoa": router.all_last_errors_by_label(),
            "ket_qua_kiem_tra": router.last_check_results,
        }
