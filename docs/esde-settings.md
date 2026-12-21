# ES-DE 实例设置契约

`GET /api/integrations` 返回的 ES-DE 清单项包含 `settings_schema`。现有 `settings.library_subdir` 为可选字符串：省略时沿用 `ESDE_ROOT`，显式选择根目录可写 `.`；否则使用 1–240 个字符的 POSIX 相对目录，例如 `游戏/街机`。不允许空值、首尾空白、控制字符、绝对目录、盘符或上级目录。其他现有设置键继续保留，不被解释成 ES-DE 库目录。

创建 ES-DE、明确提交 `settings` 或切换到 ES-DE 时校验。非法值在写入前返回固定的设置错误，不会被强制转换。以前已有的记录仍可读取、重命名或编辑非设置字段；如需修正，明确保存新的 `settings`，或按现有约定传 `settings: null` 清空设置。保存只检查语法，不访问游戏目录；目录是否存在、是否仍在 `ESDE_ROOT` 内（包括符号链接）继续由实际读取阶段判断。

封面优先使用旧版 `gamelist.xml` 里可读取的 `<image>`。新版 [ES-DE 的默认封面目录](https://docs.es-de.org/userguide/#manually-copying-game-media-files) 为库内的 `downloaded_media/<system>/covers/`；Panel 会按系统下相对 ROM 路径和同名文件匹配（例如 `./合集/游戏.zip` 对应 `covers/合集/游戏.png`），不读取 ROM。只挂载 `gamelists` 不会带入封面，请在同一个只读库目录保留 `downloaded_media`。自定义媒体目录或无法推导相对路径的绝对 ROM 不会被猜测。
