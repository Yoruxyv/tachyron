"""Private bounded archive transport and single-controller handoff fixture."""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import tarfile

MAX=64*1024*1024
LABEL="com.docker.compose.project"


class Refused(RuntimeError):
    pass


def need(value,code):
    if not value:
        raise Refused(code)


def encode(item):
    return (json.dumps(item,sort_keys=True,separators=(",",":"))+"\n").encode()


def digest(payload):
    return sha256(payload).hexdigest()


def publish(path,payload):
    temp=path.with_suffix(".next")
    with temp.open("wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)
    parent=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def killed(action):
    pid=os.fork()
    if pid==0:
        try:
            action()
        except Exception:
            os._exit(1)
        os.kill(os.getpid(),signal.SIGKILL)
    _,status=os.waitpid(pid,0)
    return os.waitstatus_to_exitcode(status)


def rejected(action):
    try:
        action()
    except Refused as error:
        return str(error)
    raise Refused("unexpected-authorization")


class Custody:
    """A single operator-owned journal, outside both independent deployments."""
    def __init__(self,work,source,target,engine):
        self.path=work/"authority.json"
        self.lock=(work/"authority.lock").open("xb")
        fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.base={"engine":engine,"source":source,"target":target}

    def read(self):
        need(self.path.is_file(),"authority-unavailable")
        item=json.loads(self.path.read_bytes())
        need(all(item.get(k)==v for k,v in self.base.items()),"mismatched-deployment-authority")
        return item

    def set(self,phase,manifest=None):
        previous=self.read()["phase"] if self.path.exists() else None
        transitions={"source":{None},"capturing":{"source"},"retired":{"capturing"},
                     "restoring":{"retired","restoring"},"ready":{"restoring"}}
        need(previous in transitions[phase],"authority-phase-change-refused")
        publish(self.path,encode({**self.base,"phase":phase,"manifest":manifest}))

    def verify(self,project,manifest=None):
        state=self.read()
        if project==self.base["source"]:
            need(state["phase"]=="source","source-retired-or-capture-pending")
        else:
            need(project==self.base["target"] and state["phase"]=="ready" and
                 manifest==state["manifest"],"destination-authority-unconfirmed")

    def target_restore(self,manifest):
        state=self.read()
        need(state["phase"] in {"retired","restoring"} and manifest==state["manifest"],
             "destination-restore-unconfirmed")
        self.set("restoring",manifest)


def validate_archive(path):
    need(path.is_file() and path.stat().st_size<=MAX,"archive-outside-fixture-bound")
    seen={}
    unpacked=0
    with tarfile.open(path,"r:") as archive:
        for item in archive:
            name=PurePosixPath(item.name)
            regular=item.isfile()
            need(not name.is_absolute() and ".." not in name.parts and name not in seen and
                 len(seen)<4096,"unsafe-or-unbounded-archive-path")
            need(regular or item.isdir() or item.islnk(),"unexpected-archive-member-type")
            need(item.mode & 0o7000==0,"unexpected-archive-special-mode")
            if item.islnk():
                target=PurePosixPath(item.linkname)
                need(target in seen and seen[target] in {"file","hardlink"},"unsafe-archive-link")
            unpacked+=item.size
            need(unpacked<=MAX,"unpacked-fixture-bound")
            seen[name]="file" if regular else ("hardlink" if item.islnk() else "directory")
    return {"entries":len(seen),"bytes":path.stat().st_size,"sha256":digest(path.read_bytes())}


def read_manifest(folder):
    marker=folder/"COMPLETE"
    need(marker.is_file(),"capture-incomplete")
    expected=marker.read_text(encoding="ascii").strip()
    raw=(folder/"manifest.json").read_bytes()
    need(digest(raw)==expected,"manifest-digest-mismatch")
    manifest=json.loads(raw)
    for role,info in manifest["archives"].items():
        need(role in {"state","jetstream","outbox"},"unknown-archive-role")
        need(validate_archive(folder/f"{role}.tar")==info,"archive-digest-mismatch")
    need(digest((folder/"logical.json").read_bytes())==manifest["logical_sha256"],"logical-digest-mismatch")
    return manifest,expected


class Transfer:
    def __init__(self,docker,image):
        need(re.fullmatch(r"sha256:[0-9a-f]{64}",image),"helper-image-not-pinned")
        self.docker=docker
        self.image=image

    def validate_volume(self,project,role):
        name=f"{project}_{role}"
        row,=json.loads(self.docker("volume","inspect",name,stage="verify-archive-volume"))
        need(row["Name"]==name and row["Driver"]=="local" and not row["Options"] and
             row["Labels"].get(LABEL)==project and row["Labels"].get("com.docker.compose.volume")==role,
             "foreign-or-unqualified-volume")
        running=self.docker("container","ls","--filter",f"volume={name}","-q",stage="verify-no-volume-writer")
        need(not running,"volume-still-attached-to-running-container")
        attached=self.docker("container","ls","-aq","--filter",f"volume={name}",stage="inspect-stopped-volume-attachments")
        for identity in attached.splitlines():
            labels=json.loads(self.docker("container","inspect","--format","{{json .Config.Labels}}",identity,
                                          stage="verify-volume-attachment-owner"))
            need(labels.get(LABEL)==project,"foreign-volume-attachment")
        return name

    def create(self,project,role):
        name=f"{project}_{role}"
        existing=self.docker("volume","ls","--filter",f"name=^{name}$","-q",stage="verify-no-existing-volume")
        need(not existing,"destination-volume-already-exists")
        result=self.docker("volume","create","--label",f"{LABEL}={project}",
                           "--label",f"com.docker.compose.volume={role}",name,stage="create-empty-scoped-volume")
        need(result==name,"destination-volume-allocation-mismatch")

    def _invoke(self,volume,options,*,before=None,after=None,restore=False):
        spec=f"type=volume,source={volume},target=/archive,volume-nocopy"
        if not restore:
            spec+=",readonly"
        capability=["--cap-add","DAC_OVERRIDE"]
        if restore:
            capability+=["--cap-add","CHOWN","--cap-add","FOWNER"]
        args=["docker","--context","default","run","--rm","--network","none","--read-only",
              "--user","0:0","--cap-drop","ALL",*capability,"--mount",spec]
        if before is not None:
            args.append("-i")
        result=subprocess.run([*args,"--entrypoint","/bin/tar",self.image,*options],
                              stdin=before,stdout=after or subprocess.PIPE,stderr=subprocess.PIPE,
                              check=False,timeout=45)
        need(result.returncode==0,"private-archive-transfer-failed")
        return result.stdout

    def capture(self,project,role,path):
        name=self.validate_volume(project,role)
        with path.open("xb") as handle:
            self._invoke(name,["--sort=name","--format=gnu","-C","/archive","-cf","-","."],after=handle)
            handle.flush()
            os.fsync(handle.fileno())
        return validate_archive(path)

    def restore(self,project,role,path):
        validate_archive(path)
        name=self.validate_volume(project,role)
        # A tar of an empty volume must contain only its root directory.
        packed=self._invoke(name,["-C","/archive","-cf","-","."])
        from io import BytesIO
        with tarfile.open(fileobj=BytesIO(packed),mode="r:") as tar:
            need(len(tar.getmembers())==1 and tar.getmembers()[0].isdir(),"destination-volume-not-empty")
        with path.open("rb") as handle:
            self._invoke(name,["--numeric-owner","-C","/archive","-xpf","-"],before=handle,restore=True)
