/** Advice only. Neither a fingerprint nor a supported method proves SSO is
 * configured; never enable a proxy route or select credentials from this data. */
export type Strategy = 'native_oidc' | 'oidc_plugin' | 'trusted_header' | 'basic_auth' | 'session_bridge' | 'rpc_only' | 'native_login';
export type AuthAdvice = { method:Strategy; title:string; note:string; verified:false };
const advice=(method:Strategy,title:string,note:string):AuthAdvice=>({method,title,note,verified:false});
function stableVersion(input:unknown): number[]|null {
  if(typeof input!=='string'||input.length>40)return null;
  const m=/^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$/.exec(input.trim());
  return m ? m.slice(1).map(Number):null;
}
export function authAdvice(adapter:string,version:unknown,confirmedProduct?:unknown):AuthAdvice {
  if(adapter==='panel')return advice('native_oidc','原生 OIDC','使用现有 Authelia；仍需核对本实例的身份配置。');
  if(adapter==='jellyfin')return advice('oidc_plugin','OIDC + 兼容 SSO 插件','确认 Jellyfin 实际版本与已安装插件兼容，再配置 Authelia；未安装或未验证前保留原生登录。不会自动安装插件。');
  if(adapter==='qbittorrent'){
    const v=stableVersion(version);
    if(v&&(v[0]>5||(v[0]===5&&v[1]>=2)))return advice('basic_auth','HTTP Basic Auth（原生）','确认启用账号认证，采用 HAProxy 私有凭据注入与受控原生会话；只开放管理员共享实例。当前尚未证明代理已应用。');
    if(v)return advice('session_bridge','兼容旧版会话中间层','该稳定版本低于 5.2，优先升级或使用已验证的旧版会话适配；不关闭原生认证。');
    return advice('native_login','先验证版本','qBittorrent 5.2.0 起支持 Basic Auth。版本未知或预发行版时，不自动选择认证方式。');
  }
  if(adapter==='webmusic')return advice('session_bridge','个人账号绑定 + 会话中间层','独立绑定当前用户的原生账号，不复用采集 Token；仍需确认真实浏览器与代理流转。');
  if(adapter==='aria2')return advice('rpc_only','后端 RPC 凭据','Aria2 RPC 不是 WebUI 登录；独立前端按具体能力接入，RPC Secret 不暴露给浏览器。');
  if(adapter==='opensubsonic'&&confirmedProduct==='navidrome')return advice('trusted_header','可信代理身份头','仅对确认的 Navidrome 实例配置精确受信代理来源和用户名头，不能从 OpenSubsonic 协议推断。');
  return advice('native_login','原生登录 / 入口保护','当前没有充分证据确认原生 SSO 能力。可由 Authelia 保护入口，但不代表应用已登录。');
}
