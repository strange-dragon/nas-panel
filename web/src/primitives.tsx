import React, { useState, useEffect, useRef, useMemo, useLayoutEffect, memo } from 'react';

const ICON_PATHS = {
  boxes: ['<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M14 17.5h7M17.5 14v7"/>'],
  'refresh-cw': ['<path d="M20 4v6h-6M4 20v-6h6M20 10a8 8 0 0 0-14-3M4 14a8 8 0 0 0 14 3"/>'],
  'key-round': ['<circle cx="16" cy="8" r="5"/><path d="M12.5 11.5 3 21m3-3 2 2m1-5 2 2"/>'],
  'chart-no-axes-column': ['<path d="M5 20v-8M12 20V4m7 16V9"/>'],
  ram: ['<rect x="2" y="6" width="20" height="11" rx="2"/><path d="M6 10v3m4-3v3m4-3v3m4-3v3M6 17v2m4-2v2m4-2v2m4-2v2"/>'],
  home:        ['<path d="m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>','<polyline points="9 22 9 12 15 12 15 22"/>'],
  film:        ['<rect x="2" y="2" width="20" height="20" rx="2.18"/>','<line x1="7" y1="2" x2="7" y2="22"/>','<line x1="17" y1="2" x2="17" y2="22"/>','<line x1="2" y1="12" x2="22" y2="12"/>'],
  gamepad:     ['<line x1="6" y1="12" x2="10" y2="12"/>','<line x1="8" y1="10" x2="8" y2="14"/>','<line x1="15" y1="13" x2="15.01" y2="13"/>','<line x1="18" y1="11" x2="18.01" y2="11"/>','<rect x="2" y="6" width="20" height="12" rx="6"/>'],
  music:       ['<path d="M9 18V5l12-2v13"/>','<circle cx="6" cy="18" r="3"/>','<circle cx="18" cy="16" r="3"/>'],
  server:      ['<rect x="2" y="2" width="20" height="8" rx="2"/>','<rect x="2" y="14" width="20" height="8" rx="2"/>','<line x1="6" y1="6" x2="6.01" y2="6"/>','<line x1="6" y1="18" x2="6.01" y2="18"/>'],
  cpu:         ['<rect x="4" y="4" width="16" height="16" rx="2"/>','<rect x="9" y="9" width="6" height="6"/>','<path d="M15 2v2M15 20v2M2 15h2M2 9h2M20 15h2M20 9h2M9 2v2M9 20v2"/>'],
  harddrive:   ['<line x1="22" y1="12" x2="2" y2="12"/>','<path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>','<line x1="6" y1="16" x2="6.01" y2="16"/>','<line x1="10" y1="16" x2="10.01" y2="16"/>'],
  activity:    ['<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>'],
  globe:       ['<circle cx="12" cy="12" r="10"/>','<line x1="2" y1="12" x2="22" y2="12"/>','<path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>'],
  download:    ['<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>','<polyline points="7 10 12 15 17 10"/>','<line x1="12" y1="15" x2="12" y2="3"/>'],
  upload:      ['<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>','<polyline points="17 8 12 3 7 8"/>','<line x1="12" y1="3" x2="12" y2="15"/>'],
  chevronRight:['<polyline points="9 18 15 12 9 6"/>'],
  chevronDown: ['<polyline points="6 9 12 15 18 9"/>'],
  search:      ['<circle cx="11" cy="11" r="8"/>','<line x1="21" y1="21" x2="16.65" y2="16.65"/>'],
  box:         ['<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>','<polyline points="3.27 6.96 12 12.01 20.73 6.96"/>','<line x1="12" y1="22.08" x2="12" y2="12"/>'],
  check:       ['<polyline points="20 6 9 17 4 12"/>'],
  alert:       ['<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>','<line x1="12" y1="9" x2="12" y2="13"/>','<line x1="12" y1="17" x2="12.01" y2="17"/>'],
  x:           ['<line x1="18" y1="6" x2="6" y2="18"/>','<line x1="6" y1="6" x2="18" y2="18"/>'],
  layers:      ['<polygon points="12 2 2 7 12 12 22 7 12 2"/>','<polyline points="2 17 12 22 22 17"/>','<polyline points="2 12 12 17 22 12"/>'],
  settings:    ['<circle cx="12" cy="12" r="3"/>','<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>'],
  clock:       ['<circle cx="12" cy="12" r="10"/>','<polyline points="12 6 12 12 16 14"/>'],
  external:    ['<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>','<polyline points="15 3 21 3 21 9"/>','<line x1="10" y1="14" x2="21" y2="3"/>'],
  image:       ['<rect x="3" y="3" width="18" height="18" rx="2"/>','<circle cx="8.5" cy="8.5" r="1.5"/>','<polyline points="21 15 16 10 5 21"/>'],
  folder:      ['<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2z"/>'],
  shield:      ['<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>'],
  play:        ['<polygon points="5 3 19 12 5 21 5 3"/>'],
  radio:       ['<circle cx="12" cy="12" r="2"/>','<path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48-.01a6 6 0 0 1 0-8.49m11.31-2.82a10 10 0 0 1 0 14.14m-14.14 0a10 10 0 0 1 0-14.14"/>'],
  database:    ['<ellipse cx="12" cy="5" rx="9" ry="3"/>','<path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/>','<path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/>'],
  terminal:    ['<polyline points="4 17 10 11 4 5"/>','<line x1="12" y1="19" x2="20" y2="19"/>'],
  plus:        ['<line x1="12" y1="5" x2="12" y2="19"/>','<line x1="5" y1="12" x2="19" y2="12"/>'],
  trash:       ['<polyline points="3 6 5 6 21 6"/>','<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'],
  arrowUp:     ['<line x1="12" y1="19" x2="12" y2="5"/>','<polyline points="5 12 12 5 19 12"/>'],
  arrowDown:   ['<line x1="12" y1="5" x2="12" y2="19"/>','<polyline points="19 12 12 19 5 12"/>'],
  edit:        ['<path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/>','<path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4z"/>'],
  grid:        ['<rect x="3" y="3" width="7" height="7" rx="1"/>','<rect x="14" y="3" width="7" height="7" rx="1"/>','<rect x="14" y="14" width="7" height="7" rx="1"/>','<rect x="3" y="14" width="7" height="7" rx="1"/>'],
  mouse:       ['<rect x="6" y="2" width="12" height="20" rx="6"/>','<line x1="12" y1="6" x2="12" y2="10"/>'],
  keyboard:    ['<rect x="2" y="6" width="20" height="12" rx="2"/>','<line x1="6" y1="10" x2="6.01" y2="10"/>','<line x1="10" y1="10" x2="10.01" y2="10"/>','<line x1="14" y1="10" x2="14.01" y2="10"/>','<line x1="18" y1="10" x2="18.01" y2="10"/>','<line x1="8" y1="14" x2="16" y2="14"/>'],
  tv:          ['<rect x="2" y="7" width="20" height="13" rx="2"/>','<polyline points="8 2 12 7 16 2"/>','<circle cx="12" cy="13" r="1.2"/>'],
  move:        ['<polyline points="5 9 2 12 5 15"/>','<polyline points="9 5 12 2 15 5"/>','<polyline points="15 19 12 22 9 19"/>','<polyline points="19 9 22 12 19 15"/>','<line x1="2" y1="12" x2="22" y2="12"/>','<line x1="12" y1="2" x2="12" y2="22"/>'],
  cloud:       ['<path d="M18 10h-1.26A8 8 0 1 0 9 20h9a5 5 0 0 0 0-10z"/>'],
  star:        ['<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>'],
  heart:       ['<path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/>'],
  shuffle:     ['<polyline points="16 3 21 3 21 8"/>','<line x1="4" y1="20" x2="21" y2="3"/>','<polyline points="21 16 21 21 16 21"/>','<line x1="15" y1="15" x2="21" y2="21"/>','<line x1="4" y1="4" x2="9" y2="9"/>'],
  repeat:      ['<polyline points="17 1 21 5 17 9"/>','<path d="M3 11V9a4 4 0 0 1 4-4h14"/>','<polyline points="7 23 3 19 7 15"/>','<path d="M21 13v2a4 4 0 0 1-4 4H3"/>'],
  volume:      ['<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/>','<path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>'],
  list:        ['<line x1="8" y1="6" x2="21" y2="6"/>','<line x1="8" y1="12" x2="21" y2="12"/>','<line x1="8" y1="18" x2="21" y2="18"/>','<line x1="3" y1="6" x2="3.01" y2="6"/>','<line x1="3" y1="12" x2="3.01" y2="12"/>','<line x1="3" y1="18" x2="3.01" y2="18"/>'],
  pause:       ['<rect x="6" y="4" width="4" height="16" rx="1"/>','<rect x="14" y="4" width="4" height="16" rx="1"/>'],
  skipBack:    ['<polygon points="19 20 9 12 19 4 19 20"/>','<line x1="5" y1="19" x2="5" y2="5"/>'],
  skipForward: ['<polygon points="5 4 15 12 5 20 5 4"/>','<line x1="19" y1="5" x2="19" y2="19"/>'],
  checkCircle: ['<circle cx="12" cy="12" r="10"/>','<polyline points="8 12 11 15 16 9"/>'],
  xCircle:     ['<circle cx="12" cy="12" r="10"/>','<line x1="15" y1="9" x2="9" y2="15"/>','<line x1="9" y1="9" x2="15" y2="15"/>'],
  text:        ['<line x1="21" y1="6" x2="3" y2="6"/>','<line x1="15" y1="12" x2="3" y2="12"/>','<line x1="17" y1="18" x2="3" y2="18"/>'],
};

const Icon = memo(function Icon({ name, className = 'w-5 h-5', strokeWidth = 1.8 }: { name: string; className?: string; strokeWidth?: number }) {
  const paths = Object.prototype.hasOwnProperty.call(ICON_PATHS, name) ? ICON_PATHS[name] : ICON_PATHS.box;
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor"
         strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round"
         aria-hidden="true" dangerouslySetInnerHTML={{ __html: paths.join('') }} />
  );
});

/* 卡片的「尺寸档」：宽度决定给多少信息，跟手机小组件一个思路。
   阈值按 4 轨网格实测：1440 下整行 ≈880、1920 下 ≈1092，都落进 xl。 */
/* 固定卡高（--card-h）下每类列表能完整放下几条。改卡片高度时同步调这里，
   让它「刚好装下」而不是溢出或留一大块白 —— 溢出属于设计问题，不该靠滚动兜。 */
const DOCKER_ROWS = 4;
const ACT_ROWS = 4;
const STORAGE_POOLS = 3;

const SIZE_OF = (w) => (w >= 740 ? 'xl' : w >= 510 ? 'lg' : w >= 360 ? 'md' : 'sm');
const useCardSize = () => {
  const ref = React.useRef(null);
  const [size, setSize] = React.useState('md');
  React.useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      // 首帧与后续更新都量卡片外框；contentRect 会少掉边框，导致边界处降档。
      const next = SIZE_OF(el.getBoundingClientRect().width);
      setSize((previous) => next === previous ? previous : next);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    ro.observe(el, { box: 'border-box' });
    return () => ro.disconnect();
  }, []);
  return [ref, size];
};

type PanelProps = {
  className?: string; children: React.ReactNode; focusable?: boolean; label?: string;
  groupId?: string; zone?: string; moving?: boolean; auto?: boolean; rows?: number;
};

const Panel = ({ className = '', children, focusable, label, groupId, zone, moving, auto, rows = 1 }: PanelProps) => {
  const [ref, size] = useCardSize();
  return (
    <section ref={ref} tabIndex={focusable ? 0 : undefined} aria-label={label}
      data-size={size}
      data-rows={auto ? 1 : rows}
      style={auto ? { height: 'auto', flex: 'none' } : undefined}
      data-group-id={groupId || undefined} data-zone={zone} data-moving={moving ? '1' : undefined}
      className={`nas-card focus-ring relative flex min-h-0 flex-col overflow-hidden rounded-3xl border bg-slate-900 ${
        moving ? 'border-accent/60' : 'border-slate-800/90'} ${className}`}>
      <div className="relative flex min-h-0 flex-1 flex-col">{children}</div>
    </section>
  );
};

type TileProps = {
  href?: string; onClick?: React.MouseEventHandler<HTMLButtonElement>; className?: string;
  children: React.ReactNode; label?: string; inert?: boolean;
};

const Tile = ({ href = '#', onClick, className = '', children, label, inert }: TileProps) => {
  const base = `nas-tile group flex min-w-0 items-center gap-2 rounded-lg p-2 text-left transition-colors ${className}`;
  // 编辑态下不跳转，避免误点离开面板
  if (inert) return <div className={base}>{children}</div>;
  const interactiveClass = `focus-ring ${base} hover:bg-slate-800`;
  return onClick
    ? <button type="button" onClick={onClick} aria-label={label} className={interactiveClass}>{children}</button>
    : <a href={href} target={href.startsWith('http') ? '_blank' : undefined}
        rel="noopener noreferrer" aria-label={label} className={interactiveClass}>{children}</a>;
};

// 标题区固定 --head-h（24px）+ 下方 16px 间距，卡片高度才能按「标题 56 + 内容」算准
const GroupHead = ({ icon, title, action, meta }: {
  icon?: string; title: React.ReactNode; action?: { label: React.ReactNode; href?: string }; meta?: React.ReactNode;
}) => (
  <div className="mb-4 flex h-6 items-center justify-between gap-3">
    <h2 className="flex min-w-0 items-center gap-2 text-[15px] font-semibold leading-6 text-slate-100">
      {icon && <Icon name={icon} className="h-4 w-4 shrink-0 text-accent" />}
      <span className="truncate">{title}</span>
      {meta && <span className="shrink-0 font-mono text-[11px] font-normal text-slate-500">{meta}</span>}
    </h2>
    {action && (
      <span className="flex shrink-0 items-center gap-0.5 text-[11px] text-slate-500 transition group-hover:text-slate-300">
        {action.label}{action.href !== undefined && <Icon name="chevronRight" className="h-3 w-3" strokeWidth={2.4} />}
      </span>
    )}
  </div>
);

const TONE = {
  accent:  'bg-accent',
  ok:      'bg-emerald-400',
  warn:    'bg-amber-400',
  danger:  'bg-rose-400',
  info:    'bg-sky-400',
  muted:   'bg-slate-500',
};

const Bar = ({ value = 0, tone = 'accent', className = 'h-1.5' }) => (
  <div className={`w-full overflow-hidden rounded-full bg-slate-800 ${className}`}>
    <div className={`h-full rounded-full ${TONE[tone]} transition-[width] duration-500 ease-out`}
         style={{ width: `${Math.min(100, Math.max(0, value))}%` }} />
  </div>
);

const Stat = ({ label, value, unit, sub, tone = 'text-slate-100' }) => (
  <div className="min-w-0">
    <div className="text-[11px] text-slate-500">{label}</div>
    <div className={`mt-1 truncate font-mono text-lg leading-none ${tone}`}>
      {value}{unit && <span className="ml-0.5 text-[11px] text-slate-500">{unit}</span>}
    </div>
    {sub && <div className="mt-1 truncate font-mono text-[11px] text-slate-500">{sub}</div>}
  </div>
);

const Chip = ({ children, tone = 'ok' }) => (
  <span className={`shrink-0 rounded-md px-2 py-1 text-xs font-medium ${
    tone === 'ok' ? 'bg-emerald-500/10 text-emerald-300'
    : tone === 'warn' ? 'bg-amber-500/10 text-amber-300'
    : tone === 'danger' ? 'bg-rose-500/10 text-rose-300'
    : 'bg-slate-700/40 text-slate-300'}`}>{children}</span>
);

const Spark = memo(function Spark({ values = [], color = 'var(--accent)', height = 56, label }: { values?: number[]; color?: string; height?: number | string; label?: string }) {
  const gid = React.useId();
  // viewBox 宽高必须等于实际渲染宽高：否则 preserveAspectRatio="none" 会把曲线
  // 按「容器宽 / 100」横向抻长（2K 下 13 倍），波峰被压平、图形变形。
  // 这里让 1 坐标 = 1px，横竖都是 1:1；ResizeObserver 同步实际尺寸。
  // height 支持 '100%'：那是 CSS 尺寸，不能直接当数字参与 viewBox 坐标计算。
  const ref = useRef(null);
  const [box, setBox] = useState({ w: 240, h: 56 });
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver((es) => {
      const r = es[0].contentRect;
      const w = Math.round(r.width), h = Math.round(r.height);
      if (w > 0 && h > 0) setBox((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const { line, area } = useMemo(() => {
    if (values.length < 2 || box.w < 2 || box.h < 2) return { line: '', area: '' };
    const max = Math.max(...values), min = Math.min(...values);
    const span = max - min || 1;
    const pad = 6;
    const pts = values.map((v, i) => {
      const x = (i / (values.length - 1)) * box.w;
      const y = (box.h - pad) - ((v - min) / span) * (box.h - 2 * pad);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const d = `M${pts.join(' L')}`;
    return { line: d, area: `${d} L${box.w},${box.h} L0,${box.h} Z` };
  }, [values, box.w, box.h]);

  return (
    <svg ref={ref} viewBox={`0 0 ${box.w} ${box.h}`} preserveAspectRatio="none" className="w-full" style={{ height }} aria-hidden="true">
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.26" />
          <stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={area} fill={`url(#${gid})`} />
      <path d={line} fill="none" stroke={color} strokeWidth="1.6" vectorEffect="non-scaling-stroke"
            strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
});

const Empty = ({ icon = 'box', title, desc, hint }: { icon?: string; title: React.ReactNode; desc: React.ReactNode; hint?: React.ReactNode }) => (
  <div className="nas-empty flex min-w-0 items-center gap-3 py-3 text-left">
    <Icon name={icon} className="h-5 w-5 shrink-0 text-slate-500" />
    <div className="min-w-0">
      <div className="text-sm text-slate-200">{title}</div>
      {desc && <div className="mt-1 text-xs leading-5 text-slate-500">{desc}</div>}
      {hint && (
        <code className="mt-2 block max-w-full overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 font-mono text-xs text-slate-400">
          {hint}
        </code>
      )}
    </div>
  </div>
);

const fmtSpeed = (mb) => (mb >= 1 ? `${mb.toFixed(1)} MB/s` : `${Math.round(mb * 1024)} KB/s`);

export {
  ICON_PATHS, Icon,
  DOCKER_ROWS, ACT_ROWS, STORAGE_POOLS, SIZE_OF, useCardSize,
  Panel, Tile, GroupHead, TONE, Bar, Stat, Chip, Spark, Empty, fmtSpeed,
};
