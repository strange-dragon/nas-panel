"""Local indexed tracks only. The browser never receives or supplies webMusic's filesystem IDs."""
from __future__ import annotations

import asyncio
import hmac
from pathlib import PurePosixPath
import re
import time
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import music_native_queue as n
from .contracts import RequestBodyError, json_object
from .integrations import store
from .integrations.upstream import upstream_client
from .music_control import _sig
from .sampling import coordinator

router = APIRouter(prefix="/api/services/{service_id}/music-control/native/library")
PAGE = 50                         # fixed by webMusic LocalSource.search, not a caller-supplied limit
PAGES = 200
SEARCH_LIMIT = 512 * 1024
AUDIO = set(".mp3 .flac .m4a .mp4 .aac .ogg .opus .wav .aif .aiff .aifc .ape .wv .tta .wma .oga".split())
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})?")
REF = re.compile(r"(\d{1,12}):([0-9]{1,2}):([a-f0-9]{64})")


def _label(value, fallback, limit):
    # Third-party file tags are text, not links or local path labels.
    if not isinstance(value,str) or "\\" in value or re.search(r"(?:^|\s|[（(])(?:/|~/|\.\.?/|[A-Za-z]:/)",value):
        return fallback
    return n._text(value,fallback,limit)


def _track(item):
    if not isinstance(item,dict) or item.get("source") != "local":
        raise n.State("unsupported_source")
    if item.get("unavailable",False) is not False: raise n.State("unavailable")
    path = item.get("id")
    if (not isinstance(path,str) or not 1 < len(path) <= 4096 or not path.isprintable()
            or not path.startswith("/") or any(x in path for x in ("//", "\\", "://"))
            or any(x in (".","..") for x in path.split("/")) or PurePosixPath(path).suffix.lower() not in AUDIO):
        raise n.State("unsupported_source")
    modified = item.get("added")
    duration = item.get("duration",0)
    if not isinstance(modified,str) or not STAMP.fullmatch(modified) or type(duration) is not int or not 0 <= duration <= 2147483647:
        raise n.State("unavailable")
    title = _label(item.get("name"),"未命名曲目",120)
    artists = item.get("artists",[])
    album = item.get("album",{})
    if not isinstance(artists,list) or len(artists)>128 or not isinstance(album,dict):
        raise n.State("unavailable")
    names = [_label(a.get("name"),"",80) for a in artists[:8] if isinstance(a,dict)]
    # Always compose a fresh local metadata object. Never forward stream/cover URLs,
    # source-controlled headers, arbitrary nested tags, raw album/artist IDs, etc.
    result = {"source":"local","id":path,"name":title,"duration":duration,"added":modified}
    if any(names): result["artists"]=[{"name":v} for v in names if v]
    album_name = _label(album.get("name"),"",120)
    if album_name: result["album"]={"name":album_name}
    return result


def _ref(scope, uid, state, q, page, total, slot, track, expires):
    return f"{expires}:{slot}:"+_sig(scope,"local-library-track-v1",[
        uid,state.device,state.revision,q,page,total,slot,track,expires])


def _parameters(body, write):
    keys = {"q","page"} | ({"ref","intentId"} if write else set())
    if set(body) != keys: raise n.State("invalid_request")
    q,page = body["q"],body["page"]
    if (not isinstance(q,str) or not 1<=len(q.strip())<=80 or len(q)>80 or not q.isprintable()
            or type(page) is not int or not 0<=page<PAGES):
        raise n.State("invalid_request")
    if write:
        if (not isinstance(body["ref"],str) or not REF.fullmatch(body["ref"])
                or not isinstance(body["intentId"],str) or not n.ID.fullmatch(body["intentId"])):
            raise n.State("invalid_request")
        expiry,slot,_=REF.fullmatch(body["ref"]).groups()
        if not time.time()<int(expiry)<=time.time()+n.TTL+2 or int(slot)>=PAGE:
            raise n.State("target_changed")
    return q.strip(),page


def _build_page(raw,page):
    tracks,total,more = (raw.get(k) for k in ("tracks","total","more"))
    if (type(total) is not int or not 0<=total<2**31 or type(more) is not bool
            or not isinstance(tracks,list) or len(tracks)!=max(0,min(PAGE,total-page*PAGE))
            or more != (total>(page+1)*PAGE)):
        raise n.State("unavailable")
    if not tracks and page: raise n.State("target_changed")
    parsed=[_track(item) for item in tracks]
    if len({t["id"] for t in parsed})!=len(parsed): raise n.State("ambiguous_track")
    return parsed,total,more


def _queue_ids(queue):
    # A canonical queue may contain other providers. Inspect their IDs only, never
    # copy provider metadata or send those tracks back in a replace-queue intent.
    ids=[]
    if not isinstance(queue,list) or len(queue)>n.MAX_ROWS: raise n.State("unavailable")
    for row in queue:
        if not isinstance(row,dict): raise n.State("unavailable")
        source,key=row.get("source"),row.get("id")
        if not isinstance(source,str) or not 0<len(source)<=120 or not isinstance(key,str) or not 0<len(key)<=4096:
            raise n.State("unavailable")
        ids.append((source,key))
    return ids


async def _route(request, sid, write):
    user=request.state.user
    svc=store.get_service(sid)
    if (not svc or svc.get("adapter_id")!="webmusic" or svc.get("credential_mode")!="per-user"
            or not store.can_access(svc,user)):
        return JSONResponse({"error":"service_not_found"},status_code=404)
    rev=svc["revision"]; scope=(user["id"],sid,rev)
    check=lambda:n.guard(request,sid,user,rev)
    if request.headers.get("X-NAS-User-ID")!=user["id"] or request.headers.get("X-NAS-Service-Revision")!=str(rev):
        return JSONResponse({"error":"service_changed"},status_code=409)
    if denied:=check(): return denied
    if request.query_params or request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
        return JSONResponse({"error":"expected_json"},status_code=415)
    try: body=await json_object(request,limit=1024,invalid_shape="invalid_request")
    except RequestBodyError as exc: return exc.response()
    sent=False
    try:
        q,page=_parameters(body,write)
        token=store.load_music_library_token(sid,user["id"],expected_revision=rev)
        if not token: raise n.State("not_configured")
        if not isinstance(token,str) or not n.TOKEN.fullmatch(token): raise n.State("invalid_credentials")
        base=svc["base_url"].rstrip("/")
        if urlsplit(base).scheme!="https": raise n.State("http_credentials_blocked")
        headers={"Authorization":"Bearer "+token,"Accept":"application/json"}
        async with asyncio.timeout(16), coordinator().adapters:
            async with await upstream_client(base,credentials=True,timeout=httpx.Timeout(4),limit=n.MAX_BODY) as client:
                if denied:=check(): return denied
                uid,name=await n._identity(client,base,headers)
                if denied:=check(): return denied
                headers["X-YPM-Account"]=str(uid)
                client.cookies.clear()
                raw_session=n._json(await client.get(base+"/api/v1/playback/session",headers=headers))
                if denied:=check(): return denied
                state=None; player_state="ready"
                try: state,_=n._session(raw_session,None,allow_empty=True)
                except n.State as exc:
                    if write or str(exc) not in ("no_player","unsupported"): raise
                    player_state=str(exc)
                client.cookies.clear()
                # Read this bounded local page again on every click. No client-supplied path/ID.
                res=await client.get(base+"/api/v1/library/search",params={"kind":"tracks","q":q,"offset":page*PAGE},headers=headers)
                if denied:=check(): return denied
                if len(res.content)>SEARCH_LIMIT: raise n.State("too_large")
                tracks,total,more=_build_page(n._json(res),page)
                if not write:
                    expires=int(time.time())+n.TTL
                    rows=[{"title":t["name"],"artists":[a["name"] for a in t.get("artists",[])],
                           "album":t.get("album",{}).get("name",""),
                           **({"ref":_ref(scope,uid,state,q,page,total,i,t,expires)} if state is not None else {})}
                          for i,t in enumerate(tracks)]
                    result={"state":"ready","account":name,"accountId":uid,"page":page,"total":total,"more":more and page+1<PAGES,
                            "limited":total>PAGES*PAGE,"playerState":player_state,"rows":rows}
                else:
                    expiry,slot,_=REF.fullmatch(body["ref"]).groups()
                    expiry,slot=int(expiry),int(slot)
                    if slot>=len(tracks) or expiry<=time.time() or not hmac.compare_digest(body["ref"],_ref(scope,uid,state,q,page,total,slot,tracks[slot],expiry)):
                        raise n.State("target_changed")
                    track=tracks[slot]; identity=["local",track["id"]]
                    queue=raw_session["session"]["snapshot"]["tracks"]
                    expected_order=_queue_ids(queue)
                    matches=[(i,queue[i]) for i,key in enumerate(expected_order) if key==tuple(identity)]
                    if len(matches)>1: raise n.State("ambiguous_track")
                    if matches and matches[0][1].get("added")!=track["added"]:
                        raise n.State("target_changed")  # reducer would reuse stale or unknown queue metadata
                    if not matches and state.count>=n.MAX_ROWS: raise n.State("too_large")
                    index=matches[0][0] if matches else (state.current+1 if state.count else 0)
                    if not matches: expected_order.insert(index,tuple(identity))
                    count=len(expected_order)
                    command={"action":"playTrack","expectedRevision":state.revision,
                             "intentId":_sig(scope,"local-library-intent",[uid,body["intentId"]]),"payload":{"track":track}}
                    if denied:=check(): return denied
                    if expiry<=time.time(): raise n.State("target_changed")
                    async def no_alternate(_event,_info): pass
                    client.cookies.clear();sent=True
                    reply=n._json(await client.post(base+"/api/v1/playback/authority/intent",headers=headers,json=command,
                                                   extensions={"trace":no_alternate}),write=True)
                    try:
                        after,_=n._session(reply,None)
                        if (after.device!=state.device or after.revision!=state.revision+1 or after.count!=count
                                or after.current!=index or after.current_id!=identity
                                or _queue_ids(reply["session"]["snapshot"]["tracks"])!=expected_order
                                or reply["session"]["snapshot"]["tracks"][index].get("added")!=track["added"]
                                or reply["session"]["snapshot"].get("playing") is not True):
                            raise n.State("unknown")
                    except n.State: raise n.State("unknown") from None
                    result={"state":"applied","account":name,"accountId":uid,"title":track["name"],"inserted":not bool(matches)}
    except n.State as exc:
        result={"state":str(exc)}
    except (TimeoutError,ValueError,httpx.HTTPError,store.CredentialUnreadable,store.ServiceChanged,RecursionError):
        result={"state":"unknown" if sent else "unavailable"}
    if denied:=check(): return denied
    return JSONResponse(result,headers={"Cache-Control":"no-store"})


@router.post("/search")
async def search(service_id:str,request:Request):
    return await _route(request,service_id,False)


@router.post("/play")
async def play(service_id:str,request:Request):
    return await _route(request,service_id,True)
