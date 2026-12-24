export type PublicSummaryState = 'ready' | 'cached' | 'partial' | 'stale' | 'unavailable' | 'disabled';

const VALID_STATES = new Set<PublicSummaryState>(['ready', 'cached', 'partial', 'stale', 'unavailable', 'disabled']);

export function summaryState(value: unknown): PublicSummaryState {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return 'unavailable';
  const state = (value as Record<string, unknown>).state;
  return typeof state === 'string' && VALID_STATES.has(state as PublicSummaryState)
    ? state as PublicSummaryState
    : 'unavailable';
}

export function summaryPercent(value: unknown): number | null {
  if (!['ready','cached','partial'].includes(summaryState(value)) || !value || typeof value !== 'object') return null;
  const percent = (value as Record<string, unknown>).used_percent;
  return typeof percent === 'number' && Number.isFinite(percent) && percent >= 0 && percent <= 100
    ? percent : null;
}

export function summaryRate(value: unknown, key: 'down_mb_s' | 'up_mb_s'): number | null {
  if (summaryState(value) !== 'ready' || !value || typeof value !== 'object') return null;
  const rate = (value as Record<string, unknown>)[key];
  return typeof rate === 'number' && Number.isFinite(rate) && rate >= 0 ? rate : null;
}

export function summaryHint(value: unknown, label: string): string {
  switch (summaryState(value)) {
    case 'ready': return label;
    case 'partial': return '仅已知卷（总量不完整）';
    case 'cached': return '含上次容量';
    case 'stale': return '采样已过期';
    case 'disabled': return '未启用';
    default: return '暂不可用';
  }
}
