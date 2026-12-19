# OpenSubsonic 最近专辑与当前歌曲封面

最近专辑区只展示已关联实例的当前账号能从 [`getAlbumList2`](https://opensubsonic.github.io/docs/endpoints/getalbumlist2/) 读到的最近专辑封面，不补猜专辑 ID、全局地址或第三方图片。支持现有已保存的 API Key 或用户名/加盐签名模式；共享上游账号仍应由管理员显式选择。封面 GET 本身仍按 NAS 用户隔离，即使两人共享同一上游账号也不能互换资源地址。

- 每次收集最多投影八张最近专辑封面和一张当前歌曲封面，内存许可按服务、NAS 用户和服务配置版本隔离，有 30 秒有效期、256 个账号/实例组合的上限；不保存图片或凭据，不增加后台任务。更新实例、修改凭据、ACL 不符、会话失效或许可过期都会使旧地址失效。单进程缓存；多 worker 或重启时未命中会显示本地占位。
- 浏览器使用同源实例图片路径，不包含上游地址、凭据或原始 `coverArt`。Panel 按现有的指定实例安全传输策略，使用用户的保存凭据向固定 [`getCoverArt`](https://opensubsonic.github.io/docs/endpoints/getcoverart/) 请求图片。只处理当前许可中已知的资源 ID；不会跟随重定向。真实上游还须允许表单 POST，与现有 OpenSubsonic 收集器一致。
- 正在播放卡片：在既有 [getNowPlaying](https://opensubsonic.github.io/docs/endpoints/getnowplaying/) 结果中，只给与已保存上游用户名相符的首个当前曲目授权。该 [NowPlayingEntry](https://opensubsonic.github.io/docs/responses/nowplayingentry/) 具有受支持的歌曲 ID 和同条记录的有效 `coverArt` ID 时，优先使用该封面；不接受图片 URL，不查询歌曲或专辑详情。若曲目没有可用 ID，则仅按唯一匹配的 `albumId` 复用本次近期专辑的已授权封面，不能按标题/专辑名查找。无匹配显示音乐图标。API Key 模式仍不能确认播放者，不请求全局播放列表。
- 请求 480 像素，最多等待约 8 秒，仅接受符合 MIME 和文件头的 JPEG/PNG/WebP，响应总量不超过 2 MiB。缺少 `coverArt`、ID 格式不受支持、图片读取失败时显示原有音乐图标，不触发第三方图片兜底。未接入播放控制或 webMusic 封面；真实 OpenSubsonic NAS 服务仍待验收。webMusic 的 [MCP 当前曲目序列化](https://github.com/strange-dragon/webMusic/blob/9f843dc3500ad17988589b5c8848bc8aa5c45814/lib/mcp/tools_core.dart) 当前没有授权封面引用。
