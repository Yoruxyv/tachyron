"""Exercise the product fenced batch coordinator on disposable stock Compose."""
from hashlib import sha256
import importlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from traceback import extract_tb
from time import monotonic, sleep
from uuid import UUID, uuid4

from PIL import Image
from scripts.compose_preflight import compose_command, compose_env, deployment_selection

raw=importlib.import_module("raw-lane")
EVIDENCE=Path(os.environ["EVIDENCE"])
WORK=EVIDENCE.parent
PRODUCT=os.environ["PRODUCT_SHA"]
LANE=os.environ["LANE"]
PROJECT=f"tachyron-fenced-{os.environ['GITHUB_RUN_ID']}-{LANE}"
SCRIPT=Path(__file__).with_name("production-probe.py").read_text(encoding="utf8")
REPORT={"product":PRODUCT,"lane":LANE,"observations":{}}
FIRST, SECOND, THIRD=(f"{i}:{uuid4().hex}" for i in range(3))
need=raw.require


def parse(raw_output, stage):
    rows=raw.json_lines(raw_output)
    if not rows or rows[-1].get("failure"):
        REPORT["probe_failure"]=rows[-1] if rows else {"stage":stage,"status":"no-sanitized-output"}
        raise raw.Blocked(stage)
    return rows[-1]


def program(config):
    return "CONFIG = " + repr(config) + "\n" + SCRIPT


def probe(run, service, action, batch, *, config=None, handoff=FIRST):
    step=f"probe-{action}"
    output=run("run","--rm","--no-deps","-T","--entrypoint",raw.PYTHON,service,"-",action,batch,
               handoff=handoff,source=program(config or {}),stage=step,timeout=65,accepted=(0,1))
    outcome=parse(output,step)
    need(raw.REPORT["steps"][-1]["exit"]==0,step)
    return outcome


def container_state(run, name):
    return raw.view(raw.container(run,name),".State")


def wait_active(run):
    limit=monotonic()+55
    while monotonic()<limit:
        state=container_state(run,"coordinator")
        if state["Running"] and state.get("Health",{}).get("Status")=="healthy":
            return
        need(state["Status"] not in {"exited","dead"},"production-listener-did-not-start")
        sleep(1)
    raise raw.Blocked("production-listener-timeout")


def expect_refusal(run, name, handoff):
    run("run","--rm","--no-deps","-T","coordinator", handoff=handoff,
        accepted=(0,1),stage=name,timeout=55)
    code=raw.REPORT["steps"][-1]["exit"]
    need(code==1,name+"-unexpectedly-started")
    REPORT["observations"][name]=code


def lost_reply(run, model, batch):
    entry=model["services"]["coordinator"]["command"]
    output=run("run","--rm","--no-deps","-T","--entrypoint",raw.PYTHON,
               "coordinator","-","lose-handoff",batch,*entry,
               source=program({}),handoff=SECOND,stage="forced-cas-reply-loss",
               timeout=70,accepted=(0,1,137))
    checkpoint=parse(output,"missing-handoff-fault")
    need(raw.REPORT["steps"][-1]["exit"]==137 and
        checkpoint=={"checkpoint":"reserved-paxos-committed-before-reply"},"handoff-fault-not-observed")
    return {"exit":137,**checkpoint}


def snapshot(run,batch,handoff=FIRST):
    return probe(run,"coordinator","snapshot",batch,handoff=handoff)["snapshot"]


def observe_replica_outage(run,batch,original):
    nodes={svc:raw.container(run,svc) for svc in ["db1","db2","db3"]}
    run("kill","-s","SIGKILL","db2","db3",stage="kill-two-owned-cassandra-services")
    need(all(not raw.view(nodes[svc],".State.Running") for svc in ("db2","db3")),"quorum-loss-not-observed")
    expect_refusal(run,"no-cassandra-authority",SECOND)
    run("start","db2","db3",stage="recover-original-cassandra-services",timeout=65)
    ring=raw.ring(run,PROJECT,("db1","db2","db3"))
    need(nodes=={svc:raw.container(run,svc) for svc in nodes},"cassandra-containers-replaced")
    need(snapshot(run,batch)==original,"authority-outage-changed-sealed-state")
    REPORT["observations"]["quorum_recovery"]={"retained_services":nodes,"ring":ring,"snapshot_unchanged":True}


def deposit_pngs(final, colors, first_digest):
    REPORT["outputs"]={}
    eligible = {int(number):row for number,row in final["tasks"].items()}
    need(set(eligible)==set(range(17)) and final["legacy_unused"],"wrong-production-task-roster")
    names=[]
    for number,(filename,color) in enumerate(sorted(colors.items())):
        name=raw.output_filename(filename)
        names.append(name)
        png=bytes.fromhex(final["images"][name])
        expected=eligible[number]
        digest=sha256(png).hexdigest()
        need((expected["state"],expected["digest"],expected["size"])==("succeeded",digest,len(png)),"bad-authoritative-output")
        if number==0:
            need(digest==first_digest,"initial-succeeded-output-changed")
        with Image.open(BytesIO(png)) as image:
            mode="RGB" if LANE=="rgb" else "L"
            value=Image.new("RGB",(1,1),color).convert(mode).tobytes()
            need((image.format,image.mode,image.size)==("PNG",mode,(256,256)) and
                 image.tobytes()==value*65536,"independent-decoded-pixel-mismatch")
            pixel_sha=sha256(image.tobytes()).hexdigest()
        (EVIDENCE/f"committed-{number:02}.png").write_bytes(png)
        REPORT["outputs"][str(number)]={"file":name,"input_color":color,"sha256":digest,
                                        "pixel_sha256":pixel_sha,"size":len(png),"attempt":expected["attempt"]}
    need(set(names)==set(final["images"]),"unexpected-exposed-output")
    REPORT["state"]={k:v for k,v in final.items() if k!="images"}


def exercise(run, legacy, model, batch, colors):
    run("up","-d","db1","db2","db3",stage="start-stock-cassandra",timeout=550)
    REPORT["initial_ring"]=raw.ring(run,PROJECT,("db1","db2","db3"))
    run("build","coordinator","worker1","worker2",stage="build-stock-images",timeout=250)
    run("up","-d","--no-deps","coordinator",stage="start-generation-one")
    wait_active(run)
    first=probe(run,"worker1","first",batch)
    original=snapshot(run,batch)
    roster=original["tasks"]
    need(original["owner"]["generation"]==1 and original["owner"]["active"] and
         roster["0"]["digest"]==first["first_digest"] and roster["1"]["state"]=="active" and
         roster["16"]["state"]=="queued","unverified-generation-one-fixture")
    REPORT["observations"]["initial"]={"owner":original["owner"],"first_task":roster["0"],
        "held_ordinal":1,"queued_ordinal":16}
    expect_refusal(run,"competing-original-volume-lock",SECOND)
    run("kill","-s","SIGKILL","coordinator",stage="kill-original-coordinator")
    state=container_state(run,"coordinator")
    need(not state["Running"] and state["ExitCode"]==137,"original-coordinator-kill-unverified")
    REPORT["observations"]["killed_original_exit"]=state["ExitCode"]
    expect_refusal(legacy,"legacy-seal-refused",FIRST)
    observe_replica_outage(run,batch,original)
    REPORT["observations"]["lost_reply"]=lost_reply(run,model,batch)
    reserved=snapshot(run,batch,SECOND)
    need(reserved["owner"]["generation"]==2 and not reserved["owner"]["active"] and
         reserved["tasks"]==roster and reserved["seal"]==original["seal"],"unexpected-interrupted-handoff")
    REPORT["observations"]["reserved_generation_two"]=reserved["owner"]
    run("up","-d","--no-deps","coordinator",handoff=SECOND,stage="resume-exact-reserved-handoff")
    wait_active(run)
    worker=probe(run,"worker1","worker-stale",batch,config={"prior":first["prior"]},handoff=SECOND)
    REPORT["observations"]["stale_rpc"]=worker
    stale=probe(run,"coordinator","stale",batch,config={"owner":original["owner"]},handoff=SECOND)
    REPORT["observations"]["stale_owner"]=stale["stale_owner"]
    need(stale["snapshot"]["owner"]["generation"]==2 and stale["snapshot"]["owner"]["active"] and
         stale["snapshot"]["tasks"]["0"]==roster["0"] and stale["snapshot"]["images"]==original["images"],
         "generation-two-modified-committed-output")
    run("stop","--timeout","15","coordinator",handoff=SECOND,stage="quiesce-generation-two")
    quiet=container_state(run,"coordinator")
    need(not quiet["Running"] and quiet["ExitCode"]==1,"coordinator-did-not-quiesce")
    need(snapshot(run,batch,SECOND)["tasks"]==stale["snapshot"]["tasks"],"quiescence-cancelled-or-changed-tasks")
    expect_refusal(run,"activated-generation-cannot-restart",SECOND)
    run("up","-d","--no-deps","coordinator",handoff=THIRD,stage="start-generation-three")
    wait_active(run)
    run("up","-d","--no-deps","worker2",handoff=THIRD,stage="start-stock-worker-after-takeover")
    limit=monotonic()+130
    while monotonic()<limit and container_state(run,"coordinator")["Running"]:
        sleep(1)
    ready=container_state(run,"coordinator")
    need(not ready["Running"] and ready["ExitCode"]==0,"replacement-did-not-settle")
    final=snapshot(run,batch,THIRD)
    need(final["owner"]["generation"]==3 and final["owner"]["active"] and
         final["owner"]["previous_operation"]==reserved["owner"]["operation"] and
         len(final["history"])==3 and final["seal"]==original["seal"] and final["input_sha256"]==original["input_sha256"] and
         final["tasks"]["0"]==roster["0"],"replacement-modified-authority-or-committed-result")
    deposit_pngs(final, colors, first["first_digest"])


def main():
    REPORT["baseline"]=raw.list_inventory(raw.docker)
    try:
        need(LANE in {"gray","rgb"} and re.fullmatch("[0-9]+",os.environ["GITHUB_RUN_ID"]),"bad-host-configuration")
        need(raw.execute("git","rev-parse","HEAD",stage="verify-product-pin")==PRODUCT,"wrong-product-revision")
        envfile,dataset,workload=raw.prepare_fixture(WORK,"batch")
        for initial in dataset.iterdir():
            initial.unlink()
        colors={}
        for i in range(17):
            name=f"{i:02}.png"
            color=(23+i*3,73+i,109+i*5)
            Image.new("RGB",(8,8),color).save(dataset/name)
            colors[name]=color
        raw.chmod_acl(dataset,"rX",recursive=True)
        plan=deployment_selection("batch",PROJECT,False,False,False,envfile)
        args,env=compose_command(plan,compose_env(plan))
        overlay=Path.cwd()/"compose.distributed.fenced.yaml"
        rgb=Path.cwd()/"compose.rgb.batch.yaml"
        selected=(*args,"-f",str(overlay),*(("-f",str(rgb)) if LANE=="rgb" else ()))
        legacy_args=(*args,*(("-f",str(rgb)) if LANE=="rgb" else ()))
        def run(*command,handoff=FIRST,**options):
            return raw.docker(*selected,*command,env={**env,"TACHYRON_FENCED_HANDOFF":handoff},**options)
        def legacy(*command,handoff=FIRST,**options):
            return raw.docker(*legacy_args,*command,env=env,**options)
        model=json.loads(run("config","--format","json","--no-path-resolution",stage="render-stock-fenced-profile"))
        need(model["name"]==PROJECT and not any(svc.get("ports") for svc in model["services"].values()),
             "fixture-published-ports")
        REPORT["batch"]=UUID(workload).hex
        REPORT["stock_sha256"]={name:sha256(Path(name).read_bytes()).hexdigest() for name in
           ("compose.distributed.yaml","compose.distributed.fenced.yaml","compose.rgb.batch.yaml",
            "apps/server/tachyron/remote/fenced.py","apps/server/tachyron/remote/durable.py",
            "apps/server/tachyron/remote/ledger.py","apps/server/tachyron/remote/storage.py")}
        try:
            exercise(run,legacy,model,REPORT["batch"],colors)
        finally:
            files=(*plan.files,overlay,*((rgb,) if LANE=="rgb" else ()))
            raw.scoped_cleanup(run,PROJECT,SimpleNamespace(files=files),model)
    except Exception as error:
        REPORT["failure"]=str(error) if isinstance(error,raw.Blocked) else type(error).__name__
        REPORT["frames"]=[f"{frame.name}:{frame.lineno}" for frame in extract_tb(error.__traceback__)[-6:]]
    finally:
        REPORT["after"]=raw.list_inventory(raw.docker)
        REPORT["steps"]=raw.REPORT["steps"]
        REPORT["passed"]=REPORT["baseline"]==REPORT["after"] and "failure" not in REPORT
        (EVIDENCE/"production-evidence.json").write_text(json.dumps(REPORT,indent=2)+"\n",encoding="utf8")
    return 0 if REPORT["passed"] else 1

if __name__=="__main__":
    raise SystemExit(main())
