"""What the inverter supports, kept over a single wrong answer.

The goodwe library takes one "illegal data address" answer as proof that the inverter
does not have a setting (or a block of values) and does not ask for it again until
the integration is reloaded. Inverters give that answer now and then also for
registers they do have. The control then stayed out of order for hours, and a forced
EMS mode could not even be switched back to auto.

What the library still uses after the setup is what this inverter has. When the
library drops something of it later, it is put back and asked for again.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import logging
from typing import Any, Final

import goodwe

_LOGGER = logging.getLogger(__name__)

# Blocks of values the library stops reading after one refusal (ET family; the other
# families have only some of them or none).
_FLAGS: Final = ("_has_battery2", "_has_meter_extended", "_has_meter_extended2", "_has_mppt")
_METER_SENSORS: Final = "_sensors_meter"
# A block the inverter really lost costs one refused request per this time.
VALUES_RETRY: Final = timedelta(minutes=5)


class InverterSupport:
    """Remembers what worked at setup and puts back what the library dropped."""

    def __init__(self, inverter: goodwe.Inverter) -> None:
        """Initialize; nothing is put back before :meth:`remember`."""
        self._inverter = inverter
        self._settings: dict[str, Any] = {}
        self._flags: tuple[str, ...] = ()
        self._meter_sensors: Any = None
        self._values_restored: datetime | None = None

    def remember(self) -> None:
        """Take what the library uses now as supported. Call once everything was read."""
        settings = getattr(self._inverter, "_settings", None)
        self._settings = dict(settings) if isinstance(settings, dict) else {}
        self._flags = tuple(f for f in _FLAGS if getattr(self._inverter, f, None) is True)
        self._meter_sensors = getattr(self._inverter, _METER_SENSORS, None)

    async def async_read_at_setup[T](self, read: Callable[[], Awaitable[T]]) -> T:
        """Read a setting for the first time; a refused one is asked for once more."""
        settings = getattr(self._inverter, "_settings", None)
        before = dict(settings) if isinstance(settings, dict) else {}
        try:
            return await read()
        except ValueError:
            if not isinstance(settings, dict) or before.keys() <= settings.keys():
                raise  # not dropped by a refusal: the library never knew it
            settings.update({k: v for k, v in before.items() if k not in settings})
        return await read()

    def restore_settings(self) -> list[str]:
        """Put dropped settings back; returns their names. Sends nothing."""
        settings = getattr(self._inverter, "_settings", None)
        if not isinstance(settings, dict):
            return []
        lost = [key for key in self._settings if key not in settings]
        for key in lost:
            settings[key] = self._settings[key]
        if lost:
            _LOGGER.info("The inverter refused to read %s; asking again", ", ".join(lost))
        return lost

    def restore_values(self, now: datetime) -> list[str]:
        """Put dropped blocks of values back, at most once per ``VALUES_RETRY``."""
        lost = [f for f in self._flags if getattr(self._inverter, f, None) is False]
        if not lost or (
            self._values_restored is not None
            and now - self._values_restored < VALUES_RETRY
        ):
            return []
        self._values_restored = now
        for flag in lost:
            setattr(self._inverter, flag, True)
        if self._meter_sensors is not None:
            setattr(self._inverter, _METER_SENSORS, self._meter_sensors)
        _LOGGER.info("The inverter refused a block of values; asking again (%s)", ", ".join(lost))
        return lost
