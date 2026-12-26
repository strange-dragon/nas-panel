# 首页指标到底来自哪里？

默认读取面板进程可见的 CPU、内存、网络命名空间、文件系统及本地软件包索引。普通容器的根文件系统、网速或索引**不是整台 NAS 的采集证据**。界面显示“面板运行环境”。存储按原始字节汇总，普通家庭成员只收到聚合使用率和吞吐量，不返回卷名、路径、字节总量或网卡名称。

## 已运行宿主清单 timer 时：可选宿主机指标

复用[现有 Linux systemd 清单模板](../deploy/docker-inventory/README.md)：不改变 Docker 清单格式，不另起进程或增加采集权限，不向 Panel 挂载 Docker socket、宿主根目录或设备。

1. 先升级 Panel，再按既有 Docker 清单安装步骤同步脚本和 unit（新版默认已经包含关闭状态的宿主指标钩子）；若从旧部署升级，移除旧 drop-in 中自行添加的 host_metrics.py ExecStartPost，保留其他配置。使用 `sudo systemctl edit nas-panel-inventory.service` 增加：
   ```ini
   [Service]
   Environment=NAS_PANEL_HOST_METRICS=1
   # 可选，仅明确选中的网卡
   Environment=NAS_PANEL_HOST_INTERFACES=wlan0
   # 可选，N150 SSD + 两块 HDD 示例；必须填实际挂载点而不是猜测的设备名
   Environment='NAS_PANEL_HOST_MOUNTS={"系统盘":"/","影音盘":"/mnt/media","备份盘":"/mnt/backup"}'
   ```
   未配置网卡/挂载时对应指标缺测。按需修改示例，保存，运行 `sudo systemctl daemon-reload`，等下一轮既有 timer。
2. Panel 保留既有只读目录挂载，Compose 增加 `HOST_METRICS_FILE: /run/nas-panel-inventory/host-metrics.json` 后重新部署。文件 0640、可信目录仅目录所有者或 root 可写；未设置路径则不会读取。
3. 首页“宿主机快照”显示采集时间；CPU/指定网卡速率是约四分之一秒的观测，每分钟由既有 timer 更新。内存为 MemTotal 减 MemAvailable。文件最大 16 KiB，格式 v2（消费端仍能读 v1）。超龄 180 秒、损坏或不可信时退回明确标注的面板环境 CPU/内存/网络；此时**不**再尝试面板本地存储采样以免意外唤醒已挂载卷。历史曲线根据部署配置分别记录宿主快照或面板运行环境，数据表隔离，使用真实采集时间，不因同一快照被反复读取而补造分钟记录；平时后台查询和持久化频率不变。
4. 软件包更新索引仍来自面板运行环境，不能据此判断宿主更新。

## 机械硬盘休眠优先、逐卷展示

本机块设备的 `/sys/.../power/runtime_status` 不是 ATA 盘片电源状态，[Linux 文档说明](https://docs.kernel.org/power/runtime_pm.html)初始状态可能与实际硬件状态不同。[块设备 I/O 计数](https://docs.kernel.org/block/stat.html)也不是盘片是否转动的证明。不调用 hdparm/SMART，不打开 /dev 中块设备，不要求改变现有 PrivateDevices 或权限。

- 仅对可证明是物理非旋转介质的单设备 ext2/3/4、XFS 或 Btrfs，以及安全祖先挂载执行容量查询。对于 Linux 内核 ntfs3，仅在已验证的物理卷、已挂载文件系统根及安全非旋转祖先时，自动读取其内核内存容量计数：上游 [ntfs_statfs](https://github.com/torvalds/linux/blob/master/fs/ntfs3/super.c) 和 [wnd_zeroes](https://github.com/torvalds/linux/blob/master/fs/ntfs3/ntfs_fs.h) 不扫描磁盘位图。通过 O_PATH 文件描述符逐层核对挂载 ID，再调用 fstatvfs，不打开块设备，也不读取盘内目录。仅依据已核验上游实现，不代表在所有定制内核和实际硬盘上完成无唤醒实测。其他旋转介质不自动读取容量，包括当前有 I/O 的盘；虚拟/RAID/多设备、重复、未挂载或身份无法证明的卷单独标记。其他 SSD、CPU、内存和网络不受影响。
- 已有上次容量时，显示缓存及真实采集时间，最多 7 天。缓存键含 boot ID、[diskseq](https://docs.kernel.org/admin-guide/abi-stable.html)、分区设备/几何、文件系统当前内核对象、udev 已有文件系统 UUID、挂载根与路径；缺任何证明、替换盘、卸载或身份变化均不重用。私有文件在 /run，最大 16 条/16 KiB，0600 原子更新，重启丢弃。没有缓存便显示未采集；不由缓存触发新容量告警。
- 所选卷有缺测时，仅显示已知卷用量与“总量不完整”，不将其冒充全部；只有缓存的总量标为“含上次容量”。未知电源状态不可伪造为待机/活动。

### 可选：明确接受可能唤醒磁盘时，一次性采集容量

既有 timer **永远不会**采用以下主动读盘模式。仅由本机部署管理员确认可以访问目标盘（路径祖先也可能被访问）的时刻运行一次。使用既有采集账号、实际完整卷配置，不新增服务、权限或工具；例：

```sh
sudo -u nas-panel-inventory env NAS_PANEL_HOST_MOUNTS='{"系统盘":"/","影音盘":"/mnt/media","备份盘":"/mnt/backup"}' NAS_PANEL_HOST_INTERFACES=wlan0 /usr/bin/python3 -I /usr/local/lib/nas-panel-inventory/host_metrics.py --sample-volume 影音盘 --allow-spinup
```

可指定多个 `--sample-volume`。这不是无唤醒采样方案；日常不执行，明确同意才使用。无容量采集权限、文件系统身份不可证明时不承诺缓存可用。后续 timer 按原始时间续用缓存，绝不会顺延采集时间。没有现成监控工具也可以使用这条人工路径。

### 可选：已有可信宿主监控的只读观测

若宿主已经具备可信的真实电源状态或容量观测，可通过 `NAS_PANEL_HOST_VOLUME_FEED` 指向 /run 中受保护专用目录的普通 JSON 文件（禁止组/其他人写、最终符号链接、超限）。不是必须部署的组件。采集账号只读取，绝不打开块设备或因第三方报告 active 而发起自动 HDD 容量查询。使用相同 `NAS_PANEL_HOST_MOUNTS` 配置，通过脚本 `--volume-identities` 获取当前不含路径的身份摘要（只访问内核元数据）。文件示意：键及 identity 替换为实际摘要，时间填源端真实 UTC Unix 秒，容量 counts 为实际使用字节与总字节。电源和容量时间独立：

```json
{"opaque-identity":{"identity":"opaque-identity","at":1790000000,"counts":[64000000000,128000000000],"power_at":1790000100,"power":"standby"}}
```

未知/未观测的字段省略；只接受可信源明确报告的 active 或 standby，超过 180 秒变未知。容量采样较旧则标为缓存，身份不符或超龄丢弃；外部报告仅由其原有监控保证真实性。本方案不要求安装第三方监控，不会猜测盘片状态。停止扩展将 NAS_PANEL_HOST_METRICS 改为 0 并移除 HOST_METRICS_FILE，不影响 Docker 清单。
