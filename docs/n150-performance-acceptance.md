# N150（CachyOS/KDE）性能与 HDD 休眠验收

离线回归先跑。**实机只在明确获准后运行**：先约定已运行的 Panel 实例、测试来源/窗口、哪些页面与现有服务可访问，以及可接受差值。不改配置、不重启容器、不改休眠参数、不更新包索引、不安装监测工具。进程、盘和数据所在文件系统须用已有部署信息确认，不运行探盘命令；不确定就只做离线回归。

## 先离线验收

在仓库根目录，使用已有、按项目依赖配置的 Python 环境：

```bash
(cd server && python -m unittest discover -s tests -p 'test_health.py' &&
 python -m unittest discover -s tests -p 'test_sampling.py' &&
 python -m unittest discover -s tests -p 'test_storage_metrics.py')
```

这些测试用临时数据库和模拟采样，验证健康探针不会启动仪表盘采样、1/2/5 个客户端共享主机样本、普通成员不会触发管理员采样，以及精确挂载选择不会去测别的盘。不会运行 NAS 或真实服务；不报告真实 CPU、盘转速或功耗。

## 实机对照（只读，确认后）

1. **先做低扰动对照。** 保持同一现有单 worker 实例及系统设置，确保观察终端、Panel 数据/日志和测试浏览器文件不在目标 HDD，无法确认就不做休眠结论。目标盘按自然策略进入休眠，不强制停盘。依次记录「无页面、无新增请求」→「仅一次 `GET /api/health`，预期 200」→「再次无页面」。不用 `/api/ready` 代替：它会读 SQLite；也不先打开面板。只对已批准的本地实例直达地址探测，不读取 curl 启动配置、不带 Cookie、不跟随重定向。已有 curl 时，填入已批准的地址后只执行一次：

   ```bash
   PANEL_ORIGIN='https://panel.example.test'
   curl --disable --proto '=https,http' --noproxy '*' --silent --show-error --max-time 2 -o /dev/null \
     --write-out '%{http_code}\n' "${PANEL_ORIGIN%/}/api/health"
   ```

   只有 200 通过；缺 curl、转往认证或失败，不安装、不自动重试。
2. **再比较页面负载。** 静置窗口之后才打开获准的同一账户首页，分别观察 1、2、5 个标签/窗口，每个有效窗口至少 2 分钟，并记录实际建立的 WS/SSE 或回退 HTTP 次数、是否前台（后台标签可能降频）。每次之间关闭页面，等待恢复到同一初始状态；至少再取一个关页对照。短窗口不能覆盖所有低频采样。空闲、已有播放和已有游戏各自比较同一场景的开/关页，不为测试启动媒体、游戏或服务。如果现有配置可能读取未获准的 HDD 挂载或访问未获准的业务/天气上游，**跳过页面阶段**。尤其不要为了「排除干扰」临时重配生产或在窗口内执行 `df`、访问媒体路径、SMART/盘状态探测或任意扫描。
3. **只读内核计数与记结果。** 下面用已有 Bash/awk/Coreutils，在每个窗口的开头和结尾运行一次。参数只填已知且获准观察的 **Panel 主机 worker PID** 和 **目标整盘的内核名字**（不带 `/dev/`）；不要自动列盘、选盘或轮询。输出只留在终端，或存到已确认非 HDD 的位置。

```bash
n150_mark() {
  local pid=${1:-} disk=${2:-}
  [[ $pid =~ ^[1-9][0-9]*$ && $disk =~ ^[[:alnum:]_-]+$ ]] || return 2
  date +%s
  awk -v d="$disk" '$3 == d {
    printf "read_ops=%s read_sectors=%s write_ops=%s write_sectors=%s in_flight=%s discard_ops=%s flush_ops=%s\n",
           $4, $6, $8, $10, $12, (NF >= 15 ? $15 : "NA"), (NF >= 19 ? $19 : "NA")
    found = 1
  } END { if (!found) exit 1 }' /proc/diskstats || return
  awk '/^(VmRSS|Threads):/ {print}' "/proc/$pid/status" || return
  awk '{
    if (!sub(/^[0-9]+ \(.*\) /, "") || NF < 20) exit 1
    printf "cpu_ticks=%.0f start_ticks=%s\n", $12 + $13, $20
  }' "/proc/$pid/stat"
}
getconf CLK_TCK
# 每个窗口开始、结束各调用一次： n150_mark 已确认的PID 已确认的盘名
```

- `cpu_ticks` 的差 / `CLK_TCK` / 窗口秒数 × 100 = 单核百分比，不是整机 CPU。RSS/线程是 worker 两端瞬时值，若需精确峰值另约测试；`start_ticks` 改变或累计计数回退，本组无效。`in_flight` 是进行中的 I/O 数，只对照两端瞬时值，不计算累计差。浏览器只记录次数和时段，不导出带凭据的请求记录。面板主机 CPU/内存与单进程指标范围不同；若做面板指标比对，先确保同一主机/命名空间和时间窗口。
- [Linux 块层统计](https://docs.kernel.org/admin-guide/iostats.html)由内核维护，读 `/proc/diskstats` 不对盘发命令。差值反映块层 I/O，不知道是哪一进程发起，不等于盘启动次数。零差不证明盘一直休眠；有差值也不能证明是 Panel 唤醒。只有重复对照排除播放、游戏、日志等干扰，且有独立、已验证不唤醒目标盘的状态证据，才记录盘休眠/唤醒；没有就写「未验证」。
- 软件计数不能直接测量插座功耗。只有已获准、已有的插座电表才能记录每一窗口的整机平均 W 或 Wh；没有电表就写「未测功耗」。建议记一行 `场景/标签/实际连接｜CPU%/RSS/线程｜请求数｜块层 I/O 差｜休眠证据｜插座 W/Wh`，对照波动再与用户定阈值，不套固定数字。
