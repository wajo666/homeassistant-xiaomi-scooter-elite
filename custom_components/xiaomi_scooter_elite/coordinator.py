"""Coordinator: connect through HA bluetooth (works via ESPHome BT proxies) and read.

There is no fixed polling. The coordinator listens for the scooter's Bluetooth
advertisements; whenever a proxy or adapter sees it (it advertises as soon as it
is powered on), a refresh is requested, the data is read, and the BLE link is
released at once so the phone / Mi Home app is not blocked. A cooldown (the
configured interval) keeps it from reconnecting on every advertisement while the
scooter sits powered on.
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, SENSORS
from .scooter_ble import ltmk_from, read_all

STORE_VERSION = 1
# Connect only after the scooter has advertised continuously this long.
ONLINE_DELAY_S = 30
# No advert for this long = the scooter was switched off.
ADV_GAP_S = 20
# Retry this soon after a failed read (normal cooldown is the scan interval).
RETRY_S = 30

_LOGGER = logging.getLogger(__name__)


class ScooterCoordinator(DataUpdateCoordinator):
    def __init__(
        self, hass: HomeAssistant, entry_id: str, address: str, enc_key: str, pin: str, interval: int
    ) -> None:
        # No fixed polling: we only connect when the scooter is seen advertising,
        # then disconnect at once so the phone / Mi Home app can use the BLE link.
        super().__init__(hass, _LOGGER, name="xiaomi_scooter_elite", update_interval=None)
        self.address = address.upper()
        self._ltmk = ltmk_from(enc_key, pin)
        self._interval = interval
        self._last_ble_trigger = 0.0
        self._online_since: float | None = None
        self._last_adv = 0.0
        # Last good read survives HA restarts, so the sensors show the last
        # known values instead of "unavailable" while the scooter is off.
        self._store: Store[dict] = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry_id}")

    async def async_load_last(self) -> None:
        """Seed self.data from the last good read stored on disk."""
        stored = await self._store.async_load()
        if stored:
            self.data = stored

    @callback
    def async_start_bluetooth(self):
        """Register for the scooter's advertisements; returns an unregister callback.

        Uses the per-packet callback (fires even when the advert data is
        unchanged), so the online streak below sees the scooter as long as it
        keeps advertising.
        """
        return bluetooth.async_register_advertisement_callback(
            self.hass, self._on_advertisement, self.address
        )

    @callback
    def _on_advertisement(self, service_info) -> None:
        now = time.monotonic()
        # Track how long the scooter has been continuously advertising. A gap
        # longer than ADV_GAP_S means it was off, so the online streak restarts.
        if self._online_since is None or (now - self._last_adv) > ADV_GAP_S:
            self._online_since = now
        self._last_adv = now
        # Right after power-on the scooter logs in but does not answer MiOT
        # reads yet, which keeps the link (blinking BT icon) busy for a minute.
        # Only connect once it has been online for ONLINE_DELAY_S.
        if (now - self._online_since) < ONLINE_DELAY_S:
            return
        # Fresh data already and seen recently -> don't reconnect on every advert.
        if self.data and (now - self._last_ble_trigger) < self._interval:
            return
        self._last_ble_trigger = now
        self.hass.async_create_task(self.async_request_refresh())

    def _retry_soon(self) -> None:
        """After a failed read, allow the next advert to retry in RETRY_S
        instead of waiting out the full cooldown."""
        self._last_ble_trigger = time.monotonic() - self._interval + RETRY_S

    @staticmethod
    def _derive_rides(data: dict) -> None:
        """Turn the decoded ride blob into last-ride sensor values.

        The blob holds the most recent rides in chronological order, so the
        last record is the newest. The full list is kept under "_rides" for
        the last-ride sensor's attributes.
        """
        rides = data.get("_rides") or []
        if not rides:
            return
        last = rides[-1]
        data["last_ride_km"] = round(last["distance_m"] / 1000, 2)
        data["last_ride_duration_s"] = last["duration_s"]
        data["rides_count"] = len(rides)

    async def _async_update_data(self) -> dict:
        ble_device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        if ble_device is None:
            if self.data:
                return self.data
            raise UpdateFailed("scooter not in range (powered off or no adapter/proxy nearby)")
        client = None
        try:
            client = await establish_connection(BleakClientWithServiceCache, ble_device, self.address)
            data = await read_all(client, self._ltmk, SENSORS)
            # A partial read (e.g. only the firmware/DIS value came back, the
            # MiOT spec reads all failed) must not wipe good telemetry, nor show
            # a lonely firmware sensor. Keep the last good data (merging any
            # fresh values), or fail the update if there is none yet.
            if "battery" not in data:
                self._retry_soon()
                if self.data:
                    _LOGGER.debug("partial read (no core telemetry); keeping last values")
                    merged = dict(self.data)
                    merged.update(data)
                    return merged
                raise UpdateFailed("partial read: no telemetry (scooter busy/out of range)")
            self._derive_rides(data)
            self._last_ble_trigger = time.monotonic()
            self._store.async_delay_save(lambda: data, 5)
            return data
        except Exception as err:  # noqa: BLE001
            self._retry_soon()
            if self.data:
                _LOGGER.debug("read failed, keeping last values: %s", err)
                return self.data
            raise UpdateFailed(str(err)) from err
        finally:
            if client is not None:
                try:
                    await client.disconnect()
                except Exception as err:  # noqa: BLE001
                    # A failed disconnect leaves the scooter linked to the
                    # adapter, and it stops advertising until the link drops.
                    _LOGGER.warning("BLE disconnect failed: %r", err)
                _LOGGER.debug("disconnected, is_connected=%s", client.is_connected)
