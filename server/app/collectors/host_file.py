"""Strict read-only optional host sidecar, entirely separate from Docker schemas."""
import json
import os
import re
import stat
import time
from .system import storage_fields

LIMIT = 16 * 1024
CACHE_AGE = 7 * 86400
FRESH_AGE = 180


def _byte_count(n):
    return type(n) is int and 0 <= n < 2**53


def _pair(p):
    return isinstance(p,list) and len(p)==2 and all(_byte_count(n) for n in p)


def validate(doc, now):
    if (not isinstance(doc,dict) or doc.keys()!={"version","sampled_at","cpu","memory","network","pools"}
            or type(doc["version"]) is not int or doc["version"] not in (1,2) or type(doc["sampled_at"]) is not int
            or not -5 <= now-doc["sampled_at"] <= 180):
        return None
    c,m,n,p=doc["cpu"],doc["memory"],doc["network"],doc["pools"]
    if (c is not None and (type(c) not in (int,float) or not 0<=c<=100)
        or m is not None and (not _pair(m) or not 0 < m[1] or m[0]>m[1])
        or n is not None and not _pair(n)):
        return None
    if p is not None:
        if not isinstance(p,list) or not 0<len(p)<=16:
            return None
        seen=set()
        for row in p:
            if doc["version"]==1:
                if (not isinstance(row,list) or len(row)!=3 or not _pair(row[1:]) or not 0<row[2] or row[1]>row[2]):
                    return None
                label=row[0]
            else:
                if not isinstance(row,dict) or row.keys()!={"name","media","power","power_at","state","sampled_at","counts","reason"}:
                    return None
                label=row["name"]
                if (row["media"] not in ("ssd","hdd","unknown") or row["power"] not in ("active","standby","unknown")
                    or row["state"] not in ("fresh","cached","missing","duplicate")
                    or row["reason"] not in ("not_mounted","unsupported","duplicate","power_safe_skip","read_failed","measured","prior_sample")):
                    return None
                age=doc["sampled_at"]-row["sampled_at"] if type(row["sampled_at"]) is int else None
                if row["state"] in ("fresh","cached"):
                    if (age is None or not 0<=age<=(FRESH_AGE if row["state"]=="fresh" else CACHE_AGE)
                        or not _pair(row["counts"]) or not 0<row["counts"][1] or row["counts"][0]>row["counts"][1]):
                        return None
                elif row["counts"] is not None or row["sampled_at"] is not None:
                    return None
                if row["power"]=="unknown":
                    if row["power_at"] is not None: return None
                elif type(row["power_at"]) is not int or not 0<=doc["sampled_at"]-row["power_at"]<=FRESH_AGE:
                    return None
            if not isinstance(label,str) or not re.fullmatch(r"[\w .-]{1,48}",label) or not label.strip() or label in seen:
                return None
            seen.add(label)
    return doc if any(x is not None for x in (c,m,n,p)) else None


def _keys(pairs):
    d=dict(pairs)
    if len(d)!=len(pairs):
        raise ValueError("duplicate key")
    return d


def read(path):
    if not path or not os.path.isabs(path): return None
    try:
        # The read-only directory is the deployment trust boundary. Refuse a
        # replaceable directory/file or a link supplied by another identity.
        folder=os.open(os.path.dirname(path),os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY)
        try:
            directory=os.fstat(folder)
            if directory.st_mode & 0o022:
                return None
            fd=os.open(os.path.basename(path),os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=folder)
        finally:
            os.close(folder)
        try:
            s=os.fstat(fd)
            if (not stat.S_ISREG(s.st_mode) or not 0<s.st_size<=LIMIT or s.st_mode & 0o022
                    or s.st_uid not in (0,directory.st_uid) or s.st_nlink!=1):
                return None
            with os.fdopen(fd,"rb",closefd=False) as f:
                data=f.read(LIMIT+1)
        finally:
            os.close(fd)
        if len(data)!=s.st_size:
            return None
        return validate(json.loads(data,object_pairs_hook=_keys),time.time())
    except (OSError, ValueError, RecursionError, OverflowError):
        return None


def project(doc, *, admin=False):
    m,n,p=doc["memory"],doc["network"],doc["pools"]
    rows=[]
    now=max(doc["sampled_at"],int(time.time()))
    for i,raw in enumerate(p or []):
        if doc["version"]==1:
            label,used,total=raw
            rows.append({"id":f"host-{i}","name":label,**storage_fields(used,total),"warn":100*used>=80*total})
            continue
        state=raw["state"]
        stamp,counts=raw["sampled_at"],raw["counts"]
        stale=stamp is not None and now-stamp>FRESH_AGE
        expired=stamp is not None and now-stamp>CACHE_AGE
        if expired: state,stamp,counts="missing",None,None
        elif stale and state=="fresh": state="cached"
        power_age=raw["power_at"]
        power=raw["power"] if power_age is not None and now-power_age<=FRESH_AGE else "unknown"
        obj={"id":f"host-{i}","name":raw["name"],"media":raw["media"],"power":power,
             "power_at":power_age if power!="unknown" else None,"measurement_state":state,"sampled_at":stamp,
             "reason":raw["reason"] if not expired else "prior_sample","warn":False}
        if counts is not None:
            used,total=counts
            obj.update(storage_fields(used,total),warn=state=="fresh" and 100*used>=80*total)
        rows.append(obj)
    relevant=[row for row in rows if row.get("measurement_state")!="duplicate"]
    known=[row for row in relevant if "total_bytes" in row]
    missing=len(relevant)-len(known)
    cached=sum(row.get("measurement_state")=="cached" for row in known)
    summary=storage_fields(sum(v["used_bytes"] for v in known),sum(v["total_bytes"] for v in known)) if known else None
    if summary is not None and (missing or cached):
        summary.update(aggregate_state="partial" if missing else "cached")
    network={"down":round(n[0]/1048576,1),"up":round(n[1]/1048576,1)} if n is not None else None
    system={"measurement_scope":"host_snapshot","sampled_at":doc["sampled_at"],"online":True,
            "cpu":doc["cpu"],"ram":{"percent":round(m[0]*100/m[1],1) if m else None}}
    storage={"pools":[]}
    if admin:
        if m: system["ram"].update(used=round(m[0]/2**30,1),total=round(m[1]/2**30,1))
        system.update(net=network,storage=summary)
        storage["pools"]=rows
        if doc["version"]==2 and p:
            storage["aggregate_state"]="partial" if missing else "cached" if cached else "ready"
    else:
        system.update(restricted=True,public_summary=True,
                      storage_summary={"state":"partial" if missing else "cached" if cached else "ready","used_percent":summary["used_percent"]} if summary else {"state":"unavailable"},
                      network_summary={"state":"ready","down_mb_s":network["down"],"up_mb_s":network["up"]} if network else {"state":"unavailable"})
    return system,storage
