"""Optional bounded observation for already authorized live sessions."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from time import monotonic, time
from . import auth, config, runtime_settings, shared_downloads
from .integrations import runtime, store

log = logging.getLogger(__name__)
_MAX_JOBS = 8
_CONCURRENCY = 2
_START_BUDGET = 8  # do not start another wave after this many seconds


class DownloadObserver:
    def __init__(self):
        # A service cursor revisits the same user; None means their page was exhausted.
        self.shared_cursor = ""
        self.cursor: tuple[str, str | None] | None = None

    @staticmethod
    def enabled():
        return runtime_settings.get_bool("DOWNLOAD_ACTIVITY_BACKGROUND", config.DOWNLOAD_ACTIVITY_BACKGROUND)

    async def tick(self):
        if not self.enabled():
            self.cursor = None
            self.shared_cursor = ""
            shared_downloads._baselines.clear()
            return
        try:
            if shared_downloads.enabled(): shared_downloads.prune(int(time()))
            after, service_after = self.cursor or ("", None)
            sessions = auth.activity_observer_sessions(after, service_after is not None)
            if not sessions and after:
                self.cursor = None
                after, service_after = "", None
                sessions = auth.activity_observer_sessions()
            shared = shared_downloads.grants(self.shared_cursor)
            if not shared and self.shared_cursor:
                self.shared_cursor = ""
                shared = shared_downloads.grants()
            if not shared and not sessions:
                return
            candidates = []
            for digest, user in sessions:
                for entry in store.list_services(user):
                    if entry.get("adapter_id") not in {"qbittorrent", "aria2"} or not entry.get("credentials_configured"):
                        continue
                    sid = str(entry["id"])
                    work = []
                    if not (entry.get("credential_mode") == "shared" and shared_downloads.active(sid,entry.get("download_revision",entry.get("config_revision",entry.get("revision"))))):
                        work.append((sid,False))
                    if entry.get("background_import_enabled") is True:
                        # Separate work item under the SAME eight-job/two-slot
                        # round-robin budget, including when shared sampling owns completion.
                        work.append((sid+":import",True))
                    for ordering, media in work:
                        key = str(user["id"]), ordering
                        if key[0] == after and service_after is not None and key[1] <= service_after:
                            continue
                        candidates.append((key, digest, user, sid, media))
            candidates.sort(key=lambda row: row[0])
            deadline = monotonic() + _START_BUDGET
            private_done = shared_done = total = 0
            while total < _MAX_JOBS and (not total or (self.enabled() and monotonic() < deadline)):
                wave = []
                # Offer each source a slot in every wave, fill spare capacity
                # from the other source, never exceed existing global budget.
                while len(wave) < min(_CONCURRENCY,_MAX_JOBS-total):
                    added=False
                    if shared_done < len(shared):
                        ticket=shared[shared_done]; shared_done+=1
                        wave.append(shared_downloads.observe(ticket));self.shared_cursor=ticket[0];added=True
                    if len(wave) < min(_CONCURRENCY,_MAX_JOBS-total) and private_done<len(candidates):
                        row=candidates[private_done];private_done+=1
                        wave.append(self._observe(row));self.cursor=row[0];added=True
                    if not added:break
                if not wave:break
                await asyncio.gather(*wave,return_exceptions=True)
                total+=len(wave)
            if private_done == len(candidates) and sessions:
                self.cursor = (sessions[-1][1]["id"], None) if len(sessions) == auth.ACTIVITY_USER_PAGE else None
        except (OSError, sqlite3.Error, ValueError, TypeError):
            log.warning("Background download observation unavailable")

    async def _observe(self, row):
        key, digest, user, sid, media = row

        def guard():
            return self.enabled() and auth.activity_observer_session_valid(digest, user)
        if not guard():
            return
        service = store.get_service(sid, user["id"])
        if service and store.can_access(service, user):
            if media:
                from .integrations.media_import import background_step
                await background_step(digest,user,service,guard)
            else:
                await runtime.collect_service_data(service, user, session_guard=guard)
