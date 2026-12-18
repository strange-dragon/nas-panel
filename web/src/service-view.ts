import type { ServiceRecord } from './service-api';

// Only operate on services already authorized by the backend.
export const categoryLabels: Record<string, string> = {
  general: '通用', media: '影视', downloads: '下载', music: '音乐',
  infrastructure: '基础设施', games: '游戏',
};
type Entry = { name: string; adapter_id: string; favorite?: boolean };
type Manifest = { name: string; category: string };
export function filterServices<T extends Entry>(services: T[], manifests: Map<string, Manifest>,
  query: string, category: string, favoritesOnly: boolean): T[] {
  const term = query.trim().toLowerCase();
  return services.filter(service => {
    const manifest = manifests.get(service.adapter_id);
    const group = manifest?.category || 'general';
    return (!favoritesOnly || !!service.favorite) && (!category || category === group)
      && (!term || [service.name, service.adapter_id, manifest?.name, categoryLabels[group] || group]
        .some(value => value?.toLowerCase().includes(term)));
  }).sort((a, b) => Number(!!b.favorite) - Number(!!a.favorite) || a.name.localeCompare(b.name));
}

type CardAuthRecord = Pick<ServiceRecord, 'url' | 'credential_mode' | 'credentials_configured'>;
type AuthManifest = {
  credential_fields?: readonly unknown[];
  auth?: { modes?: readonly string[] };
};
const supportedLogin = new Map([
  ['oidc', 'OIDC'], ['forward_auth', 'ForwardAuth'], ['trusted_proxy', '可信代理'],
  ['local', '应用登录'], ['none', '无认证'],
]);

export function serviceCardAuth(service: CardAuthRecord, manifest?: AuthManifest) {
  const usesCredentials = Boolean(manifest?.credential_fields?.length);
  const credentialConfigured = usesCredentials && service.credentials_configured;
  const accountScope = service.credential_mode === 'shared' ? '共享采集账号' : '个人采集账号';
  return {
    collection: !manifest ? '采集账号状态未知' : !usesCredentials ? '无采集账号'
      : accountScope + (credentialConfigured ? '已配置' : '未配置'),
    credentialConfigured,
    // A saved collection account, adapter capability or HTTP health check cannot prove browser login.
    browser: service.url ? '入口登录方式未确认' : '无浏览器入口',
    supported: (manifest?.auth?.modes || []).flatMap(mode => supportedLogin.get(mode) || []),
  };
}

// Use authorized entries only, and do not silently select a remote manager among several.
export function dockcgEntry(services: {adapter_id: string; url?: string}[]) {
  const managers = services.filter(item => item.adapter_id === 'dockcg' && item.url);
  if (managers.length === 1) return { href: managers[0].url!, external: true, label: '打开 Dockcg' };
  if (managers.length > 1) return { href: '#services', external: false, label: '选择 Dockcg' };
  return null;
}
