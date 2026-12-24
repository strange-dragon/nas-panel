import { SsoEnrollment } from './sso-enrollment';
import {SharedDownloadObservation} from './shared-download-observation';
import {BrowserBindingManagement} from './browser-bridge-panel';
import { configRevision } from './service-api';
import {AuthStrategyHint} from './auth-strategy-view';
import { ICON_PICKER } from './meta';
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { transferStatusLabel } from './transfer-data';
import { Icon } from './primitives';
import { AlbumCover } from './album-cover';
import { dockerBrowserReuse, serviceBrowserTarget } from './first-use';
import { categoryLabels, filterServices, hiddenCreatedService, serviceCardAuth, serviceCollectionHealth, serviceManualHealth } from './service-view';
import { serviceDiagnosticHint } from './service-diagnostics';
import { singleRouteModes, verificationLabel, type CredentialField, type SetupVerification } from './service-setup-state';
import { CredentialDraftFields, useCredentialDraft } from './service-credential-fields';
import type { PanelUser } from './auth';
import { DockerInventory } from './docker-inventory';
import { DockerAssociationPanel } from './docker-association';
import { ManagedRouteCleanup } from './managed-route-cleanup';
import { BatchProvisionPreview } from './batch-provision-preview';
import { discoverHttpService, discoverLocalDocker, listRegisteredServices, saveRegisteredService } from './service-api';
import type { DiscoveryResult, DockerCandidate, ServiceRecord, ServiceUpdate } from './service-api';
import { previewServiceConfig, saveServiceCredentials, verifyServiceCredentials } from './service-actions-api';
import type { ProvisionPreview } from './service-actions-api';
import { checkServiceHealth, getServiceSummary, safeWidgetDefinitions } from './service-runtime-api';
import type { ServiceSummary, SummaryRow, WidgetDefinition } from './service-runtime-api';

type IntegrationSettingField = {
  type: string; default?: unknown; pattern?: string; maxProperties?: number;
  additionalProperties?: unknown;
};
type Integration = {
  id: string; name: string; category: string; description: string;
  implementation: 'ready' | 'manifest-only' | string;
  credential_modes: ('per-user' | 'shared')[];
  default_credential_mode: 'per-user' | 'shared';
  default_widgets: string[];
  widget_schema_version?: number;
  widget_definitions?: WidgetDefinition[];
  capability_widgets?: Record<string, string[]>;
  settings_schema?: { type: string; properties?: Record<string, IntegrationSettingField> };
  auth: { modes: string[]; sso_guaranteed: boolean };
  credential_fields: CredentialField[];
  credential_combinations?: string[][];
};
type ServiceForm = {
  icon: string;
  name: string; base_url: string; public_url: string; adapter_id: string;
  dockerWebUiUrl?: string; // Local registration draft, not part of the persisted service.
  visibility: 'admin' | 'members' | 'groups'; allowed_groups: string; authelia_groups: string;
  library_subdir: string; credential_mode: 'per-user' | 'shared'; settings: Record<string, unknown>;
};
const emptyForm: ServiceForm = {
  name: '', icon: 'box', base_url: '', public_url: '', adapter_id: 'generic-http',
  visibility: 'admin', allowed_groups: '', authelia_groups: '', library_subdir: '.', credential_mode: 'per-user', settings: {},
};

// Keep a missing default missing on untouched legacy registrations. Changing a
// specific timezone back to system must still be an explicit persisted edit.
export function esdeDraftSettings(subdir: string, settings: Record<string, unknown>) {
  return {library_subdir: subdir.trim() || '.', ...(typeof settings.timezone === 'string'
    ? { timezone: settings.timezone.trim() || 'system' } : {})};
}
export function EsdeTimezoneInput({value,onChange}: {value: unknown; onChange:(value:string)=>void}) {
  return <label className="block">
    <span className="mb-1.5 block text-[11px] text-slate-400">ES-DE 游玩记录时区</span>
    <input value={typeof value === 'string' ? value : 'system'} maxLength={64} onChange={e => onChange(e.target.value)}
      placeholder="system 或 Asia/Shanghai" className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
    <span className="mt-1 block text-[10px] leading-5 text-slate-500">填写写入游戏记录的设备所用时区。system 使用服务端时区。</span>
  </label>;
}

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

function dialogFocusableElements(dialog: HTMLElement): HTMLElement[] {
  return Array.from(dialog.querySelectorAll<HTMLElement>(
    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )).filter(element => !element.hasAttribute('aria-hidden'));
}

export function wrappedFocusIndex(length: number, current: number, backwards: boolean): number | null {
  if (length <= 0) return null;
  if (backwards) return current <= 0 ? length - 1 : current - 1;
  return current >= length - 1 ? 0 : current + 1;
}

function useDialogFocus(open: boolean, dialog: React.RefObject<HTMLElement | null>, onEscape: () => void) {
  const escapeRef = useRef(onEscape);
  escapeRef.current = onEscape;
  useEffect(() => {
    if (!open) return;
    const node = dialog.current;
    if (!node) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusInitial = () => {
      if (node.contains(document.activeElement)) return;
      const first = dialogFocusableElements(node)[0] || node;
      first.focus({ preventScroll: true });
    };
    queueMicrotask(focusInitial);
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        escapeRef.current();
        return;
      }
      if (event.key !== 'Tab') return;
      const focusables = dialogFocusableElements(node);
      if (!focusables.length) {
        event.preventDefault();
        node.focus({ preventScroll: true });
        return;
      }
      const current = focusables.indexOf(document.activeElement as HTMLElement);
      const atBoundary = event.shiftKey ? current <= 0 : current === focusables.length - 1;
      if (current >= 0 && atBoundary) {
        event.preventDefault();
        const next = wrappedFocusIndex(focusables.length, current, event.shiftKey);
        if (next !== null) focusables[next].focus({ preventScroll: true });
      }
    };
    node.addEventListener('keydown', onKeyDown);
    return () => {
      node.removeEventListener('keydown', onKeyDown);
      if (opener?.isConnected) queueMicrotask(() => opener.focus({ preventScroll: true }));
    };
  }, [open, dialog]);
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


type ManifestWidgetRendererProps = { instanceId: string; widgets: string[]; definitions?: WidgetDefinition[]; data: ServiceSummary; };
export const ManifestWidgetRenderer = ({ instanceId, widgets, definitions, data }: ManifestWidgetRendererProps) => {
  // Prefer the server's versioned schema, but keep the legacy list as a compatibility fallback.
  // safeWidgetDefinitions rejects unknown renderer IDs, so the server cannot execute or select client code.
  const declared = safeWidgetDefinitions(definitions);
  const effectiveWidgets = declared.length ? declared.map(({ id }) => id) : widgets;
  const has = (name: string) => effectiveWidgets.includes(name);
  // REST mappings are normalized to scalar metrics by service-runtime-api; keep the same renderer allowlist.
  const metricValues = { ...(data.server || {}), ...(data.counts || {}), ...(data.data || {}) };
  const metrics = Object.entries(metricValues).filter(([, value]) => typeof value === 'string' || typeof value === 'boolean' || (typeof value === 'number' && Number.isFinite(value)));
  // 空数组也是 truthy；仅按 || 选择会吞掉后续可展示的 recent/now 数据。
  const rows = [data.games, data.media, data.recent_albums, data.recent, data.now]
    .find((items): items is SummaryRow[] => Array.isArray(items) && items.length > 0) || [];
  const renderCollection = (items: SummaryRow[], title: string, style: 'list' | 'grid' | 'album') => items.length ? (
    <section className="space-y-2">
      <h3 className="text-[11px] font-medium text-slate-400">{title}</h3>
      <div className={style !== 'list' ? "grid grid-cols-2 gap-2 sm:grid-cols-3" : "space-y-2"}>
        {items.slice(0, 24).map((item, index) => (
          <article key={style === 'album' ? index : (item.id || item.title || item.name || index)}
            className={style !== 'list' ? "overflow-hidden rounded-xl border border-slate-800 bg-slate-950/50" : "flex items-center justify-between gap-3 rounded-lg border border-slate-800 px-3 py-2"}>
            {style === 'album' && <span className="relative block aspect-square w-full overflow-hidden bg-slate-900">
              <AlbumCover key={item.img} image={item.img} title={(item.title || '专辑') + '封面'} instanceId={instanceId} />
            </span>}
            {style === 'grid' && (item.image_url || item.img) && <img src={item.image_url || item.img} alt="" loading="lazy" className="aspect-[4/3] w-full object-cover bg-slate-900" />}
            <div className={style !== 'list' ? "p-2" : "min-w-0"}>
              <div className="truncate text-[12px] text-slate-200">{item.title || item.name || '—'}</div>
              <div className="mt-1 truncate text-[10px] text-slate-500">
                {[item.system, item.artist, transferStatusLabel(item.status), item.playcount !== undefined ? item.playcount + ' 次游玩' : ''].filter(Boolean).join(' · ')}
              </div>
            </div>
            {style === 'list' && item.progress !== undefined && <span className="shrink-0 text-[11px] tabular-nums text-accent">{item.progress}%</span>}
          </article>
        ))}
      </div>
    </section>
  ) : null;
  const renderAlbums = () => {
    const albums = data.recent_albums;
    // Older summaries lack section state: rows may be shown, but an empty list is not confirmed empty.
    const legacyRows = data.albums_state === undefined && Boolean(albums?.length);
    if (!albums || (!legacyRows && data.albums_state !== 'ready' && data.albums_state !== 'partial')) {
      return <p className="text-xs text-slate-400">最近专辑暂不可用。</p>;
    }
    if (data.albums_state === 'ready' && !albums.length) {
      return <p className="text-xs text-slate-400">当前账号没有最近专辑。</p>;
    }
    return <>
      {renderCollection(albums, '最近专辑', 'album')}
      {data.albums_state === 'partial' && <p className="text-xs text-amber-200">部分专辑数据不可用。</p>}
    </>;
  };
  const renderQueue = () => {
    if (data.queue_state !== 'ready' || !Array.isArray(data.queue)) return null;
    if (!data.queue.length) return <p className="text-xs text-slate-400">当前播放队列为空。</p>;
    return (
      <section className="space-y-2">
        <h3 className="text-[11px] font-medium text-slate-400">播放队列</h3>
        <div className="space-y-2">
          {data.queue.slice(0, 24).map((item, index) => (
            <article key={String(item.id || item.title || index) + '-' + index}
              className={item.current ? "rounded-lg border border-accent/50 bg-accent/5 px-3 py-2" : "rounded-lg border border-slate-800 px-3 py-2"}>
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0 truncate text-[12px] text-slate-200">{item.title || '未命名曲目'}</div>
                {item.current && <span className="shrink-0 text-[10px] text-accent">当前</span>}
              </div>
              <div className="mt-1 truncate text-[10px] text-slate-500">
                {[item.artist, item.album, item.duration !== undefined ? item.duration + ' 秒' : ''].filter(Boolean).join(' · ')}
              </div>
            </article>
          ))}
        </div>
        {data.counts?.queue_length !== undefined && Number(data.counts.queue_length) > data.queue.length
          && <p className="text-[10px] text-slate-500">当前队列预览 {data.queue.length} 首，共 {data.counts.queue_length} 首</p>}
      </section>
    );
  };
  const renderLyrics = () => {
    if (data.lyrics_state !== 'ready' || !Array.isArray(data.lyrics)) return null;
    if (!data.lyrics.length) return <p className="text-xs text-slate-400">当前曲目没有歌词。</p>;
    const formatTime = (ms?: number) => {
      if (ms === undefined || !Number.isFinite(ms) || ms < 0) return '';
      const total = Math.floor(ms / 1000);
      return Math.floor(total / 60) + ':' + String(total % 60).padStart(2, '0');
    };
    return (
      <section className="space-y-2">
        <h3 className="text-[11px] font-medium text-slate-400">歌词</h3>
        <div className="max-h-80 space-y-2 overflow-auto rounded-lg border border-slate-800 bg-slate-950/30 p-3">
          {data.lyrics.slice(0, 200).map((line, index) => (
            <div key={String(line.startMs ?? index) + '-' + index}>
              <div className="flex gap-2 text-[12px] text-slate-200">
                {line.startMs !== undefined && <span className="shrink-0 text-[10px] tabular-nums text-slate-500">{formatTime(line.startMs)}</span>}
                <span className="whitespace-pre-wrap">{line.text || '—'}</span>
              </div>
              {line.translation && <div className="mt-1 whitespace-pre-wrap text-[11px] text-slate-500">{line.translation}</div>}
            </div>
          ))}
        </div>
      </section>
    );
  };

  return (
    <div className="space-y-4">
      {metrics.length > 0 && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {metrics.map(([key, value]) => (
            <div key={key} className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
              <div className="text-[10px] text-slate-500">{({
                version: '服务版本', download_speed: '下载速度 (B/s)', upload_speed: '上传速度 (B/s)',
                free_space: '剩余空间 (B)', visible_torrents: '可见任务',
                downloading: '活动任务', seeding: '做种中', completed: '已完成', waiting: '等待/暂停', stopped: '已停止', queue_length: '队列曲目数', containers_total: '本机容器总数', running_containers: '运行中容器', compose_projects: 'Compose 项目数', unmanaged_containers: '无 Compose 项目标记',
                recent_albums: '最近专辑', now_playing: '正在播放',
                games: '游戏数量', played: '累计游玩次数', media_items: '片库媒体数量',
              } as Record<string, string>)[key] || key}</div>
              <div className="mt-1 break-all text-xl font-semibold tabular-nums text-slate-100">{String(value)}</div>
            </div>
          ))}
        </div>
      )}
      {has('game-library') && Array.isArray(data.games) && (
        renderCollection(data.games, '游戏库', 'grid') || <p className="text-xs text-slate-400">当前游戏库没有内容。</p>
      )}
      {has('media-grid') && Array.isArray(data.recent) && (
        renderCollection(data.recent, '媒体库', 'grid') || <p className="text-xs text-slate-400">当前媒体库没有内容。</p>
      )}
      {data.scope === 'shared_instance' && <p className="text-xs text-slate-400">共享下载实例；任务不按 NAS 用户隔离。</p>}
      {has('now-playing') && (data.now_state === 'ready' ? renderCollection(data.now || [], '当前曲目', 'list') || <p className="text-xs text-slate-400">当前没有曲目。</p> : <p className="text-xs text-slate-400">播放状态不可用；请保持当前账号的 webMusic 页面在线。</p>)}
      {has('now-playing') && renderQueue()}
      {has('now-playing') && renderLyrics()}
      {has('now-playing') && (
        <p className="text-[10px] leading-5 text-slate-500">
          此面板仅同步播放状态、队列和歌词，不发送播放、切歌、音量或收藏操作。需要控制请打开 webMusic。
        </p>
      )}
      {has('album-grid') && ['healthy', 'partial'].includes(data.state) && renderAlbums()}
      {has('continue-watching') && (data.continue
        ? renderCollection([data.continue], '继续观看', 'grid')
        : data.state === 'healthy' && <p className="text-xs text-slate-400">暂无继续观看内容。</p>)}
      {has('transfer-list') && Array.isArray(data.recent) && (
        renderCollection(data.recent, '传输任务', 'list') || <p className="text-xs text-slate-400">当前没有传输任务。</p>
      )}
      {data.scope === 'identity_only' && <p className="text-xs text-slate-400">仅检测 metaX 后端身份与版本，不代表插件或上游数据源健康。</p>}
      {data.scope === 'web_only' && <p className="text-xs text-slate-400">仅检测管理入口，不代表 Docker daemon、登录会话或远端 Agent 健康。</p>}
      {has('compose-stack-list') && Array.isArray(data.compose_projects) && (
        <section className="space-y-2">
          <h3 className="text-[11px] font-medium text-slate-400">本机 Docker · Compose 项目</h3>
          {data.compose_projects.length ? data.compose_projects.map((project: {name: string; running: number; total: number}) =>
            <div key={project.name} className="flex items-center justify-between gap-3 rounded-lg border border-slate-800 px-3 py-2">
              <span className="truncate text-xs text-slate-200">{project.name}</span>
              <span className="shrink-0 text-[11px] tabular-nums text-slate-400">运行 {project.running}/{project.total}</span>
            </div>) : <p className="text-xs text-slate-400">未发现已创建容器的 Compose 项目。</p>}
          {Number(data.counts?.compose_projects || 0) > data.compose_projects.length && <p className="text-[11px] text-slate-500">显示前 {data.compose_projects.length} 项</p>}
          <p className="text-[10px] text-slate-500">按本机容器 Compose 标签统计，不包含未部署堆栈或远端 Agent。</p>
        </section>
      )}
      {has('container-list') && Array.isArray(data.containers) && (
        renderCollection(data.containers, '容器', 'list') || <p className="text-xs text-slate-400">当前没有容器。</p>
      )}
      {!['game-library', 'media-grid', 'album-grid', 'continue-watching', 'transfer-list', 'container-list', 'now-playing'].some(has)
        && rows.length > 0 && renderCollection(rows, '最近内容', 'list')}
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

const ProvisionFragments = ({ preview }: { preview: ProvisionPreview }) => (
<div className="space-y-3">
                          {preview.warnings?.map((warning: string, index: number) => <p key={index} className="text-[10px] leading-5 text-amber-300">{warning}</p>)}
                          <div>
                            <div className="mb-1 text-[10px] text-slate-400">部署运行时依赖（仅审查，不会应用）</div>
                            <pre className="max-h-56 overflow-auto rounded-lg border border-amber-900/50 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{JSON.stringify(preview.required_runtime, null, 2)}</pre>
                          </div>
                          <div><div className="mb-1 text-[10px] text-slate-400">HAProxy global（仅配置一次）</div><pre className="max-h-32 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.haproxy_global}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">HAProxy frontend 公共头部（仅配置一次）</div><pre className="max-h-48 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.haproxy_common}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">HAProxy frontend 服务路由</div><pre className="max-h-48 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.haproxy_frontend}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">HAProxy backend 服务上游</div><pre className="max-h-40 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.haproxy_backend}</pre></div><div><div className="mb-1 text-[10px] text-slate-400">Authelia backend（仅配置一次）</div><pre className="max-h-32 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.haproxy_authelia_backend}</pre></div>
                          {preview.authelia_access_control && <div><div className="mb-1 text-[10px] text-slate-400">Authelia access_control 片段</div><pre className="max-h-40 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.authelia_access_control}</pre></div>}
                          {preview.authelia_oidc_client && <div><div className="mb-1 text-[10px] text-slate-400">Authelia OIDC Client 片段</div><pre className="max-h-56 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.authelia_oidc_client}</pre></div>}
                          {preview.required_runtime.bridge && <>
                            <div><div className="mb-1 text-[10px] text-slate-400">共享 Panel 控制路径规则（Authelia，仅一次）</div><pre className="max-h-40 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.required_runtime.bridge.panel_access_rule}</pre></div>
                            <div><div className="mb-1 text-[10px] text-slate-400">共享私有中间层 backend（HAProxy，仅一次）</div><pre className="max-h-40 overflow-auto rounded-lg border border-slate-800 bg-black/30 p-3 text-[10px] leading-5 text-slate-300">{preview.required_runtime.bridge.private_backend}</pre></div>
                            <p className="text-[10px] text-slate-400">部署审核版本：{preview.required_runtime.bridge.service_revision} · {preview.required_runtime.bridge.strategy}</p>
                          </>}
                          <p className="text-[10px] text-slate-500">状态：待人工合并 · 未应用</p>
                        </div>
);

const setupButton = 'focus-ring rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40';
const setupPrimary = 'focus-ring rounded-lg bg-accent px-4 py-2 text-xs font-semibold text-slate-950 disabled:opacity-40';

export function ServiceSetup({ initial, integration, user, trigger, fallbackFocus, onClose, onChanged }: {
  initial: ServiceRecord; integration?: Integration; user: PanelUser;
  trigger: HTMLElement | null; fallbackFocus: React.RefObject<HTMLButtonElement>;
  onClose: () => void; onChanged: () => void;
}) {
  const modal = useRef<HTMLDialogElement>(null);
  const activeStep = useRef<HTMLLIElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const composing = useRef(false);
  const [service, setService] = useState(initial);
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [connection, setConnection] = useState<string | null>(null);
  const [verification, setVerification] = useState<SetupVerification | null>(null);
  const [observedVersion,setObservedVersion]=useState<string|undefined>();
  const draft = useCredentialDraft(user.id, service.id, service.adapter_id, integration, service.credential_mode);
  const fields = integration?.credential_fields || [];
  const modes = singleRouteModes(service.adapter_id, integration?.auth.modes || [], service.visibility);
  const [mode, setMode] = useState(service.adapter_id==='webmusic' ? 'session_bridge' : modes.includes('forward_auth') ? 'forward_auth' : modes[0] || '');
  const [preview, setPreview] = useState<ProvisionPreview | null>(null);
  useLayoutEffect(() => {
    const dialog = modal.current;
    if (!dialog) return;
    if (!dialog.open) dialog.showModal();
    return () => {
      if (dialog.open) dialog.close();
      queueMicrotask(() => {
        if (document.querySelector('dialog:modal')) return;
        // A reload of the registered service list can replace the original opener.
        (trigger?.isConnected ? trigger : fallbackFocus.current)?.focus({ preventScroll: true });
      });
    };
  }, [trigger, fallbackFocus]);

  useLayoutEffect(() => {
    if (content.current) content.current.scrollTop = 0;
    activeStep.current?.focus({ preventScroll: true });
  }, [step]);

  useLayoutEffect(() => {
    if (!modal.current?.contains(document.activeElement)) activeStep.current?.focus({ preventScroll: true });
  }, [busy]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError('');
    try { await action(); } catch (e) { setError(e instanceof Error ? e.message : '操作失败'); }
    finally { setBusy(false); }
  };
  const test = () => run(async () => {
    setConnection(null);
    setConnection(await checkServiceHealth(user.id, service));
    onChanged();
  });
  const verify = () => {
    if (!draft.ready) { setError(draft.problem); return; }
    return run(async () => {
      setVerification(null);
      setObservedVersion(undefined);
      const result = await verifyServiceCredentials(user.id, service, draft.credentials);
      setVerification(result.verification);
      if (result.saved) {
        setService(result.service); setObservedVersion(result.observed_version);
        if(result.service.adapter_id==='qbittorrent'&&result.service.visibility==='admin'&&result.observed_version&&/^v?\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(result.observed_version))setMode('session_bridge');
        draft.reset(); setPreview(null); onChanged();
      }
    });
  };
  const generate = () => run(async () => {
    setPreview(null);
    setPreview(await previewServiceConfig(user.id, service, mode));
  });
  const move = (next: number) => { setError(''); setStep(next); };
  const close = () => { if (!busy) { draft.reset(); onClose(); } };
  const stateText = verification ? verificationLabel[verification] : service.credentials_configured ? '已保存凭据（本次未验证）' : '未配置凭据';
  return (
    <dialog ref={modal} role="dialog" aria-modal="true" aria-label={'服务配置向导 · ' + service.name}
      className="m-0 mt-auto max-h-[92dvh] w-full max-w-none overflow-hidden rounded-t-2xl border border-slate-700 bg-slate-900 p-0 text-slate-100 shadow-2xl backdrop:bg-black/70 backdrop:backdrop-blur-sm sm:m-auto sm:w-[calc(100%_-_2rem)] sm:max-w-xl sm:rounded-2xl"
      onCancel={event => { event.preventDefault(); if (!composing.current) close(); }}
      onCompositionStart={() => { composing.current = true; }}
      onCompositionEnd={() => { composing.current = false; }}
      onKeyDown={event => {
        const { key } = event;
        const nativePicker = event.target instanceof HTMLSelectElement
          && (key.startsWith('Arrow') || key === 'Enter' || key === ' ' || key === 'Home' || key === 'End');
        const panelShortcut = ['PageUp', 'PageDown', '/', '?', 'Escape', 'Backspace'].includes(key)
          || ((event.metaKey || event.ctrlKey) && key.toLowerCase() === 'k');
        if (nativePicker || panelShortcut || event.nativeEvent.isComposing) event.stopPropagation();
      }}>
      <div className="flex max-h-[calc(92dvh_-_2px)] w-full flex-col overflow-hidden">
        <header className="flex shrink-0 items-center gap-2 border-b border-slate-800 px-5 py-4">
          <Icon name="check" className="h-4 w-4 text-accent" />
          <h2 className="min-w-0 flex-1 truncate text-sm font-medium text-slate-100">服务已注册 · {service.name}</h2>
          <button type="button" aria-label="关闭配置向导" disabled={busy} onClick={close} className={setupButton}><Icon name="x" className="h-4 w-4" /></button>
        </header>
        <ol className="grid shrink-0 grid-cols-3 gap-2 border-b border-slate-800 px-5 py-3 text-[11px]">
          {['连接检测', '账号验证', '认证路由'].map((label, i) => <li key={label} aria-current={step === i ? 'step' : undefined}
            tabIndex={step === i ? -1 : undefined} ref={step === i ? activeStep : undefined}
            className={step === i ? 'focus-ring font-semibold text-accent' : 'text-slate-500'}>{i + 1}. {label}</li>)}
        </ol>
        <div ref={content} className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain p-5 text-xs text-slate-300">
          {error && <p role="alert" className="rounded-lg bg-rose-500/10 p-3 text-rose-200">{error}</p>}
          {step === 0 && <>
            <p className="break-all text-slate-400">{service.base_url}</p>
            <p>检测 NAS 后端能否识别和连接当前服务，不代表账号已授权。</p>
            <p aria-live="polite">本次检测：{connection ? healthLabel(connection) : '尚未检测'}</p>
            <button type="button" disabled={busy} onClick={() => void test()} className={setupPrimary}>{busy ? '检测中…' : '检测连接'}</button>
          </>}
          {step === 1 && <>
            {fields.length ? <>
              <p>凭据验证通过后才加密保存，失败不会覆盖旧凭据。{service.credential_mode === 'shared' ? '共享账号将供已授权成员使用。' : '只设置当前 NAS 用户的服务账号，其他成员独立配置。'}</p>
              <CredentialDraftFields draft={draft} disabled={busy} onEdit={() => { setVerification(null); setError(''); }} />
              <p aria-live="polite" className={verification === 'verified' ? 'text-emerald-300' : 'text-slate-400'}>{stateText}</p>
              <button type="button" disabled={busy || !draft.ready} onClick={() => void verify()} className={setupPrimary}>{busy ? '验证中…' : '验证并加密保存'}</button>
            </> : <p>此集成不需要采集账号，可直接进入下一步。</p>}
          </>}
          {step === 2 && <>
            <AuthStrategyHint adapter={service.adapter_id} version={observedVersion}/>
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-2 rounded-xl border border-slate-800 p-3">
              <dt className="text-slate-500">连接</dt><dd>{connection ? healthLabel(connection) : '本次未检测'}</dd>
              <dt className="text-slate-500">账号</dt><dd>{fields.length ? stateText : '不需要采集账号'}</dd>
              <dt className="text-slate-500">业务卡片</dt><dd>{integration?.default_widgets?.length ? '已注册，授权数据就绪后显示' : '通用入口'}</dd>
            </dl>
            {!modes.length ? <p>此集成不提供 HTTP 反向代理配置预览。</p> : !service.public_url ? <p>未设置浏览器访问地址；如需代理配置，请先在服务编辑中设置 HTTPS 域名。</p> : <>
              <p>仅生成 HAProxy / Authelia 配置供审查，不会自动应用、重载或保证应用免二次登录。</p>
              <label className="block"><span className="mb-1 block text-slate-400">认证方式</span>
                <select aria-label="认证方式" value={mode} disabled={busy} onChange={e => { setMode(e.target.value); setPreview(null); setError(''); }}
                  className="h-9 w-full rounded-lg border border-slate-700 bg-slate-950 px-3">
                  {modes.map(item => <option key={item} value={item}>{({forward_auth:'Forward Auth',oidc:'原生 OIDC',trusted_proxy:'可信代理身份头',local:'保留应用本地登录',session_bridge:'原生会话接入（独立预览）'} as Record<string,string>)[item]}</option>)}
                </select>
              </label>
              <button type="button" disabled={busy} onClick={() => void generate()} className={setupPrimary}>{busy ? '生成中…' : '生成配置预览'}</button>
              {preview && <ProvisionFragments preview={preview} />}
            </>}
          </>}
        </div>
        <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-slate-800 px-5 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
          <button type="button" disabled={busy} onClick={close} className={setupButton}>稍后配置</button>
          {step > 0 && <button type="button" disabled={busy} onClick={() => move(step - 1)} className={setupButton}>上一步</button>}
          {step < 2 ? <button type="button" disabled={busy} onClick={() => move(step + 1)} className={setupPrimary}>下一步</button> :
            <button type="button" disabled={busy} onClick={close} className={setupPrimary}>完成注册</button>}
        </footer>
      </div>
    </dialog>
  );
}

export function createRegistrationProbeScope() {
  let generation = 0;
  return {
    invalidate: () => { generation += 1; },
    capture: () => {
      const current = generation;
      return () => current === generation;
    },
  };
}

export function registrationCancelAllowed(saving: boolean, composing: boolean) {
  return !saving && !composing;
}

export function DockerBrowserAddressReuse({ form, onUse }: {
  form: Parameters<typeof dockerBrowserReuse>[0]; onUse: (url: string) => void;
}) {
  const address = dockerBrowserReuse(form);
  if (!address) return null;
  return <div className="space-y-1">
    <button type="button" onClick={() => onUse(address)}
      className="focus-ring rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-200">
      将 Docker 关联地址填为 WebUI 地址
    </button>
    <p className="break-all text-[10px] leading-5 text-slate-400">
      {address} · 仅填入草稿；请先确认浏览器能访问，反代地址不同时请手动填写。
    </p>
  </div>;
}

export function ServiceRegistrationDialog({ label, saving, onClose, fallbackFocus, children }: {
  label: string; saving: boolean; onClose: () => void;
  fallbackFocus: React.RefObject<HTMLButtonElement>; children: React.ReactNode;
}) {
  const modal = useRef<HTMLDialogElement>(null);
  const composing = useRef(false);
  useLayoutEffect(() => {
    const dialog = modal.current;
    if (!dialog) return;
    const active = document.activeElement;
    const opener = active instanceof HTMLElement && active !== document.body ? active : null;
    if (!dialog.open) dialog.showModal();
    dialog.querySelector<HTMLElement>('[data-registration-heading]')?.focus({ preventScroll: true });
    return () => {
      if (dialog.open) dialog.close();
      queueMicrotask(() => {
        if (document.querySelector('dialog:modal')) return;
        const target = opener?.isConnected ? opener : fallbackFocus.current;
        if (target?.isConnected) target.focus({ preventScroll: true });
      });
    };
  }, [fallbackFocus]);
  return <dialog ref={modal} role="dialog" aria-modal="true" aria-label={label}
    className="m-0 mt-auto max-h-[92dvh] w-full max-w-none overflow-hidden rounded-t-2xl border border-slate-700 bg-slate-900 p-0 text-slate-100 shadow-2xl backdrop:bg-black/70 backdrop:backdrop-blur-sm sm:m-auto sm:w-[calc(100%_-_2rem)] sm:max-w-xl sm:rounded-2xl"
    onCancel={event => {
      event.preventDefault();
      if (registrationCancelAllowed(saving, composing.current)) onClose();
    }}
    onCompositionStart={() => { composing.current = true; }}
    onCompositionEnd={() => { composing.current = false; }}
    onMouseDown={event => { if (event.target === event.currentTarget && !saving) onClose(); }}>
    <section className="flex max-h-[92dvh] w-full flex-col overflow-hidden">{children}</section>
  </dialog>;
}

type ServiceCardActionsProps = {
  serviceName: string; serviceUrl?: string | null; isAdmin: boolean; canConfigure: boolean;
  testing: boolean; deleting: boolean; onView: () => void; onConfigure: () => void;
  onTest: () => void; onEdit: () => void; onRemove: () => void;
};

export function ServiceCardActions({ serviceName, serviceUrl, isAdmin, canConfigure,
  testing, deleting, onView, onConfigure, onTest, onEdit, onRemove }: ServiceCardActionsProps) {
  const action = 'focus-ring inline-flex min-h-10 items-center px-3 py-2 rounded-lg border border-slate-700 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40';
  return <div className="flex min-w-0 flex-wrap items-start gap-2">
    {serviceUrl && <a href={serviceUrl} target="_blank" rel="noopener noreferrer"
      aria-label={'打开 ' + serviceName + ' WebUI'} className={action}>打开 WebUI</a>}
    <button type="button" onClick={onView} aria-label={'查看 ' + serviceName + ' 数据'} className={action}>查看数据</button>
    {canConfigure && <button type="button" onClick={onConfigure}
      aria-label={'配置账号 ' + serviceName} className={action}>配置账号</button>}
    {isAdmin && <details className="min-w-0 max-w-full">
      <summary aria-label={'管理 ' + serviceName} className={action + ' cursor-pointer'}>管理 <span aria-hidden="true" className="ml-1">▾</span></summary>
      <div className="mt-2 flex flex-wrap gap-2" aria-label="服务管理操作">
        <button type="button" onClick={onTest} disabled={testing}
          aria-label={'检测 ' + serviceName} className={action}>{testing ? '检测中…' : '检测连通性'}</button>
        <button type="button" onClick={onEdit} aria-label={'编辑 ' + serviceName} className={action}>编辑服务</button>
        <button type="button" onClick={onRemove} disabled={deleting} aria-label={'删除 ' + serviceName}
          className={action + ' hover:bg-rose-500/10 hover:text-rose-300'}>删除服务</button>
      </div>
    </details>}
  </div>;
}

type ServiceCenterProps = { user: PanelUser; registrationRequested?: boolean; onRegistrationOpened?: () => void };
function ServiceDiagnosticHint({ state, mode, isAdmin }: { state: string; mode: ServiceRecord['credential_mode']; isAdmin: boolean }) {
  const hint = serviceDiagnosticHint(state, mode, isAdmin);
  return hint ? <p className="rounded-lg border border-slate-800 bg-slate-950/40 px-3 py-2 text-[12px] leading-5 text-slate-300">{hint}</p> : null;
}

export function dockerDiscoveryMessage(state: string, candidateCount: number): string | null {
  return state === 'ready' && candidateCount === 0
    ? '未发现可关联的运行中服务。可以手动填写服务地址。'
    : null;
}

export function dockerCandidateDraft(
  current: ServiceForm,
  candidate: DockerCandidate,
  adapter: string,
  credentialMode?: ServiceForm['credential_mode'],
): ServiceForm {
  const publicUrl = adapter === 'metax' ? '' : candidate.public_url || '';
  return {
    ...current,
    name: candidate.name,
    base_url: candidate.base_url,
    // Never carry the previous service's browser URL into a new candidate.
    public_url: publicUrl,
    // Keep only the explicit candidate URL as the persisted browser address.
    // Otherwise retain the candidate base address as an editable shortcut.
    dockerWebUiUrl: publicUrl ? undefined : candidate.base_url,
    adapter_id: adapter,
    ...(adapter === 'metax' ? { visibility: 'admin' as const } : adapter === 'dockcg' ? { visibility: 'admin' as const } : {}),
    credential_mode: credentialMode || 'per-user',
  };
}

export function createdServiceNoticeAfterOpen(_previous: string | null): null {
  return null;
}

export const shouldRenderDockerInventory = (isAdmin: boolean) => isAdmin;

export const ServiceCenter = (props: ServiceCenterProps) =>
  <ServiceCenterAccount key={JSON.stringify([props.user.id, props.user.role])} {...props} />;

const ServiceCenterAccount = ({ user, registrationRequested, onRegistrationOpened }: ServiceCenterProps) => {
  const isAdmin = user.role === 'admin';
  const [services, setServices] = useState<ServiceRecord[]>([]);
  const [integrations, setIntegrations] = useState<Integration[]>([]);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [createdServiceId, setCreatedServiceId] = useState<string | null>(null);
  const [favoritePending, setFavoritePending] = useState<string | null>(null);
  const [step, setStep] = useState(0);
  const [formError, setFormError] = useState('');
  const loadVersion = useRef(0);
  const loadRequest = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(true);
  const [registryFailed,setRegistryFailed]=useState(false);
  const [enrollmentOpen,setEnrollmentOpen]=useState(false);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [setupService, setSetupService] = useState<ServiceRecord | null>(null);
  const setupTrigger = useRef<HTMLElement | null>(null);
  const addServiceTrigger = useRef<HTMLButtonElement>(null);
  const [editingRecord, setEditingRecord] = useState<ServiceRecord | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState<ServiceForm>(emptyForm);
  const [restMappingText, setRestMappingText] = useState('{}');
  const [discovery, setDiscovery] = useState<(DiscoveryResult & { requestedUrl: string }) | null>(null);
  const [discovering, setDiscovering] = useState(false);
  const [dockerCandidates, setDockerCandidates] = useState<DockerCandidate[]>([]);
  const [discoveringDocker, setDiscoveringDocker] = useState(false);
  const [dockerDiscoveryState, setDockerDiscoveryState] = useState<'idle' | 'ready' | 'unavailable' | 'error'>('idle');
  const [registrationProbes] = useState(createRegistrationProbeScope);
  useEffect(() => registrationProbes.invalidate, [registrationProbes]);
  const resetRegistrationProbes = useCallback(() => {
    registrationProbes.invalidate();
    setDiscovery(null); setDockerCandidates([]);
    setDiscovering(false); setDiscoveringDocker(false); setDockerDiscoveryState('idle');
  }, [registrationProbes]);
  const closeRegistration = () => {
    resetRegistrationProbes();
    setFormOpen(false);
  };
  const [credentialService, setCredentialService] = useState<ServiceRecord | null>(null);
  const [credentialError, setCredentialError] = useState('');
  const [detailsService, setDetailsService] = useState<ServiceRecord | null>(null);
  const [serviceData, setServiceData] = useState<ServiceSummary | null>(null);
  const detailsCloseRef = useRef<HTMLElement>(null);
  const credentialCloseRef = useRef<HTMLElement>(null);
  const detailRequest = useRef<AbortController | null>(null);
  useEffect(() => () => {
    loadRequest.current?.abort();
    detailRequest.current?.abort();
  }, [user.id]);
  useLayoutEffect(() => {
    if (detailsService) queueMicrotask(() => detailsCloseRef.current?.focus({ preventScroll: true }));
  }, [detailsService]);
  useLayoutEffect(() => {
    if (credentialService) queueMicrotask(() => credentialCloseRef.current?.focus({ preventScroll: true }));
  }, [credentialService]);
  const [loadingDetails, setLoadingDetails] = useState(false);
  const [detailsError, setDetailsError] = useState('');
  const [provisionMode, setProvisionMode] = useState<'forward_auth' | 'oidc' | 'trusted_proxy' | 'local' | 'session_bridge'>('forward_auth');
  const [provisionPreview, setProvisionPreview] = useState<ProvisionPreview | null>(null);
  const [provisionLoading, setProvisionLoading] = useState(false);

  const load = useCallback(async () => {
    loadRequest.current?.abort();
    const controller = new AbortController();
    loadRequest.current = controller;
    const version = ++loadVersion.current;
    setLoading(true);
    setError('');
    try {
      const [serviceResult, integrationResult] = await Promise.all([
        listRegisteredServices(controller.signal,user.id),
        api<{ integrations: Integration[] }>('/api/integrations', { signal: controller.signal }),
      ]);
      if (version !== loadVersion.current || controller.signal.aborted) return;
      setRegistryFailed(false);
      setServices(serviceResult);
      setIntegrations(integrationResult.integrations || []);
    } catch (e) {
      if (controller.signal.aborted) return;
      if (version === loadVersion.current) {
        setServices([]); setRegistryFailed(true); setError(e instanceof Error ? e.message : '读取服务列表失败');
      }
    } finally {
      if (loadRequest.current === controller) {
        loadRequest.current = null;
        if (version === loadVersion.current) setLoading(false);
      }
    }
  }, [user.id]);
  useEffect(() => {
    void load();
    const resumed=()=>{if(document.visibilityState==='visible')void load();};
    document.addEventListener('visibilitychange',resumed);
    return ()=>document.removeEventListener('visibilitychange',resumed);
  }, [load]);

  const browserTarget = serviceBrowserTarget(form);
  const integrationMap = useMemo(
    () => new Map(integrations.map((item) => [item.id, item])),
    [integrations],
  );
  const credentialDraft = useCredentialDraft(user.id, credentialService?.id, credentialService?.adapter_id || '',
    credentialService ? integrationMap.get(credentialService.adapter_id) : undefined, credentialService?.credential_mode);
  const categories = [...new Set(services.map(service => integrationMap.get(service.adapter_id)?.category || 'general'))].sort();
  const filteredServices = filterServices(services, integrationMap, query, category, favoritesOnly);
  const hiddenCreated = isAdmin && !loading ? hiddenCreatedService(createdServiceId, services, filteredServices) : undefined;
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

  const openCreate = useCallback(() => {
    resetRegistrationProbes();
    setCreatedServiceId(previous => createdServiceNoticeAfterOpen(previous));
    setStep(0); setFormError('');
    setEditingRecord(null); setEditingId(null); setForm({ ...emptyForm }); setRestMappingText('{}'); setFormOpen(true);
  }, [resetRegistrationProbes]);
  useEffect(() => {
    if (!registrationRequested) return;
    if (isAdmin) openCreate();
    onRegistrationOpened?.();
  }, [isAdmin, onRegistrationOpened, openCreate, registrationRequested]);
  const openDockerLink = (name: string, base_url: string) => {
    openCreate();
    setForm({ ...emptyForm, name, base_url, dockerWebUiUrl: base_url }); setRestMappingText('{}');
  };
  const openEdit = (service: ServiceRecord) => {
    resetRegistrationProbes();
    setCreatedServiceId(previous => createdServiceNoticeAfterOpen(previous));
    setStep(0); setFormError('');
    setEditingRecord(service); setEditingId(service.id);
    setForm({
      name: service.name, icon: service.icon || 'box', base_url: service.base_url || '', public_url: service.public_url || '',
      adapter_id: service.adapter_id, visibility: service.visibility,
      allowed_groups: (service.allowed_groups || []).join(', '),
      authelia_groups: Array.isArray(service.settings?.authelia_groups) ? service.settings.authelia_groups.join(', ') : '',
      library_subdir: typeof service.settings?.library_subdir === 'string' ? service.settings.library_subdir : '.',
      credential_mode: service.credential_mode || 'per-user', settings: service.settings || {},
    });
    const savedMapping = service.settings?.mapping && typeof service.settings.mapping === 'object' && !Array.isArray(service.settings.mapping)
      ? service.settings.mapping : {};
    setRestMappingText(JSON.stringify(savedMapping, null, 2));
    setFormOpen(true);
  };
  const discover = async () => {
    const isCurrent = registrationProbes.capture();
    setDiscovering(true); setDiscovery(null); setError('');
    try {
      const result = await discoverHttpService(form.base_url, form.adapter_id);
      if (isCurrent()) setDiscovery({ ...result, requestedUrl: form.base_url });
    } catch (e) {
      if (isCurrent()) setError(e instanceof Error ? e.message : '探测服务失败');
    } finally {
      if (isCurrent()) setDiscovering(false);
    }
  };
  const discoverDocker = async () => {
    const isCurrent = registrationProbes.capture();
    setDiscoveringDocker(true); setDockerCandidates([]); setDockerDiscoveryState('idle'); setError('');
    try {
      const result = await discoverLocalDocker();
      if (!isCurrent()) return;
      setDockerCandidates(result.services || []);
      setDockerDiscoveryState(result.available ? 'ready' : 'unavailable');
      if (!result.available) setError(result.message || 'Docker 自动发现不可用');
    } catch (e) {
      if (isCurrent()) {
        setDockerDiscoveryState('error');
        setError(e instanceof Error ? e.message : 'Docker 自动发现失败');
      }
    } finally { if (isCurrent()) setDiscoveringDocker(false); }
  };
  const validateConnection = () => {
    if (form.adapter_id === 'es-de') return form.name.trim() ? '' : '请填写服务名称。';
    if (!form.name.trim() || !form.base_url.trim()) return '请填写服务名称和服务端地址。';
    if (form.adapter_id === 'docker') return form.base_url.trim() === 'docker://local' ? '' : 'Docker 集成必须使用 docker://local。';
    try {
      const url = new URL(form.base_url.trim());
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw new Error();
    } catch { return '请填写有效的 HTTP(S) 地址；Docker 可选择本地 Socket。'; }
    return '';
  };
  const validatePermissions = () => {
    if (form.adapter_id === 'ziwei' && (form.public_url.trim() || !form.base_url.trim().startsWith('https://'))) return '紫微个人资料服务必须使用 HTTPS 内部地址，不提供公开浏览器地址。';
    if (form.adapter_id === 'metax' && (form.visibility !== 'admin' || form.public_url.trim())) return 'metaX 仅允许管理员监测，不提供浏览器打开地址。';
    if (form.adapter_id === 'dockcg' && form.visibility !== 'admin') return '管理入口仅允许管理员访问。';
    if (!['es-de','ziwei'].includes(form.adapter_id) && form.visibility !== 'admin' && !form.public_url.trim()) return '向成员开放时必须设置浏览器访问地址。';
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
    let restMapping: Record<string, unknown> = {};
    if (form.adapter_id === 'rest-http') {
      try {
        const parsed: unknown = JSON.parse(restMappingText);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error();
        restMapping = parsed as Record<string, unknown>;
      } catch {
        setFormError('REST 字段映射必须是 JSON 对象，例如 {"cpu":"$.cpu"}。');
        return;
      }
    }

    const reset = !!editingRecord && (form.base_url.trim() !== editingRecord.base_url
      || form.adapter_id !== editingRecord.adapter_id || form.credential_mode !== editingRecord.credential_mode
      || (form.adapter_id === 'rest-http' && editingRecord.adapter_id === 'rest-http' &&
        ((form.settings.access_mode || 'public') !== (editingRecord.settings?.access_mode || 'public')
         || ((form.settings.access_mode || 'public') !== 'public' &&
             (form.settings.path || '/') !== (editingRecord.settings?.path || '/')))));
    if (reset && !window.confirm('修改上游地址、适配器、认证模式或受保护 REST 路径将清除该服务所有用户的旧账号凭据，需要重新填写。确定继续？')) return;
    setSaving(true); setError('');
    try {
      const payload: ServiceUpdate = {
        name: form.name.trim(), base_url: form.base_url.trim(),
        public_url: form.public_url.trim() || null, adapter_id: form.adapter_id,
        visibility: form.visibility,
        allowed_groups: form.visibility === 'groups'
          ? form.allowed_groups.split(',').map((item) => item.trim()).filter(Boolean) : [],
        settings: form.adapter_id === 'rest-http'
          ? { path: typeof form.settings.path === 'string' ? form.settings.path : '/', mapping: restMapping,
              ...(form.settings.access_mode === 'bearer' || form.settings.access_mode === 'basic' ? {access_mode:form.settings.access_mode} : {}),
              ...(form.visibility === 'members' ? { authelia_groups: form.authelia_groups.split(',').map((item) => item.trim()).filter(Boolean) } : {}) }
          : { ...form.settings,
              ...(form.visibility === 'members' ? { authelia_groups: form.authelia_groups.split(',').map((item) => item.trim()).filter(Boolean) } : {}),
              ...(form.adapter_id === 'es-de' ? esdeDraftSettings(form.library_subdir, form.settings) : {}),
              ...(!['qbittorrent','aria2'].includes(form.adapter_id) && form.settings.import_mapping ? {import_mapping:null} : {}),
            },
        icon: form.icon, credential_mode: form.credential_mode,
        ...(editingRecord ? { revision: configRevision(editingRecord), confirm_credentials_reset: reset } : {}),
      };
      const service = await saveRegisteredService(user.id, editingId, payload);
      if (!editingId) {
        setCreatedServiceId(service.id);
        setupTrigger.current = null; // The registration form will be removed.
        setSetupService(service);
      }
      closeRegistration(); setEditingId(null); await load();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : '保存服务失败');
    } finally {
      setSaving(false);
    }
  };
  const test = async (service: ServiceRecord) => {
    setTesting(service.id); setError('');
    try {
      await checkServiceHealth(user.id, service);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '检测服务失败');
    } finally {
      setTesting(null);
    }
  };
  const closeDetails = () => {
    detailRequest.current?.abort();
    detailRequest.current = null;
    setDetailsService(null);
  };
  const openDetails = async (service: ServiceRecord, refresh = false) => {
    detailRequest.current?.abort();
    const controller = new AbortController();
    detailRequest.current = controller;
    setDetailsService(service);
    const modes = singleRouteModes(service.adapter_id,integrationMap.get(service.adapter_id)?.auth?.modes || [],service.visibility);
    setProvisionMode((service.adapter_id==='webmusic' ? 'session_bridge' : modes.includes('forward_auth') ? 'forward_auth' : (modes.find(m => m !== 'none') || 'local')) as typeof provisionMode);
    setServiceData(null);
    setProvisionPreview(null);
    setProvisionLoading(false);
    setDetailsError('');
    setLoadingDetails(true);
    try {
      const result = await getServiceSummary(service.id, refresh, controller.signal);
      if (!controller.signal.aborted) setServiceData(result);
    } catch (e) {
      if (!controller.signal.aborted) setDetailsError(e instanceof Error ? e.message : '读取服务数据失败');
    } finally {
      if (!controller.signal.aborted) setLoadingDetails(false);
    }
  };
  const previewProvisioning = async (service: ServiceRecord) => {
    const signal = detailRequest.current?.signal;
    if (!signal || signal.aborted) return;
    setProvisionLoading(true); setProvisionPreview(null); setDetailsError('');
    try {
      const preview = await previewServiceConfig(user.id, service, provisionMode, signal);
      if (!signal.aborted) setProvisionPreview(preview);
    } catch (e) {
      if (!signal.aborted) setDetailsError(e instanceof Error ? e.message : '生成代理配置失败');
    } finally {
      if (!signal.aborted) setProvisionLoading(false);
    }
  };
  const openCredentials = (service: ServiceRecord) => {
    setCredentialService(service);
    setCredentialError(''); credentialDraft.reset();
  };
  const closeCredentials = () => { setCredentialService(null); credentialDraft.reset(); };
  useDialogFocus(Boolean(detailsService), detailsCloseRef, closeDetails);
  useDialogFocus(Boolean(credentialService), credentialCloseRef, closeCredentials);
  const saveCredentials = async (action: 'verify' | 'save' | 'clear') => {
    if (!credentialService) return;
    setCredentialError('');
    if (action !== 'clear' && !credentialDraft.ready) { setCredentialError(credentialDraft.problem); return; }
    if (action === 'clear' && !window.confirm('确定清除该服务已保存的账号凭据？')) return;
    if (action === 'save' && !window.confirm('确定跳过验证并保存？凭据可能无效或无法连接。')) return;
    const credentials = action === 'clear' ? {} : credentialDraft.credentials;
    setSaving(true);
    try {
      if (action === 'verify') {
        const result = await verifyServiceCredentials(user.id, credentialService, credentials);
        if (!result.saved) {
          setCredentialError(verificationLabel[result.verification]);
          return;
        }
      } else await saveServiceCredentials(user.id, credentialService, credentials);
      closeCredentials();
      await load();
    } catch (e) {
      setCredentialError(e instanceof Error ? e.message : '保存账号凭据失败');
    } finally { setSaving(false); }
  };
  const remove = async (service: ServiceRecord) => {
    if (!window.confirm('确定删除服务「' + service.name + '」？将删除服务记录、凭据和收藏，且无法撤销。此操作不会重载代理或删除外部路由。')) return;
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
          {isAdmin && services.length > 0 && <button type="button" onClick={() => document.getElementById('docker-inventory')?.focus()}
            className="focus-ring rounded-xl border border-slate-700 px-3 py-2 text-[12px] text-slate-300">发现 Docker</button>}
          {isAdmin && (
            <button ref={addServiceTrigger} type="button" onClick={openCreate}
              className="focus-ring flex h-9 items-center gap-2 rounded-xl bg-accent px-3.5 text-[12px] font-semibold text-slate-950 hover:bg-accent/85">
              <Icon name="plus" className="h-3.5 w-3.5" />添加服务
            </button>
          )}
        </div>
      </header>

      {isAdmin && <SsoEnrollment key={user.id} userId={user.id} open={enrollmentOpen} onToggle={()=>setEnrollmentOpen(v=>!v)} onRegistryChanged={load}/>}
      {shouldRenderDockerInventory(isAdmin) && <>
        <DockerInventory key="docker-inventory" userId={user.id} onLink={openDockerLink} />
        <DockerAssociationPanel userId={user.id} onChanged={() => void load()} />
      </>}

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
      {hiddenCreated && <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-700 p-3 text-xs text-slate-200">
        <p role="status">已添加「{hiddenCreated.name}」，但当前筛选不显示它。</p>
        <button type="button" className="focus-ring rounded-lg px-2 py-1 text-accent" onClick={() => {
          setQuery(''); setCategory(''); setFavoritesOnly(false); setCreatedServiceId(null);
          document.getElementById('registered-service-list')?.focus();
        }}>查看新服务（清除筛选）</button>
      </div>}
      <h2 id="registered-service-list" tabIndex={-1} className="sr-only">已关联服务</h2>
      {loading ? (
        <div className="rounded-2xl border border-slate-800 bg-slate-900/50 px-5 py-12 text-center text-[12px] text-slate-500">正在读取服务…</div>
      ) : registryFailed ? <p role="status" className="text-sm text-slate-400">无法确认服务列表，旧入口已隐藏。请点击刷新重试。</p> : filteredServices.length ? (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {filteredServices.map((service) => {
            const integration = integrationMap.get(service.adapter_id);
            const manualHealth = serviceManualHealth(service.health);
            const collectionHealth = serviceCollectionHealth(service.health);
            const cardAuth = serviceCardAuth(service, integration);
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
                    <div className="mt-1 truncate font-mono text-[10px] text-slate-500">{service.url || (service.adapter_id === 'es-de' ? 'ES-DE 本地游戏库' : service.adapter_id === 'docker' ? 'NAS Docker' : '无浏览器入口')}</div>
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <span className={'rounded-full border px-2 py-0.5 text-[10px] ' + (cardAuth.credentialConfigured ? 'border-sky-500/20 bg-sky-500/10 text-sky-300' : 'border-slate-700 text-slate-600')}>{cardAuth.collection}</span>
                      <span className="rounded-full border border-slate-700 bg-slate-800/70 px-2 py-0.5 text-[10px] text-slate-400">{manualHealth.label}</span>
                      {collectionHealth && <span className="rounded-full border border-cyan-500/20 bg-cyan-500/10 px-2 py-0.5 text-[10px] text-cyan-300">{collectionHealth.label}</span>}
                      <span className="rounded-full border border-slate-700/80 px-2 py-0.5 text-[10px] text-slate-500">{integration?.name || service.adapter_id}</span>
                    </div>
                    {integration && <p className="mt-2 text-[10px] leading-5 text-slate-500">
                      {integration.implementation === 'manifest-only' ? '集成模板' : '已提供集成'} · {integration.default_widgets.length ? '数据组件 ' + integration.default_widgets.length + ' 种' : '链接及状态'}
                    </p>}
                    {isAdmin && <details className="mt-1 text-[10px] text-slate-500"><summary>Docker 关联标识</summary>
                      <code className="select-all break-all">nas-panel.service-id={service.id}</code>
                    </details>}
                    <p className="mt-1 text-[10px] leading-5 text-slate-500">
                      {service.browser_bridge===true?'已启用自动登录入口；绑定按面板账号管理':cardAuth.browser}
                      {cardAuth.supported.length ? ' · 适配器支持 ' + cardAuth.supported.join(' / ') : ''}
                    </p>
                  </div>
                  <button type="button" disabled={favoritePending !== null} aria-pressed={!!service.favorite}
                    title={service.favorite ? '取消收藏' : '收藏服务'} aria-label={(service.favorite ? '取消收藏 ' : '收藏 ') + service.name}
                    onClick={() => void toggleFavorite(service)}
                    className={'focus-ring grid h-8 w-8 shrink-0 place-items-center rounded-lg hover:bg-slate-800 disabled:opacity-50 ' + (service.favorite ? 'text-amber-300' : 'text-slate-500')}>
                    <Icon name="star" className="h-4 w-4" />
                  </button>
                </div>
                {isAdmin && <button type="button" onClick={event => {
                  setupTrigger.current = event.currentTarget;
                  setSetupService(service);
                }} className="focus-ring mt-2 text-xs text-accent hover:underline">配置向导</button>}
                <div className="mt-4 space-y-3 border-t border-slate-800 pt-3">
                  <div className="min-w-0 text-[10px] text-slate-600">
                    <div>{isAdmin ? visibilityLabel(service.visibility) : '已授权服务'}</div>
                    {manualHealth.checkedAt && (
                      <div>检查时间 · <time dateTime={manualHealth.checkedAt.toISOString()}>{manualHealth.checkedAt.toLocaleString()}</time></div>
                    )}
                    {manualHealth.lastSuccessAt && (
                      <div>最近手动检查成功 · <time dateTime={manualHealth.lastSuccessAt.toISOString()}>{manualHealth.lastSuccessAt.toLocaleString()}</time></div>
                    )}
                    {collectionHealth && (
                      <div>最近采集 · <time dateTime={collectionHealth.checkedAt.toISOString()}>{collectionHealth.checkedAt.toLocaleString()}</time></div>
                    )}
                    {collectionHealth?.lastSuccessAt && (
                      <div>最近采集成功 · <time dateTime={collectionHealth.lastSuccessAt.toISOString()}>{collectionHealth.lastSuccessAt.toLocaleString()}</time></div>
                    )}
                  </div>
                  <ServiceCardActions serviceName={service.name} serviceUrl={service.url} isAdmin={isAdmin}
                    canConfigure={(service.credential_mode === 'per-user' || isAdmin) && !!integrationMap.get(service.adapter_id)?.credential_fields?.length}
                    testing={testing === service.id} deleting={deleting === service.id}
                    onView={() => void openDetails(service)} onConfigure={() => openCredentials(service)}
                    onTest={() => void test(service)} onEdit={() => openEdit(service)} onRemove={() => void remove(service)} />
                  {isAdmin&&!service.browser_bridge&&(service.adapter_id==='webmusic'||service.adapter_id==='qbittorrent'&&service.visibility==='admin')&&
                    <button type="button" className="focus-ring mt-2 text-xs text-accent" onClick={()=>{
                      setEnrollmentOpen(true);document.getElementById('sso-enrollment-toggle')?.focus();
                    }}>查看可接入的单点登录实例</button>}
                  <BrowserBindingManagement enabled={service.browser_bridge===true} userId={user.id} service={service}/>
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

      {isAdmin && <ManagedRouteCleanup key={'route-cleanup-' + user.id} userId={user.id} services={services} />}
      {isAdmin && <BatchProvisionPreview key={user.id} userId={user.id} services={services}
        allowedModes={service => singleRouteModes(service.adapter_id, integrationMap.get(service.adapter_id)?.auth?.modes || [],service.visibility)}
        renderPreview={preview => <ProvisionFragments preview={preview} />} onRefresh={() => void load()} />}

      {detailsService && (
        <div className="fixed inset-0 z-[55] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4"
          onMouseDown={(event) => { if (event.target === event.currentTarget) closeDetails(); }}
          onKeyDown={(event) => {
            if (event.key !== 'Escape') return;
            event.stopPropagation();
            closeDetails();
          }}>
          <section ref={detailsCloseRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label="服务数据摘要"
            className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-t-2xl border border-slate-700 bg-slate-900 shadow-2xl sm:rounded-2xl">
            <header className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
              <Icon name="chart-no-axes-column" className="h-4 w-4 text-accent" />
              <h2 className="text-[14px] font-medium text-slate-100">{detailsService.name} · 数据摘要</h2>
              <button type="button" onClick={() => void openDetails(detailsService, true)} disabled={loadingDetails}
                title="刷新数据" className="focus-ring ml-auto grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-200 disabled:opacity-40">
                <Icon name="refresh-cw" className={'h-4 w-4 ' + (loadingDetails ? 'animate-spin' : '')} />
              </button>
              <button type="button" onClick={closeDetails} aria-label="关闭"
                className="focus-ring grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-200">
                <Icon name="x" className="h-4 w-4" />
              </button>
            </header>
            <div className="space-y-4 overflow-y-auto p-5">
              {isAdmin && detailsService.credential_mode==='shared' && ['aria2','qbittorrent'].includes(detailsService.adapter_id) &&
                <SharedDownloadObservation key={JSON.stringify([user.id,detailsService.id,configRevision(detailsService)])}
                    user={user.id} id={detailsService.id} revision={configRevision(detailsService)}/>}
              {loadingDetails && <p className="text-[12px] text-slate-500">正在读取服务数据…</p>}
              {detailsError && <p role="alert" className="rounded-lg bg-rose-500/10 p-3 text-[12px] text-rose-200">{detailsError}</p>}
              {serviceData && (
                <>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={'rounded-full border px-2.5 py-1 text-[11px] ' + healthTone(serviceData.state === 'healthy' ? 'healthy' : serviceData.state === 'unhealthy' || serviceData.state === 'unreachable' || serviceData.state === 'invalid_credentials' ? 'unhealthy' : 'unknown')}>
                      {serviceData.state === 'healthy' ? (serviceData.scope === 'web_only' ? '管理页面可达' : serviceData.scope === 'identity_only' ? '后端可达' : serviceData.scope === 'snapshot' ? '本地清单已更新' : '服务正常') :
                        serviceData.state === 'http_credentials_blocked' ? '已阻止明文凭据，请使用 HTTPS' :
                        serviceData.state === 'credentials_required' ? '需要配置账号' :
                        serviceData.state === 'invalid_credentials' ? '账号验证失败' :
                        serviceData.state === 'manifest_only' ? '尚无运行时采集器' :
                        serviceData.state === 'disabled' ? 'Docker 状态采集未启用' :
                        serviceData.state === 'stale' && serviceData.scope === 'snapshot' ? '本地清单已过期' :
                        serviceData.state === 'partial' && serviceData.scope === 'snapshot' ? '清单已截断，未统计全机总数' :
                        serviceData.state === 'unreachable' ? (serviceData.scope === 'snapshot' ? '本地清单不可用' : '服务不可达') :
                        serviceData.state === 'unhealthy' ? '服务响应异常' : '状态未知'}
                    </span>
                    <span className="text-[10px] text-slate-600">{integrationMap.get(detailsService.adapter_id)?.name || detailsService.adapter_id}</span>
                  </div>
                  <ServiceDiagnosticHint state={serviceData.state} mode={detailsService.credential_mode} isAdmin={isAdmin} />
                  {isAdmin && <AuthStrategyHint adapter={detailsService.adapter_id} version={serviceData.server?.version} confirmedProduct={serviceData.server?.product}/>}
                  <ManifestWidgetRenderer instanceId={detailsService.id} widgets={integrationMap.get(detailsService.adapter_id)?.default_widgets || []} definitions={integrationMap.get(detailsService.adapter_id)?.widget_definitions} data={serviceData} />
                  {isAdmin && !['docker', 'es-de', 'aria2', 'dockcg', 'metax','ziwei'].includes(detailsService.adapter_id) && (
                    <section className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="mr-auto text-[11px] font-medium text-slate-300">认证与反向代理配置</span>
                        <select value={provisionMode} onChange={(event) => { setProvisionMode(event.target.value as typeof provisionMode); setProvisionPreview(null); }}
                          className="h-8 rounded-lg border border-slate-700 bg-slate-900 px-2 text-[10px] text-slate-300">
                          {singleRouteModes(detailsService.adapter_id,integrationMap.get(detailsService.adapter_id)?.auth?.modes || [],detailsService.visibility).map(mode => (
                            <option key={mode} value={mode}>{({forward_auth: 'Forward Auth', oidc: '原生 OIDC', trusted_proxy: '可信代理身份头', local: '保留应用本地登录', session_bridge: '原生会话接入（独立预览）'} as Record<string, string>)[mode]}</option>
                          ))}
                        </select>
                        <button type="button" onClick={() => void previewProvisioning(detailsService)} disabled={provisionLoading}
                          className="focus-ring h-8 rounded-lg bg-accent px-3 text-[10px] font-semibold text-slate-950 disabled:opacity-40">
                          {provisionLoading ? '生成中…' : '生成预览'}
                        </button>
                      </div>
                      <p className="text-[10px] leading-5 text-slate-600">只生成 HAProxy / Authelia 配置片段，不会修改代理或 Authelia。需要管理员检查后手动合并；不会假设 Authelia 提供动态 Client 管理 API。</p>
                      {provisionPreview && <ProvisionFragments preview={provisionPreview} />}
                    </section>
                  )}
                </>
              )}
            </div>
            <footer className="flex justify-end border-t border-slate-800 px-5 py-3">
              <button type="button" onClick={closeDetails}
                className="focus-ring h-9 rounded-lg border border-slate-700 px-3.5 text-[12px] text-slate-300 hover:bg-slate-800">关闭</button>
            </footer>
          </section>
        </div>
      )}
      {credentialService && (user.role === 'admin' || credentialService.credential_mode === 'per-user') && (
        <div className="fixed inset-0 z-[60] flex items-end justify-center bg-black/70 p-0 backdrop-blur-sm sm:items-center sm:p-4"
          onMouseDown={(event) => { if (event.target === event.currentTarget && !saving) closeCredentials(); }}
          onKeyDown={(event) => {
            if (event.key !== 'Escape') return;
            event.stopPropagation();
            if (!saving) closeCredentials();
          }}>
          <section ref={credentialCloseRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label="配置服务账号"
            className="flex max-h-[88vh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl border border-slate-700 bg-slate-900 shadow-2xl sm:rounded-2xl">
            <header className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
              <Icon name="key-round" className="h-4 w-4 text-accent" />
              <h2 className="text-[14px] font-medium text-slate-100">配置账号 · {credentialService.name}</h2>
              <button type="button" onClick={closeCredentials} disabled={saving} aria-label="关闭"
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
              {credentialError && <p role="alert" className="rounded-lg bg-rose-500/10 p-3 text-xs text-rose-200">{credentialError}</p>}
              <CredentialDraftFields draft={credentialDraft} disabled={saving} onEdit={() => setCredentialError('')} />
              <p className="text-[10px] text-slate-500">保存将替换该账号全部旧字段；留空全部字段并确认可清除凭据。</p>
              <p className="text-[10px] leading-5 text-slate-600">
                凭据通过 HTTPS 发送到 NAS 后端并加密存储；界面不会再次读取或回显已保存的明文。
              </p>
            </div>
            <footer className="flex justify-end gap-2 border-t border-slate-800 px-5 py-3">
              <button type="button" disabled={saving} onClick={closeCredentials}
                className="focus-ring h-9 rounded-lg border border-slate-700 px-3.5 text-[12px] text-slate-300 hover:bg-slate-800">取消</button>
              {!(credentialDraft.hasValues && credentialDraft.choice?.fields.some(f => f.key === 'native_token' || f.key === 'native_library_token' || f.key==='native_local_favorite_token' || f.key==='native_plugin_token' || f.key==='native_scoped_token' || f.key === 'resume_token')) && <button type="button" onClick={() => void saveCredentials(credentialDraft.hasValues ? 'save' : 'clear')}
                disabled={saving || (credentialDraft.hasValues && !credentialDraft.ready)} className={setupButton}>
                {credentialDraft.hasValues ? '仅保存（不验证）' : '清除凭据'}
              </button>}
              <button type="button" onClick={() => void saveCredentials('verify')} disabled={saving || !credentialDraft.ready} className={setupPrimary}>
                {saving ? '处理中…' : '验证并加密保存'}
              </button>
            </footer>
          </section>
        </div>
      )}
      {isAdmin && setupService && <ServiceSetup key={setupService.id} initial={setupService}
        integration={integrationMap.get(setupService.adapter_id)} user={user}
        trigger={setupTrigger.current} fallbackFocus={addServiceTrigger}
        onClose={() => setSetupService(null)} onChanged={() => { void load(); }} />}
      {isAdmin && formOpen && (
        <ServiceRegistrationDialog label={editingId ? '编辑服务' : '添加服务'} saving={saving}
          fallbackFocus={addServiceTrigger} onClose={closeRegistration}>
            <header className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
              <Icon name="plus" className="h-4 w-4 text-accent" />
              <h2 data-registration-heading tabIndex={-1} className="text-[14px] font-medium text-slate-100">{editingId ? '编辑服务' : '添加服务'}</h2>
              <button type="button" onClick={closeRegistration} disabled={saving} aria-label="关闭"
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
              <label className="flex items-center gap-2 text-xs text-slate-300">
                <Icon name={form.icon} className="h-5 w-5 text-accent" />服务图标
                <select aria-label="服务图标" value={form.icon} onChange={e=>updateForm('icon',e.target.value)}
                  className="focus-ring rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5">
                  {!ICON_PICKER.includes(form.icon) && <option value={form.icon}>保留原图标</option>}
                  {ICON_PICKER.map(icon=><option key={icon} value={icon}>{icon}</option>)}
                </select>
              </label>
              {form.adapter_id !== 'es-de' && <>
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">服务端地址（服务端探测使用）</span>
                <input value={form.base_url} onChange={(e) => updateForm('base_url', e.target.value)} type="url"
                  placeholder={form.adapter_id === 'docker' ? 'docker://local（使用 NAS Docker Socket）' : 'http://192.168.1.10:8096'} className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                <span className="mt-1 block text-[10px] leading-5 text-slate-400">此地址供 Panel 后端读取数据；探测成功不代表你当前的浏览器也能打开。探测不会跟随重定向。</span>
              </label>
              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-[11px] text-slate-400">Docker 自动发现</div>
                  <button type="button" onClick={() => void discoverDocker()} disabled={discoveringDocker}
                    className="focus-ring rounded-lg border border-slate-700 px-3 py-1.5 text-[10px] text-slate-300 hover:bg-slate-800 disabled:opacity-40">
                    {discoveringDocker ? '扫描中…' : '发现可关联容器'}
                  </button>
                </div>
                <p className="text-[10px] leading-5 text-slate-600">显示显式标签或已知镜像与已发布应用端口的匹配建议；不会自动创建服务。</p>
                {dockerDiscoveryMessage(dockerDiscoveryState, dockerCandidates.length) && (
                  <p role="status" className="text-xs text-slate-400">{dockerDiscoveryMessage(dockerDiscoveryState, dockerCandidates.length)}</p>
                )}
                {dockerCandidates.map((candidate) => (
                  <button key={candidate.container_id} type="button"
                    disabled={!!(candidate.service_id || candidate.service_id_digest || candidate.service_id_invalid || candidate.adapter_id_invalid || !integrationMap.has(candidate.adapter_id))}
                    onClick={() => {
                      const adapter = integrationMap.has(candidate.adapter_id) ? candidate.adapter_id : 'generic-http';
                      setForm((current) => dockerCandidateDraft(
                        current, candidate, adapter, integrationMap.get(adapter)?.default_credential_mode,
                      ));
                      setDiscovery(null);
                    }}
                    className="flex w-full items-center justify-between gap-3 rounded-lg border border-slate-800 px-3 py-2 text-left hover:border-accent/40 hover:bg-slate-900">
                    <span className="min-w-0">
                      <span className="block truncate text-[11px] text-slate-200">{candidate.name}</span>
                      <span className="block truncate font-mono text-[9px] text-slate-500">{candidate.base_url || '需填写 Panel 可达的服务端地址'}</span>
                      {candidate.network_note && <span className="block text-[10px] leading-4 text-amber-200/80">{candidate.network_note}</span>}
                    </span>
                    <span className="shrink-0 text-[10px] text-accent">{candidate.service_id || candidate.service_id_digest || candidate.service_id_invalid || candidate.adapter_id_invalid || !integrationMap.has(candidate.adapter_id) ? '请在 Docker 服务关联中核对身份' : '填入表单'}</span>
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
              {discovery?.requestedUrl === form.base_url && discovery.matched && !discovery.requires_confirmation && <AuthStrategyHint adapter={discovery.adapter_id} version={discovery.version} confirmedProduct={discovery.product}/>}
              {discovery?.requestedUrl === form.base_url && !discovery.requires_confirmation && discovery.matched && integrationMap.has(discovery.adapter_id) && discovery.adapter_id !== form.adapter_id && (
                <button type="button" onClick={() => setForm(current => ({ ...current, adapter_id: discovery.adapter_id, ...(discovery.adapter_id === 'metax' ? {visibility: 'admin' as const, public_url: ''} : discovery.adapter_id === 'dockcg' ? {visibility: 'admin' as const} : {}), credential_mode: integrationMap.get(discovery.adapter_id)?.default_credential_mode || 'per-user' }))}
                  className="focus-ring rounded-lg border border-accent/30 px-3 py-2 text-left text-xs text-accent">采用识别结果：{integrationMap.get(discovery.adapter_id)?.name}</button>
              )}
              {discovery?.requestedUrl === form.base_url && discovery.requires_confirmation && <p className="text-[11px] text-amber-300">未取得明确产品签名，请手动选择 Adapter；当前选择不变。</p>}
              </>}
              {form.adapter_id === 'es-de' && (<>
                <label className="block">
                  <span className="mb-1.5 block text-[11px] text-slate-400">ES-DE 库子目录（相对 ESDE_ROOT）</span>
                  <input value={form.library_subdir} onChange={(e) => updateForm('library_subdir', e.target.value)}
                    placeholder="." className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                  <span className="mt-1 block text-[10px] leading-5 text-slate-600">只能使用 ESDE_ROOT 内的相对目录，不能填写绝对路径或 ..。</span>
                </label>
                <EsdeTimezoneInput value={form.settings.timezone} onChange={timezone =>
                  setForm(current => ({...current, settings: {...current.settings, timezone}}))}/>
              </>)}
              {['qbittorrent','aria2'].includes(form.adapter_id) && (() => {
                const mapping = form.settings.import_mapping;
                const enabled = !!mapping && typeof mapping === 'object' && !Array.isArray(mapping);
                const fields = enabled ? mapping as Record<string, unknown> : {};
                const edit = (key: string, value: string | boolean) =>
                  setForm(current => ({...current, settings: {...current.settings,
                    import_mapping: {...fields, [key]: value}}}));
                const inputClass = 'h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-xs';
                return <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                  <label className="flex items-center gap-2 text-xs">
                    <input type="checkbox" checked={enabled} onChange={e => setForm(current => ({
                      ...current, settings: {...current.settings, import_mapping:e.target.checked
                        ? {jellyfin_id:'', download_root:'', library_root:''} : null}}))}/>
                    关联 Jellyfin 入库状态（可选）
                  </label>
                  {enabled && <>
                    <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={fields.background === true}
                      onChange={e=>edit('background',e.target.checked)}/>后台分批核对（需开启后台下载活动，仅使用有效登录账号的个人 Jellyfin 凭据）</label>
                    <label className="block text-xs">Jellyfin 实例
                      <select className={inputClass} value={String(fields.jellyfin_id ?? '')}
                        onChange={e=>edit('jellyfin_id',e.target.value)}>
                        <option value="">请选择个人账号模式的 Jellyfin</option>
                        {services.filter(s=>s.adapter_id==='jellyfin' && s.credential_mode==='per-user')
                          .map(s=><option key={s.id} value={s.id}>{s.name}</option>)}
                      </select>
                    </label>
                    <label className="block text-xs">下载服务中的目录
                      <input className={inputClass} placeholder="/downloads/movie" value={String(fields.download_root ?? '')}
                        onChange={e=>edit('download_root',e.target.value)}/>
                    </label>
                    <label className="block text-xs">Jellyfin 中对应的同一目录
                      <input className={inputClass} placeholder="/media/movie" value={String(fields.library_root ?? '')}
                        onChange={e=>edit('library_root',e.target.value)}/>
                    </label>
                    <p className="text-[10px] text-slate-400">须为同一实际目录在两个应用内的绝对 POSIX 路径（无末尾斜杠）。仅凭当前用户可见的精确文件路径确认；不会移动文件、触发扫描或猜测片名。</p>
                  </>}
                </div>;
              })()}
              {form.adapter_id === 'rest-http' && (
                <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                  <div className="text-[11px] text-slate-400">REST JSON 读取配置</div>
                  <label className="block">
                    <span className="mb-1.5 block text-[11px] text-slate-400">API 读取认证</span>
                    <select aria-label="API 读取认证" value={typeof form.settings.access_mode==='string'?form.settings.access_mode:'public'}
                      onChange={e=>setForm(current=>({...current,settings:{...current.settings,access_mode:e.target.value}}))}
                      className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-sm">
                      <option value="public">公开（不发送凭据）</option><option value="bearer">Bearer Token</option><option value="basic">HTTP Basic</option>
                    </select>
                    <p className="mt-1 text-[10px] text-slate-500">仅服务端读取；凭据在账号配置中独立加密保存，选择个人或共享范围。不是 WebUI 单点登录。</p>
                  </label>
                  <label className="block">
                    <span className="mb-1.5 block text-[11px] text-slate-400">只读路径</span>
                    <input value={typeof form.settings.path === 'string' ? form.settings.path : '/'}
                      onChange={(e) => {
                        setFormError('');
                        setForm(current => ({ ...current, settings: { ...current.settings, path: e.target.value } }));
                      }}
                      placeholder="/api/status" className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                    <span className="mt-1 block text-[10px] leading-5 text-slate-600">仅允许同一服务地址下的绝对路径，不跟随重定向。</span>
                  </label>
                  <label className="block">
                    <span className="mb-1.5 block text-[11px] text-slate-400">字段映射（JSON）</span>
                    <textarea value={restMappingText} onChange={(e) => { setFormError(''); setRestMappingText(e.target.value); }}
                      rows={4} spellCheck={false} placeholder={'{"cpu":"$.cpu","memory":"$.memory.used"}'}
                      className="w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 py-2 font-mono text-[11px] text-slate-100 outline-none focus:border-accent/60" />
                    <span className="mt-1 block text-[10px] leading-5 text-slate-600">键名用于卡片标题；值使用受限 JSONPath，例如 $.cpu 或 $.memory.used。</span>
                  </label>
                </div>
              )}
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">集成类型</span>
                <select value={form.adapter_id} onChange={(e) => {
                  const adapterId = e.target.value;
                  const manifest = integrationMap.get(adapterId);
                  setForm((current) => ({
                    ...current,
                    adapter_id: adapterId,
                    ...(adapterId === 'metax' ? {visibility: 'admin' as const, public_url: ''} : adapterId==='ziwei' ? {public_url:''} : adapterId === 'dockcg' ? {visibility: 'admin' as const} : {}),
                    base_url: adapterId === 'docker' ? 'docker://local' : adapterId === 'es-de' ? 'esde://local'
                      : (['docker', 'es-de'].includes(current.adapter_id) ? '' : current.base_url),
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
              {form.adapter_id === 'metax' && <p className="text-xs text-slate-400">仅管理员监测后端身份和版本；不保存上游账号、不提供浏览器入口、不生成反代。</p>}
              {form.adapter_id === 'dockcg' && <p className="text-xs text-slate-400">仅管理员可见；请在原管理页面登录。Panel 不保存管理账号，不检查 Docker daemon 或远端 Agent，不生成反代。</p>}
              {form.adapter_id === 'aria2' && <p className="text-xs text-amber-400">RPC Secret 可访问整个 Aria2 实例。仅向允许查看全部任务的成员授权；浏览器打开地址请填写现有下载 WebUI，不要公开 RPC 端口。</p>}
              {form.adapter_id === 'webmusic' && <p className="text-xs text-slate-400">在 webMusic 的设置 → MCP Server 启用并复制当前账号 Token；浏览器在线时读取播放状态。</p>}
              {form.adapter_id==='ziwei'&&<p className="text-xs text-slate-400">API 专用关联，不公开 WebUI。允许访问的成员需在紫微卡片单独确认此实例，才会发送自己的生辰。</p>}
              {!['metax','ziwei'].includes(form.adapter_id) && <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">浏览器打开地址（可选）</span>
                <input value={form.public_url} onChange={(e) => updateForm('public_url', e.target.value)} type="url"
                  placeholder={form.adapter_id === 'es-de' ? '可留空，仅显示游戏库' : '留空则使用服务端地址'} className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 font-mono text-[12px] text-slate-100 outline-none focus:border-accent/60" />
                <span className="mt-1 block text-[10px] leading-5 text-slate-400">{form.adapter_id === 'es-de' ? '从本地游戏库读取数据，无需 WebUI。' : '填写你在当前浏览器通常用来打开这个 WebUI 的地址。向成员或用户组开放时必填；仅管理员可见且留空时，可尝试服务端地址。'}</span>
              </label>}
              {form.adapter_id!=='ziwei'&&<DockerBrowserAddressReuse form={form} onUse={address => updateForm('public_url', address)} />}
              {browserTarget && <a href={browserTarget.url} target="_blank" rel="noopener noreferrer" className="focus-ring inline-block rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-200">
                {browserTarget.source === 'explicit' ? '在浏览器试开 WebUI（新标签页）' : '在浏览器试开服务端地址（新标签页）'}
              </a>}
              <label className="block">
                <span className="mb-1.5 block text-[11px] text-slate-400">服务可见范围</span>
                <select value={form.visibility} onChange={(e) => updateForm('visibility', e.target.value as ServiceForm['visibility'])}
                  className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/60 px-3 text-[12px] text-slate-100 outline-none focus:border-accent/60">
                  <option value="admin">仅管理员（新服务默认）</option>
                  <option value="members" disabled={['dockcg', 'metax'].includes(form.adapter_id)}>所有家庭成员</option>
                  <option value="groups" disabled={['dockcg', 'metax'].includes(form.adapter_id)}>指定用户组</option>
                </select>
              </label>
              {form.adapter_id !== 'metax' && <label className="block">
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
              </label>}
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
                  <dt className="text-slate-500">打开地址</dt><dd className="break-all">{['metax','ziwei'].includes(form.adapter_id) ? '无（仅后端 API）' : form.public_url || (form.adapter_id === 'es-de' ? '无（本地游戏库）' : form.adapter_id === 'aria2' ? '无（可另填现有下载 WebUI）' : '默认地址')}</dd>
                  <dt className="text-slate-500">可见范围</dt><dd>{visibilityLabel(form.visibility)}{form.visibility === 'groups' ? ' · ' + form.allowed_groups : ''}</dd>
                  <dt className="text-slate-500">账号模式</dt><dd>{form.adapter_id === 'metax' ? '无需账号' : form.credential_mode === 'per-user' ? '每用户独立' : '共享'}</dd>
                  <dt className="text-slate-500">Panel 后端探测</dt><dd>{discovery?.requestedUrl === form.base_url ? (discovery.reachable ? '已响应（不代表浏览器可打开，也不代表凭据有效）' : '未响应') : '尚未探测'}</dd>
                </dl>
                {browserTarget && <a href={browserTarget.url} target="_blank" rel="noopener noreferrer" className="focus-ring inline-block rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-200">
                  {browserTarget.source === 'explicit' ? '在浏览器试开 WebUI（新标签页）' : '在浏览器试开服务端地址（新标签页）'}
                </a>}
                <p className="leading-5 text-slate-400">保存即注册服务，并进入连接检测、账号验证、认证路由预览向导；每一步可稍后配置，不会自动修改 HAProxy 或 Authelia。</p>
              </div>}
            </div>
            <footer className="flex items-center justify-end gap-2 border-t border-slate-800 px-5 py-3">
              <button type="button" onClick={closeRegistration} disabled={saving}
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
        </ServiceRegistrationDialog>
      )}
    </section>
  );
};
