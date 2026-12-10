"""Filesystem-only diagnostic for an isolated, mounted ext4 dm-error interruption."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import qualify as q


q.IMAGE_BYTES = 2 * 2**30
q.SECTORS = q.IMAGE_BYTES // 512
CANARY = b"verified before EIO\n" * 256
PENDING = b"unconfirmed during EIO\n" * 1024


def digest(path):
    with path.open("rb") as stream:
        return __import__("hashlib").file_digest(stream,"sha256").hexdigest()


def capture(stage, *command, timeout=60):
    result=subprocess.run(command,text=True,errors="replace",capture_output=True,timeout=timeout,check=False)
    return {"stage":stage,"exit":result.returncode,"stdout":result.stdout[-24000:],"stderr":result.stderr[-12000:]}


def kernel():
    return q.invoke("snapshot kernel diagnostics","dmesg","--notime").splitlines()


def tail_kern(since, device, extra=()):
    markers=(device,"EXT4-fs","JBD2","I/O error","journal",*extra)
    return [line for line in kernel()[since:] if any(term.lower() in line.lower() for term in markers)][-120:]


def sync_dir(path):
    fd=os.open(path,os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def observation(mount):
    result={}
    for name in ("committed","pending"):
        path=mount/name
        result[name]={"sha256":digest(path),"bytes":path.stat().st_size} if path.is_file() else None
    return result


def checked_mount(image, where, *, read_only):
    flags = ("--read-only",) if read_only else ()
    loop=q.invoke("attach disposable inspection copy","losetup",*flags,"--find","--show","--nooverlap",str(image))
    q.require(re.fullmatch(r"/dev/loop\d+",loop),"unexpected inspection loop")
    sysloop=Path("/sys/class/block")/Path(loop).name
    q.require((sysloop/"loop/backing_file").read_text().strip()==str(image),"inspection loop points elsewhere")
    q.require((sysloop/"ro").read_text().strip()==("1" if read_only else "0"),"unexpected loop write policy")
    mounted=False
    try:
        options="ro,noload,nodev,nosuid,noexec" if read_only else "nodev,nosuid,noexec"
        since=len(kernel())
        answer=capture("mount ext4","mount","-t","ext4","-o",options,loop,str(where))
        mounted=answer["exit"]==0
        if mounted:
            answer["files"]=observation(where)
            dev=q.invoke("inspection mount","findmnt","-n","-o","SOURCE,OPTIONS","--mountpoint",str(where))
            q.require(dev.split()[0]==loop,"inspection mount mismatch")
            if read_only:
                options_set=set(dev.split()[1].split(","))
                q.require("ro" in options_set and bool({"noload","norecovery"}&options_set),"inspection mount can mutate journal")
            answer["actual_mount"]=dev
        answer["kernel"]=tail_kern(since,Path(loop).name)
        return answer
    finally:
        if mounted:
            q.invoke("unmount verified inspection device","umount",str(where))
        q.require((sysloop/"loop/backing_file").read_text().strip()==str(image),"inspection loop identity changed")
        q.invoke("detach inspection loop","losetup","-d",loop)
        q.require(not q.invoke("verify inspection loop detached","losetup","-j",str(image)),"inspection loop remains")


def copy_image(src,dst, expected):
    q.invoke("make independent image copy","cp","--sparse=always","--reflink=never",str(src),str(dst),limit=100)
    dst.chmod(0o600)
    q.require(src.stat().st_ino!=dst.stat().st_ino and digest(dst)==expected,"copy identity")


def main():
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve(strict=True)
    token=sys.argv[3]
    q.require(os.geteuid()==0 and os.uname().machine=="x86_64" and re.fullmatch(r"\d{4,16}-[0-9a-f]{16}",token),"runner gate")
    q.require(work.parent==out.parent==Path("/home/runner/work/_temp") and work!=out and
              work.name==f"tach122-{token}" and out.name=="ext4-122-evidence" and
              work.stat().st_mode&0o077==0 and not any(work.iterdir()),"owned fresh fixture boundary")
    q.require(shutil.disk_usage(work).free>=14*2**30,"filesystem budget")
    fixture=q.Fixture(work,token)
    detached=False
    report={"kernel_release":os.uname().release,"protocol":"mounted ext4 result-like fsync"}
    try:
        protected=q.mounts(out,"/var/lib/docker")
        start=len(kernel())
        address=fixture.attach()
        sysdev=fixture.map_owned()[0].name
        q.require(not any(v.startswith(address+" ") for v in protected.values()),"protected filesystem is mapped")
        report["mapping"]={"device":address,"node":sysdev,"linear":fixture.linear,"error":fixture.error,
                           "uuid":fixture.uuid,"protected":protected}
        q.invoke("format owned mapper","mkfs.ext4","-q","-F",str(fixture.node))
        fixture.mount_volume()
        report["ext4"]=capture("filesystem baseline","tune2fs","-l",str(fixture.node))
        with (fixture.mount/"committed").open("xb") as stream:
            stream.write(CANARY)
            stream.flush()
            os.fsync(stream.fileno())
        sync_dir(fixture.mount)
        report["before"]=observation(fixture.mount)
        with (fixture.mount/"pending").open("xb",buffering=0) as pending:
            fixture.activate(fixture.error)
            report["actual_error_table"]=fixture.table()
            report["block_errno"]=q.direct(fixture.node,expect_eio=True)
            try:
                pending.write(PENDING)
                os.fsync(pending.fileno())
            except OSError as failure:
                report["filesystem_errno"]=failure.errno
            else:
                report["filesystem_errno"]=0
        report["kernel_fault"]=tail_kern(start,sysdev)
        fixture.activate(fixture.linear)
        report["restored_linear"]=fixture.table()
        fixture.unmount()
        report["kernel_original_unmount"]=tail_kern(start,sysdev)
        fixture.close()
        detached=True
        original=fixture.image
        original.chmod(0o400)
        initial=digest(original)
        report["original_before_audit"]=initial
        archive=out/"original.ext4.raw.gz"
        with archive.open("xb") as stream:
            subprocess.run(("gzip","-1","-c",str(original)),stdout=stream,check=True,timeout=120)
        q.require(archive.stat().st_size < 64*2**20,"compressed image size budget")
        report["image"]={"bytes":original.stat().st_size,"raw_sha256":initial,"gzip_sha256":digest(archive)}
        inspect=work/"inspect"
        inspect.mkdir(mode=0o700)
        report["original_check"]=capture("read-only e2fsck","e2fsck","-fn",str(original))
        report["original_read_only"]=checked_mount(original,inspect,read_only=True)
        report["original_after_read_only"]=digest(original)
        q.require(report["original_after_read_only"]==initial,"original mutated by inspection")
        clone=work/"mount-control.img"
        copy_image(original,clone,initial)
        report["mount_control"]=checked_mount(clone,inspect,read_only=False)
        repair=work/"repair-copy.img"
        copy_image(original,repair,initial)
        report["repair_copy"]=capture("preen detached copy","e2fsck","-p",str(repair),timeout=100)
        if report["repair_copy"]["exit"] in {0,1}:
            report["repaired_mount"]=checked_mount(repair,inspect,read_only=False)
            report["repaired_check"]=capture("check repaired copy","e2fsck","-fn",str(repair))
        report["original_after_repair"]=digest(original)
        q.require(report["original_after_repair"]==initial,"original changed during copy repair")
        q.require(q.mounts(out,"/var/lib/docker")==protected,"protected mount identities changed")
        canary=report["before"]["committed"]
        independently_read=report["original_read_only"].get("files",{}).get("committed")
        repaired=report.get("repaired_mount",{}).get("files",{}).get("committed")
        report["credible_recovery"]=bool(report["filesystem_errno"]==5 and report["mount_control"]["exit"]==32 and
            report["mount_control"]["kernel"] and independently_read==canary and repaired==canary and
            report.get("repaired_check",{}).get("exit")==0)
    except (q.Blocked, OSError, subprocess.SubprocessError) as exc:
        report["error"]=str(exc)
    finally:
        # A successful close above already detached the original.
        if not detached:
            try:
                fixture.close()
            except (q.Blocked,OSError) as exc:
                report["cleanup_error"]=str(exc)
        report["cleanup"]=not fixture.node.exists()
        with (out/"ext4-observation.json").open("w") as stream:
            json.dump(report,stream,indent=2)
    return 0 if report.get("credible_recovery") and report["cleanup"] else 1


if __name__=="__main__":
    raise SystemExit(main())
