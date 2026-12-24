"""Local indexed tracks only. The browser never receives or supplies webMusic's filesystem IDs."""
from __future__ import annotations

import asyncio
import hmac
from collections import OrderedDict
from pathlib import PurePosixPath
import secrets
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


def _favorite_track(track, original):
    # Preserve only the native album/artist links whose IDs are derivable from
    # the checked local labels. Never store arbitrary asset URLs in favorites.
    def fold(s): return " ".join(s.lower().split())
    def artists(rows):
        out=[]
        for item in rows[:8] if isinstance(rows,list) else ():
            if not isinstance(item,dict):continue
            label=_label(item.get("name"),"",80)
            if not label:continue
            entry={"name":label}
            if item.get("id")=="ar:"+fold(label):entry["id"]=item["id"]
            out.append(entry)
        return out
    projected=dict(track)
    entries=artists(original.get("artists"))
    if entries:projected["artists"]=entries
    album=original.get("album",{})
    if "album" in track and isinstance(album,dict):
        meta=dict(track["album"])
        credits=artists(album.get("artists"))
        if credits:meta["artists"]=credits
        credit=credits[0]["name"] if len(credits)==1 else ""
        expected="al:"+fold(credit)+"\x01"+fold(meta["name"])
        if album.get("id")==expected:meta["id"]=expected
        projected["album"]=meta
    return projected


def _ref(scope, uid, state, q, page, total, slot, track, expires):
    return f"{expires}:{slot}:"+_sig(scope,"local-library-track-v1",[
        uid,state.device,state.revision,state.current_id,q,page,total,slot,track,expires])


def _parameters(body, write):
    keys = {"q","page"} | ({"ref","intentId"} if write else set())
    if set(body) != keys: raise n.State("invalid_request")
    q,page = body["q"],body["page"]
    if (not isinstance(q,str) or not 1<=len(q.strip())<=80 or len(q)>80 or not q.isprintable()
            or type(page) is not int or not 0<=page<PAGES):
        raise n.State("invalid_request")
    if write:
        _validate_ref(body["ref"])
        if not isinstance(body["intentId"],str) or not n.ID.fullmatch(body["intentId"]):
            raise n.State("invalid_request")
    return q.strip(),page


def _validate_ref(ref):
    parsed=REF.fullmatch(ref) if isinstance(ref,str) else None
    if not parsed:raise n.State("invalid_request")
    now=time.time()
    if not now<int(parsed[1])<=now+n.TTL+2 or int(parsed[2])>=PAGE:raise n.State("target_changed")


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


async def _favorite_states(client,base,headers,tracks):
    keys=["local:"+t["id"] for t in tracks]
    if not keys:return []
    client.cookies.clear()
    raw=n._json(await client.post(base+"/api/v1/favorites/batch",headers=headers,json={"keys":keys})).get("liked")
    if not isinstance(raw,dict) or set(raw)!=set(keys) or not all(type(v) is bool for v in raw.values()):raise n.State("unavailable")
    return [raw[k] for k in keys]


_favorite_refs: OrderedDict[str,tuple[int,str]] = OrderedDict()  # worker-local; eviction or restart requires fresh search

def _favorite_signature(scope,uid,q,page,total,i,t,value,expires):
    return _sig(scope,"local-favorite-v1",[
        uid,q,page,total,i,t,value,expires])


def _issue_favorite_ref(scope,uid,q,page,total,i,t,value,expires):
    while _favorite_refs and (len(_favorite_refs)>=2048 or next(iter(_favorite_refs.values()))[0]<=time.time()):
        _favorite_refs.popitem(last=False)
    ref=f"{expires}:{i}:"+secrets.token_hex(32)
    _favorite_refs[ref]=(expires,_favorite_signature(scope,uid,q,page,total,i,t,value,expires))
    return ref


async def _route(request, sid, write, *, favorite=False):
    user=request.state.user
    svc=store.get_service(sid, user["id"])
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
        if favorite:
            if set(body)!={"q","page","ref","on"} or type(body["on"]) is not bool:raise n.State("invalid_request")
            q,page=_parameters({"q":body["q"],"page":body["page"]},False)
            _validate_ref(body["ref"])
        else:q,page=_parameters(body,write)
        token=store.load_music_library_token(sid,user["id"],expected_revision=rev)
        if not token: raise n.State("not_configured")
        can_favorite=store.load_music_favorite_token(sid,user["id"],expected_revision=rev)==token
        if favorite and not can_favorite:raise n.State("not_configured")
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
                state=None; player_state="ready"
                if not favorite:
                    client.cookies.clear()
                    raw_session=n._json(await client.get(base+"/api/v1/playback/session",headers=headers))
                    if denied:=check(): return denied
                    try: state,_=n._session(raw_session,None,allow_empty=True)
                    except n.State as exc:
                        if write or str(exc) not in ("no_player","unsupported"): raise
                        player_state=str(exc)
                client.cookies.clear()
                # Read this bounded local page again on every click. No client-supplied path/ID.
                res=await client.get(base+"/api/v1/library/search",params={"kind":"tracks","q":q,"offset":page*PAGE},headers=headers)
                if denied:=check(): return denied
                if len(res.content)>SEARCH_LIMIT: raise n.State("too_large")
                raw_page=n._json(res)
                tracks,total,more=_build_page(raw_page,page)
                favorite_tracks=[_favorite_track(t,original) for t,original in zip(tracks,raw_page["tracks"])] if can_favorite else []
                if favorite:
                    # Named local library track, not the (possibly unrelated) currently playing track.
                    expiry,slot,_=REF.fullmatch(body["ref"]).groups(); expiry,slot=int(expiry),int(slot)
                    if slot>=len(tracks) or expiry<=time.time():raise n.State("target_changed")
                    t=favorite_tracks[slot];before=not body["on"]
                    expected=_favorite_signature(scope,uid,q,page,total,slot,t,before,expiry)
                    record=_favorite_refs.get(body["ref"])
                    if record is None or not hmac.compare_digest(expected,record[1]):raise n.State("target_changed")
                    if await _favorite_states(client,base,headers,[t])!=[before]:raise n.State("target_changed")
                    if denied:=check():return denied
                    if expiry<=time.time():raise n.State("target_changed")
                    if _favorite_refs.pop(body["ref"],None)!=record:raise n.State("target_changed")
                    async def live_write(event,_):
                        if event.endswith("send_request_headers.started") and (check() is not None or expiry<=time.time()):
                            raise n.State("target_changed")
                    # Absolute desired state, never toggle. No retry on lost reply.
                    body_out={"key":"local:"+t["id"],"on":body["on"]}
                    if body["on"]:body_out["track"]=t
                    client.cookies.clear();sent=True
                    reply=n._json(await client.post(base+"/api/v1/favorites",headers=headers,json=body_out,
                                                   extensions={"trace":live_write}),write=True)
                    if reply.get("on") is not body["on"]:raise n.State("unknown")
                    if denied:=check():return denied
                    if await _favorite_states(client,base,headers,[t])!=[body["on"]]:raise n.State("unknown")
                    result={"state":"favorite_saved","account":name,"accountId":uid,"title":t["name"],"on":body["on"]}
                elif not write:
                    likes=None
                    if can_favorite:
                        try:
                            async with asyncio.timeout(2.5):likes=await _favorite_states(client,base,headers,tracks)
                        except (n.State,ValueError,httpx.HTTPError,TimeoutError): pass
                        if denied:=check():return denied
                    expires=int(time.time())+n.TTL
                    rows=[{"title":t["name"],"artists":[a["name"] for a in t.get("artists",[])],
                           "album":t.get("album",{}).get("name",""),
                           **({"targetKey":_sig(scope,"library-display-v1",[uid,state.device,state.revision,state.current_id,q,page,total,i,t])} if state else {}),
                           **({"favoriteKey":_sig(scope,"favorite-display-v1",[uid,q,page,total,i,favorite_tracks[i],likes[i]])} if likes is not None else {}),
                           **({"liked":likes[i],"favoriteRef":_issue_favorite_ref(scope,uid,q,page,total,i,favorite_tracks[i],likes[i],expires)} if likes is not None else {}),
                           **({"ref":_ref(scope,uid,state,q,page,total,i,t,expires)} if state is not None else {})}
                          for i,t in enumerate(tracks)]
                    result={"state":"ready","account":name,"accountId":uid,"page":page,"total":total,"more":more and page+1<PAGES,
                            **({"favoritesUnavailable":True} if can_favorite and likes is None else {}),"limited":total>PAGES*PAGE,"playerState":player_state,"rows":rows}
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
        result={"state":"unknown" if sent and favorite else str(exc)}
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


@router.post("/favorite")
async def set_local_favorite(service_id:str,request:Request):
    return await _route(request,service_id,False,favorite=True)
