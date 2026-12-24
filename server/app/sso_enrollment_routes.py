"""Typed, default-off admin requests; the Panel cannot apply a proxy/IdP change."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import auth, config, sso_enrollment_io as io
from .sso_enrollment_schema import validate as schema
from .integrations import bridge_activation, store

router = APIRouter(prefix="/api/admin/sso-enrollment")
ERR = (OSError, ValueError, RecursionError, sqlite3.Error)



def error(code, status):
    return JSONResponse({"error": code}, status_code=status, headers={"Cache-Control": "no-store"})


def success(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store", "Vary": "Cookie"})


def readonly():
    db = sqlite3.connect(config.AUTH_DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def enabled():
    return os.environ.get("NASP_SSO_ENROLLMENT_ENABLED") == "1"


def identity(req):
    user = req.state.user
    if user.get("role") != "admin":
        return error("admin_required", 403)
    if req.headers.getlist("x-nas-user-id") != [user["id"]]:
        return error("account_changed", 409)
    if auth.session_user(req.cookies.get(auth.SESSION_COOKIE), read_only=True) != user:
        return error("account_changed", 401)
    return None


def request_state(fd, row):
    if row is None:
        return None
    try:
        rec = io.receipt(fd, row)
        if rec is not None:
            return {"state": rec["state"], "code": rec["code"], "revision": rec["revision"]}
        if row["queued"] and io.in_queue(row["request_id"]):
            return {"state": "queued"}
    except ERR:
        pass
    # Missing/corrupt readback or interruption; never resend or bless a grant.
    return {"state": "uncertain"}


def selected_service(db, c):
    # Only fields required by the runtime binding digest. Never select ciphertext
    # or personal credential epochs, even for an administrator.
    s = db.execute("""SELECT id,sso_revision,adapter_id,base_url,public_url,visibility,allowed_groups_json,credential_mode
        FROM services WHERE id=? AND adapter_id=? AND sso_revision=?""",
        (c["service_id"], c["adapter_id"], c["config_revision"])).fetchone()
    if s is None:
        return None
    out = dict(s)
    out["allowed_groups"] = json.loads(out.pop("allowed_groups_json"))
    out["public_url"] = out["public_url"] or None
    return out


def application_observation(db, c):
    # Display-only data already produced by a normal Panel service check.
    # No native requests/authority inference in the enrollment poll; read
    # only an exact matched registration, never a replacement's metadata.
    row = db.execute("""SELECT health_state,health_checked_at FROM services
        WHERE id=? AND adapter_id=? AND sso_revision=?""",
        (c["service_id"], c["adapter_id"], c["config_revision"])).fetchone()
    if row is None:
        return None
    state, checked_at = row
    now = int(time.time())
    if (state not in ("healthy","unhealthy","auth_required","redirect") or
            type(checked_at) is not int or not 0 < checked_at <= now):
        return {"state": "unknown", "freshness": "unknown"}
    return {"state": state, "freshness": "recent" if now-checked_at<=120 else "historical"}


def active_observation(service):
    a=bridge_activation.ACTIVE
    if service is None or a is None or a.lease is None:
        return "unknown", None
    try:
        state, grant=a.lease.inspect(service)
        return (state, grant.epoch if grant is not None else None) if state in ("active","inactive") else ("unknown",None)
    except ERR:
        return "unknown",None


def auto_state(projected,c,epoch,candidates=None):
    if projected is None:return None
    is_dual=projected["version"]==2
    if is_dual:
        by_id={r["candidate_id"]:r for r in projected["items"]}
        if candidates is None or set(by_id)!=set(candidates):
            raise ValueError("dual status catalog mismatch")
        # A catalog commit precedes the outer applying projection. A mismatch
        # on either candidate fences all UI changes during that small window.
        if any(r["revision"]!=candidates[cid]["revision"] for cid,r in by_id.items()):return "unknown"
        projected=by_id[c["candidate_id"]]
        expected={"ready":"available","applied":"staged","retired_closed":"retired"}
        if projected["state"] in expected and c["state"]!=expected[projected["state"]]:return "unknown"
    if projected["candidate_id"]!=c["candidate_id"] or projected["revision"]!=c["revision"]:
        return "unknown"
    if projected["state"]=="applied" and projected["epoch"]!=epoch:
        return "admission_unconfirmed"
    return projected["state"]


def reenroll_ready(fd,db,c,service,active,state,candidates,automatic):
    if not (c.get("allow_reenroll") is True and service and c["state"]=="retired" and state=="retired_closed"):
        return False
    try:
        rec=io.receipt(fd,{"request_id":c["retirement_receipt"],"candidate_id":c["candidate_id"],
                           "expected_revision":c["revision"]-1})
    except ERR:
        return False
    if rec is None or rec["state"]!="candidate_not_applied":return False
    if automatic["version"]==2:
        for peer in candidates.values():
            if peer["candidate_id"]==c["candidate_id"]:continue
            # Structural maintenance affects both routes. Never schedule a
            # regrant over an unconfirmed supposedly still-open sibling.
            ps=peer["state"]
            if ps=="staged":
                sibling,epoch=active_observation(selected_service(db,peer))
                if sibling!="active" or auto_state(automatic,peer,epoch,candidates)!="applied":return False
            elif auto_state(automatic,peer,None,candidates)!={"retired":"retired_closed","available":"ready"}[ps]:return False
    # When every public route is closed, expiry of the intentionally unrenewed
    # empty head is expected. A missing, unreadable or positive head is not.
    a=bridge_activation.ACTIVE
    return (active!="active" and a is not None and a.lease is not None and
            a.lease.confirms_grant_absent(c["service_id"],allow_expired_empty=not any(r["state"]=="staged" for r in candidates.values())))


@router.get("")
async def view(request: Request):
    def read():
        if denied := identity(request):
            return denied
        if not enabled():
            return success({"mode": "disabled", "items": []})
        try:
            with io.directory(io.PROJECTION, projection=True) as fd, closing(readonly()) as db:
                db.execute("BEGIN")
                candidates = io.catalog(fd)
                automatic = io.automatic(fd)
                has_journal = schema(db)
                rows = []
                for cid, c in candidates.items():
                    s = selected_service(db, c)
                    proposal = db.execute("SELECT * FROM sso_enrollment_requests WHERE candidate_id=?", (cid,)).fetchone() if has_journal else None
                    status = request_state(fd, proposal)
                    if status:
                        status.update(request_id=proposal["request_id"], verb=proposal["verb"], expected_revision=proposal["expected_revision"],
                                      groups=json.loads(proposal["groups_json"]))
                    active,epoch=active_observation(s)
                    ap=auto_state(automatic,c,epoch,candidates)
                    can_reenroll=reenroll_ready(fd,db,c,s,active,ap,candidates,automatic) if not status or status["state"] not in ("uncertain","queued") else False
                    if automatic is not None and automatic["version"]==2 and active=="active" and ap!="applied":
                        # A partially committed outer automatic attempt must
                        # not be advertised as verified active in this view.
                        active="unknown"
                    row={k: v for k, v in c.items() if k not in ("service_id", "config_revision", "allow_reenroll", "retirement_receipt")} | {
                        "service_available": s is not None, "active": active, "last_proposal": status}
                    # Do not expose an unapproved target, URL, revision or service ID.
                    # Distinguish a missing registration from an existing row whose
                    # login-relevant identity no longer matches the host's review.
                    row["service_match"] = "matched" if s is not None else (
                        "review_required" if db.execute("SELECT 1 FROM services WHERE id=?", (c["service_id"],)).fetchone()
                        else "missing")
                    if s is not None:
                        observation=application_observation(db,c)
                        if observation is not None:row["application_observation"]=observation
                    if can_reenroll:row["allow_reenroll"]=True
                    if ap is not None:row["auto_apply"]=ap
                    rows.append(row)
                try:
                    with io.directory(io.INBOX, projection=False):
                        delivery_available = True
                except ERR:
                    delivery_available = False
                result={"mode":"stage_only","items":rows,"delivery_available":delivery_available}
                if automatic is not None and automatic["version"]==2:result["maintenance_scope"]="all_managed_routes"
                return identity(request) or success(result)
        except ERR:
            return error("projection_unavailable", 503)
    return await run_in_threadpool(read)


def allowed(c, verb, groups):
    if verb == "retire":
        return c["state"] == "staged" and not groups
    return ((verb == "create" and c["state"] == "available" or verb == "update" and c["state"] == "staged"
             or verb == "reenroll" and c.get("allow_reenroll") is True and c["state"]=="retired")
            and groups != c["groups"] and set(c["required_groups"]) <= set(groups) <= set(c["allowed_groups"])
            and (c["adapter_id"] != "qbittorrent" or groups == c["required_groups"]))


@router.post("/proposals")
async def propose(request: Request):
    if denied := identity(request):
        return denied
    if not enabled():
        return error("enrollment_disabled", 403)
    origins = request.headers.getlist("origin")
    if len(origins) != 1 or not auth.origin_allowed(origins[0]):
        return error("csrf_origin_rejected", 403)
    if request.headers.getlist("content-type") != ["application/json"]:
        return error("expected_json", 415)
    raw = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 2048:
                return error("request_body_too_large", 413)
            raw.extend(chunk)
    except ClientDisconnect:
        return error("incomplete_body", 400)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=io.unique)
    except (ValueError, RecursionError):
        return error("invalid_proposal", 400)
    if (not isinstance(data, dict) or set(data) != {"candidate_id", "expected_revision", "verb", "groups"}
            or not io.identifier(data["candidate_id"]) or not io.revision(data["expected_revision"])
            or data["verb"] not in ("create", "update", "retire", "reenroll") or not io.valid_groups(data["groups"])):
        return error("invalid_proposal", 400)
    cid, rev, verb, groups = (data[k] for k in ("candidate_id", "expected_revision", "verb", "groups"))

    def write():
        rid = uuid.uuid4().hex
        def matching(fd, db):
            candidates=io.catalog(fd);c=candidates.get(cid)
            if not (c and c["revision"] == rev and rev < io.MAX_REV and allowed(c,verb,groups)):return None
            s=selected_service(db,c)
            auto=io.automatic(fd)
            if auto is None:return c if s is not None and verb!="reenroll" else None
            active,epoch=active_observation(s)
            state=auto_state(auto,c,epoch,candidates)
            if verb=="reenroll":return c if reenroll_ready(fd,db,c,s,active,state,candidates,auto) else None
            # Precise retire is deny-only and does not need a usable Panel
            # service revision. Host independently proves/withdraws its route.
            if verb=="retire" and state in ("applied","admission_unconfirmed"):return c
            if s is None:return None
            return c if (verb=="create" and state=="ready" or verb=="update" and state=="applied") else None
        try:
            with io.directory(io.INBOX, projection=False):
                pass  # Fail before creating a durable reservation if the required mount is absent.
            with io.directory(io.PROJECTION, projection=True) as fd, closing(store._connect()) as db:
                # Commit reservation BEFORE external delivery. If interrupted at any
                # point after this, retain the ID for host receipt reconciliation.
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if denied := identity(request):
                        return denied
                    c = matching(fd, db)
                    if not c:
                        return error("candidate_changed_or_out_of_scope", 409)
                    schema(db, create=True, check_rows=True)
                    prev = db.execute("SELECT * FROM sso_enrollment_requests WHERE candidate_id=?", (cid,)).fetchone()
                    last = request_state(fd, prev)
                    if last and (last["state"] in ("uncertain", "queued") or
                                 (last["state"] == "candidate_not_applied" and rev < last["revision"])):
                        return error("previous_proposal_pending", 409)
                    if prev and last["state"] == "rejected" and prev["expected_revision"] == rev and prev["verb"] == verb and json.loads(prev["groups_json"]) == groups:
                        return error("duplicate_proposal", 409)
                    if not prev and db.execute("SELECT count(*) FROM sso_enrollment_requests").fetchone()[0] >= 256:
                        return error("proposal_capacity", 409)
                    db.execute("INSERT OR REPLACE INTO sso_enrollment_requests VALUES(?,?,?,?,?,?,0,?)",
                               (cid, rid, rev, verb, json.dumps(groups), request.state.user["id"], int(time.time())))
                    store._audit(db, request.state.user["id"], "sso.enrollment.requested", c["service_id"],
                                 {"request_id": rid, "verb": verb, "expected_revision": rev})
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if denied := identity(request):
                        return denied
                    if not matching(fd, db) or db.execute(
                        "SELECT 1 FROM sso_enrollment_requests WHERE candidate_id=? AND request_id=? AND queued=0",
                        (cid, rid)).fetchone() is None:
                        return error("candidate_changed_or_out_of_scope", 409)
                    io.publish({"version": 1, "request_id": rid, **data})
                    db.execute("UPDATE sso_enrollment_requests SET queued=1 WHERE request_id=?", (rid,))
                return success({"state": "queued", "applied": False}, 202)
        except ERR:
            return error("proposal_unconfirmed", 503)
    return await run_in_threadpool(write)
