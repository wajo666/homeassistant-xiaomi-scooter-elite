"""Xiaomi mi-account cloud client: login link (QR / long polling) + bluetooth key fetch.

Synchronous (requests); call from the executor. The signed RC4 API calls follow
the well-known Xiaomi-cloud-tokens-extractor flow
(https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor). No password
is ever handled: the user approves a login link on a device that is already
signed in to Xiaomi.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import time

import requests


class XiaomiCloudError(Exception):
    pass


def rc4(key: bytes, data: bytes, drop: int = 0) -> bytes:
    """RC4 (optionally dropping the first `drop` keystream bytes)."""
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for n in range(drop + len(data)):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        if n >= drop:
            out.append(data[n - drop] ^ s[(s[i] + s[j]) & 0xFF])
    return bytes(out)


_ACC = "https://account.xiaomi.com"


class XiaomiCloud:
    def __init__(self) -> None:
        self._s = requests.Session()
        self._agent = self._gen_agent()
        self.ssecurity = None
        self.user_id = None
        self.service_token = None
        self._lp_url = None
        self.login_url = None

    @staticmethod
    def _gen_agent() -> str:
        ident = "".join(chr(random.randint(65, 69)) for _ in range(13))
        rnd = "".join(chr(random.randint(97, 122)) for _ in range(18))
        return f"{rnd}-{ident} APP/com.xiaomi.mihome APPV/10.5.201"

    @staticmethod
    def api_url(region: str) -> str:
        return "https://" + ("" if region == "cn" else region + ".") + "api.io.mi.com/app"

    @staticmethod
    def _to_json(text: str):
        return json.loads(text.replace("&&&START&&&", ""))

    # ---- QR / long-polling login (no password typed into HA) ----
    def start_qr_login(self) -> str:
        """Begin QR login; returns a URL the user opens on a device signed in to Xiaomi."""
        data = {
            "_qrsize": "480", "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
            "callback": "https://sts.api.io.mi.com/sts", "_hasLogo": "false",
            "sid": "xiaomiio", "serviceParam": "", "_locale": "en_GB",
            "_dc": str(int(time.time() * 1000)),
        }
        r = self._s.get(_ACC + "/longPolling/loginUrl", params=data,
                        headers={"User-Agent": self._agent})
        jr = self._to_json(r.text)
        if "loginUrl" not in jr:
            raise XiaomiCloudError("could not start QR login")
        self._lp_url = jr["lp"]
        self.login_url = jr["loginUrl"]
        return self.login_url

    def poll_qr(self, timeout: int = 25) -> bool:
        """Poll once; True when the login link has been approved and tokens obtained."""
        if not self._lp_url:
            raise XiaomiCloudError("QR login not started")
        try:
            r = self._s.get(self._lp_url, timeout=timeout)
        except requests.exceptions.Timeout:
            return False
        if r.status_code != 200:
            return False
        jr = self._to_json(r.text)
        if "ssecurity" not in jr:
            return False
        self.ssecurity = jr["ssecurity"]
        self.user_id = jr.get("userId")
        loc = jr.get("location")
        if loc:
            r2 = self._s.get(loc, headers={"User-Agent": self._agent})
            self.service_token = r2.cookies.get("serviceToken")
        return bool(self.service_token)

    # ---- signed RC4 API ----
    def _signed_nonce(self, nonce: str) -> str:
        h = hashlib.sha256(base64.b64decode(self.ssecurity) + base64.b64decode(nonce))
        return base64.b64encode(h.digest()).decode()

    @staticmethod
    def _enc_sig(url: str, method: str, sn: str, params: dict) -> str:
        parts = [method.upper(), url.split("com")[1].replace("/app/", "/")]
        parts += [f"{k}={v}" for k, v in params.items()]
        parts.append(sn)
        return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()

    @staticmethod
    def _rc4(pwd: str, payload: str) -> str:
        return base64.b64encode(rc4(base64.b64decode(pwd), payload.encode(), drop=1024)).decode()

    @staticmethod
    def _rc4_dec(pwd: str, payload: str) -> bytes:
        return rc4(base64.b64decode(pwd), base64.b64decode(payload), drop=1024)

    def _call(self, region: str, path: str, data: dict):
        url = self.api_url(region) + path
        nonce = base64.b64encode(os.urandom(8) + int(time.time() / 60).to_bytes(4, "big")).decode()
        sn = self._signed_nonce(nonce)
        params = {"data": json.dumps(data, separators=(",", ":"))}
        params["rc4_hash__"] = self._enc_sig(url, "POST", sn, params)
        for k, v in params.items():
            params[k] = self._rc4(sn, v)
        params.update({"signature": self._enc_sig(url, "POST", sn, params),
                       "ssecurity": self.ssecurity, "_nonce": nonce})
        headers = {
            "User-Agent": self._agent, "Content-Type": "application/x-www-form-urlencoded",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2", "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            "Accept-Encoding": "identity",
        }
        cookies = {"userId": str(self.user_id), "serviceToken": str(self.service_token),
                   "yetAnotherServiceToken": str(self.service_token), "locale": "en_GB"}
        r = self._s.post(url, headers=headers, cookies=cookies, params=params)
        if r.status_code != 200:
            raise XiaomiCloudError(f"api {path} http {r.status_code}")
        return json.loads(self._rc4_dec(self._signed_nonce(params["_nonce"]), r.text))

    def get_scooters(self, region: str) -> list[dict]:
        res = self._call(region, "/home/device_list", {"getVirtualModel": True, "getHuamiDevices": 0})
        out = []
        for d in (res.get("result") or {}).get("list", []):
            if str(d.get("model", "")).startswith("xiaomi.scooter"):
                out.append({"did": d["did"], "name": d.get("name"), "mac": d.get("mac"),
                            "model": d.get("model")})
        return out

    def get_bluetooth_key(self, region: str, did: str) -> str:
        res = self._call(region, "/share/askbluetoothkey", {"type": "own", "did": str(did), "keyid": 0})
        if not res or res.get("code") != 0 or "result" not in res:
            raise XiaomiCloudError(f"askbluetoothkey failed: {res}")
        key = res["result"].get("key")
        if not key:
            raise XiaomiCloudError("no bluetooth key in response")
        return key
