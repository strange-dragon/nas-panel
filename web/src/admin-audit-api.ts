import type { PanelUser } from './auth';

export const auditPageSize = 20;
const id64 = /^[0-9a-f]{64}$/;
const id32 = /^[0-9a-f]{32}$/;
const decimal = /^[1-9][0-9]{0,18}$/;
const maxId = 9223372036854775807n;
const maxTimestamp = 253402300799;
export const auditActionLabel = {
  'service.create': '关联服务',
  'service.update': '更新服务配置',
  'service.delete': '移除服务',
  'service.credentials.user': '变更个人凭据',
  'service.credentials.shared': '变更共享凭据',
  unknown: '其他服务操作',
} as const;

type AuditAction = keyof typeof auditActionLabel;
type AuditUser = Pick<PanelUser, 'id' | 'role'>;
type AuditFailure = 'auth' | 'forbidden' | 'account' | 'unavailable' | 'invalid';

export type AuditEvent = {
  id: string;
  action: AuditAction;
  actor_id: string | null;
  service_id: string | null;
  created_at: number | null;
};
export type AuditRecordBounds = {
  first_written_at: number | null;
  last_written_at: number | null;
};
export type AuditPage = {
  events: AuditEvent[];
  count: number;
  next_before: string | null;
  record_bounds?: AuditRecordBounds | null;
};
export class AuditError extends Error {
  constructor(readonly reason: AuditFailure) { super(reason); }
}

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
function cursor(value: unknown): value is string {
  return typeof value === 'string' && decimal.test(value) && BigInt(value) <= maxId;
}
function allowedAction(value: unknown): AuditAction {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(auditActionLabel, value)
    ? value as AuditAction : 'unknown';
}
function safeId(value: unknown, shape: RegExp): string | null {
  return typeof value === 'string' && shape.test(value) ? value : null;
}

function validTimestamp(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= maxTimestamp;
}

function readAuditPage(value: unknown, before: string | null): AuditPage {
  if (!object(value) || !Array.isArray(value.events) || value.events.length > auditPageSize ||
      value.count !== value.events.length) {
    throw new AuditError('invalid');
  }
  const next = cursor(value.next_before) ? value.next_before : null;
  if (value.next_before !== null && next === null) throw new AuditError('invalid');
  const events: AuditEvent[] = [];
  let previous = before === null ? maxId + 1n : BigInt(before);
  for (const raw of value.events as unknown[]) {
    if (!object(raw) || !cursor(raw.id) || BigInt(raw.id) >= previous) throw new AuditError('invalid');
    previous = BigInt(raw.id);
    const timestamp = raw.created_at;
    events.push({
      id: raw.id,
      action: allowedAction(raw.action),
      actor_id: safeId(raw.actor_id, id64),
      service_id: safeId(raw.service_id, id32),
      created_at: validTimestamp(timestamp) ? timestamp : null,
    });
  }
  if (next !== null && next !== events[events.length - 1]?.id) throw new AuditError('invalid');
  const page: AuditPage = { events, count: events.length, next_before: next };
  // Older servers omit the optional summary. A malformed summary must not
  // prevent reading an otherwise valid audit page.
  const bounds = value.record_bounds;
  if (before === null && !events.length && bounds === null) page.record_bounds = null;
  if (before === null && events.length && object(bounds) && bounds.last_written_at === events[0].created_at) {
    const oldest = validTimestamp(bounds.first_written_at) ? bounds.first_written_at : null;
    if (oldest !== null || bounds.first_written_at === null) {
      page.record_bounds = { first_written_at: oldest, last_written_at: events[0].created_at };
    }
  }
  return page;
}

export async function loadAuditPage(user: AuditUser, before: string | null, signal: AbortSignal): Promise<AuditPage> {
  if (user.role !== 'admin' || !id64.test(user.id)) throw new AuditError('forbidden');
  if (before !== null && !cursor(before)) throw new AuditError('invalid');
  signal.throwIfAborted();
  const query = new URLSearchParams({ limit: String(auditPageSize) });
  if (before !== null) query.set('before', before);
  else query.set('include_record_bounds', '1');
  const response = await fetch('/api/admin/audit?' + query, {
    method: 'GET', credentials: 'same-origin', cache: 'no-store', signal,
    headers: { Accept: 'application/json', 'X-NAS-User-ID': user.id },
  });
  signal.throwIfAborted();
  if (!response.ok) {
    throw new AuditError(response.status === 401 ? 'auth' : response.status === 403 ? 'forbidden'
      : response.status === 409 ? 'account' : 'unavailable');
  }
  const value: unknown = await response.json().catch(() => null);
  signal.throwIfAborted();
  return readAuditPage(value, before);
}
