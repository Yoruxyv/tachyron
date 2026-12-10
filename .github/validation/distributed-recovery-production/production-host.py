"""Drive production launcher recovery with real Compose and process-interruption faults."""
from contextlib import redirect_stdout
from dataclasses import replace
from hashlib import sha256
import importlib
from io import StringIO
import json
import os
from pathlib import Path
import re
from traceback import extract_tb
from uuid import uuid4

from PIL import Image
from scripts import compose_launch as launch
from scripts import compose_recovery
from scripts import deployment_ownership as ownership
from scripts import recovery_archive, recovery_authority
from scripts.compose_preflight import compose_command, deployment_selection

dr=importlib.import_module("dr-host")
raw=dr.raw
archive=dr.archive
WORK=dr.WORK
EVIDENCE=dr.EVIDENCE
MODE=dr.MODE
PRODUCT=dr.PRODUCT
STAMP=dr.STAMP
SOURCE=dr.SOURCE
TARGET=dr.TARGET
REPORT={"product":PRODUCT,"mode":MODE,"observations":{}}
need=archive.need


class Site(dr.Site):
    def __init__(self, project, root):
        self.name=project
        self.root=root
        self.plan=replace(deployment_selection(MODE,project,False,False,False,root/"compose.env"),raw_owned=True)
        self.model=None

    def render(self):
        self.args,self.env=compose_command(self.plan,launch.interpolation(self.plan))
        self.model=json.loads(self.run("config","--format","json","--no-path-resolution",stage="render-stock-runtime"))

    def cleanup(self):
        if (self.root/"compose.env").is_file():
            if self.model is None:
                self.render()
            super().cleanup()


def args(site,action,*extra):
    raw_flag=() if action.endswith("-distributed") else ("--raw",)
    return [action,*raw_flag,"--mode",MODE,"--project",site.name,"--config-dir",str(site.root),*extra]


def invoke(site,action,*extra,expected=0):
    text=StringIO()
    previous=compose_recovery.execute
    sanitized={}
    def record(values):
        try:
            return previous(values)
        except Exception as error:
            sanitized.update(error=type(error).__name__,
                frames=[f"{row.name}:{row.lineno}" for row in extract_tb(error.__traceback__)[-6:]])
            raise
    compose_recovery.execute=record
    try:
        with redirect_stdout(text):
            status=launch.main(args(site,action,*extra))
    finally:
        compose_recovery.execute=previous
    codes=re.findall(r"(?m)^BLOCKER ([a-z-]+):",text.getvalue())
    REPORT.setdefault("launcher",[]).append({"site":site.name.rsplit("-",1)[1],"action":action,
                                          "exit":status,"blockers":codes,"recovery_error":sanitized})
    need(status==expected,"unexpected-launcher-"+action)
    return codes


def interrupted(site,action,method,*extra,boundary):
    lock=ownership.receipt_directory()/"operation.lock"
    need(not lock.exists(),"operation-lock-already-present")
    old=method[1]

    def child():
        execute=compose_recovery.execute
        def diagnosed(values):
            try:
                return execute(values)
            except Exception as error:
                stack=[f"{row.name}:{row.lineno}" for row in extract_tb(error.__traceback__)[-7:]]
                (WORK/"fault-frames.json").write_text(json.dumps({"error":type(error).__name__,"frames":stack}))
                raise
        compose_recovery.execute=diagnosed
        def stop(*params,**kwargs):
            result=old(*params,**kwargs)
            if boundary(params,kwargs):
                os.kill(os.getpid(),9)
            return result
        setattr(method[0],method[2],stop)
        failure=StringIO()
        with redirect_stdout(failure):
            status=launch.main(args(site,action,*extra))
        codes=re.findall(r"(?m)^BLOCKER ([a-z-]+):",failure.getvalue())
        (WORK/"unexpected-fault-stage.json").write_text(json.dumps({"exit":status,"blockers":codes,"action":action}))
        os._exit(1)

    exit=archive.killed(child)
    if (WORK/"unexpected-fault-stage.json").is_file():
        REPORT["failed_boundary"]=json.loads((WORK/"unexpected-fault-stage.json").read_text())
    if (WORK/"fault-frames.json").is_file():
        REPORT["fault_frames"]=json.loads((WORK/"fault-frames.json").read_text())
    # The injected boundaries are after subprocess exit or a durable record write.
    need(exit==-9 and lock.is_dir() and not lock.is_symlink() and not list(lock.iterdir()),
         "expected-interruption-or-abandoned-fixture-lock-missing")
    lock.rmdir()
    return exit


def fixtures(source, data):
    invoke(source,"prepare","--input",str(data))
    source.render()
    invoke(source,"start")
    stream=None
    if MODE=="batch":
        def settled():
            state=raw.view(raw.container(source.run,"coordinator"),".State")
            if state["Running"]:
                return False
            need(state["ExitCode"]==0,"source-batch-failed")
            return True
        dr.wait(source,settled,"source-batch-timeout")
    else:
        first,second=uuid4().hex,uuid4().hex
        row,=raw.json_lines(source.run("run","--rm","--no-deps","-T","producer","--user=producer1",
                 "--password-file=/producer/password","publish","--outbox=/state",f"--event-id={first}",
                 "--image=/producer/input",stage="publish-source-event"))
        need(row["status"]=="accepted" and row["sequence"]==1,"source-first-receipt")
        ack=dr.collect_acks(source,1)
        need(ack[1]["outcome"]=="succeeded","source-stream-terminal-refused")
        dr.pause_stream(source)
        prior=source.probe("producer","indeterminate",second)
        need(prior["receipt"]["status"]=="indeterminate","missing-old-indeterminate-receipt")
        stream={"event_id":second,"first":row,"second":prior}
    invoke(source,"stop")
    return stream


def handoff(source,target,data):
    obs=REPORT["observations"]
    partial=WORK/"capture-interrupted"
    complete=WORK/"capture"
    initial=("--archive",str(partial),"--destination",target.name)
    obs["capture_exit"]=interrupted(source,"capture-distributed",
        (recovery_archive,recovery_archive.capture_part,"capture_part"),*initial,boundary=lambda a,k:True)
    need(not (partial/recovery_archive.MANIFEST).exists(),"interrupted-capture-looked-complete")
    need("recovery-source-held" in invoke(source,"resume",expected=1),"interrupted-capture-source-started")
    invoke(target,"restore-distributed","--archive",str(partial),"--input",str(data),expected=1)
    need(not any(raw.resources(target.name).values()),"interrupted-capture-created-destination")

    invoke(source,"capture-distributed","--archive",str(complete),"--destination",target.name)
    invoke(target,"restore-distributed","--archive",str(complete),"--input",str(data),expected=1)
    need(not any(raw.resources(target.name).values()),"unretired-source-allowed-destination")
    invoke(source,"retire-distributed","--archive",str(complete))
    wrong=Site(target.name+"-foreign",WORK/"foreign")
    invoke(wrong,"restore-distributed","--archive",str(complete),"--input",str(data),expected=1)
    need(not any(raw.resources(wrong.name).values()),"conflicting-target-created")

    restore=("--archive",str(complete),"--input",str(data))
    obs["restore_exit"]=interrupted(target,"restore-distributed",
        (recovery_archive,recovery_archive.transfer,"transfer"),*restore,boundary=lambda a,k:k.get("writing",False))
    target.render()
    need("recovery-destination-held" in invoke(target,"resume",expected=1),"interrupted-restore-target-started")
    invoke(target,"activate-distributed","--archive",str(complete),expected=1)
    invoke(target,"restore-distributed",*restore,"--discard-partial")
    need("recovery-destination-held" in invoke(target,"resume",expected=1),"restored-target-started-without-activation")

    obs["activation_exit"]=interrupted(target,"activate-distributed",
        (recovery_authority.Recovery,recovery_authority.Recovery.write,"write"),
        "--archive",str(complete),boundary=lambda a,k:a[0].phase=="active")
    invoke(target,"activate-distributed","--archive",str(complete))
    need("recovery-source-held" in invoke(source,"resume",expected=1),"retired-source-started")
    invoke(target,"resume")
    return complete


def inspect_outputs(source,target,folder,stream):
    checkpoint=json.loads((folder/"checkpoint.json").read_text())
    obs=REPORT["observations"]
    original=checkpoint["logical"]
    obs["source"]=dr.verify_bytes(folder,original)
    obs["source_replica_ids"]=checkpoint["replicas"]
    (EVIDENCE/"archive-manifest.json").write_bytes((folder/"distributed.json").read_bytes())
    if MODE=="batch":
        def ended():
            state=raw.view(raw.container(target.run,"coordinator"),".State")
            if state["Running"]:
                return False
            need(state["ExitCode"]==0,"resumed-stock-batch-failed")
            return True
        dr.wait(target,ended,"resumed-stock-batch-timeout")
        final=target.probe("coordinator","capture-ledger")
        need(final==original,"resumed-logical-batch-differs")
    else:
        retry=dr.offer(target,stream["event_id"],first=False)
        need(retry["sequence"]==3 and retry["event"]==stream["second"]["event"] and
             retry["digest"]==stream["second"]["digest"],"indeterminate-receipt-not-reconciled")
        acks=dr.collect_acks(target,3)
        need(acks[2]["event"]==acks[3]["event"]==retry["event"] and
             acks[2]["digest"]==acks[3]["digest"],"two-deliveries-did-not-reuse-output")
        dr.pause_stream(target)
        resumed=target.probe("operator","broker")
        need(resumed["records"][:2]==[
            {"seq":entry["seq"],"key":entry["event"],"digest":entry["digest"],
             "encoded":entry["envelope"],"generation":0,"producer":"producer1"}
            for entry in checkpoint["broker"]["records"]
        ] and resumed["ack_floor"]==3 and resumed["pending"]==resumed["ack_pending"]==0,
             "restored-broker-checkpoint-differs")
        final=target.probe("operator","capture-ledger")
        need(len(final["tasks"])==2 and original["tasks"][0] in final["tasks"],"original-stream-row-changed")
        obs["restored_broker"]={"before_floor":checkpoint["broker"]["ack_floor"]["stream_seq"],
                                "after":resumed,"old_receipt":checkpoint["outbox"],"reconciled":retry}
    obs["target_replica_ids"]=ring_ids(target)
    need(set(obs["target_replica_ids"]).isdisjoint(obs["source_replica_ids"].values()),"replica-identity-reused")
    invoke(target,"stop")
    actor="coordinator" if MODE=="batch" else "consumer"
    helper=archive.Transfer(raw.docker,raw.view(raw.container(target.run,actor),".Image"))
    sandbox=WORK/"assets"
    sandbox.mkdir()
    helper.capture(target.name,"state",sandbox/"state.tar")
    obs["destination"]=dr.verify_bytes(sandbox,final)
    need(all(obs["destination"].get(k)==v for k,v in obs["source"].items()),"initial-output-not-preserved")
    if stream is not None:
        helper.capture(target.name,"outbox",sandbox/"outbox.tar")
        current=dr.content(sandbox/"outbox.tar")
        first=stream["first"]["event"]
        second=stream["second"]["event"]
        original_outbox=checkpoint["outbox"]
        need(sha256(current[first+".receipt"]).hexdigest()==original_outbox[first]["receipt"] and
             sha256(current[second+".event"]).hexdigest()==original_outbox[second]["event"] and
             json.loads(current[second+".receipt"])["sequence"]==3,"restored-outbox-bytes-differ")
    for role in ("state","outbox","jetstream") if MODE=="stream" else ("state",):
        helper.capture(source.name,role,sandbox/f"source-{role}.tar")
        need(sha256((sandbox/f"source-{role}.tar").read_bytes()).hexdigest()==
             sha256((folder/f"{role}.tar").read_bytes()).hexdigest(),"source-volume-changed")
    obs["source_preserved"]=True


def ring_ids(site):
    text=site.run("exec","-T","db1","nodetool","status",stage="verify-target-ring")
    result=[row[-2] for line in text.splitlines() if (row:=line.split()) and row[0]=="UN"]
    need(len(set(result))==3,"new-ring-roster-not-normal")
    return result


def main():
    REPORT["before"]=raw.list_inventory(raw.docker)
    try:
        need(raw.execute("git","rev-parse","HEAD",stage="verify-product")==PRODUCT,"wrong-product-head")
        source,target=Site(SOURCE,WORK/"source"),Site(TARGET,WORK/"target")
        dataset=WORK/"dataset"
        dataset.mkdir(mode=0o700)
        Image.new("RGB",(8,8),"red").save(dataset/"red.png")
        if MODE=="batch":
            Image.new("RGB",(8,8),"blue").save(dataset/"blue.jpg")
        raw.chmod_acl(dataset,"rX",recursive=True)
        input_path=dataset if MODE=="batch" else dataset/"red.png"
        try:
            stream=fixtures(source,input_path)
            folder=handoff(source,target,input_path)
            inspect_outputs(source,target,folder,stream)
        finally:
            try:
                target.cleanup()
            finally:
                source.cleanup()
    except (Exception,KeyboardInterrupt) as error:
        REPORT["failure"]=str(error) if isinstance(error,(raw.Blocked,archive.Refused)) else type(error).__name__
        REPORT["frames"]=[f"{row.name}:{row.lineno}" for row in extract_tb(error.__traceback__)[-7:]]
    finally:
        REPORT["after"]=raw.list_inventory(raw.docker)
        REPORT["steps"]=raw.REPORT["steps"]
        REPORT["passed"]=REPORT["before"]==REPORT["after"] and "failure" not in REPORT
        (EVIDENCE/"production-evidence.json").write_text(json.dumps(REPORT,indent=2)+"\n")
    return 0 if REPORT["passed"] else 1

if __name__=="__main__":
    raise SystemExit(main())
