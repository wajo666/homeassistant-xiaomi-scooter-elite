"""Config flow: browser login link (no password) downloads the key; user types the PIN.

The login uses Xiaomi's long-polling login link, like signing in on the web: the
user opens a link, approves it on a device already signed in to Xiaomi, and Home
Assistant receives the account session (serviceToken/ssecurity) needed to download
the per-device BLE key. A FRESH link is generated for every attempt, and when a
link's ticket expires without approval a new link is generated and shown again, so
an expired link is never presented.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback

from .const import (
    CONF_ADDRESS,
    CONF_DID,
    CONF_ENC_KEY,
    CONF_MODEL,
    CONF_PIN,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    DEFAULT_MODEL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FE95_SERVICE,
    PRODUCT_IDS,
    REGIONS,
    SUPPORTED_MODELS,
    mibeacon_product_id,
    model_name,
)
from .xiaomi_cloud import XiaomiCloud, XiaomiCloudError

# How long to keep polling a single link before it is replaced with a fresh one.
_ATTEMPT_SECONDS = 150
# How many fresh links to try before giving up.
_MAX_ATTEMPTS = 4


def _valid_pin(pin: str) -> bool:
    return pin.isdigit() and 4 <= len(pin) <= 8


def _valid_key(key: str) -> bool:
    try:
        return len(bytes.fromhex(key)) == 32
    except ValueError:
        return False


class ScooterConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._cloud: XiaomiCloud | None = None
        self._region: str | None = None
        self._scooters: list[dict] = []
        self._discovered_address: str | None = None
        self._discovered_model: str | None = None
        self._selected: dict | None = None
        self._login_task: asyncio.Task | None = None
        self._login_ok = False
        self._attempts = 0

    # ---- bluetooth discovery (only for supported scooters) ----
    async def async_step_bluetooth(self, info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        model = PRODUCT_IDS.get(mibeacon_product_id(info.service_data.get(FE95_SERVICE)))
        if model is None:
            # FE95 is advertised by many Xiaomi devices; ignore everything else.
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(info.address.upper())
        self._abort_if_unique_id_configured()
        self._discovered_address = info.address.upper()
        self._discovered_model = model
        self.context["title_placeholders"] = {"name": model_name(model)}
        return await self.async_step_user()

    # ---- step 1: region ----
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            if user_input.get("manual"):
                return await self.async_step_manual()
            self._region = user_input[CONF_REGION]
            self._cloud = XiaomiCloud()
            self._attempts = 0
            return await self.async_step_qr()
        schema = vol.Schema({
            vol.Required(CONF_REGION, default="de"): vol.In(REGIONS),
            vol.Optional("manual", default=False): bool,
        })
        return self.async_show_form(step_id="user", data_schema=schema)

    # ---- step 2: show login link, poll in background, regenerate on expiry ----
    async def async_step_qr(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        # Start a fresh attempt (new link + background poll task) when none is running.
        if self._login_task is None:
            if self._attempts >= _MAX_ATTEMPTS:
                return self.async_abort(reason="login_timeout")
            self._attempts += 1
            try:
                await self.hass.async_add_executor_job(self._cloud.start_qr_login)
            except Exception:  # noqa: BLE001
                return self.async_abort(reason="login_failed")
            self._login_ok = False
            self._login_task = self.hass.async_create_task(self._poll_login())

        if not self._login_task.done():
            return self.async_show_progress(
                step_id="qr",
                progress_action="wait_for_login",
                description_placeholders={"url": self._cloud.login_url or ""},
                progress_task=self._login_task,
            )

        # Attempt finished.
        self._login_task = None
        if self._login_ok:
            return self.async_show_progress_done(next_step_id="finish")
        # Ticket expired without approval -> loop back, which makes a fresh link.
        return self.async_show_progress_done(next_step_id="qr")

    async def _poll_login(self) -> None:
        """Poll the current login link until approved or its ticket expires."""
        deadline = time.monotonic() + _ATTEMPT_SECONDS
        while time.monotonic() < deadline:
            try:
                ok = await self.hass.async_add_executor_job(self._cloud.poll_qr, 5)
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                self._login_ok = True
                return
            await asyncio.sleep(2)
        self._login_ok = False

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._after_login()

    async def _after_login(self) -> ConfigFlowResult:
        try:
            scooters = await self.hass.async_add_executor_job(self._cloud.get_scooters, self._region)
        except XiaomiCloudError:
            return self.async_abort(reason="no_scooters")
        if not scooters:
            return self.async_abort(reason="no_scooters")
        self._scooters = [s for s in scooters if s.get("model") in SUPPORTED_MODELS]
        if not self._scooters:
            found = ", ".join(sorted({str(s.get("model")) for s in scooters}))
            return self.async_abort(reason="unsupported_model", description_placeholders={"models": found})
        if self._discovered_address:
            # Discovered over Bluetooth: preselect that scooter when the account has it
            match = [s for s in self._scooters if (s.get("mac") or "").upper() == self._discovered_address]
            if match:
                self._scooters = match
        if len(self._scooters) == 1:
            self._selected = self._scooters[0]
            return await self.async_step_pin()
        return await self.async_step_select()

    async def async_step_select(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._selected = next(s for s in self._scooters if s["did"] == user_input["did"])
            return await self.async_step_pin()
        options = {s["did"]: f"{s.get('name')} ({s.get('mac')})" for s in self._scooters}
        return self.async_show_form(
            step_id="select", data_schema=vol.Schema({vol.Required("did"): vol.In(options)})
        )

    async def async_step_pin(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = user_input[CONF_PIN].strip()
            s = self._selected
            if not _valid_pin(pin):
                errors[CONF_PIN] = "invalid_pin"
            else:
                try:
                    enc_key = await self.hass.async_add_executor_job(
                        self._cloud.get_bluetooth_key, self._region, s["did"]
                    )
                except XiaomiCloudError:
                    errors["base"] = "key"
                else:
                    address = (s.get("mac") or self._discovered_address or "").upper()
                    await self.async_set_unique_id(address, raise_on_progress=False)
                    self._abort_if_unique_id_configured()
                    model = s.get("model", DEFAULT_MODEL)
                    return self.async_create_entry(
                        title=s.get("name") or model_name(model),
                        data={
                            CONF_ADDRESS: address,
                            CONF_ENC_KEY: enc_key,
                            CONF_PIN: pin,
                            CONF_REGION: self._region,
                            CONF_DID: s["did"],
                            CONF_MODEL: model,
                        },
                    )
        return self.async_show_form(
            step_id="pin",
            data_schema=vol.Schema({vol.Required(CONF_PIN): str}),
            errors=errors,
            description_placeholders={"model": model_name((self._selected or {}).get("model"))},
        )

    # ---- manual fallback (paste the encrypted key) ----
    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper()
            key = user_input[CONF_ENC_KEY].strip()
            pin = user_input[CONF_PIN].strip()
            if not _valid_key(key):
                errors[CONF_ENC_KEY] = "invalid_key"
            elif not _valid_pin(pin):
                errors[CONF_PIN] = "invalid_pin"
            else:
                await self.async_set_unique_id(address, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                model = user_input[CONF_MODEL]
                return self.async_create_entry(
                    title=model_name(model),
                    data={
                        CONF_ADDRESS: address,
                        CONF_ENC_KEY: key,
                        CONF_PIN: pin,
                        CONF_REGION: user_input.get(CONF_REGION, "de"),
                        CONF_MODEL: model,
                    },
                )
        schema = vol.Schema({
            vol.Required(CONF_ADDRESS, default=self._discovered_address or ""): str,
            vol.Required(CONF_MODEL, default=self._discovered_model or DEFAULT_MODEL): vol.In(SUPPORTED_MODELS),
            vol.Required(CONF_ENC_KEY): str,
            vol.Required(CONF_PIN): str,
            vol.Required(CONF_REGION, default="de"): vol.In(REGIONS),
        })
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return ScooterOptionsFlow()


class ScooterOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        cur = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, self.config_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(CONF_SCAN_INTERVAL, default=cur): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600))
            }),
        )
