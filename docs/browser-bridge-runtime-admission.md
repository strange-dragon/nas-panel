# 专用 webMusic 运行时准入（待真实生产方法验收）

仅支持已登记、独立受管、实际 TLS 的单一 webMusic 实例。继续使用既有 HAProxy、Authelia、Panel 和应用，不安装额外常驻进程，不接受已有通用代理的任意规则、用户浏览器提交的 proof/命令/路径或旧的 CI 回执。关闭是默认。需要一次专用配置、实际闭合安装和明确的 root 开通操作；不改 webMusic 源码或创建额外认证用户。

## 两种状态

- **active_admission**：root 已独立核验实际同代运行安全，允许这个服务进入正常浏览器绑定/认证流程。不是登录成功、也不是某个用户的权限证明。
- **用户业务成功**：用户正常登录 Panel、按需真实绑定自己的原生账号，实际进入 webMusic 后才知道是否成功。仍由既有 broker 验证 OIDC subject、当前 Authelia、ACL、服务/凭据修订和真实 native /api/me 账号。root 不读取或保管家庭密码、Cookie、Token、MFA 种子、不自动创建用户。宿主命令不伪报用户业务成功。真实 CI 业务成功不是某台 NAS 的活性凭证。

沿用闭合安装流程；在已审核的专用容器配置中，Panel 的真实进程非 root、无 capabilities、no-new-privileges，精确信任 HAProxy transport peer、禁止代理头改写来访地址、动态部署 ID 一致。不发布其他三个角色端口。专用网只允许已登记的四个独立端点，宿主禁止给未审核程序共享网关/Panel/IdP 网络命名空间。首版仅支持 root 管理的 Authelia file identity backend（/config 下普通文件），原始文件仅检查安全元数据，不读取家庭身份内容。

固定挂载：宿主 root 创建 /run/nas-panel-active（tmpfs、0755，active.json 0644），以**目录只读**方式给 Panel；/run/nas-panel-active-state（tmpfs、0700，current.json 0600）仅宿主使用，不挂载给容器。第一次启用必须先创建上述目录，确保是真实 tmpfs，不能由 Docker 自动创建在持久盘。Panel 仅拥有自己的数据和现有 inbox 写入权，无 Docker socket 或宿主控制目录。宿主 authority SQLite/私有运行文件不分享。所有宿主操作使用同一个 Host.db 的 flock。

## 显式入口

沿用已安装受信版本的 root CLI 和原有 --panel-uid：

    enrollment_admin runtime-activate <generation> <plan_sha256> <runtime_key> --enable
    enrollment_admin runtime-renew
    enrollment_admin runtime-withdraw

activate 只接受当前准确已验证安装的闭合代次：核对实际 Docker、网络、同一 master/worker 与进程 incarnation、真实 RO 配置/证书/CA/Lua、Panel 实例与只读 mount/部署、IdP 配置语义及健康。先空租约下开 worker RAM map，实际 TLS 请求验证匿名 IdP 与 native /api/me 拒绝、外部私有路由/控制路由拒绝、业务 backend 未增加命中；闭合配置 503 不能代替这些负例。只有前后同 pin 才保留、写入正向短租约，并读回实际 Panel 挂载；磁盘 map 永远 closed。

renew 不是 apply、不会主动打开关闭的 gate、不会重走家庭 MFA；每次重新检查实际当前 role/worker/IdP、挂载配置摘要、真实健康/匿名拒绝与精确 Panel 绑定、当前期望代次和实际旧 head。每轮不得超过整体18秒证明预算。默认 55秒 lease，建议已有 root 调度器每 15秒执行独立 oneshot（不能用一分钟采集器，也不需要额外常驻特权进程），普通用户不提供凭据。全量配置渲染、原生配置校验和 policy evaluation 只用于开通/变化，不是每轮重复。普通续租不修改持久 SQLite 或持久代理配置；只更新两个固定 tmpfs 原子文件。持久 SQLite FULL 每512个 publication 序号预留高水位（15秒间隔约2小时），编号只增不回收；块切换在仍有效且同代时保留原 grant epoch。旧批次撤销时烧掉所有未使用编号。每次发放前标记 root 私有 cursor pending，写入并核验完成才 ready；崩溃、时钟变化、过期和不匹配不能接着使用。首次开通完成后才写持久 active_admission；后续自动编排若引入外层 durable job state，必须同时验证它已完成，严禁外层未确认却调用普通 renew 兜底。

任何故障先撤回 head 并停止续租，确切可证明的 worker 才尝试物理 closed 并真 TLS 503 验证；未知命令回执不自动重复变更。旧 grant 不能跨过期或重新授权复活。实际闭合与文件撤销分别报告，不可确认物理关闭则未知。角色/身份源/时钟异常、断档或重启阻止自动重开；需要独立对账、恢复 IdP 当前用户组/注销旧会话并重新验真，不能删除账本。Authelia 的用户组缓存、已在途媒体响应的撤销边界不等同于下一次 broker 请求（已经发送的数据不能回收）。

schema 2 生产发行器只允许当前批准的 edge_groups。根运行态核验 Panel 必须使用 schema 2，而非历史 v1 配置。真实用户组收窄不仅是边缘代理拒绝：Panel 服务仍可按原 ACL 展示，但对已移除组不再投影浏览器桥接能力，status/bind/start/redeem/authorize 均拒绝，旧 grant epoch 不复活。无论自动还是手动，续租都核对已发行组集合与实际选定计划完全一致，旧 schema 1、旧 lease 或不一致组不会被升格延续。本人本地解绑不受其限制。
