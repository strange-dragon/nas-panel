# Authelia for NAS Panel

这是 NAS Panel 的独立 Authelia OIDC Provider 部署模板。生成配置和密钥时不需要 NAS Panel、Caddy、DNS 或 Authelia 服务在线。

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

将示例域名替换为最终 HTTPS 主机名。脚本会创建本地忽略目录 `config/` 和权限为 0600 的 `panel-oidc.env`，并生成：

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

## 4. Caddy 与网络

Compose 会创建 Docker 网络 `nas-panel-proxy`。Docker Caddy 和 NAS Panel 容器必须都加入此网络。示例 Caddyfile 假设服务名为 `authelia` 和 `nas-panel`：

```caddyfile
auth.example.com {
    reverse_proxy authelia:9091
}
panel.example.com {
    reverse_proxy nas-panel:8788
}
```

Authelia 的宿主机端口只绑定 `127.0.0.1:9091`；容器间优先使用网络地址 `authelia:9091`。不要把 9091 暴露到公网或局域网。若 Caddy 运行在宿主机，可直接使用 `127.0.0.1:9091`。

若 Caddy 和 NAS Panel 由 Dockge 的其他 Stack 管理，在它们各自的 Compose 中引用该外部网络，而不是再次创建同名网络：

```yaml
networks:
  nas-panel-proxy:
    external: true
    name: nas-panel-proxy

services:
  caddy:
    networks:
      - nas-panel-proxy
```

NAS Panel 容器也要加入同一个外部网络。反向代理上游地址分别使用 `authelia:9091` 和 NAS Panel 的容器服务名及端口。

**不要在 `panel.example.com` 前面再套 Caddy `forward_auth`。** NAS Panel 自己完成 OIDC 授权，外层再加认证会造成双重登录并可能拦截 OIDC 回调。Caddy 要保留原始 Host 与 HTTPS scheme，令 Authelia Discovery 发布正确的 issuer。

## 5. 启动与校验

确认 Panel 的 `server/.env` 已合并环境变量，用户文件至少有一个 `nas-admins` 管理员，然后：

```bash
docker compose -f compose.yml config
docker compose -f compose.yml up -d
docker compose -f compose.yml exec authelia authelia config validate --config /config/configuration.yml
```

Compose 使用 Authelia 内置 healthcheck，不覆盖它。文件通知会写入 `config/notification.txt`，不会发送电子邮件；由于尚未配置 SMTP，密码修改和自助重置在模板中关闭。需要邮件时再配置 SMTP 并启用相关流程。

## 6. 备份与维护

一起备份整个 `deploy/authelia/config/`、NAS Panel 的 `server/.env` 和 `server/data/auth.sqlite3`。不要丢失 Authelia storage encryption key 与 Panel `SESSION_SECRET`。

Authelia 使用单实例 SQLite 和内存 Session。重启容器会清除 Authelia 浏览器登录会话（用户需重新认证），但 OIDC consent 和 TOTP 注册保存在 SQLite。需要高可用/多实例时再评估 Redis 与 PostgreSQL。

Compose 默认使用浮动标签 `authelia/authelia:latest`，并设置 `pull_policy: always`；每次执行 Compose 部署更新时会先检查上游镜像。若需临时回退，可在 Compose 环境中设置 `AUTHELIA_IMAGE_TAG`。

容器运行期间不会因为上游发布新镜像而自动替换自身。更新时执行 `docker compose pull authelia && docker compose up -d authelia`；SQLite 数据与密钥位于挂载目录，不会随容器重建删除。此模板不默认安装自动更新器，避免身份认证服务未经检查就被自动升级。

CI 每周使用 `latest` 镜像重新渲染并校验配置，提前发现上游配置格式变化。
