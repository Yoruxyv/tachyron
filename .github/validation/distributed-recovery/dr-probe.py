"""Run bounded logical state and broker probes inside product service images."""
import asyncio
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sys
from traceback import extract_tb
from uuid import UUID

from tachyron.remote.ledger import Task, connect
from tachyron.remote.storage import own_directory
from tachyron.remote.stream.events import STREAM, Event, stage

HOSTS=("db1","db2","db3")


def emit(value):
    print(json.dumps(value,sort_keys=True),flush=True)


def need(ok,code):
    if not ok:
        raise AssertionError(code)


def logical(ledger):
    batches = [json.loads(row[0]) for row in ledger._execute(
        "SELECT JSON batch_id,payload FROM tachyron_batch.batch_v1 LIMIT 257",timeout=7)]
    tasks = [json.loads(row[0]) for row in ledger._execute(
        "SELECT JSON batch_id,shard,ordinal,payload FROM tachyron_batch.task_v1 LIMIT 1001",timeout=7)]
    need(len(batches)<=256 and len(tasks)<=1000,"logical-inventory-limit")
    ids={item["batch_id"] for item in batches}
    need(len(ids)==len(batches) and all(item["batch_id"] in ids for item in tasks),"invalid-logical-roster")
    for row in batches:
        current=ledger._read("SELECT payload FROM tachyron_batch.batch_v1 WHERE batch_id=%s",row["batch_id"])
        need(len(current)==1 and current[0].payload==row["payload"],"nonserial-workload-state")
    for row in tasks:
        need(row["shard"]==row["ordinal"]%16 and
             ledger.read_task(row["batch_id"],row["ordinal"]).encode()==row["payload"],"nonserial-task-state")
    return {"batches":sorted(batches,key=lambda row:row["batch_id"]),
            "tasks":sorted(tasks,key=lambda row:(row["batch_id"],row["ordinal"]))}


def serial_ledger(mode):
    with connect(HOSTS) as ledger:
        before=logical(ledger)
        if mode=="restore-ledger":
            need(before=={"batches":[],"tasks":[]},"destination-cassandra-not-empty")
            for row in CONFIG["ledger"]["batches"]:
                ledger.admit(row["batch_id"],row["payload"],resume=False)
            for row in CONFIG["ledger"]["tasks"]:
                ledger.write(row["batch_id"],row["ordinal"],None,Task(**json.loads(row["payload"])))
            before=logical(ledger)
            need(before==CONFIG["ledger"],"restored-authoritative-rows-mismatch")
        emit(before)


async def broker_inventory():
    from tachyron.remote.stream.broker import ALERT_STREAM, DEFAULT_SERVER, check_profile, dial

    async with await dial(DEFAULT_SERVER,"operator",Path("/run/operator-password")) as client:
        js=client.jetstream(timeout=2)
        stream,consumer=await check_profile(js)
        alerts=await js.stream_info(ALERT_STREAM)
        storage=stream.state
        need(storage.messages<=256 and storage.last_seq-storage.first_seq<64,"fixture-range-outside-bounds")
        messages=[]
        for number in range(storage.first_seq,storage.last_seq+1):
            row=await js.get_msg(STREAM,seq=number)
            event=Event.decode(row.subject,row.data)
            messages.append({"seq":row.seq,"key":event.key,"producer":event.producer,
                             "generation":event.generation,"digest":event.digest,
                             "encoded":sha256(row.data).hexdigest()})
        emit({"consumer":consumer.name,"pending":consumer.num_pending,
              "ack_pending":consumer.num_ack_pending,"ack_floor":consumer.ack_floor.stream_seq,
              "delivered":consumer.delivered.stream_seq,"alerts":alerts.state.messages,
              "first":storage.first_seq,"last":storage.last_seq,"records":messages})


class WithheldPubAck:
    def __init__(self,js):
        self.js=js
        self.confirmed=None

    async def publish(self,*args,**kwargs):
        from nats.errors import TimeoutError as NatsTimeout

        if self.confirmed is None:
            self.confirmed=await self.js.publish(*args,**kwargs)
        raise NatsTimeout()


async def indeterminate(event_id):
    from tachyron.remote.stream.broker import DEFAULT_SERVER, dial, publish

    with own_directory(Path("/state")) as root:
        event=stage(root,"producer1",UUID(event_id),0,Path("/producer/input.png"))
        async with await dial(DEFAULT_SERVER,"producer1",Path("/producer/password")) as client:
            fault=WithheldPubAck(client.jetstream(timeout=2))
            receipt=await publish(fault,root,event,replay=False)
            need(receipt.status=="indeterminate" and fault.confirmed is not None
                 and fault.confirmed.seq==2,"missing-uncertain-publish-boundary")
            emit({"event":event.key,"digest":event.digest,"actual_broker_sequence":fault.confirmed.seq,
                  "receipt":asdict(receipt)})


try:
    mode=sys.argv[1]
    if mode=="broker":
        asyncio.run(broker_inventory())
    elif mode=="indeterminate":
        asyncio.run(indeterminate(sys.argv[2]))
    else:
        serial_ledger(mode)
except Exception as error:
    emit({"failure":type(error).__name__,
          "assertion":error.args[0] if isinstance(error,AssertionError) and error.args else None,
          "frames":[f"{frame.name}:{frame.lineno}" for frame in extract_tb(error.__traceback__)[-5:]]})
    raise SystemExit(1) from None
