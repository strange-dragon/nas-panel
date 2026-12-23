# NAS Panel：可选宿主调度

只在已独立审核的受管 HAProxy/Authelia/webMusic profile 和同版本宿主工具具备 **生产正向授权发行、续租、撤销** 三个入口后使用续租单位。本目录不做自动安装、启动、服务升级或激活，不更改 NAS Panel 的 Docker inventory unit。此为 systemd 例子，脚本和镜像必须与已审核版本保持一致。未通过真实会话验收的环境仍使用原生登录。

一个 timer 触发短暂 root oneshot，不增加常驻 root 程序，续租期没有用户密码、TOTP、静态授权清单、任意命令或页面输入。管理操作仍需根账本锁；不把 Docker socket 给 Panel。root 检查机的 Docker socket 已具有宿主级强权限，systemd 沙箱是纵深防御，不将它说成真正低权服务。

## 一次设置，默认不激活

1. 完成[登记](../README.md)及[专用受管入口](../managed-runtime.md)的安装和真实身份审核。将受信、root 所有的代码和依赖置于 `/opt/nas-panel`（包括 `venv/bin/python` 和 `server/enrollment_admin.py`），普通用户不能修改其任一入口或父目录。按安装路径调整 unit 中两个绝对路径。不可从 Panel 数据卷、未知 checkout、容器内路径或动态下载脚本以 root 运行。
2. 确认宿主 `/run` 文件系统是 tmpfs，且 Panel 的实际专用非 root 数字 UID/GID（示例 9912，不应猜测）。把 `nas-panel-sso.conf.example` 中 inbox 数字所有者改为实际映射，再以 root 0644 安装至 `/etc/tmpfiles.d/nas-panel-sso.conf`；系统引导时由 tmpfiles 在 Docker/Panel 启动前准备目录。首次安装可执行 `sudo systemd-tmpfiles --create /etc/tmpfiles.d/nas-panel-sso.conf`。在主机验证 root 投影 0755、私有状态与 native-admission 0700、inbox 0700（实际 Panel UID）后再添加 Compose 挂载。只做目录准备，没有任何正向授权。
3. Panel 非 root 容器使用三个固定目录挂载，必须独立保留各自的 mount，不能换成单个文件或透出私有账本。

```yaml
volumes:
  - /run/nas-panel-enrollment:/run/nas-panel-enrollment:ro
  - /run/nas-panel-enrollment-inbox:/run/nas-panel-enrollment-inbox:rw
  - /run/nas-panel-active:/run/nas-panel-active:ro
```

`/run/nas-panel-active-state`、`/run/nas-panel-native-admission`、宿主 SQLite/lock、HAProxy master 控制 socket、Docker socket 不得挂载给 Panel。active 目录是 root 临时投影，容器内 Linux mountinfo 须显示独立 RO tmpfs（不要替换宿主目录 inode；只原子替换其中的 active.json）。确保已登记 HAProxy 对端 IP 和 Panel 同网段内其他实体不能伪装其网络身份。运行业务路由时保持上游证书身份、真实 ACL 和非 root 权限检查。

4. Panel 生产环境变量在首次明确 opt-in 时填写（不要使用静态 service revision 或 qBit 静态授权环境变量）。HAProxy 与 Panel 只共用独立网关秘密，保存在部署者已有 secrets 或 root 私有环境配置中，不放进 unit、日志或公开投影。

```dotenv
NASP_SSO_ENROLLMENT_ENABLED=1
NASP_BRIDGE_ENABLED=1
NASP_BRIDGE_ACTIVE_DEPLOYMENT=<已登记32位小写hex部署ID>
NASP_BRIDGE_TRUSTED_PEERS=<已登记精确HAProxy IPv4>/32
NASP_BRIDGE_GATEWAY_SECRET=<双方现有独立32到256位ASCII非空白秘密>
```

只需要面板暂存申请，不需要启用 bridge，则保留 `NASP_BRIDGE_ENABLED` 默认关闭。业务已开启的动态模式与 `NASP_BRIDGE_REVIEWED_REVISIONS` / `NASP_BRIDGE_QBIT_VERSIONS` 严格互斥；不要把旧静态授权当续租失败回退。首次改变容器环境或挂载需要按宿主审核新 CID；不能保留旧登记、直接以新容器身份续租。关系绑定、OIDC 和认证配置仍沿用 operator policy，不另加应用服务。

5. 审阅相应 units，把它们以 root 0644 安装到 `/etc/systemd/system/`，再执行 `sudo systemctl daemon-reload`。不自动启用任何 timer。下面用 UID 9912 作示例，请替换全部实例名称和命令参数。

## 可选：只自动处理页面提案

已有符合权限/锁与失败语义的 root 调度器在每分钟执行 `enrollment_admin --panel-uid 9912 poll` 时，不需要另启此 timer。否则可显式启用：

```sh
sudo systemctl enable --now nas-panel-sso-poll@9912.timer
```

这只轮询有界 typed inbox，生成候选与回执，不允许自动 reload、安装、开放路由或发租约。宿主非 root inventory 单元不兼任该任务：60 秒快照是只读职责，不扩大其权限。配置、组及服务退役变化仍会使不匹配的运行授权不能续租；页面的 staged/retired 是期望状态，不是运行结果。

## 推荐：一次宿主授权后由页面自动应用（单个专用 webMusic）

新登记、已 seed 的专用闭合入口可以由 root 显式启用自动模式。启用前确认审核的服务、固定容器、TLS 身份、IdP 文件和组上限正确；每次改组会重载专用 HAProxy 并短暂重启专用 Authelia。旧 staged/不明代次不会自动接管。自动模式与下文手动维护流程互斥；已经启用自动模式后不可用手动 stage/activate 绕过外层账本。

```sh
sudo systemctl stop nas-panel-sso-poll@9912.timer
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 runtime-auto-enable /root/reviewed-idp-base.json --maintenance
sudo systemctl start nas-panel-sso-renew@9912.timer nas-panel-sso-auto@9912.timer
```

仅在明确返回 automatic_ready 后启动 timer。两个 timer 均不自动开机恢复，不使用 [Install]；已审核范围之外的服务仍保留原登录。auto 每次最多处理一个提案，完成后30秒再次检查；无待处理变更不重载。续租仅在外层记录与当前租约 epoch 匹配时有效。自动变化结果不明则阻塞、不重试和不自动续租；退役仅撤销受管入口，不卸载应用。服务实际准入状态与页面申请回执分开显示；运行授权不是个人账号已经实测登录。

暂停时先停止 auto 与 renew 两个 timer，再执行下文 runtime-withdraw（自动模式会持久 disarm）。宿主重启、范围漂移、失证后保持拒绝，不可删除账本强制重启授权；本版阻塞恢复须由 root 对账。

## 手动维护模式：安装闭合代次后才执行正向激活与续租

前提是当前准确 root policy、期望代次、已实际安装的闭合代次、独立的真实授权证明完整且宿主操作员已授权维护。闭合候选、普通 CI 通过或浏览器测试夹具中的令牌本身都不是生产授权。按对应版本 CLI 的验证结果操作（以下 `generation`、`plan_sha256`、`runtime_key` 由 root 私有当前账本产生，不能来自页面任意字符串）：

```sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 runtime-activate <generation> <plan_sha256> <runtime_key> --enable
```

必须等该真实操作独立确认当前活跃代次、账本和运行证明；否则仍关闭，不开始续租。激活成功后才手动启动 timer：

```sh
sudo systemctl start nas-panel-sso-renew@9912.timer
```

该 timer 没有 `[Install]`，故不设置开机自启、不补跑错过的周期、不唤醒机器。公共私有 marker `/run/nas-panel-active-state/current.json` 与可选独立私网 marker `/run/nas-panel-native-admission/current.json` 均不存在时 service 不执行；任一存在时由同一 root runtime-renew 检查实际授权。每轮完成 15 秒后开始下一次：正常原生核验预算至多 18 秒、定时误差约 1 秒，55 秒短租约仍留裕度；外层 service 25 秒超时只保护调度器，不延长认证票据或授予期。续租不得只凭旧 proof、静态 revision 或上一次成功日志。慢机器若持续超过预算应失效并告警/排查，不人为延长认证。任何未完成申请、主机时间异常、CID/worker/IdP/证书/策略变更或文件不一致，都应中止续租并由 root 对账。超时后不重复外部修改、没有权限时租约最多自然过期；不因 timer 失败声称已关闭运行闸门。真正的撤权先删除正向投影，再验证能否关闭准确 worker；不因保护性关闭失败自动开启。

检查状态（只读）：

```sh
systemctl list-timers nas-panel-sso-renew@9912.timer nas-panel-sso-poll@9912.timer
sudo journalctl -u nas-panel-sso-renew@9912.service --since '-5 min' --no-pager
```

日志只使用宿主命令返回的结果和安全拒绝原因，不打印业务邮箱、用户密钥、Cookie、原始 IdP 配置、证书私钥或请求正文。timer 计时、service 成功退出并不代表实际应用已激活。

## 私网 relay 与公开授权的独立停用

可选 [原版 HTTP webMusic 私网 TLS relay](../PRIVATE-NATIVE-RELAY.md) 的短时
准入由相同 oneshot 维护。只退役/撤回公共 SSO 时，不关闭独立获准的
私网数据通道；需要继续音乐采集时保留 renew timer。若明确停用私网
连接器或拟变更任何已审核角色/网络/证书，先停止 auto 与 renew，
再执行 `runtime-private-withdraw` 并验证实际拒绝状态。未完成的
实际 proof/到期行为不得被称为生产可用。

## 暂停或撤销

先停调用续租的 scheduler，再执行根撤销，核对正向投影已撤销且实际运行闸门被独立关闭。不修改其他已部署服务：

```sh
sudo systemctl stop nas-panel-sso-auto@9912.timer nas-panel-sso-renew@9912.timer
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid 9912 runtime-withdraw
```

撤销命令与任何正在进行的续租共用宿主锁。若上一操作仍未明确结束，等该短事务收敛；不强行 kill 容器、删除账本或重启正向投影。对账仍不明时保持拒绝/等待租约过期，手工检查。若只退出维护，必须重新审核已闭合代次并显式激活后才手动重启 timer。开机不恢复临时正向授权；如果没有可继续证实的临时证明状态，保留原生登录/关闭受管业务，重新执行维护验收。不要倒带旧目录快照或删除期望状态/根序列数据库来绕过这一行为。

轮询队列可独立暂停：`sudo systemctl disable --now nas-panel-sso-poll@9912.timer`。不会停止 Docker inventory、Panel 或其他家庭服务。
