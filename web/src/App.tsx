import {MusicSourceProvider} from './music-source';
import React, { useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo } from 'react';
import { CONFIG } from './config';
import { LiveOwnerContext, store, useMode } from './store';
import { markPanelLogin } from './session-tabs';
import { useAuth, type PanelUser } from './auth';
import { firstUseAuthStatus } from './first-use';
import { useLayout } from './layout';
import { useDragSort, PanelCtx, SortCtx, DragBar, H_NEIGHBOR } from './sort';
import { useInputMode, useInput } from './input';
import { Icon } from './primitives';
import { BrowserBridgeLaunchPage } from './browser-bridge-launch';
import { LayoutStatus, SettingsPage } from './settings';
import { navigatePanel, panelView } from './panel-navigation';
import { CardRenameDialog } from './card-rename-dialog';
import type { Group } from './types';
import {
  Sidebar, MobileHeader, BottomNav, CommandPalette, AddCardDialog, HelpOverlay, Workspace,
} from './shell';

// The service registry and administrative forms are only needed on this route.
const ServiceCenter = React.lazy(() => import('./services')
  .then(module => ({ default: module.ServiceCenter }))
  .catch(() => ({ default: () => (
    <section role="alert" className="space-y-3">
      <h1 className="text-xl font-semibold">服务中心</h1>
      <p className="text-sm text-slate-300">暂时无法加载服务中心。请检查网络，或刷新页面获取最新版本。</p>
      <button type="button" className="focus-ring rounded-lg bg-accent px-4 py-2 text-sm text-slate-950"
        onClick={() => window.location.reload()}>刷新页面</button>
    </section>
  ) })));

const MoveHint = ({ name, onDone, onCancel }) => (
  <div className="pointer-events-none fixed inset-x-0 bottom-20 z-40 flex justify-center px-4 lg:bottom-5">
    <div data-move-hint className="fade pointer-events-auto flex max-w-full items-center gap-2 rounded-2xl border border-accent/40 bg-slate-900 px-3 py-2 shadow-lg">
      <Icon name="move" className="h-4 w-4 shrink-0 text-accent" />
      <span className="min-w-0 truncate text-[12px] text-slate-300">
        移动 <span className="font-medium text-slate-100">{name}</span>
        <span className="ml-1.5 hidden text-[11px] text-slate-500 sm:inline">方向键调整 · ⏎ 放下 · Esc 取消</span>
      </span>
      <button type="button" onClick={onDone}
        className="focus-ring ml-1 h-9 shrink-0 rounded-lg bg-accent px-3 text-xs font-medium text-slate-950 hover:bg-accent/85">放下</button>
      <button type="button" onClick={onCancel}
        className="focus-ring h-9 shrink-0 rounded-lg px-2 text-xs text-slate-400 transition-colors hover:bg-slate-800 hover:text-slate-200">取消</button>
    </div>
  </div>
);

type CarryState = { id: string; view: string; name: string; target: { zone: Group['zone']; index: number } | null };

const PanelApp = ({ user, onLogout, suspended }: { user: PanelUser; onLogout: () => Promise<void>; suspended: boolean }) => {
  const [view, setViewState] = useState(() => panelView(window.location.hash));
  const mainRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (mainRef.current) mainRef.current.scrollTop = 0;
    const name = CONFIG.nav.find(n => n.id === view)?.name;
    document.title = name ? name + ' · ' + CONFIG.meta.name : CONFIG.meta.name;
    return () => { document.title = CONFIG.meta.name; };
  }, [view]);
  const [registrationRequested, setRegistrationRequested] = useState(false);
  const [search, setSearch] = useState(false);
  const [edit, setEdit] = useState(false);
  const [dialog, setDialog] = useState(null);
  const renaming = dialog?.mode === 'rename';
  const layoutDialogOpen = Boolean(dialog);
  const finishEditRef = useRef<HTMLButtonElement>(null);
  const [carry, setCarry] = useState<CarryState | null>(null);
  const carryRef = useRef<CarryState | null>(null);
  const updateCarry = useCallback((next: CarryState | null) => {
    carryRef.current = next;
    setCarry(next);
  }, []);
  const mode = useMode();
  const layout = useLayout(user.id, !suspended);

  useLayoutEffect(() => {
    if (suspended) return;
    store.start(user.id);
    return () => store.stop();
  }, [user.id, suspended]);

  // 搬运中不让鼠标再起拖拽，否则两套逻辑会互相踩
  const dragSort = useDragSort(layout, { enabled: !suspended, blocked: () => !!carryRef.current });

  const focusCard = useCallback((id: string, reveal = false) => {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const el = Array.from(document.querySelectorAll<HTMLElement>('[data-group-id]')).find((card) => card.dataset.groupId === id);
      if (!el) return;
      el.focus({ preventScroll: true });
      if (reveal) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }));
  }, []);

  // 焦点正好落在卡片本身时，确认键进入搬运；落在卡内按钮/链接上则让它正常点
  const startCarry = () => {
    const el = document.activeElement;
    if (!(el instanceof HTMLElement) || el === document.body) return false;
    const card = el.closest<HTMLElement>('[data-group-id]');
    if (!card || card !== el) return false;
    const info = layout.info(card.dataset.groupId);
    if (!info) return false;
    updateCarry({
      id: card.dataset.groupId, view: info.view, target: null,
      name: el.getAttribute('aria-label') || '卡片',
    });
    return true;
  };

  const endCarry = (keep) => {
    const c = carryRef.current;
    if (!c) return false;
    updateCarry(null);
    const saved = layout.info(c.id);
    if (keep && c.target && saved?.view === view && c.view === view &&
        (saved.zone !== c.target.zone || saved.index !== c.target.index)) {
      layout.placeGroup(c.id, c.target.zone, c.target.index);
    }
    focusCard(c.id);
    return true;
  };

  const previewGroups = useCallback((c: CarryState | null) =>
    c?.target && c.view === view ? layout.previewPlaceGroup(c.id, c.target.zone, c.target.index) : layout.groups,
  [layout, view]);
  const visibleGroups = useMemo(() => previewGroups(carry), [previewGroups, carry]);

  const carryMove = (dir) => {
    const c = carryRef.current;
    if (!c) return false;
    const groups = previewGroups(c);
    const info = layout.info(c.id, groups);
    if (!info || info.view !== view) return true;
    const preview = (zone: Group['zone'], index: number) => updateCarry({ ...c, target: { zone, index } });
    if (dir === 'up' || dir === 'down') {
      const j = info.index + (dir === 'up' ? -1 : 1);
      if (j < 0 || j >= info.total) return true;      // 到边了，把按键吃掉，别让焦点跑掉
      preview(info.zone, j);
    } else {
      // 主区是 4 轨网格，左右先在区内挪一格；挪到头上才跨区
      const step = dir === 'left' ? -1 : 1;
      const j = info.index + step;
      if (j >= 0 && j < info.total) {
        preview(info.zone, j);
      } else {
        const target = (H_NEIGHBOR[info.zone] || {})[dir];
        if (!target) return true;
        preview(target, Math.min(info.index, layout.countIn(target, info.view, groups)));
      }
    }
    focusCard(c.id, true);
    return true;
  };

  const carrying = Boolean(carry);
  useEffect(() => {
    if (!carrying) return;
    document.body.dataset.carry = '1';
    return () => { document.body.removeAttribute('data-carry'); };
  }, [carrying]);

  // 搬运时点空白处 = 放下（保留位置）
  useEffect(() => {
    if (!carry) return;
    const onDown = (e) => { if (!e.target.closest('[data-group-id], [data-move-hint]')) endCarry(true); };
    window.addEventListener('pointerdown', onDown, true);
    return () => window.removeEventListener('pointerdown', onDown, true);
  }, [carry]);

  // hash 路由：刷新保持当前页，也方便直接分享 #media
  const setView = useCallback((v: string) => {
    setRegistrationRequested(false);
    setViewState(navigatePanel(window, v));
  }, []);

  useEffect(() => {
    const restoreView = () => {
      setRegistrationRequested(false);
      setViewState(panelView(window.location.hash));
    };
    window.addEventListener('popstate', restoreView);
    window.addEventListener('hashchange', restoreView);
    return () => {
      window.removeEventListener('hashchange', restoreView);
      window.removeEventListener('popstate', restoreView);
    };
  }, []);

  const layoutView = view !== 'services' && view !== 'settings';
  useEffect(() => {
    if (!layoutView) { setEdit(false); setDialog(null); }
    if (carryRef.current && carryRef.current.view !== view) updateCarry(null);
  }, [layoutView, view, updateCarry]);
  const [help, setHelp] = useState(false);
  const inputMode = useInputMode();

  // 方向键 / 手柄 / 遥控器统一走这里；⌘K 仍在 keydown 里单独处理（带修饰键，输入层不管）
  useInput({
    // 搬运模式接管方向键与确认键，其余时候返回 false 让空间导航照常工作
    onMove: (dir) => (carryRef.current ? carryMove(dir) : false),
    onEnter: () => (carryRef.current ? endCarry(true) : startCarry()),
    onBack: () => {
      if (carryRef.current) { endCarry(false); return; }
      if (dialog) { setDialog(null); return; }
      if (search) { setSearch(false); return; }
      if (help) { setHelp(false); return; }
      if (edit) { setEdit(false); }
    },
    onSearch: () => { if (!help && !layoutDialogOpen) setSearch((v) => !v); },
    onHelp: () => { if (!search && !layoutDialogOpen) setHelp((v) => !v); },
    onPage: (d) => {
      if (search || help || layoutDialogOpen || carryRef.current) return;
      const i = CONFIG.nav.findIndex((n) => n.id === view);
      const next = CONFIG.nav[(i + d + CONFIG.nav.length) % CONFIG.nav.length];
      if (next) setView(next.id);
    },
  }, !suspended);

  useLayoutEffect(() => {
    if (suspended) return;
    const onKey = (e) => {
      if (e.isComposing || e.keyCode === 229 || e.defaultPrevented || (!search && document.querySelector('dialog[open], [role="dialog"]'))) return;
      if (!layoutDialogOpen && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setSearch((v) => !v); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [layoutDialogOpen, suspended, search]);

  const ctx = useMemo(() => ({
    ...layout,
    groups: visibleGroups,
    edit,
    setEdit,
    view,
    carryId: carry && carry.id,
    openAdd: (zone, trigger: HTMLElement) => setDialog({ mode: 'widget', zone, trigger }),
    openRename: (group: Group, trigger: HTMLElement) =>
      setDialog({ mode: 'rename', groupId: group.id, title: group.name || '', trigger }),
    canManageServices: user.role === 'admin',
    openAddService: () => {
      if (user.role !== 'admin') return;
      setEdit(false); setView('services'); setRegistrationRequested(true);
    },
  }), [layout, visibleGroups, edit, view, carry, user.role, setView]);

  const exportConfig = () => {
    const blob = new Blob([layout.exportJSON()], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'nas-panel-layout.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const resetConfig = () => {
    if (window.confirm('恢复默认布局？界面上的增删改会全部丢弃。')) layout.reset();
  };

  return (
    <PanelCtx.Provider value={ctx}>
      <MusicSourceProvider><SortCtx.Provider value={dragSort}>
      <div className="relative flex h-full">
        <Sidebar view={view} onView={setView} onSearch={() => setSearch(true)} mode={mode}
          editing={edit} onEdit={layoutView ? () => setEdit((v) => !v) : undefined}
          inputMode={inputMode} onHelp={() => setHelp(true)} user={user} onLogout={onLogout} />
        <div className="relative z-10 flex min-w-0 flex-1 flex-col">
          <MobileHeader onSearch={() => setSearch(true)} mode={mode}
            editing={edit} onEdit={layoutView ? () => setEdit((v) => !v) : undefined} user={user} onView={setView} view={view} />
          <div className="relative flex min-h-0 flex-1 flex-col">
            <main ref={mainRef} className="min-h-0 flex-1 overflow-y-auto scroll-thin p-4 lg:p-6">
              <div className="mx-auto w-full max-w-[1680px] 3xl:max-w-[1960px]">

                {edit && layoutView && (
                  <div className="sticky top-0 z-30 mb-4 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-2xl border border-accent/25 bg-slate-900/95 px-4 py-3 backdrop-blur">
                    <Icon name="edit" className="h-4 w-4 shrink-0 text-accent" />
                    <span className="text-[12px] font-medium text-slate-200">编辑模式</span>
                    <LayoutStatus sync={layout.sync} retrySync={layout.retrySync} loadServerLayout={layout.loadServerLayout} />
                    <div className="ml-auto flex items-center gap-2">
                      <button type="button" onClick={exportConfig}
                        className="focus-ring flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-[12px] text-slate-400 transition-colors hover:bg-slate-800 hover:text-slate-200">
                        <Icon name="download" className="h-3.5 w-3.5" />导出配置
                      </button>
                      <button type="button" onClick={resetConfig} disabled={layout.isDefault}
                        className={`focus-ring flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-[12px] transition-colors ${
                          layout.isDefault ? 'cursor-not-allowed text-slate-700' : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'}`}>
                        <Icon name="trash" className="h-3.5 w-3.5" />恢复默认
                      </button>
                      <button type="button" ref={finishEditRef} onClick={() => setEdit(false)}
                        className="focus-ring h-8 rounded-lg bg-accent px-3 text-[12px] font-medium text-slate-950 transition-colors hover:bg-accent/85">
                        完成
                      </button>
                    </div>
                  </div>
                )}

                {view === 'services' ? (
                  <React.Suspense fallback={<p role="status" className="text-sm text-slate-400">正在加载服务中心…</p>}>
                    <ServiceCenter user={user} registrationRequested={registrationRequested}
                      onRegistrationOpened={() => setRegistrationRequested(false)} />
                  </React.Suspense>
                ) : view === 'settings' ?
                  <SettingsPage user={user} onServices={() => setView('services')}
                    onLogout={onLogout} previewImport={layout.previewImport} applyImport={layout.applyImport} onExport={exportConfig} onReset={resetConfig} isDefault={layout.isDefault}
                    sync={layout.sync} retrySync={layout.retrySync} loadServerLayout={layout.loadServerLayout} />
                  : <Workspace view={view} />}
              </div>
            </main>
            <DragBar dir="up" />
            <DragBar dir="down" />
          </div>
          <BottomNav view={view} onView={setView} />
        </div>
        <CommandPalette open={search} onClose={() => setSearch(false)} onView={setView} />
        {renaming ? <CardRenameDialog key={dialog.groupId} initialTitle={dialog.title}
          trigger={dialog.trigger}
          onClose={() => setDialog(null)}
          onRename={(name) => layout.patchGroup(dialog.groupId, { name })} />
          : dialog && <AddCardDialog state={dialog} fallbackFocus={finishEditRef} onClose={() => setDialog(null)} />}
        <HelpOverlay open={help} onClose={() => setHelp(false)} inputMode={inputMode} />
        {carry && (
          <MoveHint name={carry.name} onDone={() => endCarry(true)} onCancel={() => endCarry(false)} />
        )}
      </div>
      </SortCtx.Provider></MusicSourceProvider>
    </PanelCtx.Provider>
  );
};


const AuthScreen = ({ children }) => (
  <main className="flex min-h-screen items-center justify-center bg-slate-950 px-4 py-8 text-slate-100">
    <div className="w-full max-w-md rounded-3xl border border-slate-800 bg-slate-900/80 p-6 shadow-lg">
      <div className="mb-6 flex items-center gap-3">
        <span className="grid h-11 w-11 place-items-center rounded-2xl bg-accent/10 text-accent">
          <Icon name="server" className="h-6 w-6" />
        </span>
        <div>
          <div className="text-lg font-semibold">NAS Panel</div>
          <div className="text-xs text-slate-500">安全登录</div>
        </div>
      </div>
      {children}
    </div>
  </main>
);

const App = () => {
  const auth = useAuth();
  const authError = new URLSearchParams(window.location.search).get('auth_error');

  // Transparent OIDC entry: an existing IdP session returns straight to the panel.
  // The identity provider only displays its credential/MFA screen when interaction is required.
  useEffect(() => {
    if (!auth.loading && auth.configured && !auth.authenticated && !auth.autoLoginSuppressed && !authError) {
      const next = window.location.pathname + window.location.hash;
      markPanelLogin(window);
      window.location.replace('/api/auth/login?next=' + encodeURIComponent(next));
    }
  }, [auth.loading, auth.configured, auth.authenticated, auth.autoLoginSuppressed, authError]);

  const suspended = auth.loading && auth.peerRevalidating && auth.authenticated && !!auth.user;
  if (!suspended && (auth.loading || (auth.configured && !auth.authenticated && !auth.autoLoginSuppressed && !authError))) {
    return <AuthScreen>
      <div className="py-8 text-center text-sm text-slate-400">正在验证登录状态…</div>
    </AuthScreen>;
  }

  if (!auth.authenticated || !auth.user) {
    const screen = firstUseAuthStatus(auth);
    return <AuthScreen>
      <h1 className="text-xl font-semibold">
        {screen === 'signed-out' ? '已退出登录' : screen === 'login-failed' ? '暂时无法登录' :
          screen === 'unconfigured' ? '面板尚未完成配置' : '暂时无法确认登录状态'}
      </h1>
      {auth.autoLoginSuppressed ? (
        <p className="mt-2 text-sm leading-6 text-slate-400">当前 NAS Panel 会话已结束。</p>
      ) : screen === 'login-failed' ? (
        <p className="mt-2 text-sm leading-6 text-slate-400">
          身份认证已配置，但本次登录没有完成。请先重试；若仍失败，请管理员检查认证入口和登录回调地址。
        </p>
      ) : screen === 'unconfigured' ? (
        <div className="mt-4 rounded-xl border border-amber-500/30 bg-amber-500/10 p-3">
          <div className="text-sm font-medium text-amber-200">尚未配置 OIDC 身份认证</div>
          <p className="mt-1 text-xs leading-5 text-amber-100/70">
            Compose 部署请检查面板项目的环境变量，源码部署请检查 server/.env。
            请按 README 填写纯净版的 OIDC 参数与两项密钥，再重启面板。整合版请检查首次初始化日志。
          </p>
          {auth.configurationError && (
            <p className="mt-2 break-words font-mono text-[10px] leading-5 text-amber-100/60">
              {auth.configurationError}
            </p>
          )}
        </div>
      ) : (
        <p className="mt-2 text-sm leading-6 text-slate-400">
          目前没有读到有效的登录状态，不能判断是否缺配置。请先重新检查；如果仍失败，请管理员查看 Panel 容器与代理的状态。
        </p>
      )}
      {auth.error && (
        <div className="mt-4 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">
          {auth.error}
        </div>
      )}
      {auth.configured ? (
        <div className="mt-6 flex gap-2">
          <button type="button" onClick={auth.login}
            className="focus-ring flex-1 rounded-xl bg-accent px-4 py-3 text-sm font-semibold text-slate-950 transition-opacity hover:opacity-90">
            {auth.autoLoginSuppressed ? '重新进入面板' : '重试登录'}
          </button>
          <button type="button" onClick={auth.refresh}
            className="focus-ring rounded-xl border border-slate-700 px-4 py-3 text-sm text-slate-300 hover:bg-slate-800">
            刷新
          </button>
        </div>
      ) : (
        <button type="button" onClick={auth.refresh}
          className="focus-ring mt-6 w-full rounded-xl border border-slate-700 px-4 py-3 text-sm text-slate-300 hover:bg-slate-800">
          重新检查配置
        </button>
      )}
    </AuthScreen>;
  }

  // Exact, local app-launch route, only server-projected reviewed service
  // records can activate a bridge. Never drive a destination from the URL.
  const launch = /^\/bridge-launch\/([0-9a-f]{32})$/.exec(window.location.pathname);
  if (launch) return suspended ? <AuthScreen><p>正在重新验证登录状态…</p></AuthScreen> :
    <BrowserBridgeLaunchPage enabled={true} userId={auth.user.id} serviceId={launch[1]}/>;
  // Keep same-account edits mounted but invisible and inaccessible until the
  // server verifies the session. A different user mounts a fresh workspace.
  return <>
    <div className="h-full" hidden={suspended} aria-hidden={suspended || undefined} style={suspended ? { display: 'none' } : undefined}>
      <LiveOwnerContext.Provider value={suspended ? null : auth.user.id}>
        <PanelApp key={auth.user.id} user={auth.user} onLogout={auth.logout} suspended={suspended} />
      </LiveOwnerContext.Provider>
    </div>
    {suspended && <AuthScreen>
      <div role="status" className="py-8 text-center text-sm text-slate-400">正在重新验证登录状态…</div>
    </AuthScreen>}
  </>;
};

export { App };
