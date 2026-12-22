import React from 'react';

const GUID = /^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;
type Library = { id?: unknown; url?: unknown; jellyfin_server_id?: unknown } | null | undefined;

// Jellyfin Web v10.11.x appRouter.getRouteUrl uses #/details?id=…&serverId=… .
// Use the registry's user-facing address, never an upstream-supplied URL or token.
// Playback/resume remains a user action in this browser's signed-in Jellyfin session.
export function jellyfinItemHref(library: Library, row: { id?: unknown } | null | undefined): string | undefined {
  const sid = library?.id, server = library?.jellyfin_server_id, id = row?.id;
  if (typeof sid !== 'string' || !sid || typeof server !== 'string' || !GUID.test(server)
      || typeof id !== 'string' || !id.startsWith(sid + ':') || typeof library?.url !== 'string') return;
  const item = id.slice(sid.length + 1);
  if (!GUID.test(item)) return;
  try {
    const url = new URL(library.url);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return;
    const base = url.pathname.replace(/\/+$/, '').replace(/\/web(?:\/index\.html)?$/i, '');
    url.pathname = base + '/web/index.html';
    url.hash = '/details?id=' + item + '&serverId=' + server;
    return url.toString();
  } catch { return; }
}

export function JellyfinItemLink({ library, item, children, className, label }: {
  library: Library; item: {id?: unknown} | null | undefined; children: React.ReactNode; className?: string; label?: string;
}) {
  const href = jellyfinItemHref(library, item);
  return href ? <a href={href} target="_blank" rel="noopener noreferrer" aria-label={label} className={className}>{children}</a>
    : <div className={className}>{children}</div>;
}
