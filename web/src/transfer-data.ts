type TransferRow = {
  id: string;
  name: string;
  progress: number;
  speed: number;
  size: string;
  status?: string;
};

type TransferClient = {
  id: string;
  name: string;
  tone: string;
  scope?: string | null;
  active_count?: number | null;
  download_speed?: number | null;
  items: TransferRow[];
};

type TransferSource = { id: string; adapter_id: string; data_state?: string; widgets?: string[] };
type TransferState = 'source_unavailable' | 'pending' | 'not_configured' | 'unavailable' | 'partial' | 'empty' | 'ready';

export const activeTransferCount = (client: TransferClient) => client.active_count ?? client.items.length;

export const hasTransferRows = (clients: readonly TransferClient[]) =>
  clients.some(client => Array.isArray(client.items) && client.items.length > 0);

export const transferStatusLabel = (status?: string) => ({
  active: '进行中', downloading: '下载中', metaDL: '准备中', forcedDL: '强制下载',
  stalledDL: '下载停滞', forcedMetaDL: '准备中', uploading: '做种中', forcedUP: '强制做种',
  stalledUP: '做种停滞', waiting: '等待中', paused: '已暂停', error: '错误',
  complete: '已完成', removed: '已移除',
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
  const measured = new Set(clients.map(client => client.id));
  const credentialsMissing = selected.some(source => !measured.has(source.id) && source.data_state === 'credentials_required');
  if (!mock && !clients.length) return { ...missing, state: 'unavailable', credentialsMissing };

  const active = clients.reduce((total, client) => total + activeTransferCount(client), 0);
  const download = clients.reduce((total, client) => total + (client.download_speed != null
    ? client.download_speed / (1024 * 1024)
    : client.items.reduce((sum, row) => sum + row.speed, 0)), 0);
  const partial = !mock && selected.some(source => !measured.has(source.id));
  return { state: partial ? 'partial' : active ? 'ready' : 'empty', clients, active, download, credentialsMissing };
}
