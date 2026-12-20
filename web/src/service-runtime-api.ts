import { fetchJson, object } from './service-api';
import type { ServiceRecord } from './service-api';

export type SummaryRow = {
  id?: string | number;
  title?: string; name?: string; image_url?: string; img?: string;
  system?: string; artist?: string; status?: string;
  playcount?: string | number; progress?: string | number;
};
type Metrics = Record<string, string | number>;

type ComposeProject = { name: string; running: number; total: number };
export interface ServiceSummary {
  state: string; scope?: string; now_state?: string; albums_state?: string;
  games?: SummaryRow[]; media?: SummaryRow[]; recent_albums?: SummaryRow[];
  recent?: SummaryRow[]; now?: SummaryRow[]; containers?: SummaryRow[];
  continue?: SummaryRow;
  compose_projects?: ComposeProject[];
  library?: { media_items?: string | number };
  account?: { name?: string };
  server?: Metrics;
  counts?: Metrics;
  data?: Metrics;
  data?: Metrics;
}

function invalid(): never {
  throw new Error('服务数据返回的格式无效');
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined;
}
function integer(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}
function state(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 64;
}
function scalar(value: unknown): string | number | undefined {
  if (typeof value === 'string') return value;
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}
function metrics(value: unknown): Metrics | undefined {
  if (value === undefined || value === null) return undefined;
  if (!object(value)) return invalid();
  const entries: [string, string | number][] = [];
  for (const [key, raw] of Object.entries(value)) {
    const val = scalar(raw);
    if (val !== undefined) entries.push([key, val]);
  }
  return Object.fromEntries(entries);
}
function row(value: unknown): SummaryRow {
  if (!object(value)) return invalid();
  return {
    id: scalar(value.id), title: text(value.title), name: text(value.name), image_url: text(value.image_url),
    img: text(value.img), system: text(value.system), artist: text(value.artist), status: text(value.status),
    playcount: scalar(value.playcount), progress: scalar(value.progress),
  };
}
function rows(value: unknown): SummaryRow[] | undefined {
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value)) return invalid();
  return value.map(row);
}
function projects(value: unknown): ComposeProject[] | undefined {
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value)) return invalid();
  return value.map((item: unknown) => {
    if (!object(item) || typeof item.name !== 'string' || !integer(item.running) || !integer(item.total)) return invalid();
    return { name: item.name, running: item.running, total: item.total };
  });
}
function servicePath(id: string): string {
  return '/api/services/' + encodeURIComponent(id);
}

export async function getServiceSummary(
  id: string, refresh: boolean, signal?: AbortSignal,
): Promise<ServiceSummary> {
  const response = await fetchJson(servicePath(id) + '/data' + (refresh ? '?refresh=1' : ''), { signal });
  if (!object(response) || !object(response.data)) return invalid();
  const data = response.data;
  const currentState = data.state;
  if (!state(currentState)) return invalid();
  return {
    state: currentState, scope: text(data.scope), now_state: text(data.now_state), albums_state: text(data.albums_state),
    games: rows(data.games), media: rows(data.media), recent_albums: rows(data.recent_albums),
    recent: rows(data.recent), now: rows(data.now), containers: rows(data.containers),
    continue: data.continue == null ? undefined : row(data.continue),
    compose_projects: projects(data.compose_projects),
    library: object(data.library) ? { media_items: scalar(data.library.media_items) } : undefined,
    account: object(data.account) ? { name: text(data.account.name) } : undefined,
    server: metrics(data.server), counts: metrics(data.counts), data: metrics(data.data), data: metrics(data.data),
  };
}

export async function checkServiceHealth(
  userId: string, service: Pick<ServiceRecord, 'id' | 'revision'>,
): Promise<string> {
  const data = await fetchJson(servicePath(service.id) + '/test', {
    method: 'POST', headers: { 'X-NAS-User-ID': userId, 'X-NAS-Service-Revision': String(service.revision) },
  });
  if (!object(data) || typeof data.ok !== 'boolean' || !object(data.result)
      || typeof data.result.reachable !== 'boolean' || !state(data.result.health_state)
      || data.ok !== (data.result.health_state === 'healthy')) return invalid();
  return data.result.health_state;
}
