"""Actual released webMusic server, entirely loopback and synthetic accounts.
No changes to the upstream code, production deployment, or its network policy.
Set NAS_TEST_WEBMUSIC to a verified ypm_server executable; paired libypm_qjs.so
should be available in the same directory. The fixture only authorizes its own
local origin, so the production pinning/SSRF implementation remains unchanged.
"""
from __future__ import annotations
import asyncio, os, pathlib, re, socket, subprocess, sys, tempfile, time
from unittest.mock import patch
import httpx
ROOT=pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"server"))
from app.integrations import browser_session

def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));return sock.getsockname()[1]

def run():
    binary=pathlib.Path(os.environ["NAS_TEST_WEBMUSIC"]).resolve()
    assert binary.is_file()
    with tempfile.TemporaryDirectory(prefix="nas-real-webmusic-") as tmp:
        root=pathlib.Path(tmp);p=port();base=f"http://127.0.0.1:{p}"
        for name in ("music","web","data"):
            (root/name).mkdir()
        env={**os.environ,"YPM_HOST":"127.0.0.1","YPM_PORT":str(p),"YPM_DATA_DIR":str(root/"data"),
             "YPM_MUSIC_DIR":str(root/"music"),"YPM_WEB_DIR":str(root/"web"),"HOME":str(root),
             "YPM_QJS_LIB":str(binary.parent/"libypm_qjs.so")}
        with (root/"server.log").open("w+") as log:
            proc=subprocess.Popen([str(binary)],env=env,cwd=root,stdout=log,stderr=log)
            try:
                with httpx.Client(timeout=10,trust_env=False) as c:
                    until=time.monotonic()+25;password=None
                    while time.monotonic()<until and proc.poll() is None:
                        log.seek(0);content=log.read()
                        m=re.search(r"密码：\s+(\S+)",content)
                        if m:
                            try:
                                if c.get(base+"/api/me").status_code==401:
                                    password=m.group(1);break
                            except httpx.HTTPError:pass
                        time.sleep(.2)
                    if not password:
                        log.seek(0)
                        diagnostic=re.sub(r"密码：\s+\S+","密码：[redacted synthetic]",log.read())[-1800:]
                        raise RuntimeError(f"real webMusic not ready; process={proc.poll()}; diagnostic={diagnostic}")
                    r=c.post(base+"/api/login",json={"name":"admin","password":password})
                    assert r.status_code==200,("bootstrap",r.status_code)
                    accounts={}
                    for name in ["fixture-alice","fixture-bob"]:
                        r=c.post(base+"/api/users",json={"name":name,"password":name+"-synthetic-secret","isAdmin":False})
                        assert r.status_code==201,("create fixture user",r.status_code)
                        accounts[name]=str(r.json()["user"]["id"])
                async def direct(target,**kwargs):
                    assert target==base and kwargs["credentials"]
                    return httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=10)
                async def verify():
                    def exact_local_test_origin(value):
                        assert value==base
                        return base
                    with patch.object(browser_session,"upstream_client",side_effect=direct), patch.object(
                            browser_session,"normalize_service_url",side_effect=exact_local_test_origin):
                        sessions={}
                        for name in accounts:
                            s=await browser_session.establish_browser_session("webmusic",base,name,name+"-synthetic-secret")
                            assert s.account_id==accounts[name] and s.account_scope=="per-user"
                            sessions[name]=s
                        assert len({s.cookie_value for s in sessions.values()})==2
                        async with httpx.AsyncClient(trust_env=False,timeout=10) as c:
                            for name,s in sessions.items():
                                h={"Cookie":f"{s.cookie_name}={s.cookie_value}"}
                                r=await c.get(base+"/api/me",headers=h)
                                assert r.status_code==200 and r.json()["user"]["name"]==name
                            alice=sessions["fixture-alice"];bob=sessions["fixture-bob"]
                            await browser_session._retire_failed_login(c,base,"webmusic",alice.cookie_name,alice.cookie_value)
                            assert (await c.get(base+"/api/me",headers={"Cookie":f"{alice.cookie_name}={alice.cookie_value}"})).status_code==401
                            r=await c.get(base+"/api/me",headers={"Cookie":f"{bob.cookie_name}={bob.cookie_value}"})
                            assert r.status_code==200 and r.json()["user"]["name"]=="fixture-bob"
                asyncio.run(verify())
                print("PASS actual published webMusic account binding, real cookie verification, separate users, revocation isolation")
            finally:
                proc.terminate()
                try:proc.wait(5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
if __name__=="__main__":run()
