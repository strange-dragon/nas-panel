import { useCallback, useEffect, useRef, useState } from 'react';

import { bindSessionTabs, markPanelLogin, tabLogoutPreference } from './session-tabs';

export type PanelUser = {
  id: string;
  username: string;
  name: string;
  email: string | null;
  groups: string[];
  role: 'admin' | 'member' | string;
};

type AuthState = {
  loading: boolean;
  peerRevalidating: boolean;
  configured: boolean;
  authenticated: boolean;
  autoLoginSuppressed: boolean;
  user: PanelUser | null;
  configurationError: string | null;
  error: string | null;
};

const initialState: AuthState = {
  loading: true,
  peerRevalidating: false,
  configured: false,
  authenticated: false,
  autoLoginSuppressed: false,
  user: null,
  configurationError: null,
  error: null,
};

const AUTH_CHECK_TIMEOUT_MS = 8_000;
const EXPIRED = '登录会话已过期，请重新登录。';

type AuthIO = {
  request: typeof fetch;
  navigate: (url: string) => void;
  update: (apply: (current: AuthState) => AuthState) => void;
  announce?: () => void;
  logoutPreference?: ReturnType<typeof tabLogoutPreference>;
  checkTimeoutMs?: number;
};

export function createAuthLifecycle({ request, navigate, update, announce, logoutPreference, checkTimeoutMs = AUTH_CHECK_TIMEOUT_MS }: AuthIO) {
  let active = true;
  let check: { controller: AbortController; deadline: ReturnType<typeof setTimeout>; peer: boolean } | null = null;
  let signingOut: Promise<void> | null = null;

  let pendingPeerCheck = false;

  function cancelCheck() {
    const previous = check;
    check = null; // Invalidate ownership before aborting; test transports can still deliver a result.
    if (previous) {
      clearTimeout(previous.deadline);
      previous.controller.abort();
    }
  }

  function expired() {
    if (!active) return;
    cancelCheck();
    const loading = signingOut !== null;
    update((current) => ({
      ...current,
      loading,
      peerRevalidating: false,
      authenticated: false,
      user: null,
      error: current.autoLoginSuppressed ? current.error : EXPIRED,
    }));
  }

  function checkFailure(message: string) {
    update((current) => ({ ...initialState, loading: false,
      autoLoginSuppressed: current.autoLoginSuppressed, error: message }));
  }

  async function read(peer: boolean) {
    if (!active || signingOut) return;
    peer ||= check?.peer === true;
    cancelCheck();
    const controller = new AbortController();
    const current = () => active && check?.controller === controller;
    const deadline = setTimeout(() => {
      if (!current()) return;
      cancelCheck();
      checkFailure('验证登录状态超时，请重试。');
    }, checkTimeoutMs);
    check = { controller, deadline, peer };
    update((state) => ({ ...state, loading: true,
      peerRevalidating: state.peerRevalidating || peer, error: null }));

    try {
      const response = await request('/api/auth/me', {
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!current()) return;
      if (response.status === 401) {
        // An expired session is different from missing permission or a failed connection.
        expired();
        if (peer) update((state) => ({ ...state, autoLoginSuppressed: true }));
        return;
      }
      if (!response.ok) throw new Error('无法读取登录状态（HTTP ' + response.status + '）');
      const result = await response.json();
      if (!current()) return;
      const user = result.configured === true && result.authenticated === true && typeof result.user?.id === 'string' && result.user.id.trim()
        ? result.user : null;
      if (user) logoutPreference?.set(false);
      const explicitLogout = result.configured === true && result.authenticated === false
        && logoutPreference?.isSet() === true;
      update((state) => ({
        loading: false,
        peerRevalidating: false,
        configured: Boolean(result.configured),
        authenticated: user !== null,
        autoLoginSuppressed: !user && (explicitLogout || state.autoLoginSuppressed || ((peer || state.peerRevalidating) && Boolean(result.configured))),
        user,
        configurationError: result.configuration_error || null,
        error: null,
      }));
    } catch (error) {
      if (current()) checkFailure(error instanceof Error ? error.message : '无法连接 NAS Panel 后端');
    } finally {
      if (current()) {
        clearTimeout(deadline);
        check = null;
      }
    }
  }

  function refresh() { return read(false); }

  function peerChanged() {
    if (signingOut) { pendingPeerCheck = true; return; }
    return read(true);
  }

  function login() {
    if (!active || signingOut) return;
    cancelCheck();
    logoutPreference?.set(false);
    navigate('/api/auth/login');
  }

  function logout(): Promise<void> {
    if (!active) return Promise.resolve();
    if (signingOut) return signingOut;
    // Give logout priority, but if it fails, revalidate any suspended workspace
    // before revealing it. An already-sent write still has server-side guards.
    if (check?.peer) pendingPeerCheck = true;
    cancelCheck();
    signingOut = Promise.resolve().then(async () => {
      try {
        const response = await request('/api/auth/logout', {
          method: 'POST',
          headers: { Accept: 'application/json' },
          credentials: 'same-origin',
        });
        if (!active) return;
        if (!response.ok) throw new Error('退出登录失败（HTTP ' + response.status + '）');
        logoutPreference?.set(true);
        announce?.(); // The successful POST has revoked the local session.
        const result = await response.json();
        if (!active) return;
        update((state) => ({
          ...state,
          loading: false,
          peerRevalidating: false,
          authenticated: false,
          autoLoginSuppressed: true,
          user: null,
          error: null,
        }));
        if (result.logout_url) navigate(result.logout_url);
      } catch (error) {
        if (!active) return;
        if (!pendingPeerCheck) update((state) => ({ ...state, loading: false, peerRevalidating: false }));
        throw error;
      } finally {
        signingOut = null;
        if (pendingPeerCheck) { pendingPeerCheck = false; void peerChanged(); }
      }
    });
    return signingOut;
  }

  return {
    refresh, login, logout, expired, peerChanged,
    dispose() {
      active = false;
      cancelCheck();
    },
  };
}

export function useAuth() {
  const [state, setState] = useState<AuthState>(initialState);
  const lifecycle = useRef<ReturnType<typeof createAuthLifecycle> | null>(null);

  useEffect(() => {
    const tabs = bindSessionTabs(window, () => { void lifecycle.current?.peerChanged(); });
    const auth = createAuthLifecycle({
      announce: tabs.announce,
      logoutPreference: tabLogoutPreference(window),
      update: setState,
      request: (url, init) => fetch(url, init),
      navigate: (url) => {
        if (url === '/api/auth/login') markPanelLogin(window);
        window.location.assign(url);
      },
    });
    lifecycle.current = auth;
    window.addEventListener('nas:auth-expired', auth.expired);
    void auth.refresh();
    return () => {
      lifecycle.current = null;
      window.removeEventListener('nas:auth-expired', auth.expired);
      tabs.dispose();
      auth.dispose();
    };
  }, []);

  const refresh = useCallback(() => lifecycle.current?.refresh(), []);
  const login = useCallback(() => lifecycle.current?.login(), []);
  const logout = useCallback(() => lifecycle.current?.logout() ?? Promise.resolve(), []);
  return { ...state, refresh, login, logout };
}
