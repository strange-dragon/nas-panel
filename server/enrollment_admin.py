"""Installed host CLI. Requires a root-owned, trusted release and dependency environment."""
import argparse
import os
from pathlib import Path
import stat
import sys

STATE=Path("/var/lib/nas-panel-enrollment")
PUB=Path("/run/nas-panel-enrollment")
INBOX=Path("/run/nas-panel-enrollment-inbox")


def main():
    if os.geteuid()!=0 or not(sys.flags.isolated and sys.flags.dont_write_bytecode):
        raise SystemExit("run with a root-owned Python interpreter: python -IB /opt/nas-panel/server/enrollment_admin.py")
    root=Path(__file__).absolute().parent
    for part in [root,*root.parents]:
        st=part.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode&0o022: raise SystemExit("untrusted release")
    os.umask(0o077)
    sys.path.insert(0,str(root))
    from app import enrollment_host as h
    from app.enrollment_files import Host,directory,secure_parents,file_bytes,put
    from app.enrollment_preflight import preflight,prepare,pinned,docker,cert_sha,upstream_leaf
    parser=argparse.ArgumentParser(description="审核本机预先授权的 NAS Panel SSO 配置。仅明确授权的运行入口执行维护。")
    parser.add_argument("--panel-uid",type=int,required=True)
    sub=parser.add_subparsers(dest="cmd",required=True)
    sub.add_parser("prepare").add_argument("template",type=Path)
    sub.add_parser("enroll").add_argument("policy",type=Path)
    sub.add_parser("poll");sub.add_parser("show")
    sub.add_parser("review-upstream-tls").add_argument("policy",type=Path)
    sub.add_parser("runtime-init")
    seed=sub.add_parser("runtime-seed")
    seed.add_argument("policy",type=Path);seed.add_argument("idp_base",type=Path)
    sub.add_parser("runtime-stage").add_argument("idp_base",type=Path)
    # Actual closed install is explicitly maintenance-only and not called by poll.
    r=sub.add_parser("runtime-install-closed");r.add_argument("generation",type=int);r.add_argument("sha256")
    r.add_argument("runtime_key");r.add_argument("--maintenance",action="store_true",required=True)
    q=sub.add_parser("preflight");q.add_argument("generation",type=int);q.add_argument("sha256")
    q=sub.add_parser("runtime-activate");q.add_argument("generation",type=int);q.add_argument("sha256");q.add_argument("runtime_key")
    q.add_argument("--enable",action="store_true",required=True)
    sub.add_parser("runtime-renew");sub.add_parser("runtime-withdraw")
    q=sub.add_parser("runtime-private-enable");q.add_argument("generation",type=int);q.add_argument("sha256");q.add_argument("runtime_key")
    q.add_argument("--enable",action="store_true",required=True)
    sub.add_parser("runtime-private-renew");sub.add_parser("runtime-private-withdraw")
    ar=sub.add_parser("runtime-auto-enable");ar.add_argument("idp_base",type=Path)
    ar.add_argument("--maintenance",action="store_true",required=True)
    sub.add_parser("runtime-auto-reconcile")
    args=parser.parse_args()
    h.integer(args.panel_uid,1,2**31-1)
    for p,uid,mode in [(STATE,0,0o700),(PUB,0,0o755),(INBOX,args.panel_uid,0o700)]:
        secure_parents(p)
        try: p.mkdir(0o700)
        except FileExistsError: pass
        else: os.chown(p,uid,-1);os.chmod(p,mode)
        directory(p,uid,mode)
    host=Host(STATE,PUB,INBOX,0,args.panel_uid)
    if args.cmd in ("runtime-init","runtime-seed"):
        import sqlite3
        from app.enrollment_transition import Artifacts
        art=Artifacts(STATE/"runtime")
        if args.cmd=="runtime-init":
            out={"initialized":True,"active":False}
        else:
            # Initial explicit seed, before dedicated proxy/IdP start. This
            # does not create or restart any container; never take over existing
            # selects or a registered production deployment.
            h.check(not any(os.path.lexists(art.root/role/"current") for role in ("edge","idp")),"runtime_already_seeded")
            h.check(not (STATE/"authority.sqlite").exists(),"enroll_after_initial_seed")
            secure_parents(args.policy);secure_parents(args.idp_base)
            p=h.validate(h.decode(file_bytes(args.policy,0,0o600,131072)))
            base=h.decode(file_bytes(args.idp_base,0,0o600,1048576))
            with sqlite3.connect(":memory:") as db:
                h.schema(db,p);m=art.build(h.render(db,p),p,base)
            art.select("edge",m["key"],"hold");art.select("idp",m["key"],"idp")
            out={"runtime_key":m["key"],"active":False,"seeded":True}
    elif args.cmd=="prepare":
        secure_parents(args.template)
        policy=prepare(h.decode(file_bytes(args.template,0,0o600,131072)))
        put(STATE/"reviewed-policy.json",h.data(policy),0o600)
        out={"review":str(STATE/"reviewed-policy.json"),"sha256":h.digest(policy),"enrolled":False}
    elif args.cmd=="enroll":
        secure_parents(args.policy)
        policy=h.validate(h.decode(file_bytes(args.policy,0,0o600,131072)))
        pinned(policy,docker,cert_sha)
        for item in policy["candidates"]:
            name=item.get("upstream_tls_name")
            if name is not None:
                h.check(upstream_leaf(item["base_url"],name)==item["upstream_leaf_sha256"],"upstream_tls_changed")
        host.enroll(policy)
        out={"enrolled":True,"active":False}
    elif args.cmd=="poll":
        out={"processed":host.poll(),"active_not_asserted":True}
    elif args.cmd in ("runtime-auto-enable","runtime-auto-reconcile"):
        from app import enrollment_auto as auto
        if args.cmd=="runtime-auto-enable":
            h.check(args.maintenance)
            out=auto.enable(host,args.panel_uid,args.idp_base)
        else:out=auto.reconcile(host,args.panel_uid)
    elif args.cmd=="review-upstream-tls":
        secure_parents(args.policy)
        new=h.validate(h.decode(file_bytes(args.policy,0,0o600,131072)))
        with host.db() as c:
            old=h.decode(c.execute("SELECT policy FROM authority").fetchone()[0])
            pinned(old,docker,cert_sha)
            h.review_tls_identity(c,old,new,upstream_leaf,state_root=STATE,active_path=Path("/run/nas-panel-active/active.json"))
            host.publish(c,new)
            out={"reviewed":True,"active":False,"generation":h.render(c,new)["generation"]}
    else:
        with host.db() as c:
            p=h.decode(c.execute("SELECT policy FROM authority").fetchone()[0])
            # A dual ledger is never a single-profile runtime operation.
            h.check("managed_profile" not in p or args.cmd=="show","dual_requires_dedicated_cli")
            # Renewal only compares committed generation and exact private
            # desired/manifest bytes; don't re-render every timer tick.
            if args.cmd in ("runtime-activate","runtime-renew","runtime-withdraw","runtime-private-enable","runtime-private-renew","runtime-private-withdraw"):
                from app.enrollment_transition import Artifacts
                from app import enrollment_release as release, enrollment_auto as auto, enrollment_private as native_gate
                if args.cmd=="runtime-activate":
                    h.check(args.enable and not auto.configured(c),"automatic_requires_reconciliation")
                try:
                    artifacts=Artifacts(STATE/"runtime")
                except BaseException:
                    # A missing or broken artifact tree must not prevent the
                    # independent denial, or rearm automatic scheduling.
                    if args.cmd in ("runtime-renew","runtime-withdraw","runtime-private-renew","runtime-private-withdraw"):
                        from app.enrollment_active import withdraw_for_policy
                        try:
                            if args.cmd in ("runtime-withdraw","runtime-private-withdraw"):auto.disarm(c)
                            if args.cmd!="runtime-withdraw":native_gate.invalidate(c,disabled=args.cmd=="runtime-private-withdraw")
                        finally:withdraw_for_policy(c,p)
                    raise
                if args.cmd=="runtime-activate":
                    out=release.activate(c,p,artifacts,args.generation,args.sha256,args.runtime_key,args.panel_uid)
                elif args.cmd=="runtime-renew":
                    if release.block(c) is None and native_gate.has_cursor():
                        out=native_gate.renew(c,p,artifacts,args.panel_uid)
                    else:out=auto.renew_if_allowed(c,p,artifacts,args.panel_uid)
                elif args.cmd=="runtime-private-enable":
                    out=native_gate.enable(c,p,artifacts,args.generation,args.sha256,args.runtime_key,args.panel_uid)
                elif args.cmd=="runtime-private-renew":out=native_gate.renew(c,p,artifacts,args.panel_uid)
                elif args.cmd=="runtime-private-withdraw":
                    try:public=auto.withdraw(c,p,artifacts,args.panel_uid)
                    finally:out=native_gate.stop(c,p,artifacts,args.panel_uid)
                    h.check(public["physical_gate"]=="closed","private_clear_unproved")
                else:out=auto.withdraw(c,p,artifacts,args.panel_uid)
                print(h.data(out).decode());return
            plan=h.render(c,p)
            if args.cmd=="show":
                out={"generation":plan["generation"],"sha256":h.digest(plan),"plan_file":str(STATE/"desired.json"),"applied":False}
            elif args.cmd=="preflight":
                out=preflight(c,p,args.generation,h.match(args.sha256,h.HASH))
            else:
                from app.enrollment_transition import Artifacts,DockerEdge,apply_closed
                from app import enrollment_auto as auto
                h.check(not auto.configured(c),"automatic_requires_reconciliation")
                artifacts=Artifacts(STATE/"runtime")
                if args.cmd=="runtime-stage":
                    secure_parents(args.idp_base)
                    out=artifacts.build(plan,p,h.decode(file_bytes(args.idp_base,0,0o600,1048576)))
                else:
                    h.check(args.maintenance and plan["generation"]==args.generation and h.digest(plan)==h.match(args.sha256,h.HASH),
                            "desired_changed")
                    from app.enrollment_active import withdraw_for_policy
                    desired=artifacts.get(args.runtime_key,p)
                    from app import enrollment_private as native_gate, enrollment_release as release
                    if h.native_transport(p["candidates"][0]) is not None and native_gate.scope(c) is not None:
                        release.withdraw(c,p,artifacts,args.panel_uid)
                        native_gate.stop(c,p,artifacts,args.panel_uid)
                    out=apply_closed(c,p,artifacts,desired,DockerEdge(p,artifacts),withdraw_for_policy)
    print(h.data(out).decode())


if __name__=="__main__":
    try: main()
    except Exception as exc:
        # No raw source, policy paths, environment, credentials or Docker output in public logs.
        detail=exc.safe_code if type(exc).__module__=="app.enrollment_release" and type(exc).__name__=="ReleaseFailure" else type(exc).__name__
        print("Enrollment operation refused ("+detail+"). Check operator policy, directory ownership, capacity and container pins.",file=sys.stderr)
        sys.exit(1)
