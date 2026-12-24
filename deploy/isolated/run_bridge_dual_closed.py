"""Actual original webMusic + qBit managed dual CI runner, closed by default.

Only the genuine root dual closed CLI may create selectors, stage, reload,
restart and prove the shared runtime. The explicit --positive mode delegates
actual dual root admission and browser checks to the independent fixture.
The separate --auto-reconcile mode uses genuine page proposals and the actual
dual root reconciler on the pristine verified seed. No renderer, fake publisher or torrents in this runner.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import sys
import threading

import bridge_business_setup as setup
from run_bridge_business import root_guard, source_archive, wait, safe_setup_failure


def checkout(sha):
    repo=Path(__file__).resolve().parents[2]
    setup.require(Path(os.environ["GITHUB_WORKSPACE"]).resolve()==repo and
                  not any(os.getenv(k) for k in ("DOCKER_HOST","DOCKER_CONTEXT","DOCKER_TLS_VERIFY","DOCKER_CERT_PATH")),
                  "exact local trusted checkout")
    git=["/usr/bin/git","-c","safe.directory="+str(repo),"-C",str(repo)]
    for path in ("deploy/isolated/run_bridge_dual_closed.py","deploy/isolated/run_bridge_business.py","deploy/isolated/bridge_business_setup.py"):
        setup.require(setup.cmd(git+["hash-object","--no-filters",str(repo/path)]).strip()
                      ==setup.cmd(git+["rev-parse",sha+":"+path]).strip(),"exact fixture source")


def identity_network(project,created,qb):
    block=qb.choose_subnet();gateway=str(block.network_address+1);name=project+"-identity"
    setup.docker("network","create","--internal","--subnet",str(block),"--gateway",gateway,name)
    created.append(name)
    data=setup.docker("network","inspect","--format",
            "{{.Id}}|{{.Driver}}|{{.Internal}}|{{range .IPAM.Config}}{{.Gateway}};{{end}}",name).decode().strip().split("|")
    setup.require(len(data)==4 and re.fullmatch("[a-f0-9]{64}",data[0]) and data[1:]==["bridge","true",gateway+";"],
                  "identity network pin")
    ips={role:str(block.network_address+offset) for role,offset in (("haproxy",10),("authelia",11),("panel",12))}
    return name,data[0],block,ips


def validate_compose(doc,*,qbit_egress):
    sv=doc["services"]
    expected={"haproxy":{"fixture","app","qb-app"},"authelia":{"fixture"},"panel":{"fixture","qb-app"},
              "webmusic":{"app","egress"},"qbittorrent":{"qb-app","qb-egress"} if qbit_egress else {"qb-app"}}
    setup.require(set(sv)==set(expected),"exact five dual roles")
    for role,nets in expected.items():
        item=sv[role]
        caps={v.removeprefix("CAP_") for v in item["cap_drop"]}
        setup.require(not item.get("ports") and not item.get("privileged") and not item.get("network_mode")
                      and set(item["networks"])==nets and not item.get("cap_add")
                      and ("ALL" in caps or {"NET_RAW","NET_ADMIN"}<=caps)
                      and any(v in ("no-new-privileges","no-new-privileges:true") for v in item["security_opt"]),
                      "dual effective role scope")
        setup.require(all("docker.sock" not in m["target"] and "witness" not in m["target"]
                          and "/run/nas-panel-native-admission"!=m["target"] for m in item["volumes"]),
                      "dual no witness/authority mounts")


def role(compose,project,name,ip,h):
    cid=compose("ps","--all","--quiet",name).decode().strip()
    setup.require(re.fullmatch("[a-f0-9]{12,64}",cid),"fixture CID")
    row=setup.docker("inspect","--type","container","--format",
        '{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}',
        cid).decode().strip().split("|")
    setup.require(len(row)==4 and row[2:]==[project,name],"actual Compose role")
    h.match(row[0],h.HASH);h.match(row[1],"sha256:"+h.HASH)
    return dict(cid=row[0],image_id=row[1],compose_project=project,compose_service=name,ip=ip)


def stage_services(panel,payloads):
    code=("import sys,json;from app.integrations import store;"
          "rows={k:store.create_service(v,'disposable-dual-bootstrap') for k,v in json.load(sys.stdin).items()};"
          "print(json.dumps({k:{'id':v['id'],'sso_revision':v['sso_revision']} for k,v in rows.items()}))")
    # The policy consumes the login authorization generation, not the edit/
    # collection CAS revision. Keep this narrow Docker readback explicit.
    rows=json.loads(setup.docker("exec","-i",panel,"python","-B","-c",code,stdin=setup.dump(payloads)))
    setup.require(isinstance(rows,dict) and set(rows)==set(payloads) and all(
        isinstance(v,dict) and set(v)=={"id","sso_revision"}
        and isinstance(v["id"],str) and re.fullmatch(r"[a-f0-9]{32}",v["id"])
        and type(v["sso_revision"]) is int and 0<v["sso_revision"]<2**53
        for v in rows.values()),"dual Panel login revision readback")
    return rows


def actual_qbit_egress(p,music):
    # Only fixed synthetic data on the actual reviewed local gateway; no
    # outgoing Internet, torrent traffic, alternate auth or sidecar.
    c=p["candidates"][1];eg=c["direct_network"]["egress"]
    if eg is None:return
    from http.server import ThreadingHTTPServer
    role=c["role"]
    with ThreadingHTTPServer((eg["gateway_ip"],0),music.EgressHandler) as server:
        th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
        try:
            got=music.request(eg["gateway_ip"],server.server_port,source=eg["ip"],path="/proof",kind="egress",
                              mode="http",pid=music.ns_pid(role))
            setup.require(got=="egress-ok","qbit synthetic egress")
        finally:
            server.shutdown();th.join(5)
    setup.require(music.request(eg["ip"],8443,source=eg["gateway_ip"],mode="connect")=="network-denied",
                  "qbit egress native management listener")
    print("PASS dual fixture: qBit actual namespace synthetic data path and egress management listener refusal; no Internet/P2P claim.",flush=True)


def check_receipt(rid,c,revision,groups,h,file_bytes):
    raw=file_bytes(setup.CATALOG/("receipt-"+rid+".json"),0,0o644,2048)
    v=h.decode(raw)
    setup.require(v["request_id"]==rid and v["candidate_id"]==c["candidate_id"] and v["revision"]==revision and
                  v["state"]=="candidate_not_applied" and v["code"]=="ok","dual typed receipt")
    cat=h.decode(file_bytes(setup.CATALOG/"catalog.json",0,0o644,131072))
    rows=[row for row in cat["candidates"] if row["candidate_id"]==c["candidate_id"]]
    setup.require(len(rows)==1 and rows[0]["revision"]==revision and rows[0]["groups"]==groups and
                  rows[0]["state"]==("retired" if not groups else "staged"),"dual staged catalog")


def closed_call(dual,source,action,*args):
    # Fixed operation labels only; no native policy bytes or raw stderr.
    print("Disposable actual dual CLI "+action+": starting",flush=True)
    value=dual.dual_cli(source,action,*args)
    print("Disposable actual dual CLI "+action+": passed",flush=True)
    return value


def application_counts(engine,w,p):
    expected={"be_nasp_"+c["service_id"] for c in p["candidates"]}
    raw=engine.master(f"@!{w} show stat")
    rows=list(csv.DictReader(raw.strip().removeprefix("# ").splitlines()))
    vals=[(r["pxname"],int(r["stot"])) for r in rows if r.get("pxname") in expected and r.get("svname")=="application"]
    setup.require(len(vals)==2 and set(k for k,_ in vals)==expected and all(v>=0 for _,v in vals),
                  "actual two app backend counters")
    return dict(vals)


def prove_closed(source,dual,rt_dual,art,p,key,variant,plan):
    # Actual production proof, followed by the same driver's read-only marker
    # and backend-counter observation. Neither function can open a worker.
    from bridge_business_authority import started,worker_start
    from bridge_auto_business import empty_head
    from app import enrollment_private as native_gate
    result=closed_call(dual,source,"runtime-dual-prove-closed")
    setup.require(set(result)=={"state","generation","active","production_enable","worker","idp_pid","runtime_pin"}
                  and result["generation"]==plan["generation"] and re.fullmatch("[a-f0-9]{64}",result["runtime_pin"]),
                  "actual dual closed proof shape")
    manifest=art.get(key,p);marker=manifest[variant+"_marker"]
    engine=rt_dual.DualDockerEdge(p,art)
    master,idp=engine.shape();w=engine.worker(marker)
    setup.require(w==result["worker"] and idp==result["idp_pid"] and
                  art.current("edge")== (key,variant) and art.current("idp")== (key,"idp"),
                  "actual selected dual worker")
    before=application_counts(engine,w,p)
    setup.require(engine.observe_edge(manifest,variant)==w,"actual both public 503")
    engine.private_empty(marker,w)
    setup.require(application_counts(engine,w,p)==before and not os.path.lexists(native_gate.CURRENT),
                  "actual both public closed no native hit and no private issuance")
    lease_generation=empty_head(engine,p["roles"]["panel"]["cid"])
    # Same original roles and their actual native listener inode/PID
    # ownership throughout global proxy/IdP maintenance.
    proof=rt_dual.DualRuntimeProof(p,art,manifest,setup.PANEL_UID)
    pins=proof.role_snapshot()
    anchors={k:pins[k] for k in ("panel","webmusic","qbittorrent")}
    for c in p["candidates"]:
        role=c["adapter_id"];native_port=7654 if role=="webmusic" else 8443
        anchors[role+"_listener"]=rt_dual.relay.listener(pins[role][0],c["role"]["ip"],native_port)
    setup.require(engine.worker(marker)==w and engine.identity("authelia")==idp,"dual observation changed")
    return {"worker":worker_start(master,w),"idp":started(idp),"anchors":anchors,"lease_generation":lease_generation}


def install_stage(source,dual,rt_dual,art,p,base_path,previous,expected_generation,expected_adapters,unchanged=None):
    from app import enrollment_host as h
    m=closed_call(dual,source,"runtime-dual-stage",base_path)
    setup.require(m["desired_generation"]==expected_generation and re.fullmatch("[a-f0-9]{64}",m["key"]),
                  "dual desired runtime stage")
    plan=art.plan(m["key"],p)
    setup.require(m["plan_sha256"]==h.digest(plan) and
                  set(plan["bindings"])=={c["service_id"] for c in p["candidates"] if c["adapter_id"] in expected_adapters},
                  "dual expected staged bindings")
    if unchanged:
        sid,old=unchanged
        setup.require(plan["bindings"].get(sid)==old,"unchanged sibling binding")
    actual=closed_call(dual,source,"runtime-dual-install-closed",m["desired_generation"],m["plan_sha256"],m["key"],"--maintenance")
    setup.require(actual=={"state":"dual_closed_installed","generation":expected_generation,"active":False,
                           "production_enable":False},"actual dual closed install")
    now=prove_closed(source,dual,rt_dual,art,p,m["key"],"target",plan)
    setup.require(now["worker"]!=previous["worker"] and now["idp"]!=previous["idp"] and
                  now["anchors"]==previous["anchors"] and now["lease_generation"]>previous["lease_generation"],
                  "dual global maintenance preserves original native roles")
    return plan,now


def run(sha,*,positive=False,auto_reconcile=False):
    setup.require(not (positive and auto_reconcile),"exclusive dual runner mode")
    browser_mode=positive or auto_reconcile
    process_as=root_guard(sha);checkout(sha)
    os.umask(0o077)
    root=Path("/run")/("nasp-biz-"+secrets.token_hex(16));setup.ensure(root)
    browser=(Path("/run")/("nasp-biz-browser-"+secrets.token_hex(16)) if browser_mode else root/"tls-public-ca")
    setup.ensure(browser)
    if browser_mode:browser.chmod(0o711)
    project="naspbiz"+secrets.token_hex(8)
    networks=[];owned_paths=[];mounts=[];command=None;compose_created=False
    images=(project+"-panel:fixture",project+"-edge:fixture")
    stage="source archive"
    try:
        source=source_archive(root,sha)
        sys.path.insert(0,str(source/"server"));sys.path.insert(0,str(source/"deploy/isolated"))
        from app import enrollment_host as h, enrollment_dual_runtime as rt_dual, enrollment_runtime as rt
        from app import enrollment_private as native_gate
        from app.enrollment_files import secure_parents,file_bytes
        from bridge_auto_business import proposal
        import bridge_dual_closed_fixture as dual
        import bridge_business_private_relay as music
        import qbit_native_docker_fixture as qb
        # The root dual candidate forbids existing single-profile lineage.
        # All fixed objects are new, owned only by this disposable run.
        stage="fresh exclusive root paths"
        setup.require(native_gate.PRIVATE==Path("/run/nas-panel-native-admission"),"exact private admission path")
        paths=setup.FIXED_PATHS+(native_gate.PRIVATE,)
        for path in paths:secure_parents(path)
        setup.require_fresh_paths(paths)
        for path,mode,owner in ((setup.STATE,0o700,0),(setup.ACTIVE,0o755,0),(setup.PRIVATE,0o700,0),
                                (setup.CATALOG,0o755,0),(setup.INBOX,0o700,setup.PANEL_UID),(native_gate.PRIVATE,0o700,0)):
            path.mkdir(mode=mode);owned_paths.append(path)
            os.chown(path,owner,owner);os.chmod(path,mode)
        for path,mode in ((setup.ACTIVE,"0755"),(setup.PRIVATE,"0700"),(native_gate.PRIVATE,"0700")):
            setup.cmd(["/bin/mount","-t","tmpfs","-o","mode="+mode+",uid=0,gid=0,size=1048576,nosuid,nodev,noexec","tmpfs",path])
            mounts.append(path)
        art=rt_dual.DualArtifacts(setup.STATE/"runtime")
        for name,mode,uid in (("panel-data",0o700,setup.PANEL_UID),("native-data",0o700,1000),("native-music",0o755,0)):
            setup.ensure(root/name,mode,uid,uid)

        stage="pull exact original images and reviewed inputs"
        qimage=qb.image(qb.IMAGES[dual.QBIT_VERSION])
        panel_image,edge_image,certifi=setup.source_setup(root,source,project,sha,art.root/"edge/inputs")
        cfg,idp_base,_passwords,env=setup.idp_setup(root,source,dual.SUBJECTS)
        stage="three private management links and independent egress"
        name,nid,block,ips=identity_network(project,networks,qb)
        music_nets=music.create_networks(project,str(block),networks)
        qbit_nets=dual.qbit_networks(project,networks,egress=True)
        ips["webmusic"]=music_nets["app"]["native"];ips["qbittorrent"]=qbit_nets["app"]["native"]
        bundle=dual.prepare_tls(root,ips["haproxy"],ips["qbittorrent"],art.root/"edge/inputs",browser)
        qbit_password=secrets.token_urlsafe(30)
        qstate=dual.prepare_qbit_profile(bundle,ips["qbittorrent"],qbit_password)
        pins=dual.file_hashes(bundle)
        deployment=secrets.token_hex(16)
        env.update(NASP_FIXTURE_DEPLOYMENT=deployment,NASP_BRIDGE_GATEWAY_SECRET=secrets.token_hex(48))
        spec=dual.compose_spec(root,source,project,name,ips,panel_image,edge_image,certifi,cfg,env,
                               bundle,art,music_nets,qbit_nets,qstate)
        for service in spec["services"].values():
            if "environment" in service:
                service["environment"]={k:v.replace("$","$$") for k,v in service["environment"].items()}
        config=root/"compose.json";setup.write(config,setup.dump(spec))
        command=["compose","--project-name",project,"--file",str(config)]
        def compose(*args,**kwargs):
            return setup.docker(*command,*args,**kwargs)
        effective=json.loads(compose("config","--format","json"))
        validate_compose(effective,qbit_egress=True)
        setup.require(effective["services"]["panel"]["environment"]["OIDC_CLIENT_SECRET"]==env["OIDC_CLIENT_SECRET"],
                      "actual credential interpolation")
        stage="create exactly five original roles"
        compose_created=True
        compose("create","--pull","never","--no-build",timeout=180)
        roles={k:role(compose,project,k,ips[k],h) for k in ips}
        setup.require(len({v["cid"] for v in roles.values()})==5 and
                      roles["qbittorrent"]["image_id"]==qimage and
                      roles["webmusic"]["image_id"]==setup.docker("image","inspect","--format","{{.Id}}",setup.NATIVE).decode().strip() and
                      setup.docker("image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',
                           roles["panel"]["image_id"]).decode().strip()==sha,"exact published native and checkout Panel images")
        print("PASS dual setup: exactly five reviewed real Compose CIDs, one HAProxy/IdP/Panel, two original native images, no published ports.",flush=True)
        stage="actual Panel and two native role startup"
        compose("start","panel","webmusic","qbittorrent",timeout=90)
        stage="actual Panel readiness and migrated database"
        panel=roles["panel"]["cid"]
        wait(lambda:setup.docker("exec",panel,"python","-B","-c",
            "import json,urllib.request;assert json.load(urllib.request.urlopen('http://127.0.0.1:8788/api/ready',timeout=2))['ok'] is True"))
        stage="actual webMusic native version and authentication readiness"
        def music_ready():
            import httpx
            try:
                with httpx.Client(base_url="http://"+ips["webmusic"]+":7654",timeout=5,trust_env=False) as client:
                    v=client.get("/api/version");me=client.get("/api/me")
                    setup.require(v.status_code==200 and v.json().get("version")==music.NATIVE_VERSION and me.status_code==401,
                                  "actual original music version/auth")
            except httpx.HTTPError:
                raise RuntimeError("original music startup") from None
            return True
        wait(music_ready,90)
        stage="actual qBit native version"
        actual_qversion=setup.docker("exec",roles["qbittorrent"]["cid"],"/usr/bin/qbittorrent-nox","--version").decode().strip()
        rt_dual.qbit_version(actual_qversion,dual.QBIT_VERSION)
        stage="actual qBit native TLS readiness"
        dual.wait_qbit_native(bundle,ips["qbittorrent"],pins["qbit_leaf"])
        stage="actual qBit native TLS profile readback"
        setup.require(all(qb.profile_observation(qstate,ips["qbittorrent"],dual.QBIT_VERSION).values()),
                      "actual original qbit TLS profile")
        stage="actual Panel service registry scoped SSO revisions"
        payloads=dual.service_payloads(ips,qbit_nets)
        services=stage_services(panel,payloads)
        stage="actual dual root policy projection from registered login revisions"
        p=dual.policy(deployment,setup.docker("info","--format","{{.ID}}").decode().strip(),nid,str(block),
                      roles,services,{k:secrets.token_hex(16) for k in services},ips,music_nets,qbit_nets,pins)
        if auto_reconcile:
            # Reviewed before the first seed; never mutate a running policy.
            # Only music may be reenrolled. Keep qBit on its default tombstone.
            p["candidates"][0]["allow_reenroll"]=True
            h.validate(p)
        exact_policy=root/"dual-policy.json";setup.write(exact_policy,h.data(p))
        base=root/"dual-idp-base.json";setup.write(base,h.data(idp_base))
        stage="actual production dual hold seed"
        seed=closed_call(dual,source,"runtime-dual-seed",exact_policy,base)
        setup.require(seed["state"]=="dual_seeded","actual dual seed")
        compose("start","haproxy","authelia",timeout=90)
        manifest=art.get(seed["runtime_key"],p)
        engine=rt_dual.DualDockerEdge(p,art)
        wait(lambda:engine.run_health())
        wait(lambda:engine.observe_edge(manifest,"hold"))
        # The actual three-network proxy must be live before any egress
        # denial probe; the disposable peer exits before exact topology proof.
        stage="actual independent reviewed egress and isolation"
        music.verify_egress(p,panel_image,music_nets)
        actual_qbit_egress(p,music)
        stage="actual production dual enroll and held proof"
        setup.require(closed_call(dual,source,"runtime-dual-enroll",exact_policy)==
                      {"state":"dual_seed_verified","active":False,"production_enable":False},"actual dual enroll")
        old=prove_closed(source,dual,rt_dual,art,p,manifest["key"],"hold",art.plan(manifest["key"],p))
        print("PASS dual actual root hold proof: both public routes closed 503, native counters unchanged, private empty, actual cross-link isolation.",flush=True)

        if auto_reconcile:
            stage="actual dual automatic page and native business"
            import bridge_dual_auto_business as automatic
            automatic.run(source,art,p,base,manifest,old,browser,browser/"ca.pem",ips["haproxy"],
                          _passwords,qbit_password,process_as)
            return True

        stage="actual typed create for both applications"
        c,q=p["candidates"]
        r1=proposal(c,"create",0,c["allowed_groups"]);r2=proposal(q,"create",0,q["allowed_groups"])
        setup.require(closed_call(dual,source,"runtime-dual-poll")=={"processed":["candidate_not_applied"]*2,
                      "active":False,"production_enable":False},"actual both staged")
        check_receipt(r1,c,1,c["allowed_groups"],h,file_bytes)
        check_receipt(r2,q,1,q["allowed_groups"],h,file_bytes)
        plan,old=install_stage(source,dual,rt_dual,art,p,base,old,2,{"webmusic","qbittorrent"})
        unchanged_q=(q["service_id"],plan["bindings"][q["service_id"]])
        print("PASS dual actual closed create: both approved staged, new shared worker and IdP, original app/native and Panel unchanged.",flush=True)
        if positive:
            stage="actual dual positive browser business"
            import bridge_dual_positive_business as business
            key,var=art.current("edge")
            setup.require(var=="target","positive fixture exact selected target")
            business.run(source,art,p,plan,art.get(key,p),browser,browser/"ca.pem",ips["haproxy"],
                         _passwords,qbit_password,process_as)
            # Actual full public+private withdrawal is followed by production
            # closed root proof and the unchanged global closed update/retire
            # steps below, never a test hook or stale structural snapshot.
            stage="actual full withdrawal before global updates"
            old=prove_closed(source,dual,rt_dual,art,p,key,"target",plan)

        stage="actual typed music group update"
        groups=sorted([dual.ADMIN_GROUP,dual.MUSIC_GROUPS[0]])
        rid=proposal(c,"update",1,groups)
        setup.require(closed_call(dual,source,"runtime-dual-poll")=={"processed":["candidate_not_applied"],
                      "active":False,"production_enable":False},"actual music update staged")
        check_receipt(rid,c,2,groups,h,file_bytes)
        plan,old=install_stage(source,dual,rt_dual,art,p,base,old,3,{"webmusic","qbittorrent"},unchanged_q)
        unchanged_music=(c["service_id"],plan["bindings"][c["service_id"]])
        print("PASS dual actual closed update: narrowed music group, unchanged qBit binding and original native process pins, both public closed.",flush=True)

        stage="actual typed qbit retirement"
        rid=proposal(q,"retire",1,[])
        setup.require(closed_call(dual,source,"runtime-dual-poll")=={"processed":["candidate_not_applied"],
                      "active":False,"production_enable":False},"actual qbit retirement staged")
        check_receipt(rid,q,2,[],h,file_bytes)
        plan,old=install_stage(source,dual,rt_dual,art,p,base,old,4,{"webmusic"},unchanged_music)
        print("PASS dual actual closed retirement: qBit retired, music remains staged only, original native processes unchanged; both public 503 and private empty.",flush=True)
        print("Disposable dual manual POSITIVE and CLOSED acceptance complete." if positive else "Disposable dual CLOSED acceptance complete. No public or private positive authorization, business browser or MFA claim.",flush=True)
        return True
    except Exception as exc:
        print("Disposable dual closed fixture refused at "+stage+" ("+safe_setup_failure(exc)+").",file=sys.stderr,flush=True)
        return False
    finally:
        # Default CLI paths are CLOSED-only. The explicit positive/auto
        # fixture owns actual final full withdrawal; never run the
        # old single-profile issuer or mutate a worker here.
        # Cleanup exclusively the exact isolated project and newly created
        # paths. Failure retains private evidence until runner reset.
        clean=True
        if compose_created:
            try:setup.docker(*command,"down","--volumes","--remove-orphans",timeout=90)
            except Exception:clean=False
        for name in reversed(networks):
            try:setup.docker("network","rm",name)
            except Exception:clean=False
        for img in images:
            try:setup.docker("image","rm",img)
            except Exception:pass
        if clean:
            for path in reversed(mounts):
                try:setup.cmd(["/bin/umount",path])
                except Exception:clean=False
        if clean:
            for path in reversed(owned_paths):
                shutil.rmtree(path)
            shutil.rmtree(root)
            if browser_mode:shutil.rmtree(browser)
        else:
            print("Dual disposable cleanup not confirmed; own private artifacts retained until runner reset.",file=sys.stderr)
            raise SystemExit(1)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--disposable-runner",action="store_true",required=True)
    parser.add_argument("--expected-sha",required=True)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--positive",action="store_true")
    mode.add_argument("--auto-reconcile",action="store_true")
    args=parser.parse_args()
    def interrupted(signum,_frame):
        raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    try:sys.exit(0 if run(args.expected_sha,positive=args.positive,auto_reconcile=args.auto_reconcile) else 1)
    except Exception:sys.exit("Disposable dual runner prerequisites or cleanup failed.")
