"""Disposable actual auto reconciler: typed create, narrower groups, retire.

No alternate issuer, policy writer, router, or mock root proof. Invokes the
same archived production CLI as the manually managed fixture. The only
non-UI input is the exact typed inbox envelope, owned by the Panel UID.
"""
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

import bridge_business_setup as setup
import bridge_business_browser as b
from bridge_business_authority import ProductionFixtureAuthority, cli_rejection, started, worker_start
import smoke_browser as chrome
from app import enrollment_host as h, enrollment_runtime as rt
from app.enrollment_files import file_bytes

SUBJECTS={"a":(b.SUBJECTS["a"][0],"nasp-fixture-family-a"),
          "b":(b.SUBJECTS["b"][0],"nasp-fixture-family-b"),
          "outside":b.SUBJECTS["outside"]}


def require(ok,label):
    if not ok:
        raise RuntimeError(label)


def invoke(source,*args):
    # Every argument is fixed action or an operator-controlled private file.
    argv=[sys.executable,"-IB",str(source/"server/enrollment_admin.py"),
          "--panel-uid",str(setup.PANEL_UID),*map(str,args)]
    r=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                     env=setup.CLEAN|{"SSL_CERT_FILE":os.environ["SSL_CERT_FILE"]},
                     timeout=240 if args[0]=="runtime-auto-reconcile" else 80)
    if r.returncode:
        print("Automatic fixture CLI "+args[0]+": "+cli_rejection(r.stderr),flush=True)
        raise RuntimeError("actual automatic CLI refused")
    require(len(r.stdout)<=8192,"automatic CLI output")
    return h.decode(r.stdout)


def proposal(c,verb,rev,groups):
    rid=secrets.token_hex(16)
    value={"version":1,"request_id":rid,"candidate_id":c["candidate_id"],
           "verb":verb,"expected_revision":rev,"groups":groups}
    target=setup.INBOX/(rid+".json")
    setup.write(target,h.data(value))
    os.chown(target,setup.PANEL_UID,setup.PANEL_UID)
    return rid


def selected_generation(engine,host,rid,revision,state,groups):
    with host.db() as con:
        p=engine.p
        plan=h.render(con,p);catalog=h.catalog(con,p)["candidates"][0]
        key,variant=engine.a.current("edge")
        require(variant=="target" and engine.a.current("idp")== (key,"idp"),"automatic runtime selector")
        m=engine.a.get(key,p)
        require(plan["generation"]==revision and catalog["revision"]==revision and catalog["groups"]==groups and
                m["desired_generation"]==plan["generation"] and m["plan_sha256"]==h.digest(plan),
                "automatic desired generation")
    root_status=h.decode(file_bytes(setup.CATALOG/"auto-apply.json",0,0o644,2048))
    require(set(root_status)=={"version","candidate_id","revision","state","epoch"} and
            root_status["version"]==1 and root_status["candidate_id"]==catalog["candidate_id"] and
            root_status["revision"]==revision and root_status["state"]==state,"automatic root projection")
    # The typed inbox receipt is NEVER promoted into proof of real application.
    receipt=h.decode(file_bytes(setup.CATALOG/("receipt-"+rid+".json"),0,0o644,2048))
    require(receipt["request_id"]==rid and receipt["candidate_id"]==catalog["candidate_id"] and
            receipt["revision"]==revision and receipt["state"]=="candidate_not_applied" and receipt["code"]=="ok",
            "automatic typed receipt")
    return plan,m,root_status["epoch"]


def process_pins(engine,manifest, *, closed):
    master,idp=engine.shape()
    worker=engine.observe_edge(manifest,"target") if closed else None
    # The active observer does its own pinned readback; caller supplies worker
    # from that observer rather than running the closed-only driver method.
    if worker is not None:
        engine.native_hash(engine.idp,rt.IDP_CFG,manifest["hashes"]["configuration.json"])
    return (started(idp),worker_start(master,worker)) if worker is not None else (started(idp),None)


def active_observer(engine,manifest,plan,epoch,root,source,native_role):
    require(type(epoch) is int and epoch>0,"automatic active epoch")
    relay=engine.p["candidates"][0].get("native_transport") is not None
    observer=ProductionFixtureAuthority(engine,manifest,plan,setup.ACTIVE,native_role,
                    None if relay else root/"observer/observations.sqlite",source,observed_active_epoch=epoch)
    if relay:
        from bridge_business_private_gate import Readback, assert_admitted
        assert_admitted(Readback(engine,manifest,"target"))
    harness=observer.as_harness()
    fence=b.Fence(harness,manifest["target_marker"],plan["bindings"][observer.sid]["binding_sha256"])
    obs=fence.check(gate=True,active=True)
    master,idp=engine.shape()
    worker,gate=observer._worker()
    require(gate,"automatic actual gate")
    return observer,harness,fence,obs,(started(idp),worker_start(master,worker))


def login(stack,browser,ca,proxy,who,account,suffix,flow):
    root=browser/("auto-"+suffix+"-"+who)
    root.mkdir(mode=0o700)
    driver=stack.enter_context(chrome.browser(root,proxy,ca,business=True,process_as=flow))
    chrome.verify_login(driver,account.password,account.totp,"member",fixture_identity=SUBJECTS[who])
    return driver


# The broader Panel visibility ceiling remains intact, but the narrowed
# approved edge group removes B's SSO ability on the Panel itself.
NARROWED_REGISTRY = """
const [origin,sid,revision,done]=arguments;
if(location.origin!==origin){done(false);return;}
(async()=>{
    const r=await fetch('/api/services/'+sid,{credentials:'same-origin',cache:'no-store',redirect:'error'});
    const s=(await r.json()).service;
    if(r.status!==200||s?.id!==sid||s.config_revision!==revision||s.browser_bridge||s.url==='/bridge-launch/'+sid)return false;
    const me=await fetch('/api/auth/me',{credentials:'same-origin',cache:'no-store'});
    const user=(await me.json()).user;
    if(!user?.id)return false;
    const headers={'X-NAS-User-ID':user.id};
    const data={service_id:sid,service_revision:revision};
    const call=(path,extra)=>fetch('/api/browser-bridge/'+path,{credentials:'same-origin',cache:'no-store',redirect:'error',headers,...extra});
    const post=body=>({method:'POST',headers:{...headers,'Content-Type':'application/json'},body:JSON.stringify(body)});
    // All three controls must reject this current real Panel identity before
    // using any native account credential. Never use real password here.
    const status=await call('status/'+sid);
    const start=await call('start',post(data));
    const bind=await call('bind',post({...data,binding_revision:null,username:'invalid-fixture',password:'invalid-fixture'}));
    return status.status===403&&start.status===403&&bind.status===403;
})().then(done,()=>done(false));
"""

NARROWED_DENIAL = """
if (location.origin===arguments[0] && location.pathname===arguments[1]) {
    return [...document.querySelectorAll('[role=alert]')].some(e=>e.getClientRects().length);
}
if (location.origin!==arguments[2] || location.pathname!=='/.nas-panel-bridge/redeem')return false;
const n=performance.getEntriesByType('navigation')[0];
return n?.responseStatus===403;
"""


def excluded(driver,harness,sid,who,account, *, narrowed=False,revision=None):
    # Prove both a denied root launch and a genuinely same-origin API denial.
    if narrowed:
        require(driver.script(NARROWED_REGISTRY,[b.PANEL,sid,revision],asynchronous=True) is True,
                "narrowed Panel SSO registry and controls denied")
    marker=secrets.token_hex(16)
    before=b.native_begin(harness,marker)
    driver.go(b.APP+"/?nas_probe="+marker)
    if narrowed:
        chrome.wait_for(driver,NARROWED_DENIAL,[b.PANEL,"/bridge-launch/"+sid,b.APP],"outside launch refusal",35)
    else:
        chrome.wait_for(driver,b.OUTSIDE,[b.PANEL,"/bridge-launch/"+sid],"outside launch refusal",20)
    b.native_end(harness,marker,before,expect_hit=False)
    driver.go(b.APP+"/api/me")
    chrome.wait_for(driver,b.ORIGIN_PATH,[b.APP,"/api/me"],"outside origin")
    b.probe(driver,harness,who,account,denied=True)


def empty_head(engine,panel):
    raw=file_bytes(setup.ACTIVE/"active.json",0,0o644,32768)
    data=h.decode(raw)
    require(data["deployment"]==engine.p["deployment"] and data["services"]=={},"automatic empty lease")
    code="import hashlib;from app.integrations.bridge_lease import _read_head;print(hashlib.sha256(_read_head()).hexdigest())"
    require(engine.run(["exec",panel,"python","-c",code])==hashlib.sha256(raw).hexdigest(),"actual Panel empty lease")
    return data["generation"]


def run(root,source,browser,proxy_ip,engine,host,initial,idp_base,passwords,native_accounts, *, process_as,native_role):
    # Pristine hold seed only. A differently configured production deployment
    # cannot reach this path: caller's trusted CI guard and fixed-dir exclusive
    # creation have already run, and production CLI independently rechecks.
    p=engine.p;c=p["candidates"][0];sid=c["service_id"];panel=p["roles"]["panel"]["cid"]
    relay=c.get("native_transport") is not None
    if relay:
        import bridge_business_private_gate as private_gate
    proxy=proxy_ip+":443";ca=browser/"ca.pem"
    base=root/"exact-idp-base.json";setup.write(base,h.data(idp_base))
    initial_master,initial_idp=engine.shape()
    seed_pins=(started(initial_idp),worker_start(initial_master,engine.observe_edge(initial,"hold")))
    enabled=False
    try:
        print("Automatic fixture stage: pristine root opt-in",flush=True)
        out=invoke(source,"runtime-auto-enable",base,"--maintenance")
        require(out=={"state":"automatic_ready","active":False},"automatic enable result")
        enabled=True
        empty_head(engine,panel)
        if relay:
            held=private_gate.Readback(engine,initial,"hold")
            require(held.gate() is None and not held.public_gate(),"automatic private hold closed")
            private_gate.assert_denied(held)
        accounts={}
        for who,(name,group) in SUBJECTS.items():
            data=setup.docker("exec",p["roles"]["authelia"]["cid"],"authelia","storage","user","totp","generate",name,
                              "--config",rt.IDP_CFG)
            seed=chrome.totp_config(data.decode());i,pw=native_accounts.get(who,(None,""))
            accounts[who]=b.Account(passwords[who],seed,i,pw)
        print("Automatic fixture stage: typed create",flush=True)
        rid=proposal(c,"create",0,c["allowed_groups"])
        require(invoke(source,"runtime-auto-reconcile")=={"state":"applied","processed":1},"automatic create")
        plan,m,epoch=selected_generation(engine,host,rid,1,"applied",c["allowed_groups"])
        owner,harness,fence,obs,pins=active_observer(engine,m,plan,epoch,root,source,native_role)
        require(pins[0]!=seed_pins[0] and pins[1]!=seed_pins[1],"automatic create real process changes")
        with ExitStack() as browsers:
            old={};mfa_periods={}
            for who in SUBJECTS:
                print("Automatic fixture stage: initial MFA "+who,flush=True)
                fence.check(gate=True,active=True,renew=True)
                old[who]=login(browsers,browser,ca,proxy,who,accounts[who],"initial",process_as)
                mfa_periods[who]=int(time.time())//30
                fence.check(gate=True,active=True,renew=True)
            for who in ("a","b"):
                print("Automatic fixture stage: initial native "+who,flush=True)
                fence.check(gate=True,active=True,renew=True)
                b.expect_registry(old[who],sid,c["config_revision"],True)
                b.bind(old[who],sid,who,accounts[who])
                fence.check(gate=True,active=True,renew=True)
                b.open_bound(old[who],harness)
                fence.check(gate=True,active=True,renew=True)
                b.probe(old[who],harness,who,accounts[who])
            fence.check(gate=True,active=True,renew=True)
            b.expect_registry(old["outside"],sid,c["config_revision"],False)
            excluded(old["outside"],harness,sid,"outside",accounts["outside"])
            fence.check(gate=True,active=True,renew=True)
            b.probe(old["a"],harness,"a",accounts["a"])
            print("PASS automatic create: true production admission, three real MFA, separate A/B native sessions; outsider denied.",flush=True)

            # Old and out-of-scope revision is consumed without replacing the
            # live generation. Verify via the same actual observer.
            owner.renew_fixture()
            prior=fence.check(gate=True,active=True)
            rid=proposal(c,"update",0,c["allowed_groups"])
            require(invoke(source,"runtime-auto-reconcile")=={"state":"idle","processed":1},"automatic stale proposal")
            receipt=h.decode(file_bytes(setup.CATALOG/("receipt-"+rid+".json"),0,0o644,2048))
            require(receipt["state"]=="rejected" and receipt["code"]=="revision_conflict","automatic stale proposal receipt")
            current=fence.check(gate=True,active=True)
            require(current.lease_generation==prior.lease_generation,"stale proposal changed lease")
            owner.renew_fixture()
            prior=fence.check(gate=True,active=True)

            print("Automatic fixture stage: typed update, remove B edge group",flush=True)
            groups=sorted([*p["admin_groups"],SUBJECTS["a"][1]])
            rid=proposal(c,"update",1,groups)
            require(invoke(source,"runtime-auto-reconcile")=={"state":"applied","processed":1},"automatic update")
            plan,m,epoch2=selected_generation(engine,host,rid,2,"applied",groups)
            next_owner,next_harness,next_fence,next_obs,next_pins=active_observer(engine,m,plan,epoch2,root,source,native_role)
            require(epoch2>prior.lease_generation and next_pins[0]!=pins[0] and next_pins[1]!=pins[1],
                    "automatic update new epoch and processes")
            for who in ("a","b"):
                # Existing browser capabilities cannot enter after transition.
                b.probe(old[who],next_harness,who,accounts[who],denied=True)
            # Authelia was genuinely restarted. Re-authenticate BOTH in fresh
            # profiles, so B's refusal proves the new group policy and cannot
            # merely be attributed to losing the old in-memory IdP session.
            fresh={}
            for who in ("a","b"):
                print("Automatic fixture stage: post-update fresh MFA "+who,flush=True)
                next_fence.check(gate=True,active=True,renew=True)
                # Never submit another potentially replayed TOTP period; a
                # quick transition may finish within the last MFA time step.
                delay=(mfa_periods[who]+1)*30-time.time()+0.5
                if delay>0:
                    require(delay<=30.5,"automatic MFA clock continuity")
                    next_owner.renew_fixture()
                    time.sleep(delay)
                    next_fence.check(gate=True,active=True,renew=True)
                fresh[who]=login(browsers,browser,ca,proxy,who,accounts[who],"updated",process_as)
                next_fence.check(gate=True,active=True,renew=True)
            fresh["a"].go(b.PANEL+"/bridge-launch/"+sid)
            chrome.wait_for(fresh["a"],b.ORIGIN_PATH,[b.APP,"/"],"bound account auto-entry",35)
            b.check_root(fresh["a"],next_harness)
            next_fence.check(gate=True,active=True,renew=True)
            b.probe(fresh["a"],next_harness,"a",accounts["a"])
            next_fence.check(gate=True,active=True,renew=True)
            excluded(fresh["b"],next_harness,sid,"b",accounts["b"],narrowed=True,revision=c["config_revision"])
            next_owner.renew_fixture();prior=next_fence.check(gate=True,active=True)
            print("PASS automatic update: new actual worker and IdP, new epoch; fresh MFA A allowed, B retains Panel visibility but no SSO registry or controls, no native hit.",flush=True)

            print("Automatic fixture stage: typed retire",flush=True)
            rid=proposal(c,"retire",2,[])
            require(invoke(source,"runtime-auto-reconcile")=={"state":"retired_closed","processed":1},"automatic retire")
            plan,m,epoch3=selected_generation(engine,host,rid,3,"retired_closed",[])
            require(not plan["bindings"] and epoch3 is None,"automatic retirement grants")
            retired_pins=process_pins(engine,m,closed=True)
            require(retired_pins[0]!=next_pins[0] and retired_pins[1]!=next_pins[1] and
                    empty_head(engine,panel)>prior.lease_generation,"automatic retired closed proof")
            retired_harness=next_harness
            if relay:
                # The old worker's counter observer must refuse the new
                # worker; never reread stale counters across real reload.
                retired_readback=private_gate.Readback(engine,m,"target")
                private_gate.assert_admitted(retired_readback)
                private_gate.renew(source,retired_readback)
                require(not retired_readback.public_gate(),"automatic retired private-only admission")
                retired_harness=replace(next_harness,native_counter=lambda:retired_readback.counter("be_nasp_"+sid))
                print("PASS automatic retire: actual new worker independently admits and renews the reviewed private data transport, with empty public lease.",flush=True)
            b.probe(fresh["a"],retired_harness,"a",accounts["a"],closed=True)
            b.probe(fresh["b"],retired_harness,"b",accounts["b"],closed=True)
            print(("PASS automatic retire: new closed runtime, root retired status, independent empty head; both browsers 503 and no native backend counter advance."
                   if relay else "PASS automatic retire: new closed runtime, root retired status, independent empty head; both browsers 503 with no native arrival."),flush=True)
    finally:
        # Explicit stop is a separate production operation; it disarms the
        # opt-in so a queued request cannot re-arm the fixture. The outer
        # runner removes only the exact disposable project and its own paths.
        if enabled:
            try:
                outcome=invoke(source,"runtime-withdraw")
                require(outcome=={"state":"withdrawn","physical_gate":"closed"},"automatic final withdrawal")
                empty_head(engine,panel)
            finally:
                if relay:
                    # The two authorities have distinct lifetimes. Explicitly
                    # end the synthetic private grant too, even on exception.
                    private_gate.withdraw(source)
    print("Disposable real automatic reconciliation acceptance complete; not a real NAS deployment.",flush=True)
