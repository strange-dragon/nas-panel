import React, { useState, useEffect, useId, useLayoutEffect, useRef, useMemo, memo } from 'react';
import { CONFIG } from './config';
import { useLive, useLiveStatus } from './store';
import { ServiceGroupPicker } from './service-group-picker';
import { WIDGET_META, ICON_PICKER, ZONES } from './meta';
import { spanCapped, rowsCapped, spanMaxOf, rowsMaxOf, spanOf, rowsOf, SPAN_CLS, ROWS_CLS } from './layout';
import { Icon, Panel, Tile, GroupHead, Empty } from './primitives';
import { usePanel, useSort } from './sort';
import { INPUT_MODE_LABEL, INPUT_MODE_ICON, setInputMode, useInputMode } from './input';
import { WIDGETS } from './widgets';
import {
  BusinessScope, WIDGET_SOURCE_UNAVAILABLE, canSubmitWidgetBinding, widgetServicePin, widgetServiceCapability, useWidgetServiceOptions,
  type WidgetServiceCapability,
} from './business-data';
import type { Group } from './types';

const Brand = () => (
  <span className="flex min-w-0 items-center gap-3">
    <svg aria-hidden="true" width="32" height="32" viewBox="0 0 32 32" className="shrink-0 text-accent">
      <rect width="32" height="32" rx="8" fill="currentColor" />
      <path d="M7 10h18M7 16h12M7 22h18" stroke="#101417" strokeWidth="3" />
      <circle cx="24" cy="16" r="2" fill="#101417" />
    </svg>
    <span className="truncate text-base font-semibold tracking-tight text-slate-100">{CONFIG.meta.name}</span>
  </span>
);

const Sidebar = ({ view, onView, onSearch, mode, onEdit, editing, inputMode, onHelp, user, onLogout }) => (
  <aside className="scroll-thin relative z-10 hidden w-56 shrink-0 flex-col overflow-y-auto border-r border-slate-800 px-4 py-6 lg:flex">
    <div className="flex items-center gap-2 px-2">
      <Brand />
      {mode === 'mock' && <span className="text-xs text-amber-300">演示</span>}
    </div>
    <button type="button" onClick={onSearch} aria-label="搜索服务" aria-haspopup="dialog" aria-keyshortcuts="Control+K Meta+K"
      className="focus-ring mt-8 flex h-10 shrink-0 items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 text-[13px] text-slate-400 transition-colors hover:bg-slate-800">
      <Icon name="search" className="h-4 w-4" />
      搜索服务
      <kbd className="ml-auto text-xs text-slate-500">{typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘ K' : 'Ctrl K'}</kbd>
    </button>
    <nav aria-label="主导航" className="my-6 space-y-1">
      {CONFIG.nav.map((n) => {
        const on = n.id === view;
        const heading = n.id === 'home' ? '工作区' : n.id === 'services' ? '管理' : null;
        return (
          <React.Fragment key={n.id}>
            {heading && <div className={'pb-1 pl-2 text-xs text-slate-500 ' + (n.id === 'home' ? '' : 'pt-6')}>{heading}</div>}
            <button type="button" onClick={() => onView(n.id)} aria-current={on ? 'page' : undefined}
              className={`nas-nav-item focus-ring relative flex h-11 w-full items-center gap-3 rounded-lg pl-4 pr-3 text-left text-sm transition-colors
                ${on ? 'bg-accent/10 font-medium text-accent' : 'text-slate-300 hover:bg-slate-800/60 hover:text-slate-100'}`}>
              <Icon name={n.icon} className="h-[18px] w-[18px]" />
              <span className="truncate">{n.name}</span>
            </button>
          </React.Fragment>
        );
      })}
    </nav>
    {onEdit && <button type="button" onClick={onEdit} aria-pressed={editing}
      className={`focus-ring mb-4 flex min-h-10 items-center gap-3 rounded-lg px-4 text-[13px] transition-colors
        ${editing ? 'accent-soft text-accent' : 'text-slate-400 hover:bg-slate-800/60 hover:text-slate-100'}`}>
      <Icon name={editing ? 'check' : 'edit'} className="h-4 w-4" />
      <span>{editing ? '退出编辑' : '编辑面板'}</span>
    </button>}

    <div className="mt-auto border-t border-slate-800 pt-3">
      <button type="button" onClick={onHelp} title="操作方式与快捷键"
        className="focus-ring mb-1 flex w-full items-center gap-2 rounded-xl px-3 py-2 text-[11px] text-slate-500 transition-colors hover:bg-slate-800/40 hover:text-slate-300">
        <Icon name={INPUT_MODE_ICON[inputMode] || 'mouse'} className="h-3.5 w-3.5" />
        <span>{INPUT_MODE_LABEL[inputMode] || '鼠标'}</span>
        <kbd className="ml-auto rounded border border-slate-700 px-1 font-mono text-[10px] text-slate-600">?</kbd>
      </button>
      <div className="flex items-center gap-2 rounded-xl px-2 py-2">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-accent/15 font-mono text-[12px] text-accent">
          {(user?.name || user?.username || '?').slice(0, 1).toUpperCase()}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[12px] text-slate-300">{user?.name || user?.username}</span>
          <span className="block text-xs text-slate-500">{user?.role === 'admin' ? '管理员' : '家庭成员'}</span>
        </span>
        <button type="button" onClick={() => { void onLogout().catch((error) => window.alert(error.message)); }} title="退出登录" aria-label="退出登录"
          className="focus-ring shrink-0 rounded-lg px-2 py-1.5 text-[11px] text-slate-500 transition-colors hover:bg-slate-800 hover:text-slate-200">
          退出
        </button>
      </div>
    </div>
  </aside>
);

const MobileHeader = ({ onSearch, mode, onEdit, editing, user, onView, view }) => (
  <header className="z-20 flex shrink-0 items-center gap-2 border-b border-slate-800 bg-slate-950 px-4 py-2 lg:hidden">
    <Brand />
    {mode === 'mock' && <span className="text-xs text-amber-300">演示</span>}
    <div className="ml-auto flex items-center gap-2">
      {onEdit && <button type="button" onClick={onEdit} aria-label={editing ? '退出编辑' : '编辑面板'}
        className={`focus-ring grid h-10 w-10 place-items-center rounded-lg transition-colors ${
          editing ? 'border-accent/50 bg-accent/10 text-accent' : 'border-slate-800 text-slate-400'}`}>
        <Icon name={editing ? 'check' : 'edit'} className="h-4 w-4" />
      </button>}
      <button type="button" onClick={onSearch} aria-label="搜索服务" aria-haspopup="dialog"
        className="focus-ring grid h-10 w-10 place-items-center rounded-lg text-slate-300">
        <Icon name="search" className="h-4 w-4" />
      </button>
      <button type="button" onClick={() => onView('settings')} aria-label={'系统设置：' + (user?.name || user?.username || '')}
        aria-current={view === 'settings' ? 'page' : undefined}
        className={'focus-ring grid h-9 w-9 place-items-center rounded-full border text-sm ' + (view === 'settings' ? 'border-accent text-accent' : 'border-slate-800 text-slate-300')}>
        {(user?.name || user?.username || '?').slice(0, 1).toUpperCase()}
      </button>
    </div>
  </header>
);

const BottomNav = ({ view, onView }) => (
  <nav aria-label="主导航" className="relative z-20 shrink-0 border-t border-slate-800/80 bg-slate-950 pb-[env(safe-area-inset-bottom)] lg:hidden">
    <ul className="grid grid-cols-5">
      {CONFIG.nav.filter(n => n.id !== 'settings').map((n) => {
        const on = n.id === view;
        return (
          <li key={n.id}>
            <button type="button" onClick={() => onView(n.id)} aria-current={on ? 'page' : undefined}
              className="nas-tab focus-ring relative flex w-full flex-col items-center gap-1 py-2 text-xs">
              <Icon name={n.icon} className={`h-5 w-5 ${on ? 'text-accent' : 'text-slate-500'}`} strokeWidth={1.9} />
              <span className={on ? 'text-slate-200' : 'text-slate-500'}>{n.name}</span>
            </button>
          </li>
        );
      })}
    </ul>
  </nav>
);

const CommandPalette = ({ open, onClose, onView }) => {
  const [q, setQ] = useState('');
  const [idx, setIdx] = useState(0);
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const listId = useId();
  const liveServices = useLive('services');
  const results = useMemo(() => {
    if (!open) return [];
    const kw = q.trim().toLowerCase();
    const svc = (liveServices || (CONFIG.live.mode === 'mock' ? CONFIG.services : []))
      .filter(s => s.url && (!kw || s.name.toLowerCase().includes(kw) || s.adapter_id?.toLowerCase().includes(kw)))
      .map(s => ({ id: 'service-' + s.id, label: s.name, sub: s.url, icon: s.icon, url: s.url }));
    const pages = CONFIG.nav.filter(n => !kw || n.name.includes(kw))
      .map(n => ({ id: n.id, label: n.name, sub: '切换页面', icon: n.icon, url: '' }));
    return [...pages, ...svc].slice(0, 12);
  }, [q, liveServices, open]);
  const selected = Math.max(0, Math.min(idx, results.length - 1));
  useLayoutEffect(() => {
    if (!open) return;
    const node = dialog.current;
    const previous = document.activeElement;
    setQ('');
    setIdx(0);
    node.showModal();
    input.current?.focus({ preventScroll: true });
    return () => {
      node.close();
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, [open]);
  useLayoutEffect(() => {
    list.current?.children[selected]?.scrollIntoView({ block: 'nearest' });
  }, [selected, q, open]);
  if (!open) return null;
  const run = (r: typeof results[number]) => {
    if (!r) return;
    if (r.url) window.open(r.url, '_blank', 'noopener,noreferrer');
    else onView(r.id);
    onClose();
  };
  return (
    <dialog ref={dialog} role="dialog" aria-modal="true" aria-label="搜索服务"
      onCancel={e => { e.preventDefault(); onClose(); }}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing || e.keyCode === 229) { e.stopPropagation(); return; }
        if (e.key === 'Escape') { e.preventDefault(); onClose(); }
        if (!e.ctrlKey && !e.metaKey) e.stopPropagation();
      }}
      className="fade fixed inset-0 m-auto mt-[10dvh] w-[min(calc(100%-2rem),32rem)] overflow-hidden rounded-2xl border border-slate-700 bg-slate-900 text-slate-100 shadow-2xl backdrop:bg-black/60">
      <div className="flex items-center gap-3 border-b border-slate-800 px-4">
        <Icon name="search" className="h-4 w-4 text-slate-400" />
        <input ref={input} role="combobox" aria-label="搜索服务或页面" aria-controls={listId}
          aria-expanded="true" aria-autocomplete="list" autoComplete="off"
          aria-activedescendant={results.length ? listId + '-' + selected : undefined}
          value={q} onChange={e => { setQ(e.target.value); setIdx(0); }}
          onKeyDown={e => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
              e.preventDefault();
              setIdx(Math.max(0, Math.min(results.length - 1, selected + (e.key === 'ArrowDown' ? 1 : -1))));
            }
            if (e.key === 'Enter') { e.preventDefault(); run(results[selected]); }
          }}
          placeholder="搜索服务或页面…"
          className="h-14 min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-slate-500" />
        <button type="button" onClick={onClose} aria-label="关闭搜索" className="focus-ring grid h-9 w-9 place-items-center rounded-lg text-slate-400 hover:bg-slate-800">
          <Icon name="x" className="h-4 w-4" />
        </button>
      </div>
      <ul id={listId} ref={list} role="listbox" aria-label="搜索结果" className="scroll-thin max-h-[min(58dvh,26rem)] overflow-y-auto p-2">
        {results.map((r, i) => (
          <li key={r.id} id={listId + '-' + i} role="option" aria-selected={i === selected}
            onPointerMove={() => setIdx(i)} onMouseDown={e => e.preventDefault()} onClick={() => run(r)}
            className={'flex cursor-pointer items-center gap-3 rounded-lg px-3 py-3 text-sm ' + (i === selected ? 'bg-slate-800 text-accent' : 'text-slate-300')}>
            <Icon name={r.icon} className="h-4 w-4 shrink-0" />
            <span className="min-w-0 flex-1 truncate">{r.label}</span>
            <span className="max-w-[45%] truncate text-xs text-slate-500">{r.sub}</span>
            <Icon name={r.url ? 'external' : 'chevronRight'} className="h-4 w-4 shrink-0" />
          </li>
        ))}
      </ul>
      {!results.length && <p role="status" className="px-4 pb-6 pt-2 text-center text-sm text-slate-400">没有匹配的服务或页面</p>}
    </dialog>
  );
};

const EditIconBtn = ({ icon, label, onClick, disabled = false, danger = false }: { icon: string; label: string; onClick: React.MouseEventHandler<HTMLButtonElement>; disabled?: boolean; danger?: boolean }) => (
  <button type="button" title={label} aria-label={label} onClick={onClick} disabled={disabled}
    className={`focus-ring grid h-9 min-w-0 place-items-center rounded-lg transition-colors
      ${disabled ? 'cursor-not-allowed text-slate-700' : danger
        ? 'text-slate-400 hover:bg-rose-500/10 hover:text-rose-400'
        : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'}`}>
    <Icon name={icon} className="h-4 w-4" />
  </button>
);

// 9 种合法规格：行×列。禁止出现 2×3 / 3×2 / 4×3 这类「看着能选、其实规格表没有」的组合。
// 布局从上到下按 4 行 → 2 行 → 1 行，每行按列排；空格用占位撑住网格。
const SIZE_GRID = [
  [[4, 1], null, null, [4, 4]],
  [[2, 1], [2, 2], null, [2, 4]],
  [[1, 1], [1, 2], [1, 3], [1, 4]],
];
const SizePicker = ({ span = 1, rows = 1, spanMax = 4, rowsMax = 4, onChange }) => (
  <div role="group" aria-label="卡片尺寸"
    className="flex min-w-0 max-w-full flex-wrap items-center gap-1 rounded-lg bg-slate-950/60 p-1">
    {SIZE_GRID.flat().map(size => {
      if (!size) return null;
      const [r, c] = size;
      if (r > rowsMax || c > spanMax) return null;
      const on = r === rows && c === span;
      return (
        <button key={`${r}-${c}`} type="button" onClick={() => onChange({ rows: r, span: c })}
          aria-pressed={on} title={`${r} 行 × ${c} 轨`} aria-label={`${r} 行 ${c} 轨`}
          className={`focus-ring grid h-8 min-w-9 place-items-center rounded px-1 text-xs tabular-nums transition-colors ${
            on ? 'bg-slate-700 font-semibold text-slate-100 underline decoration-accent underline-offset-4'
              : 'text-slate-400 hover:bg-slate-800 hover:text-slate-100'}`}>
          {r}×{c}
        </button>
      );
    })}
  </div>
);

const WidgetSourceEditor = ({ group, capability }: { group: Group; capability: WidgetServiceCapability }) => {
  const panel = usePanel();
  const options = useWidgetServiceOptions(capability);
  const pin = widgetServicePin(group);
  const missing = Boolean(pin && !options.some(item => item.id === pin));
  return (
    <label className="flex min-w-0 basis-full flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
      <span>来源</span>
      <select aria-label={`来源：${group.name}`} value={missing ? '__missing__' : pin}
        disabled={!pin && options.length === 0}
        onKeyDown={(event) => {
          if (event.key.startsWith('Arrow') || ['Home', 'End', 'PageUp', 'PageDown', 'Enter', ' '].includes(event.key)) event.stopPropagation();
        }}
        onChange={(event) => {
          const id = event.currentTarget.value;
          if (id === '' || options.some(item => item.id === id)) {
            panel.patchGroup(group.id, { serviceInstanceId: id || undefined });
          }
        }}
        className="focus-ring min-w-0 max-w-full truncate rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200">
        <option value="">{capability === 'transfer-list' ? '自动（汇总下载实例）' : '自动（跟随页面或默认实例）'}</option>
        {missing && <option value="__missing__" disabled>{WIDGET_SOURCE_UNAVAILABLE}</option>}
        {options.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
    </label>
  );
};

const GroupEditBar = ({ group, index, total }) => {
  const panel = usePanel();
  const rail = group.zone === 'side';       // 窄栏宽度固定 1 轨，但可以往下拉高
  const capC = spanMaxOf(group);            // 内容撑得住的最大轨数
  const capR = rowsMaxOf(group);            // 内容撑得住的最大行数
  const wantC = spanOf(group), wantR = rowsOf(group);
  const shownC = Math.min(wantC, capC), shownR = Math.min(wantR, capR);
  const clipped = wantC > capC || wantR > capR;
  const widgetCapability = widgetServiceCapability(group);
  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 px-3 py-2">
      <span className="flex min-w-0 flex-auto flex-wrap items-center gap-1 text-xs text-slate-400">
        <span className="truncate">{WIDGET_META[group.widget]?.label || (group.kind === 'services' ? '服务分组' : group.name)}</span>
        {rail && <span className="shrink-0 text-slate-600">· 窄栏</span>}
        {clipped && (
          <span className="shrink-0 rounded bg-amber-500/10 px-1 text-amber-500/80" title="超出的行列已让给后面的卡片">
            内容上限 {capR}×{capC}
          </span>
        )}
      </span>
      <div className="ml-auto grid w-36 max-w-full grid-cols-4 items-center">
        <EditIconBtn icon="edit" label="重命名"
          onClick={(event) => panel.openRename(group, event.currentTarget)} />
        <EditIconBtn icon="arrowUp" label="上移" disabled={index === 0} onClick={() => panel.moveGroup(group.id, -1)} />
        <EditIconBtn icon="arrowDown" label="下移" disabled={index === total - 1} onClick={() => panel.moveGroup(group.id, 1)} />
        <EditIconBtn icon="trash" label="删除卡片" danger onClick={() => panel.removeGroup(group.id)} />
      </div>
      <SizePicker span={rail ? 1 : shownC} rows={shownR} spanMax={rail ? 1 : capC} rowsMax={capR}
        onChange={({ span, rows }) => panel.patchGroup(group.id, rail ? { rows } : { span, rows })} />
      {CONFIG.live.mode !== 'mock' && widgetCapability && <WidgetSourceEditor group={group} capability={widgetCapability} />}
    </div>
  );
};

const AddCardTile = ({ zone, label = '添加卡片', span }: { zone: string; label?: string; span?: string }) => {
  const panel = usePanel();
  return (
    <button type="button" onClick={(event) => panel.openAdd(zone, event.currentTarget)}
      className={`focus-ring flex w-full items-center justify-center gap-2 rounded-2xl border border-dashed border-slate-700/70 px-4 py-6 text-[13px] text-slate-500 transition-colors hover:border-accent/50 hover:bg-slate-900/50 hover:text-slate-200 ${span === 'full' ? 'sm:col-span-2 lg:col-span-4' : ''}`}>
      <Icon name="plus" className="h-4 w-4" />{label}
    </button>
  );
};

const TINTS = {
  indigo: 'bg-gradient-to-br from-indigo-950/55 via-slate-900/10 to-transparent',
  amber:  'bg-gradient-to-b from-amber-950/38 to-[#1a1110]/55 ring-1 ring-inset ring-amber-900/30',
  purple: 'bg-gradient-to-br from-purple-950/35 to-transparent',
};

const Group = ({ group, index, total }) => {
  const panel = usePanel();
  const editing = !!(panel && panel.edit);
  const Comp = WIDGETS[group.kind === 'services' ? 'services' : group.widget];
  if (!Comp) {
    return (
      <Panel className="p-4">
        <GroupHead title={group.name} />
        <Empty title="未注册的 widget" desc={`配置里引用了 ${group.widget}，但 WIDGETS 里没有这个类型。`} hint={`NAS.registerWidget('${group.widget}', Comp)`} />
      </Panel>
    );
  }
  // 视觉型 widget 自带整块排版（状态条、轮播、播放器、大图 Hero），不套标题与内边距
  const meta = WIDGET_META[group.widget];
  const tint = TINTS[(group.tint || (meta && meta.tint))] || '';
  const bare = group.widget === 'statusbar' || !!group.bare || !!(meta && meta.bare);
  return (
    <Panel className={`${editing ? 'nas-editing ring-1 ring-accent/20' : ''} ${tint} ${meta && meta.autoHeight ? 'is-auto' : ''}`}
      auto={!!(meta && meta.autoHeight)} focusable label={group.name} rows={rowsCapped(group)}
      groupId={group.id} zone={group.zone} moving={!!panel && panel.carryId === group.id}>
      {editing && <GroupEditBar group={group} index={index} total={total} />}
      {!bare && (
        <div className="nas-card-header">
          <GroupHead icon={group.kind === 'services' ? 'grid' : meta?.icon} title={group.name} action={group.widget === 'activity' || (CONFIG.live.mode !== 'mock' && ['gameLibrary','docker','alerts','albums'].includes(group.widget)) ? undefined : group.action} />
        </div>
      )}
      {group.widget === 'musicPlayer' && CONFIG.live.mode !== 'mock'
        ? <div className="nas-player-scroll min-h-0 min-w-0 flex-1 lg:overflow-y-auto lg:overscroll-contain scroll-thin"><Comp group={group} /></div>
        : <Comp group={group} />}
    </Panel>
  );
};

// 一张卡的外壳：负责列跨度、拖拽时改画虚线占位、落点指示线、刚落位的脉冲
const CardWrap = ({ group, index, total, zone }) => {
  const sort = useSort();
  const drag = sort && sort.drag;
  const drop = sort && sort.drop;
  const moved = sort && sort.moved;
  // 侧列是窄栏，一张一行；主区/整行区按 4 轨算跨度
  const spanCls = zone === 'side' ? '' : SPAN_CLS[spanCapped(group)];
  // 行跨度：窄栏也能拉高（2×1 播放队列），所以不限 zone
  const rowCls = ROWS_CLS[rowsCapped(group)] || '';

  const placeholder = drag?.id === group.id;
  const marked = drop?.zone === zone && drop.markerId === group.id;
  // Do not remove or hide the initial touch target from layout while it is captured.
  return (
    <div aria-hidden={placeholder || undefined} style={placeholder ? { height: `${drag.height}px` } : undefined}
      className={`rise relative flex min-w-0 flex-col ${spanCls} ${rowCls} ${
        placeholder ? 'nas-slot' : ''} ${marked ? 'nas-drop-' + drop.markerSide : ''} ${
        moved === group.id ? 'nas-moved' : ''}`}>
      <Group group={group} index={index} total={total} />
    </div>
  );
};

function WorkspaceHeading({view}: {view: string}) {
  const {phase, mode, lastUpdated} = useLiveStatus();
  const title = view === 'home' ? 'NAS 概览' : CONFIG.nav.find(item => item.id === view)?.name;
  const live = phase === 'live' && lastUpdated != null;
  const status = {idle: '待连接', connecting: '连接中', live: '等待数据', retrying: '正在重连',
    paused: '已暂停', offline: '网络离线'}[phase];
  return <header className="mb-4 flex flex-wrap items-center justify-between gap-2">
    <h1 className="text-xl font-semibold tracking-tight text-slate-100">{title}</h1>
    <a href="#settings" aria-label="查看连接与认证" className="focus-ring flex items-center gap-2 rounded-md py-1 text-xs text-slate-400 hover:text-slate-100">
      <Icon name={live ? 'radio' : 'alert'} className={'h-4 w-4 ' + (live ? 'text-accent' : 'text-amber-300')} />
      {live ? mode === 'mock' ? '演示数据' : mode === 'ws' ? '实时更新' : '轮询更新' : status}
      {lastUpdated != null && <time dateTime={new Date(lastUpdated).toISOString()}>
        {live ? '' : '上次 '}{new Date(lastUpdated).toLocaleTimeString('zh-CN', {hour12:false})}
      </time>}
    </a>
  </header>;
}

const Workspace = ({ view }) => {
  const panel = usePanel();
  const all = panel ? panel.groups : CONFIG.groups;
  const groups = all.filter((g) => (g.view || 'home') === view);
  const full = groups.filter((g) => g.zone === 'full');
  const primary = groups.filter((g) => g.zone === 'primary');
  const side = groups.filter((g) => g.zone !== 'full' && g.zone !== 'primary');
  const editing = !!(panel && panel.edit);

  return (
    <><WorkspaceHeading view={view} /><BusinessScope view={view}><div className="nas-workspace grid grid-cols-1 xl:grid-cols-3">
      {!groups.length && !editing && (
        <div className="xl:col-span-3">
          <Panel className="p-4">
            <Empty icon="grid" title="这一页还没有卡片"
              desc="点侧栏（移动端在顶部）的编辑按钮，往主列或侧列添加第一张卡片。"
              hint="编辑面板 → 添加卡片" />
          </Panel>
        </div>
      )}

      <div className="grid grid-cols-1 content-start self-start sm:grid-cols-2 lg:grid-cols-4 xl:col-span-3" data-dropzone="full">
        {full.map((g, i) => <CardWrap key={g.id} group={g} index={i} total={full.length} zone="full" />)}
        {editing && !full.length && <AddCardTile zone="full" label="添加整行卡片" span="full" />}
      </div>

      <div className="grid grid-cols-1 content-start self-start sm:grid-cols-2 lg:grid-cols-4 xl:col-span-2" data-dropzone="primary">
        {primary.map((g, i) => <CardWrap key={g.id} group={g} index={i} total={primary.length} zone="primary" />)}
        {editing && <AddCardTile zone="primary" span="full" />}
      </div>

      <div className="grid grid-cols-1 content-start self-start" data-dropzone="side">
        {side.map((g, i) => <CardWrap key={g.id} group={g} index={i} total={side.length} zone="side" />)}
        {editing && <AddCardTile zone="side" />}
      </div>
    </div></BusinessScope></>
  );
};

/* ---------- 添加卡片面板 ---------- */
const inputCls = "h-9 w-full rounded-lg border border-slate-700 bg-slate-950/60 px-3 text-[13px] text-slate-100 outline-none transition-colors placeholder:text-slate-600 focus:border-accent/70 focus:ring-2 focus:ring-accent/15";

const Field = ({ label, hint, children }: { label: React.ReactNode; hint?: React.ReactNode; children: React.ReactNode }) => (
  <label className="block">
    <span className="mb-1.5 block text-[12px] text-slate-400">{label}</span>
    {children}
    {hint && <span className="mt-1 block text-[11px] leading-relaxed text-slate-500">{hint}</span>}
  </label>
);

const Segmented = ({ value, onChange, options }) => (
  <div className="flex gap-1 rounded-lg border border-slate-700 bg-slate-950/60 p-1">
    {options.map(([v, l]) => (
      <button key={v} type="button" onClick={() => onChange(v)}
        className={`focus-ring flex-1 rounded-md py-1.5 text-[12px] transition-colors ${
          value === v ? 'bg-slate-700/80 text-slate-100' : 'text-slate-400 hover:text-slate-200'}`}>
        {l}
      </button>
    ))}
  </div>
);

type AddCardDialogProps = {
  state: { mode: string; zone?: string; presetType?: string; groupId?: string; trigger?: HTMLElement };
  fallbackFocus?: React.RefObject<HTMLButtonElement>;
  onClose: () => void;
};

const AddCardDialog = ({ state, fallbackFocus, onClose }: AddCardDialogProps) => {
  const panel = usePanel();
  const modal = useRef<HTMLDialogElement>(null);
  const lastType = useRef(state.presetType || '');
  const composing = useRef(false);
  const headingId = useId();
  const isService = state.mode === 'service';
  const [ids, setIds] = useState<string[]>([]);
  const [groupError, setGroupError] = useState('');
  const liveServices = useLive('services');
  const available = liveServices ?? (CONFIG.live.mode === 'mock' ? CONFIG.services : undefined);
  const [type, setType] = useState(state.presetType || '');
  const [name, setName] = useState('');
  const [zone, setZone] = useState(state.zone || 'primary');
  const [span, setSpan] = useState(state.zone === 'side' ? 1 : 4);
  const [rows, setRows] = useState(1);
  const [dataKey, setDataKey] = useState('');
  const [svc, setSvc] = useState({
    group: state.groupId || (panel.groups.find((g) => g.kind === 'services') || {}).id || '',
    name: '', url: '', icon: 'box',
  });

  const isGroup = type === 'personalServiceGroup';
  const meta = type ? WIDGET_META[type] : null;
  const resolvedKey = (dataKey || meta?.dataKey || '').trim();
  const widgetCapability = widgetServiceCapability({ kind: 'widget', widget: type, dataKey: resolvedKey });
  const widgetOptions = useWidgetServiceOptions(isService ? null : widgetCapability);
  const [serviceInstanceId, setServiceInstanceId] = useState('');
  const canBind = canSubmitWidgetBinding(serviceInstanceId, widgetCapability, widgetOptions);

  const pick = (t) => {
    lastType.current = t;
    const m = WIDGET_META[t];
    const z = (m.zones && m.zones[0]) || 'primary';
    setType(t);
    setServiceInstanceId('');
    setName(m.name || '');
    setDataKey(m.dataKey || '');
    setZone(z);
    setSpan(z === 'side' ? 1 : Math.min(4, m.spanMax || 4));   // 别一上来就摆成整行
    setRows(1);                                                // 也不一上来就拉高
  };

  const canSubmit = isService
    ? svc.name.trim() && svc.url.trim() && svc.group
    : type && name.trim() && Boolean(canBind);

  const submit = () => {
    if (!canSubmit) return;
    if (isGroup) {
      if (!panel.addServiceGroup(name, panel.view, zone, ids)) {
        setGroupError('不能创建：请检查标题、服务权限和卡片数量。'); return;
      }
    } else if (isService) {
      panel.addService({ group: svc.group, name: svc.name.trim(), icon: svc.icon, url: svc.url.trim() });
    } else {
      panel.addGroup({ name: name.trim(), zone, widget: type, dataKey: resolvedKey,
        view: panel.view, span: zone === 'side' ? 1 : span, rows, serviceInstanceId });
    }
    onClose();
  };

  useLayoutEffect(() => {
    const dialog = modal.current;
    if (!dialog) return;
    if (!dialog.open) dialog.showModal();
    return () => {
      if (dialog.open) dialog.close();
      // Check after React has replaced the add button when the first full-width card is saved.
      queueMicrotask(() => {
        if (document.querySelector('dialog:modal')) return;
        const trigger = state.trigger;
        const restore = trigger?.isConnected && trigger.getClientRects().length ? trigger : fallbackFocus?.current;
        restore?.focus({ preventScroll: true });
      });
    };
  }, [state.trigger, fallbackFocus]);

  useLayoutEffect(() => {
    modal.current?.querySelector<HTMLElement>('[data-add-card-focus]')?.focus();
  }, [type, isService]);

  const types = Object.keys(WIDGET_META).filter((k) => WIDGETS[k]);
  const title = isService ? '添加服务入口' : '添加卡片';

  return (
    <dialog ref={modal} role="dialog" aria-modal="true" aria-labelledby={headingId}
      className="fade m-0 mt-auto max-h-[88dvh] w-full max-w-none overflow-hidden rounded-t-2xl border border-slate-700/80 bg-slate-900 p-0 text-slate-100 shadow-2xl shadow-black/60 backdrop:bg-[#0a0f18]/75 backdrop:backdrop-blur-sm sm:m-auto sm:w-[calc(100%_-_2rem)] sm:max-w-lg sm:rounded-2xl"
      onCancel={(event) => {
        event.preventDefault();
        if (!composing.current) onClose();
      }}
      onCompositionStart={() => { composing.current = true; }}
      onCompositionEnd={() => { composing.current = false; }}
      onKeyDown={(event) => {
        if (event.key === 'Escape' || event.key === 'Backspace' ||
            event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) event.stopPropagation();
      }}
      onClick={(event) => {
        if (event.target !== event.currentTarget) return;
        const rect = event.currentTarget.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) onClose();
      }}>
      <div className="flex max-h-[87dvh] w-full flex-col overflow-hidden">
        <div className="flex shrink-0 items-center gap-2 border-b border-slate-800 px-5 py-3.5">
          <Icon name={isService ? 'grid' : 'plus'} className="h-4 w-4 text-accent" />
          <h2 id={headingId} className="text-[14px] font-medium text-slate-100">{title}</h2>
          <button type="button" onClick={onClose} aria-label="关闭"
            className="focus-ring ml-auto grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-300">
            <Icon name="x" className="h-4 w-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain scroll-thin px-5 py-4">
          {/* 服务入口表单 */}
          {isService && (
            <div className="space-y-4">
              <Field label="所属分组">
                <select className={inputCls} value={svc.group} onChange={(e) => setSvc({ ...svc, group: e.target.value })}>
                  {panel.groups.filter((g) => g.kind === 'services').map((g) => (
                    <option key={g.id} value={g.id}>{g.name}</option>
                  ))}
                </select>
              </Field>
              <Field label="名称">
                <input className={inputCls} value={svc.name} data-add-card-focus="" placeholder="例如 Immich"
                  onChange={(e) => setSvc({ ...svc, name: e.target.value })} />
              </Field>
              <Field label="地址" hint="支持 http(s)，也支持 #hash 跳站内页">
                <input className={inputCls} value={svc.url} placeholder="http://nas.local:2283"
                  onChange={(e) => setSvc({ ...svc, url: e.target.value })} />
              </Field>
              <Field label="图标">
                <div className="grid grid-cols-8 gap-1.5 sm:grid-cols-10">
                  {ICON_PICKER.map((n) => (
                    <button key={n} type="button" onClick={() => setSvc({ ...svc, icon: n })} title={n}
                      className={`focus-ring grid h-8 place-items-center rounded-lg border transition-colors ${
                        svc.icon === n ? 'border-accent/70 bg-accent/10 text-accent' : 'border-slate-700/70 text-slate-400 hover:bg-slate-800 hover:text-slate-200'}`}>
                      <Icon name={n} className="h-4 w-4" strokeWidth={1.8} />
                    </button>
                  ))}
                </div>
              </Field>
            </div>
          )}

          {/* 卡片类型选择 */}
          {!isService && !type && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button type="button" className="focus-ring rounded-xl border border-slate-700 px-3 py-3 text-left text-xs text-slate-200"
                onClick={()=>{ setType('personalServiceGroup'); setZone(state.zone || 'primary'); setName('我的服务'); setIds([]); setGroupError(''); setServiceInstanceId(''); }}>
                自选服务分组<span className="mt-1 block text-[11px] text-slate-400">把自己有权访问的服务放到一张卡片</span>
              </button>
              {panel.view === 'home' && panel.clockMissing && <button type="button" disabled={!panel.clockFits}
                className="focus-ring rounded-xl border border-slate-700 px-3 py-3 text-left text-xs disabled:text-slate-500"
                onClick={()=>{panel.restoreClock();onClose();}}>
                补上默认时钟<span className="mt-1 block text-[11px] text-slate-400">{panel.clockFits
                  ? '保留其他卡片的位置和大小；也可以不添加。' : '布局已满，请先移除一张卡片再添加。'}</span>
              </button>}
              {(panel.missingServiceGroups?.(panel.view) ?? []).map((g: Group) => (
                <button key={g.id} type="button" onClick={() => { panel.restoreServiceGroup(g.id, panel.view); onClose(); }}
                  className="focus-ring rounded-xl border border-slate-700 px-3 py-3 text-left text-xs text-slate-200">
                  添加「{g.name}」服务分组
                  <span className="mt-1 block text-[11px] text-slate-400">只恢复这张卡片，显示已授权的服务，不修改其他布局。</span>
                </button>
              ))}
              {types.map((t) => {
                const m = WIDGET_META[t];
                return (
                  <button key={t} type="button" onClick={() => pick(t)}
                    data-add-card-focus={t === (lastType.current || types[0]) ? '' : undefined}
                    className="focus-ring flex items-start gap-3 rounded-xl border border-slate-800 bg-slate-900/60 px-3 py-3 text-left transition-colors hover:border-slate-700 hover:bg-slate-800/50">
                    <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-slate-800/80 text-slate-300">
                      <Icon name={m.icon} className="h-4 w-4" strokeWidth={1.8} />
                    </span>
                    <span className="min-w-0">
                      <span className="block truncate text-[13px] text-slate-200">{m.label}</span>
                      <span className="mt-0.5 line-clamp-2 block text-[11px] leading-snug text-slate-500">{m.desc}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {isGroup && <div className="space-y-3">
            <button type="button" className="focus-ring text-xs text-accent" onClick={()=>setType('')}>更换类型</button>
            <Field label="分组名称"><input data-add-card-focus="" aria-label="分组名称" maxLength={100} className={inputCls} value={name} onChange={e=>setName(e.target.value)} /></Field>
            <ServiceGroupPicker visible={available} ids={ids} onChange={setIds} />
            {groupError && <p role="alert" className="text-xs text-amber-200">{groupError}</p>}
          </div>}
          {/* 卡片参数 */}
          {!isService && meta && (
            <div className="space-y-4">
              <div className="flex items-center gap-2 rounded-xl border border-slate-800 bg-slate-900/60 px-3 py-2">
                <Icon name={meta.icon} className="h-4 w-4 text-accent" />
                <span className="text-[13px] text-slate-200">{meta.label}</span>
                <button type="button" onClick={() => setType('')} className="focus-ring ml-auto rounded px-1.5 text-[11px] text-slate-500 hover:text-slate-300">更换类型</button>
              </div>
              <Field label="卡片标题">
                <input className={inputCls} value={name} data-add-card-focus="" onChange={(e) => setName(e.target.value)} />
              </Field>
              {widgetCapability && (widgetOptions.length > 0 || serviceInstanceId) && (
                <Field label="数据来源" hint="只列出当前账号已授权且支持此卡片的服务。">
                  <select aria-label="数据来源" className={inputCls} value={serviceInstanceId}
                    onChange={(e) => setServiceInstanceId(e.target.value)}>
                    <option value="">{widgetCapability === 'transfer-list' ? '汇总下载实例' : '跟随页面'}</option>
                    {!canBind && <option value={serviceInstanceId} disabled>{WIDGET_SOURCE_UNAVAILABLE}</option>}
                    {widgetOptions.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
                  </select>
                </Field>
              )}
              <Field label="摆放位置">
                <Segmented value={zone} onChange={(z) => { setZone(z); if (z === 'side') setSpan(1); }} options={ZONES.filter(([z]) => meta.zones.includes(z))} />
              </Field>
              {zone !== 'side' && (
                <Field label="宽度"
                  hint={`一行分 4 轨。这类内容最多撑 ${(meta && meta.spanMax) || 4}/4，更宽只会留白，多出的轨位让给后面的卡片`}>
                  <Segmented value={Math.min(span, (meta && meta.spanMax) || 4)} onChange={setSpan}
                    options={[[1, '1/4'], [2, '半行'], [3, '3/4'], [4, '整行']]
                      .filter(([n]) => n <= ((meta && meta.spanMax) || 4))} />
                </Field>
              )}
              {((meta && meta.rowsMax) || 1) > 1 && (
                <Field label="高度"
                  hint={`一行 300px。这类内容最多占 ${(meta && meta.rowsMax) || 1} 行，拉得再高也只会留白`}>
                  <Segmented value={Math.min(rows, (meta && meta.rowsMax) || 1)} onChange={setRows}
                    options={[[1, '1 行'], [2, '2 行'], [3, '3 行'], [4, '4 行']]
                      .filter(([n]) => n <= ((meta && meta.rowsMax) || 1))} />
                </Field>
              )}
              {meta.dataKey && <Field label="数据键" hint="对应 BFF /api/panel 返回的字段名；两个同类型卡片可用不同键看不同数据">
                <input className={inputCls + ' font-mono text-[12px]'} value={dataKey} onChange={(e) => { setDataKey(e.target.value); setServiceInstanceId(''); }} />
              </Field>}
            </div>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-2 border-t border-slate-800 px-5 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
          <span className="text-[11px] text-slate-500">
            {isService ? '加进该分组的入口网格' : `添加到「${CONFIG.nav.find((n) => n.id === panel.view)?.name || '首页'}」`}
          </span>
          <div className="ml-auto flex gap-2">
            <button type="button" onClick={onClose}
              className="focus-ring h-9 rounded-lg border border-slate-700 px-3.5 text-[13px] text-slate-300 transition-colors hover:bg-slate-800">取消</button>
            <button type="button" onClick={submit} disabled={!canSubmit}
              className={`focus-ring h-9 rounded-lg px-3.5 text-[13px] font-medium transition-colors ${
                canSubmit ? 'bg-accent text-slate-950 hover:bg-accent/85' : 'cursor-not-allowed bg-accent/25 text-slate-950/50'}`}>
              添加
            </button>
          </div>
        </div>
      </div>
    </dialog>
  );
};

const HELP_ROWS = [
  { mode: 'mouse', icon: 'mouse', title: '鼠标 / 触屏', items: [
    ['点击', '打开服务或触发按钮'],
    ['长按卡片 0.2 秒', '抬起整张卡片，拖到别处松手'],
    ['拖到上/下滚动带', '进入才滚、离开就停，不占版面'],
    ['拖到其他列', '换列，同列内自动补位'],
    ['编辑条上的四条小格', '调这张卡的宽度：1/4 ~ 整行'],
    ['滚轮', '滚动内容区，拖拽中也能用'],
    ['编辑面板 → 添加卡片 / 添加服务', '增删卡片与服务入口'],
  ] },
  { mode: 'key', icon: 'keyboard', title: '键盘', items: [
    ['方向键', '按位置在卡片与服务间移动焦点'],
    ['Enter / 空格', '激活；焦点在卡片上则进入搬运'],
    ['搬运时方向键', '区内挪一格，到头再跨列'],
    ['Esc / Backspace', '取消搬运、关闭浮层、退出编辑'],
    ['Ctrl / ⌘ + K 或 /', '搜索服务'],
    ['?', '打开这份说明'],
    ['Tab', '按 DOM 顺序跳转（原生长按）'],
  ] },
  { mode: 'pad', icon: 'gamepad', title: '手柄', items: [
    ['左摇杆 / 十字键', '移动焦点，按住可连发'],
    ['A', '激活；焦点在卡片上则进入搬运'],
    ['搬运时十字键', '上下换位、左右换列'],
    ['B', '取消搬运 / 返回'],
    ['LB / LT · RB / RT', '上一页 · 下一页'],
    ['Y', '搜索服务'],
    ['Start / Select', '打开这份说明'],
  ] },
  { mode: 'remote', icon: 'tv', title: '遥控器 / 安卓 TV', items: [
    ['方向键', '移动焦点'],
    ['OK / Enter', '激活；焦点在卡片上则进入搬运'],
    ['搬运时方向键', '区内挪一格，到头再跨列'],
    ['返回键', '取消搬运、关闭浮层、退出编辑'],
    ['频道 +/- 或 PgUp/PgDn', '切换页面'],
    ['用浏览器打开同一地址即可', '无需装 App'],
  ] },
];

const HelpOverlay = ({ open, onClose, inputMode }) => {
  const closeRef = useRef(null);
  useEffect(() => { if (open) closeRef.current?.focus(); }, [open]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/60 backdrop-blur-sm sm:items-center sm:p-6"
      onMouseDown={onClose}>
      <div role="dialog" aria-modal="true" aria-label="操作说明"
        className="fade flex max-h-[92vh] w-full max-w-3xl flex-col overflow-hidden rounded-t-3xl border border-slate-800 bg-[#0d1420] shadow-2xl shadow-black/60 sm:rounded-3xl"
        onMouseDown={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-2.5 border-b border-slate-800 px-4 py-3.5">
          <Icon name={INPUT_MODE_ICON[inputMode] || 'mouse'} className="h-4 w-4 text-accent" />
          <span className="text-[13px] font-medium text-slate-100">操作方式</span>
          <span className="hidden text-[11px] text-slate-500 sm:inline">当前：{INPUT_MODE_LABEL[inputMode] || '鼠标'}</span>
          <button ref={closeRef} type="button" onClick={onClose} aria-label="关闭"
            className="focus-ring ml-auto grid h-7 w-7 place-items-center rounded-lg text-slate-500 hover:bg-slate-800 hover:text-slate-300">
            <Icon name="x" className="h-4 w-4" />
          </button>
        </div>
        <div className="grid flex-1 grid-cols-1 gap-3 overflow-y-auto scroll-thin p-4 sm:grid-cols-2">
          {HELP_ROWS.map((g) => {
            const on = g.mode === inputMode;
            return (
              <div key={g.mode}
                className={`rounded-2xl border p-3.5 ${on ? 'border-accent/35 bg-accent-soft' : 'border-slate-800 bg-slate-900/50'}`}>
                <div className="flex items-center gap-2">
                  <Icon name={g.icon} className={`h-4 w-4 ${on ? 'text-accent' : 'text-slate-400'}`} strokeWidth={1.9} />
                  <span className="text-[12px] font-medium text-slate-200">{g.title}</span>
                  {on && <span className="ml-auto font-mono text-[10px] text-accent">当前</span>}
                </div>
                <dl className="mt-2.5 space-y-1.5">
                  {g.items.map(([k, v]) => (
                    <div key={k} className="flex items-baseline gap-2">
                      <dt className="shrink-0 rounded border border-slate-700/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">{k}</dt>
                      <dd className="min-w-0 text-[11px] leading-snug text-slate-500">{v}</dd>
                    </div>
                  ))}
                </dl>
              </div>
            );
          })}
        </div>
        <div className="border-t border-slate-800 px-4 py-3 text-[11px] text-slate-600">
          焦点用真实 DOM focus，读屏与浏览器原生行为保留；插上手柄后自动识别，无需设置。
        </div>
      </div>
    </div>
  );
};

/* ==========================================================================
   7 · APP
   ========================================================================== */
// 搬运模式的提示条：手柄/遥控器没有拖影，靠它告诉用户「现在在挪东西」

export {
  Sidebar, MobileHeader, BottomNav, CommandPalette, EditIconBtn,
  SIZE_GRID, SizePicker, GroupEditBar, AddCardTile, TINTS,
  Group, CardWrap, Workspace, inputCls, Field, Segmented,
  AddCardDialog, HELP_ROWS, HelpOverlay,
};
