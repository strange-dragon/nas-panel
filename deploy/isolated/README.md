# R09：Compose 管理界面 隔离验收

仅用于独立测试项目，不是可直接覆盖生产的部署配置。这里使用 HAProxy 3.2、Panel 自己的 OIDC 回调和现有 Authelia 模板。没有 Lua、ForwardAuth、已有生产域名、公网端口或 Docker socket。验收生产代理策略或其它服务不属于本模板。

## 1. 准备隔离工作目录

在获准的测试主机上，把**完整仓库 checkout** 放在独立目录，进入本目录。不要把 Compose 粘贴到其他目录：其构建上下文引用仓库根目录，并且相对挂载必须继续指向这里。可在终端以独立项目名管理；若由 Compose 管理界面 管理，也应保留这个目录结构和独立项目名，不与任何已有 stack 重名。

```bash
mkdir -p local/authelia local/tls
cp ../authelia/{init.sh,configuration.example.yml,users_database.example.yml} local/authelia/
bash local/authelia/init.sh auth.r09.test panel.r09.test
```

已有初始化文件时不要覆盖。初始化会使用现有 Authelia CLI 生成隔离配置；这是获准后才执行的步骤，不是只读预检。只创建独立测试用户，至少一名属于 `nas-admins`、一名不属于，沿用[已有 Authelia 用户与配置说明](../authelia/README.md)。不要复制真实账号、生产配置或真实环境的 OIDC 凭据。

把获准的两主机测试证书链及对应私钥合成的 HAProxy PEM 放到 `local/tls/hosts.pem`，将对应测试 CA 信任证书放到 `local/tls/ca.pem`（这里只需要公有证书，不需要 CA 私钥）。证书须覆盖 `auth.r09.test` 和 `panel.r09.test`，同时被测试浏览器信任。确保只让所需运行身份读取文件，不设全局可读私钥。所有 `local/` 内容均被 Git 忽略，不上传。

在运行浏览器的测试主机上，将两个 `.test` 名称仅解析到 `127.0.0.1`。容器内通过私有网络别名让相同名称指向 HAProxy；因此浏览器和 Panel 的发现、换票请求使用完全相同的 HTTPS issuer。不要为测试关闭证书校验，或把 issuer 改成内部 HTTP 地址。

## 2. 静态预检与隔离启动

本模板固定前后端都使用 HTTPS 443，以匹配现有 Authelia 初始化脚本、浏览器 Host 和回调。若测试主机的回环 443 已被占用，不要停用旧服务或直接发布到外网，改用空闲的隔离主机。若必须单独定制端口，浏览器与 Panel 需要同一个带端口的 HTTPS issuer，Authelia 公共 URL、客户端回调、Panel 公共 origin、HAProxy 监听/匹配与证书信任都须重新一并核对；只改单端映射不受支持。[Docker 端口发布说明](https://docs.docker.com/engine/network/port-publishing/)另有旧版 Engine 的 localhost 限制，不能用本模板给旧环境许诺网络隔离。

```bash
docker compose -p nas-panel-r09 config --quiet
docker compose -p nas-panel-r09 run --rm --no-deps proxy haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg
docker compose -p nas-panel-r09 run --rm --no-deps authelia authelia config validate --config /config/configuration.yml
docker compose -p nas-panel-r09 up -d --build
```

第一条只验证 Compose，不会展开并打印密钥；中间两条原生校验会在隔离项目内运行一次性容器（可能拉取镜像），不是只读源码检查；最后一条才启动测试服务。唯一发布端口是 HAProxy 对本机回环的 HTTPS；Panel 和 Authelia 不发布宿主机端口，只连测试项目内部网络。Docker 正常构建或拉镜像与容器运行时的内部网络是两回事。

## 3. 验收与清理

- TLS 信任生效后，打开 `https://panel.r09.test/`，使用两类测试账号分别从入口登录、完成已配置的 MFA、返回 Panel。确认普通成员看不到管理项，退出能结束会话；Docker 卡片不应伪造计数。
- 检查 `https://auth.r09.test/.well-known/openid-configuration` 的 `issuer` 精确等于 `https://auth.r09.test`。对相同 HAProxy 使用不在清单内的正常 Host 应被拒绝，不能落到默认后端。只在测试主机执行；不扫描网络。
- 停止本次项目使用 `docker compose -p nas-panel-r09 down`。它不会删除命名测试数据卷或 `local/`，不要对已有项目使用 `down -v`。确认要删除隔离测试数据时单独处理本项目。

静态校验通过不表示真实登录、MFA、退出或代理故障行为已验收；只有完成对应运行测试才记录通过。

## 4. 一次性烟测

仅在有 Docker Engine 28+ 和 Compose v2.24.4+ 的专用测试机上，以非 root 用户和组运行 `bash deploy/isolated/smoke.sh`。脚本只打包当前 checkout 的 **HEAD** 版本，从空目录生成临时项目与测试证书，不读取你部署目录中的 `local/`。烟测仅给临时 Authelia 文件库添加一个不可登录的禁用用户；不会改动正式的空用户模板、创建可用账号或输出密码。会构建镜像并启动三个测试容器。Docker 为烟测分配一个只监听回环的高位端口，不占用或要求宿主机能绑定 443；容器、TLS 主机名、浏览器手动验收及 OIDC 公开 URL 仍使用标准 HTTPS 443。脚本核对 Panel 就绪、Authelia 发现文档和登录跳转后自动清理本次项目。烟测的 Authelia 以测试用户和组运行，保留临时配置的私有权限与可清理性，不改默认部署身份。失败时仅报告诊断状态和退出码，不打印配置、响应正文或敏感数据。首次构建需要下载既有镜像和锁定的依赖，请勿在生产 NAS 上执行。

流水线仅在推送 `main` 且实际改动隔离部署输入时，在现有 Authelia 校验任务内运行烟测；文档改动、PR 和每周校验不会额外启动容器组。仅通过基础检查，不能证明 MFA、换票或退出已经验证；这两种模式都不访问真实账号或实体 NAS。

### 可选的真实浏览器烟测

在同样的专用测试机上，以非 root 身份运行：

```bash
bash deploy/isolated/smoke.sh --browser-login
```

额外需要 Linux 上配套的 Chrome 146+、ChromeDriver、NSS 的 `certutil` 和 Python 3.10+。现有 CI 使用的 [Ubuntu 26.04 runner 镜像](https://github.com/actions/runner-images/blob/ubuntu26/20261214.36/images/ubuntu/Ubuntu2604-Readme.md) 已预装这些工具；普通手动烟测不需要浏览器。符合路径条件的现有 Authelia 任务只启动一次隔离栈，在基础检查后继续运行此浏览器阶段。

此模式在同一临时项目中创建一个普通成员和一个管理员，两者使用独立随机凭据和各自全新的浏览器配置。密码随机生成，TOTP 由 Authelia 官方命令预注册；浏览器仍须正常通过密码和 TOTP。浏览器使用单独的临时配置，只额外信任本次测试 CA，并保留证书和域名校验。仅两个测试域名映射至本次分配的回环 HTTPS 端口，不改宿主系统的 DNS 或信任库。测试经标准 OIDC 回调后确认 `/api/auth/me` 返回各自正确的角色与用户组，并用只读审计 API 验证成员得到 `403`、管理员得到 `200`。两者分别在 Panel 退出，再确认身份变为未登录、审计接口返回 `401`；烟测还会只读确认临时会话表不再有会话记录，避免把删除浏览器 Cookie 误当成服务器已撤销会话。成员会话还会通过同一个 HAProxy 读取完整的 SSE 更新；退出后须确认已打开的流正常结束，再次请求流返回 `401`。首帧和结束分别有独立时限；提前断开或请求错误不会算通过。不保存浏览器日志、截图或网络记录；口令和 TOTP 配置只在私有临时目录/进程里存在，结束后与测试栈一同清理。

不验证 Authelia 全局退出、TOTP 自助注册或真实 NAS。若本机没有这些预装工具，仍可运行默认烟测；不要为了测试关闭浏览器沙箱或 TLS 验证。

### 无需 FreeP 的手动 GitHub Actions 验收

仓库的 **Actions → Isolated NAS Panel acceptance → Run workflow** 提供仅手动触发的替代路径。选择 `main`，先确认本次运行不会超出账户的 Actions 免费额度，再勾选额度确认并运行。确认字段不会读取账单，不能替代账户的免费额度或超额停用设置。普通提交和 PR 不触发这项任务；它不发布镜像，也不上传诊断产物。单个作业最多 20 分钟。

该任务运行上面的现有浏览器脚本，在一次性 Docker 环境中验证合成管理员/成员登录、MFA、退出和 SSE，不接生产 NAS，也不验证真实上下游服务的关联和首页数据。
