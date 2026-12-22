# Authelia for NAS Panel

关于 Jellyfin、webMusic、下载器、Dockcg 和 metaX 能否免二次登录，以及应用账号、门禁和 Panel 凭据之间的区别，见[应用 SSO 能力表](application-sso.md)。

这是 NAS Panel 的独立 Authelia OIDC Provider 部署模板。生成配置和密钥时不需要 NAS Panel、HAProxy、DNS 或 Authelia 服务在线。

## 设计

- Authelia 只负责身份认证；NAS Panel 是 OIDC Client，并自行维护 HttpOnly 应用会话。
- 用户不会看到应用目录或管理后台；需要密码/MFA 时浏览器才跳转到 Authelia 认证页。认证页面是 OIDC 必需步骤。
- 默认使用独立的 `auth.example.com` 子域名。登录时浏览器地址栏会显示该域名。没有默认采用同域名子路径隐藏方式，因为 Authelia 将子路径部署列为高级配置，不建议一般部署采用。
- 单实例使用本地 SQLite 保存 consent、TOTP 等身份数据；不要让多个 Authelia 实例同时使用同一个 SQLite 文件。
- Authelia OIDC Provider 仍标注为 Open Beta。仓库 CI 会验证当前 latest 镜像配置与模板，但实际浏览器登录/MFA 流程仍须在部署后验收。

## 1. 生成配置与密钥

在本目录执行：

```bash
./init.sh auth.example.com panel.example.com
```

将示例域名替换为最终 HTTPS 主机名。OIDC-only 默认 Cookie 域仅为认证域；确需跨子域 ForwardAuth 时，明确传入第三个参数（例如 `./init.sh auth.example.com panel.example.com example.com`），且该父域的所有相关子域必须可信、不是公共后缀。已有部署人工同步 Authelia `session.cookies[].domain` 与 Panel `AUTHELIA_COOKIE_DOMAIN`；不要重跑初始化覆盖身份数据。默认 access_control policy 为 deny，只有明确组规则允许。基础模板包含认证域的显式 deny 规则（当前 Authelia 校验不允许 default deny 且 rules 为空）；这不是保护门户的 ForwardAuth 路由，门户与 Panel 原生 OIDC 不应经过 ForwardAuth。脚本会创建本地忽略目录 `config/` 和权限为 0600 的 `panel-oidc.env`，并生成：

- OIDC HMAC Secret、SQLite 加密密钥、Reset Password JWT Secret；
- 3072-bit RSA OIDC 签名私钥；
- 一组 OIDC Client Secret：Authelia 保存 PBKDF2 摘要，Panel 保存对应原始值；
- NAS Panel 自己的 SESSION_SECRET；用于加密服务实例凭据的 `SERVICE_ENCRYPTION_KEY`。

脚本仅运行一次性 Authelia CLI 容器生成 PBKDF2 摘要，不启动 Authelia 服务。若已经存在 `config/` 或 `panel-oidc.env`，脚本拒绝覆盖。不要提交这些生成文件。

将 `panel-oidc.env` 合并到 `server/.env`，不要覆盖其他采集服务设置。文件同时包含 `SERVICE_ENCRYPTION_KEY`，用于 NAS Panel 服务实例凭据的服务端加密；丢失该密钥将无法解密已保存的服务凭据。Client Secret 在 Authelia 与 NAS Panel 两侧必须来自同一次生成。

## 2. 添加用户

模板不包含默认账号和共享密码。先为每个家庭成员生成 Argon2 密码摘要：

```bash
docker run --rm -it authelia/authelia:latest authelia crypto hash generate argon2
```

把摘要写入 `config/users_database.yml`：

```yaml
users:
  panel-admin:
    disabled: false
    displayname: 'NAS Panel Administrator'
    password: '$argon2id$REPLACE_WITH_GENERATED_DIGEST'
    email: 'admin@example.invalid'
    groups: ['nas-admins']
  family-member:
    disabled: false
    displayname: 'Family Member'
    password: '$argon2id$REPLACE_WITH_GENERATED_DIGEST'
    email: 'member@example.invalid'
    groups: ['family']
```

默认只有 `nas-admins` 组用户映射为 NAS Panel 管理员；其他已认证用户是普通成员。组名大小写必须与 `OIDC_ADMIN_GROUPS` 精确一致。Client 的 `authorization_policy: two_factor` 要求第二因子；TOTP 默认启用，界面显示名称为 NAS Panel。

## 3. 为已识别服务生成 OIDC Client

服务中心的「生成预览」会给出带占位符的 OIDC Client YAML。等目标应用的回调地址确定后，可在没有 Authelia 服务运行的情况下，用一次性 CLI 容器生成正式 Secret Hash：

```bash
bash ./create-oidc-client.sh <service-slug> <client-name> <https-redirect-uri>
```

示例：

```bash
bash ./create-oidc-client.sh jellyfin "Jellyfin" "https://media.example.com/sso/OID/redirect"
```

先运行 `./init.sh` 生成基础配置。脚本默认使用 `authelia/authelia:latest`，只运行 `authelia crypto hash generate`，不会启动或要求连接 Authelia。它会在 `config/clients/` 生成 YAML 片段，并将原始 Client Secret 单独保存为权限 0600 的文件。将 YAML 列表项人工合并到 `configuration.yml` 的 `identity_providers.oidc.clients`，再把原始 Secret 配置到目标应用。脚本拒绝覆盖同名文件；不要提交 `config/clients/`。

此步骤仍需管理员确认应用回调地址、应用侧 OIDC 设置和授权策略。Authelia 不提供本项目可依赖的动态 Client 管理 API，因此脚本不会自动修改配置或重启服务。

## 4. HAProxy 与网络（默认反向代理）

本项目默认使用 **HAProxy** 作为统一入口；Authelia 负责身份认证，NAS Panel 自己完成 OIDC 登录回调。HAProxy 不应在 Panel 域名前额外执行 ForwardAuth，否则会形成双重认证并可能拦截 OIDC 回调。

Authelia 官方 HAProxy 集成有明确运行依赖：

- HAProxy 2.2+，编译时启用 `USE_LUA=1`；
- `haproxy-lua-http`，并安装其 Lua JSON 依赖；
- `haproxy-auth-request` Lua 插件；
- HAProxy 与 Authelia 加入同一 Docker 网络 `nas-panel-proxy`，内部访问 `http://authelia:9091`。

不能只使用一个未启用 Lua 的普通 HAProxy 镜像。部署 HAProxy 时必须确认实际二进制的 Lua 支持和插件路径；启动前运行 `haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg` 校验配置。

HAProxy 的全局配置至少包含：

```haproxy
global
    lua-prepend-path /usr/local/etc/haproxy/?/http.lua
    lua-load /usr/local/etc/haproxy/auth-request.lua

defaults
    mode http
    option httplog
```

HTTPS Frontend 示例（证书路径、域名及服务上游按实际环境替换）：

```haproxy
frontend fe_https
    bind :443 ssl crt /usr/local/etc/haproxy/certs/
    mode http

    # 默认清除客户端伪造的转发头；若 HAProxy 前还有 Cloudflare 等代理，
    # 必须改为只信任明确列出的代理源 IP，不要直接信任整个公网。
    http-request del-header X-Forwarded-For
    http-request del-header Forwarded
    http-request del-header Remote-User
    http-request del-header Remote-Groups
    http-request del-header Remote-Name
    http-request del-header Remote-Email
    acl hdr-xff_exists req.hdr(X-Forwarded-For) -m found
    http-request set-header X-Forwarded-For %[src] if !hdr-xff_exists
    option forwardfor

    http-request set-header X-Forwarded-Method %[method]
    http-request set-var(req.scheme) str(https) if { ssl_fc }
    http-request set-var(req.scheme) str(http) if !{ ssl_fc }
    http-request set-header X-Forwarded-Proto %[var(req.scheme)]
    http-request set-header X-Forwarded-Host %[req.hdr(Host)]
    http-request set-var(req.questionmark) str(?) if { query -m found }
    http-request set-header X-Forwarded-URI %[path]%[var(req.questionmark)]%[query]

    acl host_authelia hdr(Host) -i auth.example.com
    acl host_panel hdr(Host) -i panel.example.com
    acl host_media hdr(Host) -i media.example.com
    acl protected_media hdr(Host) -i media.example.com

    # 仅保护需要 ForwardAuth 的服务；Panel 自己走 OIDC，不加此规则。
    http-request lua.auth-intercept be_authelia /api/authz/forward-auth HEAD * remote-user,remote-groups,remote-name,remote-email - if protected_media
    http-request deny if protected_media !{ var(txn.auth_response_successful) -m bool } { var(txn.auth_response_code) -m int 403 }
    http-request redirect location %[var(txn.auth_response_location)] if protected_media !{ var(txn.auth_response_successful) -m bool } { var(txn.auth_response_code) -m int 401 302 } { var(txn.auth_response_location) -m found }
    http-request deny if protected_media !{ var(txn.auth_response_successful) -m bool }
    http-request deny unless host_authelia or host_panel or host_media

    use_backend be_authelia if host_authelia
    use_backend be_panel if host_panel
    use_backend be_media if host_media

backend be_authelia
    mode http
    server authelia authelia:9091 check

backend be_panel
    mode http
    server nas_panel nas-panel:8788 check

backend be_media
    mode http
    acl set_cookie_exist var(req.auth_response_header.set_cookie) -m found
    http-response add-header Set-Cookie %[var(req.auth_response_header.set_cookie)] if set_cookie_exist
    server media jellyfin:8096 check
```

将 HAProxy、NAS Panel 和 Authelia 加入同一个外部网络：

```yaml
networks:
  nas-panel-proxy:
    external: true
    name: nas-panel-proxy

services:
  haproxy:
    networks: [nas-panel-proxy]
  nas-panel:
    networks: [nas-panel-proxy]
```

Authelia 的宿主机端口仍只绑定 `127.0.0.1:9091`；容器间通过 `authelia:9091` 通信。HAProxy 是 TLS 终止点时，必须正确设置转发头、清理不可信客户端提供的身份/转发头，并按官方指南配置可信上游代理 ACL。不要把 Docker 内部服务端口直接暴露公网。

服务中心生成的 HAProxy 配置是**单服务片段**：`global` Lua 加载项、公共转发头处理和 `be_authelia` 后端只需配置一次；每个服务分别合并自己的 frontend ACL/use_backend 与 backend。应用片段前必须检查域名唯一性、上游网络可达性和访问策略。生成的 access_control 规则需按顺序合并（明确允许组、该域拒绝，其后才可放其他规则），不要保留更早的通配放行。成员 ACL 必须填写实际 Authelia 组，管理员组取自 OIDC_ADMIN_GROUPS；原生 OIDC 场景的权限由应用自身实施。公共 frontend 要拒绝未匹配任何已注册 Host 的请求，不能设置默认可访问的业务后端。真实 HAProxy/Lua、Cookie 续期、失败闭环及实际 OIDC 应用仍需部署验收。

**原生 OIDC 与共享入口的两个合并点**：在使用默认拒绝的固定 HAProxy HTTPS frontend 时，不仅要添加服务的 Host ACL 并把它纳入现有 Host 放行条件，还要添加对应的 `use_backend` 映射及其独立 `backend` 定义。只复制路由片段不会改变原有 Host 放行条件；只允许 Host 也不会创建后端映射。保留现有 Panel/Authelia 路由与转发头清理，不要加默认业务后端。

本地门禁使用仓库自带的 R09 模板和两条合成原生 OIDC 路由，在内存里检查上述两个合并点及重复 Host、缺少后端的情况。这是固定样例的结构契约，不是 HAProxy 原生语法或登录验收。不会读取真实配置、解析实际部署的代理或回调、填充 Secret，也不会写出候选配置。**面板未实现自动合并或真实应用，仍须人工合并与另行验收。**

官方集成说明：[Authelia + HAProxy](https://www.authelia.com/integration/proxies/haproxy/)。HAProxy 的 ForwardAuth 依赖 Lua 插件；不能把它当成 HAProxy 内置原生指令。

## 5. 启动前预检与运行校验

### 先验证候选配置，不启动服务

- 在仓库根目录按[本地验收说明](../../docs/local-acceptance.md)用已有项目 Python 环境运行 `python tools/check_local.py --compose`，前提是本机已有 Docker Compose。此步骤用隔离样例、静默校验 Compose，不读取真实部署的凭据、不拉取镜像、不启动容器。校验通过只说明仓库的 Authelia Compose 样例可解析。
- Compose 管理界面中的 HAProxy/Panel 网络示例和服务中心「生成预览」都是片段，不是完整可部署配置。预览的 `applied: false` 表示配置没有应用。先在隔离候选配置中核对 Host 不重复、未知 Host 默认拒绝、Panel 保留原生 OIDC、不叠加 ForwardAuth，并明确核对共享网络的归属、真实证书路径以及 Lua 插件路径。
- 已有并获准使用与部署匹配的 HAProxy（含 Lua 插件）及 Authelia 工具时，再对隔离候选配置运行两者的原生配置校验。缺工具或尚无完整候选文件就记录未测，不用 `up`、reload 或生产环境代替预检。原生校验通过仍不证明实际登录、MFA、错误时拒绝访问或 WS/SSE 工作；这些留到获准的隔离环境验收。

### 授权部署后再启动

确认 Panel 的 `server/.env` 已合并环境变量，用户文件至少有一个 `nas-admins` 管理员，然后：

```bash
docker compose -f compose.yml config --quiet
docker compose -f compose.yml up -d
docker compose -f compose.yml exec authelia authelia config validate --config /config/configuration.yml
```

第一条只作静态校验，避免把展开的配置打印到终端；后两条是实际启动和容器内复核，不属于本地只读预检。

Compose 使用 Authelia 内置 healthcheck，不覆盖它。文件通知会写入 `config/notification.txt`，不会发送电子邮件；由于尚未配置 SMTP，密码修改和自助重置在模板中关闭。需要邮件时再配置 SMTP 并启用相关流程。

## 6. 备份与维护

Authelia 的整个 `deploy/authelia/config/`（含 storage encryption key、签名及用户配置）需单独保存在私有加密存储。需要复制该目录内的 SQLite 数据时，先暂停 Authelia 写入，不要只复制运行中的数据库主文件。NAS Panel 的 SQLite、布局、资料、环境和密钥见 [Panel 备份与校验](../../README.md#nas-panel-备份与校验)；两套服务的密钥不能混用。

Authelia 使用单实例 SQLite 和内存 Session。重启容器会清除 Authelia 浏览器登录会话（用户需重新认证），但 OIDC consent 和 TOTP 注册保存在 SQLite。需要高可用/多实例时再评估 Redis 与 PostgreSQL。

Compose 默认使用浮动标签 `authelia/authelia:latest`，并设置 `pull_policy: always`；每次执行 Compose 部署更新时会先检查上游镜像。若需临时回退，可在 Compose 环境中设置 `AUTHELIA_IMAGE_TAG`。

容器运行期间不会因为上游发布新镜像而自动替换自身。更新时执行 `docker compose pull authelia && docker compose up -d authelia`；SQLite 数据与密钥位于挂载目录，不会随容器重建删除。此模板不默认安装自动更新器，避免身份认证服务未经检查就被自动升级。

CI 每周使用 `latest` 镜像重新渲染并校验配置，提前发现上游配置格式变化。
