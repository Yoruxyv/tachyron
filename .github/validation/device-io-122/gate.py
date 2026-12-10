"""Hold one synthetic output before the real worker's authenticated upload."""

import json
from pathlib import Path
import sys
import time

import grpc

from tachyron.remote import wire
from tachyron.remote.__main__ import main
from tachyron.remote.worker import Worker


ROOT = Path("/io-witness")
WORK = (ROOT / "digest").read_text().strip()
publish = Worker._publish


def emit(stage, **fields):
    print(json.dumps({"fixture122":stage, **fields}), flush=True)


def gate(self, session, work, path, cancelled):
    if work.digest != WORK:
        return publish(self,session,work,path,cancelled)
    stamp = {"worker":self.identity,"input_sha256":WORK}
    emit("before-stock-upload",**stamp)
    since = time.monotonic()
    while not (ROOT / "release").exists() and not cancelled():
        if time.monotonic() - since >= 125:
            raise wire.IndeterminateError("Fixture gate exceeded its budget")
        time.sleep(0.05)
    emit("stock-upload-started",**stamp)
    try:
        result = publish(self,session,work,path,cancelled)
    except grpc.RpcError as exc:
        emit("stock-upload-refused",code=exc.code().name,staging_io_error=exc.details()=="Staging I/O failed",**stamp)
        raise
    except wire.IndeterminateError as exc:
        cause = exc.__cause__
        emit("stock-upload-indeterminate",code=cause.code().name if isinstance(cause,grpc.RpcError) else None,**stamp)
        raise
    emit("stock-upload-accepted",**stamp)
    return result


Worker._publish = gate
if __name__ == "__main__":
    sys.exit(main())
