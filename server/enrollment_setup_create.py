#!/usr/bin/env python3
"""Explicit root stage-one Create-only candidate. No start, activation or migration."""
import argparse
import os
from pathlib import Path
import re
import stat
import sys


def main():
    if os.getresuid()!=(0,0,0) or not(sys.flags.isolated and sys.flags.dont_write_bytecode):
        raise SystemExit("Use root-owned Python with -IB and installed enrollment_setup_create.py.")
    root=Path(__file__).absolute().parent
    for p in [root,*root.parents]:
        st=p.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode&0o022:
            raise SystemExit("Untrusted setup tool.")
    os.umask(0o077);sys.path.insert(0,str(root))
    from app import enrollment_host as h
    from app import enrollment_setup as setup
    from app import enrollment_setup_apply as create
    ap=argparse.ArgumentParser(description="仅创建经审核的新容器，不启动、不授权、不迁移。")
    sub=ap.add_subparsers(dest="cmd",required=True)
    a=sub.add_parser("create-plan")
    a.add_argument("setup_plan",type=Path);a.add_argument("--setup-plan-sha256",required=True);a.add_argument("--output",type=Path,required=True)
    b=sub.add_parser("create-only")
    b.add_argument("create_plan",type=Path);b.add_argument("--approve-sha256",required=True)
    b.add_argument("--confirm-create-stopped",action="store_true",required=True)
    b.add_argument("--output",type=Path,required=True);b.add_argument("--review-output",type=Path,required=True)
    args=ap.parse_args()
    if args.cmd=="create-plan":
        p=h.decode(setup._read_root(str(args.setup_plan),limit=524288))
        approved=create.create_plan(p,args.setup_plan_sha256)
        setup.private_output(args.output,h.data(approved))
        print(h.data(create.create_summary(approved)).decode())
    else:
        h.check(args.confirm_create_stopped and args.output!=args.review_output,"create_explicit_stopped_approval")
        for path in (args.output,args.review_output):
            path=setup._path(str(path));setup.secure_parents(path)
            h.check(not path.is_relative_to(setup.STATE) and not path.is_relative_to("/run") and
                    stat.S_IMODE(path.parent.lstat().st_mode)==0o700 and not os.path.lexists(path),"create_output_not_fresh")
        approved=h.decode(setup._read_root(str(args.create_plan),limit=1048576))
        policy,facts=create.create_only(approved,args.approve_sha256)
        setup.private_output(args.review_output,h.data({"version":1,"state":"prepared_created_not_applied",
             "create_plan_sha256":args.approve_sha256,"policy_sha256":h.digest(policy),"observations":facts,
             "runtime_proved":False,"authorization_issued":False}))
        setup.private_output(args.output,h.data(policy))
        print(h.data({"state":"NOT_APPLIED","containers_created_only":True,"policy_sha256":h.digest(policy),
                      "runtime_proved":False,"authorization_issued":False,
                      "next":"root_review_then_seed_then_start_exact_roles_then_running_preflight"}).decode())


if __name__=="__main__":
    try:main()
    except Exception as exc:
        code=str(exc)
        safe=code if isinstance(exc,ValueError) and re.fullmatch(r"(create|setup)_[a-z_]{1,70}",code) else type(exc).__name__
        print("Create-only operation refused ("+safe+"). If a creation intent exists, retain stopped candidates and reconcile; no automatic retry.",file=sys.stderr)
        sys.exit(1)
