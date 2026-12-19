import React, { useCallback, useEffect, useId, useState } from 'react';
import type { PanelUser } from './auth';
import { AuditError, auditActionLabel, loadAuditPage } from './admin-audit-api';
import type { AuditPage, AuditRecordBounds } from './admin-audit-api';

type Identity = Pick<PanelUser, 'id' | 'role'>;
type PageRequest = { before: string | null };
type Result = { request: PageRequest } & (
  | { page: AuditPage; error?: never }
  | { error: string; page?: never }
);
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const action = 'focus-ring rounded-xl border border-slate-700 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40';
const shortId = (id: string | null) => id ? id.slice(0, 8) + '…' : '未记录';

function errorMessage(error: unknown): string {
  if (error instanceof AuditError) {
    switch (error.reason) {
      case 'auth': return '登录已过期，请重新登录。';
      case 'forbidden': return '当前账号没有查看服务审计的权限。';
      case 'account': return '登录账号已变化，请刷新面板后再查看。';
      case 'invalid': return '审计返回的数据格式不正确。';
    }
  }
  return '暂时无法读取服务审计，请稍后重试。';
}

function AuditTime({ epoch }: { epoch: number | null }) {
  if (epoch === null) return <span className="text-slate-400">时间未记录</span>;
  const timestamp = new Date(epoch * 1000);
  return <time className="text-slate-400" dateTime={timestamp.toISOString()}>{dateFormat.format(timestamp)}</time>;
}

export function AuditRecordSummary({ bounds }: { bounds: AuditRecordBounds }) {
  return <div className="space-y-1 text-xs text-slate-400">
    <p>当前保留的记录（按写入顺序）</p>
    <dl className="flex flex-wrap gap-x-4 gap-y-1">
      <div className="flex gap-1"><dt>首条：</dt><dd><AuditTime epoch={bounds.first_written_at} /></dd></div>
      <div className="flex gap-1"><dt>末条：</dt><dd><AuditTime epoch={bounds.last_written_at} /></dd></div>
    </dl>
  </div>;
}

function AuditResults({ identity, onClose }: { identity: Identity; onClose: () => void }) {
  const [request, setRequest] = useState<PageRequest>({ before: null });
  const [result, setResult] = useState<Result | null>(null);
  const { id, role } = identity;

  useEffect(() => {
    const controller = new AbortController();
    const close = () => { controller.abort(); onClose(); };
    const stopWhenHidden = () => { if (document.hidden) close(); };
    window.addEventListener('pagehide', close);
    document.addEventListener('visibilitychange', stopWhenHidden);
    if (document.hidden) close();
    else void loadAuditPage({ id, role }, request.before, controller.signal).then(page => {
      if (!controller.signal.aborted) setResult({ request, page });
    }).catch(error => {
      if (controller.signal.aborted) return;
      if (error instanceof AuditError && error.reason === 'auth') {
        window.dispatchEvent(new Event('nas:auth-expired'));
      }
      setResult({ request, error: errorMessage(error) });
    });
    return () => {
      controller.abort();
      window.removeEventListener('pagehide', close);
      document.removeEventListener('visibilitychange', stopWhenHidden);
    };
  }, [id, role, request, onClose]);

  // Never display the previous page while a new request is pending, even if
  // an already-resolved request callback ran before its effect cleanup.
  const current = result?.request === request ? result : null;
  const page = current?.page;
  return <div className="mt-4 space-y-3" aria-busy={!current}>
    {!current && <p role="status" className="text-xs text-slate-400">正在读取服务审计…</p>}
    {current?.error && <div className="flex flex-wrap items-center gap-2">
      <p role="alert" className="text-xs text-amber-200">{current.error}</p>
      <button type="button" className={action} onClick={() => setRequest({ before: request.before })}>重试</button>
    </div>}
    {page?.record_bounds && <AuditRecordSummary bounds={page.record_bounds} />}
    {page && (page.events.length === 0
      ? <p role="status" className="text-xs text-slate-400">{request.before === null ? '暂无服务审计记录。' : '没有更早的记录。'}</p>
      : <>
        <p role="status" className="text-xs text-slate-400">本页 {page.count} 条</p>
        <ul aria-label="服务审计事件" className="divide-y divide-slate-800 rounded-xl border border-slate-800">
          {page.events.map(event => <li key={event.id} className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1 px-3 py-2 text-xs">
              <div className="space-y-1">
                <div className="font-medium text-slate-200">{auditActionLabel[event.action]}</div>
                <div className="break-words text-slate-400">账号 {shortId(event.actor_id)} · 服务 {shortId(event.service_id)}</div>
              </div>
              <AuditTime epoch={event.created_at} />
            </li>)}
        </ul>
      </>)}
    {(request.before || page?.next_before) && <nav aria-label="服务审计分页" className="flex flex-wrap gap-2">
      {request.before && <button type="button" className={action} onClick={() => setRequest({ before: null })}>返回最新记录</button>}
      {page?.next_before && <button type="button" className={action} onClick={() => setRequest({ before: page.next_before })}>更早记录</button>}
    </nav>}
  </div>;
}

function AuditSection({ identity }: { identity: Identity }) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const region = useId();

  return <article className="rounded-2xl border border-slate-800 bg-slate-900/55 p-5">
    <h2 className="text-sm font-semibold text-slate-100">服务审计</h2>
    <p className="mt-2 text-xs text-slate-400">只读查看近期的服务关联、配置与凭据变更，不显示凭据内容。</p>
    <button type="button" className={action + ' mt-3'} aria-expanded={open} aria-controls={region}
      onClick={() => setOpen(value => !value)}>{open ? '收起服务审计' : '查看服务审计'}</button>
    <div id={region}>{open && <AuditResults identity={identity} onClose={close} />}</div>
  </article>;
}

export function AdminAudit({ user }: { user: Identity }) {
  if (user.role !== 'admin') return null;
  return <AuditSection key={user.id} identity={user} />;
}
