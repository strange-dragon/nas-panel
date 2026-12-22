"""Real qBittorrent-nox WebUI native Basic contract on loopback, no torrents.
Set NAS_TEST_QBIT to a verified 5.3.1 binary. Test credentials and data are
created only in a temporary directory; production upstream checks are untouched.
"""
from __future__ import annotations
import asyncio, base64, hashlib, os, pathlib, socket, subprocess, sys, tempfile, time
from unittest.mock import patch
import httpx
ROOT=pathlib.Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT/"server"))
from app.integrations import browser_session

def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));return sock.getsockname()[1]

def run():
    binary=pathlib.Path(os.environ["NAS_TEST_QBIT"]).resolve()
    assert binary.is_file()
    with tempfile.TemporaryDirectory(prefix="nas-native-qbit-") as tmp:
        root=pathlib.Path(tmp);p=port();base=f"http://127.0.0.1:{p}"
        for name in ("home","cache","data","config","downloads"): (root/name).mkdir()
        cfg=root/"config/qBittorrent";cfg.mkdir()
        password="fixture-qbittorrent-synthetic-secret"
        salt=os.urandom(16);digest=hashlib.pbkdf2_hmac("sha512",password.encode(),salt,100000,64)
        encoded=base64.b64encode(salt).decode()+":"+base64.b64encode(digest).decode()
        (cfg/"qBittorrent.conf").write_text("\n".join([
            "[BitTorrent]",r"Session\DHTEnabled=false",r"Session\LSDEnabled=false",r"Session\PeXEnabled=false",
            r"Session\InterfaceName=lo",r"Session\InterfaceAddress=127.0.0.1",r"Session\UseUPnP=false",
            r"Session\DefaultSavePath="+str(root/"downloads"),
            "[Preferences]",r"Connection\UPnP=false",r"WebUI\Address=127.0.0.1",
            r"WebUI\Enabled=true",rf"WebUI\Port={p}",r"WebUI\Username=fixture-admin",
            r"WebUI\Password_PBKDF2=@ByteArray("+encoded+")", r"WebUI\LocalHostAuth=true",
            r"WebUI\AuthSubnetWhitelistEnabled=false",r"WebUI\UseUPnP=false",
            r"WebUI\ServerDomains=127.0.0.1",r"WebUI\CSRFProtection=true",r"WebUI\HostHeaderValidation=true",""]))
        env={**os.environ,"HOME":str(root/"home"),"XDG_CONFIG_HOME":str(root/"config"),
             "XDG_CACHE_HOME":str(root/"cache"),"XDG_DATA_HOME":str(root/"data")}
        with (root/"server.log").open("w+") as log:
            proc=subprocess.Popen([str(binary),"--confirm-legal-notice",f"--webui-port={p}",f"--torrenting-port={port()}"],
                                  env=env,cwd=root,stdout=log,stderr=log)
            try:
                with httpx.Client(trust_env=False,timeout=5) as c:
                    until=time.monotonic()+20;ready=False
                    while time.monotonic()<until and proc.poll() is None:
                        try:
                            r=c.get(base+"/api/v2/app/version",headers={"Referer":base+"/"})
                            if r.status_code in (401,403):ready=True;break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    if not ready:
                        log.seek(0)
                        raise RuntimeError(f"real qBit not ready/auth-bypassed: {proc.poll()}, {log.read()[-1000:]}")
                async def direct(target,**kwargs):
                    assert target==base and kwargs["credentials"]
                    return httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=8)
                async def verify():
                    def exact_local_test_origin(value):
                        assert value==base
                        return base
                    with patch.object(browser_session,"upstream_client",side_effect=direct), patch.object(
                            browser_session,"normalize_service_url",side_effect=exact_local_test_origin):
                        for wrong,version,reason in [(password+"-wrong","v5.3.1","login_rejected"),
                            (password,"v5.2.0","session_unverified")]:
                            try:
                                await browser_session.establish_qbit_native_basic(base,"fixture-admin",wrong,verified_version=version)
                            except browser_session.BrowserSessionError as exc:
                                assert str(exc)==reason,(str(exc),reason)
                            else: raise AssertionError("invalid credential or reviewed version unexpectedly accepted")
                        s=await browser_session.establish_qbit_native_basic(base,"fixture-admin",password,verified_version="v5.3.1")
                        assert s.account_scope=="shared-instance" and s.adapter_id=="qbittorrent"
                        async with httpx.AsyncClient(trust_env=False,timeout=8) as c:
                            h={"Cookie":f"{s.cookie_name}={s.cookie_value}","Referer":base+"/","Origin":base}
                            r=await c.get(base+"/api/v2/app/version",headers=h)
                            assert r.status_code==200 and r.text.strip()=="v5.3.1"
                            assert (await c.get(base+"/api/v2/torrents/info",headers=h)).json()==[]
                            await browser_session._retire_failed_login(c,base,"qbittorrent",s.cookie_name,s.cookie_value)
                            assert (await c.get(base+"/api/v2/app/version",headers=h)).status_code in (401,403)
                asyncio.run(verify())
                print("PASS actual qBittorrent 5.3.1 Basic Auth, wrong credential/version rejection, native cookie-only verification and revocation")
            finally:
                proc.terminate()
                try:proc.wait(5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
if __name__=="__main__":run()
