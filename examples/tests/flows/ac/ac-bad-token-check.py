import asyncio

LABEL = 'Air conditioner · A refused token is an error'
SETTLE = 4.0  # an order waits 2 s for the unit


def verdict(msgs):
    shown = [m.get('error', {}).get('message', 'no error') for m in msgs]
    return len(msgs) == 1 and 'LG ThinQ 401: Invalid token (1218)' in shown[0], shown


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
