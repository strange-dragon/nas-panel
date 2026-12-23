# 可选：原版 webMusic 的私网 TLS 连接方式

> 候选实现仅用于隔离验收，在真实发行器/续期和到期行为通过同代原生组件
> 验收前，不要在真实部署启用。私网凭据和公开业务原生 HTTP 路径均有
> 独立的默认拒绝短时 gate；原生 HTTP 地址复用风险需要实际角色证明和
> 持续短时授权共同控制，不能单凭 HAProxy TLS 证书或初始审核。
> 现有直接 HTTPS profile 不受此候选影响。

专用单实例 SSO 部署可继续使用现有直接 HTTPS 上游。原版 webMusic 仅
提供 HTTP 时，可由**同一个已审核 HAProxy**提供第二个、仅私网可访问的
TLS 监听端口。无需修改 webMusic，不增加常驻代理或认证服务，不需要打开
Panel 的 Docker Socket，也不需要打开 Panel 的明文凭据传输选项。
Authelia 和 NAS Panel 对公开 WebUI 的认证、授权、个人会话及撤权仍然执行
原有两级检查。TLS 在 HAProxy 结束，最后一跳是在独立管理网中的原生
HTTP，不能声称到 webMusic 进程的端到端 TLS。

这是可选的专用 host profile，不是任意 URL 转发器。现有普通直连 HTTPS
配置不含下列字段，行为不变。该拓扑用于新、明确审核的独立受管部署；
已存在的 authority/租约账本不应清空后重新登记来绕开审核。

## 网络与原生服务

一次性由主机 root 审核固定角色和本机 Docker daemon，分离三个网络：

| 网络 | 类型 | 仅允许的容器 |
|---|---|---|
| 认证管理网 | IPv4 internal 本机 bridge | HAProxy、Authelia、Panel |
| 原生应用管理网 | IPv4 internal 本机 bridge | HAProxy、webMusic |
| 可选数据出口网 | IPv4 non-internal 本机 bridge | webMusic |

两条管理网与可选出口网不能重叠，不可附加未知容器或其他接口。
网段实际 endpoint 与 root policy 一一匹配。原生 webMusic 设置
`YPM_HOST` 为**其原生应用管理网 IPv4**，端口 7654；
不能在通配、出口网或任何 IPv6 地址上另外监听 WebUI。HAProxy
到 webMusic 固定 HTTP 目的地址和源地址均来自原生应用管理网。
如启用出口网，明确选择该网的默认 IPv4 网关供原生音乐服务访问外部数据。
本地出口路由检查不等于验证公网音乐源可用性；需实际配置宿主出站策略。

不存在第二条公开 WebUI 端口或端口映射；仅 HAProxy 的 443 可公开。
容器禁止 privileged、共享 host 网络、附加权限或 NET_RAW/NET_ADMIN，
启用 no-new-privileges。Panel 保持原有非 root、无宿主控制设备或 Docker
Socket，受管目录及 active head 采用原有只读隔离。未知或额外网络、角色、
地址、网关、发布端口、TLS 证书漂移应拒绝审核/新公共 SSO 授权。
可信 host root 对独立连接器的网络、容器与证书变更负责；不得将这些
专用网络委托给不受信的其他容器调度者。

## Root policy 审核字段

在既有候选 JSON 中，仅该单一 webMusic 个人实例额外增加：
```json
{
  "native_transport": {
    "mode": "edge_private_tls_to_http",
    "native_port": 7654,
    "relay_port": 19765,
    "identity_network_id": "<与顶层 network_id 相同的 Docker 64hex ID>",
    "app_network_id": "<另一条 Docker 管理网 64hex ID>",
    "edge_app_ip": "172.23.20.2",
    "host_probe_ip": "172.23.10.1",
    "native_version": "3.1.1-web",
    "egress": {
      "network_id": "<独立出口网 64hex ID>",
      "ip": "172.23.30.2",
      "gateway_ip": "172.23.30.1"
    }
  }
}
```

未启用出口网时明确使用 `"egress": null`。示例中顶层 HAProxy
角色 IPv4 为 `172.23.10.2`，候选的 `role.ip` 为**原生**
webMusic 管理地址（例如 `172.23.20.3`）。Panel 注册服务
`base_url` 则必须是 `https://172.23.10.2:19765`，而非直接 HTTP
或公开业务域名。候选原有 `upstream_tls_name` 和
`upstream_leaf_sha256` 现在固定审核的是私网 relay 的独立证书身份。
填写实际受信版本和实际 CIDs、镜像 ID、网桥、peer、地址；例子不是可
直接用于其他主机的自动确认。使用已存在的 root-only 检查和独立受管
启动/审核步骤，不通过 Panel 表单授予 Docker 或任意网络访问权。

私网 TLS 证书使用独立 root-owned 0600 PEM（含私钥），只读 bind
到 HAProxy 的 `/etc/nas-enrollment/relay.pem`；不复用公开业务证书。
叶证书需同时含 HAProxy 认证网 IP SAN 与另一个精确、审核过的 DNS SAN，
两个独立 TLS 握手必须得到同一 DER 叶身份。信任实际签发 CA：
Panel 的 HTTP 客户端、宿主 trust store 及运行代次已有
`upstream-ca.pem` 均需正确配置，禁止关闭证书校验、跳过 SAN 或使用
宽网段凭据例外。私钥不得挂载给 Panel、原生应用或浏览器。
数字 IP TLS 客户端可能不发送 SNI；私网只允许无 SNI 或审核的
DNS SNI，HTTP Host 始终为准确的 IP:19765，不接受外部域名。

## 私网与公开路径相互独立

私网监听只绑定 HAProxy 认证网地址和 19765，非公开 listener，
不做端口映射，不接受普通浏览器公开域名转发。准确源地址限定：

- Panel 的认证网 IPv4/32：有限的原生 API 方法与精确路径。
  GET 当前状态、版本、身份、曲库搜索与设备；POST 登录、退出、
  播放控制/收藏、明确支持的插件接口与 MCP；DELETE 仅 MCP 关闭。
  不是全量 `/api/*`，不支持任意插件 ID、任意代理地址、升级协议、
  root 页面或资源文件。原生账号凭据、原生 Set-Cookie 由 Panel 的
  既有独立个人会话/Token 实现处理；绝不代替 native auth。
- 宿主认证网审核网关 IPv4/32：只允许无 Cookie/Authorization 的
  GET `/api/version` 和 `/api/me`，且请求目标必须完全相同
  （不带查询/绝对 URL/编码别名）。后者仍须由原生应用拒绝匿名。
- 其他源直接拒绝。客户端的伪造网关/远端身份/转发头被删除，不做
  可信身份注入。TLS/Host/路径/方法不满足规则直接拒绝。

公开业务 HAProxy backend 不允许浏览器命中私网 connector，仍调用
实际 Authelia ForwardAuth 和 Panel broker，再把属于当前个人账号的
原生 cookie 注入受管应用；原生 Set-Cookie 不透出到公开浏览器。
两条 backend 相互独立，固定 native HTTP link；仅用低频无凭据
`GET /api/version` 健康探针，不做背景登录或下载。

公共 SSO 开关与 private connector 审核不同：初始关闭/维护关闭、
租约过期以及页面退役期间，公开桥接入口、native 会话票据及授权应
关闭；root 单独审核的私网数据连接器仍继续供 Panel 的音乐数据采集
和原生 Token 控制，避免由于退役 SSO 意外停止既有业务。该连接器
自身永远保留准确源 ACL、有限 API 及 native auth。

私网 credential gate 不使用公共 SSO map。每个新 HAProxy worker 从
空表开始，没有自动打开入口；仅允许 root 实际同代 topology/进程/
证书/原生身份证明后，在该 worker 的私有 master socket 设置一个
固定条目。该条目最多 55 秒，wall deadline 与 HAProxy 单调剩余时间
必须同时有效，不存在、为零、超界或不匹配均 503。普通请求只读
table，不计数刷新、不建立 peers、没有客户端续期。该检查既用于
Panel credential API（包含 native 登录），也用于经公共 SSO 两级
认证后即将注入 native cookie 的 HTTP 最后一跳。无凭据、精确路径/
源受限的宿主 probe/health 不需凭据准入，不可用于转发账号。禁止
绕过实际证明手工打开表项。

公开退役不能移除独立 connector 的有效续期安排；独立 root 证明/
续期不可用时，连接器凭据路径按时拒绝而不重开公共 SSO。必须验证
真正发行器、真实到期（在高频请求下仍到期）、重新加载后空表、壁钟
边界与错误 worker/地址/角色均不允许发送凭据。Linux 单调时钟不计
系统 suspend，wall deadline 提供独立上界；不承诺抵抗可信 root
同时操纵主机时间/运行时内核。主机重启与拓扑变化必须有独立
准入撤销及重新证明。

在更换容器/网络/证书/地址、授予其他容器访问或撤销独立连接器许可
前，root 应**先撤销该私网凭据准入或关闭专用边界，再重新审核**，
不能直接热替换固定地址。这是短时 fail-closed 保障，不是持续原子
主机身份绑定，仍可能存在已入站、在处理中的请求。现有 profile
不能默默更换 authority policy 或清空账本。无法满足独立网段、
准确监听和私网边界时，保持原始登录，不使用该配置。

## 启用与停用（宿主独立审核）

若原先关联的服务使用 HTTP base_url，改为上述 TLS relay 会改变已
验证的上游对象；面板按既有规则清除旧凭据和绑定以免把它们转交
未审核的对象。管理员须确认此变更，每个成员按正常流程重新绑定
自己的原生账号，不复制旧密文、Token 或密码。

Panel HTTP 连接器不使用任意进程代理/CA 环境（trust_env=False）。
隔离验收采用实际 Panel 镜像自带 certifi 公共 CA bundle 与 root
审核 relay 公共 CA 的只读合并 bundle，不能仅设置 SSL_CERT_FILE
就假定 Panel 信任已生效；不得覆盖已有公共 CA 信任或使用 verify=False。
正式部署需验证确切客户端实际 CA 路径与同代受审 leaf。

使用既有 seed/stage/closed-install 流程，在真实同代闭合 target 已
确认后，root 可以独立开启私网准入（以下 UID、代次、plan SHA、
runtime key 仅以实际根账本输出替换）：

```sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 runtime-private-enable <generation> <plan_sha256> <runtime_key> --enable
sudo systemctl start nas-panel-sso-renew@9912.timer
```

该命令必须实际证明 private TLS 源、native 角色及隔离链路，真实
读取新 worker table 后方返回 private_active。公开 SSO 尚未打开。
公开激活后，同一 runtime-renew 复用真实证明并协调两个短期授权；
无公开租约时可调用 runtime-private-renew 仅续独立私网许可。
自动模式从已审核 pristine seed 启动，首次实际页面提案应用时才提供
独立 private 授权；它不把初始 hold 视为可转发凭据。

`/run/nas-panel-native-admission` 是 root 私有 0700 tmpfs 目录，
独立于 Panel 只读 active 投影，严禁挂载到 Panel。使用
[systemd 调度](systemd/README.md)时，同一个短暂 oneshot 会根据
公共或私网任一有效私有 marker 继续运行。没有新常驻代理。

页面退役/普通 runtime-withdraw 只撤公共 SSO，不自动停止仍独立
获准的连接器。完全停用或变更原生 CID、网络、证书、地址前：

```sh
sudo systemctl stop nas-panel-sso-auto@9912.timer nas-panel-sso-renew@9912.timer
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 runtime-private-withdraw
```

后者同步阻止公开 SSO，并实际核对适当 worker 的私网拒绝；
不明结果保持拒绝/自然到期，禁止用旧 marker 或相关密文重新开启。
当前 root 审核模式重启后不能恢复既有短租约，必须以新的实际
runtime 证据重新审核，不声称已支持自动升级或无操作的重启恢复。

## 实际验收要求

只生成/语法检查配置不能证明正式接入。需要隔离环境使用真实原版
webMusic、同一 HAProxy 与 Authelia、非 root Panel 和真实入口：
证书双 SAN、独立 CA、实际 native 监听与正确的接口/路由、同代
worker L7 health、匿名 native 拒绝、源/Host/路径/方法反例、公开
MFA 和个人原生会话必须通过实际读回；公开退役后需保持数据 connector
且不恢复公开租约。现有直接 HTTPS 路径也必须原样通过回归。
不得将隔离试验成功等同于用户 NAS 已完成部署。
