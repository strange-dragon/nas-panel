"""Bounded download observation integrated into the existing minute sampler.

Off by default. The existing user-scoped collector preserves ACL, target revision,
credentials and transition semantics. No new persistent worker or download.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from . import auth, config, runtime_settings
from .integrations import runtime, store

log=logging.getLogger(__name__)
_MAX_JOBS=2


class DownloadObserver:
    def __init__(self):
        self.cursor:tuple[str,str]|None=None

    @staticmethod
    def enabled():
        return runtime_settings.get_bool("DOWNLOAD_ACTIVITY_BACKGROUND",config.DOWNLOAD_ACTIVITY_BACKGROUND)

    async def tick(self):
        if not self.enabled():
            self.cursor=None
            return
        try:
            sessions=auth.activity_observer_sessions()
            candidates=[]
            for digest,user in sessions:
                for entry in store.list_services(user):
                    if entry.get("adapter_id") not in {"qbittorrent","aria2"} or not entry.get("credentials_configured"):
                        continue
                    key=(str(user["id"]),str(entry["id"]))
                    candidates.append((key,digest,user))
            if not candidates:
                self.cursor=None
                return
            candidates.sort(key=lambda row:row[0])
            start=next((i for i,row in enumerate(candidates) if self.cursor is None or row[0]>self.cursor),0)
            selected=(candidates[start:]+candidates[:start])[:_MAX_JOBS]
            self.cursor=selected[-1][0]
            async def observe(row):
                key,digest,user=row
                def guard():
                    return self.enabled() and auth.activity_observer_session_valid(digest,user)
                if not guard():
                    return
                service=store.get_service(key[1])
                if not service or not store.can_access(service,user):
                    return
                try:
                    await runtime.collect_service_data(service,user,session_guard=guard)
                except (store.ServiceChanged,ValueError,TimeoutError):
                    pass
            await asyncio.gather(*(observe(row) for row in selected),return_exceptions=True)
        except (OSError,sqlite3.Error,ValueError,TypeError):
            log.warning("Background download observation unavailable")
