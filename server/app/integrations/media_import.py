"""Read-only, account-scoped evidence of a completed download visible in Jellyfin.

Mappings are administrator-reviewed POSIX paths as seen by each upstream.
No filesystem access, title matching, automatic scan or raw paths in responses.
"""
from __future__ import annotations

import asyncio
import re
import hmac
import json
import secrets
import time
from . import import_hints, media_index
from collections import OrderedDict, Counter
import httpx

from .runtime import _jellyfin_id
from .jellyfin_auth import media_headers
from .upstream import credentials_blocked, upstream_client

MAX_TASKS = 4
MAX_FILES = 32
MAX_ITEMS = 100
_MEDIA = re.compile(r"\.(?:mkv|mp4|m4v|avi|mov|webm|ts|m2ts|mpg|mpeg|wmv|flv)$", re.I)


def path_parts(value, *, absolute=True):
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048 or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or "\\" in value or ":" in value or value.startswith("/") != absolute):
        return None
    parts = tuple(value[1:].split("/") if absolute else value.split("/"))
    if not parts or any(p in {"", ".", ".."} for p in parts):
        return None
    return parts


def validate_mapping(value):
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) - {"jellyfin_id", "download_root", "library_root", "background"}
            or not {"jellyfin_id", "download_root", "library_root"} <= set(value)
            or type(value.get("background",False)) is not bool
            or not isinstance(value["jellyfin_id"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value["jellyfin_id"])
            or any(not path_parts(value[k]) or len(value[k]) > 512 for k in ("download_root", "library_root"))):
        raise ValueError("媒体入库关联需要 Jellyfin 实例及两个非根目录的绝对 POSIX 路径")
    return dict(value)


def mapped_file(mapping, value):
    path = path_parts(value)
    source = path_parts(mapping["download_root"])
    dest = path_parts(mapping["library_root"])
    if not path or not source or not dest or path[:len(source)] != source or len(path) <= len(source):
        return None
    if not _MEDIA.search(path[-1]):
        return None
    return "/" + "/".join(dest + path[len(source):])


def qb_files(mapping, save, records):
    # qBittorrent commonly returns a trailing separator on its save directory.
    root = path_parts(save.removesuffix("/") if isinstance(save, str) else save)
    if not root or not isinstance(records, list) or not 0 < len(records) <= MAX_FILES:
        return set()
    result = set()
    for file in records:
        if not isinstance(file, dict) or type(file.get("progress")) not in (float, int) or file["progress"] != 1:
            continue
        if file.get("priority") == 0 or file.get("size") == 0:
            continue  # excluded or empty; no usable media evidence
        relative = path_parts(file.get("name"), absolute=False)
        if relative:
            value = mapped_file(mapping, "/" + "/".join(root + relative))
            if value:
                result.add(value)
    return result


def aria_files(mapping, task):
    files = task.get("files")
    if (task.get("status") != "complete" or not isinstance(files, list)
            or not 0 < len(files) <= MAX_FILES):
        return set()
    result = set()
    for file in files:
        if not isinstance(file, dict):
            continue
        size, done = file.get("length"), file.get("completedLength")
        if (not isinstance(size, str) or not size.isascii() or not size.isdecimal() or len(size) > 20
                or not isinstance(done, str) or done != size or int(size) == 0 or file.get("selected") != "true"):
            continue
        value = mapped_file(mapping, file.get("path"))
        if value:
            result.add(value)
    return result


# Worker-local traversal cursors and opaque selectors are disposable. Scanning
# hints survive restart; every current match still needs two fresh reads.
_secret = secrets.token_bytes(32)
_cursors = OrderedDict()
_CAPACITY = 8192
_progress = OrderedDict()  # read positions only, scoped and bounded; never positive evidence


def digest(*values):
    return hmac.digest(_secret, json.dumps(values, sort_keys=True, separators=(",", ":")).encode(), "sha256").hex()


def cursor(key, default):
    if key not in _cursors:
        return default
    _cursors.move_to_end(key)
    return _cursors[key]


def advance(key, before, after):
    if _cursors.get(key, before) == before:
        _cursors[key] = after
        _cursors.move_to_end(key)
        while len(_cursors) > _CAPACITY:
            _cursors.popitem(last=False)


class AccessChanged(Exception):
    def __init__(self, response):
        self.response = response


class ImportScan:
    def __init__(self, scope, page, wanted=None, check=lambda: None, hint_scope=""):
        self.check = check
        self.scope, self.page, self.wanted = scope, page, wanted
        self.refs, self.batches = {}, {}
        self.chosen = set()
        self.hint_scope = hint_scope
        self.hint_refs, self.hints = {}, {}
        self.drops = []
        self.source_changed = set()

    def select(self, candidates):
        # candidates: (display row, validated upstream identity); ambiguous
        # identities have no selector. IDs never form a caller-controlled URL.
        counts = Counter(value for i, value in candidates)
        self.refs = {i: digest("task", self.scope, value) for i, value in candidates if counts[value] == 1}
        self.hint_refs = {self.refs[i]:import_hints.key(self.hint_scope,value)
                          for i,value in candidates if i in self.refs and self.hint_scope}
        self.hints = import_hints.load(self.hint_refs.values())
        refs = list(self.refs.values())
        if self.wanted:
            self.chosen = {self.wanted} & set(refs)
        elif refs:
            key = digest("page", self.scope, self.page)
            start = cursor(key, 0)
            rotated = refs[start % len(refs):] + refs[:start % len(refs)]
            self.chosen = set(rotated[:MAX_TASKS])
            advance(key, start, (start + len(self.chosen)) % len(refs))

    def batch(self, ref, files, project):
        if not isinstance(files,list):
            return
        key = self.hint_refs.get(ref)
        hint = self.hints.get(key)
        # First try exactly the last positive file batch/page. Source paths and
        # completion are re-projected; renames, deselections and moves do not
        # preserve a positive. An unrelated page cannot demote a genuine match.
        previous = cursor(ref,(0,0))
        f,lib = previous
        if hint:
            file_key, old_f, old_lib, _ = hint
            old_paths = project(files[old_f:old_f+MAX_FILES])
            same_file = any(import_hints.key(key,p)==file_key for p in old_paths)
            if same_file:
                f,lib = old_f,old_lib
            else:
                self.drops.append((key,*hint))
                self.source_changed.add(ref)
                hint = None
        if not files:
            return
        if f >= len(files):
            f,lib=0,0
        subset=files[f:f+MAX_FILES]
        next_file=f+len(subset) if f+len(subset)<len(files) else 0
        self.batches[ref]=(previous,f,lib,next_file,project(subset),hint,len(files),len(subset))


    async def correlate(self, items, media, credentials):
        offsets = {lib for _,_,lib,_,paths,_,_,_ in self.batches.values() if paths}
        ticket=media_index.foreground_ticket(self.scope)
        pages = await visible_pages(media, credentials, sorted(offsets), self.check) if offsets else {}
        self.check()
        media_index.foreground_pages(self.scope,ticket,pages,lambda path:media_fingerprint(self.scope,path))
        upserts=[]
        for i, row in enumerate(items):
            ref = self.refs.get(i)
            if ref:
                row["import_ref"] = ref
                if ref in _progress:
                    row["import_progress"] = _progress[ref]
            if not ref or ref in self.chosen and ref not in self.batches:
                row["import_state"] = "not_checked"
            elif ref not in self.chosen:
                row["import_state"] = ("pending_recheck" if self.hint_refs.get(ref) in self.hints else "queued")
            else:
                previous, f, lib, next_file, paths, hint, total, size = self.batches[ref]
                key=self.hint_refs.get(ref)
                if not paths:
                    row["import_state"] = "not_checked"
                    advance(ref, previous, (next_file, 0))
                elif lib not in pages:
                    row["import_state"] = "unavailable"
                else:
                    visible, more, read_count = pages[lib]
                    row["import_progress"] = {"file_start":f,"file_count":size,"files_total":total,
                                              "library_start":lib,"library_count":read_count}
                    _progress[ref] = row["import_progress"]
                    _progress.move_to_end(ref)
                    while len(_progress)>_CAPACITY:
                        _progress.popitem(last=False)
                    if matching := visible & paths:
                        row["import_state"] = "matched"
                        if key:
                            witness=import_hints.key(key,min(matching))
                            if not hint or hint[:3] != (witness,f,lib) or hint[3] < int(time.time())-3600:
                                upserts.append((key,witness,f,lib))
                    elif hint:
                        # May have moved to another Jellyfin page or lost visibility.
                        # Forget the stale location and resume the ordinary fair scan.
                        self.drops.append((key,*hint))
                        row["import_state"] = "rechecking"
                    else:
                        row["import_state"] = "no_match_batch"
                    # The traversal cursor is independent of a positive lookup hint.
                    advance(ref, previous, (f, lib+MAX_ITEMS) if more and lib<2_147_480_000 else (next_file, 0))

            if ref in self.source_changed and row["import_state"] not in {"matched","unavailable"}:
                row["import_state"] = "source_changed"
        self.check()
        import_hints.save(upserts,self.drops)


def media_fingerprint(scope,path):
    return bytes.fromhex(digest("media-index",scope,path))


class BackgroundImportScan(ImportScan):
    """Use one scoped catalogue index for all currently selected tasks.

    File position advances independently of catalog position. At most two
    32-file windows per selected task; no repeated library scan for each task
    or each file window. Existing durable hints are just candidate locations.
    """
    def __init__(self, scope,page,check,hint_scope):
        # Distinct page rotation; background uses newest-completed ordering.
        super().__init__(scope,("background",page),None,check,hint_scope)
        self.files={}

    def fingerprint(self,path):
        return media_fingerprint(self.scope,path)

    def batch(self,ref,files,project):
        if not isinstance(files,list) or not files:
            return
        key=self.hint_refs.get(ref)
        if not key:return
        hint=self.hints.get(key)
        if hint:
            file_key,old_f,old_lib,_=hint
            if any(import_hints.key(key,p)==file_key for p in project(files[old_f:old_f+MAX_FILES])):
                # Don't overwrite a still-plausible older hint merely because
                # this bounded index currently has no matching page.
                preserve=True
            else:
                self.drops.append((key,*hint))
                self.source_changed.add(ref)
                preserve=False
        else:
            preserve=False
        cursor_key=digest("background-files",ref)
        before=cursor(cursor_key,0)
        f=before if before<len(files) else 0
        groups=[]
        for _ in range(2):
            subset=files[f:f+MAX_FILES]
            fingerprints={self.fingerprint(p): import_hints.key(key,p) for p in project(subset)}
            groups.append((f,len(subset),fingerprints))
            f=(f+len(subset)) if f+len(subset)<len(files) else 0
            if not f:break
        self.files[ref]=(key,groups,preserve,hint,len(files))
        advance(cursor_key,before,f)

    async def correlate(self,items,media,credentials):
        self.check()
        if not self.files:
            return
        index=media_index.enter(self.scope)
        if index is None:return
        try:
            async def pages(offsets):
                return await visible_pages(media,credentials,offsets,self.check,stop_at_end=True)
            # Retain bounded download fingerprints across catalogue steps.
            # A matching page can expire before this same task is selected
            # again; join against pending work on *every* new page instead.
            for ref,(key,groups,preserve,hint,total) in self.files.items():
                if ref in self.source_changed or preserve:
                    media_index.forget_task(index,ref)
                for f,size,paths in groups:
                    if paths:
                        media_index.remember(index,(ref,f),(key,size,paths,preserve,hint,total))
                    else:
                        index.pending.pop((ref,f),None)
            await media_index.refresh(self.scope,index,pages,self.fingerprint,self.check,page_size=MAX_ITEMS)
            upserts=[]
            found=set()
            for (ref,f),(_,batch) in list(index.pending.items()):
                if ref in found:continue
                key,size,paths,preserve,hint,total=batch
                match=media_index.candidate(index,paths)
                if not match:continue
                lib,fingerprint,count=match
                # Only a lookup location; never render from this index.
                witness=paths[fingerprint]
                if not preserve or hint[:3]!=(witness,f,lib) or hint[3]<int(time.time())-3600:
                    upserts.append((key,witness,f,lib))
                _progress[ref]={"file_start":f,"file_count":size,"files_total":total,
                                "library_start":lib,"library_count":count}
                _progress.move_to_end(ref)
                while len(_progress)>_CAPACITY:_progress.popitem(last=False)
                found.add(ref)
                media_index.forget_task(index,ref)
            self.check()
            import_hints.save(upserts,self.drops)
        except AccessChanged:
            media_index.invalidate(self.scope,index)
            raise
        finally:
            index.busy=False


async def visible_pages(service, credentials, offsets, check, *, stop_at_end=False):
    """Use authenticated user context and fixed /Items pagination. No folders
    or search terms provided by the caller; never infer failure from absence."""
    base = service["base_url"].rstrip("/")
    token = credentials.get("token") or credentials.get("api_key")
    pages = {}
    if service.get("credential_mode") != "per-user" or not token or credentials_blocked(base):
        return pages
    headers = media_headers(token)
    try:
        async with asyncio.timeout(4), await upstream_client(base, credentials=True, limit=512*1024,
                                         timeout=httpx.Timeout(3, connect=2)) as client:
            check()
            response = await client.get(base + "/Users/Me", headers=headers)
            if response.status_code != 200:
                if stop_at_end:raise media_index.ScopeUnavailable()
                return pages
            me = response.json()
            uid = _jellyfin_id(me.get("Id")) if isinstance(me, dict) else ""
            if not uid:
                if stop_at_end:raise media_index.ScopeUnavailable()
                return pages
            for offset in offsets[:MAX_TASKS]:
                check()
                response = await client.get(base + "/Items", headers=headers, params={
                    "UserId":uid,"StartIndex":offset,"Recursive":"true","Fields":"Path","IncludeItemTypes":"Movie,Episode,Video",
                    "SortBy":"DateCreated,SortName","SortOrder":"Descending","Limit":MAX_ITEMS,
                    "EnableImages":"false","EnableTotalRecordCount":"false"})
                if response.status_code != 200:
                    if stop_at_end and response.status_code in (401,403):
                        raise media_index.ScopeUnavailable()
                    if stop_at_end:break
                    continue
                body = response.json()
                items = body.get("Items") if isinstance(body, dict) else None
                if not isinstance(items, list) or len(items) > MAX_ITEMS:
                    continue
                pages[offset] = ({"/" + "/".join(parts) for it in items if isinstance(it, dict)
                        and it.get("Type") in {"Movie", "Episode", "Video"}
                        and (parts := path_parts(it.get("Path")))}, len(items)==MAX_ITEMS, len(items))
                if stop_at_end and len(items)<MAX_ITEMS:
                    break
    except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
        pass
    return pages


def scopes(session_digest,user,service,creds,media,mcreds,mapping):
    # A session digest suffices; background jobs never need a raw cookie.
    args = (user["id"],session_digest,service["id"],service["revision"],creds,
            media["id"],media["revision"],mcreds,mapping)
    return digest(*args), import_hints.key(*args)


async def background_step(session_digest,user,service,live):
    """One completed-list page per scheduling slot; no per-user timers. Only
    an explicit mapping opt-in AND a valid session can start this read."""
    from . import store, transfer_browser
    from ..sampling import coordinator

    try:
        mapping = validate_mapping((service.get("settings") or {}).get("import_mapping"))
        if not mapping or mapping.get("background") is not True or not live():
            return
        media = store.get_service(mapping["jellyfin_id"],user["id"])
        if (not media or media["adapter_id"]!="jellyfin" or media["credential_mode"]!="per-user"
                or not store.can_access(media,user)):
            return

        def check():
            if not live():
                raise AccessChanged(None)
            for expected in (service,media):
                current = store.get_service(expected["id"],user["id"])
                if (not current or current["revision"]!=expected["revision"] or not store.can_access(current,user)):
                    raise AccessChanged(None)

        check()
        creds = store.load_credentials(service["id"],user["id"],expected_revision=service["revision"])
        mcreds = store.load_credentials(media["id"],user["id"],expected_revision=media["revision"])
        if not creds or not (mcreds.get("token") or mcreds.get("api_key")):
            return
        scope,hkey = scopes(session_digest,user,service,creds,media,mcreds,mapping)
        key = digest("background-page",scope)
        before = cursor(key,"")
        # First page gets one extra slot every four turns, while the ordinary
        # continuation still advances through every older page. Aria2's
        # stopped-bank and qBit completion-time ordering put new jobs first.
        priority_key=digest("background-priority",scope)
        turn=cursor(priority_key,0)
        priority=bool(before) and turn%4==3
        position = transfer_browser.start(service["adapter_id"],"complete","" if priority else before)
        scan = BackgroundImportScan(scope,position,check,hkey)
        async with asyncio.timeout(8), coordinator().adapters:
            check()
            data = await transfer_browser.page(service,creds,"complete",position,mapping,scan)
            check()
            if data.get("state")!="ready":
                return
            await scan.correlate(data["items"],media,mcreds)
            # Rotate catalogue pages; per-page and per-task cursors survive each turn.
            # Empty tail pages wrap when the upstream list shrinks.
            if not priority:
                advance(key,before,data.get("next") or "")
            advance(priority_key,turn,(turn+1)%4)
    except (AccessChanged,store.ServiceChanged,store.CredentialUnreadable,ValueError,TimeoutError):
        return
