# 第二次审核：只启动新建、已植入关闭配置的两个网关容器

可选、默认不启动。适用于全新专用单 webMusic 配置，必须已经按照 SETUP-CREATE-ONLY.md 完成创建和 root 复审，并执行原有 runtime-seed；原 Panel 和 webMusic 必须一直保留。当前只支持此次创建结果恰为 Authelia 和 HAProxy，不能用于其他已有代理、共享身份库、部分缺失或多应用迁移。

安装助手不会为下一步自动注册、实施登录或授权。即使知道创建计划摘要，也不能推导为同意启动。首次运行下面的命令只生成审阅内容：

~~~sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_setup_start.py start-plan /root/nasp-review/create-plan.json /root/nasp-review/reviewed-policy.json --output /root/nasp-review/start-plan.json
~~~

审核其新 SHA256、IdP → HAProxy 的启动顺序、已有服务保持不动、代理将监听的端口（包括已批准的宿主 443 绑定）。**启动会使专用 Authelia 初始化自己的全新本地 SQLite 和通知文件，并使网关的常规 Panel/IdP 入口可用**；受管的第三方业务及 Panel 桥接入口仍关闭。要求仅一项、指向本 Panel 回调的 OIDC 客户端、禁用身份文件密码写入；不使用 LDAP/Redis/外部存储或通知。所有本地 Docker 容器对专用 IdP 数据树的普通父/子/同路径挂载均须独占，由不输出路径/环境的有界检查确认（最多 120 个容器）。宿主管理员还须确保无根权限外部写入者、间接别名绑定或 Docker 以外的程序共用该目录；工具不承诺抵御其他 root。

确认后才运行：

~~~sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_setup_start.py start-closed /root/nasp-review/start-plan.json --approve-sha256 <exact-start-plan-sha256> --confirm-start-new-pair
~~~

它只对上一次根创建回执中两个准确、从未启动、镜像和挂载已审核的 CID 各执行一次 Docker start。启动前检查根状态没有其他历史，SQLite authority 和公开/私网授权头均不存在，并从实际 policy/输入/IdP base 重新渲染、逐字校验零代际、双关闭 map 和 hold 选择器。逐步重新核对 Compose、原有 Panel 与 webMusic 进程和启动时间。IdP 先通过原生健康、配置哈希与默认拒绝策略检查，才启动 HAProxy。最终需要实际运行进程、只读挂载、根私有控制 socket、当前闭合 worker、真实 TLS 503；HTTP 兼容模式还要求独立私网表为空、原版应用的两个固定匿名检查成功且未开启授权表。无 pull/build/create/restart/stop、无正向授权、无家庭用户数据/口令复制。

成功仅为 **RUNNING_CLOSED，未 enroll、未激活、未设置开机恢复**。要注册仍须独立使用原 root enrollment 工具，首次仅允许此启动记录所绑定的原 policy。其他原有安装路径在没有 start journal 时不受影响。任何中断、超时或证明缺失保留 root-only setup-start-v1.json 的 intent 或 blocked 状态，拒绝重复启动及首次注册；不会猜测后续操作，也不擅自停下已部分启动的角色。请保留现场，根操作员独立核对和处理，不要删除记录进行盲重试。

真实隔离验收使用同一 setup job 的第二段（显式 --start-closed），先报告真实 create-only 和 runtime-seed 通过，再执行真实运行闭合验证；不等于家庭 NAS 验收或生产已启用。
