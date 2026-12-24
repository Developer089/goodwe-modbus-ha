"""Take over the entities of the classic goodwe integration, and give them back.

The classic integration (core ``goodwe`` and the mletenay custom component) uses the
unique ids ``goodwe-<key>-<serial>`` (sensors, numbers, selects, buttons) and
``<key>-<serial>`` (switches). Taking over moves those entity registry entries to
this integration with ``async_update_entity_platform``. The registry entry keeps its
id, entity_id, user name, icon, area, labels and options, so history, statistics,
dashboards and device automations (which refer to the registry entry id and the
device id) keep working. The classic device is moved to this entry as well.

The takeover only runs while the classic entry is not loaded. Removing this
integration's entry gives everything back to the classic entry.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_RESTORED
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import CONF_LEGACY_ENTRY_ID, DOMAIN

_LOGGER = logging.getLogger(__name__)

LEGACY_DOMAIN: Final = "goodwe"
# Entry data key: what was taken over, so that removal can give it back.
DATA_TAKEN_OVER: Final = "legacy_taken_over"


def legacy_unique_ids(domain: str, key: str, serial: str) -> tuple[str, ...]:
    """Return the classic unique ids an entity of ``domain``/``key`` may have."""
    if domain == "switch":
        return (f"{key}-{serial}",)
    return (f"{LEGACY_DOMAIN}-{key}-{serial}",)


def _device_entries(device: dr.DeviceEntry) -> set[str]:
    """Return the config entries of a device (one owner from HA 2026.x on)."""
    # From HA 2026.x reading ``config_entries`` is deprecated (and raises for custom
    # integrations); ``config_entry_id`` exists there and is checked first.
    if "config_entry_id" in type(device).__dict__ or hasattr(type(device), "config_entry_id"):
        return {device.config_entry_id} - {None}
    return set(device.config_entries)


def _find_device(
    registry: dr.DeviceRegistry, identifier: tuple[str, str], entry_id: str
) -> dr.DeviceEntry | None:
    """Find the device of a config entry by identifier on any Home Assistant version."""
    if hasattr(registry, "async_get_device_by_identifier"):
        return registry.async_get_device_by_identifier(identifier, entry_id)
    return registry.async_get_device(identifiers={identifier})


def _supports_move(registry: dr.DeviceRegistry) -> bool:
    return "new_config_entry_id" in inspect.signature(registry.async_update_device).parameters


def _move_device(
    registry: dr.DeviceRegistry,
    device: dr.DeviceEntry,
    to_entry_id: str,
    identifiers: set[tuple[str, str]],
) -> None:
    """Hand a device to another config entry.

    From HA 2026.x a device has one owning entry and is moved. Older versions allow
    several entries per device: the new entry is added and the other one stays (it
    is removed with its entry), because removing it would delete its entities.
    """
    if _supports_move(registry):
        registry.async_update_device(
            device.id, new_config_entry_id=to_entry_id, new_identifiers=identifiers
        )
    else:
        registry.async_update_device(
            device.id, add_config_entry_id=to_entry_id, new_identifiers=identifiers
        )


def _update_platform(
    hass: HomeAssistant,
    ent_reg: er.EntityRegistry,
    entity_id: str,
    platform: str,
    **changes: Any,
) -> None:
    """Move a registry entry that no integration has loaded to another platform.

    An unloaded entity can still have the "unavailable" placeholder state that the
    registry writes for it (attribute ``restored``). Older Home Assistant versions
    refuse to migrate while any state exists, so the placeholder is dropped first;
    the owning integration writes a real state when it loads the entity.
    """
    state = hass.states.get(entity_id)
    if state is not None and state.attributes.get(ATTR_RESTORED):
        hass.states.async_remove(entity_id)
    ent_reg.async_update_entity_platform(entity_id, platform, **changes)


def async_take_over(
    hass: HomeAssistant,
    entry: ConfigEntry,
    serial: str,
    keys: dict[str, set[str]],
) -> None:
    """Move the classic entities of ``serial`` to ``entry``.

    ``keys`` maps an entity domain to the keys this entry will provide. Entities of
    other keys stay with the classic entry. Safe to call on every setup.
    """
    legacy_entry_id = entry.data.get(CONF_LEGACY_ENTRY_ID)
    if not legacy_entry_id:
        return
    legacy_entry = hass.config_entries.async_get_entry(legacy_entry_id)
    if legacy_entry is None:
        return
    if legacy_entry.state is ConfigEntryState.LOADED:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="legacy_entry_loaded",
            translation_placeholders={"title": legacy_entry.title},
        )

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    taken: dict[str, Any] = dict(entry.data.get(DATA_TAKEN_OVER) or {})
    entities: dict[str, str] = dict(taken.get("entities") or {})

    # Entities keep the classic device; it is handed over below, before our own
    # device info is registered, so both land on the same device.
    device_id = taken.get("device_id")
    legacy_device = _find_device(dev_reg, (LEGACY_DOMAIN, serial), legacy_entry_id)
    own_device = _find_device(dev_reg, (DOMAIN, serial), entry.entry_id)
    if own_device is not None:
        device_id = device_id or own_device.id
    elif legacy_device is not None:
        device_id = legacy_device.id

    for domain, domain_keys in keys.items():
        for key in domain_keys:
            new_unique_id = f"{serial}-{key}"
            if ent_reg.async_get_entity_id(domain, DOMAIN, new_unique_id):
                continue
            for old_unique_id in legacy_unique_ids(domain, key, serial):
                entity_id = ent_reg.async_get_entity_id(domain, LEGACY_DOMAIN, old_unique_id)
                if entity_id is None:
                    continue
                _update_platform(
                    hass,
                    ent_reg,
                    entity_id,
                    DOMAIN,
                    new_config_entry_id=entry.entry_id,
                    new_unique_id=new_unique_id,
                    new_device_id=device_id,
                )
                reg_entry = ent_reg.async_get(entity_id)
                if reg_entry and reg_entry.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY:
                    ent_reg.async_update_entity(entity_id, disabled_by=None)
                entities[entity_id] = old_unique_id
                _LOGGER.info("Took over %s from the classic GoodWe integration", entity_id)
                break

    if legacy_device is not None and own_device is None:
        _move_device(dev_reg, legacy_device, entry.entry_id, {(DOMAIN, serial)})

    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            DATA_TAKEN_OVER: {
                "entry_id": legacy_entry_id,
                "device_id": device_id,
                "serial": serial,
                "entities": entities,
            },
        },
    )


def async_give_back(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Return taken-over entities and the device to the classic entry.

    Called from ``async_remove_entry``: this entry is unloaded, its entities are no
    longer loaded, and the registries have not been cleared yet.
    """
    taken = entry.data.get(DATA_TAKEN_OVER)
    if not taken:
        return
    legacy_entry_id = taken["entry_id"]
    if hass.config_entries.async_get_entry(legacy_entry_id) is None:
        _LOGGER.warning("The classic GoodWe entry is gone; nothing to give back")
        return
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    serial = taken["serial"]
    device_id = taken.get("device_id")
    device = dev_reg.async_get(device_id) if device_id else None
    for entity_id, old_unique_id in taken["entities"].items():
        reg_entry = ent_reg.async_get(entity_id)
        if reg_entry is None or reg_entry.platform != DOMAIN:
            continue
        _update_platform(
            hass,
            ent_reg,
            entity_id,
            LEGACY_DOMAIN,
            new_config_entry_id=legacy_entry_id,
            new_unique_id=old_unique_id,
            new_device_id=device_id if device is not None else None,
        )
        _LOGGER.info("Gave %s back to the classic GoodWe integration", entity_id)
    if device is not None:
        if _device_entries(device) == {entry.entry_id} or not _supports_move(dev_reg):
            _move_device(dev_reg, device, legacy_entry_id, {(LEGACY_DOMAIN, serial)})
