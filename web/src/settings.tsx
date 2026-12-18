import React, { useState } from 'react';
import type { PanelUser } from './auth';
import { AdminAudit } from './admin-audit';
import { Icon } from './primitives';
import { useLiveStatus } from './store';
import type { useLayout } from './layout';

type LayoutStatusProps = Pick<ReturnType<typeof useLayout>, 'sync' | 'retrySync' | 'loadServerLayout'>;

export function LayoutStatus({ sync, retrySync, loadServerLayout }: LayoutStatusProps) {
  const { phase, hasDraft, draftStored } = sync;
  const text = {
    local: '仅保存在当前浏览器',
    loading: '正在检查服务器布局',
    ready: '服务器布局已同步',
    pending: '有待保存的更改',
    saving: '正在保存到服务器',
    error: '布局同步失败',
    conflict: '服务器布局已在其他标签或设备上更新',
  }[phase];
  const discard = () => {
    if (window.confirm('读取服务器布局会丢弃当前标签草稿。可先导出本地布局。继续读取？')) loadServerLayout();
  };
  return <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
    <span role="status" className={phase === 'conflict' || phase === 'error' ? 'text-amber-200' : 'text-slate-400'}>
      {text}{hasDraft && (phase === 'error' || phase === 'conflict')
        ? draftStored ? '，此标签的草稿仍保留' : '，草稿只在当前页面，请先导出' : ''}
    </span>
    {phase === 'error' && <button type="button" onClick={retrySync} className={action}>重试同步</button>}
    {phase === 'conflict' && <button type="button" onClick={discard} className={action}>读取服务器版本</button>}
  </div>;
}

type Props = LayoutStatusProps & {
  user: PanelUser; onServices: () => void; onLogout: () => Promise<void>;
  onExport: () => void; onReset: () => void; isDefault: boolean;
};
const card = 'rounded-2xl border border-slate-800 bg-slate-900/55 p-5';
const action = 'focus-ring rounded-xl border border-slate-700 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40';
export function SettingsPage({ user, onServices, onLogout, onExport, onReset, isDefault, sync, retrySync, loadServerLayout }: Props) {
  const { mode, phase, lastUpdated } = useLiveStatus();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const logout = async () => {
    setBusy(true); setError('');
    try { await onLogout(); } catch (e) { setError(e instanceof Error ? e.message : '退出失败'); }
    finally { setBusy(false); }
  };
  return <section className="mx-auto max-w-[1320px] space-y-5">
    <h1 className="flex items-center gap-2 text-xl font-semibold text-slate-100">
      <span className="grid h-9 w-9 place-items-center rounded-xl bg-accent/10 text-accent"><Icon name="settings" className="h-5 w-5" /></span>系统设置
    </h1>
    {error && <p role="alert" className="rounded-xl bg-rose-500/10 p-3 text-xs text-rose-200">{error}</p>}
    <div className="grid gap-3 lg:grid-cols-2">
      <article className={card}>
        <h2 className="text-sm font-semibold text-slate-100">我的账号</h2>
        <div className="my-4 flex items-center gap-3">
          <span className="grid h-12 w-12 shrink-0 place-items-center rounded-full bg-accent/15 text-lg text-accent">{(user.name || user.username || '?').slice(0, 1).toUpperCase()}</span>
          <div className="min-w-0"><div className="truncate text-sm text-slate-100">{user.name || user.username}</div><div className="truncate text-xs text-slate-400">{user.username}</div></div>
        </div>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3 text-xs">
          <dt className="text-slate-500">角色</dt><dd className="text-slate-200">{user.role === 'admin' ? '管理员' : '家庭成员'}</dd>
          <dt className="text-slate-500">邮箱</dt><dd className="break-all text-slate-200">{user.email || '未提供'}</dd>
          <dt className="text-slate-500">用户组</dt><dd className="break-words text-slate-200">{user.groups?.join('、') || '无'}</dd>
        </dl>
        <p className="mt-4 text-xs leading-5 text-slate-500">账号资料和用户组由登录服务管理。</p>
        <button type="button" className={action + ' mt-4'} disabled={busy} onClick={() => void logout()}>{busy ? '退出中…' : '退出登录'}</button>
      </article>
      <article className={card}>
        <h2 className="text-sm font-semibold text-slate-100">个性化布局</h2>
        <p className="mt-3 text-xs leading-6 text-slate-400">导出或恢复当前账号的卡片布局，不会删除已关联的服务或账号凭据。</p>
        <div className="mt-3"><LayoutStatus sync={sync} retrySync={retrySync} loadServerLayout={loadServerLayout} /></div>
        <div className="mt-4 flex flex-wrap gap-2"><button type="button" className={action} onClick={onExport}>导出布局</button>
          <button type="button" className={action} disabled={isDefault} onClick={onReset}>恢复默认布局</button></div>
      </article>
      <article className={card}>
        <h2 className="text-sm font-semibold text-slate-100">服务与权限</h2>
        <p className="mt-3 text-xs leading-6 text-slate-400">{user.role === 'admin' ? '在服务中心管理服务关联、可见范围、账号隔离和认证路由预览。' : '在服务中心查看获授权的服务、收藏并设置个人服务凭据。'}</p>
        <button type="button" className={action + ' mt-4'} onClick={onServices}>打开服务中心</button>
      </article>
      <article className={card}>
        <h2 className="text-sm font-semibold text-slate-100">连接与认证</h2>
        <dl className="mt-4 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3 text-xs">
          <dt className="text-slate-500">登录状态</dt><dd className="text-slate-200">已登录</dd>
          <dt className="text-slate-500">数据通道</dt><dd className="text-slate-200">{{ ws: 'WebSocket', poll: '轮询', mock: '演示数据' }[mode] || mode}</dd>
          <dt className="text-slate-500">连接状态</dt><dd className="text-slate-200">
            {{ idle: '待连接', connecting: '连接中', live: '已连接', retrying: '重试中', paused: '后台暂停', offline: '网络离线' }[phase]}
          </dd>
          <dt className="text-slate-500">最近更新</dt><dd className="text-slate-200">
            {lastUpdated === null ? '尚未收到数据' : new Date(lastUpdated).toLocaleTimeString()}
          </dd>
        </dl>
        {user.role === 'admin' && <p className="mt-4 text-xs leading-5 text-slate-500">认证与代理配置须在部署端修改；此页面不会自动改写配置。</p>}
      </article>
    </div>
    <AdminAudit user={user} />
  </section>;
}
