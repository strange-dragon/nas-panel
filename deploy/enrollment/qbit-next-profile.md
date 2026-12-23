# qBittorrent 5.2+：下一阶段生产准入设计（尚未启用）

当前 managed runtime 与正向租约发行仍限定单 webMusic。已有 qBit preview/native bridge adapter 不是生产准入证明，不应把本说明作为部署开启指令。旧版、不稳定版本、不匹配的已审核镜像或账户/auth bypass 均不得通过新 Basic profile。未知应用仍用原生登录。

## 原版契约与已修的独立适配器

[qBittorrent 官方 Basic 认证](https://github.com/qbittorrent/qBittorrent/wiki/Basic-Authentication-%28%E2%89%A5v5.2.0%29/143c96a5293e9e5c36bd84405cd3a2700d16a275)：5.2 起，第一次原生 Basic 换 SID；之后通过该原生 cookie 发请求，不能持续向应用或浏览器透出管理密码。保留真实 Host 和 CSRF 验证、禁用 localhost/网段 auth bypass。不修改 qBittorrent 源码。Basic 只由已完成独立 Authelia/Panel 权限验证的 broker 使用一次；HAProxy 每次请求仍验证身份及当前有效 bridge grant，再转发服务端保存的 native SID；不接收客户端的 Basic、Bearer 或 native cookie 作为授权。真实 WebUI 不具备每用户任务隔离，只有共享下载实例管理权限。

官方 [5.2.0 WebApplication 源码](https://github.com/qbittorrent/qBittorrent/blob/release-5.2.0/src/webui/webapplication.cpp#L692-L869) 证明原生 cookie 登录生成唯一随机 SID、销毁对应 SID。其 [Host 校验](https://github.com/qbittorrent/qBittorrent/blob/release-5.2.0/src/webui/webapplication.cpp#L940-L973) 对显式端口要求等于原生监听端口，不能简单把公开 `:443` 原样交给 8080/8443 的 WebUI。因此只在两段认证成功后的正常业务请求，把已审核 HTTPS Host/X-Forwarded-Host 规范到公开无端口域名；保持 Origin/Referer 不篡改，并保留 native 的 CSRF 检查。TLS 仍拨入宿主审核准确 IP、端口，用独立 DNS SAN 检查 SNI、CA 和叶指纹，绝不取消 HTTPS 或证书验证。

Bridge 维护回收比较准确实例 origin 与 cookie name/value，不再把「共享实例」误认为「所有 Panel 管理者共享一枚 native SID」。同 SID 仍在使用或其原生注销在途时阻止异常复用，不干扰另一管理者的独立 SID。原生注销 HTTP 200/204 本身不是确认；以原先的准确 cookie（非 jar 中替换的新 cookie）再访问真实已保护 version API，只有 401/403 才标确认。即使应用不响应或未确认，已撤销的本地 bridge 不能恢复。旧 qBit form-login 的既有预览仍不是这一新 profile 的受审核生产适配。

## 最小下一轮运行边界

- 复用已验证的专用 HAProxy/Authelia/Panel 挂载、同 CID closed→reload→受控 IdP 同 CID 优雅停止/启动、root 账本与短租约。首版只接受一个 qBittorrent 5.2+ 实例、准确稳定版本及镜像/role/TLS 身份；不把任意旧版或未知版本静默加入通用 renderer。真实正向 proof、签发和续租以后由同一 root issuer 接口做。不得因浏览器测试通过跳过真实部署证明。
- root policy 强制 `visibility=admin`、授权组上限与当前 OIDC 管理员组一致；普通成员或排除组不见入口且无法直接请求业务。每名 Panel 管理者需个人显式绑定并确认共享实例权限。采集 qBit 账号即使 shared 配置也不自动授予完整 WebUI 登录。
- 原版 WebUI 使用独立 HTTPS：安装一次经审核的证书（实际固定 IP SAN + 独立 DNS SAN），有效 Host 域仅 internal exact address 和公开服务名，CSRF ON，localhost auth ON，网段 auth bypass OFF。初版建议 native reverse-proxy support OFF，避免客户端 XFF 改变原生 auth bypass 判定与策略；不使用通配 WebUI 域，禁用任意旁路访问。Portal 网络及 Docker 角色 pin 与 webMusic 同样严格。现有 qBit 管理员有完整实例权限，可能主动修改应用的验证设置；不是独立个人账号系统。所有安全配置漂移须重新审核/拒绝续租。
- 不能把 webMusic 的 L6OK 仅 TLS 成功等同 qBit auth 正常。qBit native backend 健康证据需从实际 edge 进程网络发无 Cookie/Auth 的固定 `GET /api/v2/app/version`，Host 与 Referer 使用审核的公开 canonical origin，只接受原生 401/403（也必须结合真实已授权浏览器/API正面证据；Host 错误同样可能401，不能单独解释为 auth 成功）。可用同 HAProxy backend TLS 原生 HTTP health check（10–15s，不触发任务下载），同 worker读取准确 backend L7 检查，结合 Panel 实际首次绑定前的匿名挑战、真实固定版本及原生设置审核；失败/200（旁路）关闭。不要加新常驻探针服务，不以读取全量 preferences/密码、动态写 qBit 配置或制造账号为续租动作。

## 一次真实官方容器验收（后续）

从 [官方 qBittorrent 容器项目](https://github.com/qbittorrent/docker-qbittorrent-nox) 选择固定 stable 5.2.x（覆盖 Basic 引入的版本）及 5.3.x（覆盖当期批准版本），先记录真实 amd64 image digest 和容器内版本，不能只相信标签。测试专用宿主内部隔离网络，无外网 BT、DHT/PEX/LSD/UPnP，生成临时证书和配置、临时管理者，使用原版 WebUI 和真实 native API。优先原版内置 HTTPS，避免把模拟 qBit 或透明 HTTP 假证作为实际 native TLS 准入。不同系统若必须 TLS 终结，仅由已知专用代理承载，完整核对两端角色，不能隐藏原生真实来源。

复用当前正向 issuer/closed driver、真正 Authelia MFA 和已有 Chrome 真实 Panel/服务入口，独立观察实际 native HTTP/状态（只保留安全计数或哈希，不记录凭据、SID 或原始日志）。按以下证据执行，不虚构状态：

1. 真闭合代次实际 TLS 503；确认 listener、CID、配置、真实 app version、native auth flags，匿名内部和实际 HAProxy 网络源访问保护 API 均是401/403。错误 Basic 和版本不匹配必须拒绝，不将密码重试。禁止旧版、意外旁路及 TLS/域/CA错误 profile。
2. 管理者 A 完成真实 MFA/OIDC，未绑定确认不进入 WebUI，明确确认共享管理权限并绑定，broker 一次 Basic 后 cookie-only 版本检查成功。根页面实际 HTTP200且真实 qBit UI载入；实际访问 `/api/v2/app/version`、`/api/v2/sync/maindata?rid=0`、`/api/v2/torrents/info` 得到原版数据；可以导入仅 fixture 自己创建的暂停/停止本地任务来检验显示和受控操作，不触发真实下载。
3. 管理者 B 独立 MFA/OIDC、单独确认绑定；两人管理同一 qBit 实例，但 cookie SID 非相同，浏览器只收到不透明 bridge cookie。A 与 B 都看到相同实例下载（不是各自私有）。非管理员/排除组无法获得桥接、调用 API 或送出有效请求；独立观察不得有业务请求到达。公开 SNI/Host 正规及 :443 别名在受控请求中均按本机真实端口工作；跨域提交、假 forwarded header、假 Basic/Bearer/native cookie、native login path、直接内部 broker 入口都拒绝/清除，真实应用不能收到外来凭据。
4. A 正常 native logout，实际原生旧 SID 按原 Host/Origin version 查验应401/403；B 仍能操作。A 重入取得不同 SID。两账号本地 Panel logout、解绑、过期的维护回收均确认 A 失效且 B 独立。异常复用SID/未确认注销不应给错误成功提示或把另一真实用户踢下线。
5. 真实 root 活跃租约续租保持 epoch；版本/CID/成员组/授权变化、旁路开关、TLS/后端异常、切换或停止续租后，旧 bridge cookie + ticket 不可再进入；实际 worker default closed/匿名拒绝和负向账本一致。只有同代独立运行 proof 全部通过才考虑在新 profile 开启。
