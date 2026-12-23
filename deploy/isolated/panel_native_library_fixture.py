"""Real Panel ASGI → local webMusic AOT/SQLite; synthetic WAVs, users and renderer.
Set NAS_TEST_WEBMUSIC as for panel_native_queue_fixture. No streaming/media playback.
Only one synthetic HTTPS origin mapped to the test process on loopback; not a TLS test.
"""
import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import wave

import httpx
import panel_webmusic_control_fixture as launch
from app import music_native_library as lib
from app import music_native_queue as n

async def exercise(loopback,password):
    with TemporaryDirectory(prefix="nas-library-audio-") as music:
        for name in ("Synthetic Orchard One","Synthetic Orchard Two"):
            with wave.open(str(Path(music)/(name+".wav")),"wb") as f:
                f.setparams((1,2,8000,0,"NONE","not compressed"));f.writeframes(b"\0\0"*2000)
        async with httpx.AsyncClient(base_url=loopback,trust_env=False,timeout=180) as admin:
            launch.check(await admin.post("/api/login",json={"name":"admin","password":password}),200)
            for name in ("alice","bob"):
                launch.check(await admin.post("/api/users",json={"name":name,"password":name+"-local-fixture","isAdmin":False}),201)
            launch.check(await admin.post("/api/library/folders",json={"path":music}),200)
        async with httpx.AsyncClient(base_url=loopback,trust_env=False,timeout=180) as alice, httpx.AsyncClient(base_url=loopback,trust_env=False,timeout=180) as bob:
            tokens=[]
            for c,name in ((alice,"alice"),(bob,"bob")):
                launch.check(await c.post("/api/login",json={"name":name,"password":name+"-local-fixture"}),200)
                tokens.append(launch.check(await c.post("/api/tokens",json={"name":"local","expiresInDays":1}),201)["token"])
            h={"x-ypm-playback-instance":"library_fixture_renderer"}
            device=launch.check(await alice.post("/api/playback/devices",json={"name":"test","platform":"web"}),201)["device"]["id"]
            s=launch.check(await alice.post(f"/api/playback/devices/{device}/claim",headers=h,json={"takeover":True}),200)["session"]
            launch.check(await alice.post("/api/playback/authority/activate",headers=h,json={"deviceId":device,"expectedRevision":s["revision"],"snapshot":{"tracks":[],"index":0}}),200)
            origin="https://only-library-fixture.invalid"
            users={k:{"id":k,"role":"member"} for k in ("a","b")}
            svc={"id":"music","base_url":origin,"adapter_id":"webmusic","credential_mode":"per-user","revision":7}
            writes=[]
            class Exact(httpx.AsyncBaseTransport):
                def __init__(self):self.inner=httpx.AsyncHTTPTransport(trust_env=False,retries=0)
                async def aclose(self):await self.inner.aclose()
                async def handle_async_request(self,req):
                    assert req.url.scheme=="https" and req.url.host=="only-library-fixture.invalid"
                    assert (req.method,req.url.path) in {("GET","/api/v1/me"),("GET","/api/v1/library/search"),("GET","/api/v1/playback/session"),("POST","/api/v1/playback/authority/intent"),("POST","/api/v1/favorites"),("POST","/api/v1/favorites/batch")}
                    if req.url.path=="/api/v1/playback/authority/intent":writes.append(json.loads(req.content)["action"])
                    url=httpx.URL(loopback+req.url.path).copy_with(query=req.url.query)
                    return await self.inner.handle_async_request(httpx.Request(req.method,url,headers=req.headers,stream=req.stream))
            async def exact(base,**kw):
                assert base==origin and kw["credentials"]
                return httpx.AsyncClient(transport=Exact(),follow_redirects=False,timeout=8)
            with ExitStack() as st:
                def mock(obj,key,**kw):return st.enter_context(patch.object(obj,key,**kw))
                mock(launch.ctl.config,"SESSION_SECRET",new="synthetic"*7);mock(launch.ctl.config,"PANEL_PUBLIC_ORIGIN",new="https://panel.test")
                mock(n.auth,"is_configured",return_value=True);mock(n.auth,"session_user",side_effect=lambda k:users.get(k))
                mock(n.store,"get_service",return_value=svc);mock(n.store,"can_access",return_value=True)
                mock(lib.store,"load_music_library_token",side_effect=lambda s,u,**kw:tokens[0 if u=="a" else 1])
                mock(lib.store,"load_music_favorite_token",side_effect=lambda s,u,**kw:tokens[0 if u=="a" else 1])
                mock(lib,"upstream_client",new=exact);mock(launch.main,"_REQUEST_LIMITER",new=launch.SlidingWindowLimiter())
                async with httpx.AsyncClient(base_url="https://panel.test",transport=httpx.ASGITransport(app=launch.main.app)) as panel:
                    async def call(uid,path,body):
                        headers={"Origin":"https://panel.test","X-NAS-User-ID":uid,"X-NAS-Service-Revision":"7","Cookie":n.auth.SESSION_COOKIE+"="+uid}
                        r=await panel.post("/api/services/music/music-control/native/library/"+path,headers=headers,json=body)
                        assert r.status_code==200,(path,r.status_code)
                        assert music not in r.text and "ypm_api_" not in r.text
                        return r.json()
                    search={"q":"Synthetic Orchard","page":0}
                    view=await call("b","search",search)
                    assert view["total"]==2 and view["playerState"]=="no_player" and all("ref" not in r for r in view["rows"])
                    # Bob can save a named local track without taking over a renderer.
                    assert view["rows"][0]["liked"] is False
                    row=view["rows"][0]
                    add={**search,"ref":row["favoriteRef"],"on":True}
                    assert (await call("a","favorite",add))["state"]=="target_changed"
                    assert (await call("b","favorite",add))["state"]=="favorite_saved"
                    assert (await call("a","search",search))["rows"][0]["liked"] is False
                    row=(await call("b","search",search))["rows"][0]
                    assert row["liked"] is True
                    saved=launch.check(await bob.get("/api/favorites"),200)["tracks"]
                    assert len(saved)==1 and saved[0]["source"]=="local" and saved[0]["name"]==row["title"]
                    assert launch.check(await alice.get("/api/favorites"),200)["tracks"]==[]
                    assert (await call("b","favorite",{**search,"ref":row["favoriteRef"],"on":False}))["state"]=="favorite_saved"
                    assert (await call("b","favorite",add))["state"]=="target_changed"
                    assert launch.check(await bob.get("/api/favorites"),200)["tracks"]==[]
                    for i,(title,inserted,count) in enumerate((("Synthetic Orchard One",True,1),("Synthetic Orchard Two",True,2),("Synthetic Orchard One",False,2))):
                        view=await call("a","search",search)
                        assert view.get("state")=="ready" and view["account"]=="alice",view.get("state")
                        ref=next(r["ref"] for r in view["rows"] if r["title"]==title)
                        body={**search,"intentId":f"{i+1:032x}","ref":ref}
                        assert (await call("b","play",body))["state"] in ("no_player","target_changed")
                        result=await call("a","play",body)
                        assert (result["state"],result.get("inserted"))==("applied",inserted),result["state"]
                        assert (await call("a","play",body))["state"]=="target_changed"
                        commands=launch.check(await alice.get(f"/api/playback/devices/{device}/commands",headers=h,params={"authorityVersion":2,"controlVersion":1}),200)["commands"]
                        assert len(commands)==1
                        row=commands[0];snapshot=row["payload"]["session"]["snapshot"];track=snapshot["tracks"][snapshot["index"]]
                        assert len(snapshot["tracks"])==count and track["source"]=="local" and track["name"]==title and Path(track["id"])==Path(music)/(title+".wav")
                        launch.check(await alice.post(f"/api/playback/devices/{device}/commands/{row['id']}/complete",headers=h,json={"result":{"controlOutcome":"accepted_by_player"}}),200)
                    assert writes==["playTrack"]*3
    print("PASS native local library: 2 generated WAVs, 2 ordinary accounts, empty queue → two inserts → select existing, stale duplicate refused, three real AOT renderer projections, ordinary Bob sets and unsets one local favorite without a player, Alice unaffected; no audio fetched.")
if __name__=="__main__":
    launch.exercise=exercise
    launch.run(startup_timeout=150)
