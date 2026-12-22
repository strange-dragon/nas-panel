import { validGroupMembers } from './service-groups';
import { WIDGET_META } from './meta';
import type { Group, Layout } from './types';

export const IMPORT_BYTES = 1024 * 1024; // Pretty-printed export; compact saves still obey the API limit.
type Obj = Record<string, unknown>;
const fail = (reason: string): never => { throw new Error(reason); };
const record = (v: unknown): v is Obj => !!v && typeof v === 'object' && !Array.isArray(v);
const only = (v: Obj, keys: string[]) => Object.keys(v).every(k => keys.includes(k));
const identifier = (v: unknown): v is string =>
  typeof v === 'string' && /^[\w-]{1,128}$/.test(v) && !Object.prototype.hasOwnProperty.call(Object.prototype, v) && v !== 'prototype';
const label = (v: unknown): v is string =>
  typeof v === 'string' && !!v.trim() && v.length <= 256 && !/[\u0000-\u001f\u007f]/.test(v);
const views = ['home', 'media', 'music', 'games'];
const zones = ['primary', 'side', 'full'];
const has = (obj: object, key: string) => Object.prototype.hasOwnProperty.call(obj, key);

export type LayoutImportPlan = { base: Layout; layout: Layout; added: number; removed: number; skipped: number };

export function planLayoutImport(raw: string, current: Layout, version: number, canPin: (g: Group) => boolean,
  canUseService: (id: string) => boolean = () => false): LayoutImportPlan {
  if (new TextEncoder().encode(raw).length > IMPORT_BYTES) fail('布局文件超过 1 MiB。');
  let v: unknown;
  try { v = JSON.parse(raw); } catch { fail('文件不是有效的 JSON。'); }
  if (!record(v) || !only(v, ['rev', 'groups', 'services']) || !Array.isArray(v.groups) || !Array.isArray(v.services)
      || v.groups.length > 256 || v.services.length > 512 || !v.services.every(record)) throw new Error('文件不是支持的面板布局。');
  if (v.rev !== undefined && (!Number.isSafeInteger(v.rev) || Number(v.rev) < 0 || Number(v.rev) > version)) fail('不支持此布局版本。');
  const ids = new Set<string>();
  const groups: Group[] = v.groups.map((item: unknown) => {
    if (!record(item) || !only(item, ['id','view','zone','name','kind','span','rows','order','widget','dataKey','action','serviceInstanceId','serviceIds'])
        || !identifier(item.id) || !label(item.name) || (typeof item.view !== 'string' || !views.includes(item.view)) || (typeof item.zone !== 'string' || !zones.includes(item.zone))
        || (item.kind !== 'widget' && item.kind !== 'services')) throw new Error('卡片包含不支持的字段、页面或类型。');
    if (ids.has(item.id)) fail('布局含重复卡片 ID。');
    ids.add(item.id);
    const g: Group = { id: item.id, name: item.name, kind: item.kind, view: item.view as string, zone: item.zone as Group['zone'] };
    if (item.widget !== undefined || item.kind === 'widget') {
      if (item.kind !== 'widget' || typeof item.widget !== 'string' || !has(WIDGET_META, item.widget)) throw new Error('布局含未知组件。');
      g.widget = item.widget;
    }
    if (item.dataKey !== undefined) {
      // An import must never reinterpret a built-in widget as a reader for unrelated snapshot data.
      if (!g.widget || item.dataKey !== WIDGET_META[g.widget as keyof typeof WIDGET_META].dataKey) fail('卡片的数据键与内置组件不匹配。');
      g.dataKey = item.dataKey;
    }
    for (const key of ['span','rows'] as const) {
      const n = item[key];
      if (n === undefined) continue;
      if (typeof n !== 'number' || !Number.isInteger(n) || n < 1 || n > 4) throw new Error('卡片尺寸无效。');
      g[key] = n;
    }
    if (item.order !== undefined) {
      if (typeof item.order !== 'number' || !Number.isSafeInteger(item.order) || Math.abs(item.order) > 1e7) throw new Error('卡片顺序无效。');
      g.order = item.order;
    }
    if (item.action !== undefined) {
      const a = item.action;
      if (!record(a) || !only(a, ['label','href']) || !label(a.label)
          || (a.href !== undefined && (typeof a.href !== 'string' || !['#home','#media','#music','#games','#settings','#services'].includes(a.href)))) throw new Error('不支持此卡片操作或外部链接。');
      g.action = { label: a.label, ...(typeof a.href === 'string' ? {href:a.href} : {}) };
    }
    if (item.serviceIds !== undefined) {
      if (g.kind !== 'services' || !validGroupMembers(item.serviceIds)) throw new Error('自选服务分组格式无效。');
      if (!item.serviceIds.every(canUseService)) throw new Error('分组内含当前账号不可用的服务。未导入任何卡片。');
      g.serviceIds = [...item.serviceIds];
    }
    if (item.serviceInstanceId !== undefined) {
      if (!identifier(item.serviceInstanceId)) throw new Error('卡片服务绑定无效。');
      g.serviceInstanceId = item.serviceInstanceId;
      if (!canPin(g)) fail('卡片绑定的服务不再可用，或当前账号未获相应权限。未导入任何卡片。');
    }
    return g;
  });
  // Legacy exported service entries contain URLs/status, not grants. Never copy them from a file.
  const layout = { rev: version, groups, services: current.services };
  if (new TextEncoder().encode(JSON.stringify(layout)).length > 256 * 1024) fail('布局超过服务器保存上限。');
  const oldIds = new Set(current.groups.map(g => g.id));
  return { base: current, layout, added: groups.filter(g => !oldIds.has(g.id)).length,
    removed: current.groups.filter(g => !ids.has(g.id)).length, skipped: v.services.length };
}
