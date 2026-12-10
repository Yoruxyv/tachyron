"""Application-consistent offline capture and staged restore on independent stock rings."""
import importlib
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tarfile
from time import monotonic, sleep
from traceback import extract_tb
from uuid import UUID, uuid4

from PIL import Image
from scripts.compose_preflight import compose_command, compose_env, deployment_selection
from tachyron.remote.stream.events import Event

raw=importlib.import_module("raw-lane")
archive=importlib.import_module("dr-archive")
need=archive.need
EVIDENCE=Path(os.environ["EVIDENCE"])
WORK=EVIDENCE.parent
PRODUCT=os.environ["PRODUCT_SHA"]
MODE=os.environ["MODE"]
SVC="coordinator" if MODE=="batch" else "consumer"
LEDGER_TOOL="coordinator" if MODE=="batch" else "operator"
PROBE=Path(__file__).with_name("dr-probe.py").read_text(encoding="utf8")
STAMP=os.environ["GITHUB_RUN_ID"]
SOURCE=f"tachyron-dr-{STAMP}-{MODE}-source"
TARGET=f"tachyron-dr-{STAMP}-{MODE}-target"
ROLES=("state",) if MODE=="batch" else ("state","outbox","jetstream")
REPORT={"product":PRODUCT,"mode":MODE,"stages":{}}


class Site:
    def __init__(self,project,directory,batch=None):
        directory.mkdir(mode=0o700)
        envfile,self.dataset,self.batch=raw.prepare_fixture(directory,MODE)
        self.name=project
        self.plan=deployment_selection(MODE,project,False,False,False,envfile)
        self.args,self.env=compose_command(self.plan,compose_env(self.plan),stream_tools=MODE=="stream")
        if batch is not None and MODE=="batch":
            self.env["TACHYRON_BATCH_ID"]=str(UUID(batch))
        self.model=json.loads(self.run("config","--format","json","--no-path-resolution",stage="render-stock-selection"))
        need(self.model["name"]==project and not any(s.get("ports") for s in self.model["services"].values()),
             "unexpected-stock-service-publication")

    def run(self,*args,**options):
        return raw.docker(*self.args,*args,env=self.env,**options)

    def probe(self,service,action,*args,config=None):
        payload="CONFIG = "+repr(config or {})+"\n"+PROBE
        stdout=self.run("run","--rm","--no-deps","-T","--entrypoint",raw.PYTHON,service,"-",action,*args,
                        source=payload,stage=f"{self.name.rsplit('-',1)[1]}-probe-{action}",
                        timeout=95,accepted=(0,1))
        lines=raw.json_lines(stdout)
        if not lines or lines[-1].get("failure"):
            REPORT["probe_failure"]=lines[-1] if lines else {"stage":action,"error":"no-sanitized-output"}
            raise archive.Refused("application-probe-failed-"+action)
        need(raw.REPORT["steps"][-1]["exit"]==0 and len(lines)==1,"unexpected-probe-status")
        return lines[-1]

    def cleanup(self):
        raw.scoped_cleanup(self.run,self.name,self.plan,self.model)

    def ids(self):
        return {name:raw.container(self.run,name) for name in ("db1","db2","db3")}

    def ring(self):
        roster=("db1","db2","db3")
        self.run("up","-d",*roster,stage="start-original-roster-"+self.name.rsplit("-",1)[1],timeout=560)
        raw.ring(self.run,self.name,roster)
        address={name:raw.view(ident,".NetworkSettings.Networks")[self.name+"_storage"]["IPAddress"]
                 for name,ident in self.ids().items()}
        nodetool=self.run("exec","-T","db1","nodetool","status",stage="capture-cassandra-host-ids",timeout=35)
        statuses={line[1]:line[-2] for data in nodetool.splitlines() if (line:=data.split()) and line[0]=="UN"}
        result={name:statuses[ip] for name,ip in address.items()}
        need(len(set(result.values()))==3 and all(re.fullmatch(r"[a-f0-9-]{36}",ident) for ident in result.values()),
             "invalid-cassandra-host-id-roster")
        return result


def wait(site,test,code,bound=110):
    limit=monotonic()+bound
    while monotonic()<limit:
        result=test()
        if result:
            return result
        sleep(1.5)
    raise archive.Refused(code)


def batch_done(site,with_workers):
    site.run("up","-d","--no-deps",SVC,stage="start-stock-batch-coordinator")
    if with_workers:
        def ready():
            state=raw.view(raw.container(site.run,SVC),".State")
            return state["Running"] and state.get("Health",{}).get("Status")=="healthy"
        wait(site,ready,"batch-listener-missing")
        site.run("up","-d","--no-deps","worker1","worker2",stage="start-stock-batch-workers")
    def stopped():
        state=raw.view(raw.container(site.run,SVC),".State")
        if state["Running"]:
            return None
        need(state["ExitCode"]==0,"stock-batch-failed")
        return True
    wait(site,stopped,"batch-completion-timeout")


def start_broker(site):
    site.run("up","-d","--no-deps","broker",stage="start-stock-broker")
    wait(site,lambda: raw.view(raw.container(site.run,"broker"),".State").get("Health",{}).get("Status")=="healthy",
         "stock-broker-unavailable",50)


def stream_run(site):
    site.run("up","-d","--no-deps","consumer","worker1","worker2",stage="start-stock-stream-consumer-workers")


def offer(site,event_id,*,first):
    command=["run","--rm","--no-deps","-T","producer","--user=producer1","--password-file=/producer/password",
             "publish","--outbox=/state",f"--event-id={event_id}"]
    if first:
        command.append("--image=/producer/input.png")
    answer,=raw.json_lines(site.run(*command,stage="documented-producer-offer"))
    need(answer["status"]=="accepted","producer-did-not-confirm-acceptance")
    return answer


def collect_acks(site,count):
    def acknowledged():
        rows=raw.json_lines(site.run("logs","--no-color","--no-log-prefix","consumer",stage="collect-native-ack-evidence"))
        acks={row["sequence"]:row for row in rows if row.get("status")=="acknowledged"}
        return acks if count in acks else None
    return wait(site,acknowledged,"stream-ack-timeout",130)


def pause_stream(site):
    site.run("stop","--timeout","20","consumer","worker1","worker2",stage="quiesce-broker-clients",timeout=80)
    need(all(not raw.view(raw.container(site.run,service),".State.Running")
             for service in ("consumer","worker1","worker2")),"stream-writer-did-not-stop")


def inspect_stream(site,through):
    lines=raw.json_lines(site.run("run","--rm","--no-deps","-T","operator","--user=operator",
        "--password-file=/run/operator-password","inspect","--state=/state","--cassandra=db1","--cassandra=db2",
        "--cassandra=db3","--start=1",f"--through={through}",stage="reconcile-retained-stream-records"))
    return lines


def no_running(site):
    return not any(raw.view(ident,".State.Running") for ident in raw.resources(site.name)["container"])


def content(path):
    with tarfile.open(path,"r:") as pack:
        return {item.name.removeprefix("./"):pack.extractfile(item).read()
                for item in pack if item.isfile() or item.islnk()}


def verify_bytes(archive_folder,baseline):
    files=content(archive_folder/"state.tar")
    batch_count=0
    outcomes={}
    for row in baseline["batches"]:
        name=row["batch_id"]
        prefix=f"events/{name}/" if MODE=="stream" else ""
        encoded=files[prefix+"seal.json"]
        seal=json.loads(encoded)
        need(seal["batch"]==name and archive.digest(encoded)==row["payload"],"cassandra-seal-mismatch")
        batch_count+=1
        for record in (item for item in baseline["tasks"] if item["batch_id"]==name):
            ordinal=record["ordinal"]
            entry=seal["entries"][ordinal]
            task=json.loads(record["payload"])
            source=files[prefix+"inputs/"+entry["sha256"]]
            need(archive.digest(source)==entry["sha256"] and len(source)==entry["size_bytes"],"sealed-input-mismatch")
            need(task["state"]=="succeeded","fixture-batch-not-terminal")
            candidate=f'{ordinal}-{task["attempt"]}-{task["fence"]}.png'
            produced=files[prefix+"results/"+raw.output_filename(entry["relative_path"])]
            need(produced==files[prefix+"candidates/"+candidate] and archive.digest(produced)==task["digest"]
                 and len(produced)==task["size"],"authoritative-candidate-or-result-mismatch")
            with Image.open(raw_pillow_file(source)) as input_png:
                expected=input_png.convert("L").getpixel((0,0))
            with Image.open(raw_pillow_file(produced)) as result:
                need(result.mode=="L" and result.size==(256,256) and
                     result.tobytes()==bytes([expected])*65536,"independent-output-pixel-mismatch")
                decoded=archive.digest(result.tobytes())
            tag=f"{name}-{ordinal}"
            (EVIDENCE/f"{tag}.png").write_bytes(produced)
            outcomes[tag]={"digest":task["digest"],"pixels":decoded,"bytes":len(produced)}
    need(batch_count and len(outcomes)==len(baseline["tasks"]),"unqualified-output-roster")
    return outcomes


def raw_pillow_file(payload):
    from io import BytesIO
    return BytesIO(payload)


def source_fixture(site,custody):
    custody.set("source")
    custody.verify(site.name)
    REPORT["source_host_ids"]=site.ring()
    stream_data={}
    if MODE=="batch":
        site.run("build","coordinator","worker1","worker2",stage="build-stock-batch",timeout=240)
        batch_done(site,True)
        site.run("stop","--timeout","15","worker1","worker2",stage="stop-source-workers",timeout=65)
    else:
        site.run("build","consumer","worker1","worker2","stream-init","producer","operator",
                 stage="build-stock-stream",timeout=300)
        start_broker(site)
        site.run("run","--rm","--no-deps","-T","stream-init",stage="configure-stock-jetstream")
        stream_run(site)
        first_id,second_id=uuid4().hex,uuid4().hex
        first=offer(site,first_id,first=True)
        need(first["sequence"]==1,"wrong-initial-broker-sequence")
        ack=collect_acks(site,1)
        need(ack[1]["outcome"]=="succeeded","original-stream-output-uncommitted")
        pause_stream(site)
        second=site.probe("producer","indeterminate",second_id)
        broker=site.probe("operator","broker")
        need(broker["ack_floor"]==1 and broker["pending"]==1 and broker["ack_pending"]==0 and
             [record["key"] for record in broker["records"]]==[first["event"],second["event"]],
             "unexpected-offline-broker-cut")
        stream_data={"first":first,"second":second,"second_id":second_id,"before":broker,
                     "audit":inspect_stream(site,2)}
        need([item["status"] for item in stream_data["audit"]]==["terminal","unresolved_retained"],
             "source-stream-audit-mismatch")
        site.run("stop","--timeout","20","broker",stage="stop-single-broker-for-copy",timeout=55)
    image=raw.view(raw.container(site.run,SVC),".Image")
    ledger=site.probe(LEDGER_TOOL,"capture-ledger")
    need(ledger==site.probe(LEDGER_TOOL,"capture-ledger"),"logical-state-moving-after-quiescence")
    site.run("stop","--timeout","20","db1","db2","db3",stage="shut-down-original-cassandra-nodes",timeout=115)
    need(no_running(site),"source-still-running")
    return image,ledger,stream_data


def capture(source,target,custody,transfer,logical):
    block=REPORT["stages"]
    folder=WORK/"archive"
    folder.mkdir(mode=0o700)
    custody.set("capturing")
    block["partial_capture_exit"]=archive.killed(lambda: transfer.capture(source.name,"state",folder/"state.tar"))
    need(block["partial_capture_exit"]==-9,"capture-interruption-not-observed")
    block["partial_capture_refused"]=archive.rejected(lambda: archive.read_manifest(folder))
    need(not any(raw.resources(target.name).values()),"interrupted-capture-created-target")
    role_info={"state":archive.validate_archive(folder/"state.tar")}
    for role in ROLES[1:]:
        role_info[role]=transfer.capture(source.name,role,folder/f"{role}.tar")
    blob=archive.encode(logical)
    archive.publish(folder/"logical.json",blob)
    descriptor={"product":PRODUCT,"mode":MODE,"source":source.name,"target":target.name,
                "source_host_ids":REPORT["source_host_ids"],"logical_sha256":archive.digest(blob),
                "archives":role_info,"compose_sha256":REPORT["compose_sha256"]}
    contents=archive.encode(descriptor)
    archive.publish(folder/"manifest.json",contents)
    manifest=archive.digest(contents)
    archive.publish(folder/"COMPLETE",f"{manifest}\n".encode())
    need(archive.read_manifest(folder)==(descriptor,manifest),"complete-capture-invalid")
    (EVIDENCE/"backup-manifest.json").write_bytes(contents)
    bad=WORK/"invalid"
    bad.mkdir(mode=0o700)
    (bad/"COMPLETE").write_text(manifest,encoding="ascii")
    (bad/"manifest.json").write_bytes(contents+b" ")
    block["tampered_manifest_refused"]=archive.rejected(lambda: archive.read_manifest(bad))
    before=raw.resources(source.name)["volume"]
    source.run("down","--timeout","20",stage="retire-only-original-containers",timeout=110)
    need(no_running(source) and not raw.resources(source.name)["container"] and
         raw.resources(source.name)["volume"]==before,"source-retirement-changed-volumes")
    # The recorded outcome is authoritative even if the caller misses its completion.
    block["retirement_reply_lost_exit"]=archive.killed(lambda: custody.set("retired",manifest))
    need(block["retirement_reply_lost_exit"]==-9 and custody.read()["manifest"]==manifest,
         "retirement-not-reconciled")
    block["retired_source_start_refused"]=archive.rejected(lambda: custody.verify(source.name))
    return folder,descriptor,manifest


def stage_target(target,custody,transfer,folder,descriptor,manifest,ledger):
    block=REPORT["stages"]
    custody.target_restore(manifest)
    need(not any(raw.resources(target.name).values()),"target-not-empty")
    transfer.create(target.name,"state")
    block["partial_restore_exit"]=archive.killed(lambda: transfer.restore(target.name,"state",folder/"state.tar"))
    need(block["partial_restore_exit"]==-9,"restore-interruption-not-observed")
    block["partial_restore_start_refused"]=archive.rejected(lambda: custody.verify(target.name,manifest))
    block["conflicting_activation_refused"]=archive.rejected(lambda: custody.target_restore("0"*64))
    volume=transfer.validate_volume(target.name,"state")
    need(raw.docker("volume","rm",volume,stage="discard-only-partial-target-volume")==volume,
         "partial-target-cleanup-failed")
    custody.target_restore(manifest)
    for role in ROLES:
        transfer.create(target.name,role)
        transfer.restore(target.name,role,folder/f"{role}.tar")
        roundtrip=transfer.capture(target.name,role,WORK/f"destination-{role}.tar")
        need(roundtrip==descriptor["archives"][role],"target-byte-roundtrip-mismatch-"+role)
    REPORT["target_host_ids"]=target.ring()
    need(set(REPORT["source_host_ids"].values()).isdisjoint(REPORT["target_host_ids"].values()),
         "destination-reused-cassandra-replica-identity")
    image_services=("coordinator",) if MODE=="batch" else ("consumer","worker1","worker2","operator","producer")
    target.run("build",*image_services,stage="build-pinned-target-runtime",timeout=210)
    restored=target.probe(LEDGER_TOOL,"restore-ledger",config={"ledger":ledger})
    need(restored==ledger,"destination-ledger-differs-from-capture")
    block["restored_ledger_sha256"]=archive.digest(archive.encode(restored))
    block["destination_exact_archive_roundtrip"]=True


def check_outbox(path,stream_data):
    files=content(path)
    first,second=stream_data["first"],stream_data["second"]
    receipts={}
    for row,status in [(first,"accepted"),(second,"indeterminate")]:
        key=row["event"]
        encoded=files[f"{key}.event"]
        event=Event.decode("tachyron.ingress.producer1",encoded)
        need(event.key==key and event.digest==row["digest"],"outbox-event-bytes-disagree")
        receipt=files[f"{key}.receipt"]
        parsed=json.loads(receipt)
        need(parsed["status"]==status,"outbox-receipt-status-disagree")
        receipts[key]={"event_sha256":archive.digest(encoded),"receipt_sha256":archive.digest(receipt),
                       "status":status,"sequence":parsed["sequence"]}
    return receipts


def activate(source,target,custody,transfer,folder,descriptor,manifest,ledger,stream):
    if MODE=="stream":
        start_broker(target)
        observed=target.probe("operator","broker")
        need(observed==stream["before"],"restored-jetstream-records-or-checkpoint-differ")
        need(inspect_stream(target,2)==stream["audit"],"restored-stream-audit-differs")
        REPORT["stages"]["jetstream_cut"]=observed
        REPORT["stages"]["outbox_before"]=check_outbox(folder/"outbox.tar",stream)

    custody.set("ready",manifest)
    custody.verify(target.name,manifest)
    need(no_running(source),"source-reactivated-before-destination")
    if MODE=="batch":
        batch_done(target,False)
        final=target.probe(LEDGER_TOOL,"capture-ledger")
        need(final==ledger,"native-batch-resume-changed-terminal-rows")
    else:
        new_receipt=offer(target,stream["second_id"],first=False)
        need(new_receipt["event"]==stream["second"]["event"] and
             new_receipt["digest"]==stream["second"]["digest"] and new_receipt["sequence"]==3,
             "indeterminate-outbox-replay-did-not-reconcile")
        stream_run(target)
        acks=collect_acks(target,3)
        need(acks[2]["event"]==acks[3]["event"]==new_receipt["event"] and
             acks[2]["digest"]==acks[3]["digest"] and acks[2]["outcome"]==acks[3]["outcome"]=="succeeded",
             "replayed-record-did-not-reuse-terminal-outcome")
        pause_stream(target)
        after=target.probe("operator","broker")
        need(after["ack_floor"]==3 and after["pending"]==after["ack_pending"]==0,"restored-broker-not-reconciled")
        audit=inspect_stream(target,3)
        need(all(row["status"]=="terminal" and row["outcome"]=="succeeded" for row in audit),
             "restored-sequences-not-terminal")
        final=target.probe(LEDGER_TOOL,"capture-ledger")
        need(len(final["batches"])==2 and len(final["tasks"])==2 and all(row in final["tasks"] for row in ledger["tasks"]),
             "logical-stream-state-lost-or-duplicated")
        final_outbox=WORK/"target-final-outbox.tar"
        transfer.capture(target.name,"outbox",final_outbox)
        outbox=content(final_outbox)
        prior=REPORT["stages"]["outbox_before"]
        need(archive.digest(outbox[stream["first"]["event"]+".receipt"])==
             prior[stream["first"]["event"]]["receipt_sha256"],"previously-accepted-receipt-changed")
        second=stream["second"]["event"]
        parsed=json.loads(outbox[second+".receipt"])
        need(parsed["sequence"]==3 and parsed["status"]=="accepted" and
             archive.digest(outbox[second+".event"])==prior[second]["event_sha256"],"staged-event-or-receipt-changed")
        REPORT["stages"]["stream_reconciled"]={"broker":after,"audit":audit,"retry":new_receipt,"outputs":acks}
    checked=WORK/"activated-state"
    checked.mkdir(mode=0o700)
    transfer.capture(target.name,"state",checked/"state.tar")
    outcomes=verify_bytes(checked,final)
    need(all(outcomes.get(key)==value for key,value in REPORT["stages"]["source_outcomes"].items()),
         "original-output-changed-after-activation")
    REPORT["stages"]["activated_outcomes"]=outcomes
    need(no_running(source),"source-reactivated-after-destination")
    for role in ROLES:
        again=transfer.capture(source.name,role,WORK/f"source-final-{role}.tar")
        need(again==descriptor["archives"][role],"original-source-archive-bytes-changed")
    REPORT["stages"]["source_preserved"]=True


def main():
    REPORT["baseline"]=raw.list_inventory(raw.docker)
    try:
        need(MODE in {"batch","stream"} and re.fullmatch("[0-9]+",STAMP),"invalid-fixture-mode")
        need(raw.execute("git","rev-parse","HEAD",stage="verify-product-pin")==PRODUCT,"wrong-product-revision")
        source=Site(SOURCE,WORK/"source")
        target=Site(TARGET,WORK/"target",source.batch)
        REPORT["compose_sha256"]={path.name:archive.digest(path.read_bytes()) for path in source.plan.files}
        engine=raw.docker("info","--format","{{.ID}}",stage="verify-disposable-engine-id")
        custody=archive.Custody(WORK,SOURCE,TARGET,engine)
        try:
            image,ledger,stream=source_fixture(source,custody)
            transfer=archive.Transfer(raw.docker,image)
            folder,descriptor,manifest=capture(source,target,custody,transfer,ledger)
            REPORT["stages"]["source_outcomes"]=verify_bytes(folder,ledger)
            stage_target(target,custody,transfer,folder,descriptor,manifest,ledger)
            activate(source,target,custody,transfer,folder,descriptor,manifest,ledger,stream)
        finally:
            try:
                target.cleanup()
            finally:
                source.cleanup()
                custody.lock.close()
    except (Exception,KeyboardInterrupt) as error:
        REPORT["failure"]=str(error) if isinstance(error,(archive.Refused,raw.Blocked)) else type(error).__name__
        REPORT["frames"]=[f"{frame.name}:{frame.lineno}" for frame in extract_tb(error.__traceback__)[-6:]]
    finally:
        REPORT["after"]=raw.list_inventory(raw.docker)
        REPORT["passed"]=REPORT["baseline"]==REPORT["after"] and "failure" not in REPORT
        REPORT["steps"]=raw.REPORT["steps"]
        (EVIDENCE/"recovery-evidence.json").write_text(json.dumps(REPORT,indent=2)+"\n",encoding="utf8")
    return 0 if REPORT["passed"] else 1

if __name__=="__main__":
    raise SystemExit(main())
