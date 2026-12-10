"""One stock stream outage, immutable acquisition, and audited copy recovery."""

import base64
import gzip
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
from time import monotonic
import traceback
from zipfile import ZipFile

import campaign as io


q = io.q
require = io.require
save = io.save
raw = io.raw
EVIDENCE = io.EVIDENCE
TEMP = io.TEMP
FIXTURE_ZIP_SHA = "6e3956ed863a03444c97a038f0fcec0a9e53a845b1a487180cd36cd9b236a38b"
FIXTURE_RAW_SHA = "6113863beb6a41b6adbc7060ca15755a3f7e518be9c81ba1aab8b7278a71fec2"
FIXTURE_CANARY_SHA = "15956fbd2ee0e6c7e63c2c47a4b943210fbe6ac84971838dfbcb7fdbd5599d81"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()


def sync_evidence(path):
    for dest in (path,path.parent):
        fd=os.open(dest,os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def capture(*command, timeout=45):
    result=subprocess.run(command,capture_output=True,text=True,errors="replace",timeout=timeout,check=False)
    return {"exit":result.returncode,"stdout":result.stdout[-12000:],"stderr":result.stderr[-12000:]}


def kernel():
    return io.ordinary_invoke("read kernel diagnostics","sudo","-n","dmesg","--notime").splitlines()


def kernel_since(old, device):
    terms=(device,"EXT4-fs","JBD2","I/O error","journal")
    return [line for line in kernel()[old:] if any(term.lower() in line.lower() for term in terms)][-90:]


def clone(original, destination, expected):
    require(stat.S_ISREG(original.stat().st_mode) and not original.is_symlink(),"foreign source image")
    require(not destination.exists() and not destination.is_symlink(),"copy destination occupied")
    io.ordinary_invoke("copy owned bounded image","cp","--sparse=always","--reflink=never",
                       str(original),str(destination),limit=75)
    destination.chmod(0o600)
    require(original.stat().st_ino!=destination.stat().st_ino and destination.stat().st_size==q.IMAGE_BYTES and
            digest(destination)==expected,"copy hash or extent mismatch")


class ImageMount:
    def __init__(self, image, where, *, read_only):
        require(image.is_file() and not image.is_symlink() and where.is_dir() and not where.is_symlink(),
                "unowned image or mount path")
        self.image=image
        self.where=where
        self.read_only=read_only
        self.loop=None
        self.mounted=False

    def attach(self):
        require(not io.invoke("image loop lookup","losetup","-j",str(self.image)),"image already attached")
        mode=("--read-only",) if self.read_only else ()
        self.loop=io.invoke("attach owned recovery image","losetup",*mode,"--find","--show","--nooverlap",str(self.image))
        self.verify_loop()

    def verify_loop(self):
        require(self.loop and re.fullmatch(r"/dev/loop\d+",self.loop),"unexpected recovery-loop name")
        sysblock=Path("/sys/class/block")/Path(self.loop).name
        require((sysblock/"loop/backing_file").read_text().strip()==str(self.image) and
                (sysblock/"ro").read_text().strip()==("1" if self.read_only else "0"),"wrong recovery-loop identity")
        return sysblock

    def mount(self):
        self.verify_loop()
        options=("ro,noload," if self.read_only else "")+"nodev,nosuid,noexec"
        before=len(kernel())
        result=capture("sudo","-n","mount","-t","ext4","-o",options,self.loop,str(self.where))
        self.mounted=result["exit"]==0
        result["kernel"]=kernel_since(before,Path(self.loop).name)
        if self.mounted:
            target=io.ordinary_invoke("verify recovery mount","findmnt","-n","-o","SOURCE,OPTIONS","--mountpoint",str(self.where))
            source,actual=target.split()
            require(source==self.loop,"wrong recovery mount source")
            if self.read_only:
                flags=set(actual.split(","))
                require("ro" in flags and bool(flags&{"noload","norecovery"}),"journal disabled mount not verified")
            result["mount"]=target
        return result

    def close(self):
        if self.loop:
            self.verify_loop()
            if self.mounted:
                io.invoke("unmount owned recovery image","umount",str(self.where))
                self.mounted=False
            io.invoke("detach owned recovery image","losetup","-d",self.loop)
            require(not io.invoke("verify recovery loop detached","losetup","-j",str(self.image)),"recovery loop remains")
            self.loop=None


def prequalify(base):
    zip_path=Path(os.environ["EXT4_DIAGNOSTIC_ZIP"])
    require(zip_path.is_file() and digest(zip_path)==FIXTURE_ZIP_SHA,"diagnostic source archive hash")
    ext4=base/"preflight-ext4.img"
    replay=base/"preflight-replay.img"
    where=base/"preflight-mount"
    where.mkdir()
    with ZipFile(zip_path) as bundle, bundle.open("original.ext4.raw.gz") as compressed, ext4.open("xb") as out:
        sized=0
        zero=bytes(2**20)
        with gzip.GzipFile(fileobj=compressed) as image:
            while block:=image.read(len(zero)):
                sized+=len(block)
                require(sized<=q.IMAGE_BYTES,"diagnostic image larger than declared")
                if block==zero:
                    out.seek(len(block),os.SEEK_CUR)
                else:
                    out.write(block)
        require(sized==q.IMAGE_BYTES,"diagnostic image incompletely restored")
        out.truncate(sized)
    require(digest(ext4)==FIXTURE_RAW_SHA,"diagnostic raw image hash")
    ext4.chmod(0o400)
    inspect=ImageMount(ext4,where,read_only=True)
    candidate=None
    try:
        inspect.attach()
        ro=inspect.mount()
        require(ro["exit"]==0,"diagnostic read-only mount refused")
        inspect.close()
        clone(ext4,replay,FIXTURE_RAW_SHA)
        candidate=ImageMount(replay,where,read_only=False)
        candidate.attach()
        replayed=candidate.mount()
        require(replayed["exit"]==0,"diagnostic copy journal replay refused")
        canary=io.ordinary_invoke("hash replay canary","sudo","-n","sha256sum",str(where/"committed")).split()[0]
        require(canary==FIXTURE_CANARY_SHA and digest(ext4)==FIXTURE_RAW_SHA,"diagnostic copy canary or pristine hash mismatch")
        save("qualification",{"original_sha256":FIXTURE_RAW_SHA,"diagnostic_artifact":16388855255,
                              "read_only_mount":ro,"journal_replay_mount":replayed,"canary_sha256":canary})
    finally:
        inspect.close()
        if candidate:
            candidate.close()
    replay.unlink()
    ext4.unlink()


def owned_device():
    token=io.RUN+"-"+secrets.token_hex(8)
    base=TEMP/f"tach122-{token}"
    base.mkdir(mode=0o700)
    return base,q.Fixture(base,token)


def verify_lower_device(fixture, daemon):
    require(fixture.table()==fixture.error,"fault table changed before acquisition")
    address=fixture.loop_owned()
    sysblock=Path("/sys/class/block")/Path(fixture.loop).name
    require((sysblock/"inflight").read_text().split()==["0","0"],"backing loop still has in-flight requests")
    require(not list((sysblock/"holders").iterdir()),"backing loop has active holders")
    for pid in ("self",daemon):
        mounts=io.ordinary_invoke("enumerate mountinfo","sudo","-n","cat",f"/proc/{pid}/mountinfo")
        require(all(line.split()[2]!=address for line in mounts.splitlines()),"backing loop mounted outside the error target")
    references=io.invoke("assert only one loop for source","losetup","-j",str(fixture.image)).splitlines()
    require(len(references)==1 and references[0].split(":",1)[0]==fixture.loop,"another loop can access the source")
    return {"lower":address,"loop":fixture.loop,"inflight":[0,0],"active_table":fixture.error,"mounted_lower":False}


def acquire(fixture, daemon, fault_kernel_start):
    check=io.until(lambda: verify_lower_device(fixture,daemon) if
        (Path("/sys/class/block")/Path(fixture.loop).name/"inflight").read_text().split()==["0","0"] else None,
        12,"lower loop did not drain")
    expected=digest(fixture.image)
    original=EVIDENCE.parent/"tach122-preserved-original.img"
    clone(fixture.image,original,expected)
    original.chmod(0o400)
    sync_evidence(original)
    last=verify_lower_device(fixture,daemon)
    require(check==last and digest(fixture.image)==expected,"original changed during acquisition")
    pack=EVIDENCE/"original.ext4.raw.gz"
    temporary=original.parent/"tach122-image-compress.partial"
    with temporary.open("xb") as stream:
        subprocess.run(("gzip","-1","-c",str(original)),stdout=stream,check=True,timeout=90)
    require(temporary.stat().st_size<64*2**20,"compressed original exceeds bounded artifact size")
    temporary.replace(pack)
    sync_evidence(pack)
    require(verify_lower_device(fixture,daemon)==check and digest(fixture.image)==expected,"source changed before seal")
    save("acquired",{"raw_sha256":expected,"gzip_sha256":digest(pack),"raw_bytes":q.IMAGE_BYTES,
                     "acquisition":check,"backup_mode":"0400","fault_kernel":kernel_since(fault_kernel_start,fixture.map_owned()[0].name)})
    return original,expected


def detach_fault_mapping(fixture):
    fixture.map_owned()
    require(fixture.table()==fixture.error,"original no longer errors before detachment")
    if fixture.mounted:
        fixture.unmount()
    require(fixture.table()==fixture.error,"original table changed while unmounting")
    io.invoke("remove detached error mapping","dmsetup","remove",fixture.name)
    require(not fixture.node.exists(),"unable to remove original mapping")
    fixture.created=False
    fixture.loop_owned()
    io.invoke("detach original lower loop","losetup","-d",fixture.loop)
    require(not io.invoke("verify original detached","losetup","-j",str(fixture.image)),"original remains attached")
    fixture.attached=False


def path_witness(lab,mount,keys):
    source=io.PROBE.replace('ROOT = Path("/state")','ROOT = Path("/inspection/state")',1)
    require(source!=io.PROBE,"path witness roots not adapted")
    return io.probe_document(raw.docker("run","--rm","-i","--network",lab.project+"_storage","--read-only",
                         "--mount",f"type=bind,src={mount},dst=/inspection,readonly","--entrypoint",io.PYTHON,
                         lab.workload_image,"-","stream",*keys,stage="independent read-only copy witness",source=source,timeout=45))


def output_state(pre, seen):
    key=pre["keys"][0]
    a=pre["records"][key]["records"][0]
    b=seen[key]["records"][0]
    if any(b.get(path,{}).get("present") and a[path]!=b[path] for path in ("candidate","exposed")):
        return "digest-or-bytes-differ"
    if any(not b.get(path,{}).get("present") for path in ("candidate","exposed")):
        return "committed-path-not-visible"
    io.png(b,76)
    return "matched"


def raw_payload_present(path,payload):
    with path.open("rb") as stream:
        tail=b""
        while chunk:=stream.read(4*2**20):
            if payload in tail+chunk:
                return True
            tail=(tail+chunk)[-len(payload)+1:]
    return False


def accept_copy(lab, mount, pre, label):
    record=mount.mount()
    if record["exit"]==0:
        filesystem=io.invoke("copy filesystem UUID","blkid","-s","UUID","-o","value",mount.loop)
        require(filesystem==lab.expected_uuid,"copied filesystem UUID differs")
        rows=path_witness(lab,mount.where,pre["keys"])
        record.update({"filesystem_uuid":filesystem,"records":rows,"committed_A":output_state(pre,rows)})
    result=record.get("committed_A","mount-refused")
    save(label,record)
    return result,record


def independent_audit(lab, mount, pre, stopped):
    keys=pre["keys"]
    post={"keys":keys,"records":path_witness(lab,mount.where,keys),"inventory":lab.inventory(),
          "broker":lab.broker(),"outbox":lab.outbox(keys,stopped)}
    differences=io.compare(pre,post)
    save("first-copy-audit",post)
    save("copy-comparison",{"differences":differences})
    require(not differences,"post-copy audit changed committed state")
    require(all(not post["inventory"]["services"][service]["running"] for service in (lab.front,*io.WORKERS)),
            "product started before first copy audit")
    return post


def check_recovered(pre, recovered):
    aa,bb=io.checkpoints(recovered)
    a,b=io.checkpoints(pre)
    io.png(bb,75)
    require(a==aa and bb["attempt"]>b["attempt"] and bb["fence_sha256"]!=b["fence_sha256"] and
            recovered["records"][pre["keys"][1]]["ledger_seal"]==pre["records"][pre["keys"][1]]["ledger_seal"] and
            io.resource_ids(pre)==io.resource_ids(recovered),"recovery changed A, event identity or retained resources")
    require(recovered["broker"]["events"]==pre["broker"]["events"] and recovered["outbox"]==pre["outbox"],
            "recovery changed retained ingress or outbox")
    return bb


def recover_application(lab, pre):
    keys=pre["keys"]
    (lab.witness/"hold-ack").touch(exist_ok=False)
    lab.run("start",lab.front,*io.WORKERS,stage="start retained stream workload on verified copy",timeout=80)
    def marker():
        rows=raw.json_lines(lab.run("logs","--no-color","--no-log-prefix",lab.front,stage="read terminal before ACK marker"))
        return next((row for row in rows if row.get("fixture122")=="terminal-before-ack"),None)
    witnessed=io.until(marker,110,"B terminal receipt did not reach the ACK gate")
    before=lab.witness_all(keys)
    before["keys"]=keys
    before["ack_gate"]=witnessed
    save("committed-before-ack",before)
    b=check_recovered(pre,before)
    require(witnessed=={"fixture122":"terminal-before-ack","sequence":2,"event":keys[1],
                         "attempt":b["attempt"],"digest":b["digest"]} and before["broker"]["ack_floor"]==1,
            "B terminal commit was not independently verified before ACK")
    (lab.witness/"release-ack").touch(exist_ok=False)
    io.until(lambda:lab.broker()["ack_floor"]==2,50,"broker did not confirm B ACK")
    after=lab.witness_all(keys)
    after["keys"]=keys
    save("recovery",after)
    check_recovered(pre,after)
    require(after["broker"]["ack_floor"]==2 and after["broker"]["ack_pending"]==0 and
            after["records"]==before["records"],"B terminal result changed across ACK")


def cleanup_fixture(fixture):
    if fixture.created and fixture.table()==fixture.error:
        detach_fault_mapping(fixture)
    else:
        fixture.close()


def run(report):
    started=monotonic()
    require(io.MODE=="stream" and re.fullmatch(r"\d{4,16}",io.RUN) and
            os.environ["GITHUB_REPOSITORY"]=="Yoruxyv/tachyron" and
            os.environ["GITHUB_RUN_ATTEMPT"]=="1" and os.environ["RUNNER_TEMP"]==str(TEMP),"unapproved runner context")
    require(io.ordinary_invoke("product pin","git","rev-parse","HEAD")==io.PRODUCT and
            io.ordinary_invoke("raw stock witness pin","git","-C",str(io.RAWKIT),"rev-parse","HEAD")==io.RAW_PIN,
            "product or raw witness pin mismatch")
    require(os.uname().machine=="x86_64" and shutil.disk_usage(TEMP).free>=16*2**30,"runner recovery capacity")
    targets={line.split()[0] for line in io.invoke("mapper targets","dmsetup","targets").splitlines()}
    require({"linear","error"}<=targets,"required Linux device-mapper targets missing")
    base,fixture=owned_device()
    docker_root=io.ordinary_invoke("Docker root","docker","--context","default","info","--format","{{.DockerRootDir}}")
    protected=q.mounts(EVIDENCE,docker_root)
    report["stage"]="existing image preflight"
    prequalify(base)
    lab=None
    original=None
    inspect=None
    chosen=None
    acquired=None
    try:
        report["stage"]="prove isolated state volume"
        address=fixture.attach()
        require(all(not identity.startswith(address+" ") for identity in protected.values()),"protected filesystem matches fault device")
        require(isinstance(io.direct(fixture,address,"linear"),str),"uncached control read failed")
        io.invoke("format owned stream volume","mkfs.ext4","-q","-F",str(fixture.node))
        fixture.mount_volume()
        state=fixture.mount/"state"
        io.invoke("allocate owned state","install","-d","-o","10001","-g","10001","-m","0700",str(state))
        expected_uuid=io.invoke("read original UUID","blkid","-s","UUID","-o","value",str(fixture.node))
        save("isolation",{"kernel":os.uname().release,"mapper_uuid":fixture.uuid,"device":address,
                          "filesystem_uuid":expected_uuid,"linear":fixture.linear,"protected":protected})
        lab=io.Lab(base,state,ack_probe=True)
        lab.expected_uuid=expected_uuid
        report["stage"]="qualify healthy stock workload"
        pre=lab.start()
        keys=pre["keys"]
        prehash=save("pre",pre)
        require(monotonic()-started<15*60,"insufficient time budget before fault")
        report["stage"]="inject one mounted block-layer outage"
        before_kernel=len(kernel())
        fixture.activate(fixture.error)
        save("fault",{"pre_sha256":prehash,"active_table":fixture.table(),
                      "direct_errno":io.direct(fixture,address,"error")})
        (lab.witness/"release").touch(exist_ok=False)
        outcome=io.until(lambda:[r for r in lab.markers() if r["fixture122"] in
                   {"stock-upload-refused","stock-upload-indeterminate","stock-upload-accepted"}],30,"stock upload witness missing")
        save("fault-markers",lab.markers())
        during={"markers":outcome,"ledger":lab.rows(keys,ledger_only=True),"broker":lab.broker(),
                "outbox":lab.outbox(keys,pre["inventory"])}
        save("unavailable",during)
        a,b=io.checkpoints(pre)
        da,db=io.checkpoints({"records":during["ledger"],"keys":keys})
        refused=any(r["fixture122"]=="stock-upload-refused" and r["staging_io_error"] for r in outcome)
        require(da["row_sha256"]==a["row_sha256"] and db.get("state")!="succeeded" and
                not any(r["fixture122"]=="stock-upload-accepted" for r in outcome) and
                during["broker"]["ack_floor"]==1 and during["broker"]["events"]==pre["broker"]["events"] and
                during["outbox"]==pre["outbox"],"unsafe outage outcome")
        report["outage_refusal"]="pass" if refused else "inconclusive"
        report["stage"]="acquire immutable image before any mapping restoration"
        lab.stop_writers()
        stopped=lab.inventory()
        require(all(not stopped["services"][s]["running"] for s in (lab.front,*io.WORKERS)),"unconfirmed writer shutdown")
        save("stopped-before-acquisition",stopped)
        original,acquired=acquire(fixture,lab.daemon,before_kernel)
        report["original_acquired"]=True
        report["stage"]="unassisted byte audit"
        view=base/"read-only-inspection"
        view.mkdir()
        inspect=ImageMount(original,view,read_only=True)
        inspect.attach()
        outcome,_=accept_copy(lab,inspect,pre,"unassisted")
        inspect.close()
        report["unassisted_byte_survival"]={"matched":"pass","digest-or-bytes-differ":"fail"}.get(outcome,"inconclusive")
        if outcome!="matched":
            save("raw-payload",{"committed_A_byte_pattern_found":raw_payload_present(original,
                 base64.b64decode(a["exposed"]["data_b64"],validate=True)),"visible_committed_paths":outcome})
        report["stage"]="detach original faulted filesystem"
        detach_fault_mapping(fixture)
        report["stage"]="journal-only fresh-copy mount"
        replay=base/"journal-replay.img"
        clone(original,replay,acquired)
        chosen=ImageMount(replay,fixture.mount,read_only=False)
        chosen.attach()
        outcome,replay_proof=accept_copy(lab,chosen,pre,"journal-replay")
        if outcome=="matched":
            replay_observed=any("recovery complete" in line or "orphan cleanup" in line
                                for line in replay_proof["kernel"])
            report["journal_replay"]="pass" if replay_observed else "copy-verified-replay-unobserved"
        else:
            report["journal_replay"]="fail"
        if outcome=="mount-refused":
            report["stage"]="bounded filesystem repair on separate copy"
            chosen.close()
            repair=base/"filesystem-repair.img"
            clone(original,repair,acquired)
            result=capture("e2fsck","-p",str(repair),timeout=80)
            clean=capture("e2fsck","-fn",str(repair),timeout=80)
            save("filesystem-repair",{"preen":result,"clean_check":clean})
            if result["exit"] in {0,1} and clean["exit"]==0:
                chosen=ImageMount(repair,fixture.mount,read_only=False)
                chosen.attach()
                outcome,_=accept_copy(lab,chosen,pre,"after-filesystem-repair")
                if outcome=="matched":
                    repairs=re.search(r"\b(?:FIXED|SALVAGED|CORRECTED)\b",result["stdout"]+result["stderr"],re.I)
                    report["filesystem_repair"]="pass" if result["exit"]==1 and repairs else "journal-only-or-no-repair-effect"
            if outcome!="matched":
                report["filesystem_repair"]="fail"
        require(outcome=="matched","no verified recovery copy")
        require(q.mounts(EVIDENCE,docker_root)==protected,"protected filesystem identities changed")
        report["stage"]="compare recovery copy before application startup"
        independent_audit(lab,chosen,pre,stopped)
        report["stage"]="explicit stream recovery and terminal-before-ACK gate"
        require(refused,"stock storage refusal was not attributable")
        recover_application(lab,pre)
        report["application_recovery"]="pass"
        report["stage"]="complete"
    finally:
        # Retire only owned resources. The preserved baseline is never repaired.
        cleanup=[]
        if inspect is not None:
            cleanup.append(inspect.close)
        if lab is not None:
            cleanup.extend((lab.stop_writers,lab.cleanup))
        if chosen is not None:
            cleanup.append(chosen.close)
        if fixture.mounted or fixture.created or fixture.attached:
            cleanup.append(lambda:cleanup_fixture(fixture))
        errors=[]
        for action in cleanup:
            try:
                action()
            except (raw.Blocked,q.Blocked,OSError) as error:
                errors.append(str(error))
        report["cleanup"]="pass" if not errors else "inconclusive"
        report["cleanup_errors"]=errors
        if original:
            report["original_unchanged"]=digest(original)==acquired and stat.S_IMODE(original.stat().st_mode)==0o400


if __name__=="__main__":
    verdicts={"unassisted_byte_survival":"unexercised","journal_replay":"unexercised","filesystem_repair":"unexercised",
              "application_recovery":"unexercised","outage_refusal":"unexercised","original_acquired":False,
              "original_unchanged":None,"cleanup":"unexercised","stage":"runner gates","product":io.PRODUCT,
              "harness":os.environ["GITHUB_SHA"]}
    try:
        run(verdicts)
    except (Exception,KeyboardInterrupt) as error:
        problem=str(error) if isinstance(error,(raw.Blocked,q.Blocked)) else type(error).__name__
        verdicts["blocker"]={"reason":problem,"stage":verdicts["stage"],
                            "frames":[[Path(f.filename).name,f.lineno] for f in traceback.extract_tb(error.__traceback__)[-7:]],
                            "failed_commands":[row for row in raw.REPORT["steps"] if row.get("exit") not in (None,0)]}
        if verdicts["stage"].startswith("explicit stream recovery"):
            verdicts["application_recovery"]="inconclusive"
    finally:
        save("completion",verdicts)
        print(json.dumps(verdicts,sort_keys=True))
    raise SystemExit(0 if verdicts["application_recovery"]=="pass" and verdicts["original_unchanged"] and
                     verdicts["cleanup"]=="pass" else 1)
