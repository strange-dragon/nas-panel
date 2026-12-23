# 专用受管入口：完整候选与维护期闭合切换

此能力为首个真正执行受管代理配置代次的候选。**不是通用 HAProxy 迁移器，不是生产 SSO 已激活。** 现有任意反代、未登记域、未知身份后端、qBittorrent、多应用共存的代理均不适用本首版执行器；保留原入口，不改写。这份驱动不能自行开启单点登录，不会发布正向 active lease。面板申请及宿主 poll 仍只暂存。安装过目标闭合配置不等于该服务可以免密进入。

## 一次性专用 profile（已有容器，不新增常驻服务）

沿用 enrollment 的部署 ID、现有 Panel、HAProxy、Authelia、单个 webMusic personal 角色。四个角色严格对应固定本地 Compose 项目/服务、单 CID、image ID、同一 root 管理的独立 internal bridge 和静态 IPv4。仍是昂贵的受限 profile；不要求或尝试迁移其他应用。Panel、IdP HTTP 后端仅在该隔离网段，webMusic 上游证书必须同时含独立审核的精确 IP SAN 和 DNS SAN、可信 CA 与确切指纹。policy 的 `upstream_tls_name` 是该 DNS SAN（非 wildcard，非 CN，非公开域），只用于固定 SNI/证书验证，绝不 DNS 解析或改变固定拨入 IP。HAProxy 3.2 的证书主机匹配只检查 DNS 名及 CN；普通 iPAddress SAN 不能代替这个字段。宿主先以同一个固定 IP 分别用 IP SAN 和该 DNS SAN 建立受信 TLS，两次 DER 叶证书必须相同且匹配已登记指纹；实际驱动亦采用 HAProxy 已审核的 CA 文件单独重复验证。公开证书覆盖确切三个 sibling 域，禁止通配代理路由。未知 host、Host/SNI 不一致、别名路径均不打向应用；h2 跨域合并返回 421。不影响其他由既有独立入口承载的域。

使用受信安装树中的同一 `server/enrollment_admin.py`，root 执行，并继续使用普通 enrollment 的非 root Panel UID。以下称此命令为 `enrollment_admin`。首次（在专用入口启动前）：

1. `enrollment_admin runtime-init` 创建 root 私有目录 `/var/lib/nas-panel-enrollment/runtime`。将**独立审核**的官方 HAProxy Lua auth-request、对应 http.lua、LPeg 动态模块及上游 CA，分别安装到 `runtime/edge/inputs/{auth-request.lua,http.lua,lpeg.so,upstream-ca.pem}`。四个文件必须均为 root/0600，父目录 root/0700。宿主不下载、不执行未知代码；后续每代绑定这些确切内容，不静默升级 Lua 或 CA。
2. 配置**已有专用** HAProxy/Authelia 的独立目录只读 mount 和精确入口。示例为增量 profile，不是一份可直接覆盖用户 Compose 的全文。其他挂载、证书、环境、数据路径仍由部署者管理。部署者必须确保 HAProxy 和 IdP 使用已审核镜像、实际角色运行 UID0（专用目录/主 socket 不给 Panel）及独占配置写入。禁止 host networking 和共享主 socket。Panel 本身仍非 root，没有 Docker socket。
```yaml
# HAProxy role
entrypoint: ["haproxy"]
user: "0:0"
command: ["-W", "-db", "-S", "/run/nas-proxy-control/master.sock,mode,600,level,admin", "-f", "/run/nas-managed/current/haproxy.cfg"]
volumes:
  - /var/lib/nas-panel-enrollment/runtime/edge:/run/nas-managed:ro
  - /var/lib/nas-panel-enrollment/runtime/control:/run/nas-proxy-control:rw
  - /etc/nas-panel-enrollment/tls.pem:/etc/nas-enrollment/tls.pem:ro
# Authelia role: separate mount, preserve existing /config data mount
entrypoint: ["authelia"]
user: "0:0"
command: ["--config", "/run/nas-managed/current/configuration.json"]
volumes:
  - /var/lib/nas-panel-enrollment/runtime/idp:/run/nas-managed:ro
```
3. 在 root 私有目录准备完整的 Authelia **JSON** 基础配置（JSON 也是 YAML 的子集），保留当前已审核的 OIDC Client、签名钥、存储、用户数据、通知和 MFA 设置；不要转成一个空壳 IdP。首版仅接受单一专用 cookie `nas_panel_identity`、审核的域与 issuer、`server.address=tcp://:9091/`、default deny 与单条 exact issuer deny，不接受其他已有 access-control 规则。模板生成的 YAML/Go 模板不自动解析或展开；这类用户先保留原配置并人工完成独立迁移审核。当前 profile 不允许把其他 IdP/应用规则交给本工具合并。
4. 创建但**尚未启动**上述专用角色容器，使用已由 root 分配并审核的固定 IP，读取真实 CID、镜像 ID、daemon ID、network ID、project/service 标签、确切公开/上游指纹及 Panel service revision，形成完整 enrollment policy（不是待审核模板）。保持同 CID，不执行 recreate；CID/镜像/证书变化需要新审核，不恢复旧账本绕权限。将两份完整 policy/base JSON 设为 root/0600。执行 `enrollment_admin runtime-seed /etc/nas-panel-enrollment/reviewed.json /etc/nas-panel-enrollment/idp-base.json`，仅在未入账本且两个 selector 都不存在时生成**首个闭合**配置，不会启动/重载服务。首次启动这些确切容器并校验当前配置后，执行原有 `enrollment_admin enroll <同一 reviewed.json>`，实际前后核对 daemon、网络、角色、证书。任何不匹配停止使用该 profile；不得为了通过校验修改已登记身份或删除账本。此首代需要真实安装验收。
5. 宿主调度器继续使用原来的 `poll`。普通用户仍只看到候选；不追加另一个 worker 或特权常驻服务。

## 维护期明确闭合操作（可审阅，不自动触发）

在管理员明确接受此受管域维护期，且已知当前受管实例确切闭合时：

```sh
enrollment_admin runtime-stage /etc/nas-panel-enrollment/idp-base.json
enrollment_admin show
enrollment_admin runtime-install-closed <generation> <plan_sha256> <runtime_key> --maintenance
```

第一步在两个私有目录生成完整 HAProxy hold/target 和 Authelia JSON，代次绑定现有队列的准确计划、原始 policy、IdP 完整内容、Lua/CA 内容，选择器均使用同目录原子 rename。证书和相应角色容器必须持续匹配。未触发明显维护标记不会运行切换。实际切换时：

- 独立真 TLS、master 私有 Unix 对端凭据、master/worker marker、worker-local closed map、容器内文件摘要、同代 IdP 健康确认先前 baseline。发现仍开放立即拒绝调用本闭合执行器。
- 两份候选均原生配置校验，通过后先收回旧授权，持久记录意图。
- 原子选中硬拒绝 hold，私有 master reload，等待唯一 worker 且实际 TLS 503/精确 marker。不是仅看退出码；不让旧 workers 继续接流量。
- 只对同一准确 IdP CID 发 SIGTERM stop（Docker 禁用自动 SIGKILL），观测该 CID 干净退出且无 OOM、重启状态或进程换代，再 start；不 recreate、不 pull、不触碰其他容器。原生健康检查、当前文件 hash、各实际批准组的 Authelia check-policy（two-factor），随机 outsider deny。保留正常 Panel/OIDC 路由。这个检查**不是**实际 TOTP 登录。
- 重载目标完整配置（仍 closed），重新独立观察实际 worker 和 TLS 闭合响应；对待接入业务的同一 worker，原生 TLS health check 必须 UP/L6OK（无 HTTP 请求，不访问业务账号）；记录 `closed_installed`。
- 只有两端操作已准确完成且原生只读策略检查明确返回错误策略，重新证明当前代仍闭合后，才能自动恢复已证明闭合的上代。任何超时、取消、身份或操作结果不明均保留 `uncertain` 或未完成意图，不自动再发停止、启动或重载；不因观察到 CID 已停止就猜测先前操作已结束。绝不启动替代或未知容器。必须人工对账，不能删 ledger、重试开启或从旧 receipt 生成 lease。实际开放代次恢复和业务链撤权仍需下一阶段独立验收。

完整的 native gate 打开只在一次性受控私网验收由相同 target 代次做；生产 CLI 没有该操作。真实驱动、MFA、两独立真实 webMusic 账号、端到端 cookie/撤权的集成通过前，不可宣称生产无感进入。若浏览器或实际应用不支持此 profile，仍用原生登录。


### 旧登记升级

旧 policy 不含 `upstream_tls_name` 时，只可继续读取原 staging 账本；不得生成或安装 managed runtime，更不能以 IP、CN 或访问头自动推断身份。为尚未安装任何 runtime selector、从未有 active lease 账本的旧阶段，root 可在原登记 JSON 中**只**加入每个候选的审核 DNS SAN，确认证书本身仍是原已登记指纹，然后执行：

```sh
enrollment_admin review-upstream-tls /etc/nas-panel-enrollment/reviewed-with-dns.json
```

工具重新核对本机部署与双 SAN 同证书证据，原子迁移根账本并更新期望计划代次，保留所有候选修订号、永久退役标记及原回执。若证书必须换发（指纹变更）、已有 runtime selector/活动租约账本，或其他登记字段也有变化，不允许该命令自动迁移。保持原生登录与关闭，保留账本，另行核对既有运行态与新授权，禁止删除/重建旧账本绕过。
