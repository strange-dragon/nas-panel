type ServiceBrowserTarget = { url: string; source: 'explicit' | 'server-fallback' };

export function serviceBrowserTarget(form: {
  adapter_id: string; visibility: string; public_url: string; base_url: string;
}): ServiceBrowserTarget | null {
  const explicit = form.public_url.trim();
  if (form.adapter_id === 'metax' || (!explicit && form.visibility !== 'admin')) return null;
  if (!explicit && form.adapter_id === 'docker') return null;
  const candidate = explicit || form.base_url.trim();
  if (!/^https?:\/\//i.test(candidate) || /[\s\\]/.test(candidate)) return null;
  try {
    const parsed = new URL(candidate);
    if (!parsed.hostname || parsed.username || parsed.password) return null;
    return { url: parsed.href, source: explicit ? 'explicit' : 'server-fallback' };
  } catch {
    return null;
  }
}

export function firstUseAuthStatus(auth: {
  autoLoginSuppressed: boolean; configured: boolean;
  configurationError: string | null; error: string | null;
}): 'signed-out' | 'login-failed' | 'unconfigured' | 'status-unavailable' {
  if (auth.autoLoginSuppressed) return 'signed-out';
  if (auth.configured) return 'login-failed';
  if (auth.configurationError && !auth.error) return 'unconfigured';
  return 'status-unavailable';
}
