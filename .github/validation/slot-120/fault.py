"""Fault-only hooks. Run exactly the real worker and consumer entry points."""

import asyncio
import json
from pathlib import Path
import sys


def signal(stage):
    print(json.dumps({"test": stage}), flush=True)


def gate_worker(name):
    from tachyron.remote.__main__ import main
    from tachyron.remote.worker import Worker
    from time import monotonic, sleep

    old = Worker._process
    wanted = json.loads(Path("/proof/inputs.json").read_text())[
        "large" if name == "worker1" else "small"
    ]["sha256"]
    released = Path(f"/proof/release-{name}")

    def hold(self, session, work, directory, cancelled):
        if work.digest == wanted and not released.exists():
            signal("claim-gated")
            deadline = monotonic() + 85
            while not released.exists() and not cancelled() and monotonic() < deadline:
                sleep(0.04)
        return old(self, session, work, directory, cancelled)

    Worker._process = hold
    return main()


def gate_consumer():
    from tachyron.remote.stream.__main__ import main
    from tachyron.remote.stream import consumer, parallel

    old = consumer._acknowledge
    marker = Path("/state/.fixture-first-ack-attempt")

    async def hold(msg, sequence, key, task, observer, trace):
        if sequence == 1 and task.state == "succeeded" and not marker.exists():
            marker.touch()
            signal("confirmed-before-ack")
            await asyncio.sleep(85)
        return await old(msg, sequence, key, task, observer, trace)

    consumer._acknowledge = parallel._acknowledge = hold
    return main()


if __name__ == "__main__":
    name = sys.argv.pop(1)
    raise SystemExit(gate_consumer() if name == "consumer" else gate_worker(name))
