"""Explicit root-only experimental dual managed runtime CLI (manual only)."""
import argparse
import os
from pathlib import Path
import sqlite3
import stat
import sys

STATE=Path("/var/lib/nas-panel-enrollment")
PUB=Path("/run/nas-panel-enrollment")
INBOX=Path("/run/nas-panel-enrollment-inbox")


def main():
    if os.getresuid()!=(0,0,0) or not(sys.flags.isolated and sys.flags.dont_write_bytecode):
        raise SystemExit("run root-owned Python -IB enrollment_dual_admin.py")
    script=Path(__file__).absolute()
    for part in script.parents:
        st=part.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode&0o022:raise SystemExit("untrusted release")
    st=script.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_mode&0o022:raise SystemExit("untrusted release")
    os.umask(0o077);sys.path.insert(0,str(script.parent))
    from app import enrollment_host as h, enrollment_dual as d
    from app import enrollment_dual_runtime as runtime, enrollment_dual_release as active, enrollment_dual_auto as automatic
    from app.enrollment_files import Host,directory,secure_parents,file_bytes
    parser=argparse.ArgumentParser(description="Explicit manual dual-app managed runtime candidate; real disposable acceptance required.")
    parser.add_argument("--panel-uid",type=int,required=True)
    sub=parser.add_subparsers(dest="cmd",required=True)
    q=sub.add_parser("runtime-dual-seed");q.add_argument("policy",type=Path);q.add_argument("idp_base",type=Path)
    q=sub.add_parser("runtime-dual-enroll");q.add_argument("policy",type=Path)
    sub.add_parser("runtime-dual-poll")
    q=sub.add_parser("runtime-dual-stage");q.add_argument("idp_base",type=Path)
    q=sub.add_parser("runtime-dual-install-closed");q.add_argument("generation",type=int);q.add_argument("sha256");q.add_argument("runtime_key")
    q.add_argument("--maintenance",action="store_true",required=True)
    sub.add_parser("runtime-dual-prove-closed")
    q=sub.add_parser("runtime-dual-activate")
    q.add_argument("generation",type=int);q.add_argument("sha256");q.add_argument("runtime_key")
    q.add_argument("--enable",action="store_true",required=True)
    q.add_argument("--enable-private",action="store_true")
    q=sub.add_parser("runtime-dual-private-enable")
    q.add_argument("generation",type=int);q.add_argument("sha256");q.add_argument("runtime_key")
    q.add_argument("--enable",action="store_true",required=True)
    sub.add_parser("runtime-dual-renew")
    sub.add_parser("runtime-dual-withdraw")
    sub.add_parser("runtime-dual-private-renew")
    sub.add_parser("runtime-dual-private-withdraw")
    q=sub.add_parser("runtime-dual-auto-enable");q.add_argument("idp_base",type=Path)
    q.add_argument("--maintenance",action="store_true",required=True)
    q.add_argument("--enable-private",action="store_true")
    sub.add_parser("runtime-dual-auto-reconcile")
    sub.add_parser("runtime-dual-auto-stop")
    args=parser.parse_args();uid=h.integer(args.panel_uid,1,2**31-1)
    for path,owner,mode in [(STATE,0,0o700),(PUB,0,0o755),(INBOX,uid,0o700)]:
        secure_parents(path)
        try:path.mkdir(0o700)
        except FileExistsError:pass
        else:os.chown(path,owner,-1);os.chmod(path,mode)
        directory(path,owner,mode)
    host=Host(STATE,PUB,INBOX,0,uid)
    def load(path,limit):
        secure_parents(path);return h.decode(file_bytes(path,0,0o600,limit))
    a=runtime.DualArtifacts(STATE/"runtime")
    if args.cmd=="runtime-dual-seed":
        h.check(not (STATE/"authority.sqlite").exists() and not any(os.path.lexists(a.root/n) for n in
                ("edge/current","idp/current","transition.json")),"dual_seed_exists")
        p=d.validate(load(args.policy,131072));base=load(args.idp_base,1048576)
        with sqlite3.connect(":memory:") as con:
            h.schema(con,p);plan=h.render(con,p);m=a.build(plan,p,base)
        a.select("edge",m["key"],"hold");a.select("idp",m["key"],"idp")
        out={"state":"dual_seeded","seeded":True,"runtime_key":m["key"],"active":False,"production_enable":False}
    elif args.cmd=="runtime-dual-enroll":
        h.check(not (STATE/"authority.sqlite").exists() and not os.path.lexists(a.root/"transition.json"),"dual_existing_authority")
        p=d.validate(load(args.policy,131072))
        key,var=a.current("edge");m=a.get(key,p);plan=a.plan(key,p)
        h.check(var=="hold" and a.current("idp")== (key,"idp") and not plan["bindings"] and plan["generation"]==0,"dual_seed_mismatch")
        engine=runtime.DualDockerEdge(p,a);engine.shape();engine.observe_edge(m,"hold")
        engine.native_validate_idp(key,m);engine.run_health();engine.prove_idp_policy(plan);engine.verify_upstream()
        with host.db() as con:
            h.check(not con.execute("SELECT 1 FROM sqlite_master WHERE name='authority'").fetchone(),"dual_existing_authority")
            h.schema(con,p);host.publish(con,p)
            out=runtime.verify_seed(con,p,a,uid)
    elif args.cmd=="runtime-dual-auto-enable":
        out=automatic.enable(host,uid,args.idp_base,enable_private=args.enable_private)
    elif args.cmd=="runtime-dual-auto-reconcile":
        out=automatic.reconcile(host,uid)
    else:
        with host.db() as con:
            p=d.validate(h.decode(con.execute("SELECT policy FROM authority").fetchone()[0]))
            active.context(con,p,a,uid)
            # Once root has chosen automatic orchestration, all manual
            # mutators remain unavailable even after durable disable.
            if args.cmd not in ("runtime-dual-renew","runtime-dual-prove-closed","runtime-dual-auto-stop"):
                h.check(not automatic.configured(con),"dual_automatic_requires_reconciliation")
            if args.cmd=="runtime-dual-auto-stop":out=automatic.stop(con,p,a,uid)
            elif args.cmd=="runtime-dual-activate":
                out=active.activate(con,p,a,args.generation,args.sha256,args.runtime_key,uid,enable_private=args.enable_private)
            elif args.cmd=="runtime-dual-renew":out=automatic.renew_if_allowed(con,p,a,uid)
            elif args.cmd=="runtime-dual-withdraw":out=active.withdraw(con,p,a,uid)
            elif args.cmd=="runtime-dual-private-enable":
                out=active.private_enable(con,p,a,args.generation,args.sha256,args.runtime_key,uid)
            elif args.cmd=="runtime-dual-private-renew":out=active.private_renew(con,p,a,uid)
            elif args.cmd=="runtime-dual-private-withdraw":out=active.withdraw(con,p,a,uid,stop_private=True)
            elif args.cmd=="runtime-dual-poll":
                j=runtime.release._journal(a)
                h.check(j["profile"]==d.PROFILE and j["stage"] in ("dual_seed_verified","dual_closed_installed","dual_active_admission"),"dual_prior_transition")
                receipts=host.poll_locked(con,p)
                out={"processed":receipts,"active":False,"production_enable":False}
            elif args.cmd=="runtime-dual-stage":
                j=runtime.release._journal(a)
                h.check(j["profile"]==d.PROFILE and j["stage"] in ("dual_seed_verified","dual_closed_installed","dual_active_admission"),"dual_prior_transition")
                out=a.build(h.render(con,p),p,load(args.idp_base,1048576))
            elif args.cmd=="runtime-dual-prove-closed":out=runtime.prove_closed(con,p,a,uid)
            else:out=runtime.apply_closed(con,p,a,args.generation,args.sha256,args.runtime_key,uid)
    print(h.data(out).decode())


if __name__=="__main__":
    try:main()
    except Exception as exc:
        detail=exc.safe_code if type(exc).__module__=="app.enrollment_dual_release" and type(exc).__name__=="DualReleaseFailure" else type(exc).__name__
        print("Dual enrollment refused ("+detail+"). Check root policy and actual role/readback.",file=sys.stderr)
        sys.exit(1)
