"""Independent outer-runner witness and QMP actuator."""
from base64 import b64decode
from contextlib import suppress
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

from PIL import Image
from guest import E, Guest, MODE, PRODUCT, REPORT, ROOT, Blocked, keep, qa, raw, require

KIT=Path(__file__).resolve().parent
RAW_PIN="54d6ec9a03b4fac005d9af80b02c21e1bc8cb0e4"
PHASE={"booted":False,"fixture_ready":False,"reset_attempted":False,"reset_verified":False,
       "post_witness":False,"explicit_recovery":False}


def emit(name, data):
    return keep(name,(json.dumps(data,sort_keys=True,indent=2)+"\n").encode())


def inside(g, action, keys=(), timeout=90, optional=False):
    run=os.environ["GITHUB_RUN_ID"]
    require(re.fullmatch(r"[0-9]{1,16}",run) and all(re.fullmatch(r"[a-f0-9]{32}",v) for v in keys),
            "invalid-inner-arguments")
    command=f"cd ~/product && TACH122_LANE={MODE} TACH122_RUN={run} PYTHONPATH=$PWD apps/server/.venv/bin/python ~/kit/workload.py {action}"
    data=json.loads(g.ssh(command+" "+" ".join(keys),"guest-"+action,timeout=timeout))
    emit("phase-"+action+".json",data)
    if not optional:
        require(data["status"]=="ok","inner-"+action+"-"+data.get("diagnostic","unknown"))
    return data


def upload(g, path, name):
    args=g.ssh_command()
    raw(["scp","-P",args[2],*args[3:-1],str(path),args[-1]+":"+name],"transfer-"+path.name,timeout=120)


def install(g):
    g.ssh("mkdir -m 700 ~/product ~/kit ~/raw-kit","prepare-guest-source")
    setup=r'''set -euo pipefail
sudo apt-get -qq update
sudo env DEBIAN_FRONTEND=noninteractive apt-get -qq install --no-install-recommends docker.io docker-compose-v2 docker-buildx acl ca-certificates
sudo systemctl disable --now docker.service docker.socket
sudo install -d -m 0755 /etc/docker /lab/docker
printf '{"data-root":"/lab/docker","log-driver":"local"}\n' | sudo tee /etc/docker/daemon.json >/dev/null
sudo usermod -a -G docker witness
sudo systemctl start docker.service
test "$(sudo docker info --format '{{.DockerRootDir}}')" = /lab/docker
test -z "$(sudo docker ps -aq)"
'''
    g.ssh("bash -s","guest-stock-docker-install",timeout=435,source=setup)
    raw(["git","archive","--format=tar",f"--output={ROOT/'product.tar'}",PRODUCT],"pinned-source",timeout=75)
    require((ROOT/"product.tar").stat().st_size < 75*2**20,"source-transfer-budget")
    upload(g,ROOT/"product.tar","product.tar")
    checkout=Path(os.environ["RAW_CHECKOUT"])
    require(raw(["git","rev-parse","HEAD"],"witness-kit-pin",cwd=checkout).strip()==RAW_PIN,"witness-kit-mismatch")
    for file in ("raw-lane.py","runner.py","container-probe.py"):
        upload(g,checkout/".github/validation/raw-stock-linux"/file,"raw-kit/"+file)
    for file in ("workload.py","gate.py","probe.py"):
        upload(g,KIT/file,"kit/"+file)
    uv=Path(shutil.which("uv") or "/missing")
    require(uv.is_file(),"missing-pinned-uv")
    upload(g,uv,"kit/uv")
    g.ssh("tar -xf ~/product.tar -C ~/product && chmod 700 ~/kit/uv && cd ~/product && ~/kit/uv sync --locked --project apps/server --extra dev",
          "locked-guest-runtime",timeout=330)
    g.ssh("test -z \"$(docker ps -aq)\" && test \"$(docker info --format '{{.DockerRootDir}}')\" = /lab/docker",
          "no-workload-before-qualification")


def png(row, levels):
    for kind in ("candidate","exposed"):
        b=row.get(kind,{})
        if not b.get("present") or b["sha256"]!=row["digest"] or b["size"]!=row["size"]:
            return False
    buf=b64decode(row["exposed"]["data_b64"],validate=True)
    if sha256(buf).hexdigest()!=row["digest"]:
        return False
    with Image.open(io.BytesIO(buf)) as image:
        return ((image.format,image.mode,image.size)==("PNG","L",(256,256)) and
                image.getextrema()==(levels,levels))


def pre_verification(p):
    keys=p["batch_or_events"]
    if MODE=="batch":
        d=p["records"][keys[0]]
        a,b=d["records"]
        require(d["ledger_seal"]==d["seal"]["sha256"] and
                [x["relative_path"] for x in d["seal"]["entries"]]==["blue.jpg","red.png"],"batch-sealed-authority")
        require(a["state"]=="succeeded" and png(a,29) and b["state"]=="active" and b["attempt"]==1 and
                b["lease_until_ms"]/1000>p["guest_timestamp"],"batch-pre-fault-committed-versus-active")
        require(p["checkpoint"]["batch_active_before_output"],"batch-fault-gate-absent")
        return
    broker=p["broker"]
    ch=p["checkpoint"]
    require(broker["ack_floor"]==1 and broker["retained"]==2 and broker["storage"]=="file" and broker["replicas"]==1,
            "stream-pre-fault-broker-profile")
    require(ch["a_ack"]["sequence"]==1 and ch["a_ack"]["status"]=="acknowledged" and
            ch["b_commit_barrier"]["sequence"]==2,"stream-pre-fault-ack-checkpoint")
    for i,(key,gray,ack) in enumerate(zip(keys,(76,75),("a_ack","b_commit_barrier"),strict=True),1):
        row,=p["records"][key]["records"]
        require(row["state"]=="succeeded" and png(row,gray) and row["digest"]==ch[ack]["digest"],
                "stream-authoritative-output")
        require(p["records"][key]["ledger_seal"]==p["records"][key]["seal"]["sha256"],"stream-authoritative-seal")
        outbox=p["outbox"][key]
        v=json.loads(b64decode(outbox["receipt"]["data_b64"],validate=True))
        require(v["status"]=="accepted" and v["sequence"]==i and ch["producer"][i-1]["event"]==key and
                broker["events"][str(i)]["exact_bytes_sha256"]==outbox["event"]["sha256"] and
                broker["events"][str(i)]["payload_sha256"]==ch["producer"][i-1]["digest"],"stream-outbox-and-ingress")


def stable_inventory(w):
    return (w["inventory"]["resources"],{k:(v["id"],v["image_id"],v["mounts"]) for k,v in w["inventory"]["services"].items()})


def compare(pre,post):
    problems=[]
    if stable_inventory(pre)!=stable_inventory(post):
        problems.append("same-resource-identity")
    for key in pre["batch_or_events"]:
        a,b=pre["records"][key],post["records"][key]
        if a["seal"]!=b["seal"] or a["ledger_seal"]!=b["ledger_seal"]:
            problems.append("seal-survival")
        for old,new in zip(a["records"],b["records"],strict=True):
            if old["state"]=="succeeded":
                if old["row_sha256"]!=new.get("row_sha256"):
                    problems.append("terminal-row-survival")
                for kind in ("candidate","exposed"):
                    if old[kind]!=new.get(kind):
                        problems.append(kind+"-survival")
            elif any(old[name]!=new.get(name) for name in ("state","attempt","fence_sha256","session_sha256")):
                problems.append("nonterminal-identity-survival")
    cursor=None
    if MODE=="stream":
        if pre["broker"]["events"]!=post["broker"]["events"]:
            problems.append("ingress-retention-survival")
        if pre["outbox"]!=post["outbox"]:
            problems.append("outbox-survival")
        cursor={"before":pre["broker"]["ack_floor"],"after":post["broker"]["ack_floor"]}
        if cursor["after"]>cursor["before"]:
            problems.append("untransmitted-ack-advanced-floor")
        cursor["retained"]=cursor["before"]==cursor["after"]
    return {"data":"preserved" if not problems else "detected-loss-or-corruption","failures":problems,
            "cursor":cursor,"recovery":None,"refusal":None}


def verify_resume(pre,r):
    post=r["witness"]
    require(stable_inventory(pre)==stable_inventory(post),"recovery-replaced-resources")
    keys=pre["batch_or_events"]
    if MODE=="batch":
        key,=keys
        a,b=pre["records"][key]["records"]
        aa,bb=post["records"][key]["records"]
        require(a==aa and png(aa,29) and png(bb,76),"batch-recovery-output-parity")
        require(bb["state"]=="succeeded" and bb["attempt"]==b["attempt"]+1 and
                bb["fence_sha256"]!=b["fence_sha256"] and bb["boot_sha256"]!=b["boot_sha256"]
                and r["stale_session"]["refused"],"batch-stale-attempt-fencing")
    else:
        require(pre["records"]==post["records"] and pre["outbox"]==post["outbox"]
                and pre["broker"]["events"]==post["broker"]["events"] and post["broker"]["ack_floor"]==2,
                "stream-replay-changed-committed-result")
        b=[x for x in r["post_boot_acknowledgements"] if x.get("sequence")==2]
        require(len(b)==1 and b[0]["event"]==keys[1],"missing-recovered-ack")
        row,=post["records"][keys[1]]["records"]
        require(b[0]["digest"]==row["digest"] and b[0]["attempt"]==row["attempt"],"replay-ack-result-identity")


def main():
    require(MODE in ("batch","stream"),"invalid-fault-lane")
    qa()
    g=Guest()
    begin=time.monotonic()
    result={}
    try:
        g.boot()
        PHASE["booted"]=True
        g.qualify_storage()
        binds=raw(["ss","-lnHp","-t","sport",f"= :{g.port}"],"outer-loopback-only")
        listeners=[line.split() for line in binds.splitlines() if line.split()]
        require(len(listeners)==1 and len(listeners[0])>=6 and listeners[0][0]=="LISTEN" and
                listeners[0][3]=="127.0.0.1:"+str(g.port) and
                re.search(rf"\bpid={g.proc.pid}(?:,|\))", " ".join(listeners[0][5:])),
                "guest-ssh-boundary")
        require(g.qmp.is_socket() and g.qmp.parent==ROOT and ROOT.stat().st_mode&0o077==0,
                "guest-qmp-isolation")
        REPORT["host_forward"]={"local":listeners[0][3],"only_emulator_pid":g.proc.pid,
                                "peer":listeners[0][4],"qmp_parent_private":True}
        install(g)
        preparation=inside(g,"prepare",timeout=860)
        require(preparation["evidence"]["docker_root"]=="/lab/docker","guest-docker-root")
        PHASE["fixture_ready"]=True
        g.command("set_link",{"name":"packages-nic","up":False})
        require(g.ssh("test \"$(cat /sys/class/net/packages/carrier)\" = 0 && echo detached",
                      "disable-package-egress").strip()=="detached","guest-egress-open")
        require(time.monotonic()-begin < 21*60,"headroom-before-workload")
        pre=inside(g,"start",timeout=935)["evidence"]
        pre_verification(pre)
        require(time.monotonic()-begin < 30*60,"headroom-before-reset")
        keys=pre["batch_or_events"]
        sha=emit("pre-reset.json",pre)
        pid=g.proc.pid
        def boot():
            return sha256(Path("/proc/sys/kernel/random/boot_id").read_bytes()).hexdigest()
        def ticks():
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()[19]
        outer_before,instance=boot(),ticks()
        PHASE["reset_attempted"]=True
        _, events, version=g.command("system_reset",wait_reset=True)
        reset,=[event for event in events if event["event"]=="RESET"]
        require(reset["data"]=={"guest":False,"reason":"host-qmp-system-reset"},"wrong-reset-event")
        witness={"event":reset,"qmp_version":version,"boot_before":pre["guest"]["boot"],"outer_boot_before":outer_before,
                 "emulator_pid":pid,"emulator_start_ticks":instance,"pre_reset_sha256":sha}
        emit("reset-request.json",witness)
        g.wait("post-reset-boot",420)
        after=g.identity("new-guest-boot")
        witness.update({"boot_after":after["boot_id"],"outer_boot_after":boot(),"emulator_after_ticks":ticks()})
        require(witness["boot_after"]!=witness["boot_before"] and boot()==outer_before and ticks()==instance,
                "reset-boundary-unproved")
        text=g.ssh("test \"$(cat /sys/class/net/packages/carrier)\" = 0 && "
                   "test \"$(systemctl is-active docker.service)\" = inactive && "
                   "sudo journalctl -b -k --no-pager -o cat | grep -E 'EXT4-fs.*(recover|mount)' | head -25",
                   "guest-kernel-recovery-docker-not-started",timeout=35)
        witness["fs_recovery_lines"]=text.splitlines()
        require(witness["fs_recovery_lines"],"missing-post-reset-filesystem-log")
        emit("reset-proof.json",witness)
        PHASE["reset_verified"]=True
        g.ssh("sudo systemctl start docker.service && test \"$(docker info --format '{{.DockerRootDir}}')\" = /lab/docker",
              "start-docker-without-workload-restart",timeout=45)
        post_stage=inside(g,"post",keys,timeout=545,optional=True)
        if post_stage["status"]!="ok":
            return {"data":"inconclusive-first-inspection","refusal":"fixture-withheld-resume","recovery":None,"cursor":None}
        post=post_stage["evidence"]
        emit("post-reset-before-recovery.json",post)
        PHASE["post_witness"]=True
        require(all(post["guest"][name]==pre["guest"][name] for name in ("workload_fs","root_fs","canary")),
                "filesystem-identity-changed")
        result=compare(pre,post)
        emit("initial-comparison.json",result)
        if result["data"]!="preserved":
            result["refusal"]="fixture-withheld-resume-after-observed-mismatch"
            return result
        PHASE["explicit_recovery"]=True
        r=inside(g,"resume",keys,timeout=250,optional=True)
        if r["status"]!="ok":
            result["recovery"]="unverified"
            return result
        verify_resume(pre,r["evidence"])
        result["recovery"]="verified-same-resources"
        if MODE=="batch":
            result["refusal"]="stale-session-denied-by-coordinator"
        return result
    finally:
        if PHASE["fixture_ready"]:
            with suppress(Exception):
                r=inside(g,"cleanup",timeout=180,optional=True)
                REPORT["cleanup_status"]=r["status"]
        g.close()


if __name__=="__main__":
    ROOT.mkdir(mode=0o700)
    E.mkdir(mode=0o700)
    status=1
    try:
        outcome=main()
        REPORT["verdict"]=outcome
        status=0 if (outcome["data"]=="preserved" and outcome["recovery"]=="verified-same-resources" and
                     (outcome["cursor"] is None or outcome["cursor"]["retained"]) and REPORT.get("cleanup_status")=="ok"
                     and REPORT.get("owned_guest_stopped")) else 1
    except (Exception,KeyboardInterrupt) as error:
        import traceback
        REPORT["detail"]=str(error) if isinstance(error,Blocked) else type(error).__name__
        REPORT["frames"]=[{"file":Path(f.filename).name,"line":f.lineno,"fn":f.name}
                          for f in traceback.extract_tb(error.__traceback__)[-6:]]
    finally:
        REPORT.update({"phase":PHASE,"status":"passed" if status==0 else
                       "blocked-before-reset" if not PHASE["reset_attempted"] else "did-not-pass"})
        emit("campaign.json",REPORT)
        print(json.dumps({"lane":MODE,"phase":PHASE,"status":REPORT["status"],
                          "detail":REPORT.get("detail"),"verdict":REPORT.get("verdict")}))
    raise SystemExit(status)
