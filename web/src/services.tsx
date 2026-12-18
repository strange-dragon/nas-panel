import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Icon } from './primitives';
import { categoryLabels, filterServices } from './service-view';
import type { PanelUser } from './auth';

type Integration = {
  id: string; name: string; category: string; description: string;
  implementation: 'ready' | 'manifest-only' | string;
  credential_modes: ('per-user' | 'shared')[];
  default_credential_mode: 'per-user' | 'shared';
  default_widgets: string[];
  auth: { modes: string[]; sso_guaranteed: boolean };
  credential_fields: { key: string; label: string; secret: boolean }[];
};
type ServiceRecord = {
  id: string; revision: number; favorite?: boolean; name: string; icon: string; adapter_id: string; url: string; base_url: string;
  public_url: string | null; visibility: 'admin' | 'members' | 'groups';
  allowed_groups: string[]; credential_mode: 'per-user' | 'shared'; credentials_configured: boolean;
  health: { state: 'healthy' | 'unhealthy' | 'unknown' | 'auth_required' | 'redirect'; status_code: number | null; checked_at: number | null; error: string | null };
  settings?: Record<string, any>;
};
type ServiceForm = {
  name: string; base_url: string; public_url: string; adapter_id: string;
  visibility: 'admin' | 'members' | 'groups'; allowed_groups: string; authelia_groups: string;
  library_subdir: string; credential_mode: 'per-user' | 'shared'; settings: Record<string, any>;
};
const emptyForm: ServiceForm = {
  name: '', base_url: '', public_url: '', adapter_id: 'generic-http',
  visibility: 'admin', allowed_groups: '', authelia_groups: '', library_subdir: '.', credential_mode: 'per-user', settings: {},
};

async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  headers.set('Accept', 'application/json');
  if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  const response = await fetch(path, { ...options, headers, credentials: 'same-origin', cache: 'no-store' });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) window.dispatchEvent(new Event('nas:auth-expired'));
  if (!response.ok) throw new Error(String(data.message || data.error || ('HTTP ' + response.status)));
  return data as T;
}

const visibilityLabel = (value: string) => ({
  admin: '仅管理员', members: '所有家庭成员', groups: '指定用户组',
}[value] || value);
const healthLabel = (value: string) => ({
  healthy: '连接正常', unhealthy: '连接失败', unknown: '尚未检测', auth_required: '需要认证', redirect: '返回重定向',
}[value] || '未知');
const healthTone = (value: string) => ({
  healthy: 'border-emerald-500/20 bg-emerald-500/10 text-emerald-300',
  unhealthy: 'border-rose-500/20 bg-rose-500/10 text-rose-300',
  unknown: 'border-slate-700 bg-slate-800/70 text-slate-400',
}[value] || 'border-slate-700 bg-slate-800/70 text-slate-400');


type ManifestWidgetRendererProps = { widgets: string[]; data: any; };
const ManifestWidgetRenderer = ({ widgets, data }: ManifestWidgetRendererProps) => {
  const has = (name: string) => widgets.includes(name);
  const metricValues = { ...(data.server || {}), ...(data.counts || {}) };
  const metrics = Object.entries(metricValues).filter(([, value]) => ['string', 'number'].includes(typeof value));
  const rows = data.games || data.media || data.recent_albums || data.recent || data.now || [];
  const renderCollection = (items: any[], title: string, showImages: boolean) => items.length ? (
    <section className="space-y-2">
      <h3 className="text-[11px] font-medium text-slate-400">{title}</h3>
      <div className={showImages ? "grid grid-cols-2 gap-2 sm:grid-cols-3" : "space-y-2"}>
        {items.slice(0, 24).map((item: any, index: number) => (
          <article key={item.id || item.title || item.name || index}
            className={showImages ? "overflow-hidden rounded-xl border border-slate-800 bg-slate-950/50" : "flex items-center justify-between gap-3 rounded-lg border border-slate-800 px-3 py-2"}>
            {showImages && item.image_url && <img src={item.image_url} alt="" loading="lazy" className="aspect-[4/3] w-full object-cover bg-slate-900" />}
            <div className={showImages ? "p-2" : "min-w-0"}>
              <div className="truncate text-[12px] text-slate-200">{item.title || item.name || '—'}</div>
              <div className="mt-1 truncate text-[10px] text-slate-500">
                {[item.system, item.artist, item.playcount !== undefined ? item.playcount + ' 次游玩' : ''].filter(Boolean).join(' · ')}
              </div>
            </div>
            {!showImages && item.progress !== undefined && <span className="shrink-0 text-[11px] tabular-nums text-accent">{item.progress}%</span>}
          </article>
        ))}
      </div>
    </section>
  ) : null;
  return (
    <div className="space-y-4">
      {metrics.length > 0 && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {metrics.map(([key, value]) => (
            <div key={key} className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
              <div className="text-[10px] text-slate-500">{({
                download_speed: '下载速度 (B/s)', upload_speed: '上传速度 (B/s)',
                free_space: '剩余空间 (B)', visible_torrents: '可见任务',
                downloading: '下载中', seeding: '做种中', completed: '已完成',
                recent_albums: '最近专辑', now_playing: '正在播放',
                games: '游戏数量', played: '累计游玩次数', media_items: '片库媒体数量',
              } as Record<string, string>)[key] || key}</div>
              <div className="mt-1 break-all text-xl font-semibold tabular-nums text-slate-100">{String(value)}</div>
            </div>
          ))}
        </div>
      )}
      {has('game-library') && Array.isArray(data.games) && renderCollection(data.games, '游戏库', true)}
      {has('media-grid') && Array.isArray(data.media) && renderCollection(data.media, '媒体库', true)}
      {has('album-grid') && Array.isArray(data.recent_albums) && renderCollection(data.recent_albums, '最近专辑', false)}
      {has('continue-watching') && Array.isArray(data.continue_watching) && renderCollection(data.continue_watching, '继续观看', true)}
      {has('transfer-list') && Array.isArray(data.recent) && renderCollection(data.recent, '传输任务', false)}
      {has('container-list') && Array.isArray(data.containers) && renderCollection(data.containers, '容器', false)}
      {!['game-library', 'media-grid', 'album-grid', 'continue-watching', 'transfer-list', 'container-list'].some(has)
        && rows.length > 0 && renderCollection(rows, '最近内容', false)}
      {data.server?.name && <div className="text-[11px] text-slate-500">{data.server.name} {data.server.version || ''}</div>}
      {data.library && (
        <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
          <div className="text-[11px] text-slate-500">片库媒体数量</div>
          <div className="mt-1 text-2xl font-semibold text-slate-100">{data.library.media_items}</div>
          {data.account?.name && <div className="mt-1 text-[10px] text-slate-500">当前服务账号：{data.account.name}</div>}
        </div>
      )}
    </div>
  );
};

export const ServiceCenter = ({ user }: { user: PanelUser }) => {
  const isAdmin = user.role === 'admin';
  const [services, setServices] = useState<ServiceRecord[]>([]);
  const [integrations, setIntegrations] = useState<Integration[]>([]);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [favoritePending, setFavoritePending] = useState<string | null>(null);
  const [step, setStep] = useState(0);
  const [formError, setFormError] = useState('');
  const loadVersion = useRef(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editingRecord, setEditingRecord] = useState<ServiceRecord | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState<ServiceForm>(emptyForm);
  const [discovery, setDiscovery] = useState<any>(null);
  const [discovering, setDiscovering] = useState(false);
  const [dockerCandidates, setDockerCandidates] = useState<any[]>([]);
  const [discoveringDocker, setDiscoveringDocker] = useState(false);
  const [credentialService, setCredentialService] = useState<ServiceRecord | null>(null);
  const [credentialValues, setCredentialValues] = useState<Record<string, string>>({});
  const [detailsService, setDetailsService] = useState<ServiceRecord | null>(null);
  const [serviceData, setServiceData] = useState<any>(null);
  const [loadingDetails, setLoadingDetails] = useState(false);
  const [detailsError, setDetailsError] = useState('');
  const [provisionMode, setProvisionMode] = useState<'forward_auth' | 'oidc' | 'trusted_proxy' | 'local'>('forward_auth');
  const [provisionPreview, setProvisionPreview] = useState<any>(null);
  const [provisionLoading, setProvisionLoading] = useState(false);

  const load = useCallback(async () => {
    const version = ++loadVersion.current;
    setLoading(true);
    setError('');
    try {
      const [serviceResult, integrationResult] = await Promise.all([
        api<{ services: ServiceRecord[] }>('/api/services'),
        api<{ integrations: Integration[] }>('/api/integrations'),
      ]);
      if (version !== loadVersion.current) return;
      setServices(serviceResult.services || []);
      setIntegrations(integrationResult.integrations || []);
    } catch (e) {
      if (version === loadVersion.current) setError(e instanceof Error ? e.message : '读取服务列表失败');
    } finally {
      if (version === loadVersion.current) setLoading(false);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const integrationMap = useMemo(
    () => new Map(integrations.map((item) => [item.id, item])),
    [integrations],
  );
  const categories = [...new Set(services.map(service => integrationMap.get(service.adapter_id)?.category || 'general'))].sort();
  const filteredServices = filterServices(services, integrationMap, query, category, favoritesOnly);
  const toggleFavorite = async (service: ServiceRecord) => {
    setFavoritePending(service.id); setError('');
    try {
      await api('/api/services/' + encodeURIComponent(service.id) + '/favorite', {
        method: 'PUT', headers: { 'X-NAS-User-ID': user.id },
        body: JSON.stringify({ favorite: !service.favorite }),
      });
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : '收藏保存失败'); }
    finally { setFavoritePending(null); }
  };
  const updateForm = (key: keyof ServiceForm, value: string) => {
    setFormError('');
    setForm((current) => ({ ...current, [key]: value }));
    if (key === 'base_url') setDiscovery(null);
  };

  const openCreate = () => {
    setStep(0); setFormError(''); setDockerCandidates([]);
    setEditingRecord(null); setEditingId(null); setForm({ ...emptyForm }); setDiscovery(null); setFormOpen(true);
  };
  const openEdit = (service: ServiceRecord) => {
    setStep(0); setFormError(''); setDockerCandidates([]);
    setEditingRecord(service); setEditingId(service.id);
    setForm({
      name: service.name, base_url: service.base_url, public_url: service.public_url || '',
      adapter_id: service.adapter_id, visibility: service.visibility,
      allowed_groups: (service.allowed_groups || []).join(', '),
      authelia_groups: (service.settings?.authelia_groups || []).join(', '),
      library_subdir: service.settings?.library_subdir || '.',
      credential_mode: service.credential_mode || 'per-user', settings: service.settings || {},
    });
    setDiscovery(null); setFormOpen(true);
  };
  const discover = async () => {
    setDiscovering(true); setDiscovery(null); setError('');
    try {
      const result = await api<any>('/api/services/discover', {
        method: 'POST', body: JSON.stringify({ url: form.base_url, adapter_id: form.adapter_id }),
      });
      setDiscovery({ ...result, requestedUrl: form.base_url });
    } catch (e) {
      setError(e instanceof Error ? e.message : '探测服务失败');
    } finally {
      setDiscovering(false);
    }
  };
  const discoverDocker = async () => {
    setDiscoveringDocker(true); setDockerCandidates([]); setError('');
    try {
      const result = await api<{ available: boolean; services: any[]; message?: string }>('/api/services/discover/docker');
      setDockerCandidates(result.services || []);
      if (!result.available) setError(result.message || 'Docker 自动发现不可用');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Docker 自动发现失败');
    } finally { setDiscoveringDocker(false); }
  };
  const validateConnection = () => {
    if (!form.name.trim() || !form.base_url.trim()) return '请填写服务名称和服务端地址。';
    if (form.adapter_id === 'docker') return form.base_url.trim() === 'docker://local' ? '' : 'Docker 集成必须使用 docker://local。';
    try {
      const url = new URL(form.base_url.trim());
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw new Error();
    } catch { return '请填写有效的 HTTP(S) 地址；Docker 可选择本地 Socket。'; }
    return '';
  };
  const validatePermissions = () => {
    if (form.visibility !== 'admin' && !form.public_url.trim()) return '向成员开放时必须设置浏览器访问地址。';
    if (form.public_url.trim()) {
      try {
        const url = new URL(form.public_url.trim());
        if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw new Error();
      } catch { return '浏览器访问地址必须为 HTTP(S) URL。'; }
    }
    if (form.visibility === 'groups' && !form.allowed_groups.split(',').some(group => group.trim())) return '请填写至少一个允许的用户组。';
    return '';
  };
  const nextStep = () => {
    const problem = step === 0 ? validateConnection() : validatePermissions();
    setFormError(problem);
    if (!problem) { setError(''); setStep(current => Math.min(2, current + 1)); }
  };
  const save = async () => {
    const problem = validateConnection() || validatePermissions();
    if (problem) { setFormError(problem); return; }

    const reset = !!editingRecord && (form.base_url.trim() !== editingRecord.base_url
      || form.adapter_id !== editingRecord.adapter_id || form.credential_mode !== editingRecord.credential_mode);
    if (reset && !window.confirm('修改上游地址、适配器或账号模式将清除该服务所有用户的旧账号凭据，需要重新填写。确定继续？')) return;
    setSaving(true); setError('');
    try {
      const payload = {
        name: form.name.trim(), base_url: form.base_url.trim(),
        public_url: form.public_url.trim() || null, adapter_id: form.adapter_id,
        visibility: form.visibility,
        allowed_groups: form.visibility === 'groups'
          ? form.allowed_groups.split(',').map((item) => item.trim()).filter(Boolean) : [],
        settings: { ...form.settings,
          ...(form.visibility === 'members' ? { authelia_groups: form.authelia_groups.split(',').map((item) => item.trim()).filter(Boolean) } : {}),
          ...(form.adapter_id === 'es-de' ? { library_subdir: form.library_subdir.trim() || '.' } : {}),
        },
        icon: 'box', credential_mode: form.credential_mode,
        ...(editingRecord ? { revision: editingRecord.revision, confirm_credentials_reset: reset } : {}),
      };
      await api(editingId ? '/api/services/' + encodeURIComponent(editingId) : '/api/services', {
        method: editingId ? 'PATCH' : 'POST', body: JSON.stringify(payload),
      });
      setFormOpen(false); setEditingId(null); await load();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : '保存服务失败');
    } finally {
      setSaving(false);
    }
  };
  const test = async (service: ServiceRecord) => {
    setTesting(service.id); setError('');
    try {
      await api('/api/services/' + encodeURIComponent(service.id) + '/test', { method: 'POST' });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '检测服务失败');
    } finally {
      setTesting(null);
    }
  };
  const openDetails = async (service: ServiceRecord, refresh = false) => {
    setDetailsService(service);
    const modes = integrationMap.get(service.adapter_id)?.auth?.modes || [];
    setProvisionMode((modes.includes('forward_auth') ? 'forward_auth' : (modes.find(m => m !== 'none') || 'local')) as typeof provisionMode);
    setServiceData(null);
    setProvisionPreview(null);
    setDetailsError('');
    setLoadingDetails(true);
    try {
      const result = await api<{ data: any }>(
        '/api/services/' + encodeURIComponent(service.id) + '/data' + (refresh ? '?refresh=1' : ''),
      );
      setServiceData(result.data);
    } catch (e) {
      setDetailsError(e instanceof Error ? e.message : '读取服务数据失败');
    } finally {
      setLoadingDetails(false);
    }
  };
  const previewProvisioning = async (service: ServiceRecord) => {
    setProvisionLoading(true); setProvisionPreview(null); setError('');
    try {
      const result = await api<{ preview: any }>('/api/services/' + encodeURIComponent(service.id) + '/provision/preview', {
        method: 'POST', body: JSON.stringify({ auth_mode: provisionMode }),
      });
      setProvisionPreview(result.preview);
    } catch (e) {
      setError(e instanceof Error ? e.message : '生成代理配置失败');
    } finally { setProvisionLoading(false); }
  };
  const openCredentials = (service: ServiceRecord) => {
    setCredentialService(service);
    setCredentialValues({});
  };
  const saveCredentials = async () => {
    if (!credentialService) return;
    setError('');
    const credentials = Object.fromEntries(Object.entries(credentialValues).filter(([, value]) => value.length > 0));
    if (!Object.keys(credentials).length && !window.confirm('确定清除该服务已保存的账号凭据？')) return;
    setSaving(true);
    try {
      await api('/api/services/' + encodeURIComponent(credentialService.id) + '/credentials', {
        method: 'PUT', body: JSON.stringify({ credentials, revision: credentialService.revision }),
      });
      setCredentialService(null); setCredentialValues({});
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存账号凭据失败');
    } finally { setSaving(false); }
  };
  const remove = async (service: ServiceRecord) => {
    if (!window.confirm('确定删除服务「' + service.name + '」？此操作不会删除服务本身。')) return;
    setDeleting(service.id); setError('');
    try {
      await api('/api/services/' + encodeURIComponent(service.id), { method: 'DELETE' });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除服务失败');
    } finally {
      setDeleting(null);
    }
  };

  return (
    <section className="mx-auto w-full max-w-[1320px] space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="grid h-9 w-9 place-items-center rounded-xl bg-accent/10 text-accent">
              <Icon name="boxes" className="h-5 w-5" />
            </span>
            <h1 className="text-xl font-semibold text-slate-100">服务中心</h1>
          </div>
          <p className="mt-2 max-w-2xl text-[12px] leading-6 text-slate-500">
            集中管理 NAS 上的 Web 服务入口。服务可见范围由服务器端校验，不依赖浏览器隐藏。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => void load()} disabled={loading}
            className="focus-ring flex h-9 items-center gap-2 rounded-xl border border-slate-700 px-3 text-[12px] text-slate-300 hover:bg-slate-800 disabled:opacity-50">
            <Icon name="refresh-cw" className="h-3.5 w-3.5" />刷新
          </button>
          {isAdmin && (
            <button type="button" onClick={openCreate}
              className="focus-ring flex h-9 items-center gap-2 rounded-xl bg-accent px-3.5 text-[12px] font-semibold text-slate-950 hover:bg-accent/85">
              <Icon name="plus" className="h-3.5 w-3.5" />添加服务
            </button>
          )}
        </div>
      </header>

      {error && <div role="alert" className="rounded-xl border border-rose-500/25 bg-rose-500/10 px-4 py-3 text-[12px] text-rose-200">{error}</div>}

      <div className="flex flex-wrap items-center gap-2">
        <label className="flex min-w-[180px] flex-1 items-center gap-2 rounded-xl border border-slate-700 bg-slate-950/40 px-3">
          <Icon name="search" className="h-4 w-4 text-slate-500" />
          <input aria-label="搜索服务" value={query} onChange={e => setQuery(e.target.value)}
            placeholder="搜索名称或类型" className="h-10 min-w-0 flex-1 bg-transparent text-sm text-slate-100 outline-none" />
        </label>
        <select aria-label="服务分类" value={category} onChange={e => setCategory(e.target.value)}
          className="h-10 rounded-xl border border-slate-700 bg-slate-900 px-3 text-xs text-slate-200">
          <option value="">全部分类</option>
          {categories.map(group => <option key={group} value={group}>{categoryLabels[group] || group}</option>)}
          {category && !categories.includes(category) && <option value={category}>{categoryLabels[category] || category}</option>}
        </select>
        <button type="button" aria-pressed={favoritesOnly} onClick={() => setFavoritesOnly(value => !value)}
          className={'focus-ring flex h-10 items-center gap-2 rounded-xl border px-3 text-xs ' + (favoritesOnly ? 'border-accent/50 bg-accent/10 text-accent' : 'border-slate-700 text-slate-300')}>
          <Icon name="star" className="h-4 w-4" />收藏 ({services.filter(item => item.favorite).length})
        </button>
        <span className="text-xs text-slate-500" aria-live="polite">{filteredServices.length} / {services.length} 项</span>
      </div>
      {loading ? (
        <div className="rounded-2xl border border-slate-800 bg-slate-900/50 px-5 py-12 text-center text-[12px] text-slate-500">正在读取服务…</div>
      ) : filteredServices.length ? (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {filteredServices.map((service) => {
            const integration = integrationMap.get(service.adapter_id);
            const health = service.health?.state || 'unknown';
            return (
              <article key={service.id} className="rounded-2xl border border-slate-800 bg-slate-900/55 p-4 transition-colors hover:border-slate-700">
                <div className="flex items-start gap-3">
                  <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-slate-800 text-slate-200">
                    <Icon name={service.icon || 'box'} className="h-5 w-5" />
                  </span>
                  <div className="min-w-0 flex-1">
                    {service.url ? (
                      <a href={service.url} target="_blank" rel="noopener noreferrer"
                        className="block truncate text-[14px] font-semibold text-slate-100 hover:text-accent">{service.name}</a>
                    ) : (
                      <div className="block truncate text-[14px] font-semibold text-slate-100">{service.name}</div>
                    )}
                    <div className="mt-1 truncate font-mono text-[10px] text-slate-500">{service.url || 'NAS Docker Socket'}</div>
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <span className={'rounded-full border px-2 py-0.5 text-[10px] ' + (service.credentials_configured ? 'border-sky-500/20 bg-sky-500/10 text-sky-300' : 'border-slate-700 text-slate-600')}>{integration?.credential_fields?.length ? (service.credentials_configured ? '账号已配置' : '未配置账号') : '无采集账号'}</span>
                      <span className={'rounded-full border px-2 py-0.5 text-[10px] ' + healthTone(health)}>{healthLabel(health)}</span>
                      <span className="rounded-full border border-slate-700/80 px-2 py-0.5 text-[10px] text-slate-500">{integration?.name || service.adapter_id}</span>
                    </div>
                    {integration && <p className="mt-2 text-[10px] leading-5 text-slate-500">
                      {integration.implementation === 'manifest-only' ? '集成模板' : '已提供集成'} · {integration.default_widgets.length ? '数据组件 ' + integration.default_widgets.length + ' 种' : '链接及状态'}
                      {integration.auth.modes.length ? ' · 支持 ' + integration.auth.modes.map(mode => ({ oidc: 'OIDC', forward_auth: 'ForwardAuth', trusted_proxy: '可信代理', local: '应用登录' }[mode] || mode)).join(' / ') : ''}
                    </p>}
                  </div>
                  <button type="button" disabled={favoritePending !== null} aria-pressed={!!service.favorite}
                    title={service.favorite ? '取消收藏' : '收藏服务'} aria-label={(service.favorite ? '取消收藏 ' : '收藏 ') + service.name}
                    onClick={() => void toggleFavorite(service)}
                    className={'focus-ring grid h-8 w-8 shrink-0 place-items-center rounded-lg hover:bg-slate-800 disabled:opacity-50 ' + (service.favorite ? 'text-amber-300' : 'text-slate-500')}>
                    <Icon name="star" className="h-4 w-4" />
                  </button>
                </div>
                <div className="mt-4 flex items-center justify-between gap-2 border-t border-slate-800 pt-3">
                  <span className="truncate text-[10px] text-slate-600">
                    {isAdmin ? visibilityLabel(service.visibility) : '已授权服务'}
                    {service.health?.checked_at ? ' · ' + new Date(service.health.checked_at * 1000).toLocaleString() : ''}
                  </span>
                  <div className="flex shrink-0 items-center gap-1">
                    <button type="button" title="查看服务数据" aria-label={'查看 ' + service.name + ' 数据'}
                      onClick={() => void openDetails(service)}
                      className="focus-ring grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-slate-200">
                      <Icon name="chart-no-axes-column" className="h-4 w-4" />
                    </button>
                    {(service.credential_mode === 'per-user' || isAdmin) && !!integrationMap.get(service.adapter_id)?.credential_fields?.length && (
                      <button type="button" title="配置当前账号的服务凭据" aria-label={'配置账号 ' + service.name}
                        onClick={() => openCredentials(service)}
                        className="focus-ring grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-slate-200">
                        <Icon name="key-round" className="h-4 w-4" />
                      </button>
                    )}
                    {isAdmin && (
                      <>
                        <button type="button" title="检测连通性" aria-label={'检测 ' + service.name}
                          onClick={() => void test(service)} disabled={testing === service.id}
                          className="focus-ring grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-slate-200 disabled:opacity-40">
                          <Icon name="activity" className="h-4 w-4" />
                        </button>
                        <button type="button" title="编辑服务" aria-label={'编辑 ' + service.name}
                          onClick={() => openEdit(service)}
                          className="focus-ring grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-slate-200">
                          <Icon name="edit" className="h-4 w-4" />
                        </button>
                        <button type="button" title="删除服务" aria-label={'删除 ' + service.name}
                          onClick={() => void remove(service)} disabled={deleting === service.id}
                          className="focus-ring grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-rose-500/10 hover:text-rose-300 disabled:opacity-40">
                          <Icon name="trash" className="h-4 w-4" />
                        </button>
                      </>
                    )}
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <div className="rounded-2xl border border-dashed border-slate-700 bg-slate-900/30 px-5 py-16 text-center">
          <Icon name="boxes" className="mx-auto h-8 w-8 text-slate-600" />
          <h2 className="mt-3 text-[14px] font-medium text-slate-300">{services.length ? '没有匹配的服务' : '暂时没有可见服务'}</h2>
          <p className="mt-1 text-[12px] text-slate-500">{services.length ? '试试其他分类、搜索词或取消收藏筛选。' : isAdmin ? '添加第一个服务入口，或先探测 NAS 上的现有服务。' : '管理员尚未向当前账号授权任何服务。'}</p>
        </div>
      )}

      {detailsService && (
        <div className="fixed inset-0 z-[55] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4"
          onMouseDown={(event) => { if (event.target === event.currentTarget) setDetailsService(null); }}>
          <section role="dialog" aria-modal="true" aria-label="服务数据摘要"
            className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-t-2xl border border-slate-700 bg-slate-900 shadow-2xl sm:rounded-2xl">
            <header className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
              <Icon name="chart-no-axes-column" className="h-4 w-4 text-accent" />
              <h2 className="text-[14px] font-medium text-slate-100">{detailsService.name} · 数据摘要</h2>
              <button type="button" onClick={() => void openDetails(detailsService, true)} disabled={loadingDetails}
                title="刷新数据" className="focus-ring ml-auto grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-200 disabled:opacity-40">
                <Icon name="refresh-cw" className={'h-4 w-4 ' + (loadingDetails ? 'animate-spin' : '')} />
              </button>
              <button type="button" onClick={() => setDetailsService(null)} aria-label="关闭"
                className="focus-ring grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-200">
                <Icon name="x" className="h-4 w-4" />
              </button>
            </header>
            <div className="space-y-4 overflow-y-auto p-5">
              {loadingDetails && <p className="text-[12px] text-slate-500">正在读取服务数据…</p>}
              {detailsError && <p role="alert" className="rounded-lg bg-rose-500/10 p-3 text-[12px] text-rose-200">{detailsError}</p>}
              {serviceData && (
                <>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={'rounded-full border px-2.5 py-1 text-[11px] ' + healthTone(serviceData.state === 'healthy' ? 'healthy' : serviceData.state === 'unhealthy' || serviceData.state === 'unreachable' || serviceData.state === 'invalid_credentials' ? 'unhealthy' : 'unknown')}>
                      {serviceData.state === 'healthy' ? '服务正常' :
                        serviceData.state === 'credentials_required' ? '需要配置账号' :
                        serviceData.state === 'invalid_credentials' ? '账号验证失败' :
                        serviceData.state === 'manifest_only' ? '尚无运行时采集器' : '状态未知'}
                    </span>
                    <span className="text-[10px] text-slate-600">{integrationMap.get(detailsService.adapter_id)?.name || detailsService.adapter_id}</span>
                  </div>
                  <ManifestWidgetRenderer widgets={integrationMap.get(detailsService.adapter_id)?.default_widgets || []} data={serviceData} />
                  {isAdmin && !['docker', 'es-de'].includes(detailsService.adapter_id) && (
                    <section className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="mr-auto text-[11px] font-medium text-slate-300">认证与反向代理配置</span>
                        <select value={provisionMode} onChange={(event) => { setProvisionMode(event.target.value as typeof provisionMode); setProvisionPreview(null); }}
                          className="h-8 rounded-lg border border-slate-700 bg-slate-900 px-2 text-[10px] text-slate-300">
                          {(integrationMap.get(detailsService.adapter_id)?.auth?.modes || []).filter(mode => mode !== 'none').map(mode => (
                            <option key={mode} value={mode}>{({forward_auth: 'Forward Auth', oidc: '原生 OIDC', trusted_proxy: '可信代理身份头', local: '保留应用本地登录'} as Record<string, string>)[mode]}</option>
                          ))}
                        </select>
                        <button type="button" onClick={() => void previewProvisioning(detailsService)} disabled={provisionLoading}
                          className="focus-ring h-8 rounded-lg bg-accent px-3 text-[10px] font-semibold text-slate-950 disabled:opacity-40">
                          {provisionLoading ? '生成中…' : '生成预览'}
                        </button>
                      </div>
                      <p className="text-[10px] leading-5 text-slate-600">只生成 HAProxy / Authelia 配置片段，不会修改代理或 Authelia。需要管理员检查后手动合并；不会假设 Authelia 提供动态 Client 管理 API。</p>
                      {provisionPreview && (
                        <div className="space-y-3">
                          {provisionPreview.warnings?.map((warning: string, index: number) => <p key={index} className="text-[10px] leading-5 text-amber-300">{warning}</p>)}
                          <div><div className="mb-1 text-[10px] text-slate-400">HAProxy global（仅配置一次）</div><pre className="max-h-32 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{provisionPreview.haproxy_global}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">HAProxy frontend 公共头部（仅配置一次）</div><pre className="max-h-48 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{provisionPreview.haproxy_common}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">HAProxy frontend 服务路由</div><pre className="max-h-48 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{provisionPreview.haproxy_frontend}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">HAProxy backend 服务上游</div><pre className="max-h-40 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{provisionPreview.haproxy_backend}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">Authelia backend（仅配置一次）</div><pre className="max-h-32 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{provisionPreview.haproxy_authelia_backend}</pre></div>
                          {provisionPreview.authelia_access_control && <div><div className="mb-1 text-[10px] text-slate-400">Authelia access_control 片段</div><pre className="max-h-40 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{provisionPreview.authelia_access_control}</pre></div>}
                          {provisionPreview.authelia_oidc_client && <div><div className="mb-1 text-[10px] text-slate-400">Authelia OIDC Client 片段</div><pre className="max-h-56 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{provisionPreview.authelia_oidc_client}</pre></div>}
                          <p className="text-[10px] text-slate-500">状态：待人工合并 · 未应用</p>
                        </div>
                      )}
                    </section>
                  )}
                </>
              )}
            </div>
            <footer className="flex justify-end border-t border-slate-800 px-5 py-3">
              <button type="button" onClick={() => setDetailsService(null)}
                className="focus-ring h-9 rounded-lg border border-slate-700 px-3.5 text-[12px] text-slate-300 hover:bg-slate-800">关闭</button>
            </footer>
          </section>
        </div>
      )}
      {credentialService && (user.role === 'admin' || credentialService.credential_mode === 'per-user') && (
        <div className="fixed inset-0 z-[60] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4"
          onMouseDown={(event) => { if (event.target === event.currentTarget) { setCredentialService(null); setCredentialValues({}); } }}>
          <section role="dialog" aria-modal="true" aria-label="配置服务账号"
            className="flex max-h-[88vh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl border border-slate-700 bg-slate-900 shadow-2xl sm:rounded-2xl">
            <header className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
              <Icon name="key-round" className="h-4 w-4 text-accent" />
              <h2 className="text-[14px] font-medium text-slate-100">配置账号 · {credentialService.name}</h2>
              <button type="button" onClick={() => { setCredentialService(null); setCredentialValues({}); }} aria-label="关闭"
                className="focus-ring ml-auto grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-200">
                <Icon name="x" className="h-4 w-4" />
              </button>
            </header>
            <div className="space-y-3 overflow-y-auto p-5">
              <p className="text-[11px] leading-5 text-slate-500">
                {credentialService.credential_mode === 'shared'
                  ? '这是 NAS 共享账号，保存后所有获授权成员都会使用此凭据。只有管理员可修改。'
                  : '凭据只保存在当前面板账号下；上游账号本身是否隔离取决于应用权限。其他家庭成员无法读取或覆盖。'}
              </p>
              {(integrationMap.get(credentialService.adapter_id)?.credential_fields || []).map(field => (
                <label key={field.key} className="block">
                  <span className="mb-1.5 block text-[11px] text-slate-400">{field.label}</span>
                  <input type={field.secret ? 'password' : 'text'} value={credentialValues[field.key] || ''}
                    autoComplete={field.secret ? 'new-password' : 'off'} maxLength={8192}
                    onChange={e => setCredentialValues(current => ({ ...current, [field.key]: e.target.value }))}
                    className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/70 px-3 text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                </label>
              ))}
              <p className="text-[10px] text-slate-500">保存将替换该账号全部旧字段；留空全部字段并确认可清除凭据。</p>
              <p className="text-[10px] leading-5 text-slate-600">
                凭据通过 HTTPS 发送到 NAS 后端并加密存储；界面不会再次读取或回显已保存的明文。
              </p>
            </div>
            <footer className="flex justify-end gap-2 border-t border-slate-800 px-5 py-3">
              <button type="button" onClick={() => { setCredentialService(null); setCredentialValues({}); }}
                className="focus-ring h-9 rounded-lg border border-slate-700 px-3.5 text-[12px] text-slate-300 hover:bg-slate-800">取消</button>
              <button type="button" onClick={() => void saveCredentials()} disabled={saving}
                className="focus-ring h-9 rounded-lg bg-accent px-4 text-[12px] font-semibold text-slate-950 hover:bg-accent/85 disabled:opacity-40">
                {saving ? '保存中…' : '保存并加密'}
              </button>
            </footer>
          </section>
        </div>
      )}
      {isAdmin && formOpen && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4"
          onMouseDown={(event) => { if (event.target === event.currentTarget) setFormOpen(false); }}>
          <section role="dialog" aria-modal="true" aria-label={editingId ? '编辑服务' : '添加服务'}
            className="flex max-h-[92vh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl border border-slate-700 bg-slate-900 shadow-2xl sm:rounded-2xl">
            <header className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
              <Icon name="plus" className="h-4 w-4 text-accent" />
              <h2 className="text-[14px] font-medium text-slate-100">{editingId ? '编辑服务' : '添加服务'}</h2>
              <button type="button" onClick={() => setFormOpen(false)} aria-label="关闭"
                className="focus-ring ml-auto grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-200">
                <Icon name="x" className="h-4 w-4" />
              </button>
            </header>
            {!editingId && <ol className="grid grid-cols-3 gap-2 border-b border-slate-800 px-5 py-3 text-[11px]">
              {['关联与识别', '权限与账号', '确认注册'].map((label, index) => <li key={label} aria-current={step === index ? 'step' : undefined}
                className={step === index ? 'font-semibold text-accent' : step > index ? 'text-slate-300' : 'text-slate-500'}>{index + 1}. {label}</li>)}
            </ol>}
            <div className="flex-1 space-y-4 overflow-y-auto p-5">
              {formError && <p role="alert" className="rounded-lg bg-rose-500/10 p-3 text-xs text-rose-200">{formError}</p>}
              {error && <p role="alert" className="text-xs text-rose-200">{error}</p>}
              {(editingId || step === 0) && <>
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">服务名称</span>
                <input value={form.name} onChange={(e) => updateForm('name', e.target.value)} maxLength={100}
                  placeholder="例如 Jellyfin" className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-[13px] text-slate-100 outline-none focus:border-accent/60" />
              </label>
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">服务端地址（服务端探测使用）</span>
                <input value={form.base_url} onChange={(e) => updateForm('base_url', e.target.value)} type="url"
                  placeholder={form.adapter_id === 'docker' ? 'docker://local（使用 NAS Docker Socket）' : 'http://192.168.1.10:8096'} className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                <span className="mt-1 block text-[10px] leading-5 text-slate-600">允许内网服务地址；禁止 localhost、云元数据地址和危险 IP。探测不会跟随重定向。</span>
              </label>
              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-[11px] text-slate-400">Docker 自动发现</div>
                  <button type="button" onClick={() => void discoverDocker()} disabled={discoveringDocker}
                    className="focus-ring rounded-lg border border-slate-700 px-3 py-1.5 text-[10px] text-slate-300 hover:bg-slate-800 disabled:opacity-40">
                    {discoveringDocker ? '扫描中…' : '发现已标记容器'}
                  </button>
                </div>
                <p className="text-[10px] leading-5 text-slate-600">只列出带有 nas-panel.enable=true 和 nas-panel.port 标签的运行中容器；不会自动创建服务。</p>
                {dockerCandidates.map((candidate) => (
                  <button key={candidate.container_id} type="button"
                    onClick={() => {
                      const adapter = integrationMap.has(candidate.adapter_id) ? candidate.adapter_id : 'generic-http';
                      setForm((current) => ({
                        ...current, name: candidate.name, base_url: candidate.base_url,
                        adapter_id: adapter,
                        credential_mode: integrationMap.get(adapter)?.default_credential_mode || 'per-user',
                      }));
                      setDiscovery(null);
                    }}
                    className="flex w-full items-center justify-between gap-3 rounded-lg border border-slate-800 px-3 py-2 text-left hover:border-accent/40 hover:bg-slate-900">
                    <span className="min-w-0"><span className="block truncate text-[11px] text-slate-200">{candidate.name}</span><span className="block truncate font-mono text-[9px] text-slate-500">{candidate.base_url}</span></span>
                    <span className="shrink-0 text-[10px] text-accent">填入表单</span>
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" onClick={() => void discover()} disabled={discovering || !form.base_url.trim() || form.adapter_id === 'docker'}
                  className="focus-ring flex h-9 items-center gap-2 rounded-lg border border-accent/30 bg-accent/10 px-3 text-[11px] text-accent hover:bg-accent/15 disabled:opacity-40">
                  <Icon name="search" className="h-3.5 w-3.5" />
                  {discovering ? '探测中…' : '探测服务'}
                </button>
                {discovery && discovery.requestedUrl === form.base_url && (
                  <span className={'text-[11px] ' + (discovery.reachable ? 'text-emerald-300' : 'text-rose-300')}>
                    {discovery.reachable ? (discovery.requires_confirmation ? '已响应 · 未确认类型' : '识别：' + (integrationMap.get(discovery.adapter_id)?.name || discovery.adapter_id)) : '暂未探测到服务响应'}
                    {discovery.version ? ' · ' + discovery.version : ''}
                    {discovery.title ? ' · ' + discovery.title : ''}
                  </span>
                )}
              </div>
              {discovery?.requestedUrl === form.base_url && !discovery.requires_confirmation && discovery.matched && integrationMap.has(discovery.adapter_id) && discovery.adapter_id !== form.adapter_id && (
                <button type="button" onClick={() => setForm(current => ({ ...current, adapter_id: discovery.adapter_id, credential_mode: integrationMap.get(discovery.adapter_id)?.default_credential_mode || 'per-user' }))}
                  className="focus-ring rounded-lg border border-accent/30 px-3 py-2 text-left text-xs text-accent">采用识别结果：{integrationMap.get(discovery.adapter_id)?.name}</button>
              )}
              {discovery?.requestedUrl === form.base_url && discovery.requires_confirmation && <p className="text-[11px] text-amber-300">未取得明确产品签名，请手动选择 Adapter；当前选择不变。</p>}
              {form.adapter_id === 'es-de' && (
                <label className="block">
                  <span className="mb-1.5 block text-[11px] text-slate-400">ES-DE 库子目录（相对 ESDE_ROOT）</span>
                  <input value={form.library_subdir} onChange={(e) => updateForm('library_subdir', e.target.value)}
                    placeholder="." className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                  <span className="mt-1 block text-[10px] leading-5 text-slate-600">只能使用 ESDE_ROOT 内的相对目录，不能填写绝对路径或 ..。</span>
                </label>
              )}
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">集成类型</span>
                <select value={form.adapter_id} onChange={(e) => {
                  const adapterId = e.target.value;
                  const manifest = integrationMap.get(adapterId);
                  setForm((current) => ({
                    ...current,
                    adapter_id: adapterId,
                    base_url: adapterId === 'docker' ? 'docker://local' : (current.base_url.startsWith('docker://') ? '' : current.base_url),
                    credential_mode: manifest?.default_credential_mode || 'per-user',
                  }));
                  setDiscovery(null);
                }}
                  className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-[12px] text-slate-100 outline-none focus:border-accent/60">
                  {integrations.map((item) => (
                    <option key={item.id} value={item.id}>{item.name}{item.implementation === 'manifest-only' ? '（模板阶段）' : ''}</option>
                  ))}
                </select>
              </label>
              </>}
              {(editingId || step === 1) && <>
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">浏览器打开地址（可选）</span>
                <input value={form.public_url} onChange={(e) => updateForm('public_url', e.target.value)} type="url"
                  placeholder="留空则使用服务端地址" className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                <span className="mt-1 block text-[10px] leading-5 text-slate-600">向成员或用户组开放时必须提供浏览器可访问地址；留空则仅管理员可见。服务端不会向普通成员返回内部地址。</span>
              </label>
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">服务可见范围</span>
                <select value={form.visibility} onChange={(e) => updateForm('visibility', e.target.value as ServiceForm['visibility'])}
                  className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-[12px] text-slate-100 outline-none focus:border-accent/60">
                  <option value="admin">仅管理员（新服务默认）</option>
                  <option value="members">所有家庭成员</option>
                  <option value="groups">指定用户组</option>
                </select>
              </label>
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">账号隔离模式</span>
                <select value={form.credential_mode}
                  onChange={(e) => updateForm('credential_mode', e.target.value as ServiceForm['credential_mode'])}
                  className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-[12px] text-slate-100 outline-none focus:border-accent/60">
                  {(integrationMap.get(form.adapter_id)?.credential_modes || ['per-user', 'shared']).map((mode) => (
                    <option key={mode} value={mode}>{mode === 'per-user' ? '每用户独立账号（默认）' : 'NAS 共享账号'}</option>
                  ))}
                </select>
                <span className="mt-1 block text-[10px] leading-5 text-slate-600">
                  每用户独立模式下，每个获授权成员分别保存账号/Cookie；共享模式下，所有获授权成员共用管理员设置的服务账号。
                </span>
              </label>
              {form.visibility === 'groups' && (
                <label className="block">
                  <span className="mb-1.5 block text-[11px] text-slate-400">允许的 OIDC 用户组</span>
                  <input value={form.allowed_groups} onChange={(e) => updateForm('allowed_groups', e.target.value)}
                    placeholder="nas-admins, family" className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                </label>
              )}
              {form.visibility === 'members' && (
                <label className="block">
                  <span className="mb-1.5 block text-[11px] text-slate-400">Authelia 家庭成员组（代理访问控制）</span>
                  <input value={form.authelia_groups} onChange={(e) => updateForm('authelia_groups', e.target.value)}
                    placeholder="family" className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                  <span className="mt-1 block text-[10px] leading-5 text-slate-600">用于生成 HAProxy ForwardAuth 对应的 Authelia 组策略；请填写与 users_database.yml 一致的组名。</span>
                </label>
              )}
              </>}
              {!editingId && step === 2 && <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-950/50 p-4 text-xs text-slate-300">
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3">
                  <dt className="text-slate-500">服务名称</dt><dd className="break-all">{form.name}</dd>
                  <dt className="text-slate-500">集成类型</dt><dd>{integrationMap.get(form.adapter_id)?.name || form.adapter_id}</dd>
                  <dt className="text-slate-500">服务端地址</dt><dd className="break-all">{form.base_url}</dd>
                  <dt className="text-slate-500">打开地址</dt><dd className="break-all">{form.public_url || '默认地址'}</dd>
                  <dt className="text-slate-500">可见范围</dt><dd>{visibilityLabel(form.visibility)}{form.visibility === 'groups' ? ' · ' + form.allowed_groups : ''}</dd>
                  <dt className="text-slate-500">账号模式</dt><dd>{form.credential_mode === 'per-user' ? '每用户独立' : '共享'}</dd>
                  <dt className="text-slate-500">连接探测</dt><dd>{discovery?.requestedUrl === form.base_url ? (discovery.reachable ? '已响应（不代表凭据有效）' : '未响应') : '尚未探测'}</dd>
                </dl>
                <p className="leading-5 text-slate-400">保存仅注册服务，之后可在服务卡片中测试连接、设置凭据及预览认证与路由建议；不会自动修改 HAProxy 或 Authelia。</p>
              </div>}
            </div>
            <footer className="flex items-center justify-end gap-2 border-t border-slate-800 px-5 py-3">
              <button type="button" onClick={() => setFormOpen(false)}
                className="focus-ring h-9 rounded-lg border border-slate-700 px-3.5 text-[12px] text-slate-300 hover:bg-slate-800">取消</button>
              {!editingId && step > 0 && <button type="button" disabled={saving} onClick={() => { setStep(value => value - 1); setFormError(''); }}
                className="focus-ring h-9 rounded-lg border border-slate-700 px-3 text-xs text-slate-300">上一步</button>}
              {!editingId && step < 2 ? <button type="button" disabled={discovering || discoveringDocker} onClick={nextStep}
                className="focus-ring h-9 rounded-lg bg-accent px-4 text-xs font-semibold text-slate-950 disabled:opacity-40">下一步</button> :
                <button type="button" onClick={() => void save()} disabled={saving}
                  className="focus-ring h-9 rounded-lg bg-accent px-4 text-xs font-semibold text-slate-950 disabled:opacity-40">
                  {saving ? '保存中…' : '保存服务'}
                </button>}
            </footer>
          </section>
        </div>
      )}
    </section>
  );
};
