"""Guarded probes run inside pinned stock service images."""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import signal
import sys
from traceback import extract_tb
from uuid import uuid4

import grpc
from PIL import Image
from tachyron.remote import wire
from tachyron.remote.fenced import FencedLedger, Handoff, Owner, _applied
from tachyron.remote.ledger import Ledger, Task, connect
from tachyron.remote.worker import Worker

ROOT = Path("/state")
HOSTS = ("db1", "db2", "db3")
OWNER = "SELECT slot AS ordinal,payload FROM tachyron_batch.fenced_batch_v1 WHERE batch_id=%s"


def emit(**row):
    print(json.dumps(row, sort_keys=True), flush=True)


def need(condition, code):
    if not condition:
        raise AssertionError(code)


def snapshot(ledger, batch):
    rows = ledger._read(OWNER, batch)
    rs = {row.ordinal: row.payload for row in rows}
    images = {item.name:item.read_bytes().hex() for item in sorted((ROOT/"results").iterdir())}
    return {"owner":asdict(Owner.decode(rs[-1])),
            "history":{str(slot):asdict(Owner.decode(val)) for slot,val in rs.items() if slot < -1},
            "tasks":{str(slot):json.loads(val) for slot,val in rs.items() if slot >= 0},
            "seal":sha256((ROOT/"seal.json").read_bytes()).hexdigest(),
            "input_sha256":sorted(sha256(img.read_bytes()).hexdigest() for img in (ROOT/"inputs").iterdir()),
            "images":images,
            "legacy_unused":ledger.find_task(batch,16) is None}


def install_lost_reply():
    from tachyron.remote import __main__ as entry

    call = Ledger._execute
    def execute(self, query, *params, **options):
        reply = call(self, query, *params, **options)
        if query.startswith("BEGIN BATCH UPDATE") and "IF NOT EXISTS" in query:
            need(_applied(reply), "handoff-fault-target-not-committed")
            emit(checkpoint="reserved-paxos-committed-before-reply")
            os.kill(os.getpid(), signal.SIGKILL)
        return reply

    args = entry._parser().parse_args(sys.argv[3:])
    Ledger._execute = execute
    raise SystemExit(entry._run(args))


def register(worker):
    request = wire.record(worker="worker1", version=wire.VERSION, runtime=wire.runtime(worker.pipeline),
                          capacity=1, incarnation=uuid4().hex)
    return wire.uuid_field(worker.register(request,timeout=wire.CONTROL_TIMEOUT,wait_for_ready=True),"session")


def claim(worker, session):
    reply = worker.pull(wire.record(session=session,request=uuid4().hex),timeout=wire.CONTROL_TIMEOUT)
    need(wire.text(reply,"state") == "claimed","fixture-worker-claim-refused")
    return wire.uuid_field(reply,"claim")


def publish(worker, session, token, payload):
    from google.protobuf.wrappers_pb2 import BytesValue
    digest = sha256(payload).hexdigest()
    reply = worker.upload(iter([BytesValue(value=payload)]), timeout=6, metadata=(
        ("session",session),("claim",token),("size",str(len(payload))),("sha256",digest)))
    need(wire.text(reply,"state") == "succeeded" and wire.read_digest(reply) == digest,"upload-not-acknowledged")
    return digest


def rejected(action):
    try:
        action()
    except grpc.RpcError as error:
        need(error.code() == grpc.StatusCode.PERMISSION_DENIED,"unexpected-stale-rpc-code")
        return error.code().name
    raise AssertionError("stale-rpc-accepted")


def worker_probe(mode, reuse):
    tls = Path("/tls")
    configured = wire.configured_pipeline()
    creds = grpc.ssl_channel_credentials((tls/"ca.pem").read_bytes(),(tls/"key.pem").read_bytes(),
                                         (tls/"cert.pem").read_bytes())
    with grpc.secure_channel("coordinator:5443",creds,options=wire.OPTIONS) as channel:
        worker = Worker(channel,"worker1",Path("/scratch"),configured)
        if mode == "first":
            session = register(worker)
            token = claim(worker,session)
            raw = b"".join(msg.value for msg in worker.download(wire.record(session=session,claim=token),timeout=5))
            with Image.open(BytesIO(raw)) as original:
                img = original.convert("RGB" if configured == wire.RGB_PIPELINE else "L")
                value = img.getpixel((0,0))
            output = BytesIO()
            Image.new(img.mode,(256,256),value).save(output,format="PNG")
            payload = output.getvalue()
            accepted = publish(worker,session,token,payload)
            need(publish(worker,session,token,payload)==accepted,"current-owner-replay-refused")
            held = claim(worker,session)
            emit(prior={"session":session,"held":held,"committed":token,"payload":payload.hex()}, first_digest=accepted)
        else:
            deny_lease = rejected(lambda: worker.heartbeat(
                wire.record(session=reuse["session"],claim=reuse["held"],available=0),timeout=wire.CONTROL_TIMEOUT))
            deny_ack = rejected(lambda: publish(worker,reuse["session"],reuse["committed"],bytes.fromhex(reuse["payload"])))
            first = register(worker)
            claim(worker,first)
            emit(stale_worker_heartbeat=deny_lease,stale_worker_upload_ack=deny_ack)


def stale_writes(ledger,batch,old):
    snapshot_before = snapshot(ledger,batch)
    task = {int(k):Task(**v) for k,v in snapshot_before["tasks"].items()}
    need(task[0].state=="succeeded" and task[1].state=="active" and task[16].state=="queued","unexpected-stale-probe-roster")
    former = FencedLedger(ledger,ROOT,Handoff(0,old.operation))
    former.owner = old
    former.batch = batch
    new = {
        "claim":(16,replace(task[16],revision=task[16].revision+1,state="active")),
        "renew":(1,replace(task[1],revision=task[1].revision+1,lease_until_ms=task[1].lease_until_ms+5000)),
        "terminal":(1,replace(task[1],revision=task[1].revision+1,state="succeeded",digest="b"*64,size=1)),
    }
    results={}
    for action,(ordinal, after) in new.items():
        try:
            former.write(batch,ordinal,task[ordinal],after)
        except wire.IndeterminateError:
            results[action]=ordinal
        else:
            raise AssertionError("stale-owner-mutation-committed")
    try:
        former.read_task(batch,0)
    except wire.IndeterminateError:
        results["terminal_receipt"]=0
    else:
        raise AssertionError("stale-owner-receipt-authorized")
    need(snapshot(ledger,batch)==snapshot_before,"stale-mutations-changed-state")
    emit(stale_owner=results,snapshot=snapshot_before)


def main(config):
    mode=sys.argv[1]
    if mode in {"first","worker-stale"}:
        worker_probe(mode,config.get("prior"))
    elif mode=="lose-handoff":
        install_lost_reply()
    else:
        batch=sys.argv[2]
        with connect(HOSTS) as ledger:
            if mode=="stale":
                stale_writes(ledger,batch,Owner(**config["owner"]))
            else:
                emit(snapshot=snapshot(ledger,batch))


try:
    main(CONFIG)
except Exception as error:
    emit(failure=type(error).__name__,rpc_code=error.code().name if isinstance(error,grpc.RpcError) else None,
         assertion=error.args[0] if isinstance(error,AssertionError) and error.args else None,
         frames=[f"{frame.name}:{frame.lineno}" for frame in extract_tb(error.__traceback__)[-5:]])
    raise SystemExit(1) from None
