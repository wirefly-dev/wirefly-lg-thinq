# Wirefly — LG ThinQ

An LG air conditioner in a flow. **LG air conditioner** turns it on and off, sets its mode, its target temperature,
its fan and its display, and reports its state: after each order, and on a poll when something changed. Use it to
heat the bedroom before you wake up, to cool down on a solar surplus, or to put the unit in the Home app with a
HomeKit thermostat from the [Apple Home pack](https://github.com/wirefly-dev/wirefly-apple-home).

It talks to LG's official cloud API, ThinQ Connect, with the personal access token of your LG account. It installs
no Python package.

## Install

In Wirefly: **Manage palette** › **Install**, then either pick **LG ThinQ** in the catalogue, or choose *From git*
and give this repository's address, `https://github.com/wirefly-dev/wirefly-lg-thinq` (a path to a local clone
works too). Then **Preview**.

Wirefly reads `wirefly-pack.toml` and shows every check it made: the Wirefly version it needs (0.17 or later) and
the node file. The node appears in the palette's **Home** category.

## Node

### LG air conditioner

![LG air conditioner: read the state, heat to 21 °C, turn off](docs/nodes/lg-air-conditioner.png)

**Token** is a personal access token: sign in at <https://connect-pat.lgthinq.com> with the LG account of the
ThinQ app and create a token with the device rights. The default, `${THINQ_PAT}`, reads it from an **Env** node
(a secret row) or Wirefly's environment, so it stays out of the flow files. **Country** is the account's
country, two letters (`FR` by default); it picks LG's server (Asia-Pacific, the Americas, or the rest of the
world). **Device** is the unit's name in the ThinQ app, or its id; empty means the account's first air
conditioner. **Poll every** reads the state every so many seconds (60 by default, 0 for never).

The input is an order:

- `"on"` or `"off"`, or a mode: `"heat"`, `"cool"`, `"auto"`, `"fan"` or `"dry"` (which turns the unit on);
- an object with any of `power` (`true`/`false`, `"on"`/`"off"`), `mode` (the same modes, or `"off"`), `target`
  (16 to 30 °C in steps of 0.5; heat, cool or auto mode), `wind` (`auto`, `low`, `mid`, `high`, `nature`, or a
  step from 1 to 5) and `display` (`true`/`false`): `{"mode": "heat", "target": 21}`.

Anything else (`null` from an inject, for instance) only reads the state.

The node sends LG one request per setting, waits two seconds for the unit, then reads its state, which goes out
of both outputs:

1. **state**: `{"name", "power", "mode", "target", "current", "humidity", "wind", "wind_step", "state"}`, with
   LG's full status in `msg.thinq`.
2. **HomeKit**: `{"current", "target", "mode"}`, what a HomeKit thermostat takes. The mode is `off` when the unit
   is off, and left out in fan or dry mode, which HomeKit does not know.

The status under the node shows the same, `heat → 21 °C · room 19.5 °C`, grey when the unit is off. What goes
wrong is the node's error, for a Catch node: a token refused, an unknown device, an order out of range. A failed
poll turns the status red until a reading works again.

![A HomeKit thermostat drives the unit and shows its state](docs/nodes/lg-homekit.png)

With the Apple Home pack, wire the second output into a **HomeKit thermostat** and the thermostat's output back
into the LG node: its orders, `{"mode": "cool"}` or `{"target": 22.5}`, are orders the LG node takes as they are.
The poll keeps the Home app in step when someone uses the remote or the ThinQ app.

## Example flows

`examples/lg-thinq.yaml` reads the state, heats to 21 °C and turns the unit off (the first picture). Set
`THINQ_PAT` and **Country** first.

After installing the pack, copy it into the project's `flows/` folder and restart Wirefly:

```bash
cp examples/lg-thinq.yaml <project>/flows/
```

## Test flows

`examples/tests` is a Wirefly project that checks the node without an air conditioner: HTTP-in nodes of the same
Wirefly play LG's server, a unit that takes orders and shows them in its status. It checks reading the state, a
HomeKit order, turning off, an order out of range, a token refused and an unknown device. It needs no token and
no network. **All tests** turns green on the **Tests** page when the 6 checks pass, which takes a few seconds.

```bash
cp -r examples/tests/{flows,dashboard.yaml,wirefly.yaml} <project>/   # an empty project: they replace its flows
```

## Development

```bash
uv sync                 # Wirefly (../wirefly/backend, editable), pytest
uv run wirefly pack check   # the checks Manage palette runs before installing: https://wirefly.dev/nodes/pack-checks/
uv run ruff check . && uv run ruff format --check .   # lint, as the CI
uv run pytest
uv run python scripts/build_test_flows.py   # writes examples/tests again after a change of its checks
```

The tests never call LG: they answer the node's requests themselves.

The CI (`.github/workflows/ci.yml`) runs ruff, `wirefly pack check --head` and the tests against the newest
Wirefly release. It runs on every push and every Monday. To test another Wirefly tag or branch, use Actions ›
CI › Run workflow.

The pack is the node file `wirefly-pack.toml` names, `lg_thinq_nodes.py`. `pyproject.toml`, `scripts/` and
`tests/` are for development only.
