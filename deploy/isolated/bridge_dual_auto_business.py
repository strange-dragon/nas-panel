"""Actual disposable dual automatic page-to-original-app acceptance.

Reuse the closed runner's exact five roles and native/browser contracts.
Only the archived production dual automatic CLI may admit or change runtime.
All observation is read-only; a queued page proposal is not a grant.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import hashlib
import json
from datetime import datetime,timezone
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time
from threading import Event

import bridge_business_browser as b
import bridge_business_setup as setup
import bridge_dual_positive_business as manual
import bridge_dual_closed_fixture as dual
import smoke_browser as chrome

from app import enrollment_host as h
from app import enrollment_dual_runtime as runtime
from app import enrollment_private as private
from app.enrollment_files import file_bytes
from bridge_auto_business import excluded as music_excluded, empty_head
from bridge_business_authority import started, worker_start
from bridge_business_private_gate import panel_probe
from run_bridge_dual_closed import check_receipt, prove_closed


class Failure(RuntimeError):
    pass


def require(ok,label):
    if not ok:raise Failure(label)


def invoke(source,action,*args,refused=False):
    source=Path(source)
    require(os.getresuid()==(0,0,0) and source==source.resolve() and source.name=="source" and
            source.parent.parent==Path("/run") and re.fullmatch("nasp-biz-[a-f0-9]+",source.parent.name) and
            source.parent.stat().st_uid==0 and not(source.parent.stat().st_mode&0o077) and
            all(os.getenv(k)==v for k,v in {"CI":"true","GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted",
                "GITHUB_REF":"refs/heads/main","GITHUB_REPOSITORY":"strange-dragon/nas-panel",
                "GITHUB_EVENT_NAME":"push"}.items()),"actual automatic fixture guard")
    if action=="runtime-dual-auto-enable":
        require(len(args)==3 and args[1:]==("--maintenance","--enable-private") and
                args[0]==source.parent/"dual-idp-base.json" and not refused,"actual automatic reviewed opt-in")
    elif refused:
        require(action=="runtime-dual-renew" and not args,"actual automatic refusal test")
    else:
        require(action in ("runtime-dual-auto-reconcile","runtime-dual-renew","runtime-dual-auto-stop") and not args,
                "actual automatic action")
    print("Disposable dual automatic CLI "+action+": starting",flush=True)
    r=subprocess.run([sys.executable,"-IB",str(source/"server/enrollment_dual_admin.py"),
          "--panel-uid",str(setup.PANEL_UID),action,*map(str,args)],stdin=subprocess.DEVNULL,
          stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=setup.CLEAN|{"SSL_CERT_FILE":os.environ["SSL_CERT_FILE"]},
          timeout=240 if action=="runtime-dual-auto-reconcile" else 180 if action=="runtime-dual-auto-enable" else 50)
    if refused:
        # No unexpected positive result or arbitrary raw stderr accepted.
        require(r.returncode==1 and not r.stdout.strip() and manual.safe_cli(r.stderr)=="ValueError",
                "actual disabled automatic renewal refusal")
        return None
    if r.returncode:
        print("Disposable dual automatic CLI "+action+": "+manual.safe_cli(r.stderr),flush=True)
    require(r.returncode==0 and len(r.stdout)<=8192,"actual automatic CLI refused")
    out=h.decode(r.stdout);require(type(out) is dict,"actual automatic CLI result")
    print("Disposable dual automatic CLI "+action+": passed",flush=True)
    return out


def check_projection(policy,expected,epoch):
    raw=h.decode(file_bytes(setup.CATALOG/"auto-apply.json",0,0o644,8192))
    rows=[{"candidate_id":c["candidate_id"],"revision":expected[c["adapter_id"]][0],
           "state":expected[c["adapter_id"]][1],
           "epoch":epoch if expected[c["adapter_id"]][1]=="applied" else None}
          for c in policy["candidates"]]
    require(raw=={"version":2,"maintenance_scope":"all_managed_routes","items":rows},
            "actual automatic paired root projection")


def expected_binding_ids(p,expected):
    return {c["service_id"] for c in p["candidates"] if expected[c["adapter_id"]][1]=="applied"}


class Observed(manual.Authority):
    """Read-only same actual worker, schema2 head, private table and counters.

    The manual observer has a two-staged constructor; this one binds the
    currently selected exact single, both, or empty actual desired plan.
    No manual activate/withdraw is used by this automatic fixture.
    """
    def __init__(self,source,art,p,expected,revision,previous):
        self.source,self.art,self.p=source,art,p
        self.roles={c["adapter_id"]:c for c in p["candidates"]}
        self.engine=runtime.DualDockerEdge(p,art)
        key,var=art.current("edge")
        require(var=="target" and art.current("idp")== (key,"idp"),"actual automatic selected target")
        self.m=art.get(key,p);self.plan=art.plan(key,p)
        ids=expected_binding_ids(p,expected)
        require(self.plan["generation"]==revision and self.m["desired_generation"]==revision and
                self.m["plan_sha256"]==h.digest(self.plan) and set(self.plan["bindings"])==ids,
                "actual automatic selected plan")
        self.gate="open" if ids else "closed"
        self.pin=self.worker_pin=None;self.generation=previous["lease_generation"];self.epoch=0
        self.last=self.observed(self.gate,active=bool(ids),private_active=True)
        require(self.last.generation>previous["lease_generation"] and
                (self.last.epoch>previous["lease_generation"] if ids else self.last.epoch is None),
                "actual automatic global new epoch")
        self.generation=self.last.generation;self.epoch=self.last.epoch
        check_projection(p,expected,self.epoch)
        self.expected=expected
        self.state=self.pins()
        require(self.state["worker"]!=previous["worker"] and self.state["idp"]!=previous["idp"] and
                self.state["anchors"]==previous["anchors"],"actual automatic shared maintenance")

    def pins(self):
        proof=self.proof();pin,w=proof.snapshot(self.gate)
        require(pin==self.pin and proof.worker(self.gate)[1]==self.worker_pin,
                "actual automatic stable selected worker")
        pins=proof.pids;anchors={k:pins[k] for k in ("panel","webmusic","qbittorrent")}
        for c in self.p["candidates"]:
            name=c["adapter_id"];port=7654 if name=="webmusic" else 8443
            anchors[name+"_listener"]=runtime.relay.listener(pins[name][0],c["role"]["ip"],port)
        master,idp=self.engine.shape()
        require(master==pins["haproxy"][0] and idp==pins["authelia"][0],
                "actual automatic exact roles")
        return {"worker":worker_start(master,w),"idp":started(idp),"anchors":anchors,
                "lease_generation":self.generation}

    def renew(self):
        old=self.last
        ret=invoke(self.source,"runtime-dual-renew")
        now=self.observed(self.gate,active=bool(self.plan["bindings"]),private_active=True)
        if self.plan["bindings"]:
            expected={"state":"dual_active_admission","generation":now.generation,"epoch":self.epoch,
                "expires_at":now.expires_at,"active_services":len(self.plan["bindings"]),"private_active":True,
                "user_business_verified":False}
            require(now.epoch==old.epoch==self.epoch and now.generation>old.generation,
                    "actual automatic renewal retains epoch")
        else:
            expected={"state":"dual_private_active","expires_at":now.private_deadline}
            require(now.epoch is None and now.generation==old.generation and
                    now.private_deadline>old.private_deadline,"actual automatic private-only renewal")
        require(ret==expected,"actual automatic renewal result")
        check_projection(self.p,self.expected,self.epoch)
        self.generation=now.generation;self.last=now
        self.state["lease_generation"]=now.generation
        return now

    def keep(self):
        # Earlier native probes use the real counter's exact worker check.
        # Only the actual production outer-gated renew operation can refresh
        # a deadline; polling UI/read-only browser traffic never refreshes it.
        now=self.last
        deadline=min(now.expires_at,now.private_deadline) if now.epoch is not None else now.private_deadline
        require(deadline>time.time(),"actual automatic live deadline")
        if deadline-time.time()<46:return self.renew()
        return now

    def renew_before_transition(self):
        # Projection, user-proposal and actual root closed install each have
        # separate deadlines. Refresh the same epoch before entering the
        # single root-locked reconcile, never while that mutation is running.
        return self.renew()

    def activate(self):raise Failure("automatic no manual activation")
    def withdraw(self,*,full=False):raise Failure("automatic no manual withdrawal")
    def private_renew(self):raise Failure("automatic no independent manual renewal")


# The genuine administrator browser and UI perform the create/update/retire
# actions. Readback below uses the exact service-center GET contract, not an
# injected user ID, forged cookie, direct SQLite write or root inbox producer.
PAGE_OPEN=r"""
if(location.origin!==arguments[0])return false;
const n=document.querySelector('section[aria-label="应用单点登录接入"] button[aria-expanded]');
return Boolean(n&&n.getClientRects().length);
"""
PAGE_READY=r"""
if(location.origin!==arguments[0])return false;
const s=document.querySelector('section[aria-label="应用单点登录接入"]');
return Boolean(s&&s.querySelector('button[aria-expanded="true"]')&&
    s.querySelectorAll('article').length===2&&[...s.querySelectorAll('[role=note]')].some(
        n=>n.textContent.includes('短暂关闭全部受管入口')&&n.getClientRects().length));
"""
REFRESH=r"""
if(location.origin!==arguments[0])return null;
const s=document.querySelector('section[aria-label="应用单点登录接入"]');
const buttons=[...(s?.querySelectorAll('button')??[])].filter(n=>n.textContent.trim()==='刷新接入状态'&&
    !n.disabled&&n.getClientRects().length);
return buttons.length===1?buttons[0]:null;
"""
DOM_CURRENT=r"""
const [origin,expected]=arguments;
if(location.origin!==origin)return false;
const s=document.querySelector('section[aria-label="应用单点登录接入"]');
const rows=[...(s?.querySelectorAll('article')??[])];
if(rows.length!==2)return false;
const states={ready:['未接入','宿主已允许自动应用'],applied:['已暂存','本次运行授权已验证'],
              retired_closed:['已退役（暂存）','受管入口已关闭（503）']};
return expected.every(i=>{
    const r=rows.find(n=>n.querySelector('h3 bdi')?.textContent===i.label);
    if(!r||!states[i.state])return false;
    const [desired,auto]=states[i.state];
    return [...r.querySelectorAll('p')].some(n=>n.textContent.includes('期望配置：'+desired+' · 版本 '+i.revision+' · 组：'))&&
      [...r.querySelectorAll('[role=status]')].some(n=>n.textContent==='自动应用：'+auto+'。');
});
"""
TOGGLE=r"""
const [origin,label,group,chosen]=arguments;
if(location.origin!==origin)return false;
const r=[...document.querySelectorAll('section[aria-label="应用单点登录接入"] article')]
    .find(n=>n.querySelector('h3 bdi')?.textContent===label);
if(!r)return false;
const labels=[...r.querySelectorAll('label')].filter(n=>n.textContent.trim()===group||
    n.textContent.trim()===group+'（必选）');
if(labels.length!==1)return false;
const node=labels[0].querySelector('input[type=checkbox]');
if(!node||!node.getClientRects().length)return false;
if(node.checked===chosen)return true;
if(node.disabled)return false;
node.click();return node.checked===chosen;
"""
ACTION=r"""
const [origin,label,button]=arguments;
if(location.origin!==origin)return null;
const r=[...document.querySelectorAll('section[aria-label="应用单点登录接入"] article')]
    .find(n=>n.querySelector('h3 bdi')?.textContent===label);
if(!r)return null;
const buttons=[...r.querySelectorAll('fieldset button')].filter(n=>n.textContent.trim()===button&&!n.disabled&&
    !n.closest('fieldset').disabled&&n.getClientRects().length);
return buttons.length===1?buttons[0]:null;
"""
QUEUED=r"""
return location.origin===arguments[0]&&[...document.querySelectorAll('section[aria-label="应用单点登录接入"] [role=status]')]
    .some(n=>n.getClientRects().length&&n.textContent.includes('申请已投递，等待宿主处理'));
"""
VIEW=r"""
const [origin,done]=arguments;
if(location.origin!==origin){done(null);return;}
(async()=>{
 const me=await fetch('/api/auth/me',{credentials:'same-origin',cache:'no-store',redirect:'error'});
 const u=(await me.json()).user;
 if(me.status!==200||!u?.id||u.role!=='admin')return null;
 const r=await fetch('/api/admin/sso-enrollment',{headers:{'X-NAS-User-ID':u.id},credentials:'same-origin',
   cache:'no-store',redirect:'error'});
 if(r.status!==200||r.headers.get('cache-control')!=='no-store')return null;
 const v=await r.json();
 if(v?.mode!=='stage_only'||v.delivery_available!==true||v.maintenance_scope!=='all_managed_routes'||
    !Array.isArray(v.items)||v.items.length!==2)return null;
 // Only these root-derived safe fields, not session identity or secrets.
 return v.items.map(i=>({candidate_id:i.candidate_id,revision:i.revision,state:i.state,auto_apply:i.auto_apply,
     active:i.active,service_available:i.service_available,groups:i.groups,last_proposal:i.last_proposal}));
})().then(done,()=>done(null));
"""
MEMBER_REFUSAL=r"""
const [origin,proposal,done]=arguments;
if(location.origin!==origin){done(false);return;}
(async()=>{
 const me=await fetch('/api/auth/me',{credentials:'same-origin',cache:'no-store',redirect:'error'});
 const u=(await me.json()).user;
 if(me.status!==200||!u?.id||u.role!=='member')return false;
 const headers={'X-NAS-User-ID':u.id};
 const base='/api/admin/sso-enrollment';
 const get=await fetch(base,{headers,credentials:'same-origin',cache:'no-store',redirect:'error'});
 const post=await fetch(base+'/proposals',{method:'POST',headers:{...headers,'Content-Type':'application/json'},
     body:JSON.stringify(proposal),credentials:'same-origin',cache:'no-store',redirect:'error'});
 return get.status===403&&post.status===403;
})().then(done,()=>done(false));
"""


def read_view(driver):
    values=driver.script(VIEW,[b.PANEL],asynchronous=True)
    require(type(values) is list and len(values)==2 and all(type(v) is dict for v in values) and
            len({v.get("candidate_id") for v in values})==2,"actual automatic administrator readback")
    return {v["candidate_id"]:v for v in values}


def assert_view(driver,p,expected,*,receipt=None):
    view=read_view(driver)
    require(set(view)=={c["candidate_id"] for c in p["candidates"]},"actual automatic page candidates")
    desired={"ready":"available","applied":"staged","retired_closed":"retired"}
    for c in p["candidates"]:
        row=view[c["candidate_id"]];rev,state,groups=expected[c["adapter_id"]]
        require(row["revision"]==rev and row["state"]==desired[state] and row["auto_apply"]==state and
                (row["active"]=="active" if state=="applied" else row["active"] in ("inactive","unknown")) and
                row["service_available"] is True and row["groups"]==groups,"actual automatic page runtime projection")
    if receipt:
        cid,rid=receipt;last=view[cid]["last_proposal"]
        require(last["request_id"]==rid and last["state"]=="candidate_not_applied" and last["code"]=="ok",
                "actual automatic page receipt retained as staged")
    return view


def submit(driver,p,c,verb,expected,groups):
    # Reload the genuine service-center screen and wait for the shared
    # maintenance warning. No root-written proposal; only native UI click.
    old,_state,_groups=expected[c["adapter_id"]]
    driver.go(b.PANEL+"/#services")
    chrome.wait_for(driver,PAGE_OPEN,[b.PANEL],"dual automatic enrollment screen",15)
    is_open=driver.script("return document.querySelector('section[aria-label=\"应用单点登录接入\"] button[aria-expanded]')?.getAttribute('aria-expanded')==='true';")
    if not is_open:driver.send('section[aria-label="应用单点登录接入"] button[aria-expanded]')
    chrome.wait_for(driver,PAGE_READY,[b.PANEL],"dual automatic global maintenance notice",15)
    # Force fresh UI readback after a real generation change and clear any
    # previous queued message before accepting the next click's 202 notice.
    ref=chrome.wait_for(driver,REFRESH,[b.PANEL],"dual automatic refresh action",15)
    driver.send_element(ref,None)
    wanted=[{"label":i["label"],"revision":expected[i["adapter_id"]][0],"state":expected[i["adapter_id"]][1]}
            for i in p["candidates"]]
    chrome.wait_for(driver,DOM_CURRENT,[b.PANEL,wanted],"dual automatic current rendered rows",15)
    assert_view(driver,p,expected)
    if verb!="retire":
        for group in c["allowed_groups"]:
            require(driver.script(TOGGLE,[b.PANEL,c["label"],group,group in groups]) is True,
                    "actual automatic UI authorized group selection")
    button={"create":"申请接入","update":"申请更改授权组","retire":"申请退役","reenroll":"申请重新接入"}[verb]
    ref=chrome.wait_for(driver,ACTION,[b.PANEL,c["label"],button],"dual automatic enrollment action",15)
    require(isinstance(ref,dict),"actual automatic UI action")
    driver.send_element(ref,None)
    if verb=="retire":
        message=driver.command("GET","/alert/text")
        require(type(message) is str and "两项受管入口都会短暂关闭" in message and "不停止、不删除原应用" in message,
                "actual automatic retire confirmation scope")
        driver.command("POST","/alert/accept",{})
    elif verb=="reenroll":
        message=driver.command("GET","/alert/text")
        require(type(message) is str and c["label"] in message and "签发新授权" in message and
                "两项受管入口都会短暂关闭" in message,"actual automatic re-enrollment confirmation scope")
        driver.command("POST","/alert/accept",{})
    chrome.wait_for(driver,QUEUED,[b.PANEL],"dual automatic actual 202 queued UI notice",15)
    # The actual preliminary queue readback must occur before any root
    # reconciliation. This status is deliberately not a success claim.
    end=time.monotonic()+12
    last=None
    while time.monotonic()<end:
        rows=read_view(driver);row=rows[c["candidate_id"]];last=row.get("last_proposal")
        if isinstance(last,dict) and last.get("state")=="queued":break
        time.sleep(0.25)
    require(isinstance(last,dict) and last.get("state")=="queued" and last.get("verb")==verb and
            last.get("expected_revision")==old and last.get("groups")==groups and
            re.fullmatch("[a-f0-9]{32}",last.get("request_id","")),"actual automatic nonroot queue readback")
    rid=last["request_id"]
    value=h.decode(file_bytes(setup.INBOX/(rid+".json"),setup.PANEL_UID,0o600,2048))
    require(value=={"version":1,"request_id":rid,"candidate_id":c["candidate_id"],"verb":verb,
                    "expected_revision":old,"groups":groups},"actual automatic exact typed page proposal")
    require(row["revision"]==old and row["auto_apply"]==expected[c["adapter_id"]][1] and
            (row["active"]=="active" if expected[c["adapter_id"]][1]=="applied" else row["active"] in ("inactive","unknown")),
            "actual automatic queue has not applied")
    return rid


def closed_pair(pair):
    if len(pair)!=2:return False
    markers=[headers.get(b"x-nasp-generation") for _,headers in pair]
    return bool(all(status==503 for status,_ in pair) and markers[0]==markers[1] and
                isinstance(markers[0],list) and len(markers[0])==1 and isinstance(markers[0][0],bytes) and
                re.fullmatch(rb"nasp-[a-f0-9]{64}",markers[0][0]) and
                all(b"set-cookie" not in headers and b"x-nasp-upstream-cookie" not in headers for _,headers in pair))


def monitor_reconcile(source,p,art,old_manifest):
    # Independent read-only TLS samples during the root's real closed
    # maintenance. A shared generation marker on the two actual 503
    # responses is required; transient TCP failure cannot satisfy this.
    from app.enrollment_dual_release import DualAdmissionProof
    with ThreadPoolExecutor(max_workers=1) as pool:
        task=pool.submit(invoke,source,"runtime-dual-auto-reconcile")
        seen=False
        while not task.done():
            try:
                proof=DualAdmissionProof(p,art,old_manifest,setup.PANEL_UID,5)
                pair=[proof.edge_http(c["public_url"],"/") for c in p["candidates"]]
                if closed_pair(pair):
                    seen=True
            except (OSError,ValueError,TimeoutError):
                pass
            if not seen:time.sleep(0.10)
            else:break
        result=task.result()
    require(seen,"actual automatic global closed TLS maintenance")
    print("PASS dual automatic physical maintenance sample: both public origins503 at same actual TLS generation.",flush=True)
    return result


def transition(source,art,p,admin,c,verb,groups,expected,revision,previous,owner):
    if owner is not None:owner.renew_before_transition()
    rid=submit(admin,p,c,verb,expected,groups)
    if owner is not None:
        # The page queued only, so actual root renewal of the old applied
        # runtime must still work with the same epoch before reconcile.
        owner.renew_before_transition()
        previous=owner.state.copy()
    else:
        require(empty_head(runtime.DualDockerEdge(p,art),p["roles"]["panel"]["cid"])==previous["lease_generation"],
                "actual automatic initial queued remains empty")
    key,_=art.current("edge")
    updated=expected|{c["adapter_id"]:(expected[c["adapter_id"]][0]+1,
                "retired_closed" if verb=="retire" else "applied",groups)}
    active=bool(expected_binding_ids(p,updated))
    out=monitor_reconcile(source,p,art,art.get(key,p))
    require(out=={"state":"applied" if active else "retired_closed","processed":1,"private_active":True},
            "actual automatic exactly one applied proposal")
    check_receipt(rid,c,updated[c["adapter_id"]][0],groups,h,file_bytes)
    nxt=Observed(source,art,p,updated,revision,previous)
    if owner is not None:
        # Non-target candidate remains the exact reviewed desired binding,
        # but all present public routes receive a fresh global epoch.
        other=next(x for x in p["candidates"] if x["candidate_id"]!=c["candidate_id"])
        sid=other["service_id"]
        require(nxt.plan["bindings"].get(sid)==owner.plan["bindings"].get(sid),"actual automatic sibling binding preserved")
    nxt.keep()
    assert_view(admin,p,updated,receipt=(c["candidate_id"],rid))
    return updated,nxt


@contextmanager
def maintain_during_mfa(owner):
    # MFA can cross a 30s TOTP wait on a slow hosted runner. The only
    # background action is the real root normal outer-gated renewal. It is
    # joined before every proposal, transition or direct native operation;
    # no concurrently scheduled writer can enter a structural mutation.
    if owner is None:
        yield
        return
    owner.keep()
    done=Event()
    def maintain():
        while not done.wait(2):owner.keep()
    with ThreadPoolExecutor(max_workers=1) as pool:
        task=pool.submit(maintain)
        try:yield
        finally:
            done.set();task.result()
    owner.keep()


# Failure-only diagnostics: no substitute authorization, no native retry,
# no raw credentials/cookies/IDs/URLs, and no new success criteria.
def cookie_snapshot(driver):
    rows=driver.command("GET","/cookie")
    if not isinstance(rows,list):return None
    out={}
    for name in ("__Host-nasp_bridge","nas_panel_identity"):
        values=[row.get("value") for row in rows if isinstance(row,dict) and row.get("name")==name]
        if len(values)!=1:out[name]=("missing" if not values else "duplicate",None)
        elif isinstance(values[0],str) and 0<len(values[0])<=8192:
            # Local comparison only. Never return a digest to logs.
            out[name]=("single",hashlib.sha256(values[0].encode("utf-8")).digest())
        else:out[name]=("unknown",None)
    return out


def cookie_report(before,after,prior):
    answer={}
    for label,name in (("bridge","__Host-nasp_bridge"),("idp","nas_panel_identity")):
        previous=before.get(name,("unknown",None)) if before else ("unknown",None)
        current=after.get(name,("unknown",None)) if after else ("unknown",None)
        last=prior.get(name,("unknown",None)) if prior else ("unknown",None)
        answer[label+"_before"]=previous[0];answer[label+"_after"]=current[0]
        answer[label+"_changed_during"]=None if previous[1] is None or current[1] is None else previous[1]!=current[1]
        answer[label+"_changed_since_success"]=None if last[1] is None or current[1] is None else last[1]!=current[1]
    return answer


def safe_observation(fn):
    try:return fn()
    except Exception:return None


def broker_counts(raw):
    # Aggregate access-log status only. The exact private endpoint has no
    # credential/query data in these counts; nothing else in the raw
    # disposable container log, including IPs or other routes, is returned.
    pattern=rb'"HEAD /internal/browser-bridge/authorize HTTP/1\.[01]" ([1-5][0-9]{2})(?: |$)'
    out={"204":0,"401":0,"403":0,"429":0,"503":0,"other":0}
    for line in raw.splitlines():
        if found:=re.search(pattern,line):
            code=found[1].decode("ascii")
            out[code if code in out else "other"]+=1
    return out


def broker_window(owner,start,end):
    def iso(ns):
        return datetime.fromtimestamp(ns//10**9,timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")+"."+f"{ns%10**9:09d}Z"
    raw=setup.docker("logs","--since",iso(start),"--until",iso(end),"--tail","200",
                     owner.p["roles"]["panel"]["cid"],limit=131072,timeout=6,include_stderr=True)
    return broker_counts(raw)


REGISTRY_DIAGNOSTIC=r"""
const [panel,sid,revision,username,role,done]=arguments;
if(location.origin!==panel){done('wrong-origin');return;}
(async()=>{
 const opts={credentials:'same-origin',cache:'no-store',redirect:'error'};
 const me=await fetch('/api/auth/me',opts);
 if(me.status===401||me.status===403)return 'panel-session-refused';
 if(me.status!==200)return 'panel-session-unconfirmed';
 const data=await me.json().catch(()=>null);
 if(data?.authenticated!==true)return 'panel-session-refused';
 if(data.user?.username!==username||data.user?.role!==role)return 'panel-identity-mismatch';
 const r=await fetch('/api/services/'+sid,opts);
 if([403,404].includes(r.status))return 'registry-hidden';
 if(r.status!==200)return 'registry-unconfirmed';
 const s=(await r.json().catch(()=>null))?.service;
 if(s?.id!==sid||s?.sso_revision!==revision)return 'registry-mismatch';
 return s.browser_bridge===true&&s.url==='/bridge-launch/'+sid?'registry-advertised':'registry-not-advertised';
})().then(done,()=>done('registry-unconfirmed'));
"""


def registry_diagnostic(driver,owner,who,adapter):
    c=owner.roles[adapter];username,group=dual.SUBJECTS[who]
    driver.go(b.PANEL+"/api/auth/me")
    value=driver.script(REGISTRY_DIAGNOSTIC,[b.PANEL,c["service_id"],c["config_revision"],username,
                  "admin" if group==dual.ADMIN_GROUP else "member"],asynchronous=True)
    return value if type(value) is str and value in {"wrong-origin","panel-session-refused","panel-session-unconfirmed",
        "panel-identity-mismatch","registry-hidden","registry-unconfirmed","registry-mismatch",
        "registry-advertised","registry-not-advertised"} else "unclassified"


def current_lease_report(owner):
    value=owner.observed(owner.gate,active=bool(owner.plan["bindings"]),private_active=True)
    return {"epoch_matches":value.epoch==owner.epoch,"generation_matches":value.generation==owner.generation,
            "public_live":bool(value.epoch is not None and value.expires_at>time.time()),
            "private_live":value.private_deadline is not None and value.private_deadline>time.time(),
            "selected_worker_and_role_pin_checked":True}


def observed_native_probe(driver,owner,adapter,who,expected,previous,operation):
    # Both positive and known denial checks are still performed by the
    # exact existing business helper. Diagnostic sampling is optional and
    # does not authorize a request or change pass/fail conditions.
    key=(driver,adapter)
    before_cookie=safe_observation(lambda:cookie_snapshot(driver))
    before_count=safe_observation(lambda:owner.counter(adapter))
    start=time.time_ns()
    try:
        result=operation()
    except Exception:
        end=time.time_ns()
        after_cookie=safe_observation(lambda:cookie_snapshot(driver))
        after_count=safe_observation(lambda:owner.counter(adapter))
        aggregate=("unconfirmed" if type(before_count) is not int or type(after_count) is not int
                   else "increased" if after_count>before_count else "unchanged" if after_count==before_count else "decreased")
        # Concurrent legitimate traffic may advance actual counters/logs.
        # This is a bounded aggregate observation, never a marker witness.
        report={"actor":who if who in dual.SUBJECTS else "unknown",
                "adapter":adapter if adapter in ("webmusic","qbittorrent") else "unknown",
                "expected_status":expected if expected in (200,403,503) else "unknown",
                "public_native_counter_aggregate":aggregate,
                "broker_authorize_status_aggregate":safe_observation(lambda:broker_window(owner,start,end)),
                "source_cookie_flags":cookie_report(before_cookie,after_cookie,previous.get(key)),
                "actual_root_readback":safe_observation(lambda:current_lease_report(owner))}
        # Same browser's actual Panel identity/registry, after capturing
        # failure and cookie flags. No re-login/rebind/native API retry.
        report["same_browser_panel_registry"]=safe_observation(lambda:registry_diagnostic(driver,owner,who,adapter))
        print("Disposable dual automatic native failure classification: "+json.dumps(report,sort_keys=True),flush=True)
        raise
    if expected==200:
        snapshot=safe_observation(lambda:cookie_snapshot(driver))
        if snapshot is not None:previous[key]=snapshot
    return result


# Disposable full-stack regression. Use the logged-in admin's public Panel
# API, then check both original upstreams using the existing native sessions.
# No host fixtures or approvals are edited; no passwords or response bodies
# are returned from the browser.
DAILY_SERVICE_EDITS=r"""
const [origin,musicId,qbitId,musicEpoch,qbitEpoch,password,done]=arguments;
if(location.origin!==origin){done(false);return;}
(async()=>{
 const opts={credentials:'same-origin',cache:'no-store',redirect:'error'};
 const me=await fetch('/api/auth/me',opts);const u=(await me.json()).user;
 if(me.status!==200||!u?.id||u.role!=='admin')return false;
 const read=async id=>{
  const r=await fetch('/api/services/'+id,opts);if(!r.ok)return null;
  return (await r.json()).service;
 };
 const mutate=async(url,method,data)=>(await fetch(url,{...opts,method,
   headers:{'X-NAS-User-ID':u.id,'Content-Type':'application/json'},body:JSON.stringify(data)})).ok;
 const active=(s,id,rev)=>s?.id===id&&s.sso_revision===rev&&s.browser_bridge===true&&s.url==='/bridge-launch/'+id;
 let music=await read(musicId),qb=await read(qbitId);
 if(!active(music,musicId,musicEpoch)||!active(qb,qbitId,qbitEpoch)||qb.credential_mode!=='shared')return false;
 const musicRev=music.config_revision,qbitRev=qb.config_revision,name=music.name+' (fixture rename)';
 if(!await mutate('/api/services/'+musicId,'PATCH',{revision:musicRev,name}))return false;
 music=await read(musicId);
 if(!active(music,musicId,musicEpoch)||music.name!==name||!(music.config_revision>musicRev))return false;
 const newRev=music.config_revision;
 if(!await mutate('/api/services/'+musicId,'PATCH',{revision:newRev,name}))return false;
 if(!await mutate('/api/services/'+qbitId+'/credentials','PUT',{revision:qb.revision,
     credentials:{username:'fixture-admin',password}}))return false;
 music=await read(musicId);qb=await read(qbitId);
 return active(music,musicId,musicEpoch)&&music.config_revision===newRev&&active(qb,qbitId,qbitEpoch)&&
     qb.config_revision>qbitRev&&qb.credentials_configured===true;
})().then(done,()=>done(false));
"""

class People:
    def __init__(self,browser,proxy,ca,process_as,p,passwords):
        self.browser,self.proxy,self.ca,self.flow=browser,proxy,ca,process_as
        self.accounts={};self.period={};self.sequence=0;self.last_native_cookie={}
        native=manual.create_music_accounts(p["candidates"][0]["role"])
        for who,(name,_) in dual.SUBJECTS.items():
            raw=setup.docker("exec",p["roles"]["authelia"]["cid"],"authelia","storage","user","totp","generate",
                             name,"--config","/run/nas-managed/current/configuration.json")
            self.accounts[who]=b.Account(passwords[who],chrome.totp_config(raw.decode()),*native.get(who,(None,"")))

    def login(self,stack,who,owner=None):
        self.sequence+=1;path=self.browser/("dual-auto-"+str(self.sequence)+"-"+who)
        path.mkdir(mode=0o700)
        with maintain_during_mfa(owner):
            if who in self.period:
                delay=(self.period[who]+1)*30-time.time()+0.5
                if delay>0:
                    require(delay<=30.5,"actual automatic MFA period")
                    time.sleep(delay)
            driver=stack.enter_context(chrome.browser(path,self.proxy,self.ca,business=True,dual=True,process_as=self.flow))
            account=self.accounts[who];subject=dual.SUBJECTS[who]
            chrome.verify_login(driver,account.password,account.totp,"admin" if subject[1]==dual.ADMIN_GROUP else "member",
                                fixture_identity=subject)
            self.period[who]=int(time.time())//30
        print("PASS dual automatic actual MFA/OIDC "+who,flush=True)
        return driver

    def music(self,driver,who,owner,*,bind=False):
        c=owner.roles["webmusic"];sid=c["service_id"];account=self.accounts[who]
        owner.keep();b.expect_registry(driver,sid,c["config_revision"],True)
        if bind:
            owner.keep();b.bind(driver,sid,who,account)
            owner.keep();b.open_bound(driver,owner.harness("webmusic"))
        else:
            owner.keep();driver.go(b.PANEL+"/bridge-launch/"+sid)
            chrome.wait_for(driver,b.ORIGIN_PATH,[b.APP,"/"],"bound account auto-entry",35)
            owner.keep();b.check_root(driver,owner.harness("webmusic"))
        owner.keep();self.probe_music(driver,who,owner)

    def qbit(self,driver,who,owner,password,*,bind=False):
        c=owner.roles["qbittorrent"];sid=c["service_id"]
        owner.keep();b.expect_registry(driver,sid,c["config_revision"],True)
        if bind:
            owner.keep();manual.qbit_bind(driver,sid,password)
            owner.keep();b.click(driver,"自动登录打开")
        else:
            owner.keep();driver.go(b.PANEL+"/bridge-launch/"+sid)
        chrome.wait_for(driver,b.ORIGIN_PATH,[manual.QB,"/"],"bound account auto-entry",35)
        owner.keep();manual.qbit_root(driver,owner.harness("qbittorrent"))
        owner.keep();self.probe_qbit(driver,who,owner)

    def probe_music(self,driver,who,owner,*,expected=200):
        return observed_native_probe(driver,owner,"webmusic",who,expected,self.last_native_cookie,
            lambda:b.probe(driver,owner.harness("webmusic"),who,self.accounts[who],closed=expected==503,denied=expected==403))

    def probe_qbit(self,driver,who,owner,*,expected=200):
        return observed_native_probe(driver,owner,"qbittorrent",who,expected,self.last_native_cookie,
            lambda:manual.qbit_probe(driver,owner.harness("qbittorrent"),expected))

    def old_music(self,driver,who,owner,*,closed=False):
        owner.keep();self.probe_music(driver,who,owner,expected=503 if closed else 403)

    def old_qbit(self,driver,who,owner,*,closed=False):
        owner.keep();self.probe_qbit(driver,who,owner,expected=503 if closed else 403)


def stopped_ledger(con,owner,state,raw):
    """Read actual durable root records; history is not current admission."""
    from app import enrollment_dual_auto as automatic,enrollment_release as release
    p=owner.p;plan=owner.plan;m=owner.m
    desired=[{"candidate_id":c["candidate_id"],"revision":state[c["adapter_id"]][0],
              "state":"retired","groups":[]} for c in p["candidates"]]
    require(not plan["bindings"] and all(v[1]=="retired_closed" and not v[2] for v in state.values()) and
            con.execute("SELECT policy,generation FROM authority").fetchall()==[(h.data(p),plan["generation"])] and
            automatic._desired(con,p)==desired,"actual automatic stopped desired lineage")
    scope=automatic._row(con,automatic.SCOPE)
    job=automatic._job(con,p)
    require(type(scope) is dict and scope["enabled"] is False and scope["private_approved"] is True and
            scope["policy_sha256"]==h.digest(p) and type(job) is dict and job["phase"]=="retired_closed" and
            job["desired"]==desired and job["generation"]==plan["generation"] and job["plan_sha256"]==h.digest(plan) and
            job["runtime_key"]==m["key"] and job["epoch"] is None and job["private_active"] is True,
            "actual automatic stopped scope and historical job")
    # The prior terminal job recorded successful independent private
    # admission. Only the separate current private scope/head can show
    # that it is now actually disabled. A stale renew must not turn a
    # known explicit disabled stop into an ambiguous/uncertain operation.
    native=private.scope(con)
    require(type(native) is dict and native["phase"]=="disabled" and native["policy_sha256"]==h.digest(p) and
            native["desired_generation"]==plan["generation"] and native["plan_sha256"]==h.digest(plan) and
            native["runtime_key"]==m["key"] and native["manifest_sha256"]==h.digest(m) and
            native["runtime_pin"]==owner.pin and release.block(con) is None,"actual automatic stopped private and public authority")
    head=h.decode(raw)
    require(head["schema"]==2 and head["deployment"]==p["deployment"] and head["services"]=={} and
            head["generation"]==owner.last.generation and
            con.execute("SELECT singleton,deployment,generation,desired_generation,digest,state FROM active_lease_ledger").fetchall()==
            [(1,p["deployment"],head["generation"],plan["generation"],hashlib.sha256(raw).hexdigest(),"withdrawn")],
            "actual automatic stopped empty-head ledger")


def verify_stopped_ledger(owner,state):
    from app import enrollment_release as release
    db=setup.STATE/"authority.sqlite"
    st=db.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o600,
            "actual automatic stopped root database")
    raw=file_bytes(setup.ACTIVE/"active.json",0,0o644,32768)
    require(not os.path.lexists(private.CURRENT) and not os.path.lexists(release.CURRENT) and
            file_bytes(setup.STATE/"desired.json",0,0o600,1048576)==h.data(owner.plan),
            "actual automatic stopped current cursors")
    # Query-only mode and one read transaction; do not acquire a writable
    # Host.db handle or change any ledger, selector, gate or worker.
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=2)) as con:
        con.execute("PRAGMA query_only=ON");con.execute("PRAGMA trusted_schema=OFF");con.execute("BEGIN")
        stopped_ledger(con,owner,state,raw)
    require(raw==file_bytes(setup.ACTIVE/"active.json",0,0o644,32768),"actual automatic stopped head unchanged")
    check_projection(owner.p,{k:(v[0],"disabled",v[2]) for k,v in state.items()},None)


def run(source,art,p,base,seed,held,browser,ca,proxy_ip,passwords,qbit_password,process_as):
    c,q=p["candidates"];m_sid=c["service_id"];q_sid=q["service_id"]
    state={"webmusic":(0,"ready",[]),"qbittorrent":(0,"ready",[])}
    enabled=False;stopped=False;owner=None;stage="root-reviewed opt-in"
    try:
        require(art.current("edge")== (seed["key"],"hold") and art.current("idp")== (seed["key"],"idp") and
                art.plan(seed["key"],p)["generation"]==0,"actual automatic pristine hold")
        require(invoke(source,"runtime-dual-auto-enable",base,"--maintenance","--enable-private")==
                {"state":"dual_automatic_ready","active":False,"private_approved":True,
                 "maintenance_scope":"all_managed_routes"},"actual automatic explicit enable")
        enabled=True;check_projection(p,state,None)
        people=People(browser,proxy_ip+":443",ca,process_as,p,passwords)
        with ExitStack() as management:
            admin=people.login(management,"admin_a")
            assert_view(admin,p,state)
            stage="music create from actual administrator screen"
            state,owner=transition(source,art,p,admin,c,"create",c["allowed_groups"],state,1,held,None)
            with ExitStack() as initial:
                a=people.login(initial,"a",owner);people.music(a,"a",owner,bind=True)
                bb=people.login(initial,"b",owner);people.music(bb,"b",owner,bind=True)
                # An ordinary real Panel/browser identity cannot submit
                # an otherwise syntactically valid root-approved proposal.
                owner.keep();bb.go(b.PANEL+"/#services")
                require(bb.script(MEMBER_REFUSAL,[b.PANEL,{"candidate_id":q["candidate_id"],
                    "expected_revision":0,"verb":"create","groups":q["allowed_groups"]}],asynchronous=True) is True,
                    "actual automatic member proposal refusal")
                owner.keep();bb.go(b.APP+"/api/me")
                chrome.wait_for(bb,b.ORIGIN_PATH,[b.APP,"/api/me"],"native launch",15)
                owner.keep();people.probe_music(bb,"b",owner)
                owner.keep();people.probe_music(a,"a",owner)
                stage="qBit create fresh global epoch"
                state,owner=transition(source,art,p,admin,q,"create",q["allowed_groups"],state,2,owner.state,owner)
                people.old_music(a,"a",owner);people.old_music(bb,"b",owner)
                print("PASS dual automatic second create: music native A/B old capabilities revoked although music desired binding unchanged.",flush=True)

            with ExitStack() as both:
                a=people.login(both,"a",owner);people.music(a,"a",owner)
                x=people.login(both,"admin_a",owner);people.qbit(x,"admin_a",owner,qbit_password,bind=True)
                y=people.login(both,"admin_b",owner);people.qbit(y,"admin_b",owner,qbit_password,bind=True)
                owner.keep();people.probe_qbit(x,"admin_a",owner)
                owner.keep();people.probe_music(a,"a",owner)
                print("PASS dual automatic both original HTML/API sessions: music A and independently bound shared-instance qBit admins X/Y.",flush=True)
                stage="daily registry edits preserve both authorized native sessions across host renewal"
                owner.keep();admin.go(b.PANEL+"/#services")
                require(admin.script(DAILY_SERVICE_EDITS,[b.PANEL,c["service_id"],q["service_id"],
                    c["config_revision"],q["config_revision"],qbit_password],asynchronous=True) is True,
                    "actual daily service edits with scoped login epochs")
                owner.renew()  # Independent root/runtime proof; must retain the active epoch.
                owner.keep();people.probe_music(a,"a",owner)
                owner.keep();people.probe_qbit(x,"admin_a",owner)
                owner.keep();people.probe_qbit(y,"admin_b",owner)
                print("PASS daily UI API edits, automatic root renewal, and unchanged native music/qBit sessions.",flush=True)
                stage="music groups narrow from actual administrator screen"
                narrowed=sorted([dual.ADMIN_GROUP,dual.MUSIC_GROUPS[0]])
                state,owner=transition(source,art,p,admin,c,"update",narrowed,state,3,owner.state,owner)
                people.old_music(a,"a",owner);people.old_qbit(x,"admin_a",owner);people.old_qbit(y,"admin_b",owner)
                print("PASS dual automatic group change burns prior music AND qBit capabilities.",flush=True)

            with ExitStack() as narrowed_sessions:
                a=people.login(narrowed_sessions,"a",owner);people.music(a,"a",owner)
                bb=people.login(narrowed_sessions,"b",owner)
                owner.keep();music_excluded(bb,owner.harness("webmusic"),m_sid,"b",people.accounts["b"],
                                           narrowed=True,revision=c["config_revision"])
                owner.keep();bb.go(b.PANEL+"/#services")
                owner.keep();b.expect_registry(bb,q_sid,q["config_revision"],False)
                owner.keep();manual.denied_launch(bb,owner,"qbittorrent",q_sid)
                y=people.login(narrowed_sessions,"admin_b",owner);people.qbit(y,"admin_b",owner,qbit_password)
                print("PASS dual automatic updated groups: fresh MFA A enters without rebinding, B's actual registry/start/bind and native paths denied, qBit Y enters existing binding.",flush=True)
                stage="qBit retirement from actual administrator screen"
                state,owner=transition(source,art,p,admin,q,"retire",[],state,4,owner.state,owner)
                people.old_qbit(y,"admin_b",owner,closed=True);people.old_music(a,"a",owner)
                print("PASS dual automatic qBit retirement: its actual native route503, remaining music old capability revoked.",flush=True)

            with ExitStack() as remaining:
                a=people.login(remaining,"a",owner);people.music(a,"a",owner)
                stage="music retirement from actual administrator screen"
                state,owner=transition(source,art,p,admin,c,"retire",[],state,5,owner.state,owner)
                people.old_music(a,"a",owner,closed=True)
                # Both original applications still exist; no public lease,
                # actual independent private connector is admitted and can
                # renew via the sole normal automatic outer-gated command.
                require(panel_probe(owner.engine,"/api/version")=="native-version" and
                        panel_probe(owner.engine,"/api/me")=="native-anonymous","actual automatic retained private collector")
                if owner.last.private_deadline-55>=int(time.time()):time.sleep(1.1)
                owner.renew()
                require(panel_probe(owner.engine,"/api/version")=="native-version" and
                        panel_probe(owner.engine,"/api/me")=="native-anonymous","actual automatic private-only renew")
                print("PASS dual automatic both retired: actual empty public lease, private original data read and independent renewal remain.",flush=True)

                stage="music re-enrollment from actual administrator screen"
                # Start from two physically closed public origins, not a grant
                # or preloaded session. Revise the reviewed groups explicitly.
                state,owner=transition(source,art,p,admin,c,"reenroll",c["allowed_groups"],state,6,owner.state,owner)
                people.old_music(a,"a",owner)
                fresh=people.login(remaining,"a",owner);people.music(fresh,"a",owner)
                # Same user and same original upstream binding, but old
                # browser remains denied while the new epoch reaches /api/me.
                people.old_music(a,"a",owner)
                stage="music retires again after successful native re-entry"
                state,owner=transition(source,art,p,admin,c,"retire",[],state,7,owner.state,owner)
                people.old_music(fresh,"a",owner,closed=True)
                print("PASS dual automatic page re-enrollment: fresh music admission, previous capability denied, then both public routes retired again.",flush=True)

            stage="actual automatic explicit stop and disabled renewal"
            require(invoke(source,"runtime-dual-auto-stop")==
                    {"state":"dual_withdrawn","physical_gate":"closed","private_revoked":True},
                    "actual automatic final stop")
            stopped=True
            owner.last=owner.observed("closed",active=False,private_active=False)
            require(owner.last.generation>owner.generation and panel_probe(owner.engine,"/api/me")=="gate-closed",
                    "actual automatic full stop")
            verify_stopped_ledger(owner,state)
            stopped_generation=owner.last.generation
            invoke(source,"runtime-dual-renew",refused=True)
            # A rejected stale scheduling tick may advance the actual empty
            # head only; it must preserve known explicit disabled state.
            # If the root prove-closed guard refuses after this, fail rather
            # than bypassing that guard or silently repeating withdrawal.
            owner.last=owner.observed("closed",active=False,private_active=False)
            require(owner.last.generation>stopped_generation,"actual automatic refused renewal advances empty head")
            verify_stopped_ledger(owner,state)
            stage="actual automatic final production closed proof"
            key,var=art.current("edge")
            require(var=="target","actual automatic final selected target")
            final=prove_closed(source,dual,runtime,art,p,key,var,owner.plan)
            require(final["anchors"]==held["anchors"] and final["worker"]==owner.state["worker"] and
                    final["idp"]==owner.state["idp"] and final["lease_generation"]==owner.last.generation,
                    "actual automatic final original native roles unchanged")
            verify_stopped_ledger(owner,state)
            print("PASS dual automatic explicit stop: verified disabled renewal, both routes503 and private closed; same original app and Panel processes.",flush=True)
    except Exception as exc:
        # Stage labels above are fixed; the existing manual browser
        # classifier refuses to print raw native/browser/credential content.
        print("Disposable dual automatic fixture refusal at "+stage+" ("+public_failure(exc)+")",flush=True)
        raise
    finally:
        if enabled and not stopped:
            require(invoke(source,"runtime-dual-auto-stop")==
                    {"state":"dual_withdrawn","physical_gate":"closed","private_revoked":True},
                    "actual automatic failure stop")
    print("Disposable dual automatic actual page/native acceptance complete; not a real household deployment.",flush=True)


_SAFE_FAILURES={
"actual automatic fixture guard","actual automatic reviewed opt-in","actual automatic refusal test",
"actual automatic action","actual disabled automatic renewal refusal","actual automatic CLI refused",
"actual automatic CLI result","actual automatic paired root projection","actual automatic selected target",
"actual automatic selected plan","actual automatic global new epoch","actual automatic shared maintenance",
"actual automatic stable selected worker","actual automatic exact roles","actual automatic renewal retains epoch",
"actual automatic private-only renewal","actual automatic renewal result","actual automatic live deadline",
"actual automatic administrator readback","actual automatic page candidates","actual automatic page runtime projection",
"actual automatic page receipt retained as staged","actual automatic UI authorized group selection","actual automatic UI action",
"actual automatic retire confirmation scope","actual automatic re-enrollment confirmation scope","actual automatic nonroot queue readback","actual automatic exact typed page proposal",
"actual automatic queue has not applied","actual automatic global closed TLS maintenance","actual automatic initial queued remains empty",
"actual automatic exactly one applied proposal","actual automatic sibling binding preserved","actual automatic MFA period",
"actual automatic pristine hold","actual automatic explicit enable","actual automatic member proposal refusal","actual automatic retained private collector",
"actual automatic private-only renew","actual automatic final stop","actual automatic full stop",
"actual automatic final selected target","actual automatic final original native roles unchanged","actual automatic failure stop",
"actual automatic stopped desired lineage","actual automatic stopped scope and historical job",
"actual automatic stopped private and public authority","actual automatic stopped empty-head ledger",
"actual automatic stopped root database","actual automatic stopped current cursors","actual automatic stopped head unchanged",
"actual automatic refused renewal advances empty head",
}


def public_failure(exc):
    browser_steps={"dual automatic enrollment screen","dual automatic global maintenance notice",
                   "dual automatic refresh action","dual automatic current rendered rows",
                   "dual automatic enrollment action","dual automatic actual 202 queued UI notice"}
    if type(exc) is chrome.SmokeError and len(exc.args)==1 and type(exc.args[0]) is str and exc.args[0] in browser_steps:
        return "browser:"+exc.args[0]
    if type(exc) is Failure and len(exc.args)==1 and type(exc.args[0]) is str and exc.args[0] in _SAFE_FAILURES:
        return exc.args[0]
    return manual.public_failure(exc)
