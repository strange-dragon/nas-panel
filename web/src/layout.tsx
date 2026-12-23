import { useLayoutEffect, useMemo, useSyncExternalStore } from 'react';
import { CONFIG } from './config';
import { WIDGET_META } from './meta';
import { createLayoutSync } from './layout-sync';
import { store } from './store';
import { validGroupMembers } from './service-groups';
import { widgetServiceCapability, widgetServiceOptions } from './business-data';
import { planLayoutImport, type LayoutImportPlan } from './layout-transfer';
import type { Group, Service, Layout } from './types';

const LS_KEY = 'nas-panel:layout:v1';
// 出厂布局版本；升级逻辑必须同时适用于本地草稿、缓存与服务端布局。
const CONFIG_REV = 6;

/* ---- 尺寸 = 行 × 列，两个维度都是 1~4 --------------------------------
   列（span）：一行 4 轨，占 1/2/3/4 轨
   行（rows）：占 1/2/3/4 行，高度 = 行数 × 300 + 行间距 ×（行数−1）
   常用规格 —— 1×1 数字块 / 1×2 半行 / 1×4 通栏一条
              2×1 窄高（播放队列）/ 2×2 方形（专辑）/ 2×4 通栏双行（海报带）
              4×1 超窄高（歌单）/ 4×4 整屏主视觉（海报墙）
   老配置里写的 span:'half' 仍然认，等价于 2；侧列是一条窄栏，永远 1 轨。      */
const clampSpan = (n) => Math.max(1, Math.min(4, Math.round(n)));
const spanOf = (g) => {
  if (!g) return 4;
  if (g.span === 'half') return 2;
  if (g.span === 'full' || g.span === 'wide') return 4;
  if (typeof g.span === 'number' && isFinite(g.span)) return clampSpan(g.span);
  return g.zone === 'side' ? 1 : 4;      // 没写就按区域给个默认
};
const rowsOf = (g) => {
  if (!g) return 1;
  if (typeof g.rows === 'number' && isFinite(g.rows)) return clampSpan(g.rows);
  return 1;                              // 没写就是一行高，跟老布局完全一致
};
// 4 轨网格：手机上 1 列，平板 2 列，桌面 4 列；跨度在各档位自动收窄，不会溢出
const SPAN_CLS = {
  1: 'sm:col-span-1 lg:col-span-1',
  2: 'sm:col-span-2 lg:col-span-2',
  3: 'sm:col-span-2 lg:col-span-3',
  4: 'sm:col-span-2 lg:col-span-4',
};
// 行跨度只在桌面多栏网格里生效；手机单列按内容长，写了也没用
const ROWS_CLS = { 1: '', 2: 'nas-r2', 3: 'nas-r3', 4: 'nas-r4' };

/* ---- 内容容量：一张卡最大能撑几轨，由「它有多少东西可展示」决定 ----------
   WIDGET_META[type].spanMax 声明这个上限（只有一条输出设备就是 1 轨，
   两张曲线加一栏占用的资源监控 3 轨就到头）。用户在界面里设得再宽，
   落地时也按 spanMax 裁剪，多出来的轨位由后面排队的卡片自动补上
   —— 4 轨网格的顺序流会自然把它们往前顶，不需要 dense 打乱阅读顺序。 */
const spanMaxOf = (g) => {
  if (!g) return 4;
  if (g.zone === 'side') return 1;                 // 侧列是一条窄栏
  // 渲染期才调用，此时 WIDGET_META 已定义（模块初始化早于它，不能在这里读常量）
  const m = (typeof WIDGET_META !== 'undefined' && WIDGET_META[g.widget]) || null;
  const cap = m && Number(m.spanMax);
  return cap ? Math.max(1, Math.min(4, Math.round(cap))) : 4;
};
// 真正用于排版/命中的跨度：用户想要的 ∩ 内容撑得住的
const spanCapped = (g) => Math.min(spanOf(g), spanMaxOf(g));

/* ---- 行容量：一张卡最高能撑几行，同样由「有多少东西可展示」决定 ----------
   WIDGET_META[type].rowsMax 声明上限（一条输出设备永远 1 行；海报墙能铺 4 行）。
   和列一样，超出的行数落地时被裁掉，不会出现「拉高两行只放了一个数字」。 */
const rowsMaxOf = (g) => {
  if (!g) return 4;
  const m = (typeof WIDGET_META !== 'undefined' && WIDGET_META[g.widget]) || null;
  const cap = m && Number(m.rowsMax);
  return cap ? Math.max(1, Math.min(4, Math.round(cap))) : 1;
};
const rowsCapped = (g) => Math.min(rowsOf(g), rowsMaxOf(g));

/* ---- 自动补位（compaction）-----------------------------------------------
   CSS Grid 顺序流的游标只前进：一张 3 轨卡后面跟 4 轨卡时，4 轨卡放不下
   剩余的 1 轨就整行跳走，留下空洞；后面哪怕有 1 轨卡也不会回头填。
   （grid-auto-flow:dense 虽能回填，但视觉序 ≠ DOM 序，拖拽落点与 Tab 导航会错位。）

   这里用 react-grid-layout 的思路：在渲染前把同一 view+zone 的卡做 first-fit
   装箱 —— 逐卡扫描第一个放得下的 (行,列)，再按位置重排数组。
   输出即渲染顺序，DOM 序始终 = 视觉序，拖拽落点、键盘导航全部自洽。
   幂等：对已经紧凑的序列再 compact，结果不变。                              */
const compactGroups = (all) => {
  const buckets = new Map();
  all.forEach((g) => {
    const key = (g.view || 'home') + '|' + (g.zone || 'primary');
    if (!buckets.has(key)) buckets.set(key, []);
    buckets.get(key).push(g);
  });
  const out = [];
  buckets.forEach((list, key) => {
    const zone = key.split('|')[1];
    // 侧列是单轨，没有横向空洞可填；单张卡也无需装箱
    if (zone === 'side' || list.length < 2) { out.push(...list); return; }
    const grid = [];                      // grid[row][col] = groupId
    const pos = new Map();
    const free = (r, c, span, rows) => {
      if (c + span > 4) return false;
      for (let rr = r; rr < r + rows; rr++)
        for (let cc = c; cc < c + span; cc++)
          if (grid[rr] && grid[rr][cc]) return false;
      return true;
    };
    const mark = (r, c, span, rows, id) => {
      for (let rr = r; rr < r + rows; rr++) {
        if (!grid[rr]) grid[rr] = [null, null, null, null];
        for (let cc = c; cc < c + span; cc++) grid[rr][cc] = id;
      }
    };
    list.forEach((g) => {
      const span = Math.max(1, Math.min(4, spanCapped(g)));
      const rows = Math.max(1, Math.min(4, rowsCapped(g)));
      let spot = null;
      for (let r = 0; !spot && r < 64; r++)
        for (let c = 0; c + span <= 4; c++)
          if (free(r, c, span, rows)) { spot = { r, c }; break; }
      if (!spot) spot = { r: 0, c: 0 };  // 兜底：理论上不会发生
      mark(spot.r, spot.c, span, rows, g.id);
      pos.set(g.id, spot);
    });
    list.sort((a, b) => {
      const pa = pos.get(a.id), pb = pos.get(b.id);
      return pa.r - pb.r || pa.c - pb.c;
    });
    out.push(...list);
  });
  return out;
};

const DEFAULT_LAYOUT: Layout = {
  rev: CONFIG_REV,
  groups: CONFIG.groups.filter(g => g.widget !== 'musicOutput' || CONFIG.live.mode === 'mock').map((g, i) => ({ ...g, span: spanOf(g), rows: rowsOf(g), order: g.order ?? i * 100 })),
  services: CONFIG.live.mode === 'mock' ? CONFIG.services.map((s) => ({ ...s })) : [],
};

const newId = (prefix) => `${prefix}-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

const loadLayout = (userId = 'anonymous') => {
  const storageKey = LS_KEY + ':' + userId;
  try {
    const raw = localStorage.getItem(storageKey);
    if (!raw) return DEFAULT_LAYOUT;
    const j = JSON.parse(raw);
    if (!j || !Array.isArray(j.groups) || !Array.isArray(j.services)) return DEFAULT_LAYOUT;
    return normalizeLayout(j);
  } catch (e) {
    return DEFAULT_LAYOUT;
  }
};

// v5 shipped both before and after the clock was added. A missing v5 clock
// cannot be distinguished from an intentional deletion; offer explicit restore.
function homeClock(layout: Layout) {
  return layout.groups.some(g => g.kind === 'widget' && g.widget === 'localClock' && (g.view || 'home') === 'home');
}
export function withDefaultClock(layout: Layout): Layout {
  if (layout.groups.length >= 256 || homeClock(layout)) return layout;
  const template = DEFAULT_LAYOUT.groups.find(g => g.id === 'clock')!;
  const ids = new Set(layout.groups.map(g => g.id));
  let id = template.id;
  for (let n = 1; ids.has(id); ++n) id = 'clock-' + n;
  const orders = layout.groups.filter(g => (g.view || 'home') === 'home' && g.zone === template.zone)
    .map(g => typeof g.order === 'number' && Number.isSafeInteger(g.order) ? g.order : 0);
  const candidate = {...layout, groups:[...layout.groups, {...template, id, order:Math.min(1e7, Math.max(0, ...orders) + 1)}]};
  return new TextEncoder().encode(JSON.stringify(candidate)).length <= 256 * 1024 ? candidate : layout;
}
export function normalizeLayout(layout: Layout): Layout {
  const normalized = {
    ...layout, rev: CONFIG_REV,
    groups: layout.groups.map(g => ({ ...g, span: spanOf(g), rows: rowsOf(g) })),
  };
  return Number.isInteger(layout.rev) && layout.rev < 5 && layout.rev >= 0 && layout.groups.length > 0
    ? withDefaultClock(normalized) : normalized;
}

function storage(kind: 'localStorage' | 'sessionStorage') {
  try { return window[kind]; } catch { return undefined; }
}

function compactLayout(layout: Layout) {
  return compactGroups([...layout.groups].sort((a, b) => (a.order ?? 0) - (b.order ?? 0)));
}

// Shared by the transient keyboard/controller preview and the eventual saved move.
function applyGroupPlacement(layout: Layout, id: string, zone: Group['zone'], index: number): Layout {
  const ordered = compactLayout(layout);
  const cur = ordered.find((g) => g.id === id);
  if (!cur) return layout;
  const view = cur.view || 'home';
  const siblings = ordered.filter((g) => (g.view || 'home') === view && g.zone === zone && g.id !== id);
  const at = Math.max(0, Math.min(index, siblings.length));
  const order = new Map([...siblings.slice(0, at), cur, ...siblings.slice(at)].map((g, i) => [g.id, i * 100]));
  // Keep the existing side-rail width cap when placing into another zone.
  const fromRail = zone !== 'side' && cur.zone === 'side' && spanOf(cur) < 2;
  const unchanged = cur.zone === zone && siblings.every((g) => order.get(g.id) === g.order);
  if (unchanged && !fromRail) return layout;
  return {
    ...layout,
    groups: layout.groups.map((g) => order.has(g.id)
      ? { ...g, order: order.get(g.id), zone: g.id === id ? zone : g.zone,
          span: g.id === id && fromRail ? Math.min(2, spanMaxOf(cur)) : spanOf(g) }
      : g),
  };
}

function useLayout(userId: string, enabled = true) {
  const storageKey = LS_KEY + ':' + userId;
  const endpoint = CONFIG.live.layoutEndpoint || '';
  const controller = useMemo(() => createLayoutSync({
    account: userId, endpoint, storageKey,
    fallback: loadLayout(userId), normalize: normalizeLayout,
    shared: storage('localStorage'), tab: storage('sessionStorage'),
    events: typeof window === 'undefined' ? undefined : window,
  }), [userId, storageKey, endpoint]);
  const sync = useSyncExternalStore(controller.subscribe, controller.get, controller.get);
  const { layout } = sync;
  const persist = controller.change;
  useLayoutEffect(() => {
    if (!enabled) return;
    controller.start();
    return controller.stop;
  }, [controller, enabled]);

  const api = useMemo(() => {
    // 紧凑排列：小卡回填大卡留下的轨位空洞。DOM 序 = 视觉序，拖拽落点自洽。
    const groups = compactLayout(layout);
    const services = layout.services;

    const addGroup = ({ name, zone, widget, dataKey, view, span, rows, serviceInstanceId = '' }) => persist(current => {
      const sib = current.groups.filter((g) => g.view === view && g.zone === zone);
      const order = sib.length ? Math.max(...sib.map((g) => g.order ?? 0)) + 100 : 0;
      const group: Group = { id: newId('g'), name, zone, view, kind: 'widget', widget, dataKey, order,
        span: clampSpan(span || (zone === 'side' ? 1 : 4)), rows: clampSpan(rows || 1),
        ...(serviceInstanceId ? { serviceInstanceId } : {}) };
      return { ...current, groups: [...current.groups, group] };
    });

    const clockMissing = !homeClock(layout);
    const clockFits = clockMissing && withDefaultClock(layout) !== layout;
    const restoreClock = () => persist(withDefaultClock);

    const removeGroup = (id) => persist(current => ({ ...current, groups: current.groups.filter((g) => g.id !== id) }));

    const patchGroup = (id, patch) => persist(current => ({
      ...current, groups: current.groups.map((g) => (g.id === id ? { ...g, ...patch } : g)),
    }));

    const previewPlaceGroup = (id, zone, index) => compactLayout(applyGroupPlacement(layout, id, zone, index));
    // Drag, confirmed carry and edit-bar moves all save via the versioned layout controller.
    const placeGroup = (id, zone, index) => {
      const current = controller.get().layout;
      const next = applyGroupPlacement(current, id, zone, index);
      if (next === current) return false;
      persist(() => next);
      return true;
    };

    // 某张卡在页面里的位置，手柄搬运用它判断边界
    const info = (id, ordered = groups) => {
      const cur = ordered.find((g) => g.id === id);
      if (!cur) return null;
      const v = cur.view || 'home';
      const sib = ordered.filter((g) => (g.view || 'home') === v && g.zone === cur.zone);
      return { zone: cur.zone, index: sib.findIndex((g) => g.id === id), total: sib.length, view: v };
    };

    const countIn = (zone, view, ordered = groups) =>
      ordered.filter((g) => (g.view || 'home') === view && g.zone === zone).length;

    // 同区上下换序：等价于「移到相邻位」
    const moveGroup = (id, dir) => {
      const p = info(id);
      if (!p) return;
      const j = p.index + dir;
      if (j < 0 || j >= p.total) return;
      placeGroup(id, p.zone, j);
    };

    const addService = ({ group, name, icon, url }) => persist(current => ({
      ...current, services: [...current.services, { id: newId('s'), group, name, icon, url, status: 'up' }],
    }));

    const removeService = (id) => persist(current => ({
      ...current, services: current.services.filter((s) => s.id !== id),
    }));

    const missingServiceGroups = (view: string) => DEFAULT_LAYOUT.groups.filter(g => g.kind === 'services'
      && g.view === view && !layout.groups.some(item => item.id === g.id));
    const restoreServiceGroup = (id: string, view: string) => persist(current => {
      const template = DEFAULT_LAYOUT.groups.find(g => g.kind === 'services' && g.id === id && g.view === view);
      return template && !current.groups.some(g => g.id === template.id)
        ? { ...current, groups: [...current.groups, { ...template }] } : current;
    });

    const canUseService = (id: string) => {
      const available = store.owner === userId ? store.get('services') ?? (CONFIG.live.mode === 'mock' ? CONFIG.services : []) : [];
      return Array.isArray(available) && available.some(s => s.id === id);
    };
    const addServiceGroup = (name: string, view: string, zone: Group['zone'], ids: string[]) => {
      if (!name.trim() || name.length > 100 || !validGroupMembers(ids) || !ids.every(canUseService)
          || controller.get().layout.groups.length >= 256) return false;
      persist(current => {
        const order = current.groups.filter(g => g.view === view && g.zone === zone).reduce((max,g)=>Math.max(max,g.order ?? 0),-100)+100;
        return {...current, groups:[...current.groups, {id:newId('g'),name:name.trim(),view,zone,kind:'services',
          order, span:zone === 'side' ? 1 : 2, rows:1, serviceIds:[...ids]}]};
      });
      return true;
    };
    const canImportPin = (group: Group) => {
      if (store.owner !== userId || !group.widget) return false;
      const cap = widgetServiceCapability(group);
      const key = WIDGET_META[group.widget as keyof typeof WIDGET_META]?.dataKey;
      return !!key && widgetServiceOptions(store.get(key)?.instances, store.get('services'), cap)
        .some(item => item.id === group.serviceInstanceId);
    };
    const previewImport = (raw: string) => planLayoutImport(raw, controller.get().layout, CONFIG_REV, canImportPin, canUseService);
    const applyImport = (plan: LayoutImportPlan) => {
      const live = controller.get();
      if (!['ready','local'].includes(live.phase) || live.layout !== plan.base) throw new Error('当前布局已变动或尚未同步，请重新预览。');
      if (!plan.layout.groups.every(g => (!g.serviceInstanceId || canImportPin(g)) && (g.serviceIds === undefined || g.serviceIds.every(canUseService)))) throw new Error('服务权限已变动，请重新预览。');
      persist(() => plan.layout);
    };

    const reset = () => persist(() => DEFAULT_LAYOUT);
    const isDefault = JSON.stringify(layout.groups) === JSON.stringify(DEFAULT_LAYOUT.groups)
      && JSON.stringify(layout.services) === JSON.stringify(DEFAULT_LAYOUT.services);
    const exportJSON = () => JSON.stringify(controller.get().layout, null, 2);

    return {
      groups, services, addGroup, clockMissing, clockFits, restoreClock, removeGroup, patchGroup, moveGroup,
      placeGroup, previewPlaceGroup, info, countIn,
      addService, removeService, reset, exportJSON, isDefault, previewImport, applyImport, missingServiceGroups, restoreServiceGroup, addServiceGroup,
      sync, retrySync: controller.retry, loadServerLayout: controller.readServer,
    };
  }, [controller, layout, persist, sync, userId]);

  return api;
}

export {
  LS_KEY, CONFIG_REV, clampSpan, spanOf, rowsOf, SPAN_CLS, ROWS_CLS,
  spanMaxOf, spanCapped, rowsMaxOf, rowsCapped, compactGroups,
  DEFAULT_LAYOUT, newId, loadLayout, useLayout, applyGroupPlacement,
};
