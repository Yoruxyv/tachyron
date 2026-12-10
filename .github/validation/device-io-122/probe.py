"""Witness only. Query stock servers independently and inspect the mounted files."""
import asyncio
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from PIL import Image

ROOT = Path("/state")
STREAM = "TACHYRON_INGRESS_V1"
CONSUMER = "tachyron-stream-v1"
ALERT = "TACHYRON_STREAM_ALERTS_V1"
ID = re.compile(r"^[a-f0-9]{32}$")


def hash_bytes(value):
    return sha256(value).hexdigest()


def file_info(path, *, include=False):
    if not path.is_file():
        return {"present": False}
    if path.is_symlink() or path.stat().st_size > 2**20:
        raise ValueError("invalid synthetic file identity or extent")
    data = path.read_bytes()
    result = {"present": True, "size": len(data), "sha256": hash_bytes(data)}
    if include:
        result["data_b64"] = b64encode(data).decode()
    return result


def rows(keys, mode, *, ledger_only=False):
    from cassandra import ConsistencyLevel
    from cassandra.cluster import Cluster, EXEC_PROFILE_DEFAULT, ExecutionProfile
    from cassandra.policies import DCAwareRoundRobinPolicy, FallthroughRetryPolicy
    from cassandra.query import SimpleStatement

    ep = ExecutionProfile(load_balancing_policy=DCAwareRoundRobinPolicy(local_dc="datacenter1"),
                          retry_policy=FallthroughRetryPolicy())
    with Cluster(["db1","db2","db3"], connect_timeout=4, execution_profiles={EXEC_PROFILE_DEFAULT:ep}) as cluster:
        conn = cluster.connect()
        def read(sql, args):
            q = SimpleStatement(sql, consistency_level=ConsistencyLevel.LOCAL_SERIAL)
            values = list(conn.execute(q, args, timeout=8))
            if len(values) > 1:
                raise ValueError("witness-authoritative-key-ambiguous")
            return values[0].payload if values else None
        items = {}
        for key in keys:
            assert ID.fullmatch(key)
            volume = ROOT if mode == "batch" else ROOT/"events"/key
            seal_path = volume/"seal.json"
            seal = {"present":False} if ledger_only else file_info(seal_path)
            if seal["present"]:
                data = json.loads(seal_path.read_bytes())
                seal.update({"entries":data["entries"],"manifest":data["manifest"],"volume":data["volume"],
                             "batch":data["batch"],"runtime":data["runtime"]})
            authority = read("SELECT payload FROM tachyron_batch.batch_v1 WHERE batch_id=%s", (key,))
            records = []
            for i in range(2 if mode=="batch" else 1):
                payload = read("SELECT payload FROM tachyron_batch.task_v1 WHERE batch_id=%s AND shard=%s AND ordinal=%s",
                               (key,i%16,i))
                if payload is None:
                    records.append({"present":False,"ordinal":i})
                    continue
                row = json.loads(payload)
                result = {name:row[name] for name in ("state","attempt","revision","worker","digest","size","lease_until_ms")}
                result.update({"present":True,"ordinal":i,"row_sha256":hash_bytes(payload.encode())})
                for name in ("fence","session","boot","incarnation"):
                    result[name+"_sha256"] = hash_bytes(row[name].encode())
                if row["state"]=="succeeded" and not ledger_only:
                    if not seal["present"]:
                        result["candidate"]={"present":False}
                        result["exposed"]={"present":False}
                    else:
                        name=seal["entries"][i]["relative_path"]
                        suffix=f"{i}-{row['attempt']}-{row['fence']}.png"
                        assert re.fullmatch(r"[0-9]+-[0-9]+-[a-f0-9]{32}\.png",suffix)
                        result["candidate"]=file_info(volume/"candidates"/suffix)
                        result["exposed"]=file_info(volume/"results"/(hash_bytes(name.encode())+".png"),include=True)
                records.append(result)
            items[key]={"seal":seal,"ledger_seal":authority,"records":records}
        return items


async def jetstream():
    import nats
    from nats.js.errors import NotFoundError

    password = Path("/run/operator-password").read_text().strip()
    nc = await nats.connect("nats://broker:4222",user="operator",password=password,allow_reconnect=False,
                            inbox_prefix="_INBOX.operator",connect_timeout=3,max_reconnect_attempts=1)
    async with nc:
        js = nc.jetstream(timeout=3)
        stream = await js.stream_info(STREAM)
        durable = await js.consumer_info(STREAM,CONSUMER)
        advisory = await js.stream_info(ALERT)
        events = {}
        for seq in (1,2):
            try:
                msg = await js.get_msg(STREAM,seq=seq)
            except NotFoundError:
                events[str(seq)]={"present":False}
            else:
                assert msg.seq==seq and msg.data and msg.subject
                header, raw = msg.data.split(b"\n",1)
                envelope=json.loads(header)
                events[str(seq)]={"present":True,"subject":msg.subject,"sequence":msg.seq,
                                  "exact_bytes_sha256":hash_bytes(msg.data),"payload_sha256":hash_bytes(raw),
                                  "header":envelope}
        return {"events":events,"ack_floor":durable.ack_floor.stream_seq,"delivered":durable.delivered.stream_seq,
                "pending":durable.num_pending,"ack_pending":durable.num_ack_pending,"redelivered":durable.num_redelivered,
                "exhausted":advisory.state.messages,"retained":stream.state.messages,
                "stream":stream.config.name,"replicas":stream.config.num_replicas,
                "storage":getattr(stream.config.storage,"value",stream.config.storage),
                "consumer":durable.name}


def outbox(keys):
    return {key:{ext:file_info(ROOT/(key+"."+ext),include=(ext=="receipt")) for ext in ("event","receipt")}
            for key in keys if ID.fullmatch(key)}


def stale(target, session, allow):
    import grpc
    from google.protobuf.struct_pb2 import Struct
    from tachyron.remote import wire

    if not ID.fullmatch(session):
        raise ValueError("old-session-not-fixture-uuid")
    ca, key, cert = ((Path("/tls")/name).read_bytes() for name in ("ca.pem","key.pem","cert.pem"))
    auth = grpc.ssl_channel_credentials(ca, key, cert)
    with grpc.secure_channel(target+":5443",auth,options=wire.OPTIONS) as conn:
        pull=conn.unary_unary(f"/{wire.SERVICE}/Pull",request_serializer=Struct.SerializeToString)
        try:
            pull(wire.record(session=session,request="c"*32),timeout=4)
        except grpc.RpcError as exc:
            return {"refused":exc.code()==grpc.StatusCode.PERMISSION_DENIED,
                    "reason":exc.code().name if exc.code() else "unknown",
                    "worker":allow}
        return {"refused":False}


if __name__=="__main__":
    choice, *values = sys.argv[1:]
    if choice=="batch-session":
        # Do not send the old token out of the guest. This is called only by the gate.
        from cassandra import ConsistencyLevel
        from cassandra.cluster import Cluster
        from cassandra.query import SimpleStatement
        with Cluster(["db1","db2","db3"],connect_timeout=4) as cluster:
            q=SimpleStatement("SELECT payload FROM tachyron_batch.task_v1 WHERE batch_id=%s AND shard=%s AND ordinal=%s",
                              consistency_level=ConsistencyLevel.LOCAL_SERIAL)
            i=int(values[1])
            row,=list(cluster.connect().execute(q,(values[0],i%16,i),timeout=7))
            task=json.loads(row.payload)
            assert task["state"]=="active"
            print(json.dumps({"worker":task["worker"],"session":task["session"]}))
    else:
        try:
            if choice in ("batch-ledger","stream-ledger"):
                result=rows(values,choice.split("-")[0],ledger_only=True)
            elif choice in ("batch","stream"):
                result=rows(values,choice)
            elif choice=="broker":
                result=asyncio.run(jetstream())
            elif choice=="outbox":
                result=outbox(values)
            elif choice=="stale":
                result=stale(*values)
            else:
                raise ValueError("unrecognized witness phase")
        except Exception as error:
            import traceback
            frame=traceback.extract_tb(error.__traceback__)[-1]
            result={"probe_error":type(error).__name__,"errno":getattr(error,"errno",None),"line":frame.lineno}
        print(json.dumps(result, sort_keys=True))
