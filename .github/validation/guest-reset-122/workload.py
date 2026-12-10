"""Scoped guest-side raw batch/stream operations. The outer runner owns all verdicts."""
from dataclasses import asdict
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace
from uuid import UUID

from PIL import Image

MODE = os.environ["TACH122_LANE"]
RUN = os.environ["TACH122_RUN"]
require_valid = re.fullmatch(r"[0-9]{1,16}", RUN) and MODE in {"batch","stream"}
if not require_valid:
    raise SystemExit(1)
PROJECT = f"tachyron-reset-{RUN}-{MODE}"
ROOT = Path("/lab")
FIX = ROOT/"fixture"
GATE = FIX/"gate"
SEED = Path("/home/witness/kit")
RAWROOT = Path("/home/witness/raw-kit")
SHIMS = ("worker1","worker2")
NODES = ("db1","db2","db3")
RAW_SPEC = importlib.util.spec_from_file_location("raw", RAWROOT/"raw-lane.py")
sys.path.insert(0,str(RAWROOT))
raw=importlib.util.module_from_spec(RAW_SPEC)
RAW_SPEC.loader.exec_module(raw)
PROBE=(SEED/"probe.py").read_text()
PYTHON="/app/.venv/bin/python"
FAILURE_MARKERS = {
    "address-pool": ("all predefined address pools", "could not find an available"),
    "bridge": ("failed to create network", "failed to program", "network sandbox"),
    "container-runtime": ("oci runtime", "containerd", "failed to create task"),
    "cgroup": ("cgroup",),
    "filesystem": ("read-only file system", "input/output error", "no space left on device", "overlayfs"),
    "image": ("no such image", "pull access denied", "image with reference"),
    "health": ("unhealthy", "health check", "healthcheck", "waiting for"),
    "permission": ("permission denied", "operation not permitted"),
    "jvm": ("error occurred during initialization of vm", "could not create the java virtual machine", "sigill", "outofmemoryerror"),
    "gossip": ("unable to gossip", "unable to contact any seeds", "could not resolve"),
    "cql-ready": ("starting listening for cql clients", "starting native transport"),
    "configuration": ("configurationexception", "unknown flag", "invalid argument"),
}


def failure_markers(output):
    return [label for label, markers in FAILURE_MARKERS.items()
            if any(marker in output.lower() for marker in markers)]


def require(value, step):
    if not value:
        raise raw.Blocked(step)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def stateinfo():
    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    disk=raw.execute("findmnt","-T","/lab","-n","-o","SOURCE,UUID,FSTYPE,OPTIONS",stage="guest-workload-mount").strip()
    root=raw.execute("findmnt","-T","/","-n","-o","SOURCE,UUID,FSTYPE,OPTIONS",stage="guest-root-mount").strip()
    require(" ext4 " in disk and "noatime" in disk and (ROOT/"confirmed-canary").read_bytes()==b"guest fixture\n",
            "guest-storage-identity")
    return {"boot":boot,"workload_fs":disk,"root_fs":root,"canary":digest(ROOT/"confirmed-canary")}


class Lab:
    def __init__(self):
        self.base=raw.preflight.deployment_selection(MODE,PROJECT,False,False,False,FIX/"private"/"compose.env")
        args, self.env=raw.preflight.compose_command(self.base,raw.preflight.compose_env(self.base),stream_tools=MODE=="stream")
        self.args=(*args,"-f",str(FIX/"reset.json"))
        self.files=(*self.base.files,FIX/"reset.json")
        self.model=json.loads(self.run("config","--format","json","--no-path-resolution",stage="scope-render"))
        self.front="coordinator" if MODE=="batch" else "consumer"
        self.probe_role="coordinator" if MODE=="batch" else "operator"
        self.live=(*NODES,self.front,*SHIMS) if MODE=="batch" else (*NODES,"broker","stream-init",self.front,*SHIMS)

    def run(self,*args,**kw):
        return raw.docker(*self.args,*args,env=self.env,**kw)

    def inspect_service(self,service):
        ident=raw.container(self.run,service)
        view,=json.loads(raw.docker("inspect",ident,stage="verify-owned-container"))
        require(view["Config"]["Labels"][raw.LABEL]==PROJECT and
                view["Config"]["Labels"]["com.docker.compose.project.config_files"].split(",")==list(map(str,self.files)),
                "foreign-service")
        ports=view["NetworkSettings"]["Ports"] or {}
        require(not view["HostConfig"]["PortBindings"] and not any(ports.values()),"published-port")
        return {"id":ident,"running":view["State"]["Running"],"started_at":view["State"]["StartedAt"],
                "restart":view["HostConfig"]["RestartPolicy"]["Name"],"image_id":view["Image"],
                "mounts":[{"kind":m["Type"],"name":m.get("Name"),"scope":m["Destination"],"readonly":not m["RW"]}
                          for m in view["Mounts"]]}

    def inventory(self):
        result=raw.resources(PROJECT)
        views={}
        for service in self.live:
            views[service]=self.inspect_service(service)
            require(views[service]["restart"]=="no","restart-policy-changed")
        require(set(result["container"])=={v["id"] for v in views.values()},"unexpected-owned-container")
        for volume in result["volume"]:
            item,=json.loads(raw.docker("volume","inspect",volume,stage="verify-original-volume"))
            path=Path(item["Mountpoint"])
            require(item["Labels"][raw.LABEL]==PROJECT and path.is_relative_to(ROOT/"docker")
                    and path.name=="_data" and path.parent.name==volume,"non-workload-volume")
        return {"resources":result,"services":views}

    def logs(self,service):
        return raw.json_lines(self.run("logs","--no-color","--no-log-prefix",service,stage="read-checkpoint"))

    def until(self, fn, seconds, failure):
        since=time.monotonic()
        while time.monotonic()-since<seconds:
            value=fn()
            if value:
                return value
            time.sleep(.5)
        raise raw.Blocked(failure)

    def evidence(self, keys):
        rows=json.loads(self.run("run","--rm","--no-deps","-T","--entrypoint",PYTHON,
                                 self.probe_role,"-",MODE,*keys,source=PROBE,stage="serial-and-file-witness",timeout=65))
        witness={"guest":stateinfo(),"batch_or_events":keys,"records":rows,"inventory":self.inventory(),"guest_timestamp":time.time()}
        if MODE=="stream":
            witness["broker"]=self.broker()
            source_id=self.inspect_service(self.front)["image_id"]
            # A clean read-only mount, no stock producer invocation and no network.
            outbox=f"{PROJECT}_outbox"
            require(outbox in witness["inventory"]["resources"]["volume"],"outbox-not-owned")
            witness["outbox"]=json.loads(raw.docker("run","--rm","--network","none","--read-only",
                "--mount",f"type=volume,src={outbox},dst=/state,readonly","--entrypoint",PYTHON,
                source_id,"-","outbox",*keys,source=PROBE,stage="read-only-outbox"))
        return witness

    def broker(self):
        return json.loads(self.run("run","--rm","--no-deps","-T","--entrypoint",PYTHON,
                                   "operator","-","broker",source=PROBE,stage="independent-broker-witness",timeout=42))

    def offer(self,dataset_name,number):
        receipt,=raw.json_lines(self.run("run","--rm","--no-deps","-T","producer","--user=producer1",
                            "--password-file=/producer/password","publish","--outbox=/state",
                            f"--event-id={UUID(int=number)}",f"--image=/producer/{dataset_name}",
                            stage="stock-outbox-publish",timeout=45))
        require(receipt["status"]=="accepted" and receipt["sequence"]==number,"broker-did-not-confirm-puback")
        return receipt

    def start(self):
        self.start_storage()
        ring=raw.ring(self.run,PROJECT,NODES)
        self.run("up","-d","--no-build","--pull","never",self.front,*SHIMS,
                 stage="start-exact-stock-workload",timeout=235)
        if MODE=="batch":
            b=self.until(lambda: any(r.get("fixture122")=="batch-active-before-output" for s in SHIMS for r in self.logs(s)),85,"batch-b-not-held")
            require(b,"batch-barrier")
            batch=json.loads((FIX/"identity.json").read_text())["batch"]
            def ready():
                items=json.loads(self.run("run","--rm","--no-deps","-T","--entrypoint",PYTHON,
                    "coordinator","-","batch",batch,source=PROBE,stage="pre-witness-terminal-poll",timeout=45))
                return [batch] if [row.get("state") for row in items[batch]["records"]]==["succeeded","active"] else None
            keys=self.until(ready,45,"batch-checkpoint-not-split")
            evidence=self.evidence(keys)
            evidence["checkpoint"]={"batch_active_before_output":True}
        else:
            def profile():
                try:
                    data=self.broker()
                except raw.Blocked:
                    return None
                return data if data["storage"]=="file" and data["replicas"]==1 else None
            empty=self.until(profile,105,"stream-not-initialized")
            require(empty["retained"]==0 and empty["ack_floor"]==0,"stream-scope-not-fresh")
            first=self.offer("input.png",1)
            a=self.until(lambda: next((r for r in self.logs("consumer") if
                r.get("sequence")==1 and r.get("status")=="acknowledged"),None),70,"stream-first-ack-missing")
            second=self.offer("second.png",2)
            b=self.until(lambda: next((r for r in self.logs("consumer") if r.get("fixture122")=="stream-committed-before-ack"
                       and r.get("sequence")==2),None),70,"stream-second-commit-gate-missing")
            keys=[first["event"],second["event"]]
            require(a["event"]==keys[0] and b["event"]==keys[1] and keys[0]!=keys[1],"stream-marker-identity")
            evidence=self.evidence(keys)
            evidence["checkpoint"]={"a_ack":a,"b_commit_barrier":b,"producer":[first,second]}
        evidence["storage_ring"]=ring
        return evidence

    def start_storage(self):
        start = time.monotonic()
        command = ("docker","--context","default",*self.args,"up","-d","--no-build",
                   "--pull","never","--wait","--wait-timeout","630",*NODES)
        result = subprocess.run(command,env=self.env,timeout=670,capture_output=True,
                                text=True,errors="replace",check=False)
        raw.REPORT["steps"].append({
            "stage":"start-original-storage-selection","exit":result.returncode,
            "elapsed_seconds":round(time.monotonic()-start,2),
            "diagnostics":failure_markers(result.stdout+"\n"+result.stderr),
        })
        if result.returncode == 0:
            return
        # Export only labels and state fields. Docker diagnostics can contain paths.
        for node in NODES:
            try:
                ident = raw.container(self.run,node)
                state = raw.view(ident,".State")
                record = {
                    "stage":"storage-startup-witness","node":node,"status":state["Status"],
                    "exit":state["ExitCode"],"oom":state["OOMKilled"],"restarts":raw.view(ident,".RestartCount"),
                    "health":state.get("Health",{}).get("Status"),
                    "health_failures":state.get("Health",{}).get("FailingStreak"),
                    "diagnostics":failure_markers(state["Error"]+"\n"+"\n".join(
                        entry["Output"] for entry in state.get("Health",{}).get("Log",[]))),
                }
                logs = subprocess.run(("docker","--context","default","logs","--tail","80",ident),
                                      timeout=15,capture_output=True,text=True,errors="replace",check=False)
                record["service_log_categories"] = failure_markers(logs.stdout+"\n"+logs.stderr)
            except (raw.Blocked,subprocess.TimeoutExpired) as exc:
                record = {"stage":"storage-startup-witness","node":node,"status":type(exc).__name__}
            raw.REPORT["steps"].append(record)
        raise raw.Blocked("start-original-storage-selection")

    def begin_post(self, keys):
        # A new boot cannot start any workload service through Docker policies.
        initial=self.inventory()
        require(not any(v["running"] for v in initial["services"].values()),"services-ran-before-post-witness")
        for service in (*NODES,*(("broker",) if MODE=="stream" else ())):
            self.run("start",service,stage="start-only-owned-"+service,timeout=40)
            ident=raw.container(self.run,service)
            self.until(lambda: raw.view(ident,".State.Health.Status")=="healthy",150,"recovered-health-"+service)
        ring=raw.ring(self.run,PROJECT,NODES)
        evidence=self.evidence(keys)
        evidence["initial_inventory"]=initial
        evidence["storage_ring"]=ring
        require(all(not evidence["inventory"]["services"][role]["running"]
                    for role in (self.front,*SHIMS)),"workload-started-before-witness")
        return evidence

    def resume(self, keys):
        (GATE/"release").touch(exist_ok=False)
        report={}
        pre_token=None
        if MODE=="batch":
            # Read the old active session inside the guest, never in the outer log.
            pre_token=json.loads(self.run("run","--rm","--no-deps","-T","--entrypoint",PYTHON,
                "coordinator","-","batch-session",keys[0],"1",source=PROBE,stage="private-old-session"))
        self.run("start",self.front,stage="resume-same-coordinator",timeout=45)
        if MODE=="batch":
            wid=raw.container(self.run,self.front)
            self.until(lambda: raw.view(wid,".State.Health.Status")=="healthy",110,"coordinator-not-ready-on-resume")
            stale=json.loads(self.run("run","--rm","--no-deps","-T","--entrypoint",PYTHON,
                pre_token["worker"],"-","stale","coordinator",pre_token["session"],pre_token["worker"],
                source=PROBE,stage="old-session-refusal"))
            require(stale["refused"],"accepted-stale-batch-session")
            report["stale_session"]=stale
        self.run("start",*SHIMS,stage="resume-stock-workers",timeout=60)
        if MODE=="batch":
            require(raw.docker("wait",raw.container(self.run,self.front),stage="resume-verified-batch-exit",
                               timeout=145).strip()=="0","batch-resume-failed")
        else:
            self.until(lambda: self.broker()["ack_floor"]==2,100,"stream-replay-not-acknowledged")
            decision=self.logs("consumer")
            report["post_boot_acknowledgements"]=[r for r in decision if r.get("status")=="acknowledged"][-3:]
            # Do not stop broker/ledger until the external verifier has the recovery witness.
        report["witness"]=self.evidence(keys)
        return report

    def cleanup(self):
        raw.scoped_cleanup(self.run,PROJECT,SimpleNamespace(files=self.files),self.model)
        expected=json.loads((FIX/"identity.json").read_text())["before"]
        require(raw.list_inventory(raw.docker)==expected,"foreign-inventory-changed")
        return {"scoped":True,"remaining":raw.resources(PROJECT)}


def prepare():
    require(not FIX.exists() and not any(raw.resources(PROJECT).values()),"occupied-destination")
    before=raw.list_inventory(raw.docker)
    FIX.mkdir(mode=0o700)
    GATE.mkdir(mode=0o755)
    GATE.chmod(0o755)
    env,dataset,batch=raw.prepare_fixture(FIX,MODE)
    if MODE=="stream":
        with Image.new("RGB",(15,11),"green") as img:
            img.save(FIX/"private"/"producer"/"second.png")
        raw.chmod_acl(FIX/"private"/"producer"/"second.png","r--")
    else:
        (GATE/"gate.json").write_text(json.dumps({"batch_b_sha":digest(dataset/"red.png")}))
        (GATE/"gate.json").chmod(0o644)
    (GATE/"gate.py").write_bytes((SEED/"gate.py").read_bytes())
    (GATE/"gate.py").chmod(0o644)
    front="coordinator" if MODE=="batch" else "consumer"
    names=(*NODES,front,*SHIMS) if MODE=="batch" else (*NODES,"broker","stream-init",front,*SHIMS)
    services={name:{"restart":"no"} for name in names}
    for name in SHIMS if MODE=="batch" else ("consumer",):
        services[name].update({"entrypoint":[PYTHON,"/fixture122/gate.py",MODE],"volumes":[f"{GATE}:/fixture122:ro"]})
    (FIX/"reset.json").write_text(json.dumps({"services":services}))
    (FIX/"identity.json").write_text(json.dumps({"batch":batch,"before":before,"bootstrap_boot":stateinfo()["boot"]}))
    lab=Lab()
    require(all(not svc.get("ports") for svc in lab.model["services"].values()),"ports-in-effective-selection")
    for image in sorted({svc["image"] for name,svc in lab.model["services"].items()
                         if name in lab.live and "image" in svc and "build" not in svc}):
        require("@sha256:" in image,"unpinned-stateful-image")
        raw.docker("pull","--platform","linux/amd64",image,stage="preload-pinned-image",timeout=430)
    lab.run("build",*([front,*SHIMS,"operator","producer"] if MODE=="stream" else [front,*SHIMS]),
            stage="prebuild-before-workload-admission",timeout=540)
    require(not any(raw.resources(PROJECT).values()),"workload-created-before-qualification")
    return {"guest":stateinfo(),"source_files":[p.name for p in lab.files],
            "overlay_sha256":digest(FIX/"reset.json"),"gates":list(services),"resource_limits":
                {name:[svc.get("mem_limit"),svc.get("cpus")] for name,svc in lab.model["services"].items() if name in names},
            "docker_root":raw.docker("info","--format","{{.DockerRootDir}}",stage="guest-docker-store"),
            "engine":raw.docker("version","--format","{{.Server.Version}}",stage="guest-engine"),
            "compose":raw.docker("compose","version","--short",stage="guest-compose-version")}


def main():
    phase,*args=sys.argv[1:]
    if phase=="prepare":
        value=prepare()
    elif phase=="start":
        value=Lab().start()
    elif phase=="post":
        value=Lab().begin_post(args)
    elif phase=="resume":
        value=Lab().resume(args)
    elif phase=="cleanup":
        value=Lab().cleanup()
    else:
        raise raw.Blocked("unsupported-phase")
    return {"status":"ok","phase":phase,"evidence":value,"steps":raw.REPORT["steps"]}


if __name__=="__main__":
    try:
        value=main()
    except (Exception,KeyboardInterrupt) as exc:
        value={"status":"blocked","diagnostic":str(exc) if isinstance(exc,raw.Blocked) else type(exc).__name__,
               "steps":raw.REPORT["steps"],
               "frames":[{"file":Path(f.filename).name,"fn":f.name,"line":f.lineno} for f in traceback.extract_tb(exc.__traceback__)[-6:]]}
    print(json.dumps(value))
