const WIDGET_META = {
  localClock: { label: '日期与时钟', icon: 'clock', desc: '本设备当前日期、星期与时间，自动更新', name: '日期与时钟', dataKey: '', zones: ['side','primary','full'], spanMax: 2, rowsMax: 1 },
  statusbar: { label: '主机状态条', icon: 'server',    desc: 'CPU、内存、存储、网络横向一条',    name: '系统状态', dataKey: 'system',    zones: ['full'], spanMax: 4, rowsMax: 1, autoHeight: true },
  resource:  { label: '资源监控',   icon: 'activity',  desc: 'CPU 与网络的历史折线',              name: '资源监控', dataKey: 'monitor',   zones: ['primary', 'side'], spanMax: 4, rowsMax: 1 },
  docker:    { label: '容器列表',   icon: 'box',       desc: '端口、CPU 与内存、运行状态',        name: 'Docker 服务', dataKey: 'docker', zones: ['primary', 'side'], spanMax: 3, rowsMax: 2 },
  transfer:  { label: '下载进度',   icon: 'download',  desc: '两级客户端任务与实时速率',          name: '下载入库', dataKey: 'transfers', zones: ['primary', 'side'], spanMax: 2, rowsMax: 1 },
  storage:   { label: '存储池',     icon: 'harddrive', desc: '按卷显示容量与阈值告警',            name: '存储池',   dataKey: 'storage',   zones: ['primary', 'side'], spanMax: 3, rowsMax: 1 },
  activity:  { label: '最近活动',   icon: 'clock',     desc: '当前账号的服务采集状态变化',          name: '最近活动', dataKey: 'activity',  zones: ['primary', 'side'], spanMax: 2, rowsMax: 1 },

  weather:   { label: '天气',       icon: 'cloud',     desc: '温度、湿度与空气质量',              name: '天气',     dataKey: 'weather',   zones: ['primary', 'side'], spanMax: 3, rowsMax: 1, tint: 'indigo' },
  ziwei:     { label: '紫微斗数',   icon: 'star',      desc: '今日星象与宜忌',                    name: '紫微斗数', dataKey: 'ziwei',     zones: ['primary', 'side'], spanMax: 3, rowsMax: 1, bare: true, tint: 'amber' },
  restMetrics: { label: '通用服务指标', icon: 'activity', desc: '显示已关联 REST 服务的自定义字段', name: '通用服务指标', dataKey: 'rest', zones: ['primary', 'side', 'full'], spanMax: 4, rowsMax: 2 },
  alerts:    { label: '待处理',     icon: 'alert',     desc: '只写「要人做什么」的告警清单',      name: '待处理',   dataKey: 'alerts',    zones: ['primary', 'side'], spanMax: 2, rowsMax: 1 },

  carousel:  { label: '推荐轮播',   icon: 'film',      desc: '海报轮播，6 秒自动切换，悬停暂停',  name: '推荐',     dataKey: 'media',     zones: ['primary', 'full'], spanMax: 4, rowsMax: 1, bare: true },
  continue:  { label: '上次观看',   icon: 'play',      desc: '封面、播放进度与继续播放',          name: '上次观看', dataKey: 'media',     zones: ['primary', 'side'], spanMax: 2, rowsMax: 1, bare: true },
  posters:   { label: '最近添加',   icon: 'image',     desc: '竖版海报网格',                      name: '最近添加', dataKey: 'media',     zones: ['primary', 'side'], spanMax: 4, rowsMax: 4 },

  gameHero:   { label: '最近在玩',  icon: 'gamepad',   desc: '大图、时长与启动按钮',              name: '最近在玩', dataKey: 'games',     zones: ['primary', 'full'], spanMax: 4, rowsMax: 2, bare: true },
  gamePick:   { label: '每日推荐',  icon: 'star',      desc: '一句话推荐加封面',                  name: '每日推荐', dataKey: 'games',     zones: ['primary', 'side'], spanMax: 2, rowsMax: 1, tint: 'purple' },
  gameLibrary:{ label: '游戏库',    icon: 'grid',      desc: '封面网格，宽屏最多 6 列',           name: '游戏库',   dataKey: 'games',     zones: ['primary', 'full'], spanMax: 4, rowsMax: 4 },

  musicPlayer:{ label: '正在播放',  icon: 'music',     desc: '封面、进度、播放控制与音量',        name: '正在播放', dataKey: 'music',     zones: ['primary', 'full'], spanMax: 4, rowsMax: 2, bare: true },
  musicQueue: { label: '队列 / 歌词', icon: 'list',    desc: '播放队列与歌词双视图',              name: '播放队列', dataKey: 'music',     zones: ['primary', 'side'], spanMax: 2, rowsMax: 4 },
  musicOutput:{ label: '输出设备',  icon: 'volume',    desc: '当前音频出口与音量',                name: '输出设备', dataKey: 'music',     zones: ['primary', 'side'], spanMax: 1, rowsMax: 1 },
  musicLibrary: { label: '最近播放与曲库', icon: 'music', desc: '读取当前账号的最近播放及音乐库', name: '最近播放', dataKey: 'music', zones: ['primary', 'full'], spanMax: 4, rowsMax: 4 },
  albums:     { label: '最近专辑',  icon: 'layers',    desc: '方形封面自动排列',                  name: '最近专辑', dataKey: 'music',     zones: ['primary', 'full'], spanMax: 4, rowsMax: 4 },
};

const ICON_PICKER = ['box', 'film', 'music', 'image', 'folder', 'shield', 'activity', 'download',
  'globe', 'layers', 'database', 'terminal', 'server', 'cpu', 'harddrive', 'play', 'radio', 'clock',
  'grid', 'cloud', 'star', 'heart', 'volume', 'list', 'gamepad', 'tv'];

const ZONES = [['primary', '主列'], ['side', '侧列'], ['full', '整行']];

export { WIDGET_META, ICON_PICKER, ZONES };
