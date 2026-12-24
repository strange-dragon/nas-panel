"""Optional ExecStartPost of the existing host timer. Stdlib only, no Docker/API/devices."""
from itertools import islice
import json
import os
import re
import signal
import tempfile
import time
from pathlib import Path

OUT = Path("/run/nas-panel-inventory/host-metrics.json")
LOCAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs"}


def read_text(path, limit=256 * 1024):
    with open(path, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("metadata limit")
    return data.decode("utf-8", errors="replace")


def counters(raw_cpu, raw_net, names):
    first = raw_cpu.splitlines()[0].split()
    ticks = [int(v) for v in first[1:9]]
    if first[0] != "cpu" or len(ticks) < 5 or min(ticks) < 0:
        raise ValueError("invalid cpu")
    network = {}
    for line in raw_net.splitlines():
        key, sep, row = line.partition(":")
        if sep and key.strip() in names:
            fields = row.split()
            network[key.strip()] = int(fields[0]), int(fields[8])
    return (sum(ticks), ticks[3]+ticks[4]), network


def rates(before, after, names, elapsed):
    (total, idle), n0 = before
    (total1, idle1), n1 = after
    cpu = round(100*(1-(idle1-idle)/(total1-total)),1) if 0 <= idle1-idle <= total1-total and total1>total else None
    if (elapsed <= 0 or not names or set(names) != n1.keys() or n1.keys() != n0.keys()
            or any(n1[k][i] < n0[k][i] for k in n1 for i in (0,1))):
        return cpu, None
    return cpu, [round(sum(n1[k][i]-n0[k][i] for k in n1)/elapsed) for i in (0,1)]


def ram(raw):
    found = {}
    for line in raw.splitlines():
        m = re.fullmatch(r"(MemTotal|MemAvailable):\s+([0-9]+) kB", line)
        if m:
            found[m[1]] = 1024 * int(m[2])
    total, avail = found.get("MemTotal",0), found.get("MemAvailable",-1)
    return [total-avail,total] if 0 <= avail <= total and total > 0 else None


def mount_rows(raw):
    rows = {}
    for line in raw.splitlines():
        left, sep, right = line.partition(" - ")
        l, r = left.split(), right.split()
        if not sep or len(l)<6 or not r:
            continue
        dest = re.sub(r"\\([0-7]{3})", lambda m:chr(int(m[1],8)), l[4])
        # Duplicate stacked views are ambiguous; never probe them.
        rows[dest] = None if dest in rows else (l[0],l[2],r[0],r[1] if len(r)>1 else "")
    return rows


def safely_nonrotating(dev):
    # Read kernel sysfs metadata only. Do not probe a block device, issue a
    # spin-status command, trust virtual RAID flags, or stat a standby mount.
    if not re.fullmatch(r"[0-9]+:[0-9]+",dev):
        return False
    node=(Path("/sys/dev/block")/dev).resolve(strict=True)
    if not node.is_relative_to(Path("/sys/devices")) or "virtual" in node.parts:
        return False
    disk=node.parent if (node/"partition").is_file() else node
    return read_text(disk/"queue/rotational",32).strip()=="0"


def btrfs_identity(source, sysroot=Path("/sys/fs/btrfs")):
    # btrfs subvolumes can have anonymous device numbers. Prove *all* member
    # devices are the single physical nonrotating source named by mountinfo.
    # sysfs only: do not open /dev, walk mount contents or probe a device.
    if not re.fullmatch(r"/dev/[a-zA-Z0-9_.-]{1,64}",source):
        return None
    name=source[5:]
    with os.scandir(sysroot) as it:
        roots=list(islice(it,65))
    if len(roots)>64:
        return None
    matches=[]
    for item in roots:
        if not re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}",item.name):
            continue
        try:
            with os.scandir(Path(item.path)/"devices") as it:
                members=list(islice(it,2))
            if len(members)!=1 or members[0].name!=name:
                continue
            if not safely_nonrotating(read_text(Path(members[0].path)/"dev",32).strip()):
                continue
            matches.append(item.name)
        except OSError:
            continue
    return "btrfs:"+matches[0] if len(matches)==1 else None


def disk_identity(row):
    if row[2]=="btrfs":
        return btrfs_identity(row[3])
    return row[1] if row[2] in LOCAL_FS and safely_nonrotating(row[1]) else None


def safe_mount_chain(path, mounts, identities):
    # Reaching a nested SSD through a rotational or unknown parent can wake
    # the parent while resolving names. Do not touch even an ancestor first.
    for m in (Path(path),*Path(path).parents):
        if str(m) not in mounts:
            continue
        row=mounts[str(m)]
        if not row:
            return False
        if row[2] not in ("tmpfs","ramfs"):
            if row not in identities:
                identities[row]=disk_identity(row)
            if not identities[row]:
                return False
    return True


def volume(path, mount_id):
    # No symlinks, no arbitrary statvfs: accept only this exact pre-listed local mount.
    flags = os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
    fd = os.open("/",flags)
    try:
        for part in Path(path).parts[1:]:
            nxt=os.open(part,flags,dir_fd=fd)
            os.close(fd)
            fd=nxt
        if not re.search(r"^mnt_id:\s*"+re.escape(mount_id)+r"$", read_text(f"/proc/self/fdinfo/{fd}",4096), re.M):
            return None
        v=os.fstatvfs(fd)
        return [(v.f_blocks-v.f_bfree)*v.f_frsize, v.f_blocks*v.f_frsize]
    finally:
        os.close(fd)


def disks(config, raw):
    selected=json.loads(config)
    if not isinstance(selected,dict) or not 0 < len(selected) <= 16:
        return None
    mounts=mount_rows(raw)
    result=[]
    seen=set()
    identities={}
    for label,path in selected.items():
        if not isinstance(label,str) or not re.fullmatch(r"[\w .-]{1,48}",label) or not label.strip():
            return None
        if not isinstance(path,str) or not path.startswith("/") or path != os.path.normpath(path) or len(path)>4096:
            return None
        row=mounts.get(path)
        if not row or row[2] not in LOCAL_FS or not safe_mount_chain(path,mounts,identities) or identities[row] in seen:
            # Never present a partial or double-counted configured set as the total.
            return None
        seen.add(identities[row])
        counts=volume(path,row[0])
        if not counts or not 0 <= counts[0] <= counts[1] or counts[1]<=0:
            return None
        result.append([label,*counts])
    return result


def optional(fn):
    try:
        return fn()
    except (OSError, ValueError, TypeError, IndexError, OverflowError):
        return None


def collect():
    names=set(filter(None,(x.strip() for x in os.getenv("NAS_PANEL_HOST_INTERFACES","").split(","))))
    if len(names)>16 or any(not re.fullmatch(r"[\w.-]{1,15}", n) or n=="lo" for n in names):
        names=set()
    def sample():
        return counters(read_text("/proc/stat"), read_text("/proc/net/dev") if names else "", names)
    before=optional(sample)
    t0=time.monotonic()
    time.sleep(.25)
    after=optional(sample)
    elapsed=time.monotonic()-t0
    cpu,network=rates(before,after,names,elapsed) if before and after else (None,None)
    selection=os.getenv("NAS_PANEL_HOST_MOUNTS","")
    return {"version":1, "sampled_at":int(time.time()), "cpu":cpu, "memory":optional(lambda:ram(read_text("/proc/meminfo"))),
            "network":network, "pools":optional(lambda:disks(selection,read_text("/proc/self/mountinfo",4*1024*1024))) if selection else None}


def publish(doc, path=OUT):
    payload=json.dumps(doc,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")
    if len(payload)>16*1024:
        raise ValueError("output limit")
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".host-metrics-")
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(payload); out.flush(); os.fchmod(out.fileno(),0o640)
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)


if __name__=="__main__":
    signal.alarm(2)
    publish(collect())
