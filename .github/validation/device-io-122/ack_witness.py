"""Hold stock ACK transmission briefly after the consumer confirms B."""

import asyncio
import json
from pathlib import Path
import time

from tachyron.remote import wire
from tachyron.remote.stream import consumer
from tachyron.remote.stream.__main__ import main


ROOT = Path("/io-witness")
ACKNOWLEDGE = consumer._acknowledge


async def downstream(msg, sequence, key, task, observer, trace):
    if sequence != 2 or not (ROOT/"hold-ack").exists():
        return await ACKNOWLEDGE(msg,sequence,key,task,observer,trace)
    if task.state != "succeeded":
        raise wire.IndeterminateError("Fixture withheld ACK without a committed result")
    print(json.dumps({"fixture122":"terminal-before-ack","sequence":sequence,"event":key,
                      "attempt":task.attempt,"digest":task.digest}),flush=True)
    deadline=time.monotonic()+30
    while not (ROOT/"release-ack").exists():
        if time.monotonic()>=deadline:
            raise wire.IndeterminateError("Fixture ACK witness exceeded its bounded hold")
        await msg.in_progress()
        await asyncio.sleep(1)
    return await ACKNOWLEDGE(msg,sequence,key,task,observer,trace)


consumer._acknowledge=downstream
raise SystemExit(main())
