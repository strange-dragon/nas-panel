"""Opt-in real Authelia + HAProxy/Lua bridge contract on loopback only.

Runs a real Authelia one-factor portal, actual signed OIDC flow through a
local TLS gateway and real qBittorrent native Basic WebUI. Production MFA and
real browser remain separate gates. All accounts are disposable.
No deployment changes, external service traffic or production credentials.

Set NAS_TEST_AUTHELIA, NAS_TEST_HAPROXY, NAS_TEST_AUTH_LUA and
NAS_TEST_LUA_HTTP_PATH to verified local executables/modules. The operator
may need LUA_PATH / LUA_CPATH / LD_LIBRARY_PATH for portable packages.
"""
from __future__ import annotations

import asyncio
import base64,hashlib
from urllib.parse import urlsplit,parse_qs
import atexit
import json
import re
from http.cookies import SimpleCookie
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI,Request
from fastapi.responses import JSONResponse,Response

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"server"))
from app import auth,config
from app.integrations import browser_session,store
from app.integrations.bridge_http import create_private_bridge_router,COOKIE
from app.integrations.bridge_proxy_plan import build_preview
from app.integrations.bridge_coordinator import BridgeCoordinator
from app.integrations.bridge_gateway import BridgeGateway

PANEL="https://panel.bridge.test"
APP="https://qb.bridge.test"
ISSUER="https://auth.bridge.test"
SECRET="isolated-fixture-gateway-key-not-for-production"
QPASSWORD="fixture-qbittorrent-synthetic-secret"

def port()->int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));return sock.getsockname()[1]

def require_file(env:str)->str:
    path=Path(os.environ.get(env,""))
    if not path.is_file():
        raise RuntimeError(f"missing explicit fixture input {env}")
    return str(path.resolve())

WM_PORT=None
class ExactFixtureUpstream(httpx.AsyncBaseTransport):
    def __init__(self):
        self.inner=httpx.AsyncHTTPTransport(trust_env=False)
    async def handle_async_request(self,request):
        assert request.url.scheme=="https" and request.url.host=="fixture-upstream.invalid" and WM_PORT
        headers=dict(request.headers);headers["host"]=f"127.0.0.1:{WM_PORT}"
        # Exact test-origin rewrite for loopback; production transport unchanged.
        for key in ("origin","referer"):
            if key in headers:
                assert headers[key].startswith("https://fixture-upstream.invalid")
                headers[key]=headers[key].replace("https://fixture-upstream.invalid",f"http://127.0.0.1:{WM_PORT}",1)
        local=httpx.Request(request.method,request.url.copy_with(scheme="http",host="127.0.0.1",port=WM_PORT),
                            headers=headers,stream=request.stream,extensions=request.extensions)
        return await self.inner.handle_async_request(local)
    async def aclose(self):await self.inner.aclose()

async def synthetic_client(*args,**kwargs):
    assert args==("https://fixture-upstream.invalid",)
    return httpx.AsyncClient(transport=ExactFixtureUpstream(),trust_env=False,follow_redirects=False,timeout=12)

def run():
    binary=require_file("NAS_TEST_HAPROXY");lua=require_file("NAS_TEST_AUTH_LUA")
    authelia_bin=require_file("NAS_TEST_AUTHELIA")
    qbit_bin=require_file("NAS_TEST_QBIT")
    lua_path=os.environ.get("NAS_TEST_LUA_HTTP_PATH","")
    if not lua_path or any(c in lua_path+lua for c in "\n\r"):
        raise RuntimeError("missing/invalid explicit Lua module path")
    with tempfile.TemporaryDirectory(prefix="nas-bridge-native-") as tmp, patch.multiple(config,
          AUTH_DB_PATH=Path(tmp)/"auth.db",SESSION_SECRET="s"*40,SERVICE_ENCRYPTION_KEY="b"*40,
          OIDC_ISSUER_URL=ISSUER,PANEL_PUBLIC_ORIGIN=PANEL, OIDC_CLIENT_ID="nas-panel-fixture",
          OIDC_CLIENT_SECRET="fixture-client-secret-only-1234567890", OIDC_REDIRECT_URI=PANEL+"/api/auth/callback",
          OIDC_DISCOVERY_URL="",OIDC_SCOPES=["openid","profile","email","groups"],OIDC_POST_LOGOUT_REDIRECT_URI=PANEL,
          SESSION_COOKIE_SECURE=True,OIDC_ADMIN_GROUPS=["home"]), patch.object(browser_session,"upstream_client",side_effect=synthetic_client):
        auth.initialize_store();store.initialize_store()
        global WM_PORT
        WM_PORT=port()
        wmroot=Path(tmp)/"qbit";wmroot.mkdir()
        for name in ("home","cache","data","config","downloads"): (wmroot/name).mkdir()
        qc=wmroot/"config/qBittorrent";qc.mkdir()
        salt=os.urandom(16);digest=hashlib.pbkdf2_hmac("sha512",QPASSWORD.encode(),salt,100000,64)
        encoded=base64.b64encode(salt).decode()+":"+base64.b64encode(digest).decode()
        (qc/"qBittorrent.conf").write_text("\n".join([
            "[BitTorrent]",r"Session\DHTEnabled=false",r"Session\LSDEnabled=false",r"Session\PeXEnabled=false",
            r"Session\InterfaceName=lo",r"Session\InterfaceAddress=127.0.0.1",r"Session\UseUPnP=false",
            r"Session\DefaultSavePath="+str(wmroot/"downloads"),"[Preferences]",r"Connection\UPnP=false",
            r"WebUI\Address=127.0.0.1",r"WebUI\Enabled=true",rf"WebUI\Port={WM_PORT}",r"WebUI\Username=fixture-admin",
            r"WebUI\Password_PBKDF2=@ByteArray("+encoded+")",r"WebUI\LocalHostAuth=true",
            r"WebUI\AuthSubnetWhitelistEnabled=false",r"WebUI\UseUPnP=false",r'WebUI\ServerDomains="127.0.0.1;qb.bridge.test"',
            r"WebUI\CSRFProtection=true",r"WebUI\HostHeaderValidation=true",""]))
        wmlog=open(wmroot/"server.log","w+")
        wmenv={**os.environ,"HOME":str(wmroot/"home"),"XDG_CONFIG_HOME":str(wmroot/"config"),
               "XDG_CACHE_HOME":str(wmroot/"cache"),"XDG_DATA_HOME":str(wmroot/"data")}
        wmproc=subprocess.Popen([qbit_bin,"--confirm-legal-notice",f"--webui-port={WM_PORT}",f"--torrenting-port={port()}"],
                                env=wmenv,cwd=wmroot,stdout=wmlog,stderr=wmlog)
        def stop_wm():
            if wmproc.poll() is None:
                wmproc.terminate()
                try:wmproc.wait(5)
                except subprocess.TimeoutExpired:wmproc.kill();wmproc.wait()
            wmlog.close()
        atexit.register(stop_wm)
        wm_base=f"http://127.0.0.1:{WM_PORT}"
        with httpx.Client(trust_env=False,timeout=5) as wc:
            until=time.monotonic()+25;ready=False
            while time.monotonic()<until and wmproc.poll() is None:
                try:
                    if wc.get(wm_base+"/api/v2/app/version",headers={"Referer":wm_base+"/"}).status_code in (401,403):
                        ready=True;break
                except httpx.HTTPError:pass
                time.sleep(.2)
            assert ready,"actual qBittorrent bootstrap not ready or authentication bypassed"
        svc=store.create_service({"name":"fixture","adapter_id":"qbittorrent","base_url":"https://fixture-upstream.invalid",
                   "public_url":APP,"visibility":"admin"},"fixture-admin")
        IDP="synthetic-authelia-fixture-cookie"
        fixture=FastAPI()
        gateway=BridgeGateway(coordinator=BridgeCoordinator(qbit_versions={svc["id"]:"v5.3.1"}))
        fixture.include_router(create_private_bridge_router(secret=SECRET,trusted_networks=["127.0.0.1/32"],
            enabled_services={svc["id"]:svc["revision"]},gateway=gateway))

        fixture_port,proxy_port,auth_port=port(),port(),port()
        key=Path(tmp)/"oidc-key.pem"
        subprocess.run(["openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048","-out",str(key)],
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=True)
        cert=Path(tmp)/"tls.crt"; tlskey=Path(tmp)/"tls.key"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=auth.bridge.test",
                        "-addext","subjectAltName=DNS:auth.bridge.test,DNS:panel.bridge.test,DNS:qb.bridge.test,IP:127.0.0.1",
                        "-keyout",str(tlskey),"-out",str(cert)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=True)
        pem=Path(tmp)/"tls.pem";pem.write_bytes(cert.read_bytes()+tlskey.read_bytes())
        client_hashed=subprocess.run([authelia_bin,"crypto","hash","generate","argon2","--password",config.OIDC_CLIENT_SECRET,
            "--no-confirm","--profile","low-memory"],capture_output=True,text=True,timeout=60,check=True)
        client_digest=re.search(r"\$argon2id\$[^\s]+",client_hashed.stdout).group()
        auth_config=Path(tmp)/"authelia.json"
        auth_users=Path(tmp)/"users.json"
        password="fixture-authelia-password"
        hashed=subprocess.run([authelia_bin,"crypto","hash","generate","argon2","--password",password,
            "--no-confirm","--profile","low-memory"],capture_output=True,text=True,timeout=60,check=True)
        digest=re.search(r"\$argon2id\$[^\s]+",hashed.stdout).group()
        auth_users.write_text(json.dumps({"users":{
           "fixture-alice":{"displayname":"Fixture Alice","password":digest,"email":"alice@bridge.test","groups":["home"]},
           "fixture-bob":{"displayname":"Fixture Bob","password":digest,"email":"bob@bridge.test","groups":["home"]}}}))
        auth_config.write_text(json.dumps({
           "server":{"address":f"tcp://127.0.0.1:{auth_port}/"},
           "log":{"level":"info","format":"json"},
           "authentication_backend":{"password_reset":{"disable":True},"file":{"path":str(auth_users)}},
           "access_control":{"default_policy":"deny","rules":[{"domain":["panel.bridge.test","qb.bridge.test"],"policy":"one_factor"}]},
           "session":{"secret":"s"*64,"cookies":[{"name":"nas_panel_identity","domain":"bridge.test",
              "authelia_url":ISSUER,"default_redirection_url":PANEL}]},
           "identity_validation":{"reset_password":{"jwt_secret":"j"*64}},
           "storage":{"encryption_key":"e"*64,"local":{"path":str(Path(tmp)/"authelia.db")}},
           "notifier":{"filesystem":{"filename":str(Path(tmp)/"notification.txt")}},
           "identity_providers":{"oidc":{"hmac_secret":"h"*64,
              "jwks":[{"key_id":"fixture-key","algorithm":"RS256","use":"sig","key":key.read_text()}],
              "clients":[{"client_id":config.OIDC_CLIENT_ID,"client_name":"NAS fixture","client_secret":client_digest,
                 "public":False,"redirect_uris":[config.OIDC_REDIRECT_URI],"scopes":config.OIDC_SCOPES,
                 "grant_types":["authorization_code"],"response_types":["code"],"authorization_policy":"one_factor",
                 "consent_mode":"implicit","require_pkce":True,"pkce_challenge_method":"S256",
                 "token_endpoint_auth_method":"client_secret_basic","id_token_signed_response_alg":"RS256"}]}}
        }))
        validated=subprocess.run([authelia_bin,"config","validate","--config",str(auth_config)],
            capture_output=True,text=True,timeout=20)
        if validated.returncode:
            raise RuntimeError("Authelia config invalid: "+validated.stderr[-1000:]+validated.stdout[-1000:])
        auth_log=open(Path(tmp)/"authelia.log","w+")
        authproc=subprocess.Popen([authelia_bin,"--config",str(auth_config)],stdout=auth_log,stderr=auth_log)
        def stop_auth():
            if authproc.poll() is None:
                authproc.terminate()
                try: authproc.wait(5)
                except subprocess.TimeoutExpired: authproc.kill();authproc.wait()
            auth_log.close()
        atexit.register(stop_auth)
        server=uvicorn.Server(uvicorn.Config(fixture,host="127.0.0.1",port=fixture_port,
                  log_level="error",access_log=False,proxy_headers=False))
        thread=threading.Thread(target=server.run,daemon=True);thread.start()
        deadline=time.monotonic()+10
        while not server.started and time.monotonic()<deadline: time.sleep(.05)
        if not server.started: raise RuntimeError("fixture startup failed")
        plan=build_preview(svc,PANEL,authelia_backend="be_auth",broker_backend="be_broker",app_backend="be_app")
        cfg=Path(tmp)/"haproxy.cfg"
        cfg.write_text("\n".join([
            "global",f"    lua-prepend-path {lua_path}",f"    lua-load {lua}",
            "defaults","    mode http","    timeout connect 2s","    timeout client 30s","    timeout server 30s",
            "frontend isolated_bridge",f"    bind 127.0.0.1:{proxy_port} ssl crt {pem}",
            "    acl idp_host hdr(host) -i auth.bridge.test",
            "    http-request set-header X-Forwarded-For %[src] if idp_host",
            "    http-request set-header X-Forwarded-Proto https if idp_host",
            "    http-request set-header X-Forwarded-Host %[req.hdr(Host)] if idp_host",
            "    http-request set-header X-Forwarded-Method %[method] if idp_host",
            "    http-request set-header X-Forwarded-URI %[url] if idp_host",
            *["    "+line for line in plan["frontend_rules"]],
            "    use_backend be_auth if idp_host",
            "    default_backend be_deny",
            "backend be_deny","    http-request deny",
            "backend be_auth",f"    server s 127.0.0.1:{auth_port}",
            "backend be_broker",f"    server s 127.0.0.1:{fixture_port}",
            "backend be_app",*["    "+line for line in plan["business_backend_response_rules"]],
            f"    server s 127.0.0.1:{WM_PORT}",""
        ]))
        env={**os.environ,"NASP_BRIDGE_GATEWAY_SECRET":SECRET}
        proc=None
        try:
            check=subprocess.run([binary,"-c","-f",str(cfg)],env=env,capture_output=True,text=True,timeout=15)
            if check.returncode:
                print("HAProxy native config validation failed:",check.stderr[:1500]);raise RuntimeError("config invalid")
            proc=subprocess.Popen([binary,"-db","-f",str(cfg)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            with httpx.Client(base_url=f"https://127.0.0.1:{proxy_port}",trust_env=False,timeout=25,follow_redirects=False,verify=str(cert)) as c:
                until=time.monotonic()+10
                while time.monotonic()<until:
                    try:c.get("/",headers={"Host":"unknown.test"});break
                    except httpx.HTTPError:time.sleep(.05)
                else: raise RuntimeError("proxy startup failed")
                until=time.monotonic()+15
                while time.monotonic()<until:
                    ready=c.get("/api/health",headers={"Host":"auth.bridge.test"})
                    if ready.status_code==200: break
                    time.sleep(.1)
                else:
                    auth_log.seek(0)
                    raise RuntimeError("Authelia startup failed: "+auth_log.read()[-2000:])
                def login_as(username):
                    login=c.post("/api/firstfactor",headers={"Host":"auth.bridge.test","Origin":ISSUER,
                        "Referer":ISSUER+"/"},json={"username":username,"password":password,
                        "keepMeLoggedIn":False,"targetURL":PANEL})
                    if login.status_code!=200:
                        auth_log.seek(0)
                        raise RuntimeError(f"real Authelia login {login.status_code}: "+auth_log.read()[-2000:])
                    actual=SimpleCookie()
                    for header in login.headers.get_list("set-cookie"):actual.load(header)
                    return actual["nas_panel_identity"].value
                IDP=login_as("fixture-alice")
                OTHER=login_as("fixture-bob")
                assert IDP and OTHER and IDP!=OTHER
                print("PASS: actual Authelia first-factor login cookie")
                actual_async=httpx.AsyncClient
                class FixtureTLSOrigin(httpx.AsyncBaseTransport):
                    def __init__(self):
                        self.inner=httpx.AsyncHTTPTransport(verify=str(cert),trust_env=False)
                    async def handle_async_request(self,request):
                        assert request.url.scheme=="https" and request.url.host=="auth.bridge.test"
                        headers=dict(request.headers);headers["host"]="auth.bridge.test"
                        local=httpx.Request(request.method,request.url.copy_with(host="127.0.0.1",port=proxy_port),
                            headers=headers,stream=request.stream,extensions=request.extensions)
                        result=await self.inner.handle_async_request(local)
                        return result
                    async def aclose(self): await self.inner.aclose()
                def fixture_client(*a,**kw):
                    return actual_async(*a,**kw,transport=FixtureTLSOrigin(),trust_env=False)
                async def oidc_login():
                    with patch.object(auth.httpx,"AsyncClient",side_effect=fixture_client):
                        target,state=await auth.begin_login("/")
                        parsed=urlsplit(target)
                        assert parsed.netloc=="auth.bridge.test"
                        response=c.get(parsed.path+"?"+parsed.query,headers={"Host":"auth.bridge.test",
                            "Cookie":f"nas_panel_identity={IDP}"})
                        assert response.status_code in (302,303),("authorize",response.status_code)
                        redirect=urlsplit(response.headers["location"])
                        assert redirect.scheme=="https" and redirect.netloc=="panel.bridge.test" and redirect.path=="/api/auth/callback",("OIDC callback not issued",redirect.path)
                        query=parse_qs(redirect.query)
                        actual,next_path,id_token,verified=await auth.finish_login(query["code"][0],query["state"][0],state)
                        assert next_path=="/" and actual["username"]=="fixture-alice" and verified and id_token
                        return actual,verified,id_token
                user,verified,id_token=asyncio.run(oidc_login())
                token=auth.create_session(user,id_token,verified_bridge_identity=verified)
                print("PASS: actual Authelia OIDC code, PKCE, signed ID token, subject-bound UserInfo and Panel session")
                def headers(host="panel.bridge.test",origin=PANEL,cookie=None):
                    return {"Host":host,"Origin":origin,"X-NAS-User-ID":user["id"],
                      "Cookie":cookie if cookie is not None else f"nas_panel_identity={IDP}; {auth.SESSION_COOKIE}={token}"}
                wrong_identity=c.post("/api/browser-bridge/start",headers=headers(cookie=f"nas_panel_identity={OTHER}; {auth.SESSION_COOKIE}={token}"),
                    json={"service_id":svc["id"],"service_revision":svc["revision"]})
                assert wrong_identity.status_code in (401,403),("other user's cookie",wrong_identity.status_code)
                b=c.post("/api/browser-bridge/bind",headers=headers(),json={
                      "service_id":svc["id"],"service_revision":svc["revision"],"binding_revision":None,
                      "username":"fixture-admin","password":QPASSWORD,"shared_instance_confirmed":True})
                assert b.status_code==200,("bind",b.status_code)
                t=c.post("/api/browser-bridge/start",headers=headers(),json={"service_id":svc["id"],"service_revision":svc["revision"]})
                assert t.status_code==200,("launch",t.status_code)
                r=c.post("/.nas-panel-bridge/redeem",headers=headers("qb.bridge.test",PANEL,f"nas_panel_identity={IDP}"),
                         data={"ticket":t.json()["ticket"]})
                assert r.status_code==303 and "QBT_SID" not in r.headers.get("set-cookie","") and "SID=" not in r.headers.get("set-cookie",""),("redeem",r.status_code)
                bridge=f"nas_panel_identity={IDP}; {COOKIE}={r.cookies[COOKIE]}"
                h=headers("qb.bridge.test",APP,bridge);h["Sec-Fetch-Site"]="same-origin"
                ok=c.get("/api/v2/app/version",headers={**h,"X-Nasp-Gateway-Secret":"forged","Authorization":"Bearer forbidden"})
                if ok.status_code!=200:
                    # Report only host/CSRF diagnostics from this isolated test.
                    for logfile in wmroot.rglob("qbittorrent.log"):
                        for line in logfile.read_text(errors="replace").splitlines()[-100:]:
                            if "Invalid Host header" in line or "Cross-site request blocked" in line or "Target origin mismatch" in line: print(line[:300])
                assert ok.status_code==200 and ok.text.strip()=="v5.3.1",("actual qBittorrent",ok.status_code)
                assert "x-nasp-upstream-cookie" not in ok.headers
                assert c.get("/api/v2/torrents/info",headers=h).json()==[]
                assert c.get("/internal/browser-bridge/authorize",headers=h).status_code==403
                assert c.get("/api/v2/app/version",headers={**h,"Origin":"https://evil.test","Sec-Fetch-Site":"same-site"}).status_code==403
                assert c.get("/api/v2/app/version",headers={**h,"Cookie":bridge.replace(IDP,"invalid-cookie")}).status_code==403
                out=c.post("/api/v2/auth/logout",headers=h)
                assert out.status_code==200,("logout",out.status_code)
                assert c.get("/api/v2/app/version",headers=h).status_code==403
                t2=c.post("/api/browser-bridge/start",headers=headers(),json={"service_id":svc["id"],"service_revision":svc["revision"]})
                assert t2.status_code==200,("second launch",t2.status_code)
                r2=c.post("/.nas-panel-bridge/redeem",headers=headers("qb.bridge.test",PANEL,f"nas_panel_identity={IDP}"),
                          data={"ticket":t2.json()["ticket"]})
                assert r2.status_code==303,("second redeem",r2.status_code)
                bridge2=f"nas_panel_identity={IDP}; {COOKIE}={r2.cookies[COOKIE]}"
                h2=headers("qb.bridge.test",APP,bridge2);h2["Sec-Fetch-Site"]="same-origin"
                assert c.get("/api/v2/app/version",headers=h2).status_code==200
                signed_out=c.post("/api/logout",headers={"Host":"auth.bridge.test","Origin":ISSUER,
                    "Referer":ISSUER+"/","Cookie":f"nas_panel_identity={IDP}"},json={})
                assert signed_out.status_code==200,("real IdP logout",signed_out.status_code)
                assert c.get("/api/v2/app/version",headers=h2).status_code==403,("stale IdP cookie remained usable")
                print("PASS: complete actual OIDC + HAProxy + actual qBittorrent 5.3.1, native Basic shared admin session, cross-user/origin rejection and logout")
        finally:
            if proc is not None:
                proc.terminate()
                try:proc.wait(5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            server.should_exit=True;thread.join(5)
            stop_auth()
            atexit.unregister(stop_auth)
            stop_wm()
            atexit.unregister(stop_wm)

if __name__=="__main__":
    run()
