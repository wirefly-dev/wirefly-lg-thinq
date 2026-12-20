"""LG air conditioner against a fake ThinQ server (httpx MockTransport)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from wirefly.testing import NodeHarness

import lg_thinq_nodes
from lg_thinq_nodes import LgAirConditioner, commands, homekit, region, summary

DEVICES = [
    {"deviceId": "fridge-1", "deviceInfo": {"deviceType": "DEVICE_REFRIGERATOR", "alias": "Fridge"}},
    {"deviceId": "ac-1", "deviceInfo": {"deviceType": "DEVICE_AIR_CONDITIONER", "alias": "Bedroom"}},
    {"deviceId": "ac-2", "deviceInfo": {"deviceType": "DEVICE_AIR_CONDITIONER", "alias": "Office"}},
]


def status(power: str = "POWER_ON", mode: str = "HEAT", target: float = 21, current: float = 19.5) -> dict:
    return {
        "operation": {"airConOperationMode": power},
        "airConJobMode": {"currentJobMode": mode},
        "temperature": {"targetTemperature": target, "currentTemperature": current, "unit": "C"},
        "airQualitySensor": {"humidity": 45},
        "airFlow": {"windStrength": "AUTO", "windStep": 3},
        "runState": {"currentState": "NORMAL"},
    }


class Fake:
    """LG's server: the devices, a status per device, and the requests it got."""

    def __init__(self, st: dict | None = None) -> None:
        self.status = {"ac-1": st or status(), "ac-2": status(mode="COOL", target=24)}
        self.seen: list[httpx.Request] = []
        self.fail: tuple[int, dict] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.fail:
            return httpx.Response(self.fail[0], json=self.fail[1])
        path = request.url.path
        if path == "/devices":
            return httpx.Response(200, json={"messageId": "m", "response": DEVICES})
        if path.endswith("/status"):
            return httpx.Response(200, json={"response": self.status[path.split("/")[2]]})
        if path.endswith("/control"):
            return httpx.Response(200, json={"response": {}})
        return httpx.Response(404, json={"error": {"code": "1404", "message": "Not found"}})

    @property
    def controls(self) -> list[dict]:
        return [json.loads(r.content) for r in self.seen if r.url.path.endswith("/control")]


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(lg_thinq_nodes, "SETTLE", 0)


async def started(fake: Fake, **config: Any) -> NodeHarness:
    h = NodeHarness(LgAirConditioner, {"token": "pat", "poll": 0, **config})
    await h.start()
    http = h.node._http
    await http.aclose()
    h.node._http = httpx.AsyncClient(base_url=http.base_url, headers=http.headers, transport=httpx.MockTransport(fake))
    return h


# ---- orders ----


def test_commands_of_an_order() -> None:
    assert commands("off") == [{"operation": {"airConOperationMode": "POWER_OFF"}}]
    assert commands({"mode": "off"}) == [{"operation": {"airConOperationMode": "POWER_OFF"}}]
    assert commands("heat") == [
        {"operation": {"airConOperationMode": "POWER_ON"}},
        {"airConJobMode": {"currentJobMode": "HEAT"}},
    ]
    assert commands({"mode": "cool", "target": 22.5})[-1] == {
        "temperature": {"coolTargetTemperature": 22.5, "unit": "C"}
    }
    assert commands({"target": 21.0}) == [{"temperature": {"targetTemperature": 21, "unit": "C"}}]
    assert commands({"mode": "dry"})[-1] == {"airConJobMode": {"currentJobMode": "AIR_DRY"}}
    assert commands({"wind": "high"}) == [{"airFlow": {"windStrength": "HIGH"}}]
    assert commands({"wind": "nature"}) == [{"airFlow": {"windStrengthDetail": "NATURE"}}]
    assert commands({"wind": 4}) == [{"airFlow": {"windStep": 4}}]
    assert commands({"display": False}) == [{"display": {"light": "OFF"}}]
    assert commands({"power": True}) == [{"operation": {"airConOperationMode": "POWER_ON"}}]
    assert commands({}) == []


@pytest.mark.parametrize(
    ("order", "error"),
    [
        ({"mode": "turbo"}, "mode: off, heat"),
        ({"target": 15}, "16 to 30"),
        ({"target": 21.3}, "steps of 0.5"),
        ({"target": "21"}, "16 to 30"),
        ({"target": True}, "16 to 30"),
        ({"mode": "fan", "target": 20}, "no target temperature in fan mode"),
        ({"wind": 6}, "wind: auto"),
        ({"wind": True}, "wind: auto"),
        ({"power": "maybe"}, "power: true"),
        ({"power": "off", "mode": "heat"}, "power off and a mode"),
        ({"current": 20}, "unknown setting 'current'"),
        ([1, 2], "an order is an object"),
        ("turbo", "mode: off"),
    ],
)
def test_a_wrong_order_is_a_value_error(order: Any, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        commands(order)


def test_region_of_a_country() -> None:
    assert (region("FR"), region("US"), region("KR"), region("ZZ")) == ("eic", "aic", "kic", "eic")


def test_summary_and_homekit() -> None:
    s = summary("Bedroom", status())
    assert s == {
        "name": "Bedroom",
        "power": True,
        "mode": "heat",
        "target": 21,
        "current": 19.5,
        "humidity": 45,
        "wind": "auto",
        "wind_step": 3,
        "state": "NORMAL",
    }
    assert homekit(s) == {"current": 19.5, "target": 21, "mode": "heat"}
    assert homekit(summary("x", status(power="POWER_OFF")))["mode"] == "off"
    assert "mode" not in homekit(summary("x", status(mode="AIR_DRY")))
    assert summary("x", status(mode="AIR_DRY"))["mode"] == "dry"
    assert summary("x", {}) == {k: None for k in s} | {"name": "x", "power": False, "mode": ""}


def test_config_is_checked() -> None:
    assert LgAirConditioner.Config.model_validate({"country": " fr "}).country == "FR"
    for bad in ({"country": "FRA"}, {"base_url": "ftp://x"}, {"poll": -1}):
        with pytest.raises(ValidationError):
            LgAirConditioner.Config.model_validate(bad)


# ---- the node ----


async def test_an_order_is_sent_then_the_state() -> None:
    fake = Fake()
    h = await started(fake)
    await h.input({"payload": {"mode": "heat", "target": 21.5}})
    assert fake.controls == [
        {"operation": {"airConOperationMode": "POWER_ON"}},
        {"airConJobMode": {"currentJobMode": "HEAT"}},
        {"temperature": {"heatTargetTemperature": 21.5, "unit": "C"}},
    ]
    control = next(r for r in fake.seen if r.url.path.endswith("/control"))
    assert control.url.path == "/devices/ac-1/control"
    assert control.headers["x-conditional-control"] == "true"
    assert control.headers["authorization"] == "Bearer pat"
    assert control.headers["x-country"] == "FR"
    assert control.headers["x-api-key"] == lg_thinq_nodes.API_KEY
    assert control.headers["x-client-id"].startswith("wirefly-")
    assert len(control.headers["x-message-id"]) == 22
    assert [o for o, _ in h.sent] == [0, 1]
    state, kit = (m for _, m in h.sent)
    assert state["payload"]["mode"] == "heat" and state["topic"] == "Bedroom"
    assert state["thinq"]["airFlow"]["windStep"] == 3
    assert kit["payload"] == {"current": 19.5, "target": 21, "mode": "heat"}
    assert h.status == {"color": "green", "text": "heat → 21 °C · room 19.5 °C"}
    await h.stop()


async def test_anything_else_reads_the_state() -> None:
    fake = Fake(status(power="POWER_OFF"))
    h = await started(fake)
    await h.input({"payload": None})
    await h.input({"payload": 1700000000})
    assert fake.controls == []
    assert len(h.sent) == 4
    assert h.status["text"] == "off · room 19.5 °C"
    await h.stop()


async def test_the_device_by_name_and_once() -> None:
    fake = Fake()
    h = await started(fake, device="Office")
    await h.input({"payload": "off"})
    await h.input({"payload": "off"})
    assert [r.url.path for r in fake.seen].count("/devices") == 1
    assert {r.url.path for r in fake.seen if r.method == "POST"} == {"/devices/ac-2/control"}
    await h.stop()


async def test_no_such_device() -> None:
    h = await started(Fake(), device="Kitchen")
    with pytest.raises(lg_thinq_nodes.ThinQError, match="no device 'Kitchen'"):
        await h.input({"payload": None})
    await h.stop()


async def test_lg_refuses() -> None:
    fake = Fake()
    fake.fail = (401, {"error": {"code": "1218", "message": "Invalid token"}})
    h = await started(fake)
    with pytest.raises(lg_thinq_nodes.ThinQError, match=r"LG ThinQ 401: Invalid token \(1218\)"):
        await h.input({"payload": "on"})
    await h.stop()


async def test_no_token_and_a_server_out_of_reach() -> None:
    h = await started(Fake(), token=" ")
    with pytest.raises(PermissionError, match="no ThinQ token"):
        await h.input({"payload": None})
    await h.stop()
    h = NodeHarness(LgAirConditioner, {"token": "pat", "poll": 0, "base_url": "http://127.0.0.1:9"})
    await h.start()
    with pytest.raises(ConnectionError, match="cannot reach http://127.0.0.1:9"):
        await h.input({"payload": None})
    await h.stop()


async def test_a_bad_order_sends_nothing() -> None:
    fake = Fake()
    h = await started(fake)
    with pytest.raises(ValueError, match="16 to 30"):
        await h.input({"payload": {"mode": "heat", "target": 40}})
    assert fake.seen == []
    await h.stop()


async def test_polling_sends_changes_only() -> None:
    fake = Fake()
    h = NodeHarness(LgAirConditioner, {"token": "pat", "poll": 0.05})
    transport = httpx.MockTransport(fake)
    real = httpx.AsyncClient
    try:
        httpx.AsyncClient = lambda **kw: real(transport=transport, **kw)  # type: ignore[misc]
        await h.start()
    finally:
        httpx.AsyncClient = real  # type: ignore[misc]
    await h.wait(0.2)
    assert len(h.sent) == 2
    fake.status["ac-1"] = status(target=23)
    await h.wait(0.2)
    assert [m["payload"]["target"] for o, m in h.sent if o == 0] == [21, 23]
    fake.fail = (503, {})
    await h.wait(0.2)
    assert h.status["text"].startswith("LG ThinQ 503")
    await h.stop()


async def test_server_of_the_country() -> None:
    h = NodeHarness(LgAirConditioner, {"country": "us", "poll": 0})
    await h.start()
    assert str(h.node._http.base_url) == "https://api-aic.lgthinq.com"
    await h.stop()
