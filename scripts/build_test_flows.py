"""Writes examples/tests: the test flows of the pack, run in a real Wirefly (tests/test_flows.py).

No real air conditioner: HTTP-in nodes of the same Wirefly play LG's ThinQ server (a unit that takes orders
and shows them in its status), and the LG nodes are pointed at them. Each check is a small flow ending in a Function that gathers what
arrives and decides after SETTLE seconds, a Light on the Tests page, and a link to the Summary tab.

    uv run python scripts/build_test_flows.py
"""

from __future__ import annotations

import json
import shutil
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent / "examples" / "tests"
CHANNEL = "lg-thinq-tests-results"
BASE = "http://127.0.0.1:${WIREFLY_PORT:-1890}"  # the pytest sets WIREFLY_PORT, `wirefly run` too

TABS = {"ac": "Air conditioner"}


@dataclass
class Check:
    tab: str
    slug: str
    label: str
    nodes: list[dict[str, Any]]  # ids local to the check; a wire to "check" reaches the deciding Function
    verdict: str  # body of verdict(msgs) -> (ok, shown)


def n(id_: str, type_: str, x: int, dy: int, config: dict[str, Any] | None = None, to: list[str] | None = None) -> dict:
    return {"id": id_, "type": type_, "x": x, "y": dy, "config": config or {}, "wires": [to] if to is not None else []}


def inject(payload: Any, to: str, x: int = 0, dy: int = 0, id_: str = "in") -> dict:
    return n(
        id_,
        "inject",
        x,
        dy,
        {
            "name": "send",
            "once": True,
            "payload": payload if isinstance(payload, str) else json.dumps(payload),
        },
        [to],
    )


def fn(id_: str, code: str, to: list[str], x: int, dy: int = 0) -> dict:
    body = textwrap.indent(textwrap.dedent(code).strip(), "    ")
    return n(id_, "function", x, dy, {"name": id_, "code": f"def on_message(msg, send):\n{body}\n"}, to)


# the fake ThinQ server: three routes into a Function that keeps the unit's status, an HTTP response
FAKE_ANSWER = """\
st = globals().setdefault("ST", {  # not the context, which a restart keeps
    "operation": {"airConOperationMode": "POWER_ON"},
    "airConJobMode": {"currentJobMode": "HEAT"},
    "temperature": {"targetTemperature": 21, "currentTemperature": 19.5, "unit": "C"},
    "airFlow": {"windStrength": "AUTO", "windStep": 3},
})
req = msg["req"]
if req["headers"].get("authorization") != "Bearer good-token":
    msg["statusCode"] = 401
    msg["payload"] = {"error": {"code": "1218", "message": "Invalid token"}}
    return msg
if req["path"].endswith("/control"):
    for part, values in msg["payload"].items():
        values = dict(values)
        for key in ("heatTargetTemperature", "coolTargetTemperature", "autoTargetTemperature"):
            if key in values:
                values["targetTemperature"] = values.pop(key)
        st[part] = {**st.get(part, {}), **values}
    answer = {}
elif req["path"].endswith("/status"):
    answer = st
else:
    answer = [{"deviceId": "ac-1", "deviceInfo": {"deviceType": "DEVICE_AIR_CONDITIONER", "alias": "Bedroom"}}]
msg["payload"] = {"messageId": "test", "response": answer}
return msg"""


def fake(name: str, dy: int = 120) -> tuple[dict[str, str], list[dict]]:
    """The LG settings and the fake server of a check (routes of its own)."""
    root = f"/fake-{name}"
    routes = [("GET", "/devices"), ("GET", "/devices/ac-1/status"), ("POST", "/devices/ac-1/control")]
    return {"token": "good-token", "base_url": BASE + root}, [
        *(
            n(f"ep{i}", "http-in", 230, dy + 60 * i, {"method": m, "url": root + p}, ["answer"])
            for i, (m, p) in enumerate(routes)
        ),
        fn("answer", FAKE_ANSWER, ["resp"], 460, dy + 60),
        n("resp", "http-response", 690, dy + 60, {}, None),
    ]


def lg(to: list[str], **config: Any) -> dict:
    node = n("lg", "lg-air-conditioner", 230, 0, {"name": "LG", "poll": 0, **config})
    node["wires"] = [to, to]
    return node


def caught(payload: Any, **config: Any) -> list[dict]:
    return [
        inject(payload, "lg"),
        lg([], **config),
        n("catch", "catch", 460, 60, {"scope": "selected nodes", "nodes": ["lg"]}, ["check"]),
    ]


ERR = "shown = [m.get('error', {}).get('message', 'no error') for m in msgs]\n"
READ, ORDER, OFF, BAD_TOKEN, NO_DEVICE = (fake(s) for s in ("read", "order", "off", "bad-token", "no-device"))

CHECKS = [
    Check(
        "ac",
        "read",
        "An inject reads the state",
        [inject("null", "lg"), lg(["check"], **READ[0]), *READ[1]],
        "s, k = (m['payload'] for m in msgs)\nreturn len(msgs) == 2 and s['mode'] == 'heat' and s['target'] == 21 and s['wind_step'] == 3 and k == {'current': 19.5, 'target': 21, 'mode': 'heat'}, msgs",
    ),
    Check(
        "ac",
        "homekit",
        "A HomeKit order changes the unit",
        [inject({"mode": "cool", "target": 22.5}, "lg"), lg(["check"], **ORDER[0]), *ORDER[1]],
        "return [m['payload'] for m in msgs][1:] == [{'current': 19.5, 'target': 22.5, 'mode': 'cool'}] and msgs[0]['payload']['power'], msgs",
    ),
    Check(
        "ac",
        "off",
        "Off, then HomeKit sees off",
        [inject('"off"', "lg"), lg(["check"], **OFF[0]), *OFF[1]],
        "return len(msgs) == 2 and msgs[0]['payload']['power'] is False and msgs[1]['payload']['mode'] == 'off', msgs",
    ),
    Check(
        "ac",
        "bad-order",
        "A target out of range is an error",
        caught({"mode": "heat", "target": 40}, token="good-token", base_url="http://127.0.0.1:9"),
        ERR + "return len(msgs) == 1 and 'target: 16 to 30' in shown[0], shown",
    ),
    Check(
        "ac",
        "bad-token",
        "A refused token is an error",
        [*caught("null", **(BAD_TOKEN[0] | {"token": "wrong"})), *BAD_TOKEN[1]],
        ERR + "return len(msgs) == 1 and 'LG ThinQ 401: Invalid token (1218)' in shown[0], shown",
    ),
    Check(
        "ac",
        "no-device",
        "An unknown device is an error",
        [*caught("null", **NO_DEVICE[0], device="Kitchen"), *NO_DEVICE[1]],
        ERR + "return len(msgs) == 1 and \"no device 'Kitchen'\" in shown[0], shown",
    ),
]

CHECK_CODE = """\
import asyncio

LABEL = {label!r}
SETTLE = 4.0  # an order waits 2 s for the unit


def verdict(msgs):
{verdict}


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {{}}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {{shown!r}}"[:120])
    await send({{"payload": shown, "ok": ok, "topic": LABEL}})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
"""

SUMMARY_CODE = '''\
TOTAL = {total}


def on_message(msg, send):
    """Counts the results of the checks (one per Light of the Tests page)."""
    results = context.get("results", {{}})
    results[msg["topic"]] = bool(msg.get("ok"))
    context.set("results", results)
    failed = sorted(k for k, ok in results.items() if not ok)
    passed = sum(results.values())
    ok = passed == TOTAL
    text = f"{{passed}}/{{TOTAL}} passed"
    if failed:
        text += " — failed: " + ", ".join(failed)
    elif len(results) < TOTAL:
        text += f" — {{TOTAL - len(results)}} waiting"
    node.status("green" if ok else ("red" if failed else "blue"), text[:120])
    return {{"payload": text, "ok": ok, "topic": "All tests"}}
'''


def dump(path: Path, data: Any) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))


def build() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    flows_dir = ROOT / "flows"
    flows_dir.mkdir(parents=True)
    layouts = [
        {"id": "lg-thinq-summary-light", "x": 0, "y": 0, "w": 3, "h": 1},
        {"id": "lg-thinq-summary-text", "x": 3, "y": 0, "w": 9, "h": 1},
    ]
    order = ["lg-thinq-summary"]
    for tab, title in TABS.items():
        (flows_dir / tab).mkdir()
        nodes = [n(f"{tab}-report", "link-out", 1380, -90, {"name": "to the summary", "channel": CHANNEL})]
        y = 0
        for c in [c for c in CHECKS if c.tab == tab]:
            base = f"{tab}-{c.slug}"
            label = f"{title} · {c.label}"
            check_id, light_id = f"{base}-check", f"{base}-light"
            local = {node["id"]: f"{base}-{node['id']}" for node in c.nodes} | {"check": check_id}
            for node in c.nodes:
                node = yaml.safe_load(yaml.safe_dump(node))  # a copy
                node["id"] = local[node["id"]]
                node["y"] += y
                node["wires"] = [[local[w] for w in out] for out in node["wires"]]
                if node["type"] == "catch":
                    node["config"]["nodes"] = [local[i] for i in node["config"]["nodes"]]
                nodes.append(node)
            (flows_dir / tab / f"{base}-check.py").write_text(
                CHECK_CODE.format(label=label, verdict=textwrap.indent(c.verdict, "    "))
            )
            code = {"$file": f"{tab}/{base}-check.py"}
            nodes.append(
                n(
                    check_id,
                    "function",
                    920,
                    y,
                    {"name": f"check: {c.label}", "code": code},
                    [light_id, f"{tab}-report"],
                )
            )
            nodes.append(
                n(light_id, "ui-light", 1150, y, {"name": c.label, "group": "Tests", "label": label, "property": "ok"})
            )
            i = len(layouts) - 2
            layouts.append({"id": light_id, "x": 3 * i % 12, "y": 1 + i // 4, "w": 3, "h": 1})
            y += 160
        dump(flows_dir / f"{tab}.yaml", {"id": tab, "label": title, "nodes": nodes})
        order.append(tab)

    (flows_dir / "lg-thinq-summary").mkdir()
    (flows_dir / "lg-thinq-summary" / "lg-thinq-summary-count.py").write_text(SUMMARY_CODE.format(total=len(CHECKS)))
    summary = [
        n("lg-thinq-summary-in", "link-in", 0, 0, {"name": "results", "channel": CHANNEL}, ["lg-thinq-summary-count"]),
        n(
            "lg-thinq-summary-count",
            "function",
            230,
            0,
            {"name": "count the results", "code": {"$file": "lg-thinq-summary/lg-thinq-summary-count.py"}},
            ["lg-thinq-summary-light", "lg-thinq-summary-text"],
        ),
        n(
            "lg-thinq-summary-light",
            "ui-light",
            460,
            0,
            {"name": "All tests", "group": "Tests", "label": "All tests", "property": "ok"},
        ),
        n("lg-thinq-summary-text", "ui-text", 460, 90, {"name": "Results", "group": "Tests", "label": "Results"}),
    ]
    dump(flows_dir / "lg-thinq-summary.yaml", {"id": "lg-thinq-summary", "label": "Summary", "nodes": summary})
    (ROOT / "dashboard.yaml").write_text(
        yaml.safe_dump({"pages": ["Tests"], "layouts": {"Tests": layouts}}, sort_keys=False)
    )
    (ROOT / "wirefly.yaml").write_text(yaml.safe_dump({"name": "lg-thinq-tests", "flows": order}, sort_keys=False))
    print(f"{len(CHECKS)} checks in {len(order)} tabs → {ROOT}")


if __name__ == "__main__":
    build()
