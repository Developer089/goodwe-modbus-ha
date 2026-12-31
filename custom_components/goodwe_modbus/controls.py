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
from .support import InverterSupport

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

EMS_AUTO: Final = "auto"
# Going back to auto may be written without reading the mode first. When the inverter
# takes such a write but still cannot be read, stop after this many (its memory).
MAX_UNREAD_WRITES: Final = 3

# Exceptions raised by the library for unsupported settings or bad answers.
READ_ERRORS: Final = (InverterError, ValueError, TimeoutError, OSError)


class ControlReadError(HomeAssistantError):
    """A setting could not be read before a write, so nothing was written."""


class GoodWeControls:
    """Per-entry control state shared by the control platforms."""

    def __init__(
        self,
        hass: HomeAssistant,
        inverter: goodwe.Inverter,
        *,
        ems_lease: timedelta = timedelta(0),
        support: InverterSupport | None = None,
    ) -> None:
        """Initialize."""
        self.hass = hass
        self.inverter = inverter
        self.support = support or InverterSupport(inverter)
        # EMS mode lease (0 = off): a forced EMS mode not renewed in time goes to auto.
        self.ems_lease = ems_lease if ems_lease > timedelta(0) else None
        self.ems_lease_until: datetime | None = None
        self.ems_mode_entity: Any = None
        self.ems_power_entity: Any = None
        # After a lease expired: the EMS power still has to go back to 0.
        self.ems_zero_power_pending = False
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
        await self.async_check_ems_lease()

    # -- EMS mode lease ---------------------------------------------------------
    @callback
    def ems_renewed(self, option: str | None) -> None:
        """A caller set the EMS mode (or its power): the lease starts again.

        Called after every successful set, also one that wrote nothing because the
        inverter already had the value.
        """
        if option not in (None, EMS_AUTO):
            self.ems_zero_power_pending = False  # a new forced mode needs its power
        if self.ems_lease is None:
            return
        self.ems_lease_until = (
            None if option in (None, EMS_AUTO) else dt_util.utcnow() + self.ems_lease
        )

    @callback
    def ems_observed(self, option: str | None) -> None:
        """The EMS mode was read. A forced mode nobody leased (set in another app,
        or left over from before a restart) gets one lease from now; auto ends it."""
        if self.ems_lease is None:
            return
        if option in (None, EMS_AUTO):
            self.ems_lease_until = None
        elif self.ems_lease_until is None:
            self.ems_lease_until = dt_util.utcnow() + self.ems_lease

    async def async_check_ems_lease(self) -> None:
        """Switch an expired forced EMS mode back to auto and its power to 0
        (each step tried again on the next tick until it succeeds)."""
        until = self.ems_lease_until
        entity = self.ems_mode_entity
        if until is not None and entity is not None and dt_util.utcnow() >= until:
            _LOGGER.warning(
                "EMS mode %s was not renewed within %s: switching it back to auto",
                entity.current_option,
                self.ems_lease,
            )
            try:
                await entity.async_expire_lease()
            except HomeAssistantError as err:
                _LOGGER.warning("Switching the EMS mode back to auto failed: %s", err)
                return
            self.ems_zero_power_pending = True
        power = self.ems_power_entity
        if self.ems_zero_power_pending and power is not None:
            try:
                await power.async_zero_after_lease()
            except HomeAssistantError as err:
                _LOGGER.warning("Setting the EMS power back to 0 failed: %s", err)
                return
            self.ems_zero_power_pending = False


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
        # Time of the last read someone asked for (update_entity or a write).
        self._read_at: datetime | None = None

    @property
    def refresh_interval(self) -> timedelta | None:
        """Return how often the setting is re-read, or None for never."""
        return CONTROL_REFRESH_INTERVAL

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """``read_at``: when the inverter was last read on request.

        Home Assistant serves an unchanged state with the ``last_reported`` of its
        first serialization, so a caller that asks ``update_entity`` for proof would
        see no new sample when the value did not change. The time of the read
        changes the state on every requested read (and only then: the periodic
        refresh leaves it, so the recorder gets no extra rows every few minutes).
        """
        if self._read_at is None:
            return None
        return {"read_at": self._read_at.isoformat()}

    def _mark_read(self) -> None:
        self._read_at = self._last_refresh = dt_util.utcnow()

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
        self._controls.support.restore_settings()
        try:
            await self._async_read()
        except READ_ERRORS as err:
            _LOGGER.debug("Refreshing %s failed, keeping the last value: %s", self._key, err)
            return
        self.async_write_ha_state()

    async def async_update(self) -> None:
        """Read the setting from the inverter now (``homeassistant.update_entity``).

        A caller that wants proof of what the inverter holds (for example after a
        write) gets a state written only after a successful read; a failed read
        raises and leaves the state as it was.
        """
        if self.refresh_interval is None:
            return  # nothing to read (a button, an eco-mode parameter)
        async with self._controls.lock:
            self._last_refresh = dt_util.utcnow()
            self._controls.support.restore_settings()
            await self._async_read()
            self._mark_read()

    async def _async_read(self) -> None:
        """Read the current setting into the entity attributes."""
        raise NotImplementedError

    async def _async_write(
        self, write: Callable[[], Awaitable[Any]], requested: Any, read_back: Callable[[], Any]
    ) -> None:
        """Write, read back and fail loudly if the inverter did not take the value."""
        async with self._controls.lock:
            self._controls.support.restore_settings()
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
            self._mark_read()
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

    async def _async_write_if_changed(
        self, write: Callable[[], Awaitable[Any]], requested: Any, read_back: Callable[[], Any]
    ) -> bool:
        """Like :meth:`_async_write`, but read the setting first and write only
        when the inverter holds another value (no needless write to its memory).

        Returns True if something was written. Raises :class:`ControlReadError` when
        the setting could not be read (nothing was written then).
        """
        async with self._controls.lock:
            self._controls.support.restore_settings()
            try:
                await self._async_read()
            except READ_ERRORS as err:
                raise ControlReadError(
                    translation_domain=DOMAIN,
                    translation_key="read_failed",
                    translation_placeholders={"entity": self._key, "error": str(err)},
                ) from err
            if read_back() == requested:
                self._mark_read()
                self.async_write_ha_state()
                return False
        await self._async_write(write, requested, read_back)
        return True

    async def _async_reread_quietly(self) -> None:
        self._controls.support.restore_settings()
        try:
            await self._async_read()
        except READ_ERRORS:
            return
        self.async_write_ha_state()


def setting_unit(inverter: goodwe.Inverter, setting: str) -> str:
    """Return the unit of an inverter setting ('' if unknown)."""
    return next((s.unit for s in inverter.settings() if s.id_ == setting), "")
