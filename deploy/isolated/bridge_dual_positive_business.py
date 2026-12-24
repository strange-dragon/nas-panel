"""Actual original two-app positive business acceptance, disposable CI ONLY.

The actual root dual issuer is sole writer of grants, public map and private
admission. Test-side observations read only exact live runtime/counters;
browser contexts have independent real IdP and original native accounts.
"""
from __future__ import annotations

from contextlib import ExitStack
import csv
from dataclasses import dataclass,field
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

import httpx
import bridge_business_browser as b
import bridge_business_setup as setup
import bridge_dual_closed_fixture as dual
import bridge_business_private_relay as music
import smoke_browser as chrome

QB="https://qb.r09.test"
QB_VERSION_PATH="/api/v2/app/version"


class Failure(RuntimeError):
    """Fixed redacted operation labels only."""


def require(ok,label):
    if not ok:raise Failure(label)


def safe_cli(raw):
    from app.enrollment_dual_release import _REASONS
    m=re.fullmatch(rb"Dual enrollment refused \(([A-Za-z_]+(?:/[A-Za-z_]+){0,2})\)\. Check root policy and actual role/readback\.\n?",raw)
    if not m:return "unclassified"
    code=m[1].decode("ascii");parts=code.split("/")
    classes={"ValueError","RuntimeError","OSError","TimeoutError","TimeoutExpired","KeyError","TypeError","AssertionError"}
    phases={"dual_closed_proof","dual_open_gate","dual_anonymous","dual_reserve","dual_publish","dual_lineage",
            "dual_snapshot","dual_native_proof","dual_private_enable","dual_private_lineage","dual_private_proof","dual_private_publish"}
    if code in classes:return code
    if len(parts)==3 and parts[0] in phases and parts[1] in _REASONS|classes and parts[2] in {
        "closed","gate_uncertain","closure_uncertain","unknown"}:return code
    return "unclassified"


def invoke(source,action,*args):
    from app import enrollment_host as h
    # Fixed exact root CLI entry point, no direct positive socket command,
    # no caller-generated proof and no user-supplied external argv.
    source=Path(source)
    require(os.getresuid()==(0,0,0) and source==source.resolve() and source.name=="source" and
            source.parent.parent==Path("/run") and re.fullmatch("nasp-biz-[a-f0-9]+",source.parent.name) and
            source.parent.stat().st_uid==0 and not(source.parent.stat().st_mode&0o077) and
            all(os.getenv(k)==v for k,v in {"CI":"true","GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted",
              "GITHUB_REF":"refs/heads/main","GITHUB_REPOSITORY":"strange-dragon/nas-panel",
              "GITHUB_EVENT_NAME":"push"}.items()),"dual root fixture")
    if action=="runtime-dual-activate":
        require(len(args)==4 and args[-1]=="--enable","dual production CLI action")
    else:
        require(action in ("runtime-dual-renew","runtime-dual-withdraw","runtime-dual-private-renew",
                           "runtime-dual-private-withdraw") and not args,"dual production CLI action")
    print("Disposable dual admission CLI "+action+": starting",flush=True)
    result=subprocess.run([sys.executable,"-IB",str(source/"server/enrollment_dual_admin.py"),
            "--panel-uid",str(setup.PANEL_UID),action,*map(str,args)],stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=setup.CLEAN|{"SSL_CERT_FILE":os.environ["SSL_CERT_FILE"]},
            timeout=180 if action=="runtime-dual-activate" else 40)
    if result.returncode:
        print("Disposable dual admission CLI "+action+": "+safe_cli(result.stderr),flush=True)
    require(result.returncode==0 and len(result.stdout)<=8192,"actual dual admission CLI")
    out=h.decode(result.stdout);require(type(out) is dict,"actual dual admission result")
    print("Disposable dual admission CLI "+action+": passed",flush=True)
    return out


def create_music_accounts(role):
    """Actual original disposable webMusic admin bootstrap, two ordinary users."""
    from run_bridge_business import wait
    cid,ip=role["cid"],role["ip"]
    base="http://"+ip+":7654"
    def password():
        log=setup.docker("logs","--tail","200",cid,limit=262144,include_stderr=True).decode()
        found=re.findall(r"密码：\s+(\S+)",log)
        require(len(found)==1,"actual native bootstrap password")
        try:
            with httpx.Client(base_url=base,timeout=5,trust_env=False) as client:
                setup.require(client.get("/api/me").status_code==401,"fresh native identity")
        except httpx.HTTPError:raise RuntimeError("native startup") from None
        return found[0]
    pw=wait(password,90)
    out={}
    # Synthetic initial admin credentials and generated passwords never
    # appear in argv/stdout; no native data except the test accounts.
    with httpx.Client(base_url=base,timeout=30,trust_env=False) as client:
        login=client.post("/api/login",json={"name":"admin","password":pw})
        require(login.status_code==200,"actual native bootstrap login")
        for who in ("a","b"):
            value=secrets.token_urlsafe(24);name=dual.SUBJECTS[who][0]
            result=client.post("/api/users",json={"name":name,"password":value,"isAdmin":False})
            require(result.status_code==201,"actual native ordinary account")
            i=result.json()["user"]["id"]
            require(type(i) is int and i>0,"actual native ordinary identity")
            out[who]=(i,value)
        require(out["a"][0]!=out["b"][0] and client.post("/api/logout").status_code in (200,204),
                "actual native bootstrap logout")
    return out


def expected_records(plan,epoch):
    return {sid:{"config_revision":r["config_revision"],"binding_sha256":r["binding_sha256"],
                 "qbit_version":r["qbit_version"],"grant_epoch":epoch,"edge_groups":r["edge_groups"]}
            for sid,r in plan["bindings"].items()}


@dataclass(frozen=True)
class Observed:
    generation:int
    epoch:int|None
    expires_at:int
    private_deadline:int|None


class Authority:
    """Actual root CLI admission and independent read-only live observation."""
    def __init__(self,source,art,p,plan,manifest):
        from app import enrollment_dual_runtime as runtime
        self.source,self.art,self.p,self.plan,self.m=source,art,p,plan,manifest
        self.engine=runtime.DualDockerEdge(p,art)
        self.roles={c["adapter_id"]:c for c in p["candidates"]}
        require(set(plan["bindings"])=={c["service_id"] for c in p["candidates"]},
                "dual exact two staged services")
        self.gate="closed";self.epoch=0;self.generation=0
        self.pin=None;self.worker_pin=None;self.last=None
        self.last=self.observed(self.gate,active=False,private_active=False)
        self.generation=self.last.generation

    def proof(self):
        from app.enrollment_dual_release import DualAdmissionProof
        return DualAdmissionProof(self.p,self.art,self.m,setup.PANEL_UID,25)

    def observed(self,gate,*,active,private_active):
        from app import enrollment_host as h,enrollment_private as private,enrollment_runtime as runtime
        from app.enrollment_files import file_bytes
        proof=self.proof();pin,w=proof.snapshot(gate);ident=proof.worker(gate)[1]
        require(self.pin in (None,pin) and self.worker_pin in (None,ident),"dual fixture runtime lineage")
        self.pin=pin;self.worker_pin=ident
        raw=file_bytes(setup.ACTIVE/"active.json",0,0o644,32768);v=h.decode(raw)
        require(set(v)=={"schema","deployment","generation","issued_at","expires_at","services"}
                and v["schema"]==2 and v["deployment"]==self.p["deployment"] and type(v["generation"]) is int
                and v["generation"]>=self.generation and type(v["expires_at"]) is int,"dual actual schema2 head")
        proof.readback(raw)
        import hashlib
        reader="import hashlib;from app.integrations.bridge_lease import _read_head;print(hashlib.sha256(_read_head()).hexdigest())"
        require(self.engine.run(["exec","--user",str(setup.PANEL_UID),self.p["roles"]["panel"]["cid"],"python","-B","-c",reader])==
                hashlib.sha256(raw).hexdigest(),"dual actual nonroot head read")
        ep=None
        if active:
            require(set(v["services"])==set(self.plan["bindings"]) and v["expires_at"]>time.time(),
                    "dual actual atomic grants")
            epochs={r["grant_epoch"] for r in v["services"].values()};require(len(epochs)==1,"dual global epoch")
            ep=next(iter(epochs))
            require(type(ep) is int and 0<ep<=v["generation"] and v["services"]==expected_records(self.plan,ep),
                    "dual actual schema2 bindings")
        else:require(v["services"]=={},"dual actual empty public")
        entry=private.entry(proof,w);deadline=None
        if private_active:
            require(entry is not None and entry["gpc0"]==1 and 0<entry["exp"]<=runtime.RELAY_TTL*1000
                    and 0<entry["gpt0"]-int(time.time())<=runtime.RELAY_TTL,"dual actual private table")
            cursor=h.decode(file_bytes(private.CURRENT,0,0o600,32768))
            require(cursor["phase"]=="ready" and cursor["expires_at"]==entry["gpt0"],"dual actual private cursor")
            deadline=entry["gpt0"]
        else:
            require(entry is None or entry["exp"]==0 or entry["gpc0"]==0,"dual actual private denied")
            require(not os.path.lexists(private.CURRENT),"dual actual private cursor absent")
        require(proof.worker(gate)==(w,ident),"dual fixture worker changed")
        return Observed(v["generation"],ep,v["expires_at"],deadline)

    def activate(self):
        from app import enrollment_host as h
        out=invoke(self.source,"runtime-dual-activate",self.plan["generation"],h.digest(self.plan),self.m["key"],"--enable")
        self.gate="open";now=self.observed("open",active=True,private_active=True)
        expected={"state":"dual_active_admission","generation":now.generation,"epoch":now.epoch,
                  "expires_at":now.expires_at,"active_services":2,"private_active":True,"user_business_verified":False}
        require(out==expected and now.epoch>self.generation and now.epoch>self.epoch,"dual fresh actual public epoch")
        self.epoch=now.epoch;self.generation=now.generation;self.last=now
        return now

    def renew(self):
        last=self.observed("open",active=True,private_active=True)
        out=invoke(self.source,"runtime-dual-renew")
        now=self.observed("open",active=True,private_active=True)
        require(out=={"state":"dual_active_admission","generation":now.generation,"epoch":now.epoch,
                  "expires_at":now.expires_at,"active_services":2,"private_active":True,"user_business_verified":False}
                and now.epoch==self.epoch==last.epoch and now.generation>last.generation,
                "dual actual global renewal")
        self.generation=now.generation;self.last=now
        return now

    def keep(self):
        now=self.observed("open",active=True,private_active=True)
        require(now.epoch==self.epoch and now.generation==self.generation,"dual actual retained epoch")
        if min(now.expires_at,now.private_deadline)-time.time()<46:
            return self.renew()
        self.last=now;return now

    def withdraw(self,*,full=False):
        out=invoke(self.source,"runtime-dual-private-withdraw" if full else "runtime-dual-withdraw")
        self.gate="closed"
        now=self.observed("closed",active=False,private_active=not full)
        require(out=={"state":"dual_withdrawn","physical_gate":"closed","private_revoked":full}
                and now.generation>self.generation,"dual actual public withdrawal")
        self.generation=now.generation
        return now

    def private_renew(self):
        old=self.observed("closed",active=False,private_active=True)
        # Ensure a distinct wall deadline without changing any clock.
        if old.private_deadline-55>=int(time.time()):time.sleep(1.1)
        out=invoke(self.source,"runtime-dual-private-renew")
        now=self.observed("closed",active=False,private_active=True)
        require(out=={"state":"dual_private_active","expires_at":now.private_deadline}
                and now.private_deadline>old.private_deadline and now.generation==old.generation,
                "dual actual private independent renewal")
        return now

    def counter(self,adapter):
        # LIGHT read-only sample from exact master and worker; full root role,
        # mount and source snapshot independently checked before each state
        # transition. No authorizing side effects or marker receipt fiction.
        from app import enrollment_release_runtime as runtime
        require(adapter in self.roles,"dual exact application counter")
        proof=self.proof()
        proof.pids={"haproxy":runtime.process(self.engine.identity("haproxy"))}
        w,stamp=proof.worker(self.gate)
        require(stamp==self.worker_pin,"dual fixture worker changed")
        backend="be_nasp_"+self.roles[adapter]["service_id"]
        rows=list(csv.DictReader(proof.master(f"@!{w} show stat").strip().removeprefix("# ").splitlines()))
        matches=[r for r in rows if r.get("pxname")==backend and r.get("svname")=="application"]
        require(len(matches)==1 and re.fullmatch("[0-9]{1,20}",matches[0].get("stot",""))
                and proof.worker(self.gate)==(w,stamp),"dual actual application counter")
        return int(matches[0]["stot"])

    def harness(self,adapter):
        def unavailable():raise Failure("dual fixture counter-only harness")
        return b.Harness(unavailable,unavailable,unavailable,unavailable,unavailable,None,
                         native_counter=lambda:self.counter(adapter))


QB_FORM="""
if(location.origin!==arguments[0]||location.pathname!==arguments[1])return false;
const s=document.querySelector('section[aria-label="自动登录"]');
if(!s)return false;
const u=s.querySelector('input:not([type=password]):not([type=checkbox])');
const p=s.querySelector('input[type=password]');
const c=s.querySelector('input[type=checkbox]');
return Boolean(u&&p&&c&&!u.disabled&&!p.disabled&&!c.disabled&&
    u.getClientRects().length&&p.getClientRects().length&&c.getClientRects().length&&!c.checked&&
    c.closest('label')?.textContent.includes('我确认这是共享实例权限'));
"""
QB_CONFIRMED="""
if(location.origin!==arguments[0])return false;
const c=document.querySelector('section[aria-label="自动登录"] input[type=checkbox]');
return Boolean(c&&c.checked);
"""
QB_READ="""
const [origin,version,marker,expected,done]=arguments;
if(location.origin!==origin){done('not-origin');return;}
const status=r=>[200,401,403,404,409,421,429,500,502,503,504].includes(r.status)?'http-'+r.status:'http-other';
(async()=>{
 const path='/api/v2/app/version?nas_probe='+marker;
 const r=await fetch(path,{credentials:'same-origin',cache:'no-store',redirect:'error'});
 if(r.status!==expected)return 'version:'+status(r);
 if(r.headers.has('x-nasp-upstream-cookie'))return 'version:internal-header-exposed';
 if(expected!==200)return 'ok';
 const v=(await r.text()).trim();
 if(v!==version&&v!=='v'+version)return 'version:wrong-native-identity';
 const list=await fetch('/api/v2/torrents/info',{credentials:'same-origin',cache:'no-store',redirect:'error'});
 if(list.status!==200)return 'torrents:'+status(list);
 const torrents=await list.json().catch(()=>null);
 if(!Array.isArray(torrents)||torrents.length)return 'torrents:unexpected-json';
 const sync=await fetch('/api/v2/sync/maindata?rid=0',{credentials:'same-origin',cache:'no-store',redirect:'error'});
 if(sync.status!==200)return 'sync:'+status(sync);
 if(list.headers.has('x-nasp-upstream-cookie'))return 'torrents:internal-header-exposed';
 if(sync.headers.has('x-nasp-upstream-cookie'))return 'sync:internal-header-exposed';
 const data=await sync.json().catch(()=>null);
 return data&&Number.isInteger(data.rid)&&data.rid>=0?'ok':'sync:unexpected-json';
})().then(done,()=>done('network-or-redirect'));
"""
QB_HTML=r"""
const [origin,marker,done]=arguments;
if(location.origin!==origin){done('not-origin');return;}
(async()=>{
 const r=await fetch('/?nas_probe='+marker,{credentials:'same-origin',cache:'no-store',redirect:'error'});
 if(r.status!==200)return [401,403,404,409,421,429,500,502,503,504].includes(r.status)?'http-'+r.status:'http-other';
 if(r.headers.has('x-nasp-upstream-cookie'))return 'internal-header-exposed';
 if(!/^text\/html(?:;|$)/i.test(r.headers.get('content-type')??''))return 'unexpected-root-document';
 if(!r.body)return 'unexpected-root-document';
 const reader=r.body.getReader();let n=0;const decoder=new TextDecoder();let contents='';
 try{
    while(true){const {done,value}=await reader.read();if(done)break;n+=value.length;
        if(n>524288){await reader.cancel();return 'unexpected-root-document';}
        contents+=decoder.decode(value,{stream:true});}
    contents+=decoder.decode();
 }finally{reader.releaseLock();}
 return /qBittorrent|logoutLink/.test(contents)?'ok':'unexpected-root-document';
})().then(done,()=>done('network-or-redirect'));
"""
QB_LOGOUT="""
const [origin,done]=arguments;
if(location.origin!==origin){done('not-origin');return;}
(async()=>{
 const r=await fetch('/api/v2/auth/logout',{method:'POST',credentials:'same-origin',cache:'no-store',redirect:'error'});
 if(r.status!==200)return [401,403,404,409,421,429,500,502,503,504].includes(r.status)?'http-'+r.status:'http-other';
 const data=await r.json().catch(()=>null);
 return data?.ok===true&&data?.upstream_logout_confirmed===true?'ok':'result-unconfirmed';
})().then(done,()=>done('network-or-redirect'));
"""


def assert_qbit_cookie_boundary(driver):
    # W3C cookie values stay only inside this disposable process; neither
    # values nor cookie lists are returned to logs. Check native SID names
    # are absent even if HttpOnly, and the actual opaque browser capability
    # is secure and HttpOnly. This is not an assertion on native SID values.
    rows=driver.command("GET","/cookie")
    require(type(rows) is list and all(type(r) is dict for r in rows),"dual qbit browser cookie shape")
    require(not any(r.get("name") in ("SID","QBT_SID") for r in rows),"dual qbit native cookie exposed")
    ours=[r for r in rows if r.get("name")=="__Host-nasp_bridge"]
    require(len(ours)==1 and ours[0].get("secure") is True and ours[0].get("httpOnly") is True,
            "dual qbit opaque browser capability")


def qbit_bind(driver,sid,password):
    launch="/bridge-launch/"+sid
    driver.go(b.PANEL+launch)
    chrome.wait_for(driver,QB_FORM,[b.PANEL,launch],"native binding form",15)
    driver.send('section[aria-label="自动登录"] input:not([type=password]):not([type=checkbox])',"fixture-admin")
    driver.send('section[aria-label="自动登录"] input[type=password]',password)
    driver.send('section[aria-label="自动登录"] input[type=checkbox]')
    require(driver.script(QB_CONFIRMED,[b.PANEL]) is True,"dual actual shared instance confirmation")
    b.click(driver,"验证并绑定")
    try:
        outcome=chrome.wait_for(driver,b.BIND_DONE,[b.PANEL],"native binding",35)
        b.result_ok("ok" if outcome=="confirmed" else outcome,"bind")
    except Exception:
        try:
            status=driver.script(b.BIND_HTTP,[b.PANEL])
            if type(status) is str and status in b._RESULTS:print("Disposable qBit binding HTTP: "+status,flush=True)
        except Exception:pass
        raise


def qbit_root(driver,harness):
    b.result_ok(driver.script(b.ROOT_DOCUMENT,[QB]),"root-document")
    marker=secrets.token_hex(16)
    before=b.native_begin(harness,marker,quiet=False)
    b.result_ok(driver.script(QB_HTML,[QB,marker],asynchronous=True),"root-probe")
    b.native_end(harness,marker,before,expect_hit=True)
    assert_qbit_cookie_boundary(driver)
    # Stop background qBit SPA polling before another browser's no-hit
    # measurement. Same-origin actual native text document retains cookies.
    driver.go(QB+QB_VERSION_PATH)
    chrome.wait_for(driver,b.ORIGIN_PATH,[QB,QB_VERSION_PATH],"native launch",15)


def qbit_probe_result(result):
    # Same existing result contract and failure; extra endpoint enum only.
    if type(result) is str:
        endpoint,sep,status=result.partition(":")
        if sep and endpoint in ("version","torrents","sync") and status in b._RESULTS:
            print("Disposable qBit native API failure: endpoint="+endpoint+", result="+status,flush=True)
            return status
    return result


def qbit_probe(driver,harness,expected=200):
    marker=secrets.token_hex(16);before=b.native_begin(harness,marker)
    result=driver.script(QB_READ,[QB,dual.QBIT_VERSION,marker,expected],asynchronous=True)
    b.result_ok(qbit_probe_result(result),"native-me")
    b.native_end(harness,marker,before,expect_hit=expected==200)
    if expected==200:assert_qbit_cookie_boundary(driver)


def denied_launch(driver,owner,adapter,sid,account=None,who=None):
    origin=QB if adapter=="qbittorrent" else b.APP
    path=QB_VERSION_PATH if adapter=="qbittorrent" else "/api/me"
    harness=owner.harness(adapter)
    marker=secrets.token_hex(16);before=b.native_begin(harness,marker)
    driver.go(origin+"/?nas_probe="+marker)
    chrome.wait_for(driver,b.OUTSIDE,[b.PANEL,"/bridge-launch/"+sid],"outside launch refusal",35)
    b.native_end(harness,marker,before,expect_hit=False)
    owner.keep()
    driver.go(origin+path)
    chrome.wait_for(driver,b.ORIGIN_PATH,[origin,path],"outside origin",15)
    if adapter=="qbittorrent":qbit_probe(driver,harness,403)
    else:b.probe(driver,harness,who,account,denied=True)


def logins(stack,root,proxy,ca,passwords,accounts,process_as,owner):
    drivers={}
    for who,(name,group) in dual.SUBJECTS.items():
        raw=setup.docker("exec",owner.p["roles"]["authelia"]["cid"],"authelia","storage","user","totp","generate",
                         name,"--config","/run/nas-managed/current/configuration.json")
        seed=chrome.totp_config(raw.decode())
        native=accounts.get(who,(None,""))
        account=b.Account(passwords[who],seed,*native)
        profile=root/("dual-"+who);profile.mkdir(mode=0o700)
        driver=stack.enter_context(chrome.browser(profile,proxy,ca,business=True,process_as=process_as,dual=True))
        chrome.verify_login(driver,account.password,account.totp,"admin" if group==dual.ADMIN_GROUP else "member",
                            fixture_identity=(name,group))
        drivers[who]=(driver,account)
        print("PASS dual real MFA/OIDC fixture role "+who,flush=True)
    return drivers


def run(source,art,p,plan,manifest,browser,ca,proxy_ip,passwords,qbit_password,process_as):
    # Exact original two native users, generated fixture-only shared qBit
    # admin password (never actual household credentials). Real MFA plus
    # user-visible flows below are distinct from root admission proof.
    owner=Authority(source,art,p,plan,manifest)
    music_sid=owner.roles["webmusic"]["service_id"];music_rev=owner.roles["webmusic"]["config_revision"]
    qsid=owner.roles["qbittorrent"]["service_id"];qrev=owner.roles["qbittorrent"]["config_revision"]
    actors=create_music_accounts(owner.roles["webmusic"]["role"]);proxy=proxy_ip+":443"
    attempted=False;fully_closed=False
    try:
        with ExitStack() as stack:
            pairs=logins(stack,browser,proxy,ca,passwords,actors,process_as,owner)
            m_h=owner.harness("webmusic");q_h=owner.harness("qbittorrent")
            # Three types of role: family, shared-admin (two profiles), outsider.
            attempted=True;owner.activate()
            for who in ("a","b"):
                driver,account=pairs[who]
                owner.keep();b.expect_registry(driver,qsid,qrev,False)
                b.expect_registry(driver,music_sid,music_rev,True)
                owner.keep();denied_launch(driver,owner,"qbittorrent",qsid)
                owner.keep();b.bind(driver,music_sid,who,account)
                owner.keep();b.open_bound(driver,m_h)
                owner.keep();b.probe(driver,m_h,who,account)
                print("PASS dual real original webMusic individual="+who+"; qBit denied to this family member.",flush=True)
            for who in ("admin_a","admin_b"):
                driver,_=pairs[who]
                owner.keep();b.expect_registry(driver,qsid,qrev,True)
                owner.keep();qbit_bind(driver,qsid,qbit_password)
                owner.keep();b.click(driver,"自动登录打开")
                chrome.wait_for(driver,b.ORIGIN_PATH,[QB,"/"],"native launch",35)
                owner.keep();qbit_root(driver,q_h)
                owner.keep();qbit_probe(driver,q_h)
                print("PASS dual real original qBit shared-instance confirmed admin="+who+"; native HTML and protected version/empty tasks/sync.",flush=True)
            # Simultaneous real original sessions: A remains A after B and both
            # admins; shared qBit's production live-native-SID guard rejects
            # reuse, and actual logout confirmation/isolation tested below.
            for who in ("a","b"):
                owner.keep();b.probe(pairs[who][0],m_h,who,pairs[who][1])
            owner.keep();qbit_probe(pairs["admin_a"][0],q_h)
            owner.keep();qbit_probe(pairs["admin_b"][0],q_h)
            outsider,out_account=pairs["outside"]
            owner.keep();b.expect_registry(outsider,music_sid,music_rev,False)
            b.expect_registry(outsider,qsid,qrev,False)
            owner.keep();denied_launch(outsider,owner,"webmusic",music_sid,out_account,"outside")
            owner.keep();denied_launch(outsider,owner,"qbittorrent",qsid)
            print("PASS dual excluded subject: both original root and same-origin APIs denied without corresponding native counter advance.",flush=True)
            # Explicit actual ordinary public renewal while four sessions live.
            owner.keep();owner.renew()
            for who in ("a","b"):
                owner.keep();b.probe(pairs[who][0],m_h,who,pairs[who][1])
            for who in ("admin_a","admin_b"):
                owner.keep();qbit_probe(pairs[who][0],q_h)
            x=pairs["admin_a"][0];y=pairs["admin_b"][0]
            owner.keep();b.result_ok(x.script(QB_LOGOUT,[QB],asynchronous=True),"native-logout")
            owner.keep();qbit_probe(x,q_h,403)
            owner.keep();qbit_probe(y,q_h)
            for who in ("a","b"):
                owner.keep();b.probe(pairs[who][0],m_h,who,pairs[who][1])
            print("PASS dual independent original qBit admin sessions: upstream_logout_confirmed for X (production re-probed exact former native SID and got 401/403); Y native still valid, no native SID exposed, music A/B unaffected.",flush=True)
            # Existing personal/shared binding auto-enters without reentering
            # native passwords. Re-establish X so all four have old live
            # browser capabilities when the global grant is withdrawn.
            owner.keep();x.go(b.PANEL+"/bridge-launch/"+qsid)
            chrome.wait_for(x,b.ORIGIN_PATH,[QB,"/"],"bound account auto-entry",35)
            owner.keep();qbit_root(x,q_h);owner.keep();qbit_probe(x,q_h)
            owner.keep();owner.withdraw()
            for who in ("a","b"):b.probe(pairs[who][0],m_h,who,pairs[who][1],closed=True)
            for who in ("admin_a","admin_b"):qbit_probe(pairs[who][0],q_h,503)
            owner.private_renew()
            from bridge_business_private_gate import panel_probe
            require(panel_probe(owner.engine,"/api/version")=="native-version" and
                    panel_probe(owner.engine,"/api/me")=="native-anonymous","dual actual private-only collector")
            print("PASS dual global public withdrawal: both domains503 no native hit, independently admitted private collector renews and reads original API.",flush=True)
            owner.activate()
            # Each original browser retains its old capability. No injected
            # or copied cookies and no rebind between withdrawal/re-admission.
            for who in ("a","b"):
                owner.keep();b.probe(pairs[who][0],m_h,who,pairs[who][1],denied=True)
            for who in ("admin_a","admin_b"):
                owner.keep();qbit_probe(pairs[who][0],q_h,403)
            # Prove fresh auto-entry under new global epoch for one native
            # music and one qBit account without retyping app credentials.
            a=pairs["a"][0]
            owner.keep();a.go(b.PANEL+"/bridge-launch/"+music_sid)
            chrome.wait_for(a,b.ORIGIN_PATH,[b.APP,"/"],"bound account auto-entry",35)
            owner.keep();b.check_root(a,m_h);owner.keep();b.probe(a,m_h,"a",pairs["a"][1])
            owner.keep();y.go(b.PANEL+"/bridge-launch/"+qsid)
            chrome.wait_for(y,b.ORIGIN_PATH,[QB,"/"],"bound account auto-entry",35)
            owner.keep();qbit_root(y,q_h);owner.keep();qbit_probe(y,q_h)
            print("PASS dual new global epoch: all four old capabilities denied; actual fresh original music and qBit auto-entry work.",flush=True)
            owner.keep();owner.withdraw(full=True)
            fully_closed=True
            for who in ("a","b"):b.probe(pairs[who][0],m_h,who,pairs[who][1],closed=True)
            for who in ("admin_a","admin_b"):qbit_probe(pairs[who][0],q_h,503)
            require(panel_probe(owner.engine,"/api/me")=="gate-closed","dual full private withdrawal")
            print("PASS dual full actual withdrawal before structural maintenance, both public apps and private data admission closed.",flush=True)
    except Exception as exc:
        print("Disposable dual positive browser/authority refusal: "+public_failure(exc),flush=True)
        raise
    finally:
        if attempted and not fully_closed:
            # Actual root full withdrawal, even on failed browser scenario.
            # Never recover a grant or write a substitute table on failure.
            out=invoke(source,"runtime-dual-private-withdraw")
            require(out=={"state":"dual_withdrawn","physical_gate":"closed","private_revoked":True},"dual final safe closure")
    print("Disposable dual manual positive business acceptance complete; not a real household deployment.",flush=True)


_FAILURES=[
  "dual root fixture",
  "dual production CLI action",
  "actual native bootstrap password",
  "actual native bootstrap login",
  "actual native ordinary account",
  "actual native ordinary identity",
  "actual native bootstrap logout",
  "dual exact two staged services",
  "dual fixture runtime lineage",
  "dual actual schema2 head",
  "dual actual nonroot head read",
  "dual actual atomic grants",
  "dual global epoch",
  "dual actual schema2 bindings",
  "dual actual empty public",
  "dual actual private table",
  "dual actual private cursor",
  "dual actual private denied",
  "dual actual private cursor absent",
  "dual fixture worker changed",
  "dual fresh actual public epoch",
  "dual actual global renewal",
  "dual actual retained epoch",
  "dual actual public withdrawal",
  "dual actual private independent renewal",
  "dual exact application counter",
  "dual actual application counter",
  "dual fixture counter-only harness",
  "dual qbit browser cookie shape",
  "dual qbit native cookie exposed",
  "dual qbit opaque browser capability",
  "dual actual shared instance confirmation",
  "dual-",
  "dual actual private-only collector",
  "dual full private withdrawal",
  "dual final safe closure"
]


def public_failure(exc):
    label=exc.args[0] if len(exc.args)==1 and type(exc.args[0]) is str else None
    if type(exc) is Failure and label in _FAILURES:return label
    return b.public_failure(exc)
