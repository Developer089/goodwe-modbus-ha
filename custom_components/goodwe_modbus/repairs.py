"""Issue-registry helpers (no fix flows in v1)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import (
    DOMAIN,
    ISSUE_COUNTER_REBASED,
    ISSUE_MANY_REJECTIONS,
    ISSUE_RATED_POWER_UNKNOWN,
    MANY_REJECTIONS_THRESHOLD,
    README_URL,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .validation import ValidatorStats


def _set_issue(
    hass: HomeAssistant,
    active: bool,
    issue_id: str,
    translation_key: str,
    placeholders: dict[str, str],
) -> None:
    if active:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders=placeholders,
            learn_more_url=README_URL,
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_update_issues(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stats: ValidatorStats,
    rated_power_source: str,
    now: datetime,
    recent_rejections: int = 0,
) -> None:
    """Create or delete the issues of one config entry according to the current state.

    ``recent_rejections`` is the number of rejections within the last hour, tracked by
    the coordinator.
    """
    title = entry.title
    _set_issue(
        hass,
        rated_power_source == "fallback",
        f"{ISSUE_RATED_POWER_UNKNOWN}_{entry.entry_id}",
        ISSUE_RATED_POWER_UNKNOWN,
        {"title": title},
    )
    _set_issue(
        hass,
        recent_rejections > MANY_REJECTIONS_THRESHOLD,
        f"{ISSUE_MANY_REJECTIONS}_{entry.entry_id}",
        ISSUE_MANY_REJECTIONS,
        {"title": title, "count": str(recent_rejections)},
    )

    prefix = f"{ISSUE_COUNTER_REBASED}_{entry.entry_id}_"
    rebased = dict(stats.rebased)
    for key, offset in rebased.items():
        _set_issue(
            hass,
            True,
            f"{prefix}{key}",
            ISSUE_COUNTER_REBASED,
            {"title": title, "sensor": key, "offset": f"{offset:.3f}"},
        )
    registry = ir.async_get(hass)
    for domain, issue_id in list(registry.issues):
        if (
            domain == DOMAIN
            and issue_id.startswith(prefix)
            and issue_id[len(prefix) :] not in rebased
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_delete_entry_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Delete every issue that belongs to a config entry."""
    registry = ir.async_get(hass)
    for domain, issue_id in list(registry.issues):
        if domain == DOMAIN and entry_id in issue_id:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
