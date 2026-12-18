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

此选项只运行 `docker compose version` 与 `docker compose … config --quiet`，使用单独的固定环境文件。它不启动容器，不需要登录 Registry。这里**不会**运行 Authelia、HAProxy 的原生配置校验，也不等同于浏览器、反代、OIDC 或真实 NAS 验收；需要另在隔离环境检查。CI 原有 latest 配置检查和触发规则未改。

| 状态 / 退出码 | 含义 |
|---|---|
| `PASSED` | 该步骤实际执行，返回 0 |
| `FAILED` | 该步骤执行或准备失败；只要有失败，整次返回 1 |
| `SKIPPED` | 步骤未运行，并列出原因；必需步骤（包括显式要求的 Compose）跳过时返回 2 |
| 整次返回 0 | 已执行的必需步骤全过；不代表跳过的可选项已通过 |

提交验收记录时附上命令输出中实际的版本、结果和跳过项，不把本地未测的部署功能标成已验收。
