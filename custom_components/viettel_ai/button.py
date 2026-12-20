"""Diagnostic button platform to verify all enabled Viettel AI keys."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import ViettelAIEntity

if TYPE_CHECKING:
    from . import ViettelAIRuntimeData


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Viettel AI diagnostic button from a config entry."""
    runtime: ViettelAIRuntimeData = config_entry.runtime_data
    async_add_entities([ViettelAICheckKeysButton(config_entry, runtime)])


class ViettelAICheckKeysButton(ButtonEntity, ViettelAIEntity):
    """Button that validates all enabled Viettel AI API keys on demand."""

    _attr_has_entity_name = True
    _attr_translation_key = "kiem_tra_khoa"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:shield-check"

    def __init__(
        self,
        config_entry: ConfigEntry,
        runtime: ViettelAIRuntimeData,
    ) -> None:
        """Initialize the check-all-keys button."""
        ViettelAIEntity.__init__(self, config_entry.entry_id)
        self._config_entry = config_entry
        self._runtime = runtime
        self._attr_unique_id = f"{config_entry.entry_id}_kiem_tra_khoa"

    async def async_press(self) -> None:
        """Validate every enabled key across all provider groups."""
        if not self._runtime.active:
            return
        task = asyncio.create_task(self._runtime.router.async_check_all_keys())
        self._runtime.track_task(task)
        try:
            await task
        except asyncio.CancelledError:
            if not self._runtime.active:
                return
            raise
