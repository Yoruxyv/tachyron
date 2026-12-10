"""Exercise stock publication and recovery on a shared-kernel file-backed EIO target."""

from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import UUID

from PIL import Image

import qualify as q


KIT = Path(__file__).resolve().parent
RAW_PIN = "54d6ec9a03b4fac005d9af80b02c21e1bc8cb0e4"
PRODUCT = "7e6aba9257d0287b1a07ab50c986d7a9695078d6"
RAWKIT = Path(os.environ["RAW_CHECKOUT"]) / ".github/validation/raw-stock-linux"
sys.path.insert(0, str(RAWKIT))
import importlib
raw = importlib.import_module("raw-lane")

MODE = os.environ["LANE"]
RUN = os.environ["GITHUB_RUN_ID"]
NODES = ("db1", "db2", "db3")
WORKERS = ("worker1", "worker2")
PROBE = (KIT / "probe.py").read_text()
TEMP = Path("/home/runner/work/_temp")
EVIDENCE = TEMP / "tach122-evidence"
PYTHON = "/app/.venv/bin/python"
STAGE = "prerequisites"
q.IMAGE_BYTES = 2 * 2**30
q.SECTORS = q.IMAGE_BYTES // 512


def require(test, stage):
    if not test:
        raise raw.Blocked(stage)


ordinary_invoke = q.invoke


def invoke(stage, *command, limit=20):
    privileged = {"losetup","dmsetup","mount","umount","mkfs.ext4","blkid","install"}
    return ordinary_invoke(stage, *(("sudo","-n",*command) if command[0] in privileged else command), limit=limit)


q.invoke = invoke


def save(name, value):
    payload = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    require(len(payload)<240_000, "evidence record too large")
    with (EVIDENCE / f"{name}.json").open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(EVIDENCE, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return sha256(payload).hexdigest()


def until(fn, timeout, diagnostic):
    end = monotonic()+timeout
    while monotonic()<end:
        observed = fn()
        if observed:
            return observed
        sleep(0.5)
    raise raw.Blocked(diagnostic)


def png(row, level):
    data = b64decode(row["exposed"]["data_b64"], validate=True)
    require(row["state"]=="succeeded" and len(data)==row["size"] and sha256(data).hexdigest()==row["digest"] and
            row["candidate"]=={"present":True,"sha256":row["digest"],"size":row["size"]}, "committed result parity")
    with Image.open(BytesIO(data)) as image:
        require((image.format,image.mode,image.size,image.getextrema())==("PNG","L",(256,256),(level,level)),
                "decoded output parity")


class Lab:
    def __init__(self, base, state, *, ack_probe=False):
        self.base = base
        self.state = state
        self.project = f"tachyron-io-{RUN}-{MODE}"
        self.front = "coordinator" if MODE=="batch" else "consumer"
        self.probe = "coordinator" if MODE=="batch" else "operator"
        self.services = (*NODES,self.front,*WORKERS)
        if MODE=="stream":
            self.services += ("broker","stream-init")
        self.before = raw.list_inventory(raw.docker)
        self.daemon = ordinary_invoke("active Docker daemon","systemctl","show","--value","--property=MainPID","docker.service")
        require(self.daemon.isdecimal() and int(self.daemon)>1, "Docker service PID unavailable")
        require(not any(raw.resources(self.project).values()), "original project not vacant")
        self.ack_probe = ack_probe
        self.setup()

    def setup(self):
        self.witness = self.base / "worker-witness"
        self.witness.mkdir(mode=0o755)
        for name in ("gate.py",):
            dest = self.witness / name
            dest.write_bytes((KIT/name).read_bytes())
            dest.chmod(0o644)
        env, dataset, self.batch = raw.prepare_fixture(self.base, MODE)
        if MODE == "stream":
            second = self.base / "private/producer/b.png"
            with Image.new("RGB",(15,11),"green") as image:
                image.save(second)
            raw.chmod_acl(second,"r--")
        else:
            second = dataset / "red.png"
        (self.witness/"digest").write_text(sha256(second.read_bytes()).hexdigest())
        (self.witness/"digest").chmod(0o644)
        plan = raw.preflight.deployment_selection(MODE,self.project,False,False,False,env)
        args,self.env = raw.preflight.compose_command(plan,raw.preflight.compose_env(plan),stream_tools=MODE=="stream")
        overlay = self.base/"owned.io.json"
        overrides = {name:{"restart":"no"} for name in self.services}
        for name in WORKERS:
            overrides[name].update({"entrypoint":[PYTHON,"/io-witness/gate.py"],
                                    "volumes":[f"{self.witness}:/io-witness:ro"]})
        if self.ack_probe:
            require(MODE=="stream","stream acknowledgement probe is stream-only")
            script=self.witness/"ack_witness.py"
            script.write_bytes((KIT/"ack_witness.py").read_bytes())
            script.chmod(0o644)
            overrides[self.front].update({"entrypoint":[PYTHON,"/io-witness/ack_witness.py"],
                                         "volumes":[f"{self.witness}:/io-witness:ro"]})
        overlay.write_text(json.dumps({"services":overrides,"volumes":{"state":{"driver":"local","driver_opts":{
            "type":"none","o":"bind","device":str(self.state)}}}}))
        self.args = (*args,"-f",str(overlay))
        self.plan = SimpleNamespace(files=(*plan.files,overlay))
        self.model = json.loads(self.run("config","--format","json",stage="render owned selection"))
        require(all(not svc.get("ports") for svc in self.model["services"].values()), "unexpected published port")
        require(self.model["volumes"]["state"]["driver_opts"]["device"]==str(self.state), "wrong state source")
        save("model", {"stock_files":[file.name for file in self.plan.files], "overlay":sha256(overlay.read_bytes()).hexdigest(),
                       "caps":{name:[self.model["services"][name].get("cpus"),self.model["services"][name].get("mem_limit")]
                               for name in self.services}})

    def run(self, *args, **options):
        return raw.docker(*self.args,*args,env=self.env,**options)

    def inventory(self):
        resources = raw.resources(self.project)
        services = {}
        for name in self.services:
            ident = raw.container(self.run,name)
            item, = json.loads(raw.docker("inspect",ident,stage="inspect owned fixture"))
            labels = item["Config"]["Labels"]
            require(labels[raw.LABEL]==self.project and labels["com.docker.compose.service"]==name and
                    labels["com.docker.compose.project.config_files"].split(",")==list(map(str,self.plan.files)) and
                    item["HostConfig"]["RestartPolicy"]["Name"]=="no" and not item["HostConfig"]["PortBindings"], "foreign service")
            services[name] = {"id":ident,"image":item["Image"],"running":item["State"]["Running"],"exit":item["State"]["ExitCode"],
                              "mounts":{m["Destination"]:m["Name"] for m in item["Mounts"] if m["Type"]=="volume"}}
        require(sorted(row["id"] for row in services.values())==resources["container"], "unexpected service inventory")
        block = ordinary_invoke("primary state mount device","findmnt","-n","-o","MAJ:MIN","--mountpoint",str(self.state.parent))
        backing={}
        for name in resources["volume"]:
            volume, = json.loads(raw.docker("volume","inspect",name,stage="inspect owned volume"))
            require(volume["Labels"][raw.LABEL]==self.project, "foreign volume label")
            opts = volume["Options"] or {}
            actual=ordinary_invoke("actual volume mount","sudo","-n","findmnt","-N",self.daemon,"-n","-o","MAJ:MIN",
                                   "-T",volume["Mountpoint"])
            backing[name]=actual
            if name == f"{self.project}_state":
                require(opts=={"device":str(self.state),"o":"bind","type":"none"}, "state volume identity")
                require(services[self.front]["mounts"]=={"/state":name} and
                        all(name not in services[role]["mounts"].values() for role in self.services if role!=self.front),
                        "state mapping escaped coordinator")
                if services[self.front]["running"]:
                    require(actual==block, "runtime state mount misses mapper")
            else:
                require(not opts and actual!=block and not Path(volume["Mountpoint"]).is_relative_to(self.state.parent),
                        "foreign backing option or affected non-state volume")
        return {"services":services,"resources":resources,"volume_devices":backing}

    def rows(self, keys, *, ledger_only=False):
        if ledger_only:
            result=raw.docker("run","--rm","-i","--network",self.project+"_storage","--read-only","--entrypoint",PYTHON,
                              self.workload_image,"-",MODE+"-ledger",*keys,stage="ledger witness without results mount",
                              timeout=45,source=PROBE)
        else:
            result=raw.python_tool(self.run,self.probe,MODE,*keys,stage="independent serial and file witness",source=PROBE)
        return probe_document(result)

    def broker(self):
        password=self.base/"private/operator.password"
        require(password.is_file() and not password.is_symlink(),"foreign witness credentials")
        return probe_document(raw.docker("run","--rm","-i","--network",self.project+"_ingress","--read-only","--mount",
            f"type=bind,src={password},dst=/run/operator-password,readonly","--entrypoint",PYTHON,self.workload_image,
            "-","broker",stage="broker witness without results mount",timeout=35,source=PROBE))

    def outbox(self, keys, inventory):
        volume = f"{self.project}_outbox"
        require(volume in inventory["resources"]["volume"], "foreign outbox")
        return probe_document(raw.docker("run","--rm","-i","--network","none","--read-only","--mount",
            f"type=volume,src={volume},dst=/state,readonly","--entrypoint",PYTHON,inventory["services"][self.front]["image"],
            "-","outbox",*keys,stage="read-only outbox witness",timeout=30,source=PROBE))

    def witness_all(self, keys):
        result = {"records":self.rows(keys),"inventory":self.inventory()}
        if MODE=="stream":
            result.update({"broker":self.broker(),"outbox":self.outbox(keys,result["inventory"])})
        return result

    def offer(self, index):
        path = "/producer/input.png" if index==1 else "/producer/b.png"
        entry, = raw.json_lines(self.run("run","--rm","--no-deps","-T","producer","--user=producer1",
            "--password-file=/producer/password","publish","--outbox=/state",f"--event-id={UUID(int=index)}",
            f"--image={path}",stage="stock producer offer",timeout=45))
        require(entry["status"]=="accepted" and entry["sequence"]==index, "broker PubAck mismatch")
        return entry

    def markers(self):
        return [row for worker in WORKERS for row in raw.json_lines(self.run("logs","--no-color","--no-log-prefix",
            worker,stage="read stock worker checkpoint")) if row.get("fixture122")]

    def start(self):
        self.run("up","-d","--wait","--wait-timeout","510",*NODES,stage="start stock three-node ring",timeout=550)
        ring = raw.ring(self.run,self.project,NODES)
        build = (self.front,*WORKERS)
        if MODE=="stream":
            build += ("stream-init","operator","producer")
        self.run("build",*build,stage="build stock workload",timeout=550)
        self.run("up","-d","--no-build",self.front,*WORKERS,stage="start stock workload",timeout=180)
        self.workload_image=raw.view(raw.container(self.run,self.front),".Image")
        receipts=[]
        if MODE=="stream":
            receipts.append(self.offer(1))
            until(lambda:self.broker()["ack_floor"]==1,90,"baseline ACK missing")
            receipts.append(self.offer(2))
        keys = [entry["event"] for entry in receipts] if receipts else [self.batch]
        until(lambda:any(r["fixture122"]=="before-stock-upload" for r in self.markers()),85,"active upload gate missing")
        if MODE=="batch":
            until(lambda:self.rows(keys,ledger_only=True)[keys[0]]["records"][0].get("state")=="succeeded",
                  60,"baseline batch task did not commit")
        pre = self.witness_all(keys)
        pre.update({"keys":keys,"gate":self.markers(),"receipts":receipts,"ring":ring})
        a,b = checkpoints(pre)
        require(b["state"]=="active" and b["attempt"]==1, "B was not active before output")
        png(a,29 if MODE=="batch" else 76)
        require(all(row["ledger_seal"]==row["seal"]["sha256"] for row in pre["records"].values()), "seal mismatch")
        if MODE=="stream":
            obs=pre["broker"]
            require((obs["ack_floor"],obs["retained"],obs["storage"],obs["replicas"])==(1,2,"file",1),"unexpected baseline broker")
            for receipt in receipts:
                event=receipt["event"]
                envelope=obs["events"][str(receipt["sequence"])]
                expected=json.loads(b64decode(pre["outbox"][event]["receipt"]["data_b64"],validate=True))
                require(envelope["exact_bytes_sha256"]==pre["outbox"][event]["event"]["sha256"] and
                        expected["status"]=="accepted" and expected["sequence"]==receipt["sequence"] and
                        envelope["payload_sha256"]==receipt["digest"],"independent ingress and outbox proof")
        return pre

    def stop_writers(self):
        for name in (self.front,*WORKERS):
            ident=raw.container(self.run,name)
            labels=raw.view(ident,".Config.Labels")
            require(labels[raw.LABEL]==self.project and labels["com.docker.compose.service"]==name,"foreign shutdown target")
            if raw.view(ident,".State.Running"):
                raw.docker("kill","--signal","SIGKILL",ident,stage="stop owned workload before restoration",timeout=30)
            require(not raw.view(ident,".State.Running"),"product active at restoration")

    def cleanup(self):
        raw.scoped_cleanup(self.run,self.project,self.plan,self.model)
        require(raw.list_inventory(raw.docker)==self.before,"foreign Docker inventory changed")
        return True


def checkpoints(witness):
    values = witness["records"]
    if MODE=="batch":
        return values[next(iter(values))]["records"]
    return [values[k]["records"][0] for k in witness["keys"]]


def probe_document(raw_json):
    doc=json.loads(raw_json)
    if "probe_error" in doc:
        error, line, number = doc["probe_error"], doc["line"], doc["errno"]
        require(False,f"witness error {error} at line {line}, errno {number}")
    return doc


def resource_ids(witness):
    inv=witness["inventory"]
    return inv["resources"], {k:(v["id"],v["image"],v["mounts"]) for k,v in inv["services"].items()}


def compare(pre, post):
    mismatches = []
    for key, item in pre["records"].items():
        after=post["records"][key]
        if item["seal"]!=after["seal"] or item["ledger_seal"]!=after["ledger_seal"]:
            mismatches.append("seal")
    a,_=checkpoints(pre)
    aa,bb=checkpoints(post)
    for key in ("row_sha256","candidate","exposed"):
        if a[key]!=aa.get(key):
            mismatches.append(key)
    if bb.get("state")=="succeeded":
        mismatches.append("B-success-during-unavailable-storage")
    if MODE=="stream":
        if pre["broker"]["events"]!=post["broker"]["events"]:
            mismatches.append("retained-ingress")
        if pre["outbox"]!=post["outbox"]:
            mismatches.append("outbox")
        if post["broker"]["ack_floor"]!=1:
            mismatches.append("ack-floor")
    require(resource_ids(pre)==resource_ids(post),"original resource identity changed")
    return mismatches


def direct(fixture, address, mode):
    source = "import runpy,sys; p=sys.argv.pop(1); sys.path.insert(0,p.rsplit('/',1)[0]); runpy.run_path(p,run_name='__main__')"
    return json.loads(ordinary_invoke("direct test "+mode,"sudo","-n","python3","-I","-c",source,str(KIT/"direct_check.py"),
                                    fixture.name,address,mode,str(q.SECTORS)))


def run():
    global STAGE
    require(MODE in {"batch","stream"} and os.environ["GITHUB_REPOSITORY"]=="Yoruxyv/tachyron" and
            os.environ["GITHUB_RUN_ATTEMPT"]=="1" and os.environ["RUNNER_TEMP"]==str(TEMP) and
            re.fullmatch(r"\d{4,16}",RUN), "unapproved execution context")
    require(ordinary_invoke("product pin","git","rev-parse","HEAD")==PRODUCT and
            ordinary_invoke("raw witness pin","git","-C",str(RAWKIT),"rev-parse","HEAD")==RAW_PIN,"fixture revision mismatch")
    require(os.uname().machine=="x86_64" and shutil.disk_usage(TEMP).free>=12*2**30,"runner headroom")
    invoke("device mapper prerequisites","dmsetup","version")
    targets={line.split()[0] for line in invoke("mapper targets","dmsetup","targets").splitlines()}
    require({"linear","error"}<=targets,"missing mapper targets")
    token=RUN+"-"+secrets.token_hex(8)
    base=TEMP/f"tach122-{token}"
    base.mkdir(mode=0o700)
    fixture=q.Fixture(base,token)
    docker_root=ordinary_invoke("Docker root","docker","--context","default","info","--format","{{.DockerRootDir}}")
    protected=q.mounts(EVIDENCE,docker_root)
    lab=None
    active=False
    report={"retained":None,"unavailable":None,"recovery":None,"cleanup":None}
    try:
        STAGE="validate isolated workload device"
        address=fixture.attach()
        require(all(not v.startswith(address+" ") for v in protected.values()),"protected mount on fault device")
        control=direct(fixture,address,"linear")
        try:
            fixture.activate(fixture.error)
            prerequisites=direct(fixture,address,"error")
        finally:
            fixture.activate(fixture.linear)
        require(direct(fixture,address,"linear")==control,"unmounted qualification bytes changed")
        invoke("format owned mapper","mkfs.ext4","-q","-F",str(fixture.node))
        fixture.mount_volume()
        state=fixture.mount/"state"
        invoke("install owned data directory","install","-d","-o","10001","-g","10001","-m","0700",str(state))
        identified=invoke("state filesystem identity","blkid","-s","UUID","-o","value",str(fixture.node))
        save("isolation",{"kernel":os.uname().release,"map_uuid":fixture.uuid,"device":address,"filesystem_uuid":identified,
                          "original_table":fixture.linear,"backing_inode":list(fixture.inode),"protected":protected,
                          "unmounted_direct_errno":prerequisites,"unmounted_control_sha256":control})
        STAGE="qualify stock readiness"
        lab=Lab(base,state)
        pre=lab.start()
        keys=pre["keys"]
        prehash=save("pre",pre)
        STAGE="inject real storage EIO"
        active=True
        fixture.activate(fixture.error)
        errors=direct(fixture,address,"error")
        save("fault",{"active_table":fixture.table(),"direct_errno":errors,"pre_sha256":prehash})
        (lab.witness/"release").touch(exist_ok=False)
        fault_seen=until(lambda:[m for m in lab.markers() if m["fixture122"] in
                                  {"stock-upload-refused","stock-upload-indeterminate","stock-upload-accepted"}],30,
                         "no stock publication outcome under EIO")
        save("fault-markers",lab.markers())
        validated=any(m["fixture122"]=="stock-upload-refused" and m["staging_io_error"] for m in fault_seen)
        during={"markers":lab.markers(),"ledger":lab.rows(keys,ledger_only=True)}
        if MODE=="stream":
            during["broker"]=lab.broker()
        save("unavailable",during)
        observe={"keys":keys,"records":during["ledger"]}
        b=checkpoints(observe)[1]
        report["unavailable"]="staging-I/O-refusal" if validated else "unclassified-or-uncertain"
        require(b.get("state")!="succeeded" and not any(m["fixture122"]=="stock-upload-accepted" for m in fault_seen),
                "unsafe publication under fault")
        if MODE=="stream":
            require(during["broker"]["ack_floor"]==1,"B acknowledged while output storage unavailable")
        STAGE="restore with the workload stopped"
        lab.stop_writers()
        stopped=lab.inventory()
        require(all(not stopped["services"][s]["running"] for s in (lab.front,*WORKERS)),"active writer before restore")
        fixture.activate(fixture.linear)
        active=False
        fixture.unmount()
        fixture.mount_volume()
        require(invoke("restored filesystem identity","blkid","-s","UUID","-o","value",str(fixture.node))==identified,
                "restored filesystem differs")
        require(q.mounts(EVIDENCE,docker_root)==protected,"protected mount identity changed")
        save("restored",{"table":fixture.table(),"filesystem_uuid":identified,"map_uuid":fixture.uuid})
        post=lab.witness_all(keys)
        post["keys"]=keys
        post["stopped_before_restore"]=stopped
        save("first-audit",post)
        differences=compare(pre,post)
        report["retained"]="matched" if not differences else "difference"
        report["differences"]=differences
        save("comparison",{"differences":differences,"pre_sha256":prehash})
        if differences:
            return report
        STAGE="explicit same-volume recovery"
        lab.run("start",lab.front,*WORKERS,stage="restart only original workload containers",timeout=80)
        if MODE=="batch":
            ident=raw.container(lab.run,lab.front)
            require(raw.docker("wait",ident,stage="same batch finite completion",timeout=180)=="0","batch resume failed")
        else:
            until(lambda:lab.broker()["ack_floor"]==2,110,"stream did not reprocess and ACK")
        recovered=lab.witness_all(keys)
        recovered["keys"]=keys
        save("recovery",recovered)
        a,b=checkpoints(recovered)
        before_a,before_b=checkpoints(pre)
        png(b,76 if MODE=="batch" else 75)
        require(a==before_a and b["attempt"]>before_b["attempt"] and b["fence_sha256"]!=before_b["fence_sha256"] and
                resource_ids(pre)==resource_ids(recovered),"recovery changed committed A or retained assignment")
        if MODE=="stream":
            require(recovered["broker"]["events"]==pre["broker"]["events"] and recovered["outbox"]==pre["outbox"],
                    "recovery changed retained stream input")
        report["recovery"]="verified"
        return report
    finally:
        try:
            if active and lab is not None:
                lab.stop_writers()
                fixture.activate(fixture.linear)
            if lab is not None:
                require(lab.cleanup(),"unverified Docker cleanup")
            fixture.close()
            report["cleanup"]=True
        except (raw.Blocked,q.Blocked,OSError) as error:
            report["cleanup"]=False
            report["cleanup_error"]=type(error).__name__
        save("completion",report)


if __name__ == "__main__":
    import traceback
    try:
        result=run()
    except (Exception,KeyboardInterrupt) as exc:
        save("blocker",{"stage":STAGE,"reason":str(exc) if isinstance(exc,(raw.Blocked,q.Blocked)) else type(exc).__name__,
                        "frames":[[Path(f.filename).name,f.lineno] for f in traceback.extract_tb(exc.__traceback__)[-6:]],
                        "steps":[row for row in raw.REPORT["steps"] if row.get("exit") not in (None,0)]})
        raise SystemExit(1) from None
    raise SystemExit(0 if (result["retained"],result["unavailable"],result["recovery"],result["cleanup"])==
                     ("matched","staging-I/O-refusal","verified",True) else 1)
