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
    from app.enrollment_preflight import preflight,prepare,pinned,docker,cert_sha
    parser=argparse.ArgumentParser(description="审核本机预先授权的 NAS Panel SSO 配置；不会更改运行服务。")
    parser.add_argument("--panel-uid",type=int,required=True)
    sub=parser.add_subparsers(dest="cmd",required=True)
    sub.add_parser("prepare").add_argument("template",type=Path)
    sub.add_parser("enroll").add_argument("policy",type=Path)
    sub.add_parser("poll");sub.add_parser("show")
    q=sub.add_parser("preflight");q.add_argument("generation",type=int);q.add_argument("sha256")
    args=parser.parse_args()
    h.integer(args.panel_uid,1,2**31-1)
    for p,uid,mode in [(STATE,0,0o700),(PUB,0,0o755),(INBOX,args.panel_uid,0o700)]:
        secure_parents(p)
        try: p.mkdir(0o700)
        except FileExistsError: pass
        else: os.chown(p,uid,-1);os.chmod(p,mode)
        directory(p,uid,mode)
    host=Host(STATE,PUB,INBOX,0,args.panel_uid)
    if args.cmd=="prepare":
        secure_parents(args.template)
        policy=prepare(h.decode(file_bytes(args.template,0,0o600,131072)))
        put(STATE/"reviewed-policy.json",h.data(policy),0o600)
        out={"review":str(STATE/"reviewed-policy.json"),"sha256":h.digest(policy),"enrolled":False}
    elif args.cmd=="enroll":
        secure_parents(args.policy)
        policy=h.validate(h.decode(file_bytes(args.policy,0,0o600,131072)))
        pinned(policy,docker,cert_sha)
        host.enroll(policy)
        out={"enrolled":True,"active":False}
    elif args.cmd=="poll":
        out={"processed":host.poll(),"active_not_asserted":True}
    else:
        with host.db() as c:
            p=h.decode(c.execute("SELECT policy FROM authority").fetchone()[0])
            plan=h.render(c,p)
            if args.cmd=="show":
                out={"generation":plan["generation"],"sha256":h.digest(plan),"plan_file":str(STATE/"desired.json"),"applied":False}
            else:
                out=preflight(c,p,args.generation,h.match(args.sha256,h.HASH))
    print(h.data(out).decode())


if __name__=="__main__":
    try: main()
    except Exception as exc:
        # No raw source, policy paths, environment, credentials or Docker output in public logs.
        print("Enrollment operation refused ("+type(exc).__name__+"). Check operator policy, directory ownership, capacity and container pins.",file=sys.stderr)
        sys.exit(1)
