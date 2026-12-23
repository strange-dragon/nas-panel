#!/usr/bin/env python3
"""Second, explicitly approved, root-only start of the new dedicated pair."""
import argparse
import os
from pathlib import Path
import re
import stat
import sys


def main():
    if os.getresuid()!=(0,0,0) or not(sys.flags.isolated and sys.flags.dont_write_bytecode):
        raise SystemExit("Use root-owned Python with -IB and installed enrollment_setup_start.py.")
    script=Path(__file__).absolute()
    st=script.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_mode&0o022:raise SystemExit("Untrusted setup tool.")
    root=script.parent
    for p in [root,*root.parents]:
        st=p.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode&0o022:raise SystemExit("Untrusted setup tool.")
    os.umask(0o077);sys.path.insert(0,str(root))
    from app import enrollment_host as h, enrollment_setup as s, enrollment_setup_start as start
    ap=argparse.ArgumentParser(description="已审核创建、已种入关闭配置后，只启动本次新建的 IdP 与代理。")
    sub=ap.add_subparsers(dest="cmd",required=True)
    a=sub.add_parser("start-plan");a.add_argument("creation",type=Path);a.add_argument("policy",type=Path)
    a.add_argument("--output",type=Path,required=True)
    b=sub.add_parser("start-closed");b.add_argument("plan",type=Path);b.add_argument("--approve-sha256",required=True)
    b.add_argument("--confirm-start-new-pair",action="store_true",required=True)
    args=ap.parse_args()
    read=lambda path,limit:h.decode(s._read_root(str(path),limit=limit))
    if args.cmd=="start-plan":
        plan=start.start_plan(read(args.creation,1048576),read(args.policy,131072))
        s.private_output(args.output,h.data(plan))
        q=plan["creation"]["setup"]["request"];role=q["roles"]["haproxy"]
        # Source must still have the exact audited digest. Don't echo env/data.
        src=s._read_root(role["compose_files"][0])
        h.check(s.sha(src)==plan["creation"]["facts"]["files"]["sha256"][role["compose_files"][0]],
                "start_compose_or_image_changed")
        ports=h.decode(src)["services"][role["compose_service"]].get("ports",[])
        out={"state":"NOT_APPLIED","start_sha256":h.digest(plan),"order":plan["order"],
             "edge_published_ports":ports,"retained":["panel","webmusic"],"authorization_issued":False,
             "effect":"start_dedicated_idp_and_closed_gateway_only_new_local_identity_database"}
    else:
        h.check(args.confirm_start_new_pair,"start_requires_explicit_review")
        out=start.start_closed(read(args.plan,1048576),args.approve_sha256)
    print(h.data(out).decode())


if __name__=="__main__":
    try:main()
    except Exception as exc:
        c=str(exc)
        native={"native_check_failed","daemon_changed","role_changed","unexpected_network_peers","role_identity_changed",
                "parent_changed","worker_generation","old_worker","worker_gate","master_peer","master_socket",
                "idp_policy_answer_uncertain","public_tls_changed","tls_gate_unproved","runtime_mount_unsafe",
                "mounted_generation_changed","panel_nonroot_changed","private_table_readback","native_version_changed",
                "upstream_tls_changed","native_anonymous","proof_deadline","selector_changed","mounted_input_changed"}
        safe=c if isinstance(exc,ValueError) and (re.fullmatch("(start|create|setup)_[a-z_]{1,70}",c) or c in native) else type(exc).__name__
        print("Closed start refused ("+safe+"). Keep the recorded state; no automatic retry or rollback.",file=sys.stderr)
        sys.exit(1)
