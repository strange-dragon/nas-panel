"""Offline acceptance contract for a future two-app, independently fenced issuer.

Intentionally no import from app/, no policy input files, no credentials, no
authority writer/router/remote commands. These *symbolic* observations model
the outcomes required of a future concrete host verifier. They are not proof
objects accepted by any running NAS Panel, Authelia or HAProxy. A fixture
expectation must never be converted into a production lease.
"""
from dataclasses import dataclass

ROLES = ("music-fixture", "qbit-fixture")
SCOPES = ("reviewed-music-fixture", "reviewed-qbit-fixture")
SHARED = "reviewed-shared-fixture"
TTL = 40


@dataclass(frozen=True)
class Reading:
    role: str
    scope: str
    cycle: int
    state: str                       # verified, stopped, unknown
    process: str | None = None       # symbolic exact process identity
    route_closed: bool = False       # physical negative witness
    private_closed: bool = False     # required for music's private relay
    restart_reviewed: bool = False   # symbolic new host review, never inferred


@dataclass(frozen=True)
class Observation:
    cycle: int
    tick: int                        # symbolic strictly increasing host time
    common: str                      # shared verifier identity, not app pin
    common_verified: bool
    readings: tuple[Reading, Reading]
    interrupted: bool = False


@dataclass(frozen=True)
class Expected:
    """Test result only; not a serializable authorization or a live epoch."""
    cycle: int
    tick: int
    generation: int
    epochs: tuple[int | None, int | None]
    processes: tuple[str | None, str | None]
    deadline: int
    fenced: bool


def migrated(*, old_highwater, old_public_closed, old_private_closed,
             old_authority_retired, host_reviewed):
    # Model a closed explicit migration; the current deployment cannot do
    # this migration. In particular, cannot reinitialize generation from a
    # file or accept a surviving old open route while introducing a new one.
    if (type(old_highwater) is not int or old_highwater < 1 or
            not all(v is True for v in (old_public_closed, old_private_closed,
                                        old_authority_retired, host_reviewed))):
        raise ValueError("fixture migration not proven closed")
    return Expected(0, 0, old_highwater+1, (None,None), (None,None), 0, False)


def _denied(prev, obs):
    # Interruption/unknown shared state latches terminal deny in this model.
    # A fresh reviewed migration would need a higher durable highwater,
    # proven closure and its own root review, not a repeat of this cycle.
    return Expected(max(prev.cycle,obs.cycle),max(prev.tick,obs.tick),prev.generation+1,
                    (None,None),(None,None),0,True)


def expect(prev: Expected, obs: Observation) -> Expected:
    """Finite-state acceptance oracle for test fixtures, not an issuer.

    A stopped original app is omittable only after a *separately witnessed*
    closed route (+ private fence for music) and verified shared topology.
    Proof of the healthy app must be fresh, for that exact approved app.
    Unknown transport/identity/topology or a stale partial observation
    can never be interpreted as an omit-able stop.
    """
    if (prev.fenced or obs.interrupted or obs.cycle <= prev.cycle or
            obs.tick <= prev.tick or obs.common != SHARED or obs.common_verified is not True or
            (any(x is not None for x in prev.epochs) and obs.tick>=prev.deadline) or
            tuple(r.role for r in obs.readings)!=ROLES):
        return _denied(prev,obs)
    generation=prev.generation+1
    epochs=[];processes=[]
    for i,(r,scope) in enumerate(zip(obs.readings,SCOPES,strict=True)):
        # Closed means this exact app's public gate and any credential path
        # are independently denied; "peer unhealthy" cannot supply this.
        closed=r.route_closed is True and (i!=0 or r.private_closed is True)
        if r.cycle!=obs.cycle or r.scope!=scope or r.state not in ("verified","stopped"):
            return _denied(prev,obs)
        if r.state=="stopped":
            if r.process is not None or not closed:
                return _denied(prev,obs)
            epochs.append(None);processes.append(None)
            continue
        if not isinstance(r.process,str) or not r.process:
            return _denied(prev,obs)
        if prev.epochs[i] is not None and prev.processes[i]==r.process:
            # Same continuous per-app generation. No renewal through a stale
            # shared proof or expired global publication.
            if r.route_closed or (i==0 and r.private_closed):
                return _denied(prev,obs)
            epochs.append(prev.epochs[i]);processes.append(r.process)
        else:
            # Fresh initial or replacement process. Explicit independent review
            # and known closed gate precede a possible new epoch. This is
            # an acceptance expectation, not a positive gate instruction.
            if not closed:return _denied(prev,obs)
            if r.restart_reviewed is not True:
                epochs.append(None);processes.append(None)
                continue
            epochs.append(generation);processes.append(r.process)
    return Expected(obs.cycle,obs.tick,generation,tuple(epochs),tuple(processes),
                    obs.tick+TTL if any(e is not None for e in epochs) else 0,False)


# Actual SQLite CAS and durable interrupted-attempt behavior for the offline
# oracle. Never import this fixture into a host tool. It holds no production
# authority, has no file projection, and cannot serialize a schema2 lease.
import sqlite3
import json
from dataclasses import asdict


def _encoded(v):
    return json.dumps(asdict(v),sort_keys=True,separators=(",",":"))


def _decoded(raw):
    d=json.loads(raw)
    d["epochs"]=tuple(d["epochs"]);d["processes"]=tuple(d["processes"])
    v=Expected(**d)
    if (_encoded(v)!=raw or len(v.epochs)!=2 or len(v.processes)!=2 or
            type(v.generation) is not int or v.generation<1 or type(v.fenced) is not bool or
            any(e is not None and (type(e) is not int or not 0<e<=v.generation) for e in v.epochs)):
        raise ValueError("invalid fixture journal")
    return v


def _empty(v):
    return Expected(v.cycle,v.tick,v.generation,(None,None),(None,None),0,True)


class FixtureJournal:
    """Durable negative-first CAS exercise, not a host admission writer.

    New generation reserved before the test's marker readback. Pending or
    ambiguous state has no readable positive expectation; it cannot retry
    using a previous generation even after reopening this test database.
    """
    def __init__(self,con: sqlite3.Connection):
        self.con=con

    def _row(self):
        rows=self.con.execute("SELECT version,phase,body,intent FROM isolated_expectation WHERE singleton=1").fetchall()
        if len(rows)!=1 or rows[0][0]!="fixture-only-v1":
            raise ValueError("invalid fixture journal")
        _,phase,raw,intent=rows[0]
        if phase not in ("ready","pending","blocked") or (phase=="pending")!=(intent is not None):
            raise ValueError("invalid fixture journal")
        body=_decoded(raw);pending=_decoded(intent) if intent is not None else None
        if (phase=="pending" and (pending.fenced or body!=_empty(pending)) or
                (phase=="blocked")!=body.fenced and phase!="pending"):
            raise ValueError("invalid fixture phase")
        return phase,body,pending

    def initialize(self,**closed_migration):
        initial=migrated(**closed_migration)
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            self.con.execute("""CREATE TABLE isolated_expectation(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),version TEXT NOT NULL,
                phase TEXT NOT NULL,body TEXT NOT NULL,intent TEXT)""")
            self.con.execute("INSERT INTO isolated_expectation VALUES(1,'fixture-only-v1','ready',?,NULL)",(_encoded(initial),))
        return initial

    def reserve(self,seen,observation):
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            phase,old,_=self._row()
            if phase!="ready" or old!=seen:
                raise ValueError("fixture CAS mismatch")
            nxt=expect(old,observation)
            self.con.execute("UPDATE isolated_expectation SET phase=?,body=?,intent=?",
                ("blocked" if nxt.fenced else "pending",_encoded(_empty(nxt)),None if nxt.fenced else _encoded(nxt)))
        return None if nxt.fenced else nxt

    def finish(self,intended,marker_codes,*,tick):
        # Marker codes refer only to the isolated status-only HAProxy test.
        # They are never application evidence and do not carry credentials.
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            phase,empty,pending=self._row()
            if phase!="pending" or pending!=intended:
                raise ValueError("fixture pending mismatch")
            correct=(204 if pending.epochs[0] is not None else 503,
                     204 if pending.epochs[1] is not None else 503,
                     204 if pending.epochs[0] is not None else 503)
            if (marker_codes!=correct or type(tick) is not int or
                    not pending.tick<=tick<=pending.tick+2 or
                    any(pending.epochs) and tick>=pending.deadline):
                self.con.execute("UPDATE isolated_expectation SET phase='blocked',intent=NULL")
                return None
            self.con.execute("UPDATE isolated_expectation SET phase='ready',body=?,intent=NULL",(_encoded(pending),))
        return intended

    def current(self,*,tick):
        phase,body,_=self._row()
        if phase!="ready" or body.fenced or tick<body.tick or (any(body.epochs) and tick>=body.deadline):
            return None
        return body

    def recover(self):
        # No automatic resume after reservation/marker publication ambiguity.
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            phase,body,_=self._row()
            if phase=="pending":
                self.con.execute("UPDATE isolated_expectation SET phase='blocked',body=?,intent=NULL",(_encoded(_empty(body)),))
        return body.generation
