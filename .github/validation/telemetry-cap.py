"""One-off disposable Linux proof of bounded persistent SQLite storage."""

import errno
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

ROOT = Path("/retention")
DATABASE = ROOT / "telemetry.db"
CAPACITY = 32 * 2**20


def verify_mount():
    device = ROOT.stat().st_dev
    assert ROOT.is_mount() and ROOT.stat().st_uid == os.getuid() == 10001
    assert device != ROOT.parent.stat().st_dev
    pair = f"{os.major(device)}:{os.minor(device)}"
    rows = [
        line.split(" - ")
        for line in Path("/proc/self/mountinfo").read_text().splitlines()
    ]
    before, after = next((a, b) for a, b in rows if a.split()[4] == str(ROOT))
    assert before.split()[2:4] == [pair, "/"]
    assert after.split()[0] == "ext4"
    sectors = int(Path(f"/sys/dev/block/{pair}/size").read_text())
    assert sectors * 512 == CAPACITY
    print(json.dumps({"device": pair, "block_device_bytes": sectors * 512,
                      "filesystem": "ext4", "uid": os.getuid()}), flush=True)


def connect():
    db = sqlite3.connect(DATABASE)
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("PRAGMA synchronous=EXTRA")
    db.execute("PRAGMA temp_store=MEMORY")
    return db


def interrupt_transaction():
    with connect() as db:
        db.execute("CREATE TABLE samples (value BLOB NOT NULL)")
        db.executemany("INSERT INTO samples VALUES(?)", [(b"a" * 4096,)] * 240)
    child = subprocess.Popen([sys.executable, __file__, "write"], stdout=subprocess.PIPE)
    try:
        assert child.stdout is not None and child.stdout.readline() == b"journal-ready\n"
        journal_bytes = Path(f"{DATABASE}-journal").stat().st_size
        assert journal_bytes > 0
    finally:
        child.kill()
        child.wait(timeout=10)
    with connect() as db:
        assert db.execute("SELECT count(*) FROM samples WHERE value=?", (b"a" * 4096,)).fetchone() == (240,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    print(json.dumps({"rollback_journal_bytes": journal_bytes, "committed_rows_after_kill": 240}))


def exhaust_allocation():
    path = ROOT / "scratch"
    observed = None
    try:
        with path.open("xb", buffering=0) as writer:
            data = bytes(65536)
            for _ in range(CAPACITY // len(data) + 2):
                try:
                    writer.write(data)
                    os.fsync(writer.fileno())
                except OSError as error:
                    if error.errno != errno.ENOSPC:
                        raise
                    observed = error.errno
                    break
        assert observed == errno.ENOSPC
        metrics = os.statvfs(ROOT)
        print(json.dumps({"auxiliary_write": "ENOSPC",
                          "allocated_store_file_bytes": sum(p.stat().st_blocks * 512 for p in ROOT.iterdir() if p.is_file()),
                          "free_filesystem_bytes_at_refusal": metrics.f_bavail * metrics.f_frsize}))
    finally:
        path.unlink(missing_ok=True)


if sys.argv[1] == "exercise":
    verify_mount()
    interrupt_transaction()
    exhaust_allocation()
elif sys.argv[1] == "verify":
    verify_mount()
    with connect() as db:
        assert db.execute("SELECT count(*) FROM samples WHERE value=?", (b"a" * 4096,)).fetchone() == (240,)
    print("committed_rows_after_detach_and_remount 240")
else:
    with connect() as db:
        db.execute("UPDATE samples SET value=?", (b"b" * 4096,))
        print("journal-ready", flush=True)
        time.sleep(60)
