"""Strict read-only optional host sidecar, entirely separate from Docker schemas."""
import json
import os
import re
import stat
import time
from .system import storage_fields

LIMIT = 16 * 1024


def _byte_count(n):
    return type(n) is int and 0 <= n < 2**53


def _pair(p):
    return isinstance(p,list) and len(p)==2 and all(_byte_count(n) for n in p)


def validate(doc, now):
    if (not isinstance(doc,dict) or doc.keys()!={"version","sampled_at","cpu","memory","network","pools"}
            or type(doc["version"]) is not int or doc["version"]!=1 or type(doc["sampled_at"]) is not int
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
            if (not isinstance(row,list) or len(row)!=3 or not isinstance(row[0],str)
                    or not re.fullmatch(r"[\w .-]{1,48}",row[0]) or not row[0].strip() or row[0] in seen
                    or not _pair(row[1:]) or not 0 < row[2] or row[1]>row[2]):
                return None
            seen.add(row[0])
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
    summary=storage_fields(sum(v[1] for v in p),sum(v[2] for v in p)) if p else None
    network={"down":round(n[0]/1048576,1),"up":round(n[1]/1048576,1)} if n is not None else None
    system={"measurement_scope":"host_snapshot","sampled_at":doc["sampled_at"],"online":True,
            "cpu":doc["cpu"],"ram":{"percent":round(m[0]*100/m[1],1) if m else None}}
    storage={"pools":[]}
    if admin:
        if m: system["ram"].update(used=round(m[0]/2**30,1),total=round(m[1]/2**30,1))
        system.update(net=network,storage=summary)
        storage["pools"]=[{"id":f"host-{i}", "name":label, **storage_fields(used,total),
                           "warn":100*used>=80*total} for i,(label,used,total) in enumerate(p or [])]
    else:
        system.update(restricted=True,public_summary=True,
                      storage_summary={"state":"ready","used_percent":summary["used_percent"]} if summary else {"state":"unavailable"},
                      network_summary={"state":"ready","down_mb_s":network["down"],"up_mb_s":network["up"]} if network else {"state":"unavailable"})
    return system,storage
