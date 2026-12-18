export type SetupVerification = 'verified' | 'invalid_credentials' | 'credentials_required' | 'partial' | 'unhealthy' | 'unreachable' | 'unavailable' | 'unsupported';
export const verificationLabel: Record<SetupVerification, string> = {
  verified: '账号验证通过，凭据已加密保存',
  invalid_credentials: '账号或凭据无效，未保存',
  credentials_required: '凭据不完整，未保存',
  partial: '账号或数据权限未完整验证，未保存',
  unhealthy: '服务响应异常，未保存',
  unreachable: '服务不可达，未保存',
  unavailable: '验证未完成，请检查地址、网络和权限，未保存',
  unsupported: '当前集成不支持账号验证，未保存',
};

export function credentialProblem(adapter: string, values: Record<string, string>): string {
  if (adapter === 'aria2' && values.token?.startsWith('token:')) return '请输入 RPC Secret 原文，不要加 token: 前缀。';
  const keys = Object.keys(values).filter(key => values[key].length > 0).sort().join(',');
  const combinations: Record<string, string[]> = {
    jellyfin: ['api_key', 'token'],
    qbittorrent: ['password,username'],
    aria2: ['token'],
    webmusic: ['token'],
    opensubsonic: ['api_key', 'token', 'password,username'],
  };
  return combinations[adapter]?.includes(keys) ? '' : '请选择一种完整的账号凭据组合，不要混用 Token 和账号密码。';
}
export function routeModes(adapter: string, modes: string[]): string[] {
  return adapter === 'docker' || adapter === 'es-de' || adapter === 'aria2' || adapter === 'dockcg' || adapter === 'metax' ? [] :
    modes.filter(mode => ['forward_auth', 'oidc', 'trusted_proxy', 'local'].includes(mode));
}
