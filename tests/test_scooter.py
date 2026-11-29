"""Tests for the Xiaomi scooter integration: crypto helpers, decoding, discovery filter."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from custom_components.xiaomi_scooter_elite import config_flow as cf
from custom_components.xiaomi_scooter_elite.const import (
    DIS_PROPS,
    FE95_SERVICE,
    PRODUCT_IDS,
    SENSORS,
    SUPPORTED_MODELS,
    mibeacon_product_id,
    model_name,
)
from custom_components.xiaomi_scooter_elite.coordinator import ScooterCoordinator
from custom_components.xiaomi_scooter_elite.scooter_ble import LTMK_IV, _conv, decode_rides, ltmk_from
from custom_components.xiaomi_scooter_elite.xiaomi_cloud import XiaomiCloud, rc4

CC = Path(__file__).parent.parent / "custom_components" / "xiaomi_scooter_elite"


# ------------------------------------------------------------------ crypto
def test_rc4_known_vector():
    assert rc4(b"Key", b"Plaintext").hex().upper() == "BBF316E8D940AF0AD3"


def test_rc4_drop_matches_skipping_keystream():
    key, data = os.urandom(16), os.urandom(40)
    full = rc4(key, bytes(1024) + data)
    assert rc4(key, data, drop=1024) == full[1024:]


def test_cloud_rc4_roundtrip():
    pwd = base64.b64encode(os.urandom(32)).decode()
    enc = XiaomiCloud._rc4(pwd, '{"did":"123"}')
    assert XiaomiCloud._rc4_dec(pwd, enc) == b'{"did":"123"}'


def test_ltmk_from_decrypts_pin_encrypted_key():
    ltmk, pin = os.urandom(32), "123456"
    enc = Cipher(algorithms.AES(hashlib.md5(pin.encode()).digest()), modes.CBC(LTMK_IV)).encryptor()
    enc_hex = (enc.update(ltmk) + enc.finalize()).hex()
    assert ltmk_from(enc_hex, pin) == ltmk
    assert ltmk_from(enc_hex, "654321") != ltmk


# ------------------------------------------------------------------ decoding
def test_conv_kinds():
    assert _conv("u8", b"\x55") == 85
    assert _conv("f", struct.pack("<f", 36.6)) == 36.6
    assert _conv("i32", (-120).to_bytes(4, "little", signed=True)) == -120
    assert _conv("ah100", (1234).to_bytes(2, "little")) == 12.34
    assert _conv("str", b"EAZE0200\x00 ") == "EAZE0200"
    assert _conv("ts", (1791957851).to_bytes(4, "little")) == 1791957851
    assert _conv("u8", None) is None


def test_decode_rides():
    # two rides: 600 s / 2500 m, 90 s / 300 m (ASCII hex, big endian)
    raw = b"025809c4" + b"005a012c"
    assert decode_rides(raw) == [
        {"duration_s": 600, "distance_m": 2500},
        {"duration_s": 90, "distance_m": 300},
    ]
    assert decode_rides(b"") == []
    assert decode_rides(b"zzzzzzzz025809c4") == [{"duration_s": 600, "distance_m": 2500}]


def test_derive_rides_uses_newest_record():
    data = {"_rides": [{"duration_s": 60, "distance_m": 100}, {"duration_s": 600, "distance_m": 2500}]}
    ScooterCoordinator._derive_rides(data)
    assert data["last_ride_km"] == 2.5
    assert data["last_ride_duration_s"] == 600
    assert data["rides_count"] == 2


# ------------------------------------------------------------------ discovery filter
def test_product_id_from_service_data():
    elite = bytes.fromhex("1055765200cef4db754dcc")
    assert mibeacon_product_id(elite) == 0x5276
    assert PRODUCT_IDS[mibeacon_product_id(elite)] == "xiaomi.scooter.elite"
    assert mibeacon_product_id(b"\x10\x55") is None
    assert mibeacon_product_id(None) is None


async def test_bluetooth_discovery_ignores_other_xiaomi_devices():
    flow = cf.ScooterConfigFlow()
    thermometer = SimpleNamespace(address="A4:C1:38:00:00:01", service_data={FE95_SERVICE: bytes.fromhex("50205b0501")})
    result = await flow.async_step_bluetooth(thermometer)
    assert result["type"] == "abort" and result["reason"] == "not_supported"


def test_pin_and_key_validation():
    assert cf._valid_pin("123456") and cf._valid_pin("0000")
    assert not cf._valid_pin("12ab56") and not cf._valid_pin("123")
    assert cf._valid_key("ab" * 32)
    assert not cf._valid_key("ab" * 31) and not cf._valid_key("zz" * 32)


def test_model_name():
    assert model_name("xiaomi.scooter.elite") == "Xiaomi Electric Scooter Elite"
    assert model_name("xiaomi.scooter.other") == "xiaomi.scooter.other"
    assert model_name(None) == SUPPORTED_MODELS["xiaomi.scooter.elite"]


# ------------------------------------------------------------------ translations
def _keys(d, prefix=""):
    out = set()
    for k, v in d.items():
        out.add(prefix + k)
        if isinstance(v, dict):
            out |= _keys(v, prefix + k + ".")
    return out


def test_translations_complete():
    strings = json.loads((CC / "strings.json").read_text(encoding="utf-8"))
    for lang in ("en", "sk"):
        tr = json.loads((CC / "translations" / f"{lang}.json").read_text(encoding="utf-8"))
        assert _keys(tr) == _keys(strings), lang
    names = strings["entity"]["sensor"]
    for key in [*SENSORS, *DIS_PROPS, "last_ride_km", "last_ride_duration_s", "rides_count"]:
        assert key in names, key
