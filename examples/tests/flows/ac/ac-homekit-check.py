import asyncio

LABEL = 'Air conditioner · A HomeKit order changes the unit'
SETTLE = 4.0  # an order waits 2 s for the unit


def verdict(msgs):
    return [m['payload'] for m in msgs][1:] == [{'current': 19.5, 'target': 22.5, 'mode': 'cool'}] and msgs[0]['payload']['power'], msgs


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {shown!r}"[:120])
    await send({"payload": shown, "ok": ok, "topic": LABEL})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
