import React from 'react';
import { useBoundWidgetData, WIDGET_SOURCE_UNAVAILABLE } from './business-data';
import { Empty } from './primitives';
import type { Group } from './types';

export function metricRows(value: unknown): Array<[string, string | number | boolean]> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return [];
  return Object.entries(value).filter(([key, metric]) =>
    /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(key) &&
    (typeof metric === 'string' || typeof metric === 'boolean' || (typeof metric === 'number' && Number.isFinite(metric)))
  ).slice(0, 16) as Array<[string, string | number | boolean]>;
}
export function RestMetricSummary({ metrics }: { metrics: unknown }) {
  const rows = metricRows(metrics).slice(0, 2);
  if (!rows.length) return null;
  return <dl className="mx-2 mt-1 grid gap-0.5 text-[11px] text-slate-400">
    {rows.map(([key, value]) => <div key={key} className="flex min-w-0 justify-between gap-2">
      <dt className="truncate">{key}</dt><dd className="truncate text-slate-200">{String(value)}</dd>
    </div>)}
  </dl>;
}
export function RestMetricsContent({ data, pinned }: { data: { state: string; name: string; metrics?: unknown } | null; pinned: boolean }) {
  if (!data) return <Empty title={pinned ? WIDGET_SOURCE_UNAVAILABLE : '请选择通用 REST 服务'} desc="关联服务后，在编辑模式选择该卡片的数据来源。" hint={null} />;
  const rows = data.state === 'ready' ? metricRows(data.metrics) : [];
  if (data.state !== 'ready') {
    const message = data.state === 'credentials_required' ? '请配置当前服务的采集账号。'
      : data.state === 'invalid_credentials' ? 'REST 采集凭据无效，请重新验证。'
      : data.state === 'http_credentials_blocked' ? '受保护的凭据需要安全的上游地址。'
      : '请检查 REST 服务连接和字段配置。';
    return <Empty title="指标暂不可用" desc={message} hint={null} />;
  }
  if (!rows.length) return <Empty title="没有可展示的指标" desc="在服务中心配置 JSON 字段映射。" hint={null} />;
  return <div className="px-5 pb-5">
    <p className="mb-3 truncate text-xs text-slate-400">{data.name}</p>
    <dl className="grid grid-cols-[repeat(auto-fit,minmax(8rem,1fr))] gap-2">
      {rows.map(([key, value]) => <div key={key} className="min-w-0 rounded-xl bg-slate-800/40 p-3">
        <dt className="break-all text-xs text-slate-400">{key}</dt>
        <dd className="mt-1 break-words text-lg font-medium text-slate-100">{String(value)}</dd>
      </div>)}
    </dl>
  </div>;
}

export function RestMetrics({ group }: { group: Group }) {
  const { data, pinned } = useBoundWidgetData('rest', group);
  return <RestMetricsContent data={data} pinned={pinned} />;
}
