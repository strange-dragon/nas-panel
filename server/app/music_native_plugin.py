"""Explicit read/point-to-play integration for explicitly reviewed 云音桥 releases.

No arbitrary plugin invocation, settings/login, stream URL, provider favorite
mutation or untrusted raw IDs. The underlying plugin account cannot be CAS-
locked across API calls; verify it before/after, and never promise audio or
perform cloud account mutations. Existing queue/local grants remain unchanged.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import json
import re
import secrets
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
from .music_native_library import _queue_ids
from .sampling import coordinator

router=APIRouter(prefix="/api/services/{service_id}/music-control/native/plugin")
SOURCE="purewhite.unlock"
VERSION="0.5.9"
# Reviewed upstream tags strange-dragon/ypm_plugin_whole v0.5.8 / v0.5.9.
# Their account/search/playlists/isLiked exports and sanitized track shape agree.
# 0.5.8 playlist() lacks 0.5.9's post-fetch session guard; browse only.
# No stable plugin API version is advertised. Do not infer a contract from
# semver (or accept unknown releases merely because export names look similar).
_READ_OPS=frozenset({"account","search","playlists","playlist","isLiked"})
_CONTRACTS={"0.5.8":_READ_OPS,VERSION:_READ_OPS|{"stream"}}
PROVIDER_ID=re.compile(r"[1-9][0-9]{0,19}")
REF=re.compile(r"[a-f0-9]{32}\.[a-f0-9]{64}")
DISPLAY_KEY=re.compile(r"[a-f0-9]{64}")
CLOUD_SEARCH_LIMIT=30
# 云音桥 0.5.9 starts the first remote 30-row request concurrently with
# a possible partial (<30) local page, so offset=0 can contain up to 59 rows.
SEARCH_RESPONSE_LIMIT=59
PAGE=40
MAX_OFFSET=10000
MAX_PLAYLISTS=1000
MAX_TRACKS=5000
# Reviewed playlist() exports return one full list, not remote pages. Store only
# packed, sanitized pages (at most four resident snapshots); decode a single
# page for continuation instead of retaining thousands of Python dictionaries.
SNAPSHOT_BYTES=4*1024*1024
READ_TTL=90
PLAY_TTL=40
BROWSE_IDLE=3*60
BROWSE_MAX=30*60
BROWSE_RECHECK=90
_browse_clock=time.monotonic


@dataclass(frozen=True)
class Ref:
    scope: tuple
    uid: int
    provider: str
    kind: str
    expires: int
    payload: dict


_refs: OrderedDict[str,Ref]=OrderedDict()
@dataclass
class Browse:
    scope: tuple
    uid: int
    provider: str
    seed: str
    playlist: dict
    snapshot: dict
    idle: float
    hard: float
    check_at: float

# Separate small LRU: issuing thousands of short-lived track selections must
# not evict an active browse session halfway through a 5,000-row playlist.
_snapshots: OrderedDict[str,Browse]=OrderedDict()


def _seal(scope,uid,provider,kind,payload,expires,nonce):
    return _sig(scope,"plugin-cloud-v1",[uid,provider,kind,payload,expires,nonce])


def _issue(scope,uid,provider,kind,payload,ttl):
    expires=int(time.time())+ttl
    nonce=secrets.token_hex(16)
    key=nonce+"."+_seal(scope,uid,provider,kind,payload,expires,nonce)
    while len(_refs)>=2048:
        _refs.popitem(last=False)
    _refs[key]=Ref(scope,uid,provider,kind,expires,payload)
    return key


def _resolve(key,scope,uid,provider,kind):
    if not isinstance(key,str) or not REF.fullmatch(key):raise n.State("invalid_request")
    record=_refs.get(key)
    if (not record or (record.scope,record.uid,record.provider,record.kind)!=(scope,uid,provider,kind)
            or record.expires<=time.time()
            or not hmac.compare_digest(key.split(".")[1],_seal(scope,uid,provider,kind,record.payload,record.expires,key.split(".")[0]))):
        raise n.State("target_changed")
    return record


def _id(v):
    if not isinstance(v,str) or not PROVIDER_ID.fullmatch(v):raise n.State("unavailable")
    return v


def _label(v,maxlen=120):
    value=n._text(v,"",maxlen)
    if not value:raise n.State("unavailable")
    return value


def _track(row):
    if not isinstance(row,dict) or row.get("source")!=SOURCE:raise n.State("unavailable")
    key=_id(row.get("id"))
    name=_label(row.get("name"))
    duration=row.get("duration",0)
    unavailable=row.get("unavailable",False)
    artists=row.get("artists",[]);album=row.get("album",{})
    if (type(duration) is not int or not 0<=duration<=2147483647 or type(unavailable) is not bool
            or not isinstance(artists,list) or len(artists)>128 or not isinstance(album,dict)):
        raise n.State("unavailable")
    # Deliberately reconstruct a bounded Track, not forward raw URLs, images,
    # credentials, additional fields or provider-supplied stream parameters.
    def credit(a):
        if not isinstance(a,dict):raise n.State("unavailable")
        v={"name":_label(a.get("name"),80)}
        if isinstance(a.get("id"),str) and PROVIDER_ID.fullmatch(a["id"]):v["id"]=a["id"]
        return v
    result={"source":SOURCE,"id":key,"name":name,"duration":duration,"unavailable":unavailable,
            "artists":[credit(a) for a in artists[:8]]}
    if album.get("name"):
        result["album"]=credit(album)
    return result


def _search(data):
    if not isinstance(data,dict) or type(data.get("more")) is not bool:raise n.State("unavailable")
    rows=data.get("tracks")
    if not isinstance(rows,list) or len(rows)>SEARCH_RESPONSE_LIMIT or (not rows and data["more"]):
        raise n.State("unavailable")
    tracks=[]
    seen=set()
    for index,row in enumerate(rows):
        # This release mixes local and cloud results. Local rows are counted,
        # never projected; malformed cloud rows retain only their original slot.
        if isinstance(row,dict) and row.get("source")==SOURCE:
            key=row.get("id")
            if isinstance(key,str) and key.startswith("local:"):continue
        try:t=_track(row)
        except n.State:t=None
        if t is not None:
            if t["id"] in seen:raise n.State("ambiguous_track")
            seen.add(t["id"])
        tracks.append((index,t))
    if len(tracks)>CLOUD_SEARCH_LIMIT:raise n.State("unavailable")
    return tracks,len(rows),data["more"]


def _playlist_rows(data):
    if not isinstance(data,list) or len(data)>MAX_PLAYLISTS:raise n.State("too_large")
    rows=[]
    ids=set()
    for item in data:
        if not isinstance(item,dict):raise n.State("unavailable")
        key=_id(item.get("id"))
        count=item.get("trackCount")
        if (key in ids or type(item.get("mine")) is not bool or type(item.get("saved")) is not bool
                or (count is not None and (type(count) is not int or not 0<=count<2**31))):
            raise n.State("unavailable")
        ids.add(key)
        rows.append({"id":key,"name":_label(item.get("name")),"count":count,
                     "mine":item.get("mine") is True,"saved":item.get("saved") is True})
    return rows


def _detail(data,playlist):
    if not isinstance(data,dict) or data.get("id")!=playlist["id"] or _label(data.get("name"))!=playlist["name"]:
        raise n.State("target_changed")
    tracks=data.get("tracks")
    if not isinstance(tracks,list):raise n.State("unavailable")
    if len(tracks)>MAX_TRACKS:raise n.State("too_large")
    total=len(tracks)
    count=data.get("trackCount")
    if count is not None and (type(count) is not int or not total<=count<2**31):
        raise n.State("unavailable")
    pages=[]; digest=hashlib.sha256(); size=0
    for start in range(0,total,PAGE):
        rows=[]
        for row in tracks[start:start+PAGE]:
            try: rows.append(_track(row))
            except n.State:
                # Keep original slot numbers, never forward malformed metadata, and
                # don't issue an action handle or a provider lookup for this slot.
                rows.append(None)
        packed=json.dumps(rows,ensure_ascii=False,separators=(",",":")).encode()
        size+=len(packed)
        if size>SNAPSHOT_BYTES:raise n.State("too_large")
        digest.update(packed);pages.append(packed)
    return {"pages":pages,"length":total,"count":count,"name":playlist["name"],"digest":digest.hexdigest()}


def _slice(snap,offset,limit):
    # Clients can request a non-page-aligned offset; need at most two pages.
    if offset>=snap["length"]:return []
    first,index=divmod(offset,PAGE)
    rows=json.loads(snap["pages"][first])[index:index+limit]
    if len(rows)<limit and first+1<len(snap["pages"]):
        rows.extend(json.loads(snap["pages"][first+1])[:limit-len(rows)])
    return rows


def _offset(v):
    if type(v) is not int or not 0<=v<=MAX_OFFSET:raise n.State("invalid_request")
    return v


def _read_query(body):
    if set(body)!={"q","offset"} or not isinstance(body.get("q"),str) or not 1<=len(body["q"].strip())<=80 or len(body["q"])>80 or not body["q"].isprintable():
        raise n.State("invalid_request")
    return body["q"].strip(),_offset(body["offset"])


def _validate_request(op,body):
    # Reject malformed calls before any network or lazy plugin initialization.
    if op=="search":
        _read_query(body);return
    if op=="playlists" and set(body)=={"offset"}:
        _offset(body["offset"]);return
    if op=="playlist" and set(body)=={"ref","offset","snapshot"}:
        offset=_offset(body["offset"])
        if (isinstance(body["ref"],str) and REF.fullmatch(body["ref"]) and
                ((body["snapshot"] is None and offset==0) or
                 (isinstance(body["snapshot"],str) and REF.fullmatch(body["snapshot"])))):
            return
    if op=="playlist" and set(body)=={"playlistKey","offset"}:
        _offset(body["offset"])
        if isinstance(body["playlistKey"],str) and DISPLAY_KEY.fullmatch(body["playlistKey"]):
            return
    if (op=="play" and set(body)=={"ref","intentId"} and isinstance(body["ref"],str)
            and REF.fullmatch(body["ref"]) and isinstance(body["intentId"],str) and n.ID.fullmatch(body["intentId"])):
        return
    raise n.State("invalid_request")


class Context:
    def __init__(self,client,base,headers,scope,check,uid,account):
        self.client,self.base,self.headers,self.scope,self.check=client,base,headers,scope,check
        self.uid,self.account=uid,account
        self.provider=None
        self.provider_name=None
        self.exports=set()
        self.sent=False

    def live(self):
        if self.check() is not None:raise n.State("target_changed")

    async def request(self,path,body=None,*,write=False):
        self.live()
        self.client.cookies.clear()
        if body is None:
            res=await self.client.get(self.base+path,headers=self.headers)
        else:
            async def no_alternate(_event,_info):pass
            if write:self.sent=True
            res=await self.client.post(self.base+path,headers=self.headers,json=body,extensions={"trace":no_alternate})
        self.live()
        return n._json(res,write=write)

    async def read_contract(self):
        # Fixed plugin list is user-initiated only; this call may initialize
        # the user's installed plugin. No manifest settings leave the server.
        raw=await self.request("/api/v1/plugins/list",{})
        plugins=raw.get("plugins")
        if not isinstance(plugins,list) or len(plugins)>128:raise n.State("unsupported_plugin")
        hits=[p for p in plugins if isinstance(p,dict) and p.get("id")==SOURCE]
        if len(hits)!=1:raise n.State("unsupported_plugin")
        item=hits[0];manifest=item.get("manifest");exports=item.get("exports")
        if (not isinstance(manifest,dict) or manifest.get("id")!=SOURCE or not isinstance(manifest.get("version"),str) or manifest["version"] not in _CONTRACTS
                or item.get("stopped") is not None or not isinstance(exports,list) or len(exports)>128
                or not all(isinstance(v,str) and 0<len(v)<=64 for v in exports)):
            raise n.State("unsupported_plugin")
        version=manifest["version"]
        return version,tuple(sorted(set(exports)&_CONTRACTS[version]))

    async def init_plugin(self):
        self.contract=await self.read_contract()
        self.exports=set(self.contract[1])
        self.scope=(*self.scope,*self.contract)
        self.provider,self.provider_name=await self.read_provider()

    async def invoke(self,op,params):
        # This is a closed switch, never a generic invoke proxy. No like setter
        # because reviewed plugin lacks atomic expectedProviderAccount support.
        if op not in {"account","search","playlists","playlist","isLiked"} or op not in self.exports:
            raise n.State("unsupported_plugin")
        raw=await self.request("/api/v1/plugins/"+SOURCE+"/invoke",{"op":op,"params":params})
        if "error" in raw or raw.get("stopped") is not None or raw.get("openUrls") or raw.get("uiToasts") or "data" not in raw:
            raise n.State("unavailable")
        return raw["data"]

    async def read_provider(self):
        data=await self.invoke("account",{})
        if data is None:raise n.State("plugin_sign_in")
        if not isinstance(data,dict):raise n.State("invalid_provider")
        try:return _id(data.get("id")),_label(data.get("name"),64)
        except n.State:raise n.State("invalid_provider")

    async def check_provider(self):
        provider,name=await self.read_provider()
        if provider!=self.provider:raise n.State("target_changed")
        self.provider_name=name

    async def session(self,*,allow_empty=True):
        raw=await self.request("/api/v1/playback/session")
        state,_=n._session(raw,None,allow_empty=allow_empty)
        return state,raw

    async def get_playlist(self,playlist):
        return _detail(await self.invoke("playlist",{"id":playlist["id"]}),playlist)

    async def find_playlist(self,playlist):
        # Verify current account's playlist list before using the signed ID.
        matches=[p for p in _playlist_rows(await self.invoke("playlists",{})) if p["id"]==playlist["id"]]
        if len(matches)!=1 or matches[0]["name"]!=playlist["name"]:raise n.State("target_changed")
        return matches[0]

    async def check_membership(self,playlist,snapref):
        try:
            if await self.find_playlist(playlist)!=playlist:raise n.State("target_changed")
        except n.State as exc:
            if str(exc)=="target_changed":_snapshots.pop(snapref,None)
            raise

    async def likes(self,tracks):
        if not tracks or "isLiked" not in self.exports:return None
        ids=list(dict.fromkeys(t["id"] for _,t in tracks))
        try:
            async with asyncio.timeout(4):
                data=await self.invoke("isLiked",{"ids":ids})
            if not isinstance(data,dict) or set(data)!=set(ids) or not all(type(v) is bool for v in data.values()):
                return None
            return data
        except (n.State,httpx.HTTPError,TimeoutError,ValueError):
            self.live()
            return None

    def issue(self,kind,payload,ttl=READ_TTL):
        return _issue(self.scope,self.uid,self.provider,kind,payload,ttl)

    def resolve(self,key,kind):
        return _resolve(key,self.scope,self.uid,self.provider,kind)

    def playlist_key(self,playlist):
        # A non-authorizing screen selector. Unlike a short-lived action or
        # cached browse reference it identifies ONLY the same playlist in the
        # currently verified account's list, even after cache eviction/restart.
        # Scope includes Panel user, service, credential revision and contract.
        # Never use this comparison key to bypass current account/list checks.
        return _sig(self.scope,"plugin-playlist-display-v1",[self.uid,self.provider,playlist["id"]])

    def playlist_version(self,playlist,snap):
        return _sig(self.scope,"plugin-playlist-version-v1",[self.uid,self.provider,playlist,snap["digest"],snap["count"]])

    @staticmethod
    def queue_digest(raw):
        # Also bind the selection to the actual complete order, not only the
        # visible queue page; the same authority revision with changed IDs is
        # not silently considered a retry on the same target.
        queue=raw["session"]["snapshot"]["tracks"]
        return hashlib.sha256(json.dumps(_queue_ids(queue),ensure_ascii=True,separators=(",",":")).encode()).hexdigest()

    def view(self):
        return {"state":"ready","account":self.account,"accountId":self.uid,"provider":self.provider_name,
                "accountKey":_sig(self.scope,"plugin-account-display-v1",[self.uid,self.provider])}

    async def track_page(self,tracks,context):
        # Page projection does not require an active playback client. When
        # absent/unready, return browse-only data and never a point-to-play ref.
        state=None;queue_digest=None
        player="browse_only" if "stream" not in _CONTRACTS[self.contract[0]] else "unsupported"
        if "stream" in self.exports:
            try:
                state,raw=await self.session()
                queue_digest=self.queue_digest(raw)
                player="ready"
            except n.State as exc:
                if str(exc) not in {"no_player","unsupported","too_large","unavailable"}:raise
                state=None;player=str(exc)
        likes=await self.likes([(i,t) for i,t in tracks if t is not None])
        await self.check_provider()
        rows=[]
        for slot,t in tracks:
            if t is None:
                rows.append({"title":"无法读取的曲目","artists":[],"album":"","unavailable":True})
                continue
            row={"title":t["name"],"artists":[a["name"] for a in t["artists"]],
                 "album":t.get("album",{}).get("name",""),"unavailable":t["unavailable"]}
            if likes is not None:row["liked"]=likes[t["id"]]
            if state is not None and not t["unavailable"]:
                target={"context":context,"slot":slot,"track":t,"device":state.device,
                        "revision":state.revision,"current":state.current_id,"queueDigest":queue_digest}
                row["ref"]=self.issue("track",target,PLAY_TTL)
                # Read-only screen identity (NOT an accepted command reference).
                row["targetKey"]=_sig(self.scope,"plugin-display-v1",[self.uid,self.provider,target])
            rows.append(row)
        return {"rows":rows,"playerState":player,"favoritesUnavailable":likes is None and bool(tracks)}

    async def search(self,body):
        q,offset=_read_query(body)
        tracks,count,more=_search(await self.invoke("search",{"query":q,"kind":"tracks","offset":offset}))
        page=await self.track_page(tracks,{"kind":"search","q":q,"offset":offset})
        return {**self.view(),**page,"offset":offset,"skippedLocal":count-len(tracks),
                "nextOffset":offset+count if more and offset+count<=MAX_OFFSET else None,
                "limited":more and offset+count>MAX_OFFSET}

    async def playlists(self,body):
        if set(body)!={"offset"}:raise n.State("invalid_request")
        offset=_offset(body["offset"])
        rows=_playlist_rows(await self.invoke("playlists",{}))
        await self.check_provider()
        total=len(rows)
        if offset>total:raise n.State("target_changed")
        out=[{**{k:p[k] for k in ("name","count","mine","saved")},"ref":self.issue("playlist",p),"playlistKey":self.playlist_key(p)} for p in rows[offset:offset+PAGE]]
        return {**self.view(),"rows":out,"offset":offset,"count":total,"nextOffset":offset+len(out) if offset+len(out)<total else None}

    async def detail(self,body):
        offset=_offset(body["offset"])
        recovering=set(body)=={"playlistKey","offset"}
        if not recovering and set(body)!={"ref","offset","snapshot"}:raise n.State("invalid_request")
        seed,snapref=body.get("ref"),body.get("snapshot")
        now=_browse_clock()
        opening=snapref is None
        if opening:
            if recovering:
                key=body["playlistKey"]
                if not isinstance(key,str) or not DISPLAY_KEY.fullmatch(key):raise n.State("invalid_request")
                # Recovery is always a new, currently authorized read. Search
                # only the verified provider's own current playlist collection;
                # do NOT resurrect old browse state or trust a caller's raw ID.
                candidates=_playlist_rows(await self.invoke("playlists",{}))
                await self.check_provider()
                matches=[p for p in candidates if hmac.compare_digest(self.playlist_key(p),key)]
                if len(matches)!=1:raise n.State("target_changed")
                current=playlist=matches[0]
                seed=self.issue("playlist",playlist)
            else:
                if offset!=0:raise n.State("invalid_request")
                playlist=self.resolve(seed,"playlist").payload
                current=await self.find_playlist(playlist)
                if current!=playlist:raise n.State("target_changed")
                await self.check_provider()
            snap=await self.get_playlist(current)
            await self.check_provider()
            if recovering and offset>=snap["length"]:
                # A shortened playlist may no longer have the old page. Return
                # its last existing page; the UI must not play a replaced slot.
                offset=max(0,(snap["length"]-1)//PAGE*PAGE)
            nonce=secrets.token_hex(16)
            snapref=nonce+"."+_sig(self.scope,"plugin-browse-v1",[self.uid,self.provider,seed,snap["digest"],nonce])
            view=Browse(self.scope,self.uid,self.provider,seed,playlist,snap,now+BROWSE_IDLE,
                        now+BROWSE_MAX,now+BROWSE_RECHECK)
        else:
            view=_snapshots.get(snapref)
            if (not view or (view.scope,view.uid,view.provider,view.seed)!=(self.scope,self.uid,self.provider,seed)
                    or now>=min(view.idle,view.hard)):
                raise n.State("target_changed")
            playlist,snap=view.playlist,view.snapshot
            if offset>snap["length"]:raise n.State("target_changed")
            await self.check_membership(playlist,snapref)
            # The upstream only offers full detail, no ETag or conditional page
            # API. Browse one immutable projection; periodically recheck its digest,
            # and ALWAYS reread before applying any playback command.
            if now>=view.check_at:
                fresh=await self.get_playlist(playlist)
                if (fresh["digest"],fresh["count"])!=(snap["digest"],snap["count"]):
                    _snapshots.pop(snapref,None);raise n.State("target_changed")
        total=snap["length"]
        page=await self.track_page(list(enumerate(_slice(snap,offset,PAGE),offset)),
                    {"kind":"playlist","playlist":playlist,"digest":snap["digest"]})
        await self.check_membership(playlist,snapref)
        if await self.read_contract()!=self.contract:
            _snapshots.pop(snapref,None);raise n.State("target_changed")
        await self.check_provider()
        # Recheck the IN-FLIGHT lease before returning data or extending idle:
        # another tab can evict/invalidate it, or it can expire while upstream runs.
        end=_browse_clock()
        if end>=min(view.idle,view.hard):raise n.State("target_changed")
        if opening:
            # Failed opens never displace another user's valid snapshot.
            self.resolve(seed,"playlist")
            if len(_snapshots)>=4:_snapshots.popitem(last=False)
            _snapshots[snapref]=view
        elif _snapshots.get(snapref) is not view:
            raise n.State("target_changed")
        if now>=view.check_at:view.check_at=end+BROWSE_RECHECK
        view.idle=min(view.hard,end+BROWSE_IDLE)
        _snapshots.move_to_end(snapref)
        return {**self.view(),**page,"playlist":snap["name"],"offset":offset,"snapshot":snapref,"count":total,
                "playlistKey":self.playlist_key(playlist),"playlistVersion":self.playlist_version(playlist,snap),"playlistRef":seed,
                "reportedTotal":snap["count"],"partial":snap["count"] is None or snap["count"]>total,
                "nextOffset":offset+len(page["rows"]) if offset+len(page["rows"])<total else None}

    async def play(self,body):
        if (set(body)!={"ref","intentId"} or not isinstance(body["intentId"],str) or not n.ID.fullmatch(body["intentId"])):
            raise n.State("invalid_request")
        if "stream" not in self.exports:raise n.State("unsupported_plugin")
        record=self.resolve(body["ref"],"track")
        payload=record.payload;context=payload["context"];slot=payload["slot"]
        state,raw=await self.session()
        if ((state.device,state.revision,state.current_id)!=(payload["device"],payload["revision"],payload["current"])
                or self.queue_digest(raw)!=payload.get("queueDigest")):
            raise n.State("target_changed")
        if context["kind"]=="search":
            tracks,_,_=_search(await self.invoke("search",{"query":context["q"],"kind":"tracks","offset":context["offset"]}))
            matches=[t for i,t in tracks if i==slot]
        else:
            playlist=await self.find_playlist(context["playlist"]);fresh=await self.get_playlist(playlist)
            if fresh["digest"]!=context["digest"]:raise n.State("target_changed")
            matches=_slice(fresh,slot,1)
        if len(matches)!=1 or matches[0] is None or matches[0]!=payload["track"] or matches[0]["unavailable"]:raise n.State("target_changed")
        await self.check_provider()
        track=matches[0];identity=[SOURCE,track["id"]]
        queue=raw["session"]["snapshot"]["tracks"]
        expected_order=_queue_ids(queue)
        existing=[i for i,key in enumerate(expected_order) if key==tuple(identity)]
        if len(existing)>1:raise n.State("ambiguous_track")
        if existing and n._text(queue[existing[0]].get("name"),"")!=track["name"]:raise n.State("target_changed")
        if not existing and state.count>=n.MAX_ROWS:raise n.State("too_large")
        index=existing[0] if existing else (state.current+1 if state.count else 0)
        if not existing:expected_order.insert(index,tuple(identity))
        # Re-read exact active device/revision immediately before CAS; the
        # native API performs authoritative queue revision/lease CAS itself.
        live,live_raw=await self.session()
        if (live!=state or _queue_ids(live_raw["session"]["snapshot"]["tracks"])!=_queue_ids(queue)):
            raise n.State("target_changed")
        if await self.read_contract()!=self.contract:raise n.State("target_changed")
        await self.check_provider()
        self.live()
        if record.expires<=time.time() or _refs.pop(body["ref"],None)!=record:raise n.State("target_changed")
        command={"action":"playTrack","expectedRevision":state.revision,
                 "intentId":_sig(self.scope,"plugin-play-intent-v1",[self.uid,self.provider,body["intentId"]]),
                 "payload":{"track":track}}
        raw=await self.request("/api/v1/playback/authority/intent",command,write=True)
        try:
            after,_=n._session(raw,None)
            if (after.device!=state.device or after.revision!=state.revision+1 or after.current!=index
                    or after.current_id!=identity or after.count!=len(expected_order)
                    or _queue_ids(raw["session"]["snapshot"]["tracks"])!=expected_order
                    or raw["session"]["snapshot"].get("playing") is not True):
                raise n.State("unknown")
            if await self.read_contract()!=self.contract:raise n.State("unknown")
            await self.check_provider()
        except n.State:raise n.State("unknown") from None
        return {**self.view(),"state":"applied",
                "title":track["name"],"inserted":not bool(existing)}


async def _run(sid,request,op):
    user=request.state.user
    service=store.get_service(sid,user["id"])
    if (not service or service.get("adapter_id")!="webmusic" or service.get("credential_mode")!="per-user"
            or not store.can_access(service,user)):
        return JSONResponse({"error":"service_not_found"},status_code=404)
    rev=service["revision"];scope=(user["id"],sid,rev);check=lambda:n.guard(request,sid,user,rev)
    if request.headers.get("X-NAS-User-ID")!=user["id"] or request.headers.get("X-NAS-Service-Revision")!=str(rev):
        return JSONResponse({"error":"service_changed"},status_code=409)
    if request.query_params or request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
        return JSONResponse({"error":"expected_json"},status_code=415)
    if denied:=check():return denied
    try:body=await json_object(request,limit=2048,invalid_shape="invalid_request")
    except RequestBodyError as exc:return exc.response()
    ctx=None
    try:
        _validate_request(op,body)
        token=store.load_music_plugin_token(sid,user["id"],expected_revision=rev)
        if not token:raise n.State("not_configured")
        if token!=store.load_music_native_token(sid,user["id"],expected_revision=rev) or not n.TOKEN.fullmatch(token):
            raise n.State("not_authorized")
        base=service["base_url"].rstrip("/")
        if urlsplit(base).scheme!="https":raise n.State("http_credentials_blocked")
        headers={"Authorization":"Bearer "+token,"Accept":"application/json"}
        async with asyncio.timeout(24),coordinator().adapters:
            async with await upstream_client(base,credentials=True,timeout=httpx.Timeout(8,connect=3),limit=n.MAX_BODY) as client:
                if denied:=check():return denied
                uid,name=await n._identity(client,base,headers)
                if denied:=check():return denied
                headers["X-YPM-Account"]=str(uid)
                ctx=Context(client,base,headers,scope,check,uid,name)
                await ctx.init_plugin()
                # Fixed route-to-method dispatch, not caller-provided names.
                method={"search":ctx.search,"playlists":ctx.playlists,"playlist":ctx.detail,"play":ctx.play}[op]
                result=await method(body)
    except n.State as exc:
        result={"state":"unknown" if ctx and ctx.sent else str(exc)}
    except httpx.RequestError as exc:
        # The pinned transport enforces this ceiling before reading/parsing an
        # oversized body. Surface an actionable read boundary, not a false 0.
        result={"state":"unknown" if ctx and ctx.sent else
                "too_large" if str(exc)=="upstream response too large" else "unavailable"}
    except (ValueError,httpx.HTTPError,TimeoutError,store.CredentialUnreadable,store.ServiceChanged,RecursionError):
        result={"state":"unknown" if ctx and ctx.sent else "unavailable"}
    if denied:=check():return denied
    return JSONResponse(result,headers={"Cache-Control":"no-store"})


@router.post("/search")
async def search(service_id:str,request:Request):return await _run(service_id,request,"search")

@router.post("/playlists")
async def playlists(service_id:str,request:Request):return await _run(service_id,request,"playlists")

@router.post("/playlist")
async def playlist(service_id:str,request:Request):return await _run(service_id,request,"playlist")

@router.post("/play")
async def play(service_id:str,request:Request):return await _run(service_id,request,"play")
