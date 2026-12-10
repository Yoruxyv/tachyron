"""Own a disposable QEMU guest, record preflight, and control its reset via QMP."""
from contextlib import suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(os.environ["RUNNER_TEMP"]).resolve() / "tachyron-122"
E = ROOT / "evidence"
GIB = 2**30
IMAGE_VERSION = "20261203"
IMAGE = "ubuntu-24.04-minimal-cloudimg-amd64.img"
URL = f"https://cloud-images.ubuntu.com/minimal/releases/noble/release-{IMAGE_VERSION}"
MODE = os.environ.get("LANE", "qualification")
PRODUCT = os.environ["PRODUCT_SHA"]
REPORT = {"product": PRODUCT, "harness": os.environ["GITHUB_SHA"], "lane": MODE, "image_release": IMAGE_VERSION,
          "runner_image": os.environ.get("ImageVersion"), "steps": []}


class Blocked(RuntimeError):
    pass


def require(result, key):
    if not result:
        raise Blocked(key)


def raw(args, stage, *, timeout=45, cwd=None, source=None, accepted=(0,)):
    try:
        r = subprocess.run(args, text=True, input=source, capture_output=True, timeout=timeout, cwd=cwd)
    except (OSError, subprocess.TimeoutExpired) as error:
        REPORT["steps"].append({"stage": stage, "exception": type(error).__name__})
        raise Blocked(stage) from None
    tag = re.search(r"(?m)^qualifier-phase:([a-z-]+)$", r.stderr)
    REPORT["steps"].append({"stage": stage, "exit": r.returncode, **({"qualifier":tag[1]} if tag else {})})
    require(r.returncode in accepted, stage)
    return r.stdout


def keep(name, data):
    """Sync the witness on the outer volume only."""
    with (E / name).open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(E, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return sha256(data).hexdigest()


def qa():
    require(os.environ["GITHUB_REPOSITORY"] == "Yoruxyv/tachyron", "unexpected-repository")
    require(os.environ.get("GITHUB_RUN_ATTEMPT") == "1" and sys.platform == "linux", "unexpected-runner")
    require(os.uname().machine == "x86_64" and len(os.sched_getaffinity(0)) >= 4, "host-cpu")
    mem = int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]) * 1024
    free = shutil.disk_usage(ROOT).free
    require(mem >= 12 * GIB and free >= 24 * GIB, "outer-headroom")
    require(raw(["git","rev-parse","HEAD"], "product-pin", cwd=Path.cwd()).strip() == PRODUCT, "product-mismatch")
    REPORT["outer"] = {"available_memory_bytes":mem,"available_bytes":free,"cpus":len(os.sched_getaffinity(0)),
                       "boot_id_sha256":sha256(Path("/proc/sys/kernel/random/boot_id").read_bytes()).hexdigest(),
                       "fs":raw(["findmnt","-T",str(ROOT),"-n","-o","FSTYPE,OPTIONS"],"outer-filesystem").strip()}
    REPORT["qemu_version"] = raw(["qemu-system-x86_64","--version"],"qemu-version").splitlines()[0]
    for name in ("SHA256SUMS", "SHA256SUMS.gpg", IMAGE):
        raw(["curl","--fail","--silent","--show-error","--location","--retry","2","--max-time","150",
             "-o", str(ROOT / name), URL+"/"+name], "signed-image-fetch-"+name, timeout=195)
    raw(["gpgv","--keyring","/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg",
         "SHA256SUMS.gpg","SHA256SUMS"],"verify-canonical-signature",cwd=ROOT)
    digest, = [p[0] for line in (ROOT/"SHA256SUMS").read_text().splitlines()
               if len(p := line.split()) == 2 and p[1].lstrip("*") == IMAGE]
    d = sha256()
    with (ROOT/IMAGE).open("rb") as stream:
        while chunk := stream.read(1024*1024):
            d.update(chunk)
    require(d.hexdigest() == digest, "guest-image-digest")
    require(digest == "104057a8e744fa36b713544e6b8e73dc7af2ecbfd4fc24914b518b708906041d", "immutable-image-pin")
    REPORT["image_sha256"] = digest
    os.chmod(ROOT / IMAGE, 0o400)


class Guest:
    def __init__(self):
        self.token = uuid4().hex[:10]
        self.serial = "tach122-" + self.token
        self.qmp = ROOT / "qmp"
        self.start = time.monotonic()
        self.proc = None
        self.port = 0

    def boot(self):
        raw(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(ROOT/"key")],"guest-ephemeral-key")
        key = (ROOT/"key.pub").read_text().strip()
        (ROOT/"cloud-config").write_text(
            "#cloud-config\nusers:\n  - name: witness\n    lock_passwd: true\n"
            "    shell: /bin/bash\n    sudo: ALL=(ALL) NOPASSWD:ALL\n    ssh_authorized_keys:\n"
            f"      - {key}\nssh_pwauth: false\ndisable_root: true\n")
        (ROOT/"cloud-meta").write_text(f"instance-id: {self.token}\nlocal-hostname: guest-{self.token}\n")
        net = """version: 2
ethernets:
  control:
    match:
      macaddress: '52:54:00:12:22:01'
    set-name: control
    dhcp4: true
    dhcp4-overrides:
      use-routes: false
      use-dns: false
"""
        if MODE != "qualification":
            net += """  packages:
    match:
      macaddress: '52:54:00:12:22:02'
    set-name: packages
    dhcp4: true
    optional: true
"""
        (ROOT/"cloud-net").write_text(net)
        raw(["cloud-localds",f"--network-config={ROOT/'cloud-net'}",str(ROOT/"seed.img"),
             str(ROOT/"cloud-config"),str(ROOT/"cloud-meta")],"seed-create")
        raw(["qemu-img","create","-f","qcow2","-F","qcow2","-b",str(ROOT/IMAGE),str(ROOT/"os.qcow2"),"8G"],"guest-root")
        raw(["qemu-img","create","-f","raw",str(ROOT/"volumes.raw"),"14G"],"guest-data")
        # Explicit separate read-only backing firmware and writable private variable store.
        firmware = Path("/usr/share/OVMF/OVMF_CODE_4M.fd")
        variables = Path("/usr/share/OVMF/OVMF_VARS_4M.fd")
        require(firmware.is_file() and variables.is_file(), "uefi-firmware")
        shutil.copyfile(variables, ROOT/"uefi-vars")
        accel = "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        # Qualification can operate with no egress. The workload variant pulls pinned
        # packages during bootstrap, then disables its distinct outbound link.
        control = f"user,id=control,restrict=on,ipv6=off,hostfwd=tcp:127.0.0.1:{self.port}-:22"
        args = ["qemu-system-x86_64","-machine","q35","-accel",accel,
                "-cpu","host" if accel == "kvm" else "max","-m","9216","-smp","3",
                "-display","none","-monitor","none","-serial",f"file:{ROOT/'serial.log'}",
                "-qmp",f"unix:{self.qmp},server=on,wait=off",
                "-drive",f"if=pflash,format=raw,readonly=on,file={firmware}",
                "-drive",f"if=pflash,format=raw,file={ROOT/'uefi-vars'}",
                "-drive",f"if=none,id=osdisk,file={ROOT/'os.qcow2'},format=qcow2,cache=none",
                "-device","virtio-blk-pci,drive=osdisk",
                "-drive",f"if=none,id=store,file={ROOT/'volumes.raw'},format=raw,cache=none",
                "-device",f"virtio-blk-pci,drive=store,serial={self.serial}",
                "-drive",f"if=virtio,file={ROOT/'seed.img'},format=raw,readonly=on",
                "-netdev",control,"-device","virtio-net-pci,id=control-nic,netdev=control,mac=52:54:00:12:22:01"]
        if MODE != "qualification":
            args.extend(("-netdev","user,id=packages,net=10.0.3.0/24,ipv6=off",
                         "-device","virtio-net-pci,id=packages-nic,netdev=packages,mac=52:54:00:12:22:02"))
        with (ROOT/"qemu-stderr.log").open("wb") as logs:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=logs, stderr=logs,
                                         start_new_session=True)
        REPORT["guest"] = {"accelerator_requested":accel,"vcpus":3,"memory_mib":9216,"firmware":"OVMF-4M",
                           "root":"qcow2","data":"raw","os_disk_gib":8,"workload_disk_gib":14,
                           "device_serial":self.serial,"net_control":"restricted-slirp-127.0.0.1"}
        self.wait("first-boot", 420)
        hello, _, _ = self.command("query-block")
        dbs = {item["device"]:item["inserted"]["cache"] for item in hello
               if item.get("device") in ("osdisk","store") and "inserted" in item}
        require(set(dbs) == {"osdisk","store"}, "guest-block-devices")
        require(all(cache["direct"] and not cache["no-flush"] for cache in dbs.values()), "guest-flush-cache")
        REPORT["guest"]["cache"] = dbs
        kvm, _, _ = self.command("query-kvm")
        require(kvm["enabled"] == (accel == "kvm"), "accelerator-mismatch")
        REPORT["guest"]["accelerator"] = "kvm" if kvm["enabled"] else "tcg"
        REPORT["guest"]["boot"] = self.identity("initial-identity")
        require(REPORT["guest"]["boot"]["cpus"] == 3 and
                int(REPORT["guest"]["boot"]["meminfo"][0].split()[1]) >= 8_900_000, "guest-cpu-memory-budget")
        REPORT["guest"]["initial_qemu_vmhwm"] = next(line for line in
            Path(f"/proc/{self.proc.pid}/status").read_text().splitlines() if line.startswith("VmHWM:"))

    def ssh_command(self):
        return ["ssh","-p",str(self.port),"-i",str(ROOT/"key"),"-o","IdentitiesOnly=yes","-o","BatchMode=yes",
                "-o","ConnectTimeout=3","-o","StrictHostKeyChecking=accept-new",
                "-o",f"UserKnownHostsFile={ROOT/'known-hosts'}","witness@127.0.0.1"]

    def ssh(self, command, stage, *, timeout=45, source=None):
        return raw([*self.ssh_command(),command],stage,timeout=timeout,source=source)

    def wait(self, stage, seconds):
        start = time.monotonic()
        while time.monotonic() - start < seconds:
            require(self.proc is not None and self.proc.poll() is None, "qemu-exited-before-"+stage)
            try:
                cand = subprocess.run([*self.ssh_command(),"cloud-init status --wait >/dev/null && echo ready"],
                                      timeout=12, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                if cand.returncode == 0 and cand.stdout.strip() == "ready":
                    REPORT["steps"].append({"stage":stage,"elapsed_seconds":time.monotonic()-start})
                    return
            except subprocess.TimeoutExpired:
                pass
            time.sleep(1.5)
        raise Blocked(stage+"-budget")

    def identity(self, stage):
        got = self.ssh("cat /proc/sys/kernel/random/boot_id && uname -r && nproc && head -2 /proc/meminfo", stage).splitlines()
        require(len(got) == 5 and re.fullmatch("[0-9a-f-]{36}",got[0]), "guest-identity")
        return {"boot_id":got[0],"kernel":got[1],"cpus":int(got[2]),"meminfo":got[3:]}

    def command(self, name, args=None, *, wait_reset=False):
        require(self.proc is not None and self.proc.poll() is None, "unowned-emulator")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
            s.settimeout(16)
            s.connect(str(self.qmp))
            with s.makefile("rwb", buffering=0) as wire:
                greeting = json.loads(wire.readline(1_000_000))
                require("QMP" in greeting, "invalid-qmp-peer")
                def send(frame):
                    wire.write(json.dumps(frame).encode()+b"\r\n")
                send({"execute":"qmp_capabilities","id":"cap"})
                require(json.loads(wire.readline(1_000_000)).get("id") == "cap", "qmp-capabilities")
                argv = {"execute":name,"id":"request"}
                if args is not None:
                    argv["arguments"] = args
                send(argv)
                answer, events = None, []
                for _ in range(22):
                    row = json.loads(wire.readline(1_000_000))
                    if "event" in row:
                        events.append(row)
                    if row.get("id") == "request":
                        require("return" in row, "qmp-command-"+name)
                        answer = row
                    reset_seen = any(event["event"]=="RESET" for event in events)
                    if answer is not None and (not wait_reset or reset_seen):
                        return answer["return"], events, greeting["QMP"]["version"]
                raise Blocked("qmp-response-bound")

    def qualify_storage(self):
        # This script executes inside the disposable guest via its owned host-forward.
        commands = fr'''set -Eeuo pipefail
phase=disk-identity
trap 'printf "qualifier-phase:%s\n" "$phase" >&2' ERR
disk=/dev/disk/by-id/virtio-{self.serial}
test -b "$disk"
test "$(lsblk -dn -o SERIAL "$disk")" = '{self.serial}'
test "$(sudo blockdev --getsize64 "$disk")" = '15032385536'
test "$(lsblk -dn -o TYPE "$disk")" = disk
test -z "$(lsblk -dn -o MOUNTPOINT "$disk")"
phase=format
sudo mkfs.ext4 -q -F -L tachyron122 "$disk"
sudo mkdir /lab
uuid=$(sudo blkid -s UUID -o value "$disk")
test -n "$uuid"
printf 'UUID=%s /lab ext4 defaults,noatime 0 2\n' "$uuid" | sudo tee -a /etc/fstab >/dev/null
phase=mount
sudo mount /lab
sudo chown witness:witness /lab
phase=canary
python3 -c 'import os; f=open("/lab/confirmed-canary", "xb"); f.write(b"guest fixture\n"); f.flush(); os.fsync(f.fileno()); f.close(); d=os.open("/lab",os.O_RDONLY); os.fsync(d); os.close(d)'
phase=verify
findmnt -n -o SOURCE,UUID,FSTYPE,OPTIONS /lab
cat /sys/block/"$(lsblk -dn -o KNAME "$disk")"/queue/write_cache
df -PB1 /lab | tail -1
'''
        got = self.ssh("bash -s","guest-ext4-and-sync",timeout=120,source=commands).strip().splitlines()
        require(len(got)==3 and " ext4 " in got[0] and "noatime" in got[0], "guest-ext4-verification")
        free = int(got[2].split()[3])
        require(free >= 11 * GIB, "workload-disk-headroom")
        REPORT["guest"]["filesystem"] = got[0]
        REPORT["guest"]["write_cache"] = got[1]
        REPORT["guest"]["available_bytes"] = free
        REPORT["guest"]["qualification_seconds"] = time.monotonic()-self.start
        require(time.monotonic()-self.start <= 540, "guest-ready-budget")

    def close(self):
        if self.proc is None:
            return
        # Never act on a PID loaded from disk and never issue a host reboot.
        if self.proc.poll() is None:
            with suppress(Exception):
                self.command("quit")
        try:
            self.proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=8)
        REPORT["owned_guest_stopped"] = self.proc.poll() is not None


def main():
    require(MODE == "qualification", "qualification-only-harness")
    qa()
    guest = Guest()
    try:
        guest.boot()
        guest.qualify_storage()
        REPORT["status"] = "qualified"
        REPORT["workload_created"] = False
        REPORT["fault_attempted"] = False
    finally:
        guest.close()


if __name__ == "__main__":
    ROOT.mkdir(mode=0o700)
    E.mkdir(mode=0o700)
    try:
        main()
    except (Exception, KeyboardInterrupt) as err:
        REPORT["status"] = "blocked"
        REPORT["detail"] = str(err) if isinstance(err, Blocked) else type(err).__name__
    finally:
        # Boot logs can contain a NoCloud public-key line. Seal only selected data.
        keep("guest-qualification.json", (json.dumps(REPORT, indent=2)+"\n").encode())
        print(json.dumps({"status":REPORT["status"], "detail":REPORT.get("detail"),
                          "guest":REPORT.get("guest")}, sort_keys=True))
    raise SystemExit(0 if REPORT["status"]=="qualified" else 1)
