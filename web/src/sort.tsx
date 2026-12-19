import React, { useState, useLayoutEffect, useRef, useCallback, useMemo } from 'react';
import { Icon } from './primitives';

const PanelCtx = React.createContext(null);
const usePanel = () => React.useContext(PanelCtx);

/* ==========================================================================
   4.7 · SORT  —  卡片搬运
   --------------------------------------------------------------------------
   两条路径，最终都调 layout.placeGroup(id, zone, index)：
     鼠标 / 触屏   长按抬起卡片 → 指针走到哪，落点线画到哪 → 松手补位
     手柄 / 遥控器 焦点在卡片上按确认进入搬运 → 方向键一格一格挪 → 确认放下、返回取消
   不用「按下即拖」：卡片里全是链接和按钮，按下就拖会到处误触。
   抬起的卡片是 cloneNode 出来的浮层；原节点留在占位内，保住浏览器的触屏事件目标。
   ========================================================================== */
// 横向邻居：只在左右并排的两列之间切，整行区（状态条）不参与左右
const H_NEIGHBOR = {
  full:    { left: null, right: 'primary' },
  primary: { left: null, right: 'side' },
  side:    { left: 'primary', right: null },
};

// 指针落在哪个分区（出界时取横向最近的）
function zoneUnder(x, y) {
  let best = null, bestD = Infinity;
  for (const z of document.querySelectorAll('[data-dropzone]')) {
    const r = z.getBoundingClientRect();
    if (x >= r.left - 8 && x <= r.right + 8 && y >= r.top - 8 && y <= r.bottom + 8) return z;
    const d = Math.hypot(x - (r.left + r.right) / 2, y - (r.top + r.bottom) / 2);
    if (d < bestD) { bestD = d; best = z; }
  }
  return best;
}

// Render the insertion marker from the same source-excluded list used for placement.
type Insertion = { index: number; markerId: string | null; markerSide: 'before' | 'after' };
function dropInsertionOf(zoneEl: Element, x: number, y: number, skipId: string): Insertion {
  const cards = [...zoneEl.querySelectorAll<HTMLElement>('[data-group-id]')]
    .filter((el) => el.dataset.groupId !== skipId);
  if (!cards.length) return { index: 0, markerId: null, markerSide: 'before' };
  let best = 0, bestD = Infinity, after = false;
  cards.forEach((el, i) => {
    const r = el.getBoundingClientRect();
    const cx = (r.left + r.right) / 2, cy = (r.top + r.bottom) / 2;
    const d = Math.hypot((x - cx) * 0.6, y - cy);   // 纵向权重更高，宽卡不会因横向偏移抢判定
    if (d < bestD) { bestD = d; best = i; after = y > cy + r.height * 0.1; }
  });
  const index = best + (after ? 1 : 0);
  return index < cards.length
    ? { index, markerId: cards[index].dataset.groupId, markerSide: 'before' }
    : { index, markerId: cards[cards.length - 1].dataset.groupId, markerSide: 'after' };
}

type DropTarget = Insertion & { zone: string };
type DragSortOptions = { enabled?: boolean; blocked?: () => boolean; onDrop?: (id: string | null, target: DropTarget | null) => void };

function useDragSort(layout, opts: DragSortOptions = {}) {
  const [drag, setDrag] = useState(null);    // { id, height } —— 原位置改画虚线框
  const [drop, setDrop] = useState(null);    // { zone, index } —— 落点
  const [moved, setMoved] = useState(null);  // 刚落位的卡片，闪一下
  const ghostRef = useRef(null);
  const layRef = useRef(layout);
  const cbRef = useRef<DragSortOptions>({});
  layRef.current = layout;
  cbRef.current = opts || {};

  const enabled = opts.enabled !== false;
  useLayoutEffect(() => {
    if (!enabled) {
      setDrag(null); setDrop(null); setMoved(null);
      return;
    }
    const s = { id: null, el: null, pointerId: null, timer: 0, raf: 0, sx: 0, sy: 0, ox: 0, oy: 0, active: false, pending: false,
      lx: 0, ly: 0, vy: 0, dir: '', loop: 0, scrollEl: null };

    // 卡片本身不带滚动，往上找到真正在滚的那一层（面板里是 <main>，外部嵌入时可能是 window）
    const scrollBox = (el) => {
      let n = el && el.parentElement;
      while (n && n !== document.documentElement && n !== document.body) {
        const st = getComputedStyle(n);
        if (/(auto|scroll|overlay)/.test(st.overflowY) && n.scrollHeight - n.clientHeight > 4) return n;
        n = n.parentElement;
      }
      return null;
    };
    const scrollTopOf = () => (s.scrollEl ? s.scrollEl.scrollTop : (window.scrollY || 0));
    const scrollBy = (dy) => {
      if (s.scrollEl) s.scrollEl.scrollTop += dy; else window.scrollBy(0, dy);
    };

    const stopClick = () => {
      let done = false;
      const stop = (ev) => {
        if (done) return;
        done = true;
        ev.preventDefault(); ev.stopPropagation();
        window.removeEventListener('click', stop, true);
      };
      window.addEventListener('click', stop, true);
      setTimeout(() => window.removeEventListener('click', stop, true), 180);
    };

    // 指针跑出滚动区（页头、页脚、屏幕外）时按容器边缘算落点：
    // 否则 elementFromPoint 一会命中卡片一会命中页头，指示线忽隐忽现，看着就是抽搐
    const clampIntoView = (x, y) => {
      const r = s.scrollEl ? s.scrollEl.getBoundingClientRect()
        : { top: 0, bottom: window.innerHeight, left: 0, right: window.innerWidth };
      return [
        Math.min(Math.max(x, r.left + 10), r.right - 10),
        Math.min(Math.max(y, r.top + 10), r.bottom - 10),
      ];
    };

    const targetAt = (x, y): DropTarget | null => {
      const [cx, cy] = clampIntoView(x, y);
      const z = zoneUnder(cx, cy);
      return z ? { zone: z.dataset.dropzone, ...dropInsertionOf(z, cx, cy, s.id) } : null;
    };
    // 只算落点，不挪浮层：自动滚动时指针没动，浮层也不该动
    const paintDrop = (x, y) => {
      const t = targetAt(x, y);
      setDrop((prev) => (prev && t && prev.zone === t.zone && prev.index === t.index &&
        prev.markerId === t.markerId && prev.markerSide === t.markerSide ? prev : t));
    };

    const paint = (x, y) => {
      s.lx = x; s.ly = y;
      const g = ghostRef.current;
      if (g) g.style.transform = `translate3d(${Math.round(x - s.ox)}px, ${Math.round(y - s.oy)}px, 0) rotate(.35deg)`;
      paintDrop(x, y);
      autoScroll();
    };

    /* 拖到「滚动条」里才滚 —— 取代原来的边缘热区。
       条是横跨整宽的一条隐形带子（DOM 里一直在，靠 body.nas-dragging 显隐），
       指针进去就持续滚，离开立刻停；真滚不动了才把条压暗，不做任何预判。 */
    const SPEED_MIN = 6, SPEED_MAX = 16;   // 像素/帧：进条处 6，贴到外沿 16
    const bars = { up: null, down: null };
    const readBars = () => {
      bars.up = document.querySelector('[data-drag-scroll="up"]');
      bars.down = document.querySelector('[data-drag-scroll="down"]');
    };
    // 命中判定：指针纵向落在条内、横向落在条内 —— 条横跨整宽，所以不挑左右
    const barAt = (dir) => {
      const el = bars[dir];
      if (!el) return null;
      const r = el.getBoundingClientRect();
      if (r.height < 2) return null;
      if (s.ly < r.top || s.ly > r.bottom) return null;
      if (s.lx < r.left - 2 || s.lx > r.right + 2) return null;
      return r;
    };
    const tick = () => {
      s.loop = 0;
      if (!s.active || !s.vy) return;
      const before = scrollTopOf();
      scrollBy(s.vy);
      if (scrollTopOf() === before) {               // 已经到顶/到底：停，并把条压暗
        s.vy = 0;
        if (s.dir && bars[s.dir]) bars[s.dir].classList.add('is-off');
        return;
      }
      paintDrop(s.lx, s.ly);
      s.loop = requestAnimationFrame(tick);
    };
    const autoScroll = () => {
      if (!s.active) return;
      if (!bars.up || !bars.down) readBars();
      if (!bars.up) return;
      let v = 0, dir = '';
      const upR = barAt('up'), downR = barAt('down');
      const r = upR || downR;
      if (r) {
        dir = upR ? 'up' : 'down';
        // 越靠近屏幕外沿越快：进条处 6px/帧，贴到外沿 16px/帧
        const k = Math.min(1, Math.max(0, dir === 'up' ? 1 - (s.ly - r.top) / r.height : (s.ly - r.top) / r.height));
        v = dir === 'up' ? -(SPEED_MIN + (SPEED_MAX - SPEED_MIN) * k) : (SPEED_MIN + (SPEED_MAX - SPEED_MIN) * k);
        bars[dir].classList.remove('is-off');            // 重新进条，先复位
        if (bars[dir === 'up' ? 'down' : 'up']) bars[dir === 'up' ? 'down' : 'up'].classList.remove('is-off');
      } else if (bars.up) {
        bars.up.classList.remove('is-off');
        bars.down.classList.remove('is-off');
      }
      s.vy = Math.round(v);
      s.dir = dir;
      if (s.vy && !s.loop) s.loop = requestAnimationFrame(tick);
    };

    const finish = () => {
      cancelAnimationFrame(s.raf); cancelAnimationFrame(s.loop);
      s.raf = s.loop = 0; s.vy = 0;
      document.body.classList.remove('nas-dragging');
      if (bars.up) bars.up.classList.remove('is-off');
      if (bars.down) bars.down.classList.remove('is-off');
      if (ghostRef.current) { ghostRef.current.remove(); ghostRef.current = null; }
      const was = s.active;
      s.active = false; s.pending = false; s.id = null; s.el = null; s.pointerId = null;
      setDrag(null); setDrop(null);
      if (was) stopClick();      // 松手后紧跟的 click 不该再打开链接
      return was;
    };

    const start = () => {
      const el = s.el;
      if (!el || !document.body.contains(el)) return finish();
      const r = el.getBoundingClientRect();
      s.active = true; s.pending = false;
      s.ox = s.sx - r.left; s.oy = s.sy - r.top;
      s.scrollEl = scrollBox(el);
      s.vy = 0;
      readBars();

      const g = document.createElement('div');
      g.className = 'nas-ghost';
      g.inert = true;
      g.setAttribute('aria-hidden', 'true');
      g.style.width = `${r.width}px`;
      g.style.height = `${r.height}px`;
      const clone = el.cloneNode(true);
      clone.removeAttribute('tabindex');
      clone.removeAttribute('id');
      g.appendChild(clone);
      document.body.appendChild(g);
      ghostRef.current = g;

      document.body.classList.add('nas-dragging');
      setDrag({ id: s.id, height: r.height });
      paint(s.sx, s.sy);
      if (navigator.vibrate) navigator.vibrate(8);
    };

    const onDown = (e) => {
      if (e.button > 0 || !e.isPrimary || s.pointerId !== null) return;
      if (e.target.closest('input,textarea,select,[contenteditable],[role=dialog]')) return;
      if (cbRef.current.blocked && cbRef.current.blocked()) return;
      const card = e.target.closest('[data-group-id]');
      if (!card) return;
      s.id = card.dataset.groupId; s.el = card; s.pointerId = e.pointerId;
      s.sx = e.clientX; s.sy = e.clientY;
      s.pending = true; s.active = false;
      clearTimeout(s.timer);
      s.timer = setTimeout(start, e.pointerType === 'touch' ? 340 : 240);
    };

    const onMove = (e) => {
      if (e.pointerId !== s.pointerId) return;
      if (s.pending && !s.active) {
        if (Math.hypot(e.clientX - s.sx, e.clientY - s.sy) > 9) { clearTimeout(s.timer); s.pending = false; }
        return;
      }
      if (!s.active) return;
      e.preventDefault();
      s.lx = e.clientX; s.ly = e.clientY;
      if (s.raf) return;
      s.raf = requestAnimationFrame(() => { s.raf = 0; paint(s.lx, s.ly); });
    };

    const onUp = (e) => {
      if (e.pointerId !== s.pointerId) return;
      clearTimeout(s.timer); s.pending = false;
      if (!s.active) { s.id = null; s.el = null; s.pointerId = null; return; }
      // A final pointer move can arrive just before release, without a paint frame.
      const t = targetAt(e.clientX, e.clientY), id = s.id;
      finish();
      if (t && id && layRef.current.placeGroup(id, t.zone, t.index)) {
        setMoved(id);
        setTimeout(() => setMoved(null), 720);
      }
      cbRef.current.onDrop?.(id, t);
    };

    const abortGesture = () => {
      clearTimeout(s.timer);
      if (s.active) finish();
      else { s.pending = false; s.id = null; s.el = null; s.pointerId = null; }
    };
    const onCancel = (e) => { if (e.pointerId === s.pointerId) abortGesture(); };
    const onEsc = (e) => {
      if (!s.active || e.key !== 'Escape') return;
      e.preventDefault(); e.stopPropagation();
      finish();
    };
    const onTouchMove = (e) => { if (s.active && e.cancelable) e.preventDefault(); };
    const onCtx = (e) => { if (s.active || s.pending) e.preventDefault(); };
    // 拖拽中也能滚：关掉顶部自动滚之后，鼠标用户靠滚轮回页首，指针不用顶屏幕边
    const onWheel = (e) => {
      if (!s.active) return;
      e.preventDefault();
      scrollBy(e.deltaY);
      paintDrop(s.lx, s.ly);
    };

    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('pointermove', onMove, { passive: false, capture: true });
    window.addEventListener('pointerup', onUp, true);
    window.addEventListener('pointercancel', onCancel, true);
    window.addEventListener('touchmove', onTouchMove, { passive: false });
    window.addEventListener('contextmenu', onCtx);
    window.addEventListener('wheel', onWheel, { passive: false });
    window.addEventListener('keydown', onEsc);
    window.addEventListener('blur', abortGesture);
    return () => {
      clearTimeout(s.timer); cancelAnimationFrame(s.raf); cancelAnimationFrame(s.loop);
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', onUp, true);
      window.removeEventListener('pointercancel', onCancel, true);
      window.removeEventListener('touchmove', onTouchMove);
      window.removeEventListener('contextmenu', onCtx);
      window.removeEventListener('wheel', onWheel);
      window.removeEventListener('keydown', onEsc);
      window.removeEventListener('blur', abortGesture);
      document.body.classList.remove('nas-dragging');
      if (ghostRef.current) { ghostRef.current.remove(); ghostRef.current = null; }
    };
  }, [enabled]);

  return { drag, drop, moved };
}

// 拖拽状态单独走一条 context：落点一变就重渲染，不该把整页 widget 一起带进去
const SortCtx = React.createContext(null);
const useSort = () => React.useContext(SortCtx);

/* 拖拽时的上下滚动条：绝对定位、零占位。
   平时 opacity:0 + pointer-events:none，不进文档流、不挤卡片、不挡点击；
   只在 body.nas-dragging 期间淡入，给「拖到这儿会滚」一个落点提示。 */
const DragBar = ({ dir }) => (
  <div className={`nas-dragbar nas-dragbar-${dir}`} data-drag-scroll={dir} aria-hidden="true">
    <span className="nas-dragbar-pill">
      <Icon name={dir === 'up' ? 'arrowUp' : 'arrowDown'} className="h-3.5 w-3.5" />
      {dir === 'up' ? '往上' : '往下'}
    </span>
  </div>
);

export {
  PanelCtx, usePanel, H_NEIGHBOR, dropInsertionOf,
  useDragSort, SortCtx, useSort, DragBar,
};
