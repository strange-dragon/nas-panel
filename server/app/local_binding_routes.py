"""Panel-local self-service revocation. Never decrypt, issue, bind or log in."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from contextlib import closing
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from . import auth, config
from .contracts import RequestBodyError, json_object
from .integrations import store

router=APIRouter(prefix="/api/me/browser-bindings")
_PAGE=32


def _ref(uid: str, sid: str, rev: int) -> str:
    data=json.dumps(["local-binding-ref-v1",uid,sid,rev],separators=(",",":")).encode()
    return hmac.new(config.SESSION_SECRET.encode(),data,hashlib.sha256).hexdigest()


def _response(code, status):
    return JSONResponse({"error":code},status_code=status)


def _live(request,user):
    return (request.headers.getlist("x-nas-user-id")==[user["id"]]
            and auth.session_user(request.cookies.get(auth.SESSION_COOKIE),read_only=True)==user)


@router.get("")
async def list_own(request: Request):
    user=request.state.user
    start=request.query_params.get("offset","0")
    if not re.fullmatch(r"(0|[1-9][0-9]{0,8})",start):
        return _response("invalid_page",400)

    def read():
        with closing(store._connect()) as db:
            # Never select ciphertext, target hash, upstream account ID or address.
            rows=db.execute("""SELECT b.service_id,b.revision,s.name,s.adapter_id,s.visibility,s.allowed_groups_json
                FROM browser_service_bindings b LEFT JOIN services s ON s.id=b.service_id
                WHERE b.user_id=? ORDER BY b.revision,b.service_id LIMIT ? OFFSET ?""",
                (user["id"],_PAGE+1,int(start))).fetchall()
        items=[]
        for row in rows[:_PAGE]:
            policy={"adapter_id":row["adapter_id"],"visibility":row["visibility"],
                    "allowed_groups":json.loads(row["allowed_groups_json"] or "[]")}
            name=row["name"] if row["name"] and store.can_access(policy,user) else None
            items.append({"label":name,"revision":str(row["revision"]),
                          "ref":_ref(user["id"],row["service_id"],row["revision"])})
        if not _live(request,user): return _response("account_changed",401)
        return {"items":items,"next_offset":int(start)+_PAGE if len(rows)>_PAGE else None}
    if request.headers.getlist("x-nas-user-id")!=[user["id"]]: return _response("account_changed",409)
    return await run_in_threadpool(read)


@router.post("/revoke")
async def revoke_own(request: Request):
    user=request.state.user
    if request.headers.getlist("x-nas-user-id")!=[user["id"]]: return _response("account_changed",409)
    if request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
        return _response("expected_json",415)
    try:
        data=await json_object(request,limit=192,invalid_shape="invalid_binding")
    except RequestBodyError as exc:
        return exc.response()
    if (set(data)!={"ref","revision"} or not isinstance(data["revision"],str)
            or not re.fullmatch(r"[1-9][0-9]{0,18}",data["revision"]) or int(data["revision"])>=2**63
            or not isinstance(data["ref"],str) or not re.fullmatch(r"[a-f0-9]{64}",data["ref"])):
        return _response("invalid_binding",400)
    rev=int(data["revision"])
    def remove():
        with closing(store._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # Session mutations and binding mutations share this SQLite DB.
            if not _live(request,user): return _response("account_changed",401)
            rows=db.execute("SELECT service_id FROM browser_service_bindings WHERE user_id=? AND revision=?",
                            (user["id"],rev))
            target=next((r[0] for r in rows if hmac.compare_digest(_ref(user["id"],r[0],rev),data["ref"])),None)
            if target is None: return _response("binding_changed",409)
            count=db.execute("""DELETE FROM browser_service_bindings WHERE user_id=? AND service_id=? AND revision=?""",
                             (user["id"],target,rev)).rowcount
            if count!=1: return _response("binding_changed",409)
            store._audit(db,user["id"],"browser.binding.revoked",target)
        return {"revoked":True}
    return await run_in_threadpool(remove)
