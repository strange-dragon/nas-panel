import React, { useEffect, useState } from 'react';
import type { PanelUser } from './auth';
import { AdminAudit } from './admin-audit';
import { Icon } from './primitives';
import { useLiveStatus } from './store';
import type { useLayout } from './layout';
import { LocalBindingRevocation } from './local-binding-revocation';
import { LayoutImport } from './layout-import';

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

type Props = LayoutStatusProps & Pick<ReturnType<typeof useLayout>, 'previewImport' | 'applyImport'> & {
  user: PanelUser; onServices: () => void; onLogout: () => Promise<void>;
  onExport: () => void; onReset: () => void; isDefault: boolean;
};
const card = 'rounded-2xl border border-slate-800 bg-slate-900/55 p-5';
const action = 'focus-ring rounded-xl border border-slate-700 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40';

type RuntimeValues = {
  METRICS_HISTORY_ENABLE: boolean;
  DOWNLOAD_ACTIVITY_BACKGROUND: boolean;
  WEATHER_ENABLE: boolean;
  WEATHER_LAT: number;
  WEATHER_LON: number;
  WEATHER_CITY: string;
  UPDATES_ENABLE: boolean;
  ESDE_ROOT: string;
  DOCKER_SNAPSHOT_ENABLE: boolean;
  DOCKER_SNAPSHOT_FILE: string;
};

const DEFAULT_RUNTIME_VALUES: RuntimeValues = {
  METRICS_HISTORY_ENABLE: true, DOWNLOAD_ACTIVITY_BACKGROUND: false, WEATHER_ENABLE: true, WEATHER_LAT: 22.54, WEATHER_LON: 114.06,
  WEATHER_CITY: 'Shenzhen, CN', UPDATES_ENABLE: true,
  ESDE_ROOT: '', DOCKER_SNAPSHOT_ENABLE: false, DOCKER_SNAPSHOT_FILE: '',
};

function runtimeValues(raw: unknown): RuntimeValues {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error('设置响应不完整，请重新读取。');
  const values = raw as Record<string, unknown>;
  for (const [key, sample] of Object.entries(DEFAULT_RUNTIME_VALUES)) {
    if (typeof values[key] !== typeof sample || (typeof sample === 'number' && !Number.isFinite(values[key]))) {
      throw new Error('设置响应不完整，请重新读取。');
    }
  }
  return Object.fromEntries(Object.keys(DEFAULT_RUNTIME_VALUES).map(key => [key, values[key]])) as RuntimeValues;
}

type Baseline = { settings: RuntimeValues; defaults: RuntimeValues; revision: number };
function readBaseline(payload: Record<string, unknown>): Baseline {
  const revision = payload.revision;
  if (typeof revision !== 'number' || !Number.isSafeInteger(revision) || revision < 0) {
    throw new Error('未读取到设置版本，请刷新后再试。');
  }
  return { revision, settings: runtimeValues(payload.settings), defaults: runtimeValues(payload.defaults) };
}

type RuntimeReadOnly = { storage_mounts: string[]; network_interfaces: string[] };

function runtimeReadOnly(raw: unknown): RuntimeReadOnly {
  const value = raw && typeof raw === 'object' ? raw as Partial<RuntimeReadOnly> : {};
  return {
    storage_mounts: Array.isArray(value.storage_mounts) ? value.storage_mounts.filter((item): item is string => typeof item === 'string') : [],
    network_interfaces: Array.isArray(value.network_interfaces) ? value.network_interfaces.filter((item): item is string => typeof item === 'string') : [],
  };
}

export function RuntimeSettingsCard({ userId }: {userId: string}) {
  const [values, setValues] = useState<RuntimeValues>(DEFAULT_RUNTIME_VALUES);
  const [baseline, setBaseline] = useState<Baseline | null>(null);
  const [loading, setLoading] = useState(true), [refresh, setRefresh] = useState(0);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [readOnly, setReadOnly] = useState<RuntimeReadOnly>({ storage_mounts: [], network_interfaces: [] });
  const adopt = (payload: Record<string, unknown>) => {
    const loaded = readBaseline(payload);
    setBaseline(loaded); setValues(loaded.settings); setReadOnly(runtimeReadOnly(payload.read_only));
  };

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setBaseline(null); setError(''); setMessage('');
    void fetch('/api/runtime-settings', {
      credentials: 'same-origin', headers: { 'X-NAS-User-ID': userId }, signal: controller.signal,
    }).then(async response => {
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.message || '读取运行时设置失败');
      if (!controller.signal.aborted) adopt(payload);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '读取运行时设置失败');
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [userId, refresh]);

  const changes = baseline ? Object.fromEntries(
    (Object.keys(DEFAULT_RUNTIME_VALUES) as (keyof RuntimeValues)[])
      .filter(key => values[key] !== baseline.settings[key]).map(key => [key, values[key]])
  ) : {};
  const dirty = Object.keys(changes).length > 0;
  const blocked = !baseline || loading || saving;
  const persist = async (reset: boolean) => {
    if (blocked || !baseline || (!reset && !dirty)) return;
    if (reset && !window.confirm('恢复所有运行时设置的部署默认值？当前已保存的覆盖将被清除。')) return;
    const destructive = baseline.settings.DOWNLOAD_ACTIVITY_BACKGROUND &&
      !(reset ? baseline.defaults.DOWNLOAD_ACTIVITY_BACKGROUND : values.DOWNLOAD_ACTIVITY_BACKGROUND);
    if (destructive && !window.confirm('关闭后台下载将撤销所有共享下载监控授权，并永久删除对应的活动历史。确认清除？')) return;
    setSaving(true); setMessage(''); setError('');
    try {
      const response = await fetch(reset ? '/api/runtime-settings/reset' : '/api/runtime-settings', {
        method: reset ? 'POST' : 'PUT', credentials: 'same-origin',
        headers: { 'content-type': 'application/json', 'X-NAS-User-ID': userId },
        body: JSON.stringify({ expected_revision: baseline.revision,
          ...(reset ? {} : { settings: changes }), ...(destructive ? { confirm_download_revoke: true } : {}) }),
      });
      const payload = await response.json();
      if (response.status === 400) {
        setError(payload.message || '请输入有效的设置。'); return;
      }
      if (!response.ok) {
        throw new Error(payload.message || '保存失败，请重新读取设置。');
      }
      adopt(payload);
      setMessage(reset ? '已恢复部署默认值。' : '已保存修改的设置。');
    } catch (reason) {
      // A transport failure can mean the write committed but the reply was
      // lost. Never replay a destructive request, or fall back to defaults.
      setBaseline(null); setError(reason instanceof Error ? reason.message : '保存失败，请重新读取设置。');
    } finally { setSaving(false); }
  };

  return <article className={card + ' lg:col-span-2'}>
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><h2 className="text-sm font-semibold text-slate-100">运行时设置</h2>
        <p className="mt-2 text-xs leading-5 text-slate-400">只保存天气、ES-DE 和 Docker 清单等非敏感选项，保存后无需重启。OIDC 地址、会话密钥和凭据加密密钥仍由部署环境管理。</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={action} disabled={blocked || !dirty} onClick={() => void persist(false)}>{saving ? '保存中…' : '保存设置'}</button>
        <button type="button" className={action} disabled={blocked} onClick={() => void persist(true)}>恢复部署默认值</button>
      </div>
    </div>
    {!loading && !baseline && <button type="button" className={action} disabled={saving} onClick={() => setRefresh(x => x + 1)}>重新读取设置</button>}
    {error && <p role="alert" className="mt-3 rounded-lg bg-rose-500/10 p-2 text-xs text-rose-200">{error}</p>}
    {message && <p role="status" className="mt-3 rounded-lg bg-emerald-500/10 p-2 text-xs text-emerald-200">{message}</p>}
    <div className="mt-4 grid gap-4 md:grid-cols-2">
      <label className="flex items-center gap-2 text-xs text-slate-200"><input type="checkbox" checked={values.METRICS_HISTORY_ENABLE} disabled={blocked} onChange={event => setValues(current => ({ ...current, METRICS_HISTORY_ENABLE: event.target.checked }))} />后台资源历史（每分钟 CPU / 网络；不轮询磁盘）</label>
      <label className="flex items-center gap-2 text-xs text-slate-200"><input type="checkbox" checked={values.DOWNLOAD_ACTIVITY_BACKGROUND} disabled={blocked} onChange={event => setValues(current => ({ ...current, DOWNLOAD_ACTIVITY_BACKGROUND: event.target.checked }))} />后台下载活动（个人凭据仅用于有效会话；逐项授权的共享实例可在无人登录时采样。关闭将撤销无人登录授权并删除对应的共享下载活动历史。每轮最多 8 项、并发 2；短时任务可能漏记）</label>
      <label className="flex items-center gap-2 text-xs text-slate-200"><input type="checkbox" checked={values.WEATHER_ENABLE} disabled={blocked} onChange={event => setValues(current => ({ ...current, WEATHER_ENABLE: event.target.checked }))} />启用天气采集</label>
      <label className="flex items-center gap-2 text-xs text-slate-200"><input type="checkbox" checked={values.UPDATES_ENABLE} disabled={blocked} onChange={event => setValues(current => ({ ...current, UPDATES_ENABLE: event.target.checked }))} />显示系统更新提示</label>
      <label className="text-xs text-slate-400">城市显示名<input className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2 text-sm text-slate-100" maxLength={120} value={values.WEATHER_CITY} disabled={blocked} onChange={event => setValues(current => ({ ...current, WEATHER_CITY: event.target.value }))} /></label>
      <label className="text-xs text-slate-400 md:col-span-2">ES-DE 根目录（留空关闭）
        <input className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2 text-sm text-slate-100" maxLength={512} placeholder="/opt/ES-DE" value={values.ESDE_ROOT} disabled={blocked} onChange={event => setValues(current => ({ ...current, ESDE_ROOT: event.target.value }))} />
      </label>
      <label className="flex items-center gap-2 text-xs text-slate-200"><input type="checkbox" checked={values.DOCKER_SNAPSHOT_ENABLE} disabled={blocked} onChange={event => setValues(current => ({ ...current, DOCKER_SNAPSHOT_ENABLE: event.target.checked }))} />启用 Docker 只读快照</label>
      <label className="text-xs text-slate-400">Docker 快照文件（留空关闭）
        <input className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2 text-sm text-slate-100" maxLength={512} placeholder="/var/lib/nas-panel/inventory.json" value={values.DOCKER_SNAPSHOT_FILE} disabled={blocked} onChange={event => setValues(current => ({ ...current, DOCKER_SNAPSHOT_FILE: event.target.value }))} />
      </label>
      <div className="grid grid-cols-2 gap-3">
        <label className="text-xs text-slate-400">纬度<input className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2 text-sm text-slate-100" type="number" min="-90" max="90" step="0.0001" value={values.WEATHER_LAT} disabled={blocked} onChange={event => setValues(current => ({ ...current, WEATHER_LAT: Number(event.target.value) }))} /></label>
        <label className="text-xs text-slate-400">经度<input className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2 text-sm text-slate-100" type="number" min="-180" max="180" step="0.0001" value={values.WEATHER_LON} disabled={blocked} onChange={event => setValues(current => ({ ...current, WEATHER_LON: Number(event.target.value) }))} /></label>
      </div>
    </div>
    <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/30 p-3 text-[11px]">
      <div className="font-medium text-slate-300">部署采集边界（只读）</div>
      <dl className="mt-2 grid gap-2 sm:grid-cols-[auto_minmax(0,1fr)]">
        <dt className="text-slate-500">存储挂载</dt>
        <dd className="break-all text-slate-400">{readOnly.storage_mounts.length ? readOnly.storage_mounts.join('、') : '自动检测'}</dd>
        <dt className="text-slate-500">网络接口</dt>
        <dd className="break-all text-slate-400">{readOnly.network_interfaces.length ? readOnly.network_interfaces.join('、') : '自动检测非回环接口'}</dd>
      </dl>
      <p className="mt-2 leading-5 text-slate-500">挂载和网络边界必须在 Compose 或系统环境中设置，面板不会自动扩大读取范围。</p>
    </div>
    <p className="mt-4 text-[11px] leading-5 text-slate-500">路径只允许绝对路径；面板只读扫描，不会写入游戏库或 Docker。</p>
  </article>;
}

export function SettingsPage({ user, onServices, onLogout, onExport, onReset, isDefault, sync, retrySync, loadServerLayout, previewImport, applyImport }: Props) {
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
        <LocalBindingRevocation userId={user.id}/>
        <button type="button" className={action + ' mt-4'} disabled={busy} onClick={() => void logout()}>{busy ? '退出中…' : '退出登录'}</button>
      </article>
      <article className={card}>
        <h2 className="text-sm font-semibold text-slate-100">个性化布局</h2>
        <p className="mt-3 text-xs leading-6 text-slate-400">导入、导出或恢复当前账号的卡片布局，不会删除已关联的服务或账号凭据。</p>
        <div className="mt-3"><LayoutStatus sync={sync} retrySync={retrySync} loadServerLayout={loadServerLayout} /></div>
        <div className="mt-4 flex flex-wrap gap-2"><button type="button" className={action} onClick={onExport}>导出布局</button>
          <button type="button" className={action} disabled={isDefault} onClick={onReset}>恢复默认布局</button></div>
        <LayoutImport key={user.id} preview={previewImport} apply={applyImport} enabled={['ready','local'].includes(sync.phase)} />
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
    {user.role === 'admin' && <RuntimeSettingsCard key={user.id} userId={user.id} />}
    <AdminAudit user={user} />
  </section>;
}
