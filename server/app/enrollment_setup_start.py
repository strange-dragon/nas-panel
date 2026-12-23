"""Explicit first startup of exactly the two new, root-reviewed, seeded roles.

This module edits no config and issues no enrollment, admission, resume, stop,
restart or rollback. Root-owned installation and exclusive maintenance only.
"""
from __future__ import annotations
import os
import json
from pathlib import Path
import re
import sqlite3
import stat

from . import enrollment_host as h, enrollment_setup as s, enrollment_setup_apply as create
from . import enrollment_preflight as pf, enrollment_transition as tr, enrollment_runtime as rt
from .enrollment_files import directory, put
from .enrollment_private import entry
from .enrollment_release_runtime import RuntimeProof

STATE=s.STATE
JOURNAL="setup-start-v1.json"
ORDER=("authelia","haproxy")
KEEP=("panel","webmusic")
INC='{{.Id}}|{{.State.Status}}|{{.State.Running}}|{{.State.Pid}}|{{.State.StartedAt}}|{{.RestartCount}}'
ZERO="0001-01-01T00:00:00Z"
TIME=r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z"


def _no_authority():
    # Only freshly seeded, single-application closed generation zero. No
    # taking over a prior host authority, pending install, lease or publisher.
    for p in (STATE/"authority.sqlite",STATE/"authority.sqlite-wal",STATE/"authority.sqlite-shm",
              STATE/"runtime"/"transition.json",Path("/run/nas-panel-active/active.json"),
              Path("/run/nas-panel-active-state/current.json"),Path("/run/nas-panel-native-admission/current.json")):
        h.check(not os.path.lexists(p),"start_existing_authority_or_pending")


def _start_inputs(approved,p):
    h.obj(approved,"version state setup setup_sha256 facts projects missing")
    h.check(approved["version"]==1 and approved["state"]=="create_plan_not_applied" and
            approved["missing"]==sorted(ORDER),"start_only_new_gateway_pair")
    q=create._setup_setup(approved["setup"],approved["setup_sha256"])
    h.validate(p);rows=approved["facts"]["roles"]
    h.check(all(rows[k] is None for k in ORDER) and all(rows[k] and rows[k]["status"]=="running" for k in KEEP),
            "start_only_new_gateway_pair")
    record=h.decode(s._read_root(str(STATE/create.JOURNAL)))
    h.check(record["stage"]=="prepared_not_applied" and record["plan_sha256"]==h.digest(approved) and
            record["setup_sha256"]==approved["setup_sha256"] and record["policy_sha256"]==h.digest(p),
            "start_need_completed_creation")
    roles=record["confirmed_roles"]
    expected=p["roles"]|{"webmusic":p["candidates"][0]["role"]}
    h.check(set(roles)==set(expected)==set(ORDER+KEEP) and all(roles[k]["cid"]==v["cid"] for k,v in expected.items()) and
            all(roles[k]["status"]=="created" for k in ORDER) and all(roles[k]==rows[k] for k in KEEP),
            "start_creation_receipt_changed")
    return q,roles


def _incarnations(roles,started,run):
    out={}
    for role,v in sorted(roles.items()):
        fields=run(["inspect","--type","container","--format",INC,v["cid"]]).split("|")
        h.check(len(fields)==6 and fields[0]==v["cid"] and fields[5].isdigit(),"start_incarnation_changed")
        _,status,live,pid,stamp,count=fields
        running=role in KEEP or role in started
        if running:
            h.check(status=="running" and live=="true" and pid.isdigit() and int(pid)>1 and
                    re.fullmatch(TIME,stamp) and not stamp.startswith("0001-"),"start_incarnation_changed")
            if role in started:h.check(count=="0","start_unexpected_restart")
        else:
            h.check([status,live,pid,stamp,count]==["created","false","0",ZERO,"0"],"start_previously_run_or_replaced")
        out[role]=[pid,stamp,count]
    return out


def _dedicated_mount(q,roles,run):
    # Startup can write local SQLite. Refuse a normal Docker bind sharing the
    # data tree, including a parent/child bind or another stopped consumer.
    # Receive ONLY full IDs + a match bit (no other host paths/env/labels).
    # Operator must also exclude non-Docker/alias mounts and competing root.
    path=s._path(q["idp_data_dir"])
    ids=run(["ps","--all","--no-trunc","--quiet"]).splitlines()
    h.check(1<=len(ids)<=120 and len(set(ids))==len(ids) and all(re.fullmatch(h.HASH,x) for x in ids) and
            set(v["cid"] for v in roles.values())<=set(ids),"start_host_inventory_changed")
    literal=lambda v:json.dumps(str(v),ensure_ascii=False)
    prefix=str(path)+"/";length=len(prefix.encode())
    equals=" ".join(literal(x) for x in (path,*path.parents))
    overlaps="or (eq .Source "+equals+") (and (ge (len .Source) "+str(length)+") (eq (slice .Source 0 "+str(length)+") "+literal(prefix)+"))"
    fmt="{{.Id}}|{{range .Mounts}}{{if "+overlaps+"}}+{{end}}{{end}}"
    matches=[]
    for i in range(0,len(ids),24):
        chunk=ids[i:i+24]
        lines=run(["inspect","--type","container","--format",fmt,*chunk]).splitlines()
        h.check(len(lines)==len(chunk),"start_host_inventory_changed")
        for expected,line in zip(chunk,lines,strict=True):
            cid,sep,mark=line.partition("|")
            h.check(sep and cid==expected and mark in ("","+"),"start_shared_idp_mount")
            if mark:matches.append(cid)
    h.check(matches==[roles["authelia"]["cid"]],"start_shared_idp_mount")

def _identity_inputs(q,base,*,before):
    # Starting an IdP may CREATE/MIGRATE its DB. Stage two supports a new
    # dedicated *local* SQLite DB only; never migrate any household database.
    d=Path(q["idp_data_dir"]);directory(d,0,0o700)
    store=base.get("storage",{});notify=base.get("notifier",{})
    h.check(set(store)=={"encryption_key","local"} and store["local"]=={"path":"/config/db.sqlite3"} and
            set(notify)<={"filesystem","disable_startup_check"} and
            notify.get("filesystem")=={"filename":"/config/notification.txt"} and
            "redis" not in base.get("session",{}) and not ("ldap" in base.get("authentication_backend",{})),
            "start_new_local_idp_only")
    oidc=base.get("identity_providers",{}).get("oidc",{})
    clients=oidc.get("clients")
    h.check(isinstance(clients,list) and len(clients)==1 and isinstance(clients[0],dict),
            "start_dedicated_oidc_client_required")
    client=clients[0]
    h.check(client.get("public") is False and client.get("require_pkce") is True and
            client.get("grant_types")==["authorization_code"] and client.get("authorization_policy")=="two_factor" and
            client.get("redirect_uris")==[q["panel_origin"]+"/api/auth/callback"] and
            not client.get("post_logout_redirect_uris") and not client.get("request_uris") and
            not client.get("sector_identifier_uri") and not client.get("jwks_uri"),
            "start_dedicated_oidc_client_required")
    auth=base["authentication_backend"]
    h.check(set(auth)<={"file","password_change","password_reset","refresh_interval"} and
            auth.get("password_change",{}).get("disable") is True and auth.get("password_reset",{}).get("disable") is True and
            isinstance(auth.get("file"),dict),"start_no_identity_mutation")
    name=auth["file"].get("path")
    h.check(isinstance(name,str) and re.fullmatch(r"/config/[A-Za-z0-9_.-]+",name) and
            name.rsplit("/",1)[-1] not in (".","..","db.sqlite3","notification.txt"),"start_identity_file")
    u=(d/name.rsplit("/",1)[-1]).lstat()
    h.check(stat.S_ISREG(u.st_mode) and u.st_uid==0 and not u.st_mode&0o022 and u.st_nlink==1,"start_identity_source_unsafe")
    for name in ("db.sqlite3","db.sqlite3-wal","db.sqlite3-shm","db.sqlite3-journal","notification.txt"):
        path=d/name
        if os.path.lexists(path):
            v=path.lstat()
            h.check(not before and stat.S_ISREG(v.st_mode) and v.st_uid==0 and v.st_nlink==1 and
                    not v.st_mode&0o022,"start_existing_idp_data")
    # Metadata only. No user file or credentials are read or logged.
    sd=d.lstat()
    return [sd.st_dev,sd.st_ino,u.st_dev,u.st_ino,u.st_size,u.st_ctime_ns]


def _seed(q,p,base):
    root=STATE/"runtime"
    # Artifacts() is also an initializer. Require all directories to exist
    # first so a read-only start plan cannot invent any missing setup piece.
    for path in (root,root/"edge",root/"idp",root/"edge/generations",root/"idp/generations",root/"edge/inputs",root/"control"):
        directory(path,0,0o700)
    art=tr.Artifacts(root)
    k,var=art.current("edge")
    h.check(var=="hold" and art.current("idp")== (k,"idp"),"start_need_initial_closed_selectors")
    h.check({f.name for f in root.glob("manifest-*.json")}=={"manifest-"+k+".json"} and
            {f.name for f in (root/"edge/generations").iterdir()}=={k+"-hold",k+"-target"} and
            {f.name for f in (root/"idp/generations").iterdir()}=={k+"-idp"},"start_existing_generation_history")
    with sqlite3.connect(":memory:") as db:
        h.schema(db,p);plan=h.render(db,p)
    h.check(plan["generation"]==0 and not plan["bindings"],"start_pristine_generation_required")
    inputs=art.inputs()
    r=rt.render(plan,p,base,runtime_inputs=inputs)
    h.check(k==h.digest([r["source_sha256"],inputs]),"start_seed_key_changed")
    m=art.get(k,p)
    h.check(m=={"version":1,"key":k,"authority_sha256":h.digest(p),"desired_generation":0,
                "plan_sha256":h.digest(plan),"hold_marker":r["hold_marker"],"target_marker":r["target_marker"],
                "inputs":inputs,"hashes":{n:tr.sha(r[n]) for n in ("hold.cfg","target.cfg","configuration.json","closed.map")}}
            and r["closed.map"]==b"release closed\n","start_seed_bytes_changed")
    for f in [art.path("edge",k,"hold"),art.path("edge",k,"target")]:
        h.check({x.name for x in f.iterdir()}=={"haproxy.cfg","closed.map"},"start_unreviewed_seed_files")
    h.check({x.name for x in art.path("idp",k,"idp").iterdir()}=={"configuration.json"},"start_unreviewed_seed_files")
    return art,m,plan


def _observe(approved,p,started,run):
    _no_authority()
    q,roles=_start_inputs(approved,p)
    files,base=s._file_facts(q,seed=True)
    art,m,plan=_seed(q,p,base)
    idsource=_identity_inputs(q,base,before="authelia" not in started)
    daemon=run(["info","--format","{{.ID}}"]);images=s._images(q,run);nets=s._networks(q,run)
    r=s._roles(q,images,nets,run,started={k:roles[k]["cid"] for k in started})
    facts={"daemon_id":daemon,"files":files,"roles":r,"images":images,"networks":nets,"service":s._catalog(q,r["panel"],run)}
    old=approved["facts"]
    h.check(all(facts[k]==old[k] for k in ("daemon_id","images","files","service")) and
            set(nets)==set(old["networks"]) and all(x and x["id"]==old["networks"][k]["id"] for k,x in nets.items()),
            "start_reviewed_inputs_changed")
    for k,v in roles.items():
        cur=r[k]
        status="running" if k in KEEP or k in started else "created"
        h.check(cur is not None and cur["status"]==status and all(cur[field]==v[field] for field in
            ("cid","config_hash","shape_sha256","mounts_sha256")) and (k in started or cur==v),"start_role_changed")
    h.check(create._verify(q,facts,create._projects(q),set(ORDER),run)==approved["projects"],"start_compose_or_image_changed")
    _dedicated_mount(q,roles,run)
    inc=_incarnations(roles,started,run)
    if "haproxy" not in started:h.check(not any((art.root/"control").iterdir()),"start_prior_control_socket")
    _no_authority()
    return {"runtime_key":m["key"],"manifest_sha256":h.digest(m),"identity_source":idsource,
            "incarnations":inc,"facts_sha256":h.digest(facts)},art,m,plan


def _plan(approved,p,run):
    h.check(not os.path.lexists(STATE/JOURNAL),"start_prior_attempt_requires_reconciliation")
    one,*_=_observe(approved,p,set(),run)
    two,*_=_observe(approved,p,set(),run)
    h.check(one==two,"start_observation_changed")
    return {"version":1,"state":"start_plan_not_applied","creation":approved,"policy":p,
            "create_sha256":h.digest(approved),"policy_sha256":h.digest(p),"review":one,
            "order":list(ORDER)}


def start_plan(approved,p,*,run=pf.docker):
    with create._lock():return _plan(approved,p,run)


def _prove_idp(p,art,m,plan,run):
    engine=tr.DockerEdge(p,art,run=run)
    engine.native_validate_idp(m["key"],m)
    tr.wait(engine.run_health,30)
    engine.native_hash(engine.idp,rt.IDP_CFG,m["hashes"]["configuration.json"])
    engine.prove_idp_policy(plan)


def _prove_closed(q,p,art,m,plan):
    proof=RuntimeProof(p,art,m,q["panel_uid"],45)
    roles=proof.role_snapshot()
    proof.native.shape()
    source=proof._files(variant="hold")
    proof.native.native_validate_edge(m["key"],"hold",m)
    proof.native.native_validate_idp(m["key"],m)
    proof.native.run_health();proof.native.prove_idp_policy(plan)
    worker,stamp=tr.wait(lambda:proof.worker("closed",variant="hold"),20)
    proof.native.tls_closed(m["hold_marker"])
    if proof.relay is not None:
        h.check(entry(proof,worker) is None,"start_private_gate_not_empty")
        # The only reachable bootstrap probes are the fixed anonymous
        # version/identity checks. They neither authenticate nor arm the gate.
        proof.native.verify_upstream()
        h.check(entry(proof,worker) is None,"start_private_gate_not_empty")
    h.check(roles==proof.role_snapshot() and source==proof._files(variant="hold") and
            (worker,stamp)==proof.worker("closed",variant="hold"),"start_live_proof_changed")
    return {"worker":worker,"public":"closed","private":"empty" if proof.relay is not None else "not_configured"}


def _write(record):
    put(STATE/JOURNAL,h.data(record),0o600)


def start_closed(plan,digest,*,run=pf.docker):
    h.check(h.digest(plan)==h.match(digest,h.HASH),"start_approval_digest")
    h.obj(plan,"version state creation policy create_sha256 policy_sha256 review order")
    with create._lock():
        h.check(not os.path.lexists(STATE/JOURNAL),"start_prior_attempt_requires_reconciliation")
        approved,p=plan["creation"],plan["policy"]
        h.check(_plan(approved,p,run)==plan,"start_approval_changed")
        q,rows=_start_inputs(approved,p)
        record={"version":1,"start_sha256":digest,"policy_sha256":h.digest(p),"stage":"intent","confirmed":[]}
        _write(record)
        try:
            stable=plan["review"];done=set();pins=stable["incarnations"].copy()
            def confirm():
                obs,art,m,zero=_observe(approved,p,done,run)
                h.check(all(obs[k]==stable[k] for k in ("runtime_key","manifest_sha256","identity_source")) and
                        all(obs["incarnations"][k]==v for k,v in pins.items()),"start_external_change")
                return obs,art,m,zero
            for role in ORDER:
                confirm()
                cid=rows[role]["cid"]
                record={**record,"stage":"starting","current":role}
                _write(record)
                # By immutable CID only. Timeout = uncertain, never retry.
                run(["start",h.match(cid,h.HASH)],output=False,timeout=45)
                done.add(role);pins.pop(role)
                obs,art,m,zero=confirm();pins[role]=obs["incarnations"][role]
                if role=="authelia":
                    record={**record,"stage":"checking_idp_health"};_write(record)
                    _prove_idp(p,art,m,zero,run)
                confirm()
                record={**record,"stage":"started","current":None,"confirmed":[r for r in ORDER if r in done]}
                _write(record)
            record={**record,"stage":"checking_public_and_private_closed"};_write(record)
            _,art,m,zero=confirm();proof=_prove_closed(q,p,art,m,zero)
            confirm()
            _write({**record,"stage":"running_closed_not_enrolled","incarnations":pins,"proof":proof})
            return {"state":"RUNNING_CLOSED","started":list(ORDER),"retained":list(KEEP),
                    "enrolled":False,"authorization_issued":False,"closed_proof":proof}
        except BaseException:
            _write({**record,"stage":"blocked","last_known_stage":record["stage"]})
            raise
