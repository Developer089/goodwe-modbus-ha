"""Data update coordinator: polling, validation, persistence and failure handling."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

import goodwe

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import repairs
from .catalog import CLASS_OVERRIDES, build_infos
from .const import (
    CONF_FILTER_ENABLED,
    CONF_GRACE_PERIOD,
    CONF_GRID_MAX_POWER,
    CONF_MIDNIGHT_WINDOW,
    CONF_RATED_POWER,
    CONF_SCAN_INTERVAL,
    CONF_STRICTNESS,
    DEFAULT_FILTER_ENABLED,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_GRID_MAX_POWER,
    DEFAULT_MIDNIGHT_WINDOW,
    DEFAULT_RATED_POWER,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STRICTNESS,
    DOMAIN,
    MANY_REJECTIONS_WINDOW,
    STORAGE_KEY,
    STORAGE_VERSION,
    STORE_SAVE_DELAY,
)
from .support import InverterSupport
from .validation import (
    DataValidator,
    SensorInfo,
    Strictness,
    ValidationConfig,
    resolve_rated_power,
)

if TYPE_CHECKING:
    from .controls import GoodWeControls

_LOGGER = logging.getLogger(__name__)

type GoodWeModbusConfigEntry = ConfigEntry[GoodWeModbusRuntimeData]


@dataclass
class GoodWeModbusRuntimeData:
    """Runtime data stored in the config entry."""

    coordinator: GoodWeModbusCoordinator
    inverter: goodwe.Inverter
    serial: str = ""
    legacy: bool = False
    controls: GoodWeControls | None = None
    platforms: list[Any] = field(default_factory=list)


def build_validation_config(
    options: dict[str, Any], rated_power_w: int
) -> ValidationConfig:
    """Build the validator configuration from the entry options."""
    grid_kw = float(options.get(CONF_GRID_MAX_POWER, DEFAULT_GRID_MAX_POWER) or 0)
    return ValidationConfig(
        enabled=bool(options.get(CONF_FILTER_ENABLED, DEFAULT_FILTER_ENABLED)),
        strictness=Strictness(options.get(CONF_STRICTNESS, DEFAULT_STRICTNESS)),
        rated_power_w=rated_power_w,
        grid_max_power_w=int(grid_kw * 1000) if grid_kw > 0 else None,
        midnight_window_min=int(
            options.get(CONF_MIDNIGHT_WINDOW, DEFAULT_MIDNIGHT_WINDOW)
        ),
        grace_period_s=int(options.get(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD)),
    )


class GoodWeModbusCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls the inverter and passes every reading through the validator."""

    config_entry: GoodWeModbusConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GoodWeModbusConfigEntry,
        inverter: goodwe.Inverter,
    ) -> None:
        """Initialize the coordinator."""
        options = entry.options
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(
                seconds=int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
            ),
        )
        self.inverter = inverter
        self.support = InverterSupport(inverter)
        rated_kw = float(options.get(CONF_RATED_POWER, DEFAULT_RATED_POWER) or 0)
        self.rated_power_w, self.rated_power_source = resolve_rated_power(
            rated_kw if rated_kw > 0 else None,
            getattr(inverter, "rated_power", None) or None,
            getattr(inverter, "model_name", None),
        )
        infos = build_infos(inverter)
        self.infos: dict[str, SensorInfo] = {info.key: info for info in infos}
        self.validator = DataValidator(
            infos,
            build_validation_config(dict(options), self.rated_power_w),
            dt_util.get_default_time_zone(),
            class_overrides=CLASS_OVERRIDES,
        )
        self.last_success: datetime | None = None
        self.last_raw: dict[str, Any] | None = None
        self._rejection_times: deque[datetime] = deque()
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}"
        )

    async def async_load_state(self) -> None:
        """Load the persisted validator state. Call before the first refresh."""
        try:
            data = await self._store.async_load()
        except Exception:  # noqa: BLE001 - a corrupt store must not block setup
            _LOGGER.warning(
                "Could not load the stored validator state for %s; starting fresh",
                self.config_entry.title,
                exc_info=True,
            )
            return
        if not data:
            return
        try:
            self.validator.restore(data, dt_util.utcnow())
        except Exception:  # noqa: BLE001
            _LOGGER.warning(
                "Ignoring invalid stored validator state for %s",
                self.config_entry.title,
                exc_info=True,
            )

    def _record_rejections(self, count: int, now: datetime) -> int:
        """Track rejection timestamps for the rolling one-hour window."""
        self._rejection_times.extend([now] * count)
        horizon = now - timedelta(seconds=MANY_REJECTIONS_WINDOW)
        while self._rejection_times and self._rejection_times[0] < horizon:
            self._rejection_times.popleft()
        return len(self._rejection_times)

    async def _async_update_data(self) -> dict[str, Any]:
        """Read, validate and return the inverter data."""
        now = dt_util.utcnow()
        reset_keys = self.validator.midnight_rollover(now)
        if reset_keys:
            _LOGGER.debug("Midnight rollover reset daily counters: %s", reset_keys)

        self.support.restore_values(now)
        try:
            raw = await self.inverter.read_runtime_data()
        except Exception as err:  # noqa: BLE001 - every library failure is a comm failure
            known = isinstance(
                err, (goodwe.InverterError, TimeoutError, OSError)
            )
            _LOGGER.debug(
                "Reading %s failed: %s",
                self.config_entry.title,
                err,
                exc_info=not known,
            )
            self.validator.on_comm_failure(now)
            if self.validator.any_available(now):
                return self.validator.current_values()
            raise UpdateFailed(f"Error reading inverter data: {err}") from err

        self.last_raw = dict(raw)
        result = self.validator.process(raw, now)
        self.last_success = now

        for rejection in result.rejections:
            _LOGGER.debug(
                "Rejected %s: raw=%r kept=%r reason=%s %s",
                rejection.key,
                rejection.raw,
                rejection.last_valid,
                rejection.reason,
                rejection.detail,
            )
        recent = self._record_rejections(len(result.rejections), now)
        repairs.async_update_issues(
            self.hass,
            self.config_entry,
            self.validator.stats,
            self.rated_power_source,
            now,
            recent_rejections=recent,
        )
        self._store.async_delay_save(self.validator.snapshot, STORE_SAVE_DELAY)
        return result.values

    def is_value_available(self, key: str) -> bool:
        """Return True if the validator considers the value of key current."""
        return self.validator.is_available(key, dt_util.utcnow())

    async def async_save_state(self) -> None:
        """Save the validator state immediately."""
        await self._store.async_save(self.validator.snapshot())

    async def async_shutdown(self) -> None:
        """Save the validator state, then shut the coordinator down."""
        try:
            await self.async_save_state()
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Could not save the validator state", exc_info=True)
        await super().async_shutdown()
