"""Sensors for Xiaomi electric scooters (BLE)."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    BATTERY_STATUS_NAMES,
    CHARGE_NAMES,
    CONF_ADDRESS,
    CONF_MODEL,
    DEFAULT_MODEL,
    DIS_PROPS,
    DOMAIN,
    MODE_NAMES,
    SENSORS,
    model_name,
)
from .coordinator import ScooterCoordinator

# key -> (unit, device_class, state_class, icon) for values derived in the coordinator
DERIVED_SENSORS: dict[str, tuple] = {
    "last_ride_km": ("km", "distance", None, "mdi:map-marker-path"),
    "last_ride_duration_s": ("s", "duration", None, "mdi:timer-outline"),
    "rides_count": (None, None, None, "mdi:counter"),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: ScooterCoordinator = hass.data[DOMAIN][entry.entry_id]
    address = entry.data[CONF_ADDRESS]
    entities: list[SensorEntity] = [
        ScooterSensor(coordinator, entry, address, key, spec) for key, spec in SENSORS.items()
    ]
    for key, (unit, dclass, sclass, icon) in DERIVED_SENSORS.items():
        entities.append(
            RideSensor(coordinator, entry, address, key, unit, dclass, sclass, icon,
                       with_attrs=key == "last_ride_km")
        )
    for key, (_uuid, _name, icon) in DIS_PROPS.items():
        entities.append(RideSensor(coordinator, entry, address, key, None, None, None, icon))
    async_add_entities(entities)


def _device_info(entry, address) -> DeviceInfo:
    model = entry.data.get(CONF_MODEL, DEFAULT_MODEL)
    return DeviceInfo(
        identifiers={(DOMAIN, address)},
        connections={("bluetooth", address)},
        name=entry.title or model_name(model),
        manufacturer="Xiaomi",
        model=model_name(model),
        model_id=model,
    )


class _ScooterEntity(CoordinatorEntity[ScooterCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, address, key) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = _device_info(entry, address)

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.data is not None
            and self._key in self.coordinator.data
        )


class ScooterSensor(_ScooterEntity):
    """A MiOT property read from the scooter."""

    def __init__(self, coordinator, entry, address, key, spec) -> None:
        super().__init__(coordinator, entry, address, key)
        self._kind = spec[2]
        _, _, _, _name, unit, dclass, sclass, icon = spec
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = dclass
        self._attr_state_class = sclass
        self._attr_icon = icon

    @property
    def native_value(self):
        data = self.coordinator.data
        if data is None:
            return None
        v = data.get(self._key)
        if v is None:
            return None
        if self._key == "mode":
            return MODE_NAMES.get(v, f"Mode {v}")
        if self._key == "charge_state":
            return CHARGE_NAMES.get(v, f"State {v}")
        if self._key == "battery_status":
            return BATTERY_STATUS_NAMES.get(v, f"Status {v}")
        if self._kind == "ts":
            return datetime.fromtimestamp(v, tz=timezone.utc)
        return v


class RideSensor(_ScooterEntity):
    """A derived value (last ride, ride count) or a plain GATT string (firmware)."""

    def __init__(self, coordinator, entry, address, key, unit, dclass, sclass, icon,
                 with_attrs: bool = False) -> None:
        super().__init__(coordinator, entry, address, key)
        self._with_attrs = with_attrs
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = dclass
        self._attr_state_class = sclass
        self._attr_icon = icon

    @property
    def native_value(self):
        data = self.coordinator.data
        if data is None:
            return None
        return data.get(self._key)

    @property
    def extra_state_attributes(self):
        if not self._with_attrs:
            return None
        rides = (self.coordinator.data or {}).get("_rides") or []
        return {
            "rides": [
                {"distance_km": round(r["distance_m"] / 1000, 2), "duration_s": r["duration_s"]}
                for r in rides
            ]
        }
