"""Actual setup-plan / create-only Compose fixture, trusted-main runner ONLY.

Uses installed production CLIs, original published webMusic and nonroot
candidate Panel. Deliberately never starts the dedicated edge or IdP; verifies
real Created identities and a real closed seed, not a positive SSO admission.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys

import bridge_business_setup as s
import bridge_business_private_relay as relay
import run_bridge_business as owner

ROLES={"panel","webmusic","haproxy","authelia"}
READY={"panel","webmusic"}
MISSING=ROLES-READY
PRIVATE_CONNECTOR=Path("/run/nas-panel-native-admission")
FIXED=s.FIXED_PATHS+(PRIVATE_CONNECTOR,)
SUBJECTS={"a":("nasp-setup-alice","nasp-setup-family"),
          "b":("nasp-setup-bob","nasp-setup-family")}
ROLE_STATE=('{{.Id}}|{{.Image}}|{{.State.Status}}|{{.State.Running}}|'
            '{{.State.Pid}}|{{.State.StartedAt}}|{{.RestartCount}}')
PLAN_FAILURE=r"Setup refused \(([A-Za-z_]{1,90})\)\. No persistent Docker configuration was changed\."
CREATE_FAILURE=r"Create-only operation refused \(([A-Za-z_]{1,90})\)\. If a creation intent exists, retain stopped candidates and reconcile; no automatic retry\."
START_FAILURE=r"Closed start refused \(([A-Za-z_]{1,90})\)\. Keep the recorded state; no automatic retry or rollback\."
SEED_FAILURE=r"Enrollment operation refused \(([A-Za-z_]+(?:/[A-Za-z_]+){0,2})\)\. Check operator policy, directory ownership, capacity and container pins\."


class SafeCLIError(RuntimeError):
    """Only fixed action and fixed safe reason may be printed."""
    def __init__(self,action,reason):
        super().__init__("fixture CLI rejected")
        self.action=action;self.reason=reason


def cli(source,script,action,*args,rejected=None):
    # Production root CLI and literal paths from this disposable fixture.
    prefixes={"enrollment_setup.py":PLAN_FAILURE,
              "enrollment_setup_create.py":CREATE_FAILURE,"enrollment_setup_start.py":START_FAILURE,
              "enrollment_admin.py":SEED_FAILURE}
    s.require(script in prefixes,"fixture CLI script")
    cmd=[sys.executable,"-IB",str(source/"server"/script)]
    if script=="enrollment_admin.py":cmd+=["--panel-uid",str(s.PANEL_UID)]
    env=s.CLEAN
    if script=="enrollment_setup_start.py":
        # Process-local, disposable CA only for the actual public TLS proof.
        env=env|{"SSL_CERT_FILE":os.environ["SSL_CERT_FILE"]}
    result=subprocess.run([*cmd,action,*map(str,args)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=420)
    s.require(len(result.stdout)<=8192 and len(result.stderr)<=8192,"fixture CLI bounded result")
    if result.returncode:
        match=re.fullmatch(prefixes[script],result.stderr.decode("ascii","ignore").strip())
        code=match.group(1) if match else "unclassified"
        if rejected is not None:
            if result.stdout or code not in rejected:raise SafeCLIError(action,code)
            return code
        raise SafeCLIError(action,code)
    s.require(rejected is None,"fixture CLI unexpectedly succeeded")
    doc=json.loads(result.stdout)
    s.require(isinstance(doc,dict),"fixture CLI result")
    return doc


def compose_command(project,comp):
    return ["compose","--ansi","never","--project-name",project,
            "--project-directory",str(comp.parent),"--env-file","/dev/null","--file",str(comp)]


def immutable_image(ref):
    image=s.docker("image","inspect","--format","{{.Id}}",ref).decode().strip()
    s.require(re.fullmatch(r"sha256:[a-f0-9]{64}",image),"fixture immutable image")
    return image


def canonical_spec(spec):
    """Only narrow adaptations of the already-verified relay fixture.

    Native image and Panel behavior unchanged. Missing edge/IdP image refs
    become immutable local content IDs; ensure all literal values pre-approved
    and explicitly never restart until a later root-maintained closed phase.
    """
    s.require(set(spec["services"])==ROLES,"fixture canonical roles")
    for role in MISSING:
        v=spec["services"][role]
        v["image"]=immutable_image(v["image"])
        v["restart"]="no"
    # Source setup uses a fixed root literal OIDC env. No interpolation,
    # env-file or secrets echoed by this new fixture.
    for role,v in spec["services"].items():
        s.require(all(isinstance(x,str) and "$" not in x and "\n" not in x and "\r" not in x
                      for x in v.get("environment",{}).values()),"fixture literal environment values")
        s.require(v["pull_policy"]=="never" and "env_file" not in v and "build" not in v and not v.get("depends_on"),
                  "fixture no deferred dependencies")
    return spec


def request(spec,comp,project,subnet,ips,networks,network,tls,art,cfg,idp_base,deployment,origins):
    # Derive exact expected addresses from the fixture's own reviewed private
    # Compose model. Plan itself must independently discover actual IDs.
    PANEL,AUTH,APP=origins
    net_values={"identity":{"name":network,"subnet":subnet,
                            "gateway":str(ipaddress.IPv4Network(subnet).network_address+1)}}
    for name,n in networks.items():
        net_values[name]={"name":n["name"],"subnet":str(ipaddress.IPv4Interface(n["gateway"]+"/24").network),
                          "gateway":n["gateway"]}
    roles={}
    for role in sorted(ROLES):
        svc=spec["services"][role]
        addresses={("identity" if k=="fixture" else k):v["ipv4_address"] for k,v in svc["networks"].items()}
        roles[role]={"compose_project":project,"compose_service":role,
                     "compose_files":[str(comp)],"working_dir":str(comp.parent),"image_ref":svc["image"],
                     "addresses":addresses}
    s.require(roles["panel"]["addresses"]=={"identity":ips["panel"]} and
              roles["webmusic"]["addresses"]["app"]==ips["webmusic"],"fixture request role match")
    files={name:str(art.root/"edge"/"inputs"/name) for name in ("auth-request.lua","http.lua","lpeg.so","upstream-ca.pem")}
    files.update(idp_base=str(idp_base),public_cert=str(tls/"edge.pem"),upstream_cert=str(tls/"relay.pem"))
    return {"version":1,"profile":"edge_private_tls_to_http","deployment":deployment,"panel_uid":s.PANEL_UID,
            "panel_origin":PANEL,"issuer_origin":AUTH,"admin_groups":["nas-admins"],"roles":roles,"networks":net_values,
            "candidate":{"candidate_id":secrets.token_hex(16),"public_url":APP,
                         "allowed_groups":sorted(["nas-admins",SUBJECTS["a"][1]]),
                         "upstream_tls_name":relay.DNS,"native_port":7654,"native_version":relay.NATIVE_VERSION},
            "files":files,"idp_data_dir":str(cfg)}


def state_of(cid):
    value=s.docker("inspect","--type","container","--format",ROLE_STATE,cid).decode().strip().split("|")
    s.require(len(value)==7 and value[0]==cid and re.fullmatch(r"sha256:[a-f0-9]{64}",value[1]),"fixture actual role state")
    live=value[2:4]==["running","true"] and int(value[4])>1
    fresh=value[2:5]==["created","false","0"]
    s.require(live or fresh,"fixture running or freshly created")
    return value


def snapshot(project):
    out={}
    for role in sorted(ROLES):
        ids=s.docker("ps","--all","--no-trunc","--quiet","--filter","label=com.docker.compose.project="+project,
                     "--filter","label=com.docker.compose.service="+role).decode().strip().splitlines()
        s.require(len(ids)<=1 and all(re.fullmatch(r"[a-f0-9]{64}",x) for x in ids),"fixture unique role")
        out[role]=state_of(ids[0]) if ids else None
    return out


def no_creation(project,before):
    s.require(snapshot(project)==before,"fixture readonly/rejected operation changed known roles")
    s.require(not os.path.lexists(s.STATE/"setup-create-v1.json"),"fixture rejected request left mutation intent")
    s.require(not os.path.lexists(s.STATE/"authority.sqlite") and not os.path.lexists(s.ACTIVE/"active.json") and
              not os.path.lexists(PRIVATE_CONNECTOR/"current.json"),"fixture unexpected authority")


def private_read(path):
    st=path.lstat()
    s.require(stat.S_ISREG(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600 and st.st_nlink==1 and
              0<st.st_size<=1048576,"fixture root private output")
    return json.loads(path.read_bytes())


def replace_review(path,content):
    # Only the owned disposable fixture Compose file is modified for drift.
    fd=os.open(path,os.O_WRONLY|os.O_TRUNC|os.O_NOFOLLOW|os.O_CLOEXEC)
    with os.fdopen(fd,"wb") as f:
        f.write(content);f.flush();os.fsync(f.fileno())


def run(sha,*,start_closed=False):
    owner.root_guard(sha)
    os.umask(0o077)
    # The production review writer intentionally excludes /run; a private
    # directory under root's home is used only by this disposable fixture.
    root=Path("/root")/("nasp-setup-create-"+secrets.token_hex(16));s.ensure(root)
    stage="source";project="naspsetup"+secrets.token_hex(8);network=project+"-identity"
    fixed=[];mounts=[];networks_created=[];images=[project+"-panel:fixture",project+"-edge:fixture"]
    command=None;compose_created=False;orphan=None;cleanup=True
    try:
        source=owner.source_archive(root,sha)
        sys.path.insert(0,str(source/"server"))
        sys.path.insert(0,str(source/"deploy/isolated"))
        from app import enrollment_host as h
        from app.enrollment_files import secure_parents
        from app.enrollment_transition import Artifacts
        from app import enrollment_setup as setup
        from app import enrollment_setup_apply as apply
        for path in FIXED:secure_parents(path)
        s.require_fresh_paths(FIXED)
        for path,mode,uid in ((s.STATE,0o700,0),(s.ACTIVE,0o755,0),(s.PRIVATE,0o700,0),
                             (s.CATALOG,0o755,0),(s.INBOX,0o700,s.PANEL_UID),(PRIVATE_CONNECTOR,0o700,0)):
            path.mkdir(mode=mode);fixed.append(path);os.chown(path,uid,uid);os.chmod(path,mode)
        for path,mode in ((s.ACTIVE,"0755"),(s.PRIVATE,"0700"),(PRIVATE_CONNECTOR,"0700")):
            s.cmd(["/bin/mount","-t","tmpfs","-o","mode="+mode+",uid=0,gid=0,size=1048576,nosuid,nodev,noexec","tmpfs",path])
            mounts.append(path)
        art=Artifacts(s.STATE/"runtime")
        cert_dir=root/"cert-proof";s.ensure(cert_dir)
        for d,mode,uid in (("panel-data",0o700,s.PANEL_UID),("native-data",0o700,1000),("native-music",0o755,0)):
            s.ensure(root/d,mode,uid,uid)
        stage="actual source dependencies"
        panel,edge,certifi=s.source_setup(root,source,project,sha,art.root/"edge"/"inputs")
        stage="actual private networks"
        subnet=f"172.{24+secrets.randbelow(6)}.{secrets.randbelow(240)+8}.0/24"
        prefix=subnet.rsplit(".",1)[0]
        ips={name:prefix+"."+str(i) for i,name in enumerate(("haproxy","authelia","panel"),10)}
        s.docker("network","create","--internal","--subnet",subnet,"--gateway",prefix+".1",network)
        networks_created.append(network)
        networks=relay.create_networks(project,subnet,networks_created)
        ips["webmusic"]=networks["app"]["native"]
        stage="actual dedicated literal configuration"
        cfg,base,passwords,env=s.idp_setup(root,source,SUBJECTS)
        tls=relay.certificates(root,ips["haproxy"],art.root/"edge"/"inputs",cert_dir)
        deployment=secrets.token_hex(16)
        env.update(NASP_FIXTURE_DEPLOYMENT=deployment,NASP_BRIDGE_GATEWAY_SECRET=secrets.token_hex(48))
        spec=canonical_spec(relay.compose_spec(root,source,project,network,ips,panel,edge,certifi,cfg,env,tls,art,networks))
        # Independently require the model's only public edge ports to be
        # absent: this disposable fixture must never expose any actual app.
        s.require(all(not v.get("ports") for v in spec["services"].values()),"fixture no public ports")
        comp=root/"compose.json";s.write(comp,s.dump(spec))
        orig=comp.read_bytes()
        idp=root/"idp-base.json";s.write(idp,s.dump(base))
        command=compose_command(project,comp)
        compose_created=True
        stage="real preexisting Panel and native app"
        s.docker(*command,"create","--pull","never","--no-build","--no-recreate","panel","webmusic",timeout=180)
        s.docker(*command,"start","panel","webmusic",timeout=90)
        before=snapshot(project)
        s.require(all(before[r] is not None and before[r][2:4]==["running","true"] for r in READY) and
                  all(before[r] is None for r in MISSING),"fixture preexisting role split")
        s.require(s.docker("image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',
                           before["panel"][1]).decode().strip()==sha and before["webmusic"][1]==immutable_image(s.NATIVE),
                  "fixture current source and original native release")
        owner.wait(lambda:s.docker("exec",before["panel"][0],"python","-c",
             "import json,urllib.request;assert json.load(urllib.request.urlopen('http://127.0.0.1:8788/api/ready',timeout=2))['ok'] is True"),90)
        def native_ok():
            r=relay.request(ips["webmusic"],7654,path="/api/version",kind="version",mode="http")
            x=relay.request(ips["webmusic"],7654,path="/api/me",kind="anonymous",mode="http")
            s.require(r=="native-version" and x=="native-anonymous","fixture real native readiness")
        owner.wait(native_ok,90)
        origins=tuple("https://"+v for v in s.HOSTS)
        PANEL,AUTH,APP=origins
        payload={"name":"Fixture music","adapter_id":"webmusic","base_url":"https://"+ips["haproxy"]+":"+str(relay.PORT),
                 "public_url":APP,"visibility":"groups","allowed_groups":[SUBJECTS["a"][1]],"credential_mode":"per-user"}
        # Disposable synthetic registry fixture only, not an installer or a
        # credential copy. Use the actual nonroot app store/row.
        row=json.loads(s.docker("exec","-i","--user",str(s.PANEL_UID),before["panel"][0],"python","-c",
             "import sys,json;from app.integrations import store;r=store.create_service(json.load(sys.stdin),'disposable-fixture-bootstrap');print(json.dumps([r['id'],r['config_revision']]))",
             stdin=s.dump(payload)))
        s.require(isinstance(row,list) and len(row)==2 and re.fullmatch(r"[a-f0-9]{32}",row[0]) and type(row[1]) is int,
                  "fixture exact synthetic service")
        s.require(snapshot(project)==before,"fixture data plane identity changed")
        stage="actual production setup-plan"
        req=root/"request.json";s.write(req,s.dump(request(spec,comp,project,subnet,ips,networks,network,tls,art,cfg,idp,deployment,origins)))
        plan=root/"plan.json"
        planned=cli(source,"enrollment_setup.py","setup-plan",req,"--output",plan)
        plan_doc=private_read(plan)
        s.require(planned["state"]=="NOT_APPLIED" and planned["runtime_proved"] is False and
                  planned["authorization_issued"] is False and planned["plan_sha256"]==h.digest(plan_doc) and
                  planned["panel_service"]=="exact_instance_matched","fixture setup-plan result")
        observed=plan_doc["facts"]["service"]
        s.require((observed["service_id"],observed["config_revision"])==tuple(row),"fixture catalog exact real row")
        no_creation(project,before)
        stage="actual production create-plan"
        reviewed=root/"create-plan.json"
        result=cli(source,"enrollment_setup_create.py","create-plan",plan,"--setup-plan-sha256",planned["plan_sha256"],"--output",reviewed)
        doc=private_read(reviewed);digest=result["create_plan_sha256"]
        s.require(result["state"]=="NOT_APPLIED" and digest==h.digest(doc) and result["authorization_issued"] is False and
                  result["missing_roles"]==sorted(MISSING) and result["create_targets"]=={project:sorted(MISSING)},
                  "fixture only two reviewed missing roles")
        no_creation(project,before)
        # All mutating trials use output paths not yet present. Rejected
        # attempts must neither leave a journal nor create either gateway.
        policy=root/"policy.json";report=root/"created-review.json"
        args=[reviewed,"--approve-sha256",digest,"--confirm-create-stopped","--output",policy,"--review-output",report]
        stage="actual unknown project role refusal"
        orphan=s.docker("create","--name",project+"-unknown","--label","com.docker.compose.project="+project,
                        "--label","com.docker.compose.service=unknown","--network","none","--pull","never",
                        "--entrypoint","/bin/true",panel).decode().strip()
        s.require(re.fullmatch(r"[a-f0-9]{64}",orphan),"fixture unknown role id")
        orphan_state=state_of(orphan)
        cli(source,"enrollment_setup_create.py","create-only",*args,rejected={"create_existing_unknown_service"})
        s.require(state_of(orphan)==orphan_state,"fixture helper changed unknown role")
        no_creation(project,before);s.require(not policy.exists() and not report.exists(),"fixture no rejected artifact")
        s.docker("rm",orphan);orphan=None
        stage="actual Compose byte drift refusal"
        try:
            replace_review(comp,orig+b"\n")
            cli(source,"enrollment_setup_create.py","create-only",*args,rejected={"setup_plan_identity_changed","create_review_or_observation_changed"})
            no_creation(project,before);s.require(not policy.exists() and not report.exists(),"fixture no rejected artifact")
        finally:replace_review(comp,orig)
        stage="actual production create-only"
        outcome=cli(source,"enrollment_setup_create.py","create-only",*args)
        p=private_read(policy);review=private_read(report)
        s.require(outcome["state"]=="NOT_APPLIED" and outcome["containers_created_only"] is True and
                  outcome["runtime_proved"] is False and outcome["authorization_issued"] is False and
                  outcome["policy_sha256"]==h.digest(p)==review["policy_sha256"] and
                  review["state"]=="prepared_created_not_applied","fixture real create-only result")
        h.validate(p)
        after=snapshot(project)
        s.require(all(after[r]==before[r] for r in READY),"fixture existing Panel/app incarnation changed")
        s.require(all(after[r] is not None and after[r][2:5]==["created","false","0"] and
                      p["roles"][r]["cid"]==after[r][0] and p["roles"][r]["image_id"]==after[r][1] for r in MISSING),
                  "fixture actual reviewed Created roles")
        s.require(p["roles"]["panel"]["cid"]==before["panel"][0] and
                  p["candidates"][0]["role"]["cid"]==before["webmusic"][0] and
                  (p["candidates"][0]["service_id"],p["candidates"][0]["config_revision"])==tuple(row),
                  "fixture output exact real data roles")
        # Review must distinguish requested IPs from observed IPs, not fake
        # runtime evidence on real Created containers.
        for role in MISSING:
            obs=review["observations"]["roles"][role]
            expected=doc["setup"]["request"]["roles"][role]["addresses"]
            s.require(obs["status"]=="created" and obs["cid"]==after[role][0] and
                      set(obs["observed"])==set(expected) and all(ip in (None,expected[k]) for k,ip in obs["observed"].items()),
                      "fixture actual Created and requested endpoint review")
        record=private_read(s.STATE/apply.JOURNAL)
        s.require(record["stage"]=="prepared_not_applied" and record["policy_sha256"]==h.digest(p),"fixture durable completed intent")
        s.require(not (s.STATE/"authority.sqlite").exists() and not (art.root/"edge/current").exists() and
                  not (s.ACTIVE/"active.json").exists() and not (PRIVATE_CONNECTOR/"current.json").exists(),
                  "fixture no install or authorization")
        native_ok()
        # The same approved mutator cannot replay after terminal creation.
        cli(source,"enrollment_setup_create.py","create-only",*args,
            rejected={"create_output_not_fresh","create_prior_attempt_requires_root_reconciliation"})
        s.require(snapshot(project)==after,"fixture replay changed role")
        # Different empty output paths must still fail on the durable job,
        # not merely because the original artifact files already exist.
        again=[reviewed,"--approve-sha256",digest,"--confirm-create-stopped","--output",root/"retry-policy.json",
               "--review-output",root/"retry-review.json"]
        cli(source,"enrollment_setup_create.py","create-only",*again,rejected={"create_prior_attempt_requires_root_reconciliation"})
        s.require(snapshot(project)==after,"fixture durable replay changed role")
        print("PASS actual setup/create-only: rejected unknown project member and reviewed-file drift; only the two exact dedicated roles were created, PID 0; original Panel and webMusic CID/process unchanged; reviewed policy NOT_APPLIED.",flush=True)
        stage="actual seed only"
        seeded=cli(source,"enrollment_admin.py","runtime-seed",policy,idp)
        key=seeded["runtime_key"]
        s.require(seeded["seeded"] is True and seeded["active"] is False and art.current("edge")== (key,"hold") and
                  art.current("idp")== (key,"idp"),"fixture actual initial closed seed")
        manifest=art.get(key,p)
        s.require(manifest["desired_generation"]==0 and art.read(art.path("edge",key,"hold")/"closed.map")==b"release closed\n" and
                  art.read(art.path("edge",key,"target")/"closed.map")==b"release closed\n","fixture immutable closed generation")
        s.require(snapshot(project)==after and not (s.STATE/"authority.sqlite").exists() and
                  not (s.ACTIVE/"active.json").exists() and not (PRIVATE_CONNECTOR/"current.json").exists(),
                  "fixture seed did not start or authorize")
        print("PASS actual root runtime-seed: exact created-review policy generated immutable closed files; dedicated edge and IdP remain stopped, no authority or positive head.",flush=True)
        if start_closed:
            stage="actual separate first startup review"
            sp=root/"start-review.json"
            target=cli(source,"enrollment_setup_start.py","start-plan",reviewed,policy,"--output",sp)
            sd=target["start_sha256"]
            s.require(sd==h.digest(private_read(sp)) and target["state"]=="NOT_APPLIED" and
                      target["edge_published_ports"]==[] and target["order"]==["authelia","haproxy"] and
                      snapshot(project)==after,"fixture read-only start plan")
            startargs=[sp,"--approve-sha256",sd,"--confirm-start-new-pair"]
            cli(source,"enrollment_setup_start.py","start-closed",sp,"--approve-sha256","0"*64,"--confirm-start-new-pair",
                rejected={"start_approval_digest"})
            s.require(snapshot(project)==after and not (s.STATE/"setup-start-v1.json").exists(),"fixture wrong digest no startup")
            stage="actual production start closed"
            truth=cli(source,"enrollment_setup_start.py","start-closed",*startargs)
            end_state=snapshot(project)
            s.require(truth["state"]=="RUNNING_CLOSED" and truth["enrolled"] is False and truth["authorization_issued"] is False and
                      truth["closed_proof"]["public"]=="closed" and truth["closed_proof"]["private"]=="empty" and
                      all(end_state[k]==before[k] for k in READY) and
                      all(end_state[k][:2]==after[k][:2] and end_state[k][2:4]==["running","true"] for k in MISSING),
                      "fixture only exact created roles started")
            native_ok()
            s.require(not (s.STATE/"authority.sqlite").exists() and not (s.ACTIVE/"active.json").exists() and
                      not (PRIVATE_CONNECTOR/"current.json").exists() and
                      private_read(s.STATE/"setup-start-v1.json")["stage"]=="running_closed_not_enrolled",
                      "fixture no active authority")
            cli(source,"enrollment_setup_start.py","start-closed",*startargs,rejected={"start_prior_attempt_requires_reconciliation"})
            s.require(snapshot(project)==end_state,"fixture replay after terminal start")
            print("PASS actual explicit first startup: only newly created IdP and edge running; both original service processes unchanged; live hold TLS 503, actual empty private table, no enrollment or admission.",flush=True)
        return True
    except Exception as exc:
        code=exc.reason if isinstance(exc,SafeCLIError) else owner.safe_setup_failure(exc)
        print("Disposable setup/create observation failed at "+stage+" ("+code+").",file=sys.stderr,flush=True)
        return False
    finally:
        # Never hide an ambiguous create by tidying up until it looks green.
        # This runner is disposable and the private paths belong exclusively
        # to it; retain the unknown job until whole runner reset.
        job=s.STATE/"setup-create-v1.json"
        if s.STATE in fixed and os.path.lexists(job):
            try:cleanup=private_read(job).get("stage")=="prepared_not_applied"
            except Exception:cleanup=False
        start_job=s.STATE/"setup-start-v1.json"
        if cleanup and s.STATE in fixed and os.path.lexists(start_job):
            try:cleanup=private_read(start_job).get("stage")=="running_closed_not_enrolled"
            except Exception:cleanup=False
        if cleanup and orphan is not None:
            try:s.docker("rm",orphan)
            except Exception:cleanup=False
        if cleanup and compose_created:
            try:s.docker(*command,"down","--volumes","--remove-orphans",timeout=90)
            except Exception:cleanup=False
        if cleanup:
            for n in reversed(networks_created):
                try:s.docker("network","rm",n)
                except Exception:cleanup=False
            for n in images:
                try:s.docker("image","rm",n)
                except Exception:pass
        if cleanup:
            for path in reversed(mounts):
                try:s.cmd(["/bin/umount",path])
                except Exception:cleanup=False
        if cleanup:
            for path in reversed(fixed):shutil.rmtree(path)
            shutil.rmtree(root)
        else:
            print("Setup fixture retained private state after unconfirmed mutation or cleanup; disposable runner reset required.",file=sys.stderr)
            raise SystemExit(1)


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--disposable-runner",action="store_true",required=True)
    p.add_argument("--expected-sha",required=True);p.add_argument("--start-closed",action="store_true");args=p.parse_args()
    def interrupted(signum,_frame):raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    try:sys.exit(0 if run(args.expected_sha,start_closed=args.start_closed) else 1)
    except Exception:sys.exit("Disposable setup runner prerequisites or cleanup failed.")
