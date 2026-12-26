type TransferRow = {
  id: string;
  name: string;
  progress: number;
  speed: number;
  size: string;
  status?: string;
  active?: boolean;
};

type TransferClient = {
  id: string;
  name: string;
  tone: string;
  scope?: string | null;
  active_count?: number | null;
  total_count?: number | null;
  download_speed?: number | null;
  statistics_state?: 'partial';
  items: TransferRow[];
};

type TransferSource = { id: string; adapter_id: string; data_state?: string; widgets?: string[] };
type TransferState = 'source_unavailable' | 'pending' | 'not_configured' | 'unavailable' | 'partial' | 'empty' | 'ready';

const ACTIVE_TRANSFER_STATUSES = new Set([
  'active', 'downloading', 'metaDL', 'forcedDL', 'stalledDL', 'forcedMetaDL',
  'uploading', 'forcedUP', 'stalledUP',
]);

const isActiveTransfer = (row: TransferRow) =>
  row.active === true || (row.active !== false && ACTIVE_TRANSFER_STATUSES.has(row.status || ''));

export const activeTransferCount = (client: TransferClient) => {
  if(client.statistics_state === 'partial')return null;
  const count = client.active_count;
  if (typeof count === 'number' && Number.isFinite(count) && count >= 0) return Math.floor(count);
  const rows = Array.isArray(client.items) ? client.items : [];
  // Legacy/mock rows predate the status field. Preserve their old summary while
  // using explicit state/active flags whenever a real adapter supplies them.
  const hasState = rows.some(row => row.active !== undefined || typeof row.status === 'string');
  return hasState ? rows.filter(isActiveTransfer).length : rows.length;
};

export const hasTransferRows = (clients: readonly TransferClient[]) =>
  clients.some(client => Array.isArray(client.items) && client.items.length > 0);

export const transferStatusLabel = (status?: string) => ({
  active: '进行中', downloading: '下载中', metaDL: '准备中', forcedDL: '强制下载',
  stalledDL: '下载停滞', forcedMetaDL: '准备中', uploading: '做种中', forcedUP: '强制做种',
  stalledUP: '做种停滞', waiting: '等待中', queued: '排队中', queuedDL: '排队中', queuedUP: '排队中',
  paused: '已暂停', pausedDL: '已暂停', pausedUP: '已暂停', error: '错误', missingFiles: '缺少文件',
  stoppedDL: '已停止下载', stoppedUP: '已停止做种',
  checkingDL: '检查中', checkingUP: '检查中', checkingResumeData: '检查中', allocating: '分配中',
  moving: '移动中', unknown: '未知状态', complete: '已完成', removed: '已移除',
} as Record<string, string>)[status || ''] || '';

export function summarizeTransfers(
  sample: { clients: TransferClient[] } | undefined,
  services: readonly TransferSource[] | undefined,
  mock: boolean = false,
  pin: string = '',
): { state: TransferState; clients: TransferClient[]; active: number | null; download: number | null; credentialsMissing: boolean } {
  const missing = { clients: [], active: null, download: null, credentialsMissing: false };
  if (!sample || (!mock && !services)) return { ...missing, state: 'pending' };

  const sources = (services ?? []).filter(source => source.adapter_id === 'qbittorrent' || source.adapter_id === 'aria2');
  const selected = !mock && pin ? sources.filter(source => source.id === pin && Array.isArray(source.widgets) && source.widgets.includes('transfer-list')) : sources;
  if (!mock && pin && !selected.length) return { ...missing, state: 'source_unavailable' };
  if (!mock && !selected.length) return { ...missing, state: 'not_configured' };
  const authorized = new Set(selected.map(source => source.id));
  const clients = mock ? sample.clients : sample.clients.filter(client => authorized.has(client.id));
  // Partial means authenticated task samples exist but their aggregates
  // cannot be reconciled. Do not fall back to counting the truncated rows.
  const complete = clients.filter(client=>client.statistics_state!=='partial');
  const measured = new Set(complete.map(client => client.id));
  const credentialsMissing = selected.some(source => !measured.has(source.id) && source.data_state === 'credentials_required');
  if (!mock && !clients.length) return { ...missing, state: selected.every(source => source.data_state === 'pending') ? 'pending' : 'unavailable', credentialsMissing };

  const active = complete.length ? complete.reduce((total, client) => total + (activeTransferCount(client) ?? 0), 0) : null;
  const download = complete.length ? complete.reduce((total, client) => total + (client.download_speed != null
    ? client.download_speed / (1024 * 1024)
    : (() => {
      const rows = Array.isArray(client.items) ? client.items : [];
      const hasState = rows.some(row => row.active !== undefined || typeof row.status === 'string');
      return rows.filter(row => !hasState || isActiveTransfer(row))
        .reduce((sum, row) => sum + (Number.isFinite(row.speed) ? row.speed : 0), 0);
    })()), 0) : null;
  const partial = !mock && selected.some(source => !measured.has(source.id));
  return { state: partial ? 'partial' : active ? 'ready' : 'empty', clients, active, download, credentialsMissing };
}
