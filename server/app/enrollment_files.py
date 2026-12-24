"""Root-only host transport. Untrusted inbox contains data, never paths/commands."""
from contextlib import contextmanager
import fcntl
import itertools
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat

from . import enrollment_host as h


def directory(path, uid, mode):
    st=path.lstat()
    h.check(stat.S_ISDIR(st.st_mode) and st.st_uid==uid and stat.S_IMODE(st.st_mode)==mode,"directory_unsafe")


def secure_parents(path):
    h.check(path.is_absolute() and ".." not in path.parts, "unsafe_ancestor")
    for x in path.parents:
        t=x.lstat()
        h.check(stat.S_ISDIR(t.st_mode) and t.st_uid==0 and not (t.st_mode & 0o022), "unsafe_ancestor")


def file_bytes(path,uid,mode,limit):
    fd=os.open(path,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(fd)
        h.check(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==uid and
                stat.S_IMODE(st.st_mode)==mode and 0<st.st_size<=limit,"unsafe_file")
        raw=f.read(limit+1)
        t=os.fstat(fd)
        h.check(len(raw)==st.st_size==t.st_size and st.st_ctime_ns==t.st_ctime_ns,"unstable_file")
        return raw


def syncdir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)


def put(path,raw,mode):
    try:
        if file_bytes(path,os.getuid(),mode,len(raw))==raw: return
    except (FileNotFoundError,ValueError): pass
    temp=path.with_name(".new-"+secrets.token_hex(16))
    try:
        fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as f:
            f.write(raw); f.flush(); os.fchmod(fd,mode); os.fsync(fd)
        os.replace(temp,path);syncdir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


class Host:
    def __init__(self,state,public,inbox,uid,panel_uid):
        self.state=Path(state);self.public=Path(public);self.inbox=Path(inbox)
        self.uid=uid;self.panel_uid=panel_uid

    @contextmanager
    def db(self,*,enrollment_policy=None):
        directory(self.state,self.uid,0o700)
        directory(self.public,self.uid,0o755)
        directory(self.inbox,self.panel_uid,0o700)
        fd=os.open(self.state/"lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX)
            # If a second-stage start was attempted, only its exact successful
            # closed completion may lead to *first* enrollment. Check under
            # the same lock and before SQLite can create an empty authority.
            # Existing deployments without that install journal are unchanged.
            receipt=self.state/"setup-start-v1.json"
            if os.path.lexists(receipt) and (enrollment_policy is not None or not os.path.lexists(self.state/"authority.sqlite")):
                body=h.decode(file_bytes(receipt,self.uid,0o600,8192))
                h.check(isinstance(body,dict) and body.get("version")==1 and
                        body.get("stage")=="running_closed_not_enrolled" and enrollment_policy is not None and
                        body.get("policy_sha256")==h.digest(enrollment_policy),"startup_not_reconciled_for_enrollment")
            con=sqlite3.connect(self.state/"authority.sqlite",timeout=3)
            con.execute("PRAGMA synchronous=FULL")
            try: yield con
            finally: con.close()
        finally: os.close(fd)

    def enroll(self,p):
        with self.db(enrollment_policy=p) as con:
            h.schema(con,p)
            self.publish(con,p)

    def publish(self,con,p):
        plan=h.render(con,p)
        put(self.state/"desired.json",h.data(plan),0o600)
        put(self.public/"catalog.json",h.data(h.catalog(con,p)),0o644)

    def poll(self):
        with self.db() as con:
            # The automatic authority must not be bypassed by a concurrent
            # stage-only consumer. Root can stop and reconcile it explicitly.
            from . import enrollment_auto
            h.check(not enrollment_auto.configured(con),"automatic_requires_reconciliation")
            p=h.decode(con.execute("SELECT policy FROM authority").fetchone()[0])
            if "managed_profile" in p:
                from . import enrollment_dual_auto
                h.check(not enrollment_dual_auto.configured(con),"dual_automatic_requires_reconciliation")
            return self.poll_locked(con,p)

    def poll_locked(self,con,p,*,limit=4,details=False,confirmed_retired=()):
        """Caller holds this Host's exclusive lock. No native apply operation."""
        h.integer(limit,1,4)
        h.check(con.execute("SELECT policy FROM authority").fetchone()[0]==h.data(p))
        results=[]
        self.publish(con,p) # repair torn output after power loss, before publishing receipts
        # /run is ephemeral. Rebuild missing receipts newest first in bounded
        # batches without reenqueuing old operations or rewriting the SQLite ledger.
        cursor=self.public/".receipt-backfill"
        try: before=int(file_bytes(cursor,self.uid,0o600,18))
        except FileNotFoundError: before=2**32
        batch=con.execute("SELECT rowid,id,receipt FROM receipts WHERE rowid<? ORDER BY rowid DESC LIMIT 16",(before,)).fetchall()
        for _,rid,raw in batch: put(self.public/("receipt-"+rid+".json"),raw,0o644)
        if batch: put(cursor,str(batch[-1][0]).encode(),0o600)
        with os.scandir(self.inbox) as it:
            entries=list(itertools.islice(it,129))
        h.check(len(entries)<=128,"inbox_full")
        # Server invalid files aren't followed. Skip transient temp/hardlink or malformed
        # entries, bounded at 128 names. Complete at most the caller's bounded budget.
        for e in sorted(entries,key=lambda ent:ent.name):
            if not re.fullmatch(h.HEX+r"\.json",e.name): continue
            path=self.inbox/e.name
            try:
                raw=file_bytes(path,self.panel_uid,0o600,2048)
                q=h.decode(raw)
                h.check(isinstance(q,dict) and q.get("request_id")==e.name[:-5])
                receipt=h.process(con,p,q,confirmed_retired=confirmed_retired)
            except (ValueError,TypeError,UnicodeError,FileNotFoundError,OSError,RecursionError):
                # Permanent malformed envelopes never authorize a change. Do not let
                # them overwrite the immutable receipt for the same id.
                continue
            self.publish(con,p)
            put(self.public/("receipt-"+e.name),h.data(receipt),0o644)
            # Delete only a still-identical request. Replacement cannot affect authority.
            try:
                if file_bytes(path,self.panel_uid,0o600,2048)==raw: path.unlink()
            except (ValueError,OSError): pass
            results.append(receipt if details else receipt["state"])
            if len(results)==limit: break
        return results
