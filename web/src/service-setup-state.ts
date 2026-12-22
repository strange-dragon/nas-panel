export type SetupVerification = 'verified' | 'http_credentials_blocked' | 'invalid_credentials' | 'credentials_required' | 'partial' | 'unhealthy' | 'unreachable' | 'unavailable' | 'unsupported';
export const verificationLabel: Record<SetupVerification, string> = {
  verified: '账号验证通过，凭据已加密保存',
  http_credentials_blocked: '面板已阻止通过明文 HTTP 发送凭据。请改用 HTTPS 服务端地址。凭据未发送、未保存。',
  invalid_credentials: '账号或凭据无效，未保存',
  credentials_required: '凭据不完整，未保存',
  partial: '账号或数据权限未完整验证，未保存',
  unhealthy: '服务响应异常，未保存',
  unreachable: '服务不可达，未保存',
  unavailable: '验证未完成，请检查地址、网络和权限，未保存',
  unsupported: '当前集成不支持账号验证，未保存',
};

export type CredentialField = { key: string; label: string; secret: boolean };
export type CredentialChoice = { id: string; label: string; fields: CredentialField[] };
type Combinations = readonly (readonly string[])[];
type Values = Record<string, string>;

// Pre-manifest NAS Panel builds use the same alternatives for these bundled adapters.
const legacyCombinations: Record<string, Combinations> = {
  jellyfin: [['token'], ['api_key']],
  qbittorrent: [['username', 'password']],
  aria2: [['token']],
  webmusic: [['token']],
  opensubsonic: [['api_key'], ['token'], ['username', 'password']],
};

export function credentialChoices(adapter: string, fields: readonly CredentialField[],
  declared: Combinations | undefined): CredentialChoice[] {
  const combinations = declared === undefined ? legacyCombinations[adapter] : declared;
  if (!Array.isArray(combinations) || !Array.isArray(fields)) return [];
  const available = new Map(fields.filter(field => field && typeof field.key === 'string' &&
    typeof field.label === 'string' && typeof field.secret === 'boolean').map(field => [field.key, field]));
  const choices: CredentialChoice[] = [];
  const seen = new Set<string>();
  for (const keys of combinations) {
    if (!Array.isArray(keys) || !keys.length || new Set(keys).size !== keys.length ||
        !keys.every(key => typeof key === 'string' && available.has(key))) continue;
    const id = [...keys].sort().join(',');
    if (seen.has(id)) continue;
    seen.add(id);
    const selected = keys.map(key => available.get(key)!);
    choices.push({ id, label: selected.map(field => field.label).join(' + '), fields: selected });
  }
  return choices;
}

export function selectedCredentials(choice: CredentialChoice | undefined, values: Values): Values {
  return Object.fromEntries((choice?.fields || []).flatMap(({ key }) => values[key]?.length ? [[key, values[key]]] : []));
}

export function credentialProblem(adapter: string, values: Values, combinations = legacyCombinations[adapter]): string {
  if (adapter === 'aria2' && values.token?.startsWith('token:')) return '请输入 RPC Secret 原文，不要加 token: 前缀。';
  if ((adapter === 'aria2' || adapter === 'webmusic') && values.token && !values.token.trim()) return '请填写有效的 Token。';
  const keys = Object.keys(values).filter(key => values[key].length > 0).sort().join(',');
  return combinations?.some(combination => [...combination].sort().join(',') === keys)
    ? '' : '请选择一种完整的账号凭据组合，不要混用 Token 和账号密码。';
}
export function routeModes(adapter: string, modes: string[]): string[] {
  return adapter === 'docker' || adapter === 'es-de' || adapter === 'aria2' || adapter === 'dockcg' || adapter === 'metax' ? [] :
    modes.filter(mode => ['forward_auth', 'oidc', 'trusted_proxy', 'local'].includes(mode));
}


// Single-instance gateway preview is deliberately not offered by the legacy
// batch writer. qBittorrent's exact version is verified again on the server.
export function singleRouteModes(adapter: string, modes: string[], visibility: string): string[] {
  const ordinary=routeModes(adapter,modes);
  return adapter==='webmusic'||(adapter==='qbittorrent'&&visibility==='admin')
    ? ['session_bridge',...ordinary] : ordinary;
}
