"""Qualify an owned, unused file-backed device on a disposable Linux runner."""

import errno
from hashlib import sha256
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys


IMAGE_BYTES = 64 * 2**20
SECTORS = IMAGE_BYTES // 512
CANARY = b"tachyron #122 disposable device qualification\n"


class Blocked(RuntimeError):
    """The prerequisite cannot be demonstrated."""


def require(condition, stage):
    if not condition:
        raise Blocked(stage)


def invoke(stage, *command, limit=20):
    try:
        result = subprocess.run(command, text=True, capture_output=True, check=False, timeout=limit)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise Blocked(f"{stage} {type(exc).__name__}") from None
    if result.returncode:
        tags = [tag for tag in ("permission denied", "operation not permitted", "not found",
                               "no such device", "cannot find", "no more loop devices",
                               "incompatible", "unknown target", "device or resource busy")
                if tag in result.stderr.lower()]
        raise Blocked(f"{stage} exit {result.returncode} {' '.join(tags)}".rstrip())
    return result.stdout.strip()


def direct(node, *, expect_eio=False):
    expected = {}
    mode = (os.O_RDWR if expect_eio else os.O_RDONLY) | os.O_DIRECT
    with mmap.mmap(-1, 4096) as buffer:
        fd = os.open(node, mode)
        try:
            if not expect_eio:
                require(os.preadv(fd, [buffer], 0) == 4096, "direct read length")
                return sha256(buffer).hexdigest()
            for label, operation in (("read", os.preadv), ("write", os.pwritev)):
                try:
                    operation(fd, [buffer], 0)
                except OSError as exc:
                    expected[label] = exc.errno
                else:
                    expected[label] = 0
        finally:
            os.close(fd)
    require(expected == {"read": errno.EIO, "write": errno.EIO}, f"wrong block errno {expected}")
    return expected


def mounts(workdir, docker_root):
    return {str(p): invoke("mount identity", "findmnt", "-n", "-o", "MAJ:MIN,SOURCE,FSTYPE", "-T", str(p))
            for p in ("/", docker_root, workdir)}


class Fixture:
    def __init__(self, workdir, token):
        self.mount = workdir / "mnt"
        self.image = workdir / "owned.img"
        self.name = f"tach122-{token}"
        self.uuid = f"TACHYRON-122-{token}"
        self.node = Path("/dev/mapper") / self.name
        self.loop = None
        self.attached = False
        self.mounted = False
        self.created = False
        self.suspended = False

    def loop_owned(self):
        require(self.loop and re.fullmatch(r"/dev/loop\d+", self.loop), "unexpected loop path")
        device = Path(self.loop)
        require(stat.S_ISBLK(device.stat().st_mode), "not a block loop")
        backing = Path("/sys/class/block") / device.name / "loop/backing_file"
        require(backing.read_text().strip() == str(self.image), "foreign loop backing")
        require((self.image.stat().st_dev, self.image.stat().st_ino) == self.inode, "backing inode changed")
        return f"{os.major(device.stat().st_rdev)}:{os.minor(device.stat().st_rdev)}"

    def map_owned(self):
        dev = self.node.resolve(strict=True)
        require(re.fullmatch(r"dm-\d+", dev.name) and stat.S_ISBLK(dev.stat().st_mode), "unexpected mapper path")
        sysblock = Path("/sys/class/block") / dev.name
        require((sysblock / "dm/uuid").read_text().strip() == self.uuid, "foreign mapper UUID")
        return sysblock, (sysblock / "dev").read_text().strip()

    def table(self):
        self.map_owned()
        return invoke("read fixture table", "dmsetup", "table", self.name)

    def activate(self, table):
        self.map_owned()
        self.loop_owned()
        if not self.suspended:
            invoke("suspend owned map", "dmsetup", "suspend", "--nolockfs", "--noflush", self.name)
            self.suspended = True
        invoke("load owned map", "dmsetup", "load", self.name, "--table", table)
        invoke("resume owned map", "dmsetup", "resume", self.name)
        self.suspended = False
        require(self.table() == table, "wrong active map")

    def attach(self):
        require(not self.node.exists(), "mapper name occupied")
        with self.image.open("xb") as image:
            image.truncate(IMAGE_BYTES)
            os.fsync(image.fileno())
            st = os.fstat(image.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "unexpected backing file identity")
        self.inode = (st.st_dev, st.st_ino)
        require(not invoke("prior loop lookup", "losetup", "-j", str(self.image)), "backing already attached")
        self.loop = invoke("allocate private loop", "losetup", "--find", "--show", "--nooverlap", str(self.image))
        self.attached = True
        self.linear = f"0 {SECTORS} linear {self.loop_owned()} 0"
        self.error = f"0 {SECTORS} error"
        invoke("create owned map", "dmsetup", "create", self.name, "--uuid", self.uuid, "--table", self.linear)
        self.created = True
        sysblock, address = self.map_owned()
        require([path.name for path in (sysblock / "slaves").iterdir()] == [Path(self.loop).name], "wrong mapper dependency")
        require(self.table() == self.linear, "wrong linear table")
        self.mount.mkdir(mode=0o700)
        return address

    def mount_volume(self):
        invoke("mount owned ext4", "mount", "-t", "ext4", "-o", "nodev,nosuid,noexec", str(self.node), str(self.mount))
        self.mounted = True
        expected = self.map_owned()[1]
        actual = invoke("read mounted identity", "findmnt", "-n", "-o", "MAJ:MIN,FSTYPE", "--mountpoint", str(self.mount))
        require(actual.split() == [expected, "ext4"], "mount uses a different device")

    def unmount(self):
        invoke("unmount owned fixture", "umount", str(self.mount))
        self.mounted = False

    def close(self):
        if self.mounted:
            self.unmount()
        if self.created:
            if self.suspended or self.table() != self.linear:
                self.activate(self.linear)
            self.map_owned()
            invoke("remove owned map", "dmsetup", "remove", self.name)
            require(not self.node.exists(), "mapper removal unproved")
        if self.attached:
            self.loop_owned()
            invoke("detach owned loop", "losetup", "--detach", self.loop)
            require(not invoke("detached loop lookup", "losetup", "-j", str(self.image)), "loop still references backing")


def main():
    workdir = Path(sys.argv[1]).resolve(strict=True)
    token = sys.argv[2]
    require(os.geteuid() == 0 and sys.platform == "linux" and os.uname().machine == "x86_64", "runner privilege or architecture")
    require(re.fullmatch(r"[0-9]{4,16}-[0-9a-f]{8,32}", token), "invalid run identity")
    require(workdir.parent == Path("/home/runner/work/_temp") and workdir.name == f"tach122-{token}" and
            workdir.stat().st_mode & 0o077 == 0 and not any(workdir.iterdir()), "not fresh private hosted runner storage")
    fixture = Fixture(workdir, token)
    report = {"status": "blocked", "kernel": os.uname().release, "run_token": token}
    try:
        require(shutil.disk_usage(workdir).free >= 12 * 2**30, "runner disk reserve")
        report["available_bytes"] = shutil.disk_usage(workdir).free
        info = invoke("mapper version", "dmsetup", "version")
        report["dmsetup_version"] = info.splitlines()
        targets = dict(line.split(maxsplit=1) for line in invoke("mapper targets", "dmsetup", "targets").splitlines())
        require({"linear", "error"} <= targets.keys(), "missing linear or error target")
        report["targets"] = {n: targets[n] for n in ("linear", "error")}
        docker_root = invoke("Docker root", "docker", "--context", "default", "info", "--format", "{{.DockerRootDir}}")
        protected = mounts(workdir, docker_root)
        report["protected_mounts"] = protected
        address = fixture.attach()
        report["map"] = {"uuid": fixture.uuid, "device": address, "loop": fixture.loop, "image_bytes": IMAGE_BYTES,
                         "backing_inode": list(fixture.inode), "linear": fixture.linear}
        require(all(not identity.startswith(address+" ") for identity in protected.values()), "mapper covers protected mount")
        invoke("format owned mapper", "mkfs.ext4", "-q", "-F", str(fixture.node))
        fixture.mount_volume()
        with (fixture.mount / "canary").open("xb") as file:
            file.write(CANARY)
            file.flush()
            os.fsync(file.fileno())
        fd = os.open(fixture.mount, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        fixture.unmount()
        before = direct(fixture.node)
        fixture.activate(fixture.error)
        report["active_fault"] = {"table": fixture.table(), "direct_errno": direct(fixture.node, expect_eio=True)}
        fixture.activate(fixture.linear)
        after = direct(fixture.node)
        require(before == after, "raw bytes changed")
        fixture.mount_volume()
        require((fixture.mount / "canary").read_bytes() == CANARY, "ext4 canary changed")
        report["restored"] = {"block_sha256": after, "canary_sha256": sha256(CANARY).hexdigest(),
                              "same_linear_map": fixture.table() == fixture.linear}
        require(mounts(workdir, docker_root) == protected, "protected mount identities changed")
        report["status"] = "qualified"
    except (Blocked, OSError) as exc:
        report["failure"] = str(exc) if isinstance(exc, Blocked) else f"{type(exc).__name__} errno {exc.errno}"
    finally:
        try:
            fixture.close()
        except (Blocked, OSError) as exc:
            report["status"] = "blocked"
            report["cleanup_failure"] = str(exc) if isinstance(exc, Blocked) else f"{type(exc).__name__} errno {exc.errno}"
        else:
            report["cleanup"] = True
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["status"] == "qualified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
