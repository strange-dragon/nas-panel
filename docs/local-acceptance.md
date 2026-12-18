# NAS Panel 本地验收

改完功能后先在仓库根目录运行这一条，不用启动 NAS 服务或调用 GitHub Actions：

```bash
server/.venv/bin/python tools/check_local.py
```

使用已经装好 `server/requirements.txt` 的 Python 3.11+（CI 用 3.12），以及 PATH 上的 Node.js、npm、Bash（CI 用 Node 22）和对应锁文件安装的 `web/node_modules`。也可使用其他已有的 Python 虚拟环境。命令不安装依赖、不拉镜像，也不修改 `web/dist`。

它会编译后端、运行后端与检查脚本单测、运行前端回归和原有 `npm run build`（包含 typecheck），再检查 Authelia 引导脚本的 Bash 语法。当前改动（含未提交的源码）会复制到临时工作区进行检查，前端复用本机模块；不复制生产 `.env`、数据库、用户文件或 Authelia 的配置目录，不向子进程传入生产环境变量。测试仍可用临时数据库和本机回环模拟服务。

如果本机已安装 Docker Compose，可额外验证仓库的 Compose 模板：

```bash
server/.venv/bin/python tools/check_local.py --compose
```

此选项只运行 `docker compose version` 与 `docker compose … config --quiet`，使用单独的固定环境文件。它不启动容器，不需要登录 Registry。这里**不会**运行 Authelia、HAProxy 的原生配置校验，也不等同于反代、OIDC 或真实 NAS 验收；需要另在隔离环境检查。CI 原有 latest 配置检查和触发规则未改。

## 可选：离线浏览器冒烟测试

如果本机已有 Playwright 与相匹配的浏览器，可用同一条验收命令增加浏览器阶段：

```bash
server/.venv/bin/python tools/check_local.py --browser firefox \
  --browser-executable /path/to/existing/firefox \
  --playwright-module /path/to/node_modules/playwright/index.mjs
```

Chromium 可将 `--browser firefox` 改为 `--browser chromium` 并指定对应的可执行文件。若 Playwright 已在 `web/node_modules`，可省略 `--playwright-module`。不会安装模块、下载浏览器或使用日常浏览器会话。只验收当次构建产物，临时模拟服务只在 `127.0.0.1` 的随机端口监听；页面请求不得离开该模拟服务，不需要真实配置、登录或外部字体。

该阶段用模拟管理员/成员在 390、1440、2560 像素宽度检查设置页、审计入口权限、键盘确认和响应式溢出。它不测试真实 OIDC、代理设置或服务数据。如果指定浏览器阶段但缺失工具、构建未通过等，结果列为 `SKIPPED` 且不会算通过；能启动但实际检查失败为 `FAILED`。默认命令仍不运行浏览器，CI 不做改变。

| 状态 / 退出码 | 含义 |
|---|---|
| `PASSED` | 该步骤实际执行，返回 0 |
| `FAILED` | 该步骤执行或准备失败；只要有失败，整次返回 1 |
| `SKIPPED` | 步骤未运行，并列出原因；必需步骤（包括显式要求的 Compose 或浏览器）跳过时返回 2 |
| 整次返回 0 | 已执行的必需步骤全过；不代表跳过的可选项已通过 |

提交验收记录时附上命令输出中实际的版本、结果和跳过项，不把本地未测的部署功能标成已验收。
