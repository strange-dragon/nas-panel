"""Optional ExecStartPost of the existing host timer. Stdlib only, no Docker/API/devices."""
from itertools import islice
from dataclasses import dataclass
from typing import Optional
import argparse
import fcntl
import hashlib
import stat
import json
import os
import re
import signal
import tempfile
import time
from pathlib import Path

OUT = Path("/run/nas-panel-inventory/host-metrics.json")
LOCAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "ntfs3"}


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
        rows[dest] = None if dest in rows else (l[0],l[2],r[0],r[1] if len(r)>1 else "",l[3])
    return rows


def volume(path, mount_id, mounts):
    # Use an FD for each component, not a raw pathname statvfs. If a new
    # mount is inserted after mountinfo was read, stop at that mount root
    # before resolving any further names on it.
    flags=os.O_PATH|os.O_NOFOLLOW|os.O_DIRECTORY|os.O_CLOEXEC
    def matches(fd, expected):
        return bool(expected and re.search(r"^mnt_id:\s*"+re.escape(expected)+r"$",
                                          read_text(f"/proc/self/fdinfo/{fd}",4096),re.M))
    fd=os.open("/",flags)
    try:
        prefix=Path("/")
        if not mounts.get("/"): return None
        expected=mounts["/"][0]
        if not matches(fd,expected): return None
        for part in Path(path).parts[1:]:
            prefix=prefix/part
            if str(prefix) in mounts:
                row=mounts[str(prefix)]
                if not row: return None
                expected=row[0]
            nxt=os.open(part,flags,dir_fd=fd)
            os.close(fd)
            fd=nxt
            if not matches(fd,expected): return None
        if expected!=mount_id: return None
        v=os.fstatvfs(fd)
        return [(v.f_blocks-v.f_bfree)*v.f_frsize, v.f_blocks*v.f_frsize]
    finally:
        os.close(fd)


# Only exports the opaque identity to an explicitly requested CLI / private
# observation file; the browser-side JSON receives aliases and bounded evidence.
CACHE = OUT.with_name(".volume-cache.json")
CACHE_AGE = 7 * 86400
FRESH_AGE = 180
MAX_BYTES = 16 * 1024


@dataclass(frozen=True)
class Device:
    device: str
    fs_key: str
    media: str
    identity: Optional[str]


def physical_device(dev):
    if not re.fullmatch(r"[0-9]+:[0-9]+",dev):
        return None
    node=(Path("/sys/dev/block")/dev).resolve(strict=True)
    if not node.is_relative_to(Path("/sys/devices")) or "virtual" in node.parts:
        return None
    disk=node.parent if (node/"partition").is_file() else node
    # Sysfs kernel metadata only, never ATA/SMART operations.
    rotational=read_text(disk/"queue/rotational",32).strip()
    if rotational not in ("0","1"):
        return None
    return node,disk,"ssd" if rotational=="0" else "hdd"


def btrfs_member(source, sysroot=Path("/sys/fs/btrfs")):
    if not re.fullmatch(r"/dev/[a-zA-Z0-9_.-]{1,64}",source):
        return None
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
            if len(members)==1 and members[0].name==source[5:]:
                matches.append((read_text(Path(members[0].path)/"dev",32).strip(),Path(item.path)))
        except OSError:
            continue
    return matches[0] if len(matches)==1 else None


def identify(row, path, boot):
    dev= row[1]
    if row[2]=="btrfs":
        member=btrfs_member(row[3])
        if not member: return None
        dev, fsroot=member
    else:
        fsroot=None
    physical=physical_device(dev)
    if not physical: return None
    node,disk,media=physical
    if fsroot is None:
        # Modern ext2/3 generally use the ext4 driver; only rely on the live
        # filesystem object if it really exists in sysfs.
        driver="ext4" if row[2].startswith("ext") else row[2]
        fsroot=(Path("/proc/fs/ntfs3")/node.name if row[2]=="ntfs3" else Path("/sys/fs")/driver/node.name)
    fs_key=("btrfs:"+fsroot.name) if row[2]=="btrfs" else dev
    identity=None
    try:
        # kernel diskseq changes on device replacement; the filesystem's
        # live sysfs object identifies the mounted lifetime (not a namespace
        # mount ID, which changes under systemd's ProtectSystem sandbox).
        # UUID from udev's cached metadata is an additional guard. No blkid.
        seq=read_text(disk/"diskseq",32).strip()
        size=read_text(node/"size",32).strip()
        start=read_text(node/"start",32).strip() if node!=disk else "0"
        fs_token=fsroot.stat().st_ino
        udev=read_text(Path("/run/udev/data")/("b"+dev),32*1024)
        uuid=re.findall(r"^E:ID_FS_UUID=([A-Za-z0-9_.:-]{1,128})$",udev,re.M)
        if (boot and re.fullmatch(r"[0-9]+",seq) and re.fullmatch(r"[0-9]+",size)
                and re.fullmatch(r"[0-9]+",start) and len(uuid)==1):
            facts=[boot,seq,dev,size,start,fs_token,uuid[0],row[2],row[4],path]
            identity=hashlib.sha256(json.dumps(facts,separators=(",",":")).encode()).hexdigest()
    except (OSError,ValueError):
        pass
    return Device(dev,fs_key,media,identity)


def selection(raw):
    try:
        def unique(pairs):
            d=dict(pairs)
            if len(d)!=len(pairs): raise ValueError("duplicate")
            return d
        chosen=json.loads(raw,object_pairs_hook=unique)
        if not isinstance(chosen,dict) or not 0<len(chosen)<=16:
            return {}
        for label,path in chosen.items():
            if (not re.fullmatch(r"[\w .-]{1,48}",label) or not label.strip() or not isinstance(path,str)
                or not path.startswith("/") or path!=os.path.normpath(path) or path.startswith("//")
                or len(path)>4096 or any(ord(c)<32 or ord(c)==127 for c in path)):
                return {}
        return chosen
    except (ValueError,TypeError,RecursionError):
        return {}


def valid_bytes(pair):
    return (isinstance(pair,list) and len(pair)==2 and all(type(n) is int and 0<=n<2**53 for n in pair)
            and 0<=pair[0]<=pair[1] and pair[1]>0)


def trusted_json(path, *, own=False, folder_fd=None):
    """Bounded regular file, trusted owner/directory, no following final links."""
    try:
        path=Path(path)
        if not path.is_absolute(): return {}
        folder=os.dup(folder_fd) if folder_fd is not None else os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            directory=os.fstat(folder)
            if directory.st_mode&0o022 or own and directory.st_uid!=os.geteuid(): return {}
            fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder)
        finally:
            os.close(folder)
        with os.fdopen(fd,"rb") as f:
            info=os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=MAX_BYTES or info.st_nlink!=1
                    or info.st_mode&0o022 or info.st_uid not in (0,directory.st_uid)
                    or own and (info.st_uid!=os.geteuid() or info.st_mode&0o077)):
                return {}
            data=f.read(MAX_BYTES+1)
        if len(data)!=info.st_size: return {}
        doc=json.loads(data)
        return doc if isinstance(doc,dict) and len(doc)<=16 else {}
    except (OSError,ValueError,RecursionError):
        return {}


def evidence(source, key, now):
    item=source.get(key) if key else None
    if not isinstance(item,dict) or item.get("identity")!=key:
        return None
    at=item.get("at")
    if type(at) is not int or not 0<=now-at<=CACHE_AGE:
        return None
    counts=item.get("counts")
    return (at,counts) if valid_bytes(counts) else None


def power_evidence(feed,key,now):
    item=feed.get(key) if key else None
    if (not isinstance(item,dict) or item.get("identity")!=key or item.get("power") not in ("active","standby")
            or type(item.get("power_at")) is not int or not 0<=now-item["power_at"]<=FRESH_AGE):
        return "unknown",None
    return item["power"],item["power_at"]


def disks(config, raw, *, now, cache=None, feed=None, manual=(), identities_out=None):
    selected=selection(config)
    if not selected: return None,{}
    mounts=mount_rows(raw)
    cache=cache or {}
    feed=feed or {}
    boot=optional(lambda:read_text("/proc/sys/kernel/random/boot_id",64).strip())
    devices={}
    seen=set()
    def get(path):
        if path not in devices:
            row=mounts.get(path)
            devices[path]=optional(lambda:identify(row,path,boot)) if row and row[2] in LOCAL_FS else None
        return devices[path]
    result=[]
    new={}
    # A duplicate subvolume contributes zero extra capacity, but does not
    # invalidate unrelated SSD/HDD observations.
    for label,path in selected.items():
        row=mounts.get(path)
        item={"name":label,"media":"unknown","power":"unknown","power_at":None,
              "state":"missing","sampled_at":None,"counts":None,"reason":"not_mounted"}
        result.append(item)
        if not row: continue
        device=get(path)
        if not device:
            item["reason"]="unsupported"
            continue
        item["media"]=device.media
        if device.fs_key in seen:
            item.update(state="duplicate", reason="duplicate")
            continue
        seen.add(device.fs_key)
        key=device.identity
        if identities_out is not None and key: identities_out[label]=key
        power,power_at=power_evidence(feed,key,now)
        item.update(power=power,power_at=power_at)
        # NTFS3's in-kernel statfs reads already-maintained bitmap counts
        # (not a data/bitmap scan). Only the exact mounted filesystem root
        # is eligible; no bind subdirectory, legacy ntfs/FUSE or traversal
        # underneath a spinning/unknown ancestor. Never infer ATA power.
        # https://github.com/torvalds/linux/blob/master/fs/ntfs3/super.c
        # https://github.com/torvalds/linux/blob/master/fs/ntfs3/ntfs_fs.h
        cached_ntfs3 = row[2]=="ntfs3" and row[4]=="/" and device.identity is not None
        is_manual=label in manual
        safe=True
        for ancestor in (Path(path),*Path(path).parents):
            name=str(ancestor)
            if name not in mounts: continue
            entry=mounts[name]
            if entry and entry[2] in ("tmpfs","ramfs"): continue
            parent=get(name)
            if parent is None or (not is_manual and parent.media!="ssd" and not (name==path and cached_ntfs3)):
                safe=False
                break
        measured=optional(lambda:volume(path,row[0],mounts)) if safe and (is_manual or device.media=="ssd" or cached_ntfs3) else None
        # Re-read identities after manual sampling: hotplug/remount cannot
        # attach measurements to a replaced disk.
        if valid_bytes(measured):
            # The actual FD mount check was made by volume(); recheck the
            # mount and live device after sampling before persisting.
            current_mounts=optional(lambda:mount_rows(read_text("/proc/self/mountinfo",4*1024*1024)))
            current=(current_mounts or {}).get(path)
            actual=optional(lambda:identify(current,path,boot)) if current==row else None
            if actual!=device: measured=None
        observed=(now,measured) if valid_bytes(measured) else None
        cached=[x for x in (observed,evidence(feed,key,now),evidence(cache,key,now)) if x is not None]
        latest=max(cached,key=lambda x:x[0],default=None)
        if latest:
            at,counts=latest
            # Fresh means a current local sample or explicit external
            # evidence within the freshness window, not merely a recently
            # written snapshot containing old bytes.
            fresh=observed is not None and latest==observed or evidence(feed,key,now)==latest and now-at<=FRESH_AGE
            item.update(counts=counts,sampled_at=at,state="fresh" if fresh else "cached",
                        reason="measured" if fresh else "prior_sample")
            if key: new[key]={"identity":key,"at":at,"counts":counts}
        else:
            item["reason"]="read_failed" if safe and (is_manual or device.media=="ssd" or cached_ntfs3) else "power_safe_skip"
    return result,new


def optional(fn):
    try:
        return fn()
    except (OSError, ValueError, TypeError, IndexError, OverflowError, RuntimeError):
        return None


def safe_feed(path, raw):
    if not path.startswith("/run/") or path != os.path.normpath(path): return {}
    mounts=mount_rows(raw)
    paths=(Path(path).parent,*Path(path).parent.parents)
    anchor=next((mounts[str(p)] for p in paths if str(p) in mounts),None)
    if not anchor or anchor[2]!="tmpfs": return {}
    # Reject links before opening each child path, including nested ancestors.
    # Deployment controls this pathname; no web request can provide it.
    try:
        fd=os.open("/run",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            for part in Path(path).parent.parts[2:]:
                if os.fstat(fd).st_mode&0o022: return {}
                nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                os.close(fd); fd=nxt
            return trusted_json(path,folder_fd=fd)
        finally:
            os.close(fd)
    except OSError:
        return {}


def collect(*, manual=(), identities_out=None):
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
    configured=os.getenv("NAS_PANEL_HOST_MOUNTS","")
    now=int(time.time())
    volumes=None
    if configured:
        feed_path=os.getenv("NAS_PANEL_HOST_VOLUME_FEED","")
        # Only pre-existing trusted observations in the RAM-backed /run
        # namespace; never read an arbitrary file from a disk being monitored.
        cached=trusted_json(CACHE,own=True)
        raw=optional(lambda:read_text("/proc/self/mountinfo",4*1024*1024))
        feed=safe_feed(feed_path,raw or "")
        volumes,next_cache=disks(configured,raw or "",now=now,cache=cached,feed=feed,manual=manual,
                                 identities_out=identities_out)
        if identities_out is None:
            # A failed private cache write must not erase this valid CPU/SSD
            # observation; the next collection may lack cached HDD capacity.
            optional(lambda:publish(next_cache,CACHE,mode=0o600))
    return {"version":2,"sampled_at":now,"cpu":cpu,"memory":optional(lambda:ram(read_text("/proc/meminfo"))),
            "network":network,"pools":volumes}


def publish(doc, path=OUT, *, mode=0o640):
    payload=json.dumps(doc,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")
    if len(payload)>16*1024:
        raise ValueError("output limit")
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".host-metrics-")
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(payload); out.flush(); os.fchmod(out.fileno(),mode)
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def main():
    parser=argparse.ArgumentParser(description="Host-only metrics exporter, default no HDD device probes")
    parser.add_argument("--timer",action="store_true",help="Run only when explicitly enabled by the existing systemd unit")
    parser.add_argument("--sample-volume",action="append",default=[])
    parser.add_argument("--allow-spinup",action="store_true",help="Explicit one-time capacity sample may wake the selected drive and ancestor mounts")
    parser.add_argument("--volume-identities",action="store_true",help="Show opaque identities for an existing trusted host monitor")
    args=parser.parse_args()
    if args.sample_volume and (not args.allow_spinup or args.volume_identities or args.timer):
        parser.error("--sample-volume requires --allow-spinup and cannot be combined with --volume-identities")
    if not args.sample_volume and not args.volume_identities and os.getenv("NAS_PANEL_HOST_METRICS")!="1":
        return
    chosen=selection(os.getenv("NAS_PANEL_HOST_MOUNTS",""))
    if any(label not in chosen for label in args.sample_volume):
        parser.error("select an exact configured volume alias")
    if args.volume_identities:
        # Metadata-only: avoid all actual volume reads and cache mutation.
        raw=read_text("/proc/self/mountinfo",4*1024*1024)
        mounts=mount_rows(raw)
        boot=optional(lambda:read_text("/proc/sys/kernel/random/boot_id",64).strip())
        out={}
        for label,path in chosen.items():
            row=mounts.get(path)
            device=optional(lambda:identify(row,path,boot)) if row and row[2] in LOCAL_FS else None
            if device and device.identity: out[label]=device.identity
        print(json.dumps(out,ensure_ascii=False))
        return
    signal.alarm(20 if args.sample_volume else 2)
    # Serialize the timer/manual writes. Only the existing collector account
    # should operate this private lock/cache directory.
    lock=os.open(CACHE.with_name(".volume-cache.lock"),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        st=os.fstat(lock)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077 or st.st_nlink!=1:
            raise ValueError("untrusted cache lock")
        fcntl.flock(lock,fcntl.LOCK_EX)
        doc=collect(manual=tuple(args.sample_volume))
        publish(doc)
        if args.sample_volume:
            rows=[r for r in (doc["pools"] or []) if r["name"] in args.sample_volume]
            print(json.dumps(rows,ensure_ascii=False))
            if len(rows)!=len(set(args.sample_volume)) or any(r["state"]!="fresh" for r in rows):
                raise SystemExit("Selected volume capacity not freshly sampled.")

    finally:
        os.close(lock)


if __name__=="__main__":
    main()
