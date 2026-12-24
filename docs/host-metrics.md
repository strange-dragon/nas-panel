# 首页指标到底来自哪里？

默认读取面板进程可见的 CPU、内存、网络命名空间、文件系统及本地软件包索引。普通容器中的根文件系统、网速或索引**不是整台 NAS 的采集证据**。界面显示“面板运行环境”。存储按原始字节汇总、判断阈值，最后换算单位；管理员可展开所有已采集卷，普通家庭成员只收到聚合使用率和吞吐量，不返回卷名、路径、字节总量或网卡名称。

## 已经运行宿主清单 timer 时：可选主机指标

这是[现有 Linux systemd 清单模板](../deploy/docker-inventory/README.md)的可选扩展；不更改 Docker 清单格式，不另起 daemon，不改采集账号/权限，也不向 Panel 挂载 Docker socket、宿主根目录或设备。

1. 安装仓库的独立 stdlib 脚本：`sudo install -m 0644 deploy/docker-inventory/host_metrics.py /usr/local/lib/nas-panel-inventory/host_metrics.py`。使用 `sudo systemctl edit nas-panel-inventory.service` 增加：
   ```ini
   [Service]
   ExecStartPost=-/usr/bin/python3 -I /usr/local/lib/nas-panel-inventory/host_metrics.py
   # 可选：只对明确选中的网卡求和，不猜测桥接/隧道是否重复
   Environment=NAS_PANEL_HOST_INTERFACES=wlan0
   # 可选：显示别名和精确的已挂载本地 SSD 卷（不是目录扫描）
   Environment='NAS_PANEL_HOST_MOUNTS={"系统盘":"/"}'
   ```
   未设置网卡或挂载时，对应字段留空。按需修改示例名称，保存并运行 `sudo systemctl daemon-reload`，等下一轮既有 timer 采集。
2. Panel 保留既有只读目录挂载，Compose 增加 `HOST_METRICS_FILE: /run/nas-panel-inventory/host-metrics.json` 后重新部署。此路径只能由部署者设置。导出文件须在可信不允许组/其他人写入的专用目录中，文件 0640、由目录所有者或 root 拥有。不需要额外权限，未设置路径则不会读取。
3. 首页“宿主机快照”及采集时间表示取得新鲜有效的宿主数据。CPU/指定网卡速率是约四分之一秒区间的观测，每分钟由原 timer 更新；内存使用量为 MemTotal 减 MemAvailable。无凭据、路径、网卡名称或原始 Docker 信息写入指标文件。版本无效、超过 16 KiB、字段非法或超过 180 秒后，不再标作宿主：回到“面板运行环境”。某组缺测显示不可用，不以面板局部数据补作宿主数据。**历史曲线和软件包更新索引目前始终来自面板运行环境**，不把它们冒充宿主更新/历史。

为避免统计本身唤醒机械盘，默认不探测任何卷；显式配置时也只接受可从内核元数据证明是物理非旋转介质的单设备 ext2/3/4、XFS 或经 sysfs 确认仅一个物理 SSD 成员的 Btrfs 挂载，并核对所有祖先挂载。机械盘、虚拟/RAID/多设备或无法可靠识别的文件系统、重复/未挂载路径都不访问容量；任一所选卷无法安全采集时不报告误导性的部分总量。网络/CPU/内存仍可用。不执行 SMART、刷新包索引或扫描文件。停止扩展可移除 ExecStartPost 和 HOST_METRICS_FILE；不影响 Docker 清单。
