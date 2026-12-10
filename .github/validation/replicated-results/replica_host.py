"""Host one scoped #119 stock batch experiment on a free Linux runner."""
import base64
import importlib
import json
import os
import re
import sys
import traceback
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from scripts.compose_preflight import compose_command, compose_env, deployment_selection

raw = importlib.import_module("raw-lane")
PROBE = Path(__file__).with_name("replica_probe.py").read_text(encoding="utf-8")
EVIDENCE = Path(os.environ["EVIDENCE"])
WORK = EVIDENCE.parent
PRODUCT = os.environ["PRODUCT_SHA"]
PIPELINE=os.environ["LANE"]
PROJECT = "tachyron-replica-" + os.environ["GITHUB_RUN_ID"] + "-"+PIPELINE
OVERLAY = Path.cwd() / "compose.distributed.result-replica.yaml"
RGB=Path.cwd()/"compose.rgb.batch.yaml"
REPORT = {"product": PRODUCT, "observations": {}}


def need(condition, code):
    raw.require(condition, code)


def initialize():
    env_file, dataset, workload = raw.prepare_fixture(WORK, "batch")
    (dataset/"blue.jpg").unlink()
    override = WORK/"readonly.compose.json"
    override.write_text('{"services":{"coordinator":{"volumes":["result-replica:/result-replica:ro"]}}}')
    plan = deployment_selection("batch", PROJECT, False, False, False, env_file)
    args, settings = compose_command(plan, compose_env(plan))
    args += ["-f", str(OVERLAY)]

    if PIPELINE=="rgb":
        args += ["-f", str(RGB)]
    def run(*command, access="rw", stage="compose-observation", **options):
        additions=("-f",str(override)) if access=="ro" else ()
        return raw.docker(*args, *additions,*command,env=settings,stage=stage,**options)

    model = json.loads(run("config", "--format", "json", "--no-path-resolution", stage="render-fixture-overlay"))
    need(set(model["services"]) == {"coordinator","db1","db2","db3","worker1","worker2"} and
         not any(svc.get("ports") for svc in model["services"].values()), "unexpected-model")
    return run, model, (*plan.files, OVERLAY, *((RGB,) if PIPELINE=="rgb" else ())), workload


def invoke(run, action, case, batch_id, *, kill=False, access="rw"):
    print(f"probe {action} {case}",flush=True)
    outcome=run("run","--rm","--no-deps","-T","--entrypoint",raw.PYTHON,"coordinator",
                "-",action,case,batch_id,source=PROBE,timeout=95,access=access,
                accepted=(0,1,137),stage=f"execute-{action}-{case}")
    rows=raw.json_lines(outcome)
    if not rows:
        raise raw.Blocked("probe-emitted-no-observation")
    if rows[-1].get("failure"):
        REPORT["probe_failure"]=rows[-1]
        raise raw.Blocked("probe-reported-failure")
    report=rows[-1]
    if kill:
        needed={"before":"both-candidates-before-cas","after":"confirmed-cas-before-alias"}[case]
        step=raw.REPORT["steps"][-1]
        need(report.get("checkpoint")==needed and step["exit"]==137,"process-interrupt-not-observed")
        report["exit_code"]=step["exit"]
    else:
        need(raw.REPORT["steps"][-1]["exit"]==0,"unexpected-probe-process-status")
    return report


def verify_png(row, filename):
    png=base64.b64decode(row.pop("png"),validate=True)
    need(sha256(png).hexdigest()==row["terminal"]["digest"] and len(png)==row["terminal"]["size"],
         "recovered-bytes-dont-match-authority")
    rgb=PIPELINE=="rgb"
    with Image.open(BytesIO(png)) as image:
        expected=((255,255),(0,0),(0,0)) if rgb else (76,76)
        need((image.format,image.mode,image.size,image.getextrema())==
              ("PNG","RGB" if rgb else "L",(256,256),expected),"independent-pixel-parity")
        row["decoded_sha256"]=sha256(image.tobytes()).hexdigest()
    (EVIDENCE/filename).write_bytes(png)


def exercise(run, workload):
    readonly, before, after, monitor = [raw.uuid4().hex for _ in range(4)]
    run("up","-d","db1","db2","db3",stage="start-stock-cassandra",timeout=440)
    REPORT["ring"] = raw.ring(run, PROJECT, ("db1","db2","db3"))
    run("build","coordinator","worker1","worker2",stage="build-stock-coordinator-and-worker",timeout=330)
    run("up","-d","--no-build","coordinator","worker1","worker2",stage="start-production-overlay-workload",timeout=330)
    run("wait","coordinator",stage="wait-for-terminal-coordinator",timeout=120)
    observe=REPORT["observations"]
    live=invoke(run,"real-read","monitor",workload)
    verify_png(live,"cli.png")
    observe["real_cli"]=live
    exported=invoke(run,"export","monitor",workload)
    output=base64.b64decode(exported["png"],validate=True)
    need(output==(EVIDENCE/"cli.png").read_bytes(),"real-verified-export-changed-output")
    observe["verified_cli_export"]={"sha256":sha256(output).hexdigest(),"bytes":len(output)}
    observe["legacy_refusal"]=invoke(run,"legacy-refuses-replica","monitor",workload)
    observe["mounts"] = invoke(run,"setup","monitor",monitor)["mounts"]
    observe["read_only_mirror"] = invoke(run,"read-only","readonly",readonly,access="ro")
    observe["unavailable_mirror"] = invoke(run,"prepare","readonly",readonly)
    observe["interrupted_before_cas"] = invoke(run,"prepare","before",before,kill=True)
    observe["reconciled_before_cas"] = invoke(run,"recover-before","before",before)
    observe["interrupted_after_cas"] = invoke(run,"prepare","after",after,kill=True)
    observe["reconciled_after_cas"] = invoke(run,"recover-after","after",after)
    loss=invoke(run,"faults","after",after)
    verify_png(loss,"recovered.png")
    observe["storage_faults"]=loss
    run("kill","-s","SIGKILL","db2","db3",stage="remove-cassandra-authority")
    observe["unavailable_authority"]=invoke(run,"export-no-authority","monitor",workload)
    resources=raw.resources(PROJECT)
    need(f"{PROJECT}_result-replica" in resources["volume"] and f"{PROJECT}_state" in resources["volume"],
         "independent-volumes-not-found")
    REPORT["scoped_inventory"]=resources
    REPORT["volume_observations"]={}
    for role in ("result-replica","state"):
        name=f"{PROJECT}_{role}"
        data,=json.loads(raw.docker("volume","inspect",name,stage="verify-result-volume"))
        need(data["Driver"]=="local" and not data.get("Options"),"nonlocal-storage")
        REPORT["volume_observations"][role]={"name":name,"driver":data["Driver"]}


def main():
    before=raw.list_inventory(raw.docker)
    REPORT["before"]=before
    try:
        need(raw.execute("git","rev-parse","HEAD",stage="verify-product-pin")==PRODUCT,"wrong-product-commit")
        REPORT["stock_inputs"]={name:sha256(Path(name).read_bytes()).hexdigest()
            for name in ("compose.distributed.yaml","apps/server/Dockerfile.distributed","apps/server/uv.lock",
                         "apps/server/tachyron/remote/durable.py","apps/server/tachyron/remote/storage.py",
                         "apps/server/tachyron/remote/ledger.py","apps/server/tachyron/remote/replica.py",
                         "compose.distributed.result-replica.yaml","compose.rgb.batch.yaml")}
        REPORT["runtime"]={"kernel":os.uname().release,"arch":os.uname().machine,
            "docker":raw.docker("version","--format","{{.Server.Version}}"),
            "compose":raw.docker("compose","version","--short")}
        run, model, paths, workload=initialize()
        try:
            exercise(run,workload)
        finally:
            raw.scoped_cleanup(run,PROJECT,SimpleNamespace(files=paths),model)
    except (Exception, KeyboardInterrupt) as error:
        REPORT["failure"]=str(error) if isinstance(error,(raw.Blocked,RuntimeError)) else type(error).__name__
        REPORT["failure_location"]=[{"file":Path(frame.filename).name,"line":frame.lineno,"function":frame.name}
                                    for frame in traceback.extract_tb(error.__traceback__)[-5:]]
    finally:
        REPORT["after"]=raw.list_inventory(raw.docker)
        REPORT["passed"]=REPORT["before"]==REPORT["after"] and "failure" not in REPORT
        REPORT["steps"]=raw.REPORT["steps"]
        (EVIDENCE/"replica-evidence.json").write_text(json.dumps(REPORT,indent=2)+"\n")
    return 0 if REPORT["passed"] else 1


if __name__=="__main__":
    raise SystemExit(main())
