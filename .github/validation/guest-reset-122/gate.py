"""Disposable checkpoints at worker processing and before stream ACK transmission."""
import asyncio
import json
from pathlib import Path
import sys
import time

DIRECTORY = Path("/fixture122")
RELEASE = DIRECTORY / "release"
MODE = sys.argv.pop(1)


def marker(checkpoint, **fields):
    print(json.dumps({"fixture122": checkpoint, **fields}), flush=True)


if MODE == "batch":
    from tachyron.remote.__main__ import main
    from tachyron.remote.worker import Worker

    original = Worker._process
    target = json.loads((DIRECTORY / "gate.json").read_text())["batch_b_sha"]

    def gate(self, session, work, directory, cancelled):
        if work.digest == target and not RELEASE.exists():
            marker("batch-active-before-output", worker=self.identity)
            start = time.monotonic()
            while not RELEASE.exists() and not cancelled():
                if time.monotonic() - start > 270:
                    raise RuntimeError("fixture gate exceeded its bounded lifetime")
                time.sleep(.08)
        return original(self, session, work, directory, cancelled)

    Worker._process = gate
else:
    from tachyron.remote.stream.__main__ import main
    from tachyron.remote.stream import consumer

    original = consumer._acknowledge

    async def gate(msg, sequence, key, task, observer, trace):
        if sequence == 2 and task.state == "succeeded" and not RELEASE.exists():
            marker("stream-committed-before-ack", sequence=sequence, event=key, digest=task.digest)
            start = time.monotonic()
            while not RELEASE.exists():
                if time.monotonic() - start > 270:
                    raise RuntimeError("fixture gate exceeded its bounded lifetime")
                await asyncio.sleep(.08)
        return await original(msg, sequence, key, task, observer, trace)

    consumer._acknowledge = gate

raise SystemExit(main())
