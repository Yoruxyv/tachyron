"""Fixture-only receipt and filesystem fault probe using the stock durable batch."""
import base64
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import grpc
from PIL import Image
from tachyron.processing import build_manifest
from tachyron.processing.processor import output_filename
from tachyron.remote import wire
from tachyron.remote.coordinator import Claim, Session
from tachyron.remote.durable import DurableBatch, _candidate_name, read_replicated_result, verify_terminal_blob
from tachyron.remote.ledger import connect
from tachyron.remote.storage import IntegrityError, Volume, own_directory
from tachyron.remote.replica import own_replicated_volume

STATE = Path("/state")
MIRROR = Path("/result-replica")
CASES = {"readonly", "before", "after", "monitor"}
CONFIG = wire.transform(wire.configured_pipeline())
CTX = SimpleNamespace(is_active=lambda: True)
SERVERS = ["db1", "db2", "db3"]
SOURCE = Path("/inputs")


def check(condition, code):
    if not condition:
        raise RuntimeError(code)


def record(**value):
    print(json.dumps(value, sort_keys=True), flush=True)


def digest(data):
    return sha256(data).hexdigest()


def mount(path):
    matches = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()
               if line.split()[4] == str(path)]
    check(len(matches) == 1, "required-mount-missing")
    fields = matches[0]
    return {"mount_id": fields[0], "device": fields[2], "root": digest(fields[3].encode()),
            "mode": fields[5].split(",")[0], "filesystem": fields[fields.index("-") + 1]}


def requirements():
    first, second = mount(STATE), mount(MIRROR)
    check(first["mount_id"] != second["mount_id"] and first["root"] != second["root"], "same-placement")
    return {"primary": first, "mirror": second}


def killed(checkpoint):
    record(checkpoint=checkpoint)
    os.kill(os.getpid(), signal.SIGKILL)


def arm(volume, boundary):
    if boundary == "before":
        original = volume.prepare_candidate
        def after_prepare(*args):
            original(*args)
            killed("both-candidates-before-cas")
        volume.prepare_candidate = after_prepare
    elif boundary == "after":
        def before_alias(*args):
            killed("confirmed-cas-before-alias")
        volume.expose = before_alias


def output():
    data=BytesIO()
    color = (255,0,0) if CONFIG.output_mode == "RGB" else 76
    with Image.new(CONFIG.output_mode,(256,256),color) as pic:
        pic.save(data,format="PNG")
    return data.getvalue()


def open_batch(ledger, volume, batch_id, resume):
    return DurableBatch(ledger, volume, batch_id, None if resume else build_manifest(SOURCE),
                        None if resume and CONFIG.pipeline == wire.PIPELINE else CONFIG, {"worker1": "f" * 64})


def claim_for(batch):
    session = Session(uuid4().hex, uuid4().hex)
    batch.sessions["worker1"] = session
    claim = batch._assign("worker1", session)
    batch.claims[claim.token] = claim
    session.claim = claim
    return claim


def publish(batch, claim, data):
    temporary = batch.volume.candidates / ".remote-aaaaaaaa"
    fd=os.open(temporary,os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600)
    with os.fdopen(fd,"wb") as synced:
        synced.write(data)
        synced.flush()
        os.fsync(synced.fileno())
    try:
        batch._publish(claim, temporary, len(data), digest(data), CTX)
    finally:
        temporary.unlink(missing_ok=True)


def evidence_row(task):
    return {key: getattr(task, key) for key in ("state", "revision", "attempt", "size", "digest")}


def show_candidate(primary, mirror, task):
    name = _candidate_name(0, task)
    distinct = ((primary.candidates / name).stat().st_dev, (primary.candidates / name).stat().st_ino) != \
        ((mirror / name).stat().st_dev, (mirror / name).stat().st_ino)
    check(distinct, "copies-share-inode")
    for item in (primary.candidates / name, mirror / name):
        Volume.verify(item, task.size, task.digest)


def prepare_case(ledger, volume, case, batch_id):
    batch = open_batch(ledger, volume, batch_id, False)
    claim = claim_for(batch)
    payload = output()
    (volume.root / "fixture-claim.json").write_text(
        json.dumps({key:value for key,value in asdict(claim).items() if key != "entry"}))
    arm(volume, case)
    if case == "readonly":
        unavailable = volume.mirrored_candidates.with_name("temporarily-unavailable")
        volume.mirrored_candidates.rename(unavailable)
        try:
            try:
                publish(batch, claim, payload)
            except wire.IndeterminateError:
                check(batch.halted, "storage-refusal-did-not-fence")
            else:
                raise RuntimeError("unavailable-mirror-accepted")
        finally:
            unavailable.rename(volume.mirrored_candidates)
        task=ledger.read_task(batch_id,0)
        check(task.state=="active" and not list(volume.results.iterdir()),"publish-crossed-storage-refusal")
        record(case=case, unavailable=True, halted=True, authoritative=evidence_row(task), visible=0)
    else:
        publish(batch,claim,payload)
        raise RuntimeError("interruption-hook-missed")


def recover_before(ledger, volume, mirror, batch_id):
    task = ledger.read_task(batch_id, 0)
    stale_name = _candidate_name(0, task)
    check(task.state == "active" and not list(volume.results.iterdir()), "published-before-cas")
    for path in (volume.candidates / stale_name, mirror / stale_name):
        Volume.verify(path,len(output()),digest(output()))
    batch = open_batch(ledger, volume, batch_id, True)
    check(not (volume.candidates / stale_name).exists() and not (mirror / stale_name).exists()
          and not list(volume.results.iterdir()), "orphan-became-visible")
    saved = json.loads((volume.root / "fixture-claim.json").read_text())
    former = Claim(entry=batch.entries[0], **saved)
    try:
        publish(batch, former, output())
    except wire.RejectedError as error:
        check(error.status == grpc.StatusCode.FAILED_PRECONDITION, "wrong-stale-refusal")
    else:
        raise RuntimeError("former-fence-accepted")
    current = claim_for(batch)
    publish(batch, current, output())
    committed = ledger.read_task(batch_id,0)
    check(committed.state == "succeeded" and committed.attempt == task.attempt + 1, "retry-not-committed")
    check(committed.fence != task.fence, "fence-reused")
    verify_terminal_blob(volume,0,committed,batch.entries[0])
    show_candidate(volume, mirror, committed)
    record(case="before-cas-recovery", old=evidence_row(task), terminal=evidence_row(committed),
           stale_refused=True, orphan_unserved=True)


def recover_after(ledger, volume, mirror, batch_id):
    task = ledger.read_task(batch_id,0)
    check(task.state == "succeeded" and not list(volume.results.iterdir()), "missing-post-cas-boundary")
    show_candidate(volume, mirror, task)
    batch = open_batch(ledger,volume,batch_id,True)
    loaded = ledger.read_task(batch_id,0)
    check(loaded == task, "ledger-changed-on-alias-recovery")
    verify_terminal_blob(volume,0,loaded,batch.entries[0])
    record(case="after-cas-recovery", terminal=evidence_row(task), alias_recreated=True)


def damage(path, suffix):
    path.replace(path.with_name(path.name + suffix))
    path.write_bytes(b"corrupt-fixture")


def verify_and_repair(ledger, volume, mirror, batch_id):
    task = ledger.read_task(batch_id,0)
    candidate = _candidate_name(0,task)
    primary, backup = volume.candidates/candidate, mirror/candidate
    public=volume.results/output_filename("red.png")
    expected=public.read_bytes()
    primary.unlink()
    public.unlink()
    check(read_replicated_result(ledger,volume,batch_id,0,pipeline=CONFIG.pipeline)==expected,"degraded-export-did-not-use-mirror")
    batch=open_batch(ledger,volume,batch_id,True)
    verify_terminal_blob(volume,0,task,batch.entries[0])
    original=public.read_bytes()
    check(original==expected,"surviving-mirror-changed-bytes")
    backup.write_bytes(b"corrupt-fixture")
    check(read_replicated_result(ledger,volume,batch_id,0,pipeline=CONFIG.pipeline)==expected,"degraded-export-did-not-use-verified-primary")
    open_batch(ledger,volume,batch_id,True)
    check(backup.read_bytes()==expected,"primary-did-not-repair-mirror")
    primary.write_bytes(b"corrupt-primary")
    backup.write_bytes(b"corrupt-mirror")
    try:
        open_batch(ledger,volume,batch_id,True)
    except IntegrityError:
        pass
    else:
        raise RuntimeError("double-corruption-served")
    check(not public.exists() and ledger.read_task(batch_id,0)==task,"corruption-false-success")
    record(case="loss-and-corruption",missing_primary_recovered=True,corrupt_mirror_repaired=True,
           both_bad_refused=True,alias_absent=True,terminal=evidence_row(task),png=base64.b64encode(original).decode())
def main():
    action, case, batch_id = sys.argv[1:]
    check(case in CASES and len(batch_id)==32 and bytes.fromhex(batch_id),"invalid-fixture-case")
    mounts = requirements()
    if action == "setup":
        for name in CASES:
            (STATE/name).mkdir(mode=0o700,exist_ok=True)
            (MIRROR/name).mkdir(mode=0o700,exist_ok=True)
        record(case=action, mounts=mounts)
        return
    if action in {"export", "export-no-authority"}:
        result=subprocess.run([sys.executable, "-m", "tachyron.remote", "replicated-result",
            "--state=/state", "--batch-id", batch_id, "--ordinal", "0",
            "--cassandra=db1","--cassandra=db2","--cassandra=db3"],capture_output=True,timeout=28)
        if action=="export-no-authority":
            check(result.returncode==1 and not result.stdout,"lost-authority-returned-result-bytes")
            record(refused=True,stdout_bytes=0)
        else:
            check(result.returncode==0 and result.stdout,"cli-verified-export-failed")
            record(png=base64.b64encode(result.stdout).decode())
        return
    if action == "real-read":
        with connect(SERVERS) as ledger:
            task=ledger.read_task(batch_id,0)
            primary=SimpleNamespace(candidates=STATE/"candidates")
            show_candidate(primary,MIRROR/"candidates",task)
            data=(STATE/"results"/output_filename("red.png")).read_bytes()
            check(len(data)==task.size and digest(data)==task.digest,"real-cli-output-digest")
            record(terminal=evidence_row(task),pipeline=CONFIG.pipeline,png=base64.b64encode(data).decode())
        return
    if action == "read-only":
        try:
            with own_replicated_volume(STATE/case,MIRROR/case):
                raise RuntimeError("read-only-mirror-accepted")
        except OSError as error:
            check(error.errno==30 and mount(MIRROR)["mode"]=="ro","wrong-mount-refusal")
            record(error="EROFS",mirror="ro")
        return
    if action == "legacy-refuses-replica":
        with own_directory(STATE) as locked:
            try:
                Volume(locked).seal(batch_id,None,CONFIG)
            except ValueError:
                record(selection_refused=True)
                return
        raise RuntimeError("single-copy-opened-replica-seal")
    with own_replicated_volume(STATE/case,MIRROR/case) as volume, connect(SERVERS) as ledger:
        mirror=volume.mirrored_candidates
        if action=="prepare":
            prepare_case(ledger,volume,case,batch_id)
        elif action=="recover-before":
            recover_before(ledger,volume,mirror,batch_id)
        elif action=="recover-after":
            recover_after(ledger,volume,mirror,batch_id)
        elif action=="faults":
            verify_and_repair(ledger,volume,mirror,batch_id)
        else:
            raise RuntimeError("unknown-action")


if __name__=="__main__":
    try:
        main()
    except Exception as error:
        import traceback
        stack=traceback.extract_tb(error.__traceback__)
        record(failure=type(error).__name__,code=str(error) if type(error) is RuntimeError else "",
               frames=[{"file":Path(frame.filename).name,"line":frame.lineno,"function":frame.name} for frame in stack[-5:]])
        raise SystemExit(1) from None
