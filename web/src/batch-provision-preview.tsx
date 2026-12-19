import React, { useEffect, useRef, useState } from 'react';
import { fetchJson, object, type ServiceRecord } from './service-api';
import { isReviewOnlyPreview, type ProvisionPreview } from './service-actions-api';

const modes = {
  forward_auth: 'Forward Auth',
  oidc: '原生 OIDC',
  trusted_proxy: '可信代理身份头',
  local: '保留应用本地登录',
} as const;
type Mode = keyof typeof modes;
type Choice = { service_id: string; revision: number; auth_mode: Mode };
function isMode(value: string): value is Mode {
  return Object.prototype.hasOwnProperty.call(modes, value);
}

export async function loadBatchPreview(userId: string, services: Choice[], signal: AbortSignal) {
  if (!services.length || services.length > 20 || new Set(services.map(s => s.service_id)).size !== services.length) {
    throw new Error('请选择 1–20 个不同的服务');
  }
  const raw = await fetchJson('/api/services/provision/batch-preview', {
    method: 'POST', headers: { 'X-NAS-User-ID': userId }, signal, body: JSON.stringify({ services }),
  });
  if (object(raw) && raw.applied === false && raw.requires_manual_merge === true && Array.isArray(raw.previews)
      && raw.previews.length === services.length && raw.previews.every(isReviewOnlyPreview)) {
    const returned = new Map(raw.previews.map(p => [p.service_id, p.auth_mode]));
    if (returned.size === services.length && services.every(s => returned.get(s.service_id) === s.auth_mode)) {
      return raw.previews as ProvisionPreview[];
    }
  }
  throw new Error('批量预览返回的格式无效');
}

export function BatchProvisionPreview({ userId, services, allowedModes, renderPreview, onRefresh }: {
  userId: string;
  services: ServiceRecord[];
  allowedModes: (service: ServiceRecord) => string[];
  renderPreview: (preview: ProvisionPreview) => React.ReactNode;
  onRefresh: () => void;
}) {
  const [choices, setChoices] = useState<Choice[]>([]);
  const [result, setResult] = useState<ProvisionPreview[] | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const active = useRef<AbortController | null>(null);
  const eligible = services.map(s => ({ s, options: allowedModes(s).filter(isMode) }))
    .filter(({ s, options }) => s.public_url && options.length);
  const stale = choices.some(choice => !eligible.some(({ s, options }) =>
    s.id === choice.service_id && s.revision === choice.revision && options.includes(choice.auth_mode)));

  function reset() {
    active.current?.abort();
    active.current = null;
    setResult(null);
    setError('');
    setBusy(false);
  }
  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => { if (stale) reset(); }, [stale]);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active.current || stale || !choices.length || choices.length > 20) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError('');
    setResult(null);
    try {
      const previews = await loadBatchPreview(userId, choices, controller.signal);
      if (active.current === controller) setResult(previews);
    } catch (err) {
      if (active.current === controller) setError(err instanceof Error ? err.message : '暂时无法生成批量预览');
    } finally {
      if (active.current === controller) {
        active.current = null;
        setBusy(false);
      }
    }
  }

  return <details className="rounded-xl border border-slate-800 p-3">
    <summary className="focus-ring cursor-pointer text-sm font-medium text-slate-300">批量预览代理配置</summary>
    <p className="my-2 text-xs text-slate-400">为每项服务明确选择认证方式（最多 20 项）。仅生成独立片段，需要人工检查并合并；不会应用或重载代理。</p>
    {!eligible.length ? <p className="text-xs text-slate-400">暂无设置了公开地址且支持代理预览的服务。</p> :
      <form className="space-y-3" onSubmit={submit}>
        <div className="max-h-80 space-y-2 overflow-auto">
          {eligible.map(({ s, options }) => {
            const choice = choices.find(c => c.service_id === s.id);
            const value = choice && choice.revision === s.revision && options.includes(choice.auth_mode) ? choice.auth_mode : '';
            return <label key={s.id} className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-300">
              <span>{s.name}</span>
              <select aria-label={s.name + '：认证方式'} value={value} className="focus-ring rounded-lg border border-slate-700 bg-slate-900 px-2 py-2"
                disabled={!choice && choices.length >= 20} onChange={e => {
                  const mode = e.target.value;
                  reset();
                  setChoices(previous => {
                    const others = previous.filter(row => row.service_id !== s.id);
                    return isMode(mode) && options.includes(mode) && others.length < 20
                      ? [...others, { service_id: s.id, revision: s.revision, auth_mode: mode }] : others;
                  });
                }}>
                <option value="">不选此服务</option>
                {options.map(mode => <option key={mode} value={mode}>{modes[mode]}</option>)}
              </select>
            </label>;
          })}
        </div>
        <div className="flex flex-wrap gap-3">
          <button className="focus-ring rounded-lg bg-accent px-3 py-2 text-xs font-semibold text-slate-950 disabled:opacity-40"
            type="submit" disabled={busy || stale || !choices.length}>{busy ? '生成中…' : '生成只读预览'}</button>
          <button className="focus-ring rounded-lg border border-slate-700 px-3 py-2 text-xs" type="button" onClick={() => {
            reset(); setChoices([]); onRefresh();
          }}>刷新服务并清空选择</button>
        </div>
      </form>}
    {stale && <p role="alert" className="mt-2 text-xs text-amber-300">服务配置已变化，请刷新服务后重新选择。</p>}
    {!stale && error && <p role="alert" className="mt-2 text-xs text-rose-300">{error}。如配置有更新，请刷新服务后重新选择。</p>}
    {!stale && result && <div className="mt-3 space-y-2">
      <p role="status" className="text-xs text-slate-400">已生成 {result.length} 份独立预览 · 未应用</p>
      {result.map(preview => <details key={preview.service_id} className="rounded-lg border border-slate-800 p-2">
        <summary className="focus-ring cursor-pointer text-xs">{eligible.find(({ s }) => s.id === preview.service_id)?.s.name}</summary>
        <div className="mt-2">{renderPreview(preview)}</div>
      </details>)}
    </div>}
  </details>;
}
