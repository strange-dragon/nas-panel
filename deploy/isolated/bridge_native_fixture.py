"""Opt-in real HAProxy/Lua bridge contract check, on loopback only.

This does not start Authelia, a real WebUI, Docker or the production NAS Panel
router. The IdP and upstream API are synthetic, with actual transport through
the supplied existing HAProxy 3.2 and approved auth-request Lua files. No
production secrets, no browser/TLS or real OIDC claims are used. Actual
Authelia MFA + browser tests remain a separate gate.

Usage: NAS_TEST_HAPROXY=/path/to/haproxy NAS_TEST_AUTH_LUA=/path/to/auth-request.lua \
       NAS_TEST_LUA_HTTP_PATH=/path/to/lua-modules/?.lua \
       python deploy/isolated/bridge_native_fixture.py
"""
from __future__ import annotations

import asyncio
import json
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
from app.integrations.provisioning import build_preview, combine_bridge_previews

PANEL="https://panel.bridge.test"
APP="https://music.bridge.test"
ISSUER="https://auth.bridge.test"
SECRET="isolated-fixture-gateway-key-not-for-production"
IDP="synthetic-authelia-fixture-cookie"
UPSTREAM="synthetic-ypm-session-cookie-123"

def port()->int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));return sock.getsockname()[1]

def require_file(env:str)->str:
    path=Path(os.environ.get(env,""))
    if not path.is_file():
        raise RuntimeError(f"missing explicit fixture input {env}")
    return str(path.resolve())

def synthetic_transport(req:httpx.Request)->httpx.Response:
    if req.url.path=="/api/login":
        if json.loads(req.content)!={"name":"fixture-upstream","password":"fixture-password"}:
            return httpx.Response(401)
        return httpx.Response(200,json={"user":{"id":1,"name":"fixture-upstream"}},
            headers={"Set-Cookie":f"ypm_session={UPSTREAM}; Path=/; HttpOnly"})
    if req.url.path=="/api/me" and req.headers.get("Cookie")==f"ypm_session={UPSTREAM}":
        return httpx.Response(200,json={"user":{"id":1,"name":"fixture-upstream"}})
    if req.url.path=="/api/logout":
        return httpx.Response(200,json={"ok":True})
    return httpx.Response(401)

async def synthetic_client(*args,**kwargs):
    # Only this test harness replaces the validated production connector.
    assert args==("https://fixture-upstream.invalid",)
    return httpx.AsyncClient(transport=httpx.MockTransport(synthetic_transport),follow_redirects=False)

def run():
    binary=require_file("NAS_TEST_HAPROXY");lua=require_file("NAS_TEST_AUTH_LUA")
    lua_path=os.environ.get("NAS_TEST_LUA_HTTP_PATH","")
    if not lua_path or any(c in lua_path+lua for c in "\n\r"):
        raise RuntimeError("missing/invalid explicit Lua module path")
    with tempfile.TemporaryDirectory(prefix="nas-bridge-native-") as tmp, patch.multiple(config,
          AUTH_DB_PATH=Path(tmp)/"auth.db",SESSION_SECRET="s"*40,SERVICE_ENCRYPTION_KEY="b"*40,
          OIDC_ISSUER_URL=ISSUER,PANEL_PUBLIC_ORIGIN=PANEL, AUTHELIA_COOKIE_DOMAIN="bridge.test", SESSION_COOKIE_SECURE=True, OIDC_ADMIN_GROUPS=["admins"]), patch.object(browser_session,"upstream_client",side_effect=synthetic_client):
        auth.initialize_store();store.initialize_store()
        claims={"iss":ISSUER,"sub":"test-subject","preferred_username":"fixture-alice"}
        user=auth.build_user(claims)
        token=auth.create_session(user,"synthetic-only",verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
        svc=store.create_service({"name":"fixture","adapter_id":"webmusic","base_url":"https://fixture-upstream.invalid",
                   "public_url":APP,"visibility":"members","settings":{"authelia_groups":["family"]}},"fixture-admin")
        other=store.create_service({"name":"second","adapter_id":"webmusic","base_url":"https://fixture-upstream.invalid",
                   "public_url":"https://second.bridge.test","visibility":"members","settings":{"authelia_groups":["family"]}},"fixture-admin")
        fixture=FastAPI()
        fixture.include_router(create_private_bridge_router(secret=SECRET,trusted_networks=["127.0.0.1/32"],enabled_services={svc["id"]:svc["revision"],other["id"]:other["revision"]}))
        @fixture.api_route("/api/authz/forward-auth",methods=["HEAD","GET"])
        async def idp(request:Request):
            # Exact synthetic provider cookie only; never use a real token.
            if request.cookies.get("nas_panel_identity")!=IDP:
                return Response(status_code=403)
            return Response(status_code=200,headers={"Remote-User":"fixture-alice"})

        @fixture.api_route("/",methods=["GET","HEAD"])
        @fixture.get("/api/data")
        async def upstream(request:Request):
            # Prove only intended upstream cookie reaches the actual app backend.
            if (request.headers.get("cookie")!=f"ypm_session={UPSTREAM}" or
                 any(k.lower().startswith("x-nasp-") or k.lower().startswith("remote-") for k in request.headers) or
                 "authorization" in request.headers):
                return JSONResponse({"error":"unexpected headers"},status_code=403)
            return JSONResponse({"fixture":"upstream reached"})

        fixture_port,proxy_port=port(),port()
        server=uvicorn.Server(uvicorn.Config(fixture,host="127.0.0.1",port=fixture_port,
                  log_level="error",access_log=False,proxy_headers=False))
        thread=threading.Thread(target=server.run,daemon=True);thread.start()
        deadline=time.monotonic()+10
        while not server.started and time.monotonic()<deadline: time.sleep(.05)
        if not server.started: raise RuntimeError("fixture startup failed")
        plan=build_preview(svc,"session_bridge",registered_services=[svc,other])
        plan2=build_preview(other,"session_bridge",registered_services=[svc,other])
        assert plan["haproxy_common"]==plan2["haproxy_common"]
        assert plan["required_runtime"]["bridge"]["private_backend"]==plan2["required_runtime"]["bridge"]["private_backend"]
        # Use the actual combined formal output. Only isolated test network
        # targets are substituted. Shared gateway and per-app rules are exact.
        combined=combine_bridge_previews([plan,plan2])
        assert combined["haproxy_frontend"].count("acl nasp_gateway_panel ")==1
        backends=[]
        for line in combined["haproxy_backends"].splitlines():
            if line.startswith("    server "):
                line=f"    server fixture 127.0.0.1:{fixture_port}"
            backends.append(line)
        cfg=Path(tmp)/"haproxy.cfg"
        cfg.write_text("\n".join([
            "global",f"    lua-prepend-path {lua_path}",f"    lua-load {lua}",
            "defaults","    mode http","    timeout connect 2s","    timeout client 10s","    timeout server 10s",
            "frontend isolated_bridge",f"    bind 127.0.0.1:{proxy_port}",
            combined["haproxy_frontend"],
            "    default_backend be_deny",
            "backend be_deny","    http-request deny",*backends,""
        ]))
        env={**os.environ,"NASP_BRIDGE_GATEWAY_SECRET":SECRET}
        proc=None
        try:
            check=subprocess.run([binary,"-c","-f",str(cfg)],env=env,capture_output=True,text=True,timeout=15)
            if check.returncode:
                print("HAProxy native config validation failed:",check.stderr[:1500]);raise RuntimeError("config invalid")
            proc=subprocess.Popen([binary,"-db","-f",str(cfg)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            with httpx.Client(base_url=f"http://127.0.0.1:{proxy_port}",trust_env=False,timeout=8,follow_redirects=False) as c:
                until=time.monotonic()+10
                while time.monotonic()<until:
                    try:c.get("/",headers={"Host":"unknown.test"});break
                    except httpx.HTTPError:time.sleep(.05)
                else: raise RuntimeError("proxy startup failed")
                def headers(host="panel.bridge.test",origin=PANEL,cookie=None):
                    return {"Host":host,"Origin":origin,"X-NAS-User-ID":user["id"],
                      "Cookie":cookie if cookie is not None else f"nas_panel_identity={IDP}; {auth.SESSION_COOKIE}={token}"}
                b=c.post("/api/browser-bridge/bind",headers=headers(),json={
                      "service_id":svc["id"],"service_revision":svc["revision"],"binding_revision":None,
                      "username":"fixture-upstream","password":"fixture-password"})
                assert b.status_code==200,("bind",b.status_code)
                t=c.post("/api/browser-bridge/start",headers=headers(),json={"service_id":svc["id"],"service_revision":svc["revision"]})
                assert t.status_code==200,("launch",t.status_code)
                r=c.post("/.nas-panel-bridge/redeem",headers=headers("music.bridge.test",PANEL,f"nas_panel_identity={IDP}"),
                         data={"ticket":t.json()["ticket"]})
                assert r.status_code==303 and UPSTREAM not in r.headers.get("set-cookie",""),("redeem",r.status_code)
                bridge=f"nas_panel_identity={IDP}; {COOKIE}={r.cookies[COOKIE]}"
                h=headers("music.bridge.test",APP,bridge);h["Sec-Fetch-Site"]="same-origin"
                ok=c.get("/api/data",headers={**h,"X-Nasp-Gateway-Secret":"forged","Authorization":"Bearer forbidden"})
                assert ok.status_code==200 and ok.json()=={"fixture":"upstream reached"},("auth",ok.status_code)
                assert "x-nasp-upstream-cookie" not in ok.headers
                assert c.get("/api/data",headers={**h,"Host":"second.bridge.test","Origin":"https://second.bridge.test"}).status_code==403
                assert c.get("/internal/browser-bridge/authorize",headers=h).status_code==403
                assert c.get("/api/data",headers={**h,"Origin":"https://evil.test","Sec-Fetch-Site":"same-site"}).status_code==403
                assert c.get("/api/data",headers={**h,"Cookie":bridge.replace(IDP,"invalid-cookie")}).status_code==403
                out=c.post("/api/logout",headers=h)
                assert out.status_code==200,("logout",out.status_code)
                assert c.get("/api/data",headers=h).status_code==403
                print("PASS: formal multi-instance preview via native HAProxy/Lua, exact cookie injection, denied forged headers/cross origin/cross instance, logout")
        finally:
            if proc is not None:
                proc.terminate()
                try:proc.wait(5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            server.should_exit=True;thread.join(5)

if __name__=="__main__":
    run()
