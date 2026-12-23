# 实际只读计划 + Create-only + 闭合 seed 验收（disposable runner）

独立入口：仅在可信 main push 的一次性 GitHub-hosted Linux amd64 runner，沿用已有 business fixture 的严格 root_guard、源码归档、已审核官方原版镜像、私网拓扑和真实 Panel 镜像。不是用户安装命令，无真实 NAS/已有项目许可；固定 production host paths 如果已有任何对象立即拒绝。当前新增入口的本地测试不执行 Docker；必须实际 CI 执行才能说 Compose 创建路径通过。

在与现有 private relay business fixture 相同的 runner prerequisites（Python 3.12 + server requirements、Docker >=28、官方依赖、原有 root runner 环境）下，单独执行：

~~~sh
sudo --preserve-env "$(command -v python3)" -B deploy/isolated/bridge_setup_create.py --disposable-runner --expected-sha "$GITHUB_SHA"
~~~

真实 runner 中只从被审核的当前提交归档源码并构建 Panel 与同一个 HAProxy 镜像；同一实际 relay fixture 拓扑（identity/app internal networks、独立 egress、真实原版 webMusic AOT 无额外 witness）。创建并只启动合成 Panel 和 native app，真实读取 Panel readiness、native /api/version 和匿名 /api/me 401；借用一次性 fixture 管理数据库的实际非 root store 注册单一合成 service row。不伪造任何实际用户的身份、native 账号绑定、会话或根 proof。普通用户安装绝不允许此 synthetic bootstrap。

CLI 实际路径：

1. literal root-private Compose JSON；缺失 HAProxy/Authelia 使用实际批准的不可变 local image IDs；真实容器/网络只读提名。原生产 enrollment_setup.py setup-plan + enrollment_setup_create.py create-plan。验证 plan 与实际 synthetic service ID/config revision、一开始只有 Panel/app running、missing roles 恰好为 edge/IdP。Compose CLI 的真实 canonical config/hash 由现有生产 helper 自己检查，不由 fixture 伪造。
2. 创建一个本 fixture 独有、同 Compose project label、未登记的 stopped orphan。实际生产 create-only 必须以 create_existing_unknown_service 拒绝，无 setup-create durable intent，无新增 edge/IdP，原 role CID、PID、StartedAt、RestartCount 全部不变，orphan 同样不变；fixture 仅删除自己刚创建的 synthetic stopped container。
3. 已审 Compose file 追加单个换行，实际 create-only 必须拒绝 source digest 漂移，无新增角色/意图/输出、原 role 状态不变；恢复自己的原始字节。这不是生产自动回滚。
4. 执行实际 root-reviewed create-only；只有精确缺失 edge/IdP 进入真实 Created/PID0，Panel/app 原 CID、image、进程、StartedAt、RestartCount 都不变。读取 root0600 policy/review、实际角色 CID/image、真实关联 ID/config revision 与 NOT_APPLIED/授权=false、terminal prepared_not_applied journal。核对 Created 的实际和预期地址分别记录，不能把未分配的地址声称运行证明。原 native anonymous API 仍实际正确。重复执行原参数与新输出路径皆拒绝，后者必须因 durable job，而不是输出文件存在。
5. 真 root enrollment_admin runtime-seed 消费该完整 policy / 原 IdP base，核对真实 immutable generation0 hold/target closed.map 和两端 selector，edge/IdP 仍未启动，authority.sqlite/active head/private cursor均不存在。若前述步骤不明确则不 seed。此处没有实际运行中的 gateway 503 / MFA / 业务授权；它是创建与 seed 之间的真实权限/安装前置验收，不是正向业务验证。

任何 fixture fault 只打印固定 safe stage/reason，不打印私有源、secret、实际证件/密码/完整 Compose/SQL 输出。没有完成的 native create intent 或清理不明时保留此一次性 runner 的私有状态直到 runner 被销毁，不通过反复 create 或清空账本隐藏失败。成功后仅清理由本 fixture 新建的随机 Compose 项目、网、私有目录。

此入口与 run_bridge_business.py 和双应用 fixture 独立。未接线 workflow；实际失败如 canonical/immutable local image/Created metadata 不兼容，需针对真实返回作窄修，不可改成任意源配置/跳过 readback/假正向授权。
