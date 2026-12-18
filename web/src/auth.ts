import { useCallback, useEffect, useRef, useState } from 'react';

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
  configured: boolean;
  authenticated: boolean;
  autoLoginSuppressed: boolean;
  user: PanelUser | null;
  configurationError: string | null;
  error: string | null;
};

const initialState: AuthState = {
  loading: true,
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
  checkTimeoutMs?: number;
};

export function createAuthLifecycle({ request, navigate, update, checkTimeoutMs = AUTH_CHECK_TIMEOUT_MS }: AuthIO) {
  let active = true;
  let check: { controller: AbortController; deadline: ReturnType<typeof setTimeout> } | null = null;
  let signingOut: Promise<void> | null = null;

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
      authenticated: false,
      user: null,
      error: current.autoLoginSuppressed ? current.error : EXPIRED,
    }));
  }

  function checkFailure(message: string) {
    update((current) => ({ ...initialState, loading: false,
      autoLoginSuppressed: current.autoLoginSuppressed, error: message }));
  }

  async function refresh() {
    if (!active || signingOut) return;
    cancelCheck();
    const controller = new AbortController();
    const current = () => active && check?.controller === controller;
    const deadline = setTimeout(() => {
      if (!current()) return;
      cancelCheck();
      checkFailure('验证登录状态超时，请重试。');
    }, checkTimeoutMs);
    check = { controller, deadline };
    update((state) => ({ ...state, loading: true, error: null }));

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
        return;
      }
      if (!response.ok) throw new Error('无法读取登录状态（HTTP ' + response.status + '）');
      const result = await response.json();
      if (!current()) return;
      update((state) => ({
        loading: false,
        configured: Boolean(result.configured),
        authenticated: Boolean(result.authenticated),
        autoLoginSuppressed: !result.authenticated && state.autoLoginSuppressed,
        user: result.user || null,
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

  function login() {
    if (!active || signingOut) return;
    cancelCheck();
    navigate('/api/auth/login');
  }

  function logout(): Promise<void> {
    if (!active) return Promise.resolve();
    if (signingOut) return signingOut;
    // Give the explicit logout priority over an older probe and any refresh while it is pending.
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
        const result = await response.json();
        if (!active) return;
        update((state) => ({
          ...state,
          loading: false,
          authenticated: false,
          autoLoginSuppressed: true,
          user: null,
          error: null,
        }));
        if (result.logout_url) navigate(result.logout_url);
      } catch (error) {
        if (!active) return;
        update((state) => ({ ...state, loading: false }));
        throw error;
      } finally {
        signingOut = null;
      }
    });
    return signingOut;
  }

  return {
    refresh, login, logout, expired,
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
    const auth = createAuthLifecycle({
      update: setState,
      request: (url, init) => fetch(url, init),
      navigate: (url) => window.location.assign(url),
    });
    lifecycle.current = auth;
    window.addEventListener('nas:auth-expired', auth.expired);
    void auth.refresh();
    return () => {
      lifecycle.current = null;
      window.removeEventListener('nas:auth-expired', auth.expired);
      auth.dispose();
    };
  }, []);

  const refresh = useCallback(() => lifecycle.current?.refresh(), []);
  const login = useCallback(() => lifecycle.current?.login(), []);
  const logout = useCallback(() => lifecycle.current?.logout() ?? Promise.resolve(), []);
  return { ...state, refresh, login, logout };
}
