"""Repairs issue helpers for the Viettel AI integration."""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import (
    DOMAIN,
    EXPIRY_WARNING_DAYS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
)

if TYPE_CHECKING:
    from .providers import SourceRouter

_LOGGER = logging.getLogger(__name__)

_GROUPS: tuple[str, ...] = (SOURCE_TRAI_NGHIEM, SOURCE_MODEL_HUB)
_GROUP_LABELS: dict[str, str] = {
    SOURCE_TRAI_NGHIEM: "Gói Trải nghiệm",
    SOURCE_MODEL_HUB: "Model Hub",
}
_LEARN_MORE_URL = "https://viettelai.vn/dashboard/service"


def issue_id_all_keys_failed(entry_id: str, group: str) -> str:
    """Return stable issue_id when all enabled keys in a group fail."""
    return f"all_keys_failed_{entry_id}_{group}"


def issue_id_package_expiring(entry_id: str, group: str) -> str:
    """Return stable issue_id when a package expiry returned by API is near."""
    return f"package_expiring_{entry_id}_{group}"


def _safe_create_issue(
    hass: HomeAssistant,
    issue_id: str,
    *,
    severity: ir.IssueSeverity,
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    """Create a repair issue safely even if issue registry is not initialized."""
    try:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            learn_more_url=_LEARN_MORE_URL,
            severity=severity,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
        )
    except KeyError:
        _LOGGER.debug(
            "Issue registry chưa sẵn sàng; bỏ qua tạo issue %s", issue_id
        )


def _safe_delete_issue(hass: HomeAssistant, issue_id: str) -> None:
    """Delete a repair issue safely even if issue registry is not initialized."""
    try:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    except KeyError:
        _LOGGER.debug(
            "Issue registry chưa sẵn sàng; bỏ qua xoá issue %s", issue_id
        )


def async_sync_group_issues(
    hass: HomeAssistant,
    entry: ConfigEntry,
    router: SourceRouter,
    *,
    now: datetime | None = None,
) -> None:
    """Synchronize Repairs issues from live router state without guessing expiry."""
    entry_id = entry.entry_id
    current_time = now if now is not None else datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)

    for group in _GROUPS:
        group_name = _GROUP_LABELS.get(group, group)
        failed_id = issue_id_all_keys_failed(entry_id, group)
        if router.group_all_enabled_failed(group):
            _safe_create_issue(
                hass,
                failed_id,
                severity=ir.IssueSeverity.ERROR,
                translation_key="all_keys_failed",
                translation_placeholders={
                    "group_name": group_name,
                    "entry_title": entry.title or "Viettel AI",
                },
            )
        else:
            _safe_delete_issue(hass, failed_id)

        # Only create expiry warning when the API explicitly returned an expiry datetime.
        expiring_id = issue_id_package_expiring(entry_id, group)
        expiry_dt = router.group_expiry(group)
        if expiry_dt is not None:
            if expiry_dt.tzinfo is None:
                expiry_dt = expiry_dt.replace(tzinfo=timezone.utc)
            days_left = (expiry_dt - current_time).total_seconds() / 86400.0
            if days_left <= EXPIRY_WARNING_DAYS:
                _safe_create_issue(
                    hass,
                    expiring_id,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="package_expiring",
                    translation_placeholders={
                        "group_name": group_name,
                        "expiry_date": expiry_dt.strftime("%Y-%m-%d"),
                    },
                )
            else:
                _safe_delete_issue(hass, expiring_id)
        else:
            _safe_delete_issue(hass, expiring_id)


def async_clear_entry_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Remove all Repairs issues associated with a config entry."""
    for group in _GROUPS:
        _safe_delete_issue(hass, issue_id_all_keys_failed(entry_id, group))
        _safe_delete_issue(hass, issue_id_package_expiring(entry_id, group))
