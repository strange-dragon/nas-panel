import React, { createContext, useContext, useState } from 'react';
import { LiveOwnerContext, useLive } from './store';
import { CONFIG } from './config';
import type { Group } from './types';

type Instance = { id: string; name: string; url: string; state: string; [key: string]: any };
export function resolveInstance(instances: Instance[], selected: string | null): Instance | null {
  // Never silently choose an arbitrary service when several instances are available.
  // A single instance remains zero-configuration; multiple instances require an explicit choice.
  if (selected) return instances.find(item => item.id === selected) || null;
  return instances.length === 1 ? instances[0] : null;
}
const Selection = createContext<{ view: string; id: string | null; choices: Record<string,string> }>({view: '', id: null, choices: {}});
const BUSINESS_VIEW_KEYS = new Set(['media', 'music', 'games']);
export function serviceSelectionKey(owner: string | null, view: string): string | null {
  return owner && BUSINESS_VIEW_KEYS.has(view) ? 'nas-panel:selection:' + encodeURIComponent(owner) + ':' + view : null;
}
function savedSelection(key: string | null): string | null {
  try { return key && typeof window !== 'undefined' ? window.localStorage.getItem(key) : null; }
  catch { return null; }
}
function saveSelection(key: string | null, id: string) {
  try {
    if (key && typeof window !== 'undefined') {
      if (id) window.localStorage.setItem(key, id); else window.localStorage.removeItem(key);
    }
  } catch { /* Selection remains available in memory when storage is disabled. */ }
}


export function BusinessScope({ view, children }: { view: string; children: React.ReactNode }) {
  const root = useLive(view);
  const owner = useContext(LiveOwnerContext);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const key = serviceSelectionKey(owner, view);
  const instances: Instance[] = root?.instances || [];
  const preferred = key ? choices[key] ?? savedSelection(key) : null;
  const selected = resolveInstance(instances, preferred);
  const business = ['media', 'music', 'games'].includes(view) && CONFIG.live.mode !== 'mock';
  return <Selection.Provider value={{view, id: selected?.id || null, choices}}>
    {business && <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-slate-900/50 px-4 py-3">
      {instances.length > 0 ? <>
        <label className="flex min-w-0 items-center gap-2 text-xs text-slate-400">
          <span className="shrink-0">服务实例</span>
          <select aria-label="服务实例" value={selected?.id || ''} onChange={e => {
            if (!key) return;
            const id = e.target.value;
            setChoices(old => ({...old, [key]: id}));
            saveSelection(key, id);
          }}
            className="min-w-0 max-w-[240px] rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100">
            {(instances.length > 1 || !selected) && <option value="">请选择服务实例</option>}
            {instances.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        {selected?.url && <a href={selected.url} target="_blank" rel="noopener noreferrer" className="focus-ring text-xs text-accent">打开服务</a>}
        {!selected && <span role="status" className="text-xs text-amber-300">{preferred ? '之前选择的服务已不可用。请选择其他实例，不会自动切换。' : '请选择当前有权访问的服务实例。'}</span>}
      </> : <span className="text-xs text-slate-400">{preferred ? '之前选择的服务已不可用，当前账号没有其他可选实例。' : '还没有当前账号可用的此类服务。'}<a href="#services" className="ml-2 text-accent">服务中心</a></span>}
    </div>}
    {children}
  </Selection.Provider>;
}

export function useBusinessData(key: string) {
  const root = useLive(key);
  const selection = useContext(Selection);
  const owner = useContext(LiveOwnerContext);
  if (CONFIG.live.mode === 'mock') return root;
  if (!root?.instances) return null;
  // BusinessScope already resolved this selector; its null means no authorized
  // selection, not “pick the only remaining instance”. Other views follow
  // their own account-scoped preference (e.g. unpinned Home widgets).
  if (selection.view === key) return selection.id ? root.instances.find((item: Instance) => item.id === selection.id) ?? null : null;
  const preferenceKey = serviceSelectionKey(owner, key);
  return resolveInstance(root.instances, preferenceKey ? selection.choices[preferenceKey] ?? savedSelection(preferenceKey) : null);
}

const SERVICE_CAPABILITY_VIEW = {
  'media-grid': 'media',
  'continue-watching': 'media',
  'album-grid': 'music',
  'game-library': 'games',
  'transfer-list': 'transfers',
  'now-playing': 'music',
  'metrics': 'rest',
} as const;
export type WidgetServiceCapability = keyof typeof SERVICE_CAPABILITY_VIEW;

const WIDGET_SERVICE_BINDINGS: Record<string, WidgetServiceCapability> = {
  posters: 'media-grid', carousel: 'media-grid', continue: 'continue-watching', albums: 'album-grid', gameLibrary: 'game-library', gameHero: 'game-library', gamePick: 'game-library',
  transfer: 'transfer-list', musicLibrary: 'now-playing', musicPlayer: 'now-playing', musicQueue: 'now-playing', musicOutput: 'now-playing', restMetrics: 'metrics',
};
export const WIDGET_SOURCE_UNAVAILABLE = '所选服务不可用或无权访问';

export function widgetServiceCapability(group?: Pick<Group, 'kind' | 'widget'> & { dataKey?: unknown }): WidgetServiceCapability | null {
  if (group?.kind !== 'widget' || !group.widget || !Object.prototype.hasOwnProperty.call(WIDGET_SERVICE_BINDINGS, group.widget)) return null;
  const capability = WIDGET_SERVICE_BINDINGS[group.widget];
  const view = SERVICE_CAPABILITY_VIEW[capability];
  return (group.dataKey || view) === view ? capability : null;
}

export function canSubmitWidgetBinding(pin: string, capability: WidgetServiceCapability | null, options: Instance[]): boolean {
  return !pin || Boolean(capability && options.some(({ id }) => id === pin));
}

export function widgetServicePin(group?: Group): string {
  return widgetServiceCapability(group) && typeof group?.serviceInstanceId === 'string' ? group.serviceInstanceId : '';
}

export function widgetServiceOptions(instances: Instance[] | undefined, services: unknown, capability: WidgetServiceCapability | null): Instance[] {
  if (!capability || !Array.isArray(services)) return [];
  if (capability === 'transfer-list') {
    // A downloader remains selectable even when there is no current sample.
    return services.filter(service => typeof service?.id === 'string' && typeof service?.name === 'string'
      && (service.adapter_id === 'qbittorrent' || service.adapter_id === 'aria2')
      && Array.isArray(service.widgets) && service.widgets.includes(capability))
      .map(({ id, name, data_state }) => ({ id, name, url: '', state: data_state || 'unknown' }));
  }
  if (!Array.isArray(instances)) return [];
  // Only the current account's snapshot can supply a binding. The layout stores
  // an opaque ID, not a display name, upstream URL or grant.
  const available = new Set<string>();
  for (const service of services) {
    if (typeof service?.id === 'string' && Array.isArray(service.widgets) && service.widgets.includes(capability)
        && (capability !== 'metrics' || service.adapter_id === 'rest-http')) {
      available.add(service.id);
    }
  }
  return instances.filter(item => typeof item?.name === 'string' && available.has(item.id));
}

export function useWidgetServiceOptions(capability: WidgetServiceCapability | null): Instance[] {
  const data = useLive(capability ? SERVICE_CAPABILITY_VIEW[capability] : '');
  const services = useLive('services');
  return CONFIG.live.mode === 'mock' ? [] : widgetServiceOptions(data?.instances, services, capability);
}

export function resolveWidgetService(followed: Instance | null, options: Instance[], pin: string): Instance | null {
  // Losing access must not silently change the meaning of an explicit binding.
  return pin ? options.find(item => item.id === pin) ?? null : followed;
}

export function useBoundWidgetData(key: string, group?: Group) {
  const followed = useBusinessData(key);
  const options = useWidgetServiceOptions(widgetServiceCapability(group));
  const pin = widgetServicePin(group);
  return { data: resolveWidgetService(followed, options, pin), pinned: Boolean(pin) };
}

export const WIDGET_STATES = ['loading', 'ready', 'empty', 'stale', 'unauthorized', 'credential_required', 'error'] as const;
export type WidgetState = typeof WIDGET_STATES[number];

const WIDGET_STATE_ALIASES: Record<string, WidgetState> = {
  credentials_required: 'credential_required',
  invalid_credentials: 'unauthorized',
  auth_required: 'unauthorized',
  unreachable: 'error',
  unhealthy: 'error',
  unavailable: 'error',
  redirect: 'error',
  manifest_only: 'empty',
  partial: 'stale',
};

export function resolveWidgetState(data: Instance | null, sectionState?: unknown): WidgetState {
  const raw = typeof sectionState === 'string' && sectionState
    ? sectionState
    : data?.state;
  if (raw === 'ready') return 'ready';
  if (typeof raw === 'string' && WIDGET_STATE_ALIASES[raw]) return WIDGET_STATE_ALIASES[raw];
  if (raw === 'empty') return 'empty';
  if (!data) return 'unauthorized';
  return 'error';
}

const stateLabels: Record<string, string> = {
  pending: '正在采集数据',
  http_credentials_blocked: '面板已阻止明文凭据，请使用 HTTPS 服务端地址',
  credentials_required: '尚未配置服务凭据', invalid_credentials: '服务凭据无效',
  unreachable: '服务无法连接', unhealthy: '服务响应异常', unavailable: '数据暂不可用',
  partial: '部分数据获取失败', auth_required: '服务需要认证', unknown: '等待检测',
  redirect: '服务返回重定向', manifest_only: '当前集成尚未提供此能力',
};
export function businessEmpty(data: Instance | null, fallback: string, sectionState?: unknown) {
  if (!data) return '没有已授权或已配置的服务';
  if (data.state === 'http_credentials_blocked') return stateLabels.http_credentials_blocked;
  if (sectionState === 'ready') return fallback;
  if (typeof sectionState === 'string' && Object.prototype.hasOwnProperty.call(stateLabels, sectionState)) {
    return stateLabels[sectionState];
  }
  return Object.prototype.hasOwnProperty.call(stateLabels, data.state) ? stateLabels[data.state] : fallback;
}
const AUTH_SERVICE_STATES = new Set(['credentials_required', 'invalid_credentials', 'auth_required']);

export function serviceStatusLabel(status: unknown, dataState: unknown): string {
  if (status === 'auth' || AUTH_SERVICE_STATES.has(String(dataState || ''))) {
    return dataState === 'invalid_credentials' ? '凭据无效' : '需要凭据';
  }
  if (status === 'down') return '离线';
  if (status === 'up') return '正常';
  return '状态待确认';
}
