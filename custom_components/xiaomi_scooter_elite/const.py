"""Constants for the Xiaomi Scooter Elite integration."""
from __future__ import annotations

DOMAIN = "xiaomi_scooter_elite"

CONF_ADDRESS = "address"
CONF_ENC_KEY = "enc_key"       # cloud key (PIN-encrypted), 64 hex chars
CONF_PIN = "pin"               # 6-digit scooter PIN
CONF_REGION = "region"
CONF_DID = "did"
CONF_MODEL = "model"
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_SCAN_INTERVAL = 300    # seconds

FE95_SERVICE = "0000fe95-0000-1000-8000-00805f9b34fb"

# Supported models (Xiaomi cloud model id -> name). All use the same "P4"
# securitychip BLE protocol. Only the Elite's property map is verified on a
# real scooter; the others are experimental.
SUPPORTED_MODELS: dict[str, str] = {
    "xiaomi.scooter.elite": "Xiaomi Electric Scooter Elite",
    "xiaomi.scooter.t2336": "Xiaomi Electric Scooter 4 Pro (2nd Gen)",
}
VERIFIED_MODELS = {"xiaomi.scooter.elite"}
DEFAULT_MODEL = "xiaomi.scooter.elite"

# MiBeacon product id (bytes 2-3, little endian, of the FE95 service data).
# Many Xiaomi devices (thermometers, scales, toothbrushes) advertise FE95, so
# Bluetooth discovery only continues for these ids.
PRODUCT_IDS: dict[int, str] = {
    0x5276: "xiaomi.scooter.elite",
    0x403D: "xiaomi.scooter.t2336",
}


def mibeacon_product_id(service_data: bytes | None) -> int | None:
    """Product id from FE95 service data (frame control u16, product id u16 LE)."""
    if not service_data or len(service_data) < 4:
        return None
    return int.from_bytes(service_data[2:4], "little")


def model_name(model: str | None) -> str:
    return SUPPORTED_MODELS.get(model or "", model or SUPPORTED_MODELS[DEFAULT_MODEL])

# Xiaomi account API region hosts (mi-account API, not OAuth).
REGIONS = ["cn", "de", "us", "ru", "tw", "sg", "in", "i2"]

# MIoT property map for xiaomi.scooter.elite, verified live.
# key -> (siid, piid, kind, name, unit, device_class, state_class, icon)
# kind: u8 / i8 / u16 / u32 / f / bool / str (ascii text) / ts (unix seconds)
SENSORS: dict[str, tuple] = {
    "battery":        (3, 1, "u8",  "Battery",         "%",   "battery",     "measurement",      None),
    "range_km":       (2, 5, "f",   "Range",           "km",  None,          "measurement",      "mdi:map-marker-distance"),
    "total_km":       (2, 2, "f",   "Total mileage",   "km",  "distance",    "total_increasing", "mdi:counter"),
    "mode":           (2, 4, "u8",  "Mode",            None,  None,          None,               "mdi:speedometer"),
    "temperature":    (2, 1, "u8",  "Temperature",     "°C",  "temperature", "measurement",      None),
    "voltage":        (3, 3, "f",   "Battery voltage", "V",   "voltage",     "measurement",      None),
    "current":        (3, 4, "f",   "Battery current", "A",   "current",     "measurement",      None),
    "battery_temp":   (3, 6, "u8",  "Battery temp",    "°C",  "temperature", "measurement",      None),
    "battery_status": (3, 5, "u8",  "Battery status",  None,  None,          None,               "mdi:battery-heart-variant"),
    "power":          (3, 7, "i32", "Power",           "W",   "power",       "measurement",      None),
    "charge_state":   (3, 2, "u8",  "Charge state",    None,  None,          None,               "mdi:battery-charging"),
    "battery_serial": (3, 8, "str", "Battery serial",  None,  None,          None,               "mdi:identifier"),
    "battery_mfg_date": (3, 9, "str", "Battery manufacture date", None, None, None,              "mdi:calendar"),
    "remaining_capacity": (3, 10, "ah100", "Remaining capacity", "Ah", None, "measurement",      "mdi:battery-50"),
    "capacity_throughput": (3, 11, "u16", "Capacity throughput", "Ah", None, "total_increasing", "mdi:battery-sync"),
    "energy_throughput": (3, 12, "u32", "Energy throughput", "Wh", "energy", "total_increasing",  "mdi:lightning-bolt"),
    "cycles":         (3, 13, "u16", "Battery cycles",  None,  None,          "measurement",      "mdi:battery-sync-outline"),
    "overdischarge":  (3, 14, "u16", "Over-discharge events", None, None,     "measurement",      "mdi:battery-alert"),
    "bms_firmware":   (3, 17, "str", "BMS firmware",    None,  None,          None,               "mdi:chip"),
    "activation":     (4, 5, "ts",  "Activation date", None,  "timestamp",   None,               "mdi:calendar-check"),
}

# Firmware version is not in the MiOT spec; it is a plain readable GATT
# characteristic (0x0004) in the Xiaomi fe95 service. The scooter serial is
# not exposed over BLE (Mi Home reads it from the Xiaomi cloud/account).
# key -> (16-bit characteristic UUID, name, icon)
DIS_PROPS = {
    "firmware": (0x0004, "Firmware version", "mdi:chip"),
}

# Ride-history blob property (ASCII-hex text: N records, each 4 bytes
# big-endian = duration_s (u16), distance_m (u16)). Decoded in the
# coordinator into last-ride sensors; full list exposed as attributes.
RIDE_SIID = 2
RIDE_PIID = 8

# Drive mode enum -> label.
MODE_NAMES = {0: "Locked", 1: "Pedestrian", 2: "Drive", 3: "Sport"}

# Charge state enum -> label. 0 confirmed; charging value to be confirmed.
CHARGE_NAMES = {0: "Not charging", 1: "Charging", 2: "Charging"}

# Battery status (3,5) enum -> label. 0 = Normal (app "Stav batérie: Normálny").
BATTERY_STATUS_NAMES = {0: "Normal"}
