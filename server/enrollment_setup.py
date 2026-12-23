#!/usr/bin/env python3
"""Root-only read-only planning. This tool never creates, starts, or edits Docker."""
import argparse
import os
from pathlib import Path
import re
import stat
import sys


def main():
    if os.getresuid() != (0,0,0) or not (sys.flags.isolated and sys.flags.dont_write_bytecode):
        raise SystemExit("Use root-owned Python with -IB and the installed enrollment_setup.py.")
    root=Path(__file__).absolute().parent
    for p in [root,*root.parents]:
        st=p.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode&0o022:
            raise SystemExit("Untrusted setup tool.")
    os.umask(0o077);sys.path.insert(0,str(root))
    from app import enrollment_host as h
    from app import enrollment_setup as setup
    ap=argparse.ArgumentParser(description="只读审核：不启动容器、不安装、不授权。")
    sub=ap.add_subparsers(dest="cmd",required=True)
    a=sub.add_parser("setup-plan")
    a.add_argument("request",type=Path);a.add_argument("--output",type=Path,required=True)
    b=sub.add_parser("prepare-created")
    b.add_argument("plan",type=Path);b.add_argument("--plan-sha256",required=True)
    b.add_argument("--output",type=Path,required=True);b.add_argument("--review-output",type=Path,required=True)
    args=ap.parse_args()
    if args.cmd=="setup-plan":
        request=h.decode(setup._read_root(str(args.request),limit=131072))
        plan=setup.setup_plan(request)
        setup.private_output(args.output,h.data(plan))
        print(h.data(setup.summary(plan)).decode())
    else:
        h.check(args.output!=args.review_output,"setup_output_paths_overlap")
        plan=h.decode(setup._read_root(str(args.plan),limit=524288))
        p,facts=setup.prepare_created(plan,args.plan_sha256)
        report={"version":1,"state":"prepared_created_not_applied","plan_sha256":args.plan_sha256,
                "policy_sha256":h.digest(p),"observations":facts,"runtime_proved":False,"authorization_issued":False}
        setup.private_output(args.review_output,h.data(report))
        setup.private_output(args.output,h.data(p))
        print(h.data({"state":"NOT_APPLIED","policy_sha256":h.digest(p),
              "runtime_proved":False,"authorization_issued":False,
              "next":"root_review_then_seed_then_start_exact_roles_then_running_preflight"}).decode())


if __name__=="__main__":
    try:main()
    except Exception as exc:
        # Fixed safe labels only. Never print source file contents, SQL rows,
        # arbitrary exception text, environment or Docker stderr.
        code=str(exc)
        label=code if isinstance(exc,ValueError) and re.fullmatch(r"setup_[a-z_]{1,70}",code) else type(exc).__name__
        print("Setup refused ("+label+"). No persistent Docker configuration was changed.",file=sys.stderr)
        sys.exit(1)
