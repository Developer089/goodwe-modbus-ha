"""Inverter controls: shared state, write safety and the base control entity.

Controls mirror the classic goodwe integration: the same library calls (and so the
same registers and value encoding), the same keys, ranges, steps and options. They
differ in safety:

* Nothing is ever written on setup, reload or state restore. Writes happen only from
  an explicit service call (user, script or automation).
* Values are checked before the write, and the setting is read back afterwards. The
  entity shows the value read back, not the value requested.
* Failures raise a translated ``HomeAssistantError``.

Control state does not depend on the runtime-data validation: settings are read
with their own requests, so a rejected runtime poll leaves controls untouched.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any, Final

import goodwe
from goodwe.exceptions import InverterError

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import GoodWeModbusConfigEntry

_LOGGER = logging.getLogger(__name__)

# How often control entities re-read their setting from the inverter (reads only).
CONTROL_REFRESH_INTERVAL: Final = timedelta(minutes=5)
# The classic integration polls the fast-charging switch every 30 s while it is on.
FAST_CHARGING_REFRESH_INTERVAL: Final = timedelta(seconds=30)
# The inverter applies some settings (the work mode) a moment after the write
# is acknowledged: a different value read back is re-read before it counts as
# a mismatch.
READBACK_ATTEMPTS: Final = 4
READBACK_DELAY_S: Final = 2.0
REFRESH_TICK: Final = timedelta(seconds=30)

# Exceptions raised by the library for unsupported settings or bad answers.
READ_ERRORS: Final = (InverterError, ValueError, TimeoutError, OSError)


class GoodWeControls:
    """Per-entry control state shared by the control platforms."""

    def __init__(self, hass: HomeAssistant, inverter: goodwe.Inverter) -> None:
        """Initialize."""
        self.hass = hass
        self.inverter = inverter
        # One write (with its read-back) at a time; the library serializes requests.
        self.lock = asyncio.Lock()
        # Parameters of the eco charge/discharge modes. Like the classic integration,
        # the eco-mode numbers only store them; the operation-mode select applies them.
        self.eco_mode_power: int = 0
        self.eco_mode_soc: int = 0
        self.operation_mode_entity: Any = None
        self._entities: list[GoodWeControlEntity] = []
        self._unsub: CALLBACK_TYPE | None = None

    @property
    def rated_power(self) -> int | None:
        """Return the rated power of the inverter in W, if known."""
        return getattr(self.inverter, "rated_power", None) or None

    @callback
    def register(self, entity: GoodWeControlEntity) -> None:
        """Start refreshing an entity."""
        self._entities.append(entity)
        if self._unsub is None:
            self._unsub = async_track_time_interval(
                self.hass, self._async_tick, REFRESH_TICK, cancel_on_shutdown=True
            )

    @callback
    def unregister(self, entity: GoodWeControlEntity) -> None:
        """Stop refreshing an entity."""
        if entity in self._entities:
            self._entities.remove(entity)
        if not self._entities and self._unsub is not None:
            self._unsub()
            self._unsub = None

    async def _async_tick(self, now: datetime) -> None:
        if self.lock.locked():
            return
        for entity in list(self._entities):
            if entity.refresh_due(now):
                await entity.async_refresh()


class GoodWeControlEntity(Entity):
    """Base class of control entities: identity, refresh and safe writes."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        controls: GoodWeControls,
        entry: GoodWeModbusConfigEntry,
        serial: str,
        key: str,
        legacy: bool,
    ) -> None:
        """Initialize."""
        self._controls = controls
        self._key = key
        self._legacy = legacy
        self._attr_unique_id = f"{serial}-{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})
        self._last_refresh: datetime = dt_util.utcnow()

    @property
    def refresh_interval(self) -> timedelta | None:
        """Return how often the setting is re-read, or None for never."""
        return CONTROL_REFRESH_INTERVAL

    def refresh_due(self, now: datetime) -> bool:
        """Return True if the setting should be read again."""
        interval = self.refresh_interval
        return interval is not None and now - self._last_refresh >= interval

    async def async_added_to_hass(self) -> None:
        """Start periodic refresh (reads only)."""
        self._controls.register(self)

    async def async_will_remove_from_hass(self) -> None:
        """Stop periodic refresh."""
        self._controls.unregister(self)

    async def async_refresh(self) -> None:
        """Read the setting again; keep the last value if the read fails."""
        self._last_refresh = dt_util.utcnow()
        try:
            await self._async_read()
        except READ_ERRORS as err:
            _LOGGER.debug("Refreshing %s failed, keeping the last value: %s", self._key, err)
            return
        self.async_write_ha_state()

    async def _async_read(self) -> None:
        """Read the current setting into the entity attributes."""
        raise NotImplementedError

    async def _async_write(
        self, write: Callable[[], Awaitable[Any]], requested: Any, read_back: Callable[[], Any]
    ) -> None:
        """Write, read back and fail loudly if the inverter did not take the value."""
        async with self._controls.lock:
            try:
                await write()
            except READ_ERRORS as err:
                # The write may or may not have arrived: show what the inverter has.
                await self._async_reread_quietly()
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="write_failed",
                    translation_placeholders={"entity": self._key, "error": str(err)},
                ) from err
            for attempt in range(READBACK_ATTEMPTS):
                if attempt:
                    await asyncio.sleep(READBACK_DELAY_S)
                try:
                    await self._async_read()
                except READ_ERRORS as err:
                    self.async_write_ha_state()
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="readback_failed",
                        translation_placeholders={"entity": self._key, "error": str(err)},
                    ) from err
                actual = read_back()
                if actual == requested:
                    break
            self._last_refresh = dt_util.utcnow()
            self.async_write_ha_state()
            if actual != requested:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="readback_mismatch",
                    translation_placeholders={
                        "entity": self._key,
                        "requested": str(requested),
                        "actual": str(actual),
                    },
                )

    async def _async_reread_quietly(self) -> None:
        try:
            await self._async_read()
        except READ_ERRORS:
            return
        self.async_write_ha_state()


def setting_unit(inverter: goodwe.Inverter, setting: str) -> str:
    """Return the unit of an inverter setting ('' if unknown)."""
    return next((s.unit for s in inverter.settings() if s.id_ == setting), "")
