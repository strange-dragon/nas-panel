"""One trusted-main disposable Compose acceptance. Not a production installer."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time

import bridge_business_setup as s


def wait(fn,seconds=45):
    end=time.monotonic()+seconds
    while True:
        try:
            return fn()
        except (OSError, ValueError, RuntimeError):
            if time.monotonic()>=end:
                raise
            time.sleep(1)


def root_guard(sha):
    checks={"CI":"true","GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","GITHUB_REF":"refs/heads/main",
            "GITHUB_REPOSITORY":"strange-dragon/nas-panel","GITHUB_EVENT_NAME":"push","GITHUB_SHA":sha}
    s.require(os.getresuid()==(0,0,0) and sys.platform=="linux" and os.uname().machine=="x86_64"
              and sys.version_info[:2]==(3,12) and all(os.getenv(k)==v for k,v in checks.items())
              and re.fullmatch(r"[a-f0-9]{40}",sha),"trusted disposable main runner required")
    uid,gid=(int(os.environ[k]) for k in ("SUDO_UID","SUDO_GID"))
    s.require(uid>0 and gid>0,"independent browser identity required")
    sock=os.lstat("/run/docker.sock")
    s.require(stat.S_ISSOCK(sock.st_mode) and sock.st_uid==0 and not(sock.st_mode&0o002),"local root Docker required")
    s.require(not os.environ.get("DOCKER_HOST"),"no remote daemon")
    for tool in ("certutil","google-chrome","chromedriver","git","openssl","docker"):
        s.require(shutil.which(tool),"missing disposable prerequisite")
    ver=s.docker("version","--format","{{.Server.Version}}").decode().strip()
    s.require(re.match(r"^[0-9]+\.",ver) and int(ver.split(".")[0])>=28,"Docker version")
    return uid,gid


def extract_release(repo,source,expected):
    # Git's default tar.umask=0002 makes directories/files group-writable;
    # root's tar extraction preserves that mode by default. The installed
    # root CLI must refuse such a release. Fix the archive, not its guard.
    git=["/usr/bin/git","-c","safe.directory="+str(repo),"-c","tar.umask=0022","-C",str(repo)]
    s.require(s.cmd(git+["rev-parse","HEAD"]).decode().strip()==expected,"checkout revision")
    with tempfile.TemporaryFile(dir=source.parent) as archive:
        subprocess.run(git+["archive",expected,"deploy","server","web"],env=s.CLEAN,
                       stdout=archive,stderr=subprocess.DEVNULL,timeout=30,check=True)
        archive.seek(0)
        # This subprocess alone uses 022: image COPY retains ordinary readable
        # modes needed by the non-root Panel. The private parent remains 0700
        # and the authority/state creation umask remains 077 in the fixture.
        subprocess.run(["/bin/tar","--no-same-owner","--no-same-permissions","-xf","-","-C",str(source)],
                       env=s.CLEAN,stdin=archive,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       timeout=30,check=True,umask=0o022)
    # Check the extracted release before any container starts. No group/other
    # writable source, foreign ownership, links, or non-root-unreadable copies.
    for path in source.rglob("*"):
        st=path.lstat()
        mode=stat.S_IMODE(st.st_mode)
        s.require(st.st_uid==os.geteuid() and
                  ((stat.S_ISDIR(st.st_mode) and mode==0o755) or
                   (stat.S_ISREG(st.st_mode) and mode in (0o644,0o755) and st.st_nlink==1)),
                  "untrusted extracted release")


def source_archive(root,expected):
    # The reviewed source is archived by exact selected SHA. No untracked data,
    # current env files or checkout credentials enter the candidate image.
    repo=Path(__file__).resolve().parents[2]
    source=root/"source";s.ensure(source)
    extract_release(repo,source,expected)
    return source


def safe_setup_failure(exc):
    # Never reflect a foreign class name or exception value in a public log.
    if isinstance(exc, subprocess.TimeoutExpired):
        return "setup_timeout"
    if isinstance(exc, OSError):
        return "setup_io"
    if isinstance(exc, (ValueError, TypeError, KeyError, AssertionError)):
        return "setup_validation"
    if isinstance(exc, RuntimeError):
        return "setup_operation_refused"
    return "setup_unclassified"


def run(sha, *, auto_reconcile=False, private_relay=False):
    uid,gid=root_guard(sha)
    os.umask(0o077)  # production authority database and tmpfs lineage are private
    root=Path("/run")/("nasp-biz-"+secrets.token_hex(16));s.ensure(root)
    browser=Path("/run")/("nasp-biz-browser-"+secrets.token_hex(16));s.ensure(browser)
    browser.chmod(0o711)  # individual browser profiles are separately 0700 / runner-owned
    project="naspbiz"+secrets.token_hex(8)
    network=project+"-private"; networks_created=[]; compose_created=False
    images=(project+"-panel:fixture",project+"-edge:fixture")
    command=None; auth=None; fixed_created=[]; fixed_mounts=[]
    stage="source"
    try:
        source=source_archive(root,sha)
        sys.path.insert(0,str(source/"server"));sys.path.insert(0,str(source/"deploy/isolated"))
        from app import enrollment_host as h
        from app.enrollment_files import Host
        from app.enrollment_preflight import docker as pinned_docker, pinned, cert_sha, upstream_leaf
        from app.enrollment_transition import Artifacts, DockerEdge, apply_closed
        from app import enrollment_runtime as rt
        from app.enrollment_active import withdraw_for_policy
        import bridge_business_browser as b
        from bridge_business_authority import ProductionFixtureAuthority
        import smoke_browser
        if private_relay:
            import bridge_business_private_relay as relay
            import bridge_business_private_gate as private_gate
            from app import enrollment_private as private_runtime
            s.require(private_runtime.PRIVATE==Path("/run/nas-panel-native-admission"),"private admission path contract")
        # Never touch a preexisting production directory, even on CI.
        from app.enrollment_files import secure_parents
        paths=s.FIXED_PATHS+((private_runtime.PRIVATE,) if private_relay else ())
        for path in paths:
            secure_parents(path)
        s.require_fresh_paths(paths)
        dirs=((s.STATE,0o700,0),(s.ACTIVE,0o755,0),(s.PRIVATE,0o700,0),
              (s.CATALOG,0o755,0),(s.INBOX,0o700,s.PANEL_UID))
        mounts=((s.ACTIVE,"0755"),(s.PRIVATE,"0700"))
        if private_relay:
            dirs+=((private_runtime.PRIVATE,0o700,0),)
            mounts+=((private_runtime.PRIVATE,"0700"),)
        for path,mode,owner in dirs:
            # mkdir is exclusive; a raced preexisting path is not ours to clean.
            path.mkdir(mode=mode);fixed_created.append(path)
            os.chown(path,owner,owner);os.chmod(path,mode)
        for path,mode in mounts:
            s.cmd(["/bin/mount","-t","tmpfs","-o","mode="+mode+",uid=0,gid=0,size=1048576,nosuid,nodev,noexec","tmpfs",path])
            fixed_mounts.append(path)
        art=Artifacts(s.STATE/"runtime")
        for d,mode,owner in (("panel-data",0o700,s.PANEL_UID),
                             ("observer",0o700,0),("native-data",0o700,1000),("native-music",0o755,0)):
            if d!="observer" or not private_relay:
                s.ensure(root/d,mode,owner,owner)
        stage="pull and native dependencies"
        panel_image,edge_image,certifi=s.source_setup(root,source,project,sha,art.root/"edge/inputs")
        # Setup all CLI user hashes and source TLS before services start.
        stage="identity bootstrap"
        subjects=b.SUBJECTS
        if auto_reconcile:
            from bridge_auto_business import SUBJECTS as auto_subjects
            subjects=auto_subjects
        cfg,idp_base,passwords,env=s.idp_setup(root,source,subjects)
        stage="private network"
        subnet=f"172.{24+secrets.randbelow(6)}.{secrets.randbelow(240)+8}.0/24"
        prefix=subnet.rsplit(".",1)[0]
        ips={role:prefix+"."+str(i) for i,role in enumerate(("haproxy","authelia","panel","witness"),10)}
        ips["webmusic"]=ips["witness"]
        s.docker("network","create","--internal","--subnet",subnet,*(("--gateway",prefix+".1") if private_relay else ()),network)
        networks_created.append(network)
        netid=s.docker("network","inspect","--format","{{.Id}}",network).decode().strip()
        s.require(s.docker("network","inspect","--format","{{.Id}}|{{.Driver}}|{{.Internal}}",network).decode().strip()==netid+"|bridge|true","internal bridge")
        relay_networks=None
        if private_relay:
            relay_networks=relay.create_networks(project,subnet,networks_created)
            ips.pop("witness")
            ips["webmusic"]=relay_networks["app"]["native"]
        stage="create compose"
        tls=(relay.certificates(root,ips["haproxy"],art.root/"edge/inputs",browser) if private_relay else
             s.certificates(root,ips["witness"],art.root/"edge/inputs",browser))
        deployment=secrets.token_hex(16)
        env.update(NASP_FIXTURE_DEPLOYMENT=deployment,NASP_BRIDGE_GATEWAY_SECRET=secrets.token_hex(48))
        spec=(relay.compose_spec(root,source,project,network,ips,panel_image,edge_image,certifi,cfg,env,tls,art,relay_networks)
              if private_relay else s.compose_spec(root,source,project,network,ips,panel_image,edge_image,certifi,cfg,env,tls,art))
        # Compose interpolation must not mutate client secret bytes.
        for service in spec["services"].values():
            if "environment" in service:
                service["environment"]={k:v.replace("$","$$") for k,v in service["environment"].items()}
        comp=root/"compose.json";s.write(comp,s.dump(spec))
        command=["compose","--project-name",project,"--file",str(comp)]
        def compose(*args,**kw):
            return s.docker(*command,*args,**kw)
        effective=json.loads(compose("config","--format","json"))
        for name,sv in effective["services"].items():
            s.require(not sv.get("ports") and not sv.get("privileged"),"no exposed roles")
            if private_relay:
                expected={"webmusic":{"app","egress"},"haproxy":{"fixture","app"},"panel":{"fixture"},"authelia":{"fixture"}}
                s.require(set(effective["services"])==set(expected) and not sv.get("network_mode") and
                          set(sv["networks"])==expected[name],"exact relay network attachments")
                if name=="webmusic":
                    s.require(sv["networks"]["egress"].get("gw_priority")==1 and
                              sv["environment"]["YPM_HOST"]==ips["webmusic"],"reviewed native egress")
            elif name=="webmusic":
                s.require(sv.get("network_mode")=="service:witness" and not sv.get("networks"),"reviewed native namespace")
            else:
                s.require(not sv.get("network_mode") and set(sv["networks"])=={"fixture"},"no extra networks")
        s.require(effective["services"]["panel"]["environment"]["OIDC_CLIENT_SECRET"]==env["OIDC_CLIENT_SECRET"],"credential interpolation")
        compose_created=True
        compose("create","--pull","never","--no-build",timeout=180)
        def role(name):
            cid=compose("ps","--all","--quiet",name).decode().strip()
            s.require(re.fullmatch(r"[a-f0-9]{12,64}",cid),"fixture CID")
            # Compose ps may abbreviate the CID; obtain exact inspect ID.
            doc=s.docker("inspect","--type","container","--format",
                 '{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}',cid).decode().strip().split("|")
            s.require(len(doc)==4 and doc[2:]==[project,name],"exact fixture role")
            h.match(doc[0],h.HASH);h.match(doc[1],"sha256:"+h.HASH)
            return dict(cid=doc[0],image_id=doc[1],compose_project=project,compose_service=name,ip=ips[name])
        roles={name:role(name) for name in ips}
        s.require(len({r["cid"] for r in roles.values()})==(4 if private_relay else 5),"unique roles")
        s.require(s.docker("image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',
                           roles["panel"]["image_id"]).decode().strip()==sha,"actual Panel checkout image")
        s.require(s.docker("image","inspect","--format","{{.Id}}",s.NATIVE).decode().strip()==roles["webmusic"]["image_id"],"pinned published native image")
        print(("PASS setup: exact candidate Panel revision, pinned released webMusic and four distinct Compose container identities; no TLS witness."
               if private_relay else "PASS setup: exact candidate Panel revision, pinned released webMusic and five distinct Compose container identities."),flush=True)
        stage="start data plane"
        compose("start","panel",*(() if private_relay else ("witness",)))
        compose("start","webmusic")
        panel=roles["panel"]["cid"];native=roles["webmusic"]["cid"]
        wait(lambda:s.docker("exec",panel,"python","-c",
             "import json,urllib.request;assert json.load(urllib.request.urlopen('http://127.0.0.1:8788/api/ready',timeout=2))['ok'] is True"))
        # Create exactly one local service in the real throwaway Panel DB. No
        # forged auth identities, session/cookie calls or broker authorization.
        upstream_url=("https://"+ips["haproxy"]+":"+str(relay.PORT) if private_relay else "https://"+ips["witness"])
        payload={"name":"Fixture music","adapter_id":"webmusic","base_url":upstream_url,
                 "public_url":b.APP,"visibility":"groups","allowed_groups":sorted({subjects[k][1] for k in ("a","b")}),
                 "credential_mode":"per-user"}
        service=json.loads(s.docker("exec","-i",panel,"python","-c",
             "import sys,json;from app.integrations import store;s=store.create_service(json.load(sys.stdin),'disposable-fixture-bootstrap');print(json.dumps(s))",
             stdin=s.dump(payload)))
        sid,rev=service["id"],service["config_revision"]
        policy={"version":1,"deployment":deployment,
            "daemon_id":s.docker("info","--format","{{.ID}}").decode().strip(),"network_id":netid,
            "panel_origin":b.PANEL,"issuer_origin":b.AUTH,"admin_groups":["nas-admins"],"tls_cert_sha256":cert_sha(tls/"edge.pem"),
            "roles":{name:roles[name] for name in ("haproxy","panel","authelia")},
            "candidates":[{"candidate_id":secrets.token_hex(16),"service_id":sid,"label":"Fixture music","adapter_id":"webmusic",
                "config_revision":rev,"base_url":payload["base_url"],"public_url":b.APP,"visibility":"groups","panel_groups":payload["allowed_groups"],
                "credential_mode":"per-user","allowed_groups":sorted(["nas-admins",*payload["allowed_groups"]]),"qbit_version":None,
                "upstream_tls_name":relay.DNS if private_relay else s.WITNESS_TLS_NAME,
                "upstream_leaf_sha256":cert_sha(tls/"relay.pem") if private_relay else wait(
                    lambda:upstream_leaf(payload["base_url"],s.WITNESS_TLS_NAME)),
                "role":roles["webmusic"] if private_relay else roles["witness"]}]}
        if private_relay:
            policy["candidates"][0]["native_transport"]=relay.transport(netid,subnet,relay_networks)
        h.validate(policy)
        stage="bootstrap native accounts"
        # Read synthetic first-run password from the exact new container only;
        # no output/logging of that password or API payload.
        import httpx
        def bootstrap_password():
            raw=s.docker("logs","--tail","200",native,limit=262144,include_stderr=True).decode()
            p=re.findall(r"密码：\s+(\S+)",raw)
            s.require(len(p)==1,"native bootstrap password")
            try:
                with httpx.Client(base_url="http://"+ips["webmusic"]+":7654",timeout=5,trust_env=False) as c:
                    s.require(c.get("/api/me").status_code==401,"fresh native login")
            except httpx.HTTPError:
                raise RuntimeError("native startup") from None
            return p[0]
        # httpx transport failures may occur before readiness, do not print raw
        password=wait(bootstrap_password,90)
        native_accounts={}
        with httpx.Client(base_url="http://"+ips["webmusic"]+":7654",timeout=30,trust_env=False) as c:
            r=c.post("/api/login",json={"name":"admin","password":password});s.require(r.status_code==200,"native bootstrap login")
            for who in ("a","b"):
                pw=secrets.token_urlsafe(24)
                r=c.post("/api/users",json={"name":b.SUBJECTS[who][0],"password":pw,"isAdmin":False})
                s.require(r.status_code==201,"native user creation")
                i=r.json()["user"]["id"];s.require(type(i) is int and i>0,"native user id")
                native_accounts[who]=(i,pw)
            s.require(native_accounts["a"][0]!=native_accounts["b"][0],"independent native accounts")
            s.require(c.post("/api/logout").status_code in (200,204),"native bootstrap logout")
        print("PASS setup: actual released webMusic created two independent ordinary fixture accounts.",flush=True)
        stage="initialize authoritative closed generation"
        host=Host(s.STATE,s.CATALOG,s.INBOX,0,s.PANEL_UID)
        host.enroll(policy)
        with host.db() as con:
            initial=art.build(h.render(con,policy),policy,idp_base)
            art.select("edge",initial["key"],"hold");art.select("idp",initial["key"],"idp")
        compose("start","haproxy","authelia")
        engine=DockerEdge(policy,art)
        wait(lambda:engine.run_health())
        pinned(policy,pinned_docker,cert_sha)
        wait(lambda:engine.observe_edge(initial,"hold"))
        if private_relay:
            reviewed=policy["candidates"][0]
            s.require(wait(lambda:upstream_leaf(reviewed["base_url"],reviewed["upstream_tls_name"]))==reviewed["upstream_leaf_sha256"],
                      "private relay actual TLS leaf")
            # Test egress with both the original app and the held-but-usable
            # private relay actually listening. The ephemeral peer exits before
            # the root authority rechecks the original exact network shape.
            stage="original native egress and isolation"
            relay.verify_egress(policy,panel_image,relay_networks)
            pinned(policy,pinned_docker,cert_sha)
            stage="fresh hold private gate closed"
            hold_readback=private_gate.Readback(engine,initial,"hold")
            s.require(hold_readback.gate() is None and not hold_readback.public_gate(),"private hold must be closed")
            private_gate.assert_denied(hold_readback)
            private_gate.verify_root_bootstrap(hold_readback,tls)
        if auto_reconcile:
            stage="actual disposable browser business"
            from bridge_auto_business import run as run_auto
            run_auto(root,source,browser,ips["haproxy"],engine,host,initial,idp_base,passwords,native_accounts,
                     process_as=(uid,gid),native_role=roles["webmusic"])
            return True
        # Submit a typed immutable candidate and run the ACTUAL root authority
        # intake, then the same native transition path used by CLI. No renderer
        # or alternate proxy validation path exists in this fixture.
        stage="host stage & transition"
        q={"version":1,"request_id":secrets.token_hex(16),"candidate_id":policy["candidates"][0]["candidate_id"],
           "verb":"create","expected_revision":0,"groups":policy["candidates"][0]["allowed_groups"]}
        s.write(s.INBOX/(q["request_id"]+".json"),s.dump(q))
        os.chown(s.INBOX/(q["request_id"]+".json"),s.PANEL_UID,s.PANEL_UID)
        s.require(host.poll()==["candidate_not_applied"],"host typed proposal")
        with host.db() as con:
            plan=h.render(con,policy)
            manifest=art.build(plan,policy,idp_base)
            reviewed=policy["candidates"][0]
            s.require(upstream_leaf(reviewed["base_url"],reviewed["upstream_tls_name"])==reviewed["upstream_leaf_sha256"],
                      "upstream actual TLS dual identity pin")
            print("PASS setup: fixed upstream IP SAN and reviewed DNS SAN/SNI authenticate the same CA-verified leaf.",flush=True)
            s.require(not (s.ACTIVE/"active.json").exists(),"unexpected prior grant")
            result=apply_closed(con,policy,art,manifest,engine,withdraw_for_policy)
            s.require(result["stage"]=="closed_installed" and result["active"] is False,"actual closed installation")
        print("PASS setup: actual host intake and native closed transition succeeded; no active grant issued.",flush=True)
        stage="enroll MFA"
        idp=roles["authelia"]["cid"];accounts={}
        for who,(name,group) in b.SUBJECTS.items():
            out=s.docker("exec",idp,"authelia","storage","user","totp","generate",name,"--config",rt.IDP_CFG)
            key=smoke_browser.totp_config(out.decode())
            i,pw=native_accounts.get(who,(None,""))
            accounts[who]=b.Account(passwords[who],key,i,pw)
        print("PASS setup: three independent Authelia TOTP seeds enrolled (interactive MFA not yet checked).",flush=True)
        stage="production runtime authority readback"
        auth=ProductionFixtureAuthority(engine,manifest,plan,s.ACTIVE,roles["webmusic"],
                                        None if private_relay else root/"observer/observations.sqlite",source)
        auth.preflight_negative()
        if private_relay:
            stage="private timed admission and actual natural expiry"
            readback=private_gate.Readback(engine,manifest,"target")
            private_gate.lifecycle(source,readback,plan,tls)
            stage="private relay source path and TLS refusal"
            relay.verify_private(auth,tls)
            # Native-only faults occur before any public admission. A normal
            # expired public release deliberately marks public runtime lineage
            # uncertain and cannot authorize a new private permit afterwards.
            stage="private wrong topology rejection"
            private_gate.verify_unreviewed_peer(source,readback,plan,panel_image,relay_networks["app"]["name"])
            stage="private original native process fault"
            private_gate.verify_native_stop(source,readback,plan,tls)
            # Real native process incarnation changed; establish a new
            # independent observation pin, not a fake matching old identity.
            auth=ProductionFixtureAuthority(engine,manifest,plan,s.ACTIVE,roles["webmusic"],None,source)
        print("PASS setup: actual runtime lineage, non-root Panel read-only lease and closed gate rechecked.",flush=True)
        stage="actual disposable browser business"
        binding=plan["bindings"][sid]["binding_sha256"]
        b.run(browser,ips["haproxy"]+":443",browser/"ca.pem",sid,rev,manifest["target_marker"],binding,accounts,
              auth.as_harness(),process_as=(uid,gid),production=True)
        if private_relay:
            # The public expiry test left the formal public journal uncertain.
            # Only close the private grant now; a new permit requires verified
            # closed maintenance rather than any automatic reactivation.
            stage="private final withdrawal"
            private_gate.withdraw(source,private_gate.Readback(engine,manifest,"target"))
            auth=None
        return True
    except Exception as exc:
        # Business classifiers are strict allowlists and never stringify a raw
        # browser/HTTP exception. Setup stages disclose a fixed phase and class
        # only. No private path, identity, secret, screenshot, or body is logged.
        cause=(b.public_failure(exc) if stage=="actual disposable browser business" else
               private_gate.public_failure(exc) if private_relay and stage in
               ("fresh hold private gate closed","private timed admission and actual natural expiry",
                "private wrong topology rejection","private original native process fault","private final withdrawal") else
               relay.public_failure(exc) if private_relay and stage in
               ("original native egress and isolation","private relay source path and TLS refusal","private relay after public withdrawal")
               else safe_setup_failure(exc))
        print("Disposable business observation failed at "+stage+" ("+cause+").",file=sys.stderr,flush=True)
        if stage=="actual disposable browser business" and not private_relay:
            try:
                from bridge_business_tls_witness import safe_summary
                # Fixed aggregate operation/status counters only. Never return
                # or display raw witness data, user IDs, markers or requests.
                print("Disposable witness counts: "+json.dumps(safe_summary(root/"observer/observations.sqlite"),
                                                               sort_keys=True),flush=True)
            except Exception:
                print("Disposable witness counts unavailable.",flush=True)
        return False
    finally:
        cleanup=True
        if auth is not None:
            try:
                if private_relay:private_gate.withdraw(source)
                else:auth.close_fixture()
            except Exception:cleanup=False
        if compose_created:
            try:s.docker(*command,"down","--volumes","--remove-orphans",timeout=90)
            except Exception:cleanup=False
        for net in reversed(networks_created):
            try:s.docker("network","rm",net)
            except Exception:cleanup=False
        for img in images:
            try:s.docker("image","rm",img)
            except Exception:pass # image may not yet have been built
        if cleanup:
            for path in reversed(fixed_mounts):
                try:s.cmd(["/bin/umount",path])
                except Exception:cleanup=False
        if cleanup:
            # Only exact paths successfully mkdir-created by this test are ours.
            for path in reversed(fixed_created):
                shutil.rmtree(path)
            shutil.rmtree(root);shutil.rmtree(browser)
        else:
            print("Fixture cleanup not confirmed; private artifacts retained until disposable runner reset.",file=sys.stderr)
            raise SystemExit(1)


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--disposable-runner",action="store_true",required=True)
    p.add_argument("--expected-sha",required=True)
    p.add_argument("--auto-reconcile",action="store_true")
    p.add_argument("--private-relay",action="store_true");a=p.parse_args()
    def interrupted(signum,_frame):
        raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    try:sys.exit(0 if run(a.expected_sha,auto_reconcile=a.auto_reconcile,private_relay=a.private_relay) else 1)
    except Exception:sys.exit("Disposable runner prerequisites or cleanup failed.")
