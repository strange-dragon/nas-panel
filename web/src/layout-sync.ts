import type { Layout } from './types';

type StoragePort = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
type Phase = 'local' | 'loading' | 'ready' | 'pending' | 'saving' | 'error' | 'conflict';
type Snapshot = Readonly<{ layout: Layout; phase: Phase; hasDraft: boolean; draftStored: boolean }>;
type Versioned = { layout: Layout | null; etag: string };
type Draft = { layout: Layout; base: string | null; edit: number };

const etagPattern = /^"layout-(?:unconfigured|[a-f0-9]{32}|[a-f0-9]{64})"$/;

type Options = {
  account: string;
  endpoint: string;
  storageKey: string;
  fallback: Layout;
  normalize: (layout: Layout) => Layout;
  shared?: StoragePort;
  tab?: StoragePort;
  fetcher?: typeof fetch;
  events?: Window;
  delay?: number;
};

const object = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

function isLayout(value: unknown): value is Layout {
  return object(value) && Array.isArray(value.groups) && value.groups.every(object)
    && Array.isArray(value.services) && value.services.every(object)
    && (value.rev === undefined || (Number.isInteger(value.rev) && Number(value.rev) >= 0));
}

// Compare the actual JSON snapshot, ignoring object member order but retaining
// the order of cards/services and every persisted extension field.
function layoutJson(value: unknown): string | undefined {
  return JSON.stringify(value, (_key: string, item: unknown) => object(item)
    ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]]))
    : item);
}

function load(storage: StoragePort | undefined, key: string): unknown {
  try {
    const raw = storage?.getItem(key);
    return raw == null ? null : JSON.parse(raw);
  } catch { return null; }
}

function store(storage: StoragePort | undefined, key: string, data: unknown): boolean {
  if (!storage) return false;
  try {
    if (data == null) storage.removeItem(key);
    else storage.setItem(key, JSON.stringify(data));
    return true;
  } catch { return false; }
}

class LayoutRequestError extends Error {
  constructor(readonly kind: 'conflict' | 'account' | 'auth' | 'server') {
    super(kind);
  }
}

export function createLayoutSync(options: Options) {
  const { account, endpoint, storageKey, fallback, normalize, shared, tab, events } = options;
  const fetcher = options.fetcher ?? globalThis.fetch;
  const cacheKey = storageKey + ':server';
  const draftKey = storageKey + ':draft';
  const rawCache = endpoint ? load(shared, cacheKey) : null;
  const cache = object(rawCache) && typeof rawCache.etag === 'string' && etagPattern.test(rawCache.etag)
    && isLayout(rawCache.layout) ? { etag: rawCache.etag, layout: normalize(rawCache.layout) } : null;
  const rawDraft = endpoint ? load(tab, draftKey) : null;
  let edit = 0;
  let draft: Draft | null = object(rawDraft) && isLayout(rawDraft.layout)
    && (rawDraft.base === null || (typeof rawDraft.base === 'string' && etagPattern.test(rawDraft.base)))
    ? { layout: normalize(rawDraft.layout), base: typeof rawDraft.base === 'string' ? rawDraft.base : null,
        edit: ++edit } : null;
  let view: Snapshot = {
    layout: draft?.layout ?? cache?.layout ?? fallback,
    phase: endpoint ? 'loading' : 'local',
    hasDraft: draft !== null,
    draftStored: draft !== null,
  };
  let known: Versioned | null = null;
  let running = false, epoch = 0, reading = false, writing = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pending: AbortController | null = null;
  let warning = false;
  const listeners = new Set<() => void>();

  function publish(patch: Partial<Snapshot>) {
    const next = { ...view, ...patch };
    if (next.layout === view.layout && next.phase === view.phase
        && next.hasDraft === view.hasDraft && next.draftStored === view.draftStored) return;
    view = next;
    listeners.forEach(fn => fn());
  }

  function beforeUnload(event: BeforeUnloadEvent) {
    event.preventDefault();
    event.returnValue = '';
  }

  function updateWarning() {
    const next = running && draft !== null;
    if (next === warning) return;
    warning = next;
    if (next) events?.addEventListener('beforeunload', beforeUnload);
    else events?.removeEventListener('beforeunload', beforeUnload);
  }

  function setDraft(next: Draft | null) {
    draft = next;
    const ok = store(tab, draftKey, next);
    publish({ hasDraft: next !== null, draftStored: next !== null && ok });
    updateWarning();
  }

  function updateCache(remote: Versioned, layout: Layout) {
    store(shared, cacheKey, { etag: remote.etag, layout });
  }

  const alive = (generation: number, controller: AbortController) =>
    running && epoch === generation && pending === controller && !controller.signal.aborted;

  function expected(response: Response): string {
    if (response.status === 401) throw new LayoutRequestError('auth');
    const echoed = response.headers.get('X-NAS-User-ID');
    if ((echoed != null && echoed !== account) || response.status === 409) {
      throw new LayoutRequestError('account');
    }
    if (response.status === 412) throw new LayoutRequestError('conflict');
    const etag = response.headers.get('ETag');
    if (!response.ok || echoed !== account || !etag || !etagPattern.test(etag)) {
      throw new LayoutRequestError('server');
    }
    return etag;
  }

  function failure(error: unknown) {
    if (error instanceof LayoutRequestError && error.kind === 'auth') {
      events?.dispatchEvent(new Event('nas:auth-expired'));
    }
    publish({ phase: error instanceof LayoutRequestError && error.kind === 'conflict' ? 'conflict' : 'error' });
  }

  function schedule() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    if (!running || !known || !draft || reading || writing
        || view.phase === 'conflict' || view.phase === 'error') return;
    timer = setTimeout(() => {
      timer = null;
      void save();
    }, options.delay ?? 600);
  }

  async function read(discard = false) {
    if (!running || !endpoint || pending) return;
    const atStart = edit;
    const controller = new AbortController();
    const generation = epoch;
    pending = controller;
    reading = true;
    publish({ phase: 'loading' });
    try {
      const response = await fetcher(endpoint, {
        headers: { Accept: 'application/json', 'X-NAS-User-ID': account },
        credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      });
      if (!alive(generation, controller)) return;
      const etag = expected(response);
      const data: unknown = await response.json();
      if (!alive(generation, controller)) return;
      let next: Layout | null;
      if (object(data) && data.groups === null && data.services === null) next = null;
      else if (isLayout(data)) next = normalize(data);
      else throw new LayoutRequestError('server');
      known = { etag, layout: next };
      const current = next ?? fallback;
      updateCache(known, current);

      if (discard && atStart !== edit) {
        publish({ phase: 'conflict' });
        return;
      }
      // A lost PUT response can leave a draft that the verified server already
      // holds. Compare with the raw reply rather than folding differences away
      // during layout normalization. Do not retry the write in this case.
      const alreadySaved = response.status === 200 && etag !== '"layout-unconfigured"'
        && draft && next && draft.base !== etag && layoutJson(data) === layoutJson(draft.layout);
      if (discard || alreadySaved) {
        setDraft(null);
      }
      if (!draft) {
        publish({ layout: current, phase: 'ready' });
      } else if (draft.base === etag || (draft.base === null && next === null)) {
        if (draft.base === null) setDraft({ ...draft, base: etag });
        publish({ phase: 'pending' });
      } else {
        // The server is newer, or we edited before learning its baseline.
        // Keep the draft; only an explicit discard can load the server copy.
        publish({ phase: 'conflict' });
      }
    } catch (error) {
      if (alive(generation, controller)) failure(error);
    } finally {
      if (alive(generation, controller)) {
        pending = null;
        reading = false;
        schedule();
      }
    }
  }

  async function save() {
    if (!running || !known || !draft || pending || view.phase === 'conflict') return;
    const sent = draft;
    if (sent.base !== known.etag) {
      publish({ phase: 'conflict' });
      return;
    }
    const controller = new AbortController();
    const generation = epoch;
    pending = controller;
    writing = true;
    publish({ phase: 'saving' });
    try {
      const response = await fetcher(endpoint, {
        method: 'PUT', credentials: 'same-origin', signal: controller.signal,
        headers: { Accept: 'application/json', 'Content-Type': 'application/json',
          'X-NAS-User-ID': account, 'If-Match': sent.base },
        body: JSON.stringify(sent.layout),
      });
      if (!alive(generation, controller)) return;
      const etag = expected(response);
      const reply: unknown = await response.json();
      if (!alive(generation, controller)) return;
      if (!object(reply) || reply.ok !== true) throw new LayoutRequestError('server');
      known = { etag, layout: sent.layout };
      updateCache(known, sent.layout);
      if (draft?.edit === sent.edit) {
        setDraft(null);
        publish({ phase: 'ready' });
      } else if (draft) {
        // Never abort a previous write just because another edit arrived.
        // The newer local edit can now use the confirmed, same-tab revision.
        setDraft({ ...draft, base: etag });
        publish({ phase: 'pending' });
      }
    } catch (error) {
      if (alive(generation, controller)) failure(error);
    } finally {
      if (alive(generation, controller)) {
        pending = null;
        writing = false;
        schedule();
      }
    }
  }

  function change(replace: (current: Layout) => Layout) {
    if (!running) return;
    const layout = normalize(replace(view.layout));
    if (JSON.stringify(layout) === JSON.stringify(view.layout)) return;
    ++edit;
    if (!endpoint) {
      const ok = store(shared, storageKey, layout);
      publish({ layout, phase: ok ? 'local' : 'error' });
      return;
    }
    setDraft({ layout, base: draft ? draft.base : known?.etag ?? cache?.etag ?? null, edit });
    publish({ layout, phase: view.phase === 'conflict' || view.phase === 'error'
      ? view.phase : writing ? 'saving' : 'pending' });
    schedule();
  }

  return {
    get: () => view,
    subscribe: (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; },
    change,
    retry: () => {
      if (view.phase !== 'error') return;
      if (!endpoint) {
        if (store(shared, storageKey, view.layout)) publish({ phase: 'local' });
      } else {
        // Re-read on ambiguous network errors. If our previous request really
        // landed, a newer ETag must never be silently overwritten.
        void read();
      }
    },
    readServer: () => { if (view.phase === 'conflict') void read(true); },
    start: () => {
      if (running) return;
      running = true;
      epoch++;
      updateWarning();
      if (endpoint) void read();
    },
    stop: () => {
      running = false;
      epoch++;
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending?.abort();
      pending = null;
      reading = writing = false;
      updateWarning();
    },
  };
}
