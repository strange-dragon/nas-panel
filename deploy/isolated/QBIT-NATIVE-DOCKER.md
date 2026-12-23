# 原版 qBittorrent + 实际 HAProxy adapter 验收（一次性 CI）

此测试是下一轮 qBittorrent Basic profile 的独立实测入口，**不启用生产 qBit**，不使用旧 fixture 创建静态授权或伪造浏览器/MFA。与已完成的 WebMusic 正向生产候选验收保持独立。只在可信 main push 的 GitHub-hosted Linux x64 disposable runner，以 root 本地 Docker 与 Python3.12 执行；不能用于真实 NAS。

## 固定上游来源

默认运行 [官方 qBittorrent 5.2.4-1 amd64](https://hub.docker.com/layers/qbittorrentofficial/qbittorrent-nox/5.2.4-1/images/sha256-f5d34c27db7853bef7262666561d1b6e84fbffde0ffa7e9e24ed21337f006ef1)，manifest 固定为
`docker.io/qbittorrentofficial/qbittorrent-nox@sha256:f5d34c27db7853bef7262666561d1b6e84fbffde0ffa7e9e24ed21337f006ef1`。
可选运行 [官方 5.3.0-1 amd64](https://hub.docker.com/layers/qbittorrentofficial/qbittorrent-nox/5.3.0-1/images/sha256-b8647ac72268a8982d4013ddab7f093a48534e8a80074cc72a4cdd0d78d3fc2e)，固定同页的原版 amd64 manifest。
HAProxy 使用 [官方 amd64 3.2-trixie 架构镜像](https://hub.docker.com/r/amd64/haproxy/tags) 的固定 index digest；脚本不接收镜像名、digest、URL、配置路径、外部 Docker context 或本地容器 ID 参数。Pull 仅在隔离网络创建前作为安装测试输入。随后复核实际 RepoDigests、architecture/OS、image ID、daemon、exact CID、独立内部网络及 fixture label，不复制/执行来自外部站点的额外脚本。

以主机本次生成的随机虚拟用户、密码与独立 CA 和双 SAN leaf，运行未经修改的官方镜像 /usr/bin/qbittorrent-nox。其 native HTTPS listener（8443）真正使用部署专属 IP SAN 和 DNS SAN；不使用代理来伪造 qBit 的 TLS/登录回复。所有容器都使用本次生成的 Docker internal bridge，不发布端口。Native qBit 非 root UID、read-only 容器文件系统、只挂本次隔离数据目录和只读证书，禁止 DHT/PEX/LSD/UPnP，下载目录为空，读取真实 API，不增加 torrent、也没有实际外网下载。

## 运行

先安装与 backend 一致的 Python3.12 requirements。工作流需保持 trusted main 条件，不接受 workflow_dispatch/PR/fork 任意输入。此脚本本身不触发 CI。

```sh
sudo -n --preserve-env=CI,GITHUB_ACTIONS,RUNNER_ENVIRONMENT,GITHUB_REF,GITHUB_REPOSITORY,GITHUB_EVENT_NAME,GITHUB_SHA,GITHUB_WORKSPACE \
  /absolute/path/to/venv/bin/python -B deploy/isolated/qbit_native_docker_fixture.py \
  --disposable-runner --expected-sha "$GITHUB_SHA" --version 5.2.4
```

运行第二个原版稳定版本可显式加 --version 5.3.0（一次只创建一组，分别清理）。在同一个普通 CI 的已审核 main job 中按需要运行，不每次强制额外 CI。避免为同一失败不断盲跑，输出只报告固定失败分类，不打印密码、认证头、SID、Docker日志、原始配置或响应内容。清理仅作用于本次随机标签且核对的已知全长 CID/网络 ID；强制删除只用于这一组临时测试容器，绝不能作生产 IdP/应用停启逻辑。

## 验收实际覆盖与不覆盖

- 真实 IP SAN、独立 DNS SAN/SNI 两次 SSL 握手同叶证书，错误 DNS 拒绝。测试生产 connector 在普通 trust store 下拒绝临时未信 CA，之后仅为当前测试进程的 certifi CA 路径指定独立 fixture CA；不改宿主信任，不替换生产 transport、SSRF 逻辑、API 或返回值，不关闭 TLS 验证。固定仅允许 fixture IP/32。
- 按官方 [Basic ≥5.2](https://github.com/qbittorrent/qBittorrent/wiki/Basic-Authentication-%28%E2%89%A5v5.2.0%29/143c96a5293e9e5c36bd84405cd3a2700d16a275) 契约真实匿名拒绝；原生错误密码及错误审核版本拒绝；真实两枚不同 SID，cookie-only 版本接口、空下载列表、原生同步 API。原版共享管理账号仍只管理一个实例；测试的 A/B 是两枚独立原生会话，不伪称两个应用账号。
- 原生 Host:443 错误与合法 bare Host 对照；两个 root-private Unix listener 上的真实 HAProxy，使用正式 bridge_proxy_plan 输出的两条规范化规则进行原版 TLS endpoint 验证，未经规范化的 Host 被拒，规范化后原版 WebUI HTML、版本 API 200。这个微型测试只有 root 私有 Unix 访问、无浏览器身份或对外入口。它**不**执行完整的双身份认证或发生产租约，绝不作为开放闸门依据。
- 真实生产 bridge state/coordinator 回收 A 的原生 SID，并实际携旧 SID 再请求 /api/v2/app/version 验证 401/403；B 的旧有效 SID 仍可访问；之后独立注销 B。所有状态记录与账号数据只在 fixture 存活。
- 最后真实验证本次 exact containers/net 仍一致后清理。无 host 修改、无持久新服务、无真实用户账号或生产授权。

## 真实 MFA/正向租约/浏览器组合的下一轮

run_bridge_business.py 的真实 Authelia/HAProxy/Panel/Chrome 与生产 issuer 已具备可复用基础。它故意仅接受已审的 webMusic profile；不能简单换原版容器镜像、把 qbit_version 置空或 fake grant 来假装业务通过。后续生产 qBit 研发应先明确 enrollment_runtime/transition/release_runtime 的单一 Basic profile，保持版本 pin、管理员组、共享权限确认、实际 native qBit 匿名 HTTP 检查和双 SAN 验证，才复用同一 fixture 做真实两名 Panel 管理者、排除组、业务根与 API、无感进入、原版 SID 回收、真实 grant/renew/withdraw、改权与关闭故障用例。具体边界见 [qBit next profile](../enrollment/qbit-next-profile.md)。不能从本 adapter 结果推断生产 SSO 安全性。
