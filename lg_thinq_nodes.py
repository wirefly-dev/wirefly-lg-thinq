"""LG ThinQ: drive an LG air conditioner through LG's ThinQ Connect API, and follow its state."""

from __future__ import annotations

import asyncio
import base64
import uuid
from typing import Any, ClassVar

import httpx
from pydantic import field_validator
from wirefly.node import Field, Msg, Node, SendFn

# ThinQ Connect's public key (the same in every client, LG's own SDK included): the token says who you are
API_KEY = "v6GFvkweNo7DK7yD3ylIZ9w52aKBU0eJ7wLXkSR3"
# the API server of a country: Asia-Pacific (kic), the Americas (aic), the rest (eic)
KIC = set("AU BD CN HK ID IN JP KH KR LA LK MM MY NP NZ PH SG TH TW VN".split())  # noqa: SIM905 - one line per region
AIC = set("AG AR AW BB BO BR BS BZ CA CL CO CR CU DM DO EC GD GT GY HN HT JM KN LC MX NI PA PE PR PY SR SV TT US UY VC VE".split())  # noqa: SIM905  # fmt: skip
MODES = {"heat": "HEAT", "cool": "COOL", "auto": "AUTO", "fan": "FAN", "dry": "AIR_DRY"}
TARGET_KEYS = {"HEAT": "heatTargetTemperature", "COOL": "coolTargetTemperature", "AUTO": "autoTargetTemperature"}
WINDS = {"auto": "AUTO", "low": "LOW", "mid": "MID", "high": "HIGH"}
SETTLE = 2.0  # seconds before LG's cloud shows what a command changed


def region(country: str) -> str:
    return "kic" if country in KIC else "aic" if country in AIC else "eic"


def _on(value: Any, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if value in ("on", "off"):
        return value == "on"
    raise ValueError(f"{key}: true, false, 'on' or 'off', got {value!r}")


def commands(order: Any) -> list[dict[str, Any]]:
    """The ThinQ control requests of an order: {"mode": "heat", "target": 21}, "off"… (one setting each)."""
    if isinstance(order, str):
        order = {"power": order} if order in ("on", "off") else {"mode": order}
    if not isinstance(order, dict):
        raise ValueError(f"an order is an object such as {{'mode': 'heat', 'target': 21}}, got {order!r}")  # noqa: TRY004 - Wirefly: TypeError means a bug
    unknown = set(order) - {"power", "mode", "target", "wind", "display"}
    if unknown:
        raise ValueError(f"unknown setting {min(unknown)!r}: power, mode, target, wind or display")
    out: list[dict[str, Any]] = []
    mode = order.get("mode")
    power = _on(order["power"], "power") if "power" in order else None
    if mode == "off":
        power, mode = False, None
    elif mode is not None:
        if mode not in MODES:
            raise ValueError(f"mode: off, {', '.join(MODES)}, got {mode!r}")
        if power is False:
            raise ValueError("power off and a mode in the same order")
        power, mode = True, MODES[mode]
    if power is not None:
        out.append({"operation": {"airConOperationMode": "POWER_ON" if power else "POWER_OFF"}})
    if mode:
        out.append({"airConJobMode": {"currentJobMode": mode}})
    if "target" in order:
        t = order["target"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not 16 <= t <= 30 or t * 2 != int(t * 2):
            raise ValueError(f"target: 16 to 30 °C, in steps of 0.5, got {t!r}")
        if mode is not None and mode not in TARGET_KEYS:
            raise ValueError(f"no target temperature in {order['mode']} mode")
        key = TARGET_KEYS.get(mode or "", "targetTemperature")
        out.append({"temperature": {key: int(t) if float(t).is_integer() else t, "unit": "C"}})
    if "wind" in order:
        w = order["wind"]
        if w in WINDS:
            out.append({"airFlow": {"windStrength": WINDS[w]}})
        elif w == "nature":
            out.append({"airFlow": {"windStrengthDetail": "NATURE"}})
        elif isinstance(w, int) and not isinstance(w, bool) and 1 <= w <= 5:
            out.append({"airFlow": {"windStep": w}})
        else:
            raise ValueError(f"wind: auto, low, mid, high, nature or a step from 1 to 5, got {w!r}")
    if "display" in order:
        out.append({"display": {"light": "ON" if _on(order["display"], "display") else "OFF"}})
    return out


def summary(alias: str, st: dict[str, Any]) -> dict[str, Any]:
    """The state of the unit from its ThinQ status."""
    temp, wind = st.get("temperature", {}), st.get("airFlow", {})
    mode = st.get("airConJobMode", {}).get("currentJobMode", "")
    return {
        "name": alias,
        "power": st.get("operation", {}).get("airConOperationMode") == "POWER_ON",
        "mode": {v: k for k, v in MODES.items()}.get(mode, mode.lower()),
        "target": temp.get("targetTemperature"),
        "current": temp.get("currentTemperature"),
        "humidity": st.get("airQualitySensor", {}).get("humidity"),
        "wind": str(wind.get("windStrength", "")).lower() or None,
        "wind_step": wind.get("windStep"),
        "state": st.get("runState", {}).get("currentState"),
    }


def homekit(s: dict[str, Any]) -> dict[str, Any]:
    """What a HomeKit thermostat takes: current, target, and the mode when HomeKit has it (not fan or dry)."""
    out = {k: s[k] for k in ("current", "target") if isinstance(s[k], (int, float))}
    if not s["power"]:
        out["mode"] = "off"
    elif s["mode"] in ("heat", "cool", "auto"):
        out["mode"] = s["mode"]
    return out


class ThinQError(Exception):
    pass


class LgAirConditioner(Node):
    """Drives an LG air conditioner through LG ThinQ, and sends its state.

    Needs a personal access token: sign in at https://connect-pat.lgthinq.com with your LG account, create a
    token with the device rights, and keep it in an **Env** node (a secret row) or `${THINQ_PAT}`.

    ### Inputs
    - `payload` — an order, as an object of one or more settings:
      - `power` — `true` / `false` (or `"on"` / `"off"`).
      - `mode` — `off`, `heat`, `cool`, `auto`, `fan` or `dry`. Any mode but `off` turns the unit on.
      - `target` — the target temperature in °C, 16 to 30 in steps of 0.5 (heat, cool and auto only).
      - `wind` — `auto`, `low`, `mid`, `high`, `nature`, or a step from `1` to `5`.
      - `display` — the light of the unit, `true` / `false`.

      A HomeKit thermostat's output (`{"mode": "heat"}`, `{"target": 21.5}`) is an order as it is.
      A text is a short order: `"on"`, `"off"`, or a mode (`"heat"`). Anything else (an Inject with no
      payload) reads the state.

    ### Outputs
    1. **State** — `payload` = `{"name", "power", "mode", "target", "current", "humidity", "wind",
       "wind_step", "state"}`; `msg.thinq` holds LG's full status.
    2. **HomeKit** — `payload` = `{"current", "target", "mode"}` for a HomeKit thermostat (no `mode` in fan
       or dry: HomeKit has none).

    Both are sent after each order (once the unit took it, about 2 s later), when the state is read, and
    when polling sees a change.

    ### Configuration
    - **Token** — the personal access token (see above).
    - **Country** — the two letters of your LG account's country, such as `FR` (it picks LG's server).
    - **Device** — the name given in the ThinQ app, or the device id. Empty: the first air conditioner of
      the account.
    - **Poll every** — seconds between two readings, 0 to read only on demand. Default 60.
    - **Base URL** — empty for LG's server; for tests, another server answering like it.

    ### Details
    - The status shows the state: `heat → 21 °C · room 19.5 °C`, grey when off.
    - A refused order (a token without the rights, a target out of range for the mode, a unit offline)
      goes to a Catch node; a failed poll turns the status red until a reading works again.
    """

    type = "lg-air-conditioner"
    label = "LG air conditioner"
    category = "home"
    icon = "air-vent"
    outputs = 2
    output_labels: ClassVar[list[str]] = ["state", "HomeKit"]

    class Config(Node.Config):
        token: str = Field(
            default="${THINQ_PAT}", title="Token", max_length=2000, json_schema_extra={"format": "password"}
        )
        country: str = Field(default="FR", title="Country", hint="two letters, such as FR")
        device: str = Field(default="", title="Device", hint="its name in the ThinQ app; empty for the first")
        poll: float = Field(default=60, ge=0, le=86400, title="Poll every", hint="seconds, 0 for never")
        base_url: str = Field(default="", title="Base URL", hint="empty for LG's server")

        @field_validator("country")
        @classmethod
        def _check_country(cls, v: str) -> str:
            v = v.strip().upper()
            if len(v) != 2 or not v.isalpha():
                raise ValueError("two letters, such as FR")
            return v

        @field_validator("base_url")
        @classmethod
        def _check_base_url(cls, v: str) -> str:
            v = v.strip().rstrip("/")
            if v and not v.startswith(("http://", "https://")):
                raise ValueError("an http:// or https:// address")
            return v

    async def on_start(self) -> None:
        c = self.config
        headers = {
            "Authorization": f"Bearer {c.token}",
            "x-country": c.country,
            # LG wants the same id from one client: one per node, stable across restarts
            "x-client-id": f"wirefly-{uuid.uuid5(uuid.NAMESPACE_URL, 'wirefly:' + self.id)}",
            "x-api-key": API_KEY,
            "x-service-phase": "OP",
        }
        url = c.base_url or f"https://api-{region(c.country)}.lgthinq.com"
        self._http = httpx.AsyncClient(base_url=url, headers=headers, timeout=30)
        self._device: tuple[str, str] | None = None
        self._last: dict[str, Any] | None = None
        if c.poll:
            self.create_task(self._poll())

    async def on_stop(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, body: Any = None) -> Any:
        if not self.config.token.strip():
            raise PermissionError("no ThinQ token: set Token (an Env node, or ${THINQ_PAT})")
        headers = {"x-message-id": base64.urlsafe_b64encode(uuid.uuid4().bytes).decode()[:-2]}
        if body is not None:
            headers["x-conditional-control"] = "true"
        try:
            r = await self._http.request(method, path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ConnectionError(f"cannot reach {self._http.base_url}: {exc}") from exc
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.is_error or not isinstance(data, dict) or "response" not in data:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            raise ThinQError(
                f"LG ThinQ {r.status_code}: {err.get('message') or r.reason_phrase} ({err.get('code', '-')})"
            )
        return data["response"]

    async def _find(self) -> tuple[str, str]:
        if self._device is None:
            want = self.config.device.strip()
            for d in await self._call("GET", "/devices"):
                info = d.get("deviceInfo", {})
                if (want and want in (d.get("deviceId"), info.get("alias"))) or (
                    not want and info.get("deviceType") == "DEVICE_AIR_CONDITIONER"
                ):
                    self._device = d["deviceId"], info.get("alias") or "air conditioner"
                    break
            else:
                raise ThinQError(
                    f"no device {want!r} on this account" if want else "no air conditioner on this account"
                )
        return self._device

    async def _read(self, send: SendFn, only_changed: bool = False) -> None:
        device, alias = await self._find()
        st = await self._call("GET", f"/devices/{device}/status")
        s = summary(alias, st)
        if s["power"]:
            target = (
                f" → {s['target']:g} °C" if s["mode"] in ("heat", "cool", "auto") and s["target"] is not None else ""
            )
            room = f" · room {s['current']:g} °C" if s["current"] is not None else ""
            self.status("green", f"{s['mode']}{target}{room}")
        else:
            self.status("grey", f"off · room {s['current']:g} °C" if s["current"] is not None else "off")
        if only_changed and s == self._last:
            return
        self._last = s
        await send([self.new_message(s, topic=alias, thinq=st), self.new_message(homekit(s), topic=alias)])

    async def _poll(self) -> None:
        while True:
            try:
                await self._read(self.send, only_changed=True)
            except (ThinQError, ConnectionError, PermissionError) as exc:
                self.status("red", str(exc)[:120])
            await asyncio.sleep(self.config.poll)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        payload = msg.get("payload")
        if isinstance(payload, dict) or payload in ("on", "off", *MODES):
            todo = commands(payload)
            device, _ = await self._find()
            for body in todo:
                await self._call("POST", f"/devices/{device}/control", body)
            if todo:
                await asyncio.sleep(SETTLE)
        await self._read(send)
