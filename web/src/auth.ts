import { useCallback, useEffect, useState } from 'react';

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

export function useAuth() {
  const [state, setState] = useState<AuthState>(initialState);

  const refresh = useCallback(async () => {
    setState((current) => ({ ...current, loading: true, error: null }));
    try {
      const response = await fetch('/api/auth/me', {
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (!response.ok) throw new Error('无法读取登录状态（HTTP ' + response.status + '）');
      const result = await response.json();
      setState({
        loading: false,
        configured: Boolean(result.configured),
        authenticated: Boolean(result.authenticated),
        autoLoginSuppressed: false,
        user: result.user || null,
        configurationError: result.configuration_error || null,
        error: null,
      });
    } catch (error) {
      setState({
        loading: false,
        configured: false,
        authenticated: false,
        autoLoginSuppressed: false,
        user: null,
        configurationError: null,
        error: error instanceof Error ? error.message : '无法连接 NAS Panel 后端',
      });
    }
  }, []);

  useEffect(() => {
    void refresh();
    const onExpired = () => {
      setState((current) => ({
        ...current,
        loading: false,
        authenticated: false,
        autoLoginSuppressed: false,
        user: null,
        error: '登录会话已过期，请重新登录。',
      }));
    };
    window.addEventListener('nas:auth-expired', onExpired);
    return () => window.removeEventListener('nas:auth-expired', onExpired);
  }, [refresh]);

  const login = useCallback(() => {
    window.location.assign('/api/auth/login');
  }, []);

  const logout = useCallback(async () => {
    const response = await fetch('/api/auth/logout', {
      method: 'POST',
      headers: { Accept: 'application/json' },
      credentials: 'same-origin',
    });
    if (!response.ok) {
      throw new Error('退出登录失败（HTTP ' + response.status + '）');
    }
    const result = await response.json();
    if (result.logout_url) {
      window.location.assign(result.logout_url);
      return;
    }
    setState((current) => ({
      ...current,
      loading: false,
      authenticated: false,
      autoLoginSuppressed: true,
      user: null,
      error: null,
    }));
  }, []);

  return { ...state, refresh, login, logout };
}
