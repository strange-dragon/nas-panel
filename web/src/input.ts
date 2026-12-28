import { useEffect, useLayoutEffect, useRef, useState } from 'react';

const NAV_SEL = 'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';

// 有弹窗时把导航限制在弹窗内（同时天然形成焦点陷阱）
const navRoot = () => document.querySelector('[role="dialog"]') || document.getElementById('root');

type Direction = 'up' | 'down' | 'left' | 'right';
type InputHandlers = {
  onMove?: (direction: Direction) => boolean | void;
  onEnter?: () => boolean | void;
  onBack?: () => void;
  onSearch?: () => void;
  onHelp?: () => void;
  onPage?: (step: number) => void;
};

function navList(): HTMLElement[] {
  const root = navRoot();
  if (!root) return [];
  const out: HTMLElement[] = [];
  for (const el of root.querySelectorAll(NAV_SEL)) {
    if (!(el instanceof HTMLElement) || el.matches(':disabled') || el.getAttribute('tabindex') === '-1') continue;
    if (el.checkVisibility && !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) continue;
    out.push(el);
  }
  return out;
}

const _ovl = (a, b, axis) => (axis === 'y'
  ? Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)
  : Math.min(a.right, b.right) - Math.max(a.left, b.left));

// 主轴取边缘间距（大卡片不会挡住邻居），次轴取中心偏移，同列/同行给折扣
function navNearest(from, dir) {
  const a = from.getBoundingClientRect();
  const ax = (a.left + a.right) / 2, ay = (a.top + a.bottom) / 2;
  let best = null, bestScore = Infinity;
  for (const el of navList()) {
    if (el === from || el.contains(from) || from.contains(el)) continue;
    const b = el.getBoundingClientRect();
    const bx = (b.left + b.right) / 2, by = (b.top + b.bottom) / 2;
    let primary, perp, axis;
    if (dir === 'left')       { if (bx >= ax - 1) continue; primary = a.left - b.right;  perp = Math.abs(by - ay); axis = 'y'; }
    else if (dir === 'right') { if (bx <= ax + 1) continue; primary = b.left - a.right;  perp = Math.abs(by - ay); axis = 'y'; }
    else if (dir === 'up')    { if (by >= ay - 1) continue; primary = a.top - b.bottom;  perp = Math.abs(bx - ax); axis = 'x'; }
    else                      { if (by <= ay + 1) continue; primary = b.top - a.bottom;  perp = Math.abs(bx - ax); axis = 'x'; }
    const shared = _ovl(a, b, axis);
    const score = Math.max(0, primary) + perp * 2.2 - (shared > 0 ? Math.min(shared, 200) * 0.2 : 0);
    if (score < bestScore) { bestScore = score; best = el; }
  }
  return best;
}

function navFocus(el: HTMLElement | null, smooth = false) {
  if (!el) return false;
  el.focus({ preventScroll: true });
  const r = el.getBoundingClientRect();
  const pad = 28;
  // 只在跑出视口时滚动，连续移动不会一直抖
  if (r.top < pad || r.bottom > innerHeight - pad || r.left < pad || r.right > innerWidth - pad) {
    el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: smooth ? 'smooth' : 'auto' });
  }
  return true;
}

const navMove = (dir) => {
  const list = navList();
  if (!list.length) return;
  const cur = document.activeElement;
  if (!(cur instanceof HTMLElement) || !list.includes(cur)) {
    navFocus(dir === 'up' || dir === 'left' ? list[list.length - 1] : list[0]);
    return;
  }
  navFocus(navNearest(cur, dir));
};

const navEnter = () => {
  const el = document.activeElement;
  if (!(el instanceof HTMLElement) || el === document.body) { navMove('down'); return; }
  el.click();
};

const INPUT_MODE_LABEL = { mouse: '鼠标', key: '键盘', pad: '手柄', remote: '遥控器' };
const INPUT_MODE_ICON = { mouse: 'mouse', key: 'keyboard', pad: 'gamepad', remote: 'tv' };

function setInputMode(m) {
  if (document.body.dataset.inputMode === m) return;
  document.body.dataset.inputMode = m;
  window.dispatchEvent(new CustomEvent('nas:inputmode', { detail: m }));
}

function useInputMode() {
  const [m, setM] = useState(() => document.body.dataset.inputMode || 'mouse');
  useEffect(() => {
    const fn = (e) => setM(e.detail);
    window.addEventListener('nas:inputmode', fn);
    return () => window.removeEventListener('nas:inputmode', fn);
  }, []);
  return m;
}

function useInput(handlers: InputHandlers = {}, enabled = true) {
  const cb = useRef<InputHandlers>({});
  cb.current = handlers || {};

  useLayoutEffect(() => {
    if (!enabled) return;
    const KEY = {
      ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
      Enter: 'enter', ' ': 'enter',
      Escape: 'back', Backspace: 'back', GoBack: 'back', BrowserBack: 'back',
      '?': 'help', '/': 'search',
      PageUp: 'prev', PageDown: 'next',
    };
    // 安卓 TV / 机顶盒遥控器常常不发标准 key，只有 keyCode
    const CODE = { 4: 'back', 19: 'up', 20: 'down', 21: 'left', 22: 'right', 23: 'enter', 66: 'enter', 415: 'enter', 2008: 'help' };

    const inText = (el) => !!el && (
      (el.tagName === 'INPUT' && !/^(button|submit|checkbox|radio|range)$/i.test(el.type || '')) ||
      el.tagName === 'TEXTAREA' || el.isContentEditable
    );

    const onKey = (e) => {
      if (e.isComposing || e.keyCode === 229 || e.metaKey || e.ctrlKey || e.altKey) return;   // 系统快捷键不拦
      if (e.defaultPrevented) return;                   // 命令面板等已自行处理
      const byCode = CODE[e.keyCode];
      const intent = KEY[e.key] || byCode;
      if (!intent) return;

      // Backspace edits text. Native selects and sliders own their arrow keys.
      if (inText(e.target) && (intent !== 'back' || e.key === 'Backspace')) return;
      if (e.target instanceof HTMLSelectElement || (e.target instanceof HTMLInputElement &&
          ['range', 'radio'].includes(e.target.type))) return;
      if (intent === 'enter' && e.repeat) return;       // 长按不连点

      if (byCode) setInputMode('remote'); else setInputMode('key');

      switch (intent) {
        case 'up': case 'down': case 'left': case 'right':
          e.preventDefault();
          // 搬运模式下由上层接管方向键，否则走空间导航
          if (!cb.current.onMove || !cb.current.onMove(intent)) navMove(intent);
          break;
        case 'enter':
          e.preventDefault();
          if (!cb.current.onEnter || !cb.current.onEnter()) navEnter();
          break;
        case 'back':
          cb.current.onBack?.(); break;
        case 'search':
          e.preventDefault(); cb.current.onSearch?.(); break;
        case 'help':
          e.preventDefault(); cb.current.onHelp?.(); break;
        case 'prev': cb.current.onPage?.(-1); break;
        case 'next': cb.current.onPage?.(1); break;
      }
    };

    /* ---- 手柄：rAF 轮询，十字键优先，其次左摇杆（死区 0.55） ---- */
    const DIR_BTN: Record<number, Direction> = { 12: 'up', 13: 'down', 14: 'left', 15: 'right' };
    const ACT_BTN = { 0: 'enter', 1: 'back', 3: 'search', 8: 'help', 9: 'help', 4: 'prev', 6: 'prev', 5: 'next', 7: 'next' };
    let raf = 0, dir = null, holdAt = 0, repAt = 0;
    const prev = {};

    const tick = () => {
      raf = requestAnimationFrame(tick);
      const pads = navigator.getGamepads ? navigator.getGamepads() : null;
      if (!pads) return;
      let gp = null;
      for (const p of pads) if (p && p.connected) { gp = p; break; }
      if (!gp) { dir = null; for (const k in prev) prev[k] = false; return; }

      let d = null;
      for (const i in DIR_BTN) if (gp.buttons[i] && gp.buttons[i].pressed) { d = DIR_BTN[i]; break; }
      if (!d) {
        const ax = gp.axes[0] || 0, ay = gp.axes[1] || 0;
        if (Math.hypot(ax, ay) > 0.55) d = Math.abs(ax) > Math.abs(ay) ? (ax > 0 ? 'right' : 'left') : (ay > 0 ? 'down' : 'up');
      }

      const now = performance.now();
      if (d) {
        setInputMode('pad');
        const step = () => { if (!cb.current.onMove || !cb.current.onMove(d)) navMove(d); };
        if (d !== dir) { step(); dir = d; holdAt = now; repAt = now; }
        else if (now - holdAt > 380 && now - repAt > 110) { step(); repAt = now; }
      } else dir = null;

      for (const i in ACT_BTN) {
        const down = !!(gp.buttons[i] && gp.buttons[i].pressed);
        const was = !!prev[i];
        prev[i] = down;
        if (!down || was) continue;
        setInputMode('pad');
        const act = ACT_BTN[i];
        if (act === 'enter') { if (!cb.current.onEnter || !cb.current.onEnter()) navEnter(); }
        else if (act === 'back') cb.current.onBack?.();
        else if (act === 'search') cb.current.onSearch?.();
        else if (act === 'help') cb.current.onHelp?.();
        else if (act === 'prev') cb.current.onPage?.(-1);
        else cb.current.onPage?.(1);
      }
    };

    const onPointer = () => setInputMode('mouse');
    const onPadConnect = (e) => { if (e.gamepad && e.gamepad.connected) setInputMode('pad'); };

    window.addEventListener('keydown', onKey);
    window.addEventListener('pointerdown', onPointer, { passive: true });
    window.addEventListener('pointermove', onPointer, { passive: true });
    window.addEventListener('gamepadconnected', onPadConnect);
    raf = requestAnimationFrame(tick);

    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('pointerdown', onPointer);
      window.removeEventListener('pointermove', onPointer);
      window.removeEventListener('gamepadconnected', onPadConnect);
      cancelAnimationFrame(raf);
    };
  }, [enabled]);
}

export { NAV_SEL, navRoot, navList, navNearest, navFocus, navMove, navEnter,
  INPUT_MODE_LABEL, INPUT_MODE_ICON, setInputMode, useInputMode, useInput };
