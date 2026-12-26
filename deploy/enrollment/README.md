# 已有 Compose 的登录接入审核（可选，默认关闭）

在**现有** NAS Panel、HAProxy、Authelia 和 webMusic/qBittorrent 之间建立有限的配置申请通道。不要为此把 Docker socket、宿主状态、TLS 私钥或特权容器给 Panel。页面可申请建立、调整用户组及停用；通过表示「候选已暂存」，并非「已应用」或「账号已登录」。停用申请也不会声称已经撤销一个正在运行的代理。

### 一次性登记

此首版只支持**已登记的稳定单实例**。每个角色可以在不同 Compose 项目，但各角色须只接入同一个由 root 管理、无旁路的 internal bridge 且各有一个固定私网 IP；不合规时保持现有登录。应用上游须用 HTTPS，证书的 IP SAN 和信任链有效。qBittorrent 仅管理员，按实际已审核的稳定版本选策略；不要关闭应用原生验证。webMusic 使用个人账号。普通单网或多网、明文上游、反代分散或未审核的环境不可由此工具直接应用。本工具不会自行迁移网络。

1. 在宿主安装受信任版本（例如 `/opt/nas-panel`），其源码、Python 解释器、虚拟环境、依赖和所有父目录均需由 root 管理且普通用户不可写。不要从 Panel 数据卷或可写 checkout 以 root 导入代码。依赖沿用 `server/requirements.txt`。仅支持 Linux、本机 rootful Docker 和固定 `/run/docker.sock`。准备独立非 root Panel 数字 UID，例如 9912。
2. 将随附 `policy.template.json` 复制到 root 自有目录并设为 0600。填写本机部署 ID、现有三个基础角色的 Compose project/service，及每个目标的 Panel 实例 ID、配置版本、公开域、准确上游地址、凭据模式、原始 ACL、管理员组和授权组上限。候选 ID 和部署 ID 取独立随机 32 位小写 hex；已登记的候选不可换绑。新登记请提供 `upstream_tls_name`：上游证书实际的精确 DNS SAN（不是 IP、CN、通配域或 URL）；拨入地址仍是实际固定私网 IP，并要求同证书的 IP SAN。旧登记仅可暂存，受管运行切换必须显式复审，详见 [managed runtime](managed-runtime.md)。上游证书 SHA256 取**独立审核**的 TLS 叶证书 DER 摘要，不是从不受信网络自动接受的值。HAProxy 上已准备的 `/etc/nas-enrollment/tls.pem` 是宿主 root 私有 0600 文件的只读 bind；首版仅识别确切文件挂载，不复用不明证书目录。
3. 以下命令中的 `9912` 必须改为真实 Panel UID；命令只在宿主本地执行。使用受信任 Python/venv 的绝对路径。

```sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 prepare /etc/nas-panel-enrollment/policy.json
```

这只读取**提名的** Compose 角色，不扫描其他容器的环境或凭据。确认输出的 root 私有 `reviewed-policy.json` 中的 daemon、CID、image ID、IP、网络、TLS 指纹及范围，再登记：

```sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 enroll /var/lib/nas-panel-enrollment/reviewed-policy.json
```

登记相同数据可重试；同一账本不接受静默更换 CID/域名/组上限。容器重建或证书轮转后需重新审核；首版未实现在线换绑/换权。勿删除账本强制绕过：它包含永久退役标记和幂等记录。备份/恢复必须保留整套 root 私有状态、单写者和独立运行授权，不可倒带旧活动租约。

### 面板连接及处理

只向非 root Panel 挂载两个**目录**（不挂单个文件，以支持原子替换）：

```yaml
volumes:
  - /run/nas-panel-enrollment:/run/nas-panel-enrollment:ro
  - /run/nas-panel-enrollment-inbox:/run/nas-panel-enrollment-inbox:rw
```

`/run` 重启会清空；每次开机**先**运行一次宿主 poll 创建目录并恢复投影，再启动有以上挂载的 Panel（防止 Docker 自动建成错误 UID）。把以下命令加入**已有**分钟级调度器，或者手动执行；不增加常驻 root 服务。每轮最多处理 4 份申请、检查 128 个目录项；SQLite 最多 4096 份唯一回执。遇积压、冲突或容量不足保留现状给操作员对账，禁止自动强制执行或清理永久记录。在同一文件系统上设置 inbox 独立容量/文件数配额，专用 Panel UID，不与其他容器共享。

```sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 poll
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 show
```

只读 root 投影包含已审核的候选、权限上限、所需管理员组和当前期望版本；每份申请仅含随机 ID、候选 ID、操作、CAS 版本、组。接入/修改不得增加宿主未批准的组，默认情况下 retire 是永久退役；create 永远不能撤销退役。重复相同申请只返回同一回执。崩溃可从 SQLite 重新投影，最新回执优先。页面不提供路径、IP、配置文本、镜像或命令。

### 原生预检与执行边界

`show` 给出准确代次、计划摘要和私有计划文件。`preflight <generation> <sha256>` 对**当前**代次和摘要执行固定只读检查：前后核对同一 daemon/CID/Compose role/image/network；本机证书、上游 IP SAN/TLS 指纹匹配；让上述 HAProxy 容器实际检查独立 503 候选语法，并让同一 Authelia 容器验证其**现有**配置。不会重载，不会验证待合并的 Authelia 片段或声称运行网络已经闭闸。计划的审核片段由正式应用 `build_preview(..., "session_bridge")` 合并产生；所有目标/组只来自登记或其子集，临时关闭配置没有任何转发 backend。**不要把这个 503 测试配置覆盖现有共享入口**。

正式切换器仍未启用。其接口须消费 `deployment + generation + sha256 + 固定 daemon/role pins`，不接受页面参数；以独立 root 单写账本记录每个意图和操作结果。必须在宿主锁内做以下步骤：准备完整、独立渲染且兼容已有路由的代次，原子换目录选择器（非单文件 bind），验证两端实际读取的是同一代；先保持受影响域与控制路由关闭，在确切 worker 上观测 503，同时验证不相关服务不受影响；对同一容器重载，或确认停/起始终是同一 CID。校验实际 Authelia 策略、TLS、用户组/退出、多用户业务授权及 ACL，撤权立即生效、旧连接/票据不可复活；只在独立实时证据有效后发短期 active lease。新代次失败回到此前**已知关闸**代次并再读真实 worker；恢复证据不足则标 uncertain、保持拒绝、阻止后续推进，交操作员核对。不允许 `candidate_not_applied`、语法通过或旧回执自发激活。

一次性 Linux GitHub-hosted runner 可取同一正式队列生成的两代字节运行 `python deploy/enrollment/check_closed_runner.py --disposable-runner`（仅可信 main 运行；先安装现有 Python 依赖、准备本地官方 `haproxy:3.2-trixie` 镜像）。仅在新建 internal 网络/临时容器观察 TLS 503 代次、同 CID 重载、拒绝非法配置及 stop/start 回滚；不验证 Authelia 或 SSO，不操作已有容器。这份检查不默认触发 CI。

### 明确允许同一实例退役后重新接入

首次宿主审核时，可在受管策略某个 `candidates[]` 对象中明确设置 `"allow_reenroll": true`（单实例安装规划输入为 `candidate.allow_reenroll`）。这是宿主 root 的选择，不是页面可修改的权限。省略或设为 false 保留原行为。已启用部署的策略、代码和种子有校验；本项不热迁移旧授权，请勿删除台账、强制改 JSON 或复用旧票据来开启。

仅自动应用的单 webMusic 或固定双应用配置支持重新接入；stage-only 不支持。宿主必须已经完成该实例的退役、记录成功回执和确切闭合结果。管理员可在页面按原组上限选择组，并提交当前候选版本；qBittorrent 始终限原管理员组。没有新端点、用户名/密码、命令或额外服务随申请传入。即使私网采集仍可用，也不等同于公共入口已开启。

成功申请仍只是入队。宿主重新验证候选、收据、既有进程/权限状态，执行封闭安装并为新接入签发新的授权代次。双应用仍有短暂全局维护。签发前不应宣布可用；中断或未知结果不能重放来签发新授权。全部退役后不必为了重新接入而续签空授权；缺失、不可信或包含此服务授权的读回不能替代闭合证据。

### 双应用续期故障：如何判读

目前双应用 profile 中，webMusic 和 qBittorrent **没有独立的运行租约**。任一应用停止或宿主不能核实任一角色，一次续期失败就能撤回整组逻辑授权；这不是两个应用都崩溃的证据，也不会删除账号或停止容器。页面的“无法确认”不代表 HAProxy 已经实际返回 503。“共享网关”摘要会并列显示已暂存入口的授权确认数、各应用上次探测结果及其时效；这些数据是只读观察，不是宿主证明，也不能确定哪项组件导致共同撤权。

1. 在应用单点登录接入页面展开“宿主核对步骤与交接信息”。按候选编号和目录版本定位该实例；有未决申请时先核对原回执，不要重复送审。
2. 宿主管理员核对双应用续期/自动应用服务**首次**失败的日志。若是 `dual_snapshot/dual_role_changed/…`，请检查两个应用及 HAProxy、Authelia、Panel 的运行状态、已审核的容器身份和网络归属。该码自身不能区分哪一项或证明仅有一个应用故障。闭合结果无法核实也不能视为成功关闭。
3. 按当前宿主流程核实、处置并重新审核运行授权；页面只在重新读到相符的宿主目录和运行回执后展示相应操作。不要通过重建同名服务、清理授权账本或重放旧快照来恢复授权。

**尚未提供单应用故障隔离。** 当前只有一个网关放行状态、一份包含全部暂存服务的授权记录、一个世代；私网 relay 也绑定同一份运行证明。继续给“健康”成员续期不能仅凭另一个成员的运行状态推断。现有 split-closed 和 split-observe 仅是测试候选：可以核对停止角色及剩余角色的部分静态/内核形状，但没有上线迁移、每服务持久授权和独立实际路由证明；不能将其结果用作生产正向授权。当前版本保持原有共同关闸，没有启用新的运行模式。若要升级，在保留同一 HAProxy 和 Authelia 的前提下，至少需要：

- 由宿主显式迁移为独立的每服务路由开关、运行证明、不可重放的世代及撤权记录；私网 relay 仅接受它实际依赖的已审核作用域。Panel 不签发权限也不接触 Docker socket。中途失败不得回到旧的开放配置，新旧两套授权不得并存。
- 单项故障必须有受审宿主证据证明其入口和私网凭据已经失效、共享组件仍然可信、健康服务的实例及网络隔离未变；共享组件、权限、身份或网络归属无法核实时仍应共同关闭。
- 验收须在独立测试宿主上实际分别停止两个应用、以新身份重建实例、重启或替换共享组件，并覆盖续期/退役并发、过期、进程中断和旧回执重放。健康应用保留其原有账号权限、故障应用不能使用旧授权以及共享故障下两者均拒绝都应逐项验证；不得将本地模拟当作此项验收。
