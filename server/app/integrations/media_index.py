"""Bounded, worker-local *lookup hints*, not file evidence or authorization.

An index belongs to the exact login session, both service/credential revisions
and their mapping. It holds only keyed path fingerprints, never media paths
(or task names, cookies or credentials). The foreground always re-verifies a
suggested location with live reads from both upstreams.
"""
from collections import OrderedDict
from dataclasses import dataclass, field
from time import monotonic

PAGE_LIMIT = 128               # per scope; 12,800 fingerprints at 100/page
GLOBAL_PAGES = 512             # independent bound across all accounts
SCOPES = 32
TTL = 900                      # absolute age of each page, not sliding on reuse
REFRESH_AFTER = 300            # revisit the catalogue after a completed pass
PAGES_PER_STEP = 4
PENDING_LIMIT = 256          # 32 fingerprints per batch; bounded per scope
GLOBAL_PENDING = 512
PENDING_TTL = 7200           # independent of the much shorter catalogue page TTL


@dataclass
class Scope:
    pages: OrderedDict = field(default_factory=OrderedDict)
    pending: OrderedDict = field(default_factory=OrderedDict)
    next_offset: int = 0
    finished: float | None = None
    busy: bool = False
    failures: int = 0
    epoch: int = 0
    issued: int = 0
    accepted: int = 0


_indices = OrderedDict()


class ScopeUnavailable(Exception):
    """This upstream account is no longer confirmed as authorized."""


def prune(now):
    for scope, index in list(_indices.items()):
        for offset, (stamp, _, _) in list(index.pages.items()):
            if now-stamp >= TTL or now < stamp:
                index.pages.pop(offset)
        for key, (stamp, _) in list(index.pending.items()):
            if now-stamp >= PENDING_TTL or now < stamp:
                index.pending.pop(key)
        # Keep unfinished cursor positions for bounded, fair traversal.
    while len(_indices)>SCOPES:
        victim = next((k for k,v in _indices.items() if not v.busy),None)
        if victim is None:break
        _indices.pop(victim)
    while sum(len(v.pages) for v in _indices.values())>GLOBAL_PAGES:
        # Evict oldest page of least recently used scope, including when
        # all scopes are busy. Losing a page can only delay finding a hint.
        victim = next(v for v in _indices.values() if v.pages)
        victim.pages.popitem(last=False)
    while sum(len(v.pending) for v in _indices.values()) > GLOBAL_PENDING:
        victim = next(v for v in _indices.values() if v.pending)
        victim.pending.popitem(last=False)


def remember(index, key, batch):
    # Only keyed fingerprints and opaque task/batch metadata. A pending batch
    # never authorizes a result, nor supplies a media path to the foreground.
    index.pending[key] = (monotonic(), batch)
    index.pending.move_to_end(key)
    while len(index.pending) > PENDING_LIMIT:
        index.pending.popitem(last=False)
    prune(monotonic())


def forget_task(index, ref):
    for key in list(index.pending):
        if key[0] == ref:
            index.pending.pop(key)


def enter(scope):
    now=monotonic()
    prune(now)
    if scope not in _indices:
        if len(_indices)>=SCOPES:
            victim=next((k for k,v in _indices.items() if not v.busy),None)
            if victim is None:return None
            _indices.pop(victim)
        _indices[scope]=Scope()
    index=_indices[scope]
    _indices.move_to_end(scope)
    if index.busy:return None
    index.busy=True
    return index


def invalidate(scope, index):
    if _indices.get(scope) is index:
        index.pages.clear();index.pending.clear()
        index.next_offset=0;index.finished=None;index.failures=0;index.epoch+=1;index.accepted=index.issued


async def refresh(scope, index, read_pages, fingerprint, check, *, page_size):
    """Four ordered pages per tick; stop at the true short-page boundary.
    Advance only on verified responses, and rotate rather than stop at cache
    capacity. All cached locations are merely candidates for future live reads.
    """
    now=monotonic()
    prune(now)
    check()
    if index.finished is not None and now-index.finished < REFRESH_AFTER:
        return
    if index.finished is not None:
        index.finished=None
    offset=index.next_offset
    epoch=index.epoch
    try:
        pages=await read_pages([offset+i*page_size for i in range(PAGES_PER_STEP)])
    except ScopeUnavailable:
        invalidate(scope,index)
        return
    check()
    if epoch!=index.epoch:
        # A foreground request obtained more recent evidence while these
        # reads were in-flight. Never overwrite its page with stale results.
        return
    if not pages or offset not in pages:
        # An unreadable page cannot block all older records forever. After
        # two failed turns skip only that page; a later pass still retries it.
        # Cached candidates from an unsuccessful current read are discarded.
        index.pages.clear()
        index.failures+=1
        if index.failures>=2:
            index.next_offset=offset+page_size if offset<2_147_480_000 else 0
            index.failures=0
        return
    index.failures=0
    for current in sorted(pages):
        if current!=index.next_offset:
            break                     # retry the missing bounded page next time
        paths, more, count=pages[current]
        index.pages[current]=(monotonic(), frozenset(fingerprint(p) for p in paths), count)
        index.pages.move_to_end(current)
        while len(index.pages)>PAGE_LIMIT:
            index.pages.popitem(last=False)
        if not more or current>=2_147_480_000:
            # A short page invalidates retained pages beyond the new end.
            for previous in list(index.pages):
                if previous>current:index.pages.pop(previous)
            index.next_offset=0;index.finished=monotonic()
            break
        index.next_offset=current+page_size
    prune(monotonic())


def foreground_ticket(scope):
    index=_indices.get(scope)
    if index is None:return None
    index.issued+=1
    return index,index.issued


def foreground_pages(scope,ticket,pages,fingerprint):
    """Fresh explicitly verified pages supersede older lookup locations.
    No new index is created; foreground checks never broaden cache coverage.
    """
    index=_indices.get(scope)
    if not index or ticket is None or ticket[0] is not index or ticket[1]<=index.accepted or not pages:
        return
    index.accepted=ticket[1]
    changed=index.busy   # even identical fresh paths fence an overlapping earlier read
    for offset,(paths,more,count) in pages.items():
        if offset not in index.pages:
            # This page may be part of an in-flight refresh not yet committed.
            if index.busy:changed=True
            continue
        hashes=frozenset(fingerprint(p) for p in paths)
        old=index.pages[offset]
        if old[1]!=hashes or old[2]!=count:
            changed=True
        index.pages[offset]=(monotonic(),hashes,count)
        index.pages.move_to_end(offset)
    if changed:index.epoch+=1


def candidate(index, fingerprints):
    # Deterministic preference for the newest (lowest-offset) visible page.
    # The TTL applies at lookup time, not merely insertion/refresh time.
    now=monotonic()
    for start,(stamp,paths,count) in sorted(index.pages.items()):
        if 0<=now-stamp<TTL and (matches:=fingerprints.keys() & paths):
            return start, min(matches), count
    return None
