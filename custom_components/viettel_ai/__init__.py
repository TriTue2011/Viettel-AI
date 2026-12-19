"""The Viettel AI TTS & STT integration."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ViettelAIClient
from .const import CONF_TOKEN, DOMAIN, PLATFORMS


@dataclass
class ViettelAIRuntimeData:
    """Runtime data stored per Viettel AI config entry."""

    client: ViettelAIClient
    voices: list[tuple[str, str]]


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry when options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Viettel AI from a config entry."""
    session = async_get_clientsession(hass)
    client = ViettelAIClient(session, entry.data[CONF_TOKEN])
    voices = await client.async_get_voices()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = ViettelAIRuntimeData(
        client=client,
        voices=voices,
    )

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Viettel AI config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok
