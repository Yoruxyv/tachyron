"""Put the existing worker or bounded contention process in its measured cgroup."""
import os
from pathlib import Path
import subprocess
import sys
import time

group, cpu, *command = sys.argv[1:]
path = Path(group)
assert path.parent == Path("/sys/fs/cgroup")
assert path.name.startswith("tachyron-cal-")
subprocess.run(["sudo", "-n", "tee", str(path / "cgroup.procs")],
               input=f"{os.getpid()}\n", text=True, stdout=subprocess.DEVNULL, check=True)
os.sched_setaffinity(0, {int(cpu)})
if command == ["load"]:
    end = time.monotonic() + 12
    while time.monotonic() < end:
        sum(i * i for i in range(12000))
else:
    if command[0] != "distributed-coordinator":
        command.insert(0, "worker")
    os.execv(sys.executable, [sys.executable, "-m", "tachyron.remote", *command])
