"""Explicit administrator grant, bound to one version of one shared downloader."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import closing
import sqlite3
import time
from threading import RLock
from uuid import uuid4
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import auth, runtime_settings, config
from .contracts import RequestBodyError, json_object
from .integrations import store
from .shared_download_schema import GRANTS as G, EVENTS as E
from .sampling import coordinator

router=APIRouter()
# Sole authorized join, never selects any user's personal credential slot.
_JOIN=f"""FROM {G} g JOIN services s ON s.id=g.service_id AND s.download_revision=g.revision
 WHERE s.credential_mode='shared' AND s.adapter_id IN ('qbittorrent','aria2')
 AND s.shared_credentials_ciphertext IS NOT NULL"""
_MAX_GRANTS = 256
_baselines=OrderedDict()
# A status view grants no permission. It fences old forms even if the service
# returns to "not granted" and the actor later signs in again.
_views = OrderedDict()
_views_lock = RLock()


def forget_views(sid=None):
    with _views_lock:
        for nonce, (key, _) in list(_views.items()):
            if sid is None or key[0] == sid:
                _views.pop(nonce, None)


def issue_view(key):
    nonce = uuid4().hex
    with _views_lock:
        _views[nonce] = (key, time.monotonic()+300)
        while len(_views)>512: _views.popitem(last=False)
    return nonce


def consume_view(nonce,key):
    with _views_lock:
        record=_views.pop(nonce,None)
    return bool(record and record[0]==key and record[1]>=time.monotonic())


def enabled():
    return runtime_settings.get_bool("DOWNLOAD_ACTIVITY_BACKGROUND",config.DOWNLOAD_ACTIVITY_BACKGROUND)


def switch_on(db):
    r=db.execute("SELECT value_json FROM panel_runtime_settings WHERE key='DOWNLOAD_ACTIVITY_BACKGROUND'").fetchone()
    return (r[0] == "true") if r is not None else config.DOWNLOAD_ACTIVITY_BACKGROUND


def grants(after="", *, limit=8):
    if not enabled(): return []
    with auth._db(read_only=True) as db:
        return [tuple(r) for r in db.execute(f"SELECT s.id,g.revision,g.grant_id {_JOIN} AND s.id>? ORDER BY s.id LIMIT ?", (after,limit))]


def prune(now):
    bound=(now-store._COLLECTION_RETENTION,now)
    with auth._db(read_only=True) as db:
        if not db.execute(f"SELECT 1 FROM {E} WHERE at<? OR at>? LIMIT 1",bound).fetchone():return
    with closing(store._connect()) as db,db:
        db.execute(f"DELETE FROM {E} WHERE at<? OR at>?",bound)


def active(sid, rev):
    if not enabled(): return False
    with auth._db(read_only=True) as db:
        return db.execute(f"SELECT 1 {_JOIN} AND s.id=? AND g.revision=?", (sid,rev)).fetchone() is not None


def grant_row(ticket, *, secret=False):
    if not enabled(): return None
    cols="s.id,s.download_revision AS revision,s.adapter_id,s.base_url" + (",s.shared_credentials_ciphertext" if secret else "")
    with auth._db(read_only=True) as db:
        return db.execute(f"SELECT {cols} {_JOIN} AND s.id=? AND g.revision=? AND g.grant_id=?",ticket).fetchone()


class Revoked(Exception): pass


async def observe(ticket):
    from .integrations import runtime
    from .integrations.owned_services import aria2_data
    sid,revision,epoch=ticket
    def guard():
        if not grant_row(ticket): raise Revoked()
    try:
        async with asyncio.timeout(12), coordinator().adapters:
            row=grant_row(ticket,secret=True)
            if not row: return
            service={k:row[k] for k in ("id","base_url","adapter_id","revision")}
            credentials=store._decode_credentials(row["shared_credentials_ciphertext"],sid,"shared")
            if service["adapter_id"]=="qbittorrent":
                r=await runtime._qbittorrent(service,None,credentials,activity_sample=True,read_guard=guard)
            else:
                r=await aria2_data(service,credentials,observation_user=("shared-grant",epoch),read_guard=guard,observation_only=True)
            guard()
            current=r.get("_download_observation") if r.get("state")=="healthy" else None
            if not isinstance(current,dict):
                _baselines.pop(ticket,None);return
            prior=_baselines.pop(ticket,{})
            following,completed=store.download_transition(prior,current)
            _baselines[ticket]=following
            store.trim_download_pool(_baselines,personal=False)
            if completed:
                now=int(time.time())
                with closing(store._connect()) as db,db:
                    # The check and insert are the same write statement.
                    db.execute(f"""INSERT INTO {E}(id,service_id,revision,grant_id,at)
                      SELECT ?,s.id,g.revision,g.grant_id,? {_JOIN} AND s.id=? AND g.revision=? AND g.grant_id=?""",
                      (uuid4().hex,now,*ticket))
                    db.execute(f"DELETE FROM {E} WHERE at<? OR at>?",(now-store._COLLECTION_RETENTION,now))
                    db.execute(f"DELETE FROM {E} WHERE rowid IN (SELECT rowid FROM {E} ORDER BY at DESC,rowid DESC LIMIT -1 OFFSET 512)")
    except (Revoked,TimeoutError,ValueError,sqlite3.Error,store.CredentialUnreadable):
        _baselines.pop(ticket,None)


def shared_events(user, visible, now, limit):
    if not enabled(): return []
    allowed={v["id"]:v.get("download_revision",v.get("config_revision",v.get("revision"))) for v in visible if isinstance(v,dict) and v.get("id")}
    if not allowed: return []
    with auth._db(read_only=True) as db:
        rows=db.execute(f"""SELECT e.id,e.service_id,e.revision,e.at,s.name,s.visibility,s.allowed_groups_json,s.adapter_id
          FROM {E} e JOIN {G} g ON e.service_id=g.service_id AND e.grant_id=g.grant_id AND e.revision=g.revision
          JOIN services s ON s.id=e.service_id AND s.download_revision=g.revision WHERE s.credential_mode='shared'
          AND s.adapter_id IN ('qbittorrent','aria2') AND s.shared_credentials_ciphertext IS NOT NULL
          AND e.at BETWEEN ? AND ? ORDER BY e.at DESC,e.rowid DESC LIMIT 512""",(now-store._COLLECTION_RETENTION,now)).fetchall()
    import json
    result=[]
    for r in rows:
        if allowed.get(r["service_id"])!=r["revision"]:continue
        if not store.can_access({"adapter_id":r["adapter_id"],"visibility":r["visibility"],"allowed_groups":json.loads(r["allowed_groups_json"])},user):continue
        result.append((r["at"],{"id":"shared-completion-"+r["id"],"tone":"ok","title":r["name"]+" 下载完成",
                "time":time.strftime("%m-%d %H:%M",time.localtime(r["at"])), "at":r["at"],
                "meta":"共享实例中有任务从未完成转为完成；不代表某个家庭成员的操作。"}))
        if len(result)>=limit:break
    return result


def response(payload,status=200):
    return JSONResponse(payload,status_code=status,headers={"cache-control":"private, no-store"})


@router.api_route("/api/services/{sid}/shared-download-observation", methods=["GET","PUT"])
async def grant_api(sid:str,request:Request):
    user=request.state.user
    def owner():
        return (user.get("role")=="admin" and request.headers.get("X-NAS-User-ID")==user["id"] and
                auth.session_user(request.cookies.get(auth.SESSION_COOKIE),read_only=True)==user)
    if not owner():return response({"error":"admin_required"},403)
    body=None
    if request.method=="PUT":
        if request.headers.get("content-type","").split(";")[0]!="application/json":
            return response({"error":"expected_json"},415)
        try:body=await json_object(request,limit=320,invalid_shape="invalid_grant")
        except RequestBodyError as e:return e.response()
        if (set(body)!={"enabled","expected","view"} or not isinstance(body["view"],str) or len(body["view"])!=32 or type(body["enabled"]) is not bool or
                body["expected"] is not None and (not isinstance(body["expected"],str) or len(body["expected"])!=32)):
            return response({"error":"invalid_grant"},400)
    if not owner():return response({"error":"admin_required"},403)
    with closing(store._connect()) as db,db:
        # Serialize grant reads (which issue expiring views) with revocation.
        # Admin UI only; lock contention must not stall unrelated ASGI clients.
        db.execute("PRAGMA busy_timeout=75")
        try: db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:return response({"error":"temporarily_unavailable"},503)
        if not owner():return response({"error":"admin_required"},403)
        service=db.execute("SELECT revision,download_revision,adapter_id,credential_mode,shared_credentials_ciphertext IS NOT NULL AS configured FROM services WHERE id=?",(sid,)).fetchone()
        if not service or service["adapter_id"] not in ("qbittorrent","aria2") or service["credential_mode"]!="shared":return response({"error":"shared_downloader_required"},409)
        rev=service["download_revision"]
        if request.headers.get("X-NAS-Service-Revision")!=str(service["revision"]):return response({"error":"changed"},409)
        row=db.execute(f"SELECT grant_id FROM {G} WHERE service_id=? AND revision=?",(sid,rev)).fetchone()
        old=row[0] if row else None
        key=(sid,service["revision"],user["id"],auth._hash(request.cookies.get(auth.SESSION_COOKIE)))
        if body is not None:
            if not consume_view(body["view"],key) or old!=body["expected"]:return response({"error":"changed"},409)
            if body["enabled"] and (not service["configured"] or not switch_on(db)):return response({"error":"enable_background_and_add_shared_credentials_first"},409)
            if bool(old)!=body["enabled"]:
                if body["enabled"] and db.execute(f"SELECT COUNT(*) {_JOIN}").fetchone()[0]>=_MAX_GRANTS:
                    return response({"error":"shared_observer_capacity"},409)
                forget_views(sid)
                db.execute(f"DELETE FROM {E} WHERE service_id=?",(sid,))
                db.execute(f"DELETE FROM {G} WHERE service_id=?",(sid,))
                for k in list(store._DOWNLOAD_OBSERVATIONS):
                    if k[0]==sid: store._DOWNLOAD_OBSERVATIONS.pop(k,None)
                db.execute(f"DELETE FROM {G} WHERE NOT EXISTS (SELECT 1 FROM services s WHERE s.id={G}.service_id AND s.download_revision={G}.revision)")
                db.execute(f"DELETE FROM {E} WHERE NOT EXISTS (SELECT 1 FROM {G} g WHERE g.grant_id={E}.grant_id AND g.service_id={E}.service_id)")
                old=uuid4().hex if body["enabled"] else None
                if old:db.execute(f"INSERT INTO {G}(service_id,revision,grant_id) VALUES(?,?,?)",(sid,rev,old))
                store._audit(db,user["id"],"service.shared_download_observation",sid,{"enabled":bool(old)})
        return response({"grant":old,"view":issue_view(key),"background":switch_on(db),"configured":bool(service["configured"])})
