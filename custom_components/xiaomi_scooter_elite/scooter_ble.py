"""BLE auth + MIoT read for Xiaomi Scooter Elite (t2336 'P4' securitychip protocol).

Reverse-engineered and verified live. Works on an already-connected BleakClient
(the coordinator connects via bleak_retry_connector so it routes through ESPHome
BT proxies).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import struct
import zlib

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


_LOGGER = logging.getLogger(__name__)


def _u(x: int) -> str:
    return f"0000{x:04x}-0000-1000-8000-00805f9b34fb"


CTRL, LOGIN, SPEC_W, SPEC_N, MCU = 0x10, 0x16, 0x1a, 0x1b, 0x1c
LTMK_IV = bytes.fromhex("7aa4c68c590d4031b980d98b41023800")
SALT, INFO = b"smartcfg-login-salt", b"smartcfg-login-info"
CCM_NONCE = bytes(range(16, 28))


def ltmk_from(enc_hex: str, pin: str) -> bytes:
    """Decrypt the 32-byte LTMK from the PIN-encrypted cloud key."""
    dec = Cipher(
        algorithms.AES(hashlib.md5(pin.encode()).digest()),
        modes.CBC(LTMK_IV),
        backend=default_backend(),
    ).decryptor()
    return dec.update(bytes.fromhex(enc_hex)) + dec.finalize()


class _Bus:
    def __init__(self) -> None:
        self.q: dict[int, asyncio.Queue] = {}

    def cb(self, ch: int):
        self.q.setdefault(ch, asyncio.Queue())

        def _f(_h, data: bytearray) -> None:
            _LOGGER.debug("notify 0x%02x: %s", ch, bytes(data).hex())
            self.q[ch].put_nowait(bytes(data))

        return _f

    async def get(self, ch: int, t: float = 3.0):
        self.q.setdefault(ch, asyncio.Queue())
        try:
            return await asyncio.wait_for(self.q[ch].get(), t)
        except asyncio.TimeoutError:
            return None

    def drain(self, ch: int) -> None:
        self.q.setdefault(ch, asyncio.Queue())
        while not self.q[ch].empty():
            self.q[ch].get_nowait()


async def _send_typed(client, bus: _Bus, typ: int, payload: bytes) -> None:
    bus.drain(LOGIN)
    await client.write_gatt_char(_u(LOGIN), bytes([0, 0, 0, typ, 1, 0]), response=False)
    await bus.get(LOGIN, 4)
    await client.write_gatt_char(_u(LOGIN), b"\x01\x00" + payload, response=False)
    await bus.get(LOGIN, 4)


async def _recv_typed(client, bus: _Bus) -> bytes | None:
    hdr = await bus.get(LOGIN, 5)
    if not hdr:
        return None
    if hdr[:3] == b"\x00\x00\x00":
        n = struct.unpack("<H", hdr[4:6])[0]
        await client.write_gatt_char(_u(LOGIN), b"\x00\x00\x01\x01", response=False)
        parts: dict[int, bytes] = {}
        while len(parts) < n:
            fr = await bus.get(LOGIN, 4)
            if not fr:
                break
            parts[struct.unpack("<H", fr[:2])[0]] = fr[2:]
        await client.write_gatt_char(_u(LOGIN), b"\x00\x00\x01\x00", response=False)
        return b"".join(parts[k] for k in sorted(parts))
    if hdr[:3] == b"\x00\x00\x02":
        await client.write_gatt_char(_u(LOGIN), b"\x00\x00\x03\x00", response=False)
        return hdr[4:]
    return hdr


def _spec_header(total: int, tid: int, op: int) -> bytes:
    lf = (total | 0x2000) & 0xFFFF
    return bytes([lf & 0xFF, lf >> 8, tid & 0xFF, tid >> 8, op, 1])


class ScooterSession:
    """One BLE session: notify setup, login, read properties."""

    def __init__(self, client, ltmk: bytes) -> None:
        self.c = client
        self.ltmk = ltmk
        self.bus = _Bus()
        self.keys: dict | None = None

    async def login(self) -> bool:
        for ch in (SPEC_N, SPEC_W, MCU, LOGIN, CTRL):
            await self.c.start_notify(_u(ch), self.bus.cb(ch))
        for cmd in ("00", "01", "080100", "080111", "03"):
            await self.c.write_gatt_char(_u(MCU), bytes.fromhex(cmd), response=False)
            await self.bus.get(MCU, 1)
        await self.c.write_gatt_char(_u(CTRL), b"\xa4", response=False)
        for _ in range(2):
            m = await self.bus.get(LOGIN, 2)
            if m and m[:3] == b"\x00\x00\x04":
                await self.c.write_gatt_char(_u(LOGIN), b"\x00\x00\x05" + m[3:], response=False)
            else:
                break
        await asyncio.sleep(0.6)
        self.bus.drain(LOGIN)
        priv = ec.generate_private_key(ec.SECP256R1(), default_backend())
        pub = priv.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )[1:]
        await self.c.write_gatt_char(_u(CTRL), bytes.fromhex("20000000"), response=False)
        await _send_typed(self.c, self.bus, 3, pub)
        remote = await _recv_typed(self.c, self.bus)
        if not remote or len(remote) < 64:
            return False
        remote = remote[:64]
        shared = priv.exchange(
            ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + remote)
        )
        derived = HKDF(
            algorithm=hashes.SHA256(), length=64, salt=SALT, info=INFO, backend=default_backend()
        ).derive(shared + self.ltmk)
        self.keys = {
            "dev": derived[0:16], "app": derived[16:32],
            "div": derived[32:36], "aiv": derived[36:40], "ctr": 0,
        }
        crc = (zlib.crc32(remote) & 0xFFFFFFFF).to_bytes(4, "little")
        proof = AESCCM(self.keys["app"], tag_length=4).encrypt(CCM_NONCE, crc, None)
        await _send_typed(self.c, self.bus, 5, proof)
        r = await self.bus.get(CTRL, 4)
        if not r or r[0] != 0x21:
            self.keys = None
            return False
        # MCU gate
        await self.c.write_gatt_char(_u(MCU), b"\x00\x00", response=False)
        await self.bus.get(MCU, 1)
        await self.c.write_gatt_char(_u(MCU), b"\x01\x00", response=False)
        await self.bus.get(MCU, 1)
        await asyncio.sleep(0.3)
        return True

    def _dec(self, data: bytes) -> bytes:
        ctr = struct.unpack("<H", data[:2])[0]
        nonce = self.keys["div"] + bytes(4) + ctr.to_bytes(4, "little")
        return AESCCM(self.keys["dev"], tag_length=4).decrypt(nonce, data[2:], None)

    async def _recv_spec(self, m: bytes) -> bytes | None:
        """Acknowledge one spec frame from the scooter and return its payload.

        Single frame: "00 00 02 xx" + payload, acked with "00 00 03 00".
        Multi frame: "00 00 00 xx" + u16 count, then numbered parts.
        """
        if m[:3] == b"\x00\x00\x02":
            await self.c.write_gatt_char(_u(SPEC_N), b"\x00\x00\x03\x00", response=False)
            return m[4:]
        if m[:3] == b"\x00\x00\x00":
            n = struct.unpack("<H", m[4:6])[0]
            await self.c.write_gatt_char(_u(SPEC_W), b"\x00\x00\x01\x01", response=False)
            parts: dict[int, bytes] = {}
            while len(parts) < n:
                fr = await self.bus.get(SPEC_N, 2)
                if not fr:
                    break
                parts[struct.unpack("<H", fr[:2])[0]] = fr[2:]
            await self.c.write_gatt_char(_u(SPEC_W), b"\x00\x00\x01\x00", response=False)
            return b"".join(parts[k] for k in sorted(parts))
        return None

    async def _ack_pending(self) -> None:
        """Acknowledge and drop spec frames that arrived unasked."""
        q = self.bus.q.setdefault(SPEC_N, asyncio.Queue())
        while not q.empty():
            m = q.get_nowait()
            if await self._recv_spec(m) is not None:
                _LOGGER.debug("acked unsolicited spec frame %s", m[:6].hex())

    async def get(self, siid: int, piid: int, tid: int):
        keys = self.keys
        body = bytes([siid, piid & 0xFF, piid >> 8])
        frame = _spec_header(6 + len(body), tid, 2) + body
        nonce = keys["aiv"] + bytes(4) + keys["ctr"].to_bytes(4, "little")
        ct = AESCCM(keys["app"], tag_length=4).encrypt(nonce, frame, None)
        payload = struct.pack("<H", keys["ctr"] & 0xFFFF) + ct
        keys["ctr"] += 1
        # An unsolicited frame the scooter sent earlier (it sometimes pushes
        # one right after login) must be acknowledged, or it keeps waiting
        # for that ack and never answers our requests.
        await self._ack_pending()
        self.bus.drain(SPEC_W)
        await self.c.write_gatt_char(_u(SPEC_W), bytes([0, 0, 0, 0, 1, 0]), response=False)
        end = asyncio.get_event_loop().time() + 2
        while asyncio.get_event_loop().time() < end:
            m = await self.bus.get(SPEC_W, 1)
            if m and m[:4] == b"\x00\x00\x01\x01":
                break
        await self.c.write_gatt_char(_u(SPEC_W), b"\x01\x00" + payload, response=False)
        end = asyncio.get_event_loop().time() + 3
        while asyncio.get_event_loop().time() < end:
            m = await self.bus.get(SPEC_N, 1)
            if not m:
                continue
            data = await self._recv_spec(m)
            if not data:
                continue
            try:
                pt = self._dec(data)
            except Exception:  # noqa: BLE001
                continue
            if len(pt) >= 13 and pt[4] == 3:
                status = pt[9] | (pt[10] << 8)
                if status != 0:
                    return None
                tl = pt[11] | (pt[12] << 8)
                typ, vlen = (tl >> 12) & 0xF, tl & 0xFFF
                return typ, pt[13:13 + vlen]
        return None


def _conv(kind: str, raw: bytes):
    if raw is None:
        return None
    if kind == "f" and len(raw) == 4:
        return round(struct.unpack("<f", raw)[0], 2)
    if kind == "i8":
        return int.from_bytes(raw, "little", signed=True)
    if kind == "i32":
        return int.from_bytes(raw, "little", signed=True)
    if kind == "ah100":
        return round(int.from_bytes(raw, "little") / 100, 2)
    if kind == "str":
        return raw.decode("ascii", "ignore").strip("\x00 ").strip()
    if kind == "ts":
        return int.from_bytes(raw, "little")  # unix seconds
    return int.from_bytes(raw, "little")


def decode_rides(raw: bytes) -> list[dict]:
    """Decode the ride-history blob: ASCII-hex text, 8 hex chars per record
    (4 bytes big-endian = duration_s u16, distance_m u16)."""
    if not raw:
        return []
    txt = raw.decode("ascii", "ignore").strip()
    rides = []
    for i in range(0, len(txt) - 7, 8):
        grp = txt[i:i + 8]
        try:
            dur = int(grp[:4], 16)
            dist = int(grp[4:], 16)
        except ValueError:
            continue
        rides.append({"duration_s": dur, "distance_m": dist})
    return rides


async def read_dis(client, dis_props: dict) -> dict:
    """Read plain readable GATT characteristics (e.g. firmware at 0x0004)."""
    out: dict = {}
    for key, (uuid, *_rest) in dis_props.items():
        try:
            raw = await client.read_gatt_char(_u(uuid))
        except Exception:  # noqa: BLE001
            continue
        txt = bytes(raw).decode("utf-8", "ignore").strip("\x00 ").strip()
        if txt:
            out[key] = txt
    return out


async def read_all(client, ltmk: bytes, sensors: dict) -> dict:
    """Log in and read every sensor in `sensors`, plus the ride-history blob
    and the standard Device Information Service strings.

    Returns {key: value}, with the decoded ride list under "_rides".
    """
    from .const import DIS_PROPS, RIDE_PIID, RIDE_SIID

    out: dict = {}

    sess = ScooterSession(client, ltmk)
    if not await sess.login():
        raise RuntimeError("scooter login failed (wrong PIN/key, or not this scooter)")
    _LOGGER.debug("login ok via %s", getattr(client, "_backend", client))
    tid = 1
    for key, spec in sensors.items():
        siid, piid, kind = spec[0], spec[1], spec[2]
        r = await sess.get(siid, piid, tid)
        _LOGGER.debug("get %s (%s,%s) -> %s", key, siid, piid, r)
        if tid == 1 and r is None:
            # No answer to the first property: the scooter is not serving
            # reads right now. Give up at once instead of holding the link
            # (blinking BT icon) for a timeout on every property.
            raise RuntimeError("scooter does not answer property reads")
        tid += 1
        if r:
            out[key] = _conv(kind, r[1])
    # Ride-history blob.
    r = await sess.get(RIDE_SIID, RIDE_PIID, tid)
    if r:
        out["_rides"] = decode_rides(r[1])
    # Plain-GATT firmware read, after the MiOT session so it can't disturb login.
    out.update(await read_dis(client, DIS_PROPS))
    return out
