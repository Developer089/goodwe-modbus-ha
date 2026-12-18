"""Button controls (same actions as the classic integration)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

import goodwe

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .controls import READ_ERRORS, GoodWeControlEntity, GoodWeControls
from .coordinator import GoodWeModbusConfigEntry

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class GoodWeButtonDescription(ButtonEntityDescription):
    """Button control description."""

    setting: str
    action: Callable[[goodwe.Inverter], Awaitable[Any]]


BUTTONS: tuple[GoodWeButtonDescription, ...] = (
    GoodWeButtonDescription(
        key="synchronize_clock",
        translation_key="synchronize_clock",
        entity_category=EntityCategory.CONFIG,
        setting="time",
        # Local wall-clock time, as the classic integration writes it.
        action=lambda inv: inv.write_setting("time", dt_util.now().replace(tzinfo=None)),
    ),
    GoodWeButtonDescription(
        key="start_inverter",
        translation_key="start_inverter",
        setting="start",
        action=lambda inv: inv.write_setting("start", 0),
    ),
    GoodWeButtonDescription(
        key="stop_inverter",
        translation_key="stop_inverter",
        setting="stop",
        action=lambda inv: inv.write_setting("stop", 0),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons whose setting the inverter can read (reads only)."""
    runtime = entry.runtime_data
    controls = runtime.controls
    if controls is None:
        return
    entities: list[GoodWeButton] = []
    for description in BUTTONS:
        try:
            await runtime.inverter.read_setting(description.setting)
        except READ_ERRORS:
            _LOGGER.debug("Setting %s is not supported", description.setting)
            continue
        entities.append(
            GoodWeButton(controls, entry, runtime.serial, description, runtime.legacy)
        )
    async_add_entities(entities)


class GoodWeButton(GoodWeControlEntity, ButtonEntity):
    """A one-shot inverter action."""

    entity_description: GoodWeButtonDescription

    def __init__(
        self,
        controls: GoodWeControls,
        entry: GoodWeModbusConfigEntry,
        serial: str,
        description: GoodWeButtonDescription,
        legacy: bool,
    ) -> None:
        """Initialize."""
        super().__init__(controls, entry, serial, description.key, legacy)
        self.entity_description = description

    @property
    def refresh_interval(self) -> timedelta | None:
        """Buttons have no state to refresh."""
        return None

    async def async_press(self) -> None:
        """Run the action."""
        async with self._controls.lock:
            try:
                await self.entity_description.action(self._controls.inverter)
            except READ_ERRORS as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="write_failed",
                    translation_placeholders={"entity": self._key, "error": str(err)},
                ) from err
