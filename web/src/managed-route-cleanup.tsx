import React, { useEffect, useRef, useState } from 'react';
import { fetchJson, object, type ServiceRecord } from './service-api';

type Route = { service_id: string; host: string };
type Removal = { id: string; host: string; files: string[]; retained: number; canApply: boolean };
const root = '/api/services/provision/bundle/routes';
const idPattern = /^[0-9a-f]{32}$/;
function isRoute(row: unknown): row is Route {
  return object(row) && typeof row.service_id === 'string' && idPattern.test(row.service_id)
    && typeof row.host === 'string' && /^[A-Za-z0-9.-]{1,253}$/.test(row.host);
}
export async function readManagedRoutes(signal: AbortSignal) {
  const raw = await fetchJson(root, { signal });
  if (!object(raw) || typeof raw.configured !== 'boolean' || !Array.isArray(raw.routes) || !raw.routes.every(isRoute)) {
    throw new Error('已管理路由清单格式无效');
  }
  return { configured: raw.configured, routes: raw.routes as Route[] };
}
export async function reviewRemoval(userId: string, routeId: string, signal: AbortSignal, reviewed?: string): Promise<Removal> {
  if (!idPattern.test(routeId) || (reviewed !== undefined && !/^[0-9a-f]{64}$/.test(reviewed))) throw new Error('请选择路由并重新预检');
  const raw = await fetchJson(root + '/' + routeId + (reviewed ? '/remove' : '/preview-removal'), {
    method: 'POST', headers: { 'X-NAS-User-ID': userId }, signal,
    body: JSON.stringify(reviewed ? { confirm: 'REMOVE_ROUTE', plan_id: reviewed } : {}),
  });
  if (!object(raw) || raw.ready !== true || raw.applied !== Boolean(reviewed) || raw.dry_run !== !reviewed
      || raw.removed_service_id !== routeId || !isRoute({ service_id: routeId, host: raw.removed_host })
      || typeof raw.removed_host !== 'string' || typeof raw.plan_id !== 'string' || !/^[0-9a-f]{64}$/.test(raw.plan_id)
      || (reviewed && reviewed !== raw.plan_id) || !Array.isArray(raw.retained_service_ids)
      || !Array.isArray(raw.files) || !raw.files.every(f => object(f) && typeof f.path === 'string' && typeof f.changed === 'boolean')) {
    throw new Error('移除计划不匹配，请重新预检');
  }
  return { id: raw.plan_id, host: raw.removed_host, canApply: raw.can_apply === true,
    retained: raw.retained_service_ids.length, files: raw.files.filter(f => f.changed).map(f => f.path) };
}
export function ManagedRouteCleanup({ userId, services }: { userId: string; services: ServiceRecord[] }) {
  const [routes, setRoutes] = useState<Route[]>([]);
  const [selected, setSelected] = useState('');
  const [plan, setPlan] = useState<Removal | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  async function run(action: 'list' | 'preview' | 'apply') {
    if (active.current || (action !== 'list' && !selected)) return;
    if (action === 'apply' && (!plan?.canApply || !window.confirm('确认备份部署文件并移除 ' + plan.host + ' 的认证与代理配置？不会删除服务记录或执行重载。'))) return;
    const c = new AbortController();
    active.current = c;
    setBusy(true); setError(''); setNotice(''); setPlan(null);
    try {
      if (action === 'list') {
        setRoutes([]); setSelected('');
        const got = await readManagedRoutes(c.signal);
        if (!c.signal.aborted) {
          setRoutes(got.routes);
          setNotice(!got.configured ? '未挂载 SSO 部署目录。外部管理的路由需在部署端维护。' : got.routes.length ? '' : '挂载文件没有已管理路由。');
        }
      } else {
        const got = await reviewRemoval(userId, selected, c.signal, action === 'apply' ? plan!.id : undefined);
        if (c.signal.aborted) return;
        if (action === 'preview') setPlan(got);
        else {
          setRoutes(prev => prev.filter(row => row.service_id !== selected)); setSelected('');
          setNotice(got.host + ' 的配置已移除并备份；运行中的代理尚未重载。请在部署端校验、重载，再删除服务记录。');
        }
      }
    } catch (e) { if (!c.signal.aborted) setError(e instanceof Error ? e.message : '操作未完成，请重新检查路由'); }
    finally { if (!c.signal.aborted) { active.current = null; setBusy(false); } }
  }
  return <details className="rounded-xl border border-slate-800 p-3 text-xs text-slate-300">
    <summary className="focus-ring cursor-pointer text-sm">已管理路由 · 检查和移除</summary>
    <p className="my-2">只处理面板生成的路由。可清理服务已删除的旧条目；手工配置不会被移除。</p>
    <button type="button" className="focus-ring rounded border border-slate-700 p-2" disabled={busy} onClick={() => void run('list')}>读取挂载配置中的路由</button>
    {!!routes.length && <div className="my-2 flex flex-wrap items-center gap-2">
      <select aria-label="选择待移除的路由" disabled={busy} className="rounded bg-slate-900 p-2" value={selected} onChange={e => {
        setSelected(e.target.value); setPlan(null); setError(''); setNotice('');
      }}><option value="">请选择路由</option>{routes.map(r => <option key={r.service_id} value={r.service_id}>
        {r.host} · {services.find(s => s.id === r.service_id)?.name || '不在当前服务列表'}</option>)}</select>
      <button type="button" className="focus-ring rounded border border-slate-700 p-2" disabled={busy || !selected} onClick={() => void run('preview')}>预检移除</button>
    </div>}
    {plan && <div className="my-2 space-y-2">
      <p>将移除 {plan.host} （{selected}）的管理片段，保留其他 {plan.retained} 条路由。尚未写入。</p>
      <ul>{plan.files.map(path => <li key={path}>{path}</li>)}</ul>
      {plan.canApply ? <button type="button" className="focus-ring rounded border border-rose-700 p-2" disabled={busy} onClick={() => void run('apply')}>确认备份并移除所选路由</button> : <p>部署端未开启 SSO_APPLY_ENABLED，仅可预检。</p>}
    </div>}
    {notice && <p role="status" className="mt-2">{notice}</p>}
    {error && <p role="alert" className="mt-2 text-rose-300">{error}</p>}
  </details>;
}
