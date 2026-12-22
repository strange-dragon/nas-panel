import type { Config, PanelData } from './types';

const CONFIG: Config = {
  meta: {
    name: 'NAS Panel',
    host: 'DS923+',
    user: 'Admin',
    accent: '#22d3ee',
  },

  // 数据通道：mock=内置演示数据并每秒抖动（可离线看效果）
  //          ws=WebSocket 增量推送，失败自动降级 poll
  //          poll=定时 GET 全量快照
  live: {
    mode: 'ws',                    // 实时主通道：WebSocket /api/ws（同源）；断线自动降级 poll
    ws: '',                        // 留空时由 store 按 location 推导同源 ws 地址
    poll: '/api/panel',            // 降级兜底：WS 断开后自动切轮询
    pollInterval: 3000,
    coalesce: 180,                 // 高频推送的合并窗口(ms)，上限约 5.5Hz
    mockInterval: 1200,
    netCap: 125,                   // 网口吞吐上限 MB/s，用于把 MB/s 换算成进度条百分比（千兆≈125 / 2.5G≈312 / 万兆≈1250）
    layoutEndpoint: '/api/layout', // 布局存到后端，换设备不丢
  },

  nav: [
    { id: 'home',  name: '首页', icon: 'home' },
    { id: 'media', name: '影视', icon: 'film' },
    { id: 'games', name: '游戏', icon: 'gamepad' },
    { id: 'music', name: '音乐', icon: 'music' },
    { id: 'services', name: '服务中心', icon: 'boxes' },
    { id: 'settings', name: '系统设置', icon: 'settings' },
  ],

  // zone: full=跨全宽 / primary=主列 / side=侧列
  groups: [
    { id: 'system',   view: 'home',  name: '系统状态', zone: 'full',    kind: 'widget', widget: 'statusbar', span: 4, rows: 1 },
    { id: 'clock', view: 'home', name: '日期与时钟', zone: 'side', rows: 1, kind: 'widget', widget: 'localClock' },
    { id: 'weather',  view: 'home',  name: '天气',     zone: 'primary', span: 2, rows: 1, kind: 'widget', widget: 'weather' },
    { id: 'ziwei',    view: 'home',  name: '紫微斗数', zone: 'primary', span: 2, rows: 1, kind: 'widget', widget: 'ziwei' },
    { id: 'monitor',  view: 'home',  name: '资源监控', zone: 'primary', span: 4, rows: 1, kind: 'widget', widget: 'resource' },
    { id: 'docker',   view: 'home',  name: 'Docker 服务', zone: 'primary', span: 3, rows: 1, kind: 'widget', widget: 'docker', action: { label: '查看全部' } },
    { id: 'download', view: 'home',  name: '下载入库', zone: 'primary', span: 2, rows: 1, kind: 'widget', widget: 'transfer' },
    { id: 'alerts',   view: 'home',  name: '待处理',   zone: 'side',    rows: 1, kind: 'widget', widget: 'alerts', action: { label: '全部' } },
    { id: 'activity', view: 'home',  name: '最近活动', zone: 'side',    rows: 1, kind: 'widget', widget: 'activity' },
    { id: 'storage',  view: 'home',  name: '存储池',   zone: 'side',    rows: 1, kind: 'widget', widget: 'storage' },
    { id: 'apps',     view: 'home',  name: '常用入口', zone: 'side',    rows: 1, kind: 'services' },

    { id: 'carousel', view: 'media', name: '推荐',     zone: 'primary', span: 4, rows: 1, kind: 'widget', widget: 'carousel' },
    { id: 'posters',  view: 'media', name: '最近添加', zone: 'primary', span: 4, rows: 4, kind: 'widget', widget: 'posters' },
    { id: 'm-download', view: 'media', name: '下载入库', zone: 'primary', span: 2, rows: 2, kind: 'widget', widget: 'transfer' },
    { id: 'continue', view: 'media', name: '上次观看', zone: 'side',    rows: 1, kind: 'widget', widget: 'continue' },
    { id: 'media',    view: 'media', name: '影视服务', zone: 'side',    rows: 1, kind: 'services' },

    { id: 'game-hero', view: 'games', name: '最近在玩', zone: 'primary', span: 4, rows: 2, kind: 'widget', widget: 'gameHero' },
    { id: 'game-library', view: 'games', name: '游戏库', zone: 'primary', span: 4, rows: 4, kind: 'widget', widget: 'gameLibrary', action: { label: '全部' } },
    { id: 'game-pick', view: 'games', name: '每日推荐', zone: 'side',   rows: 1, kind: 'widget', widget: 'gamePick' },

    { id: 'mu-player', view: 'music', name: '正在播放', zone: 'primary', span: 4, rows: 2, kind: 'widget', widget: 'musicPlayer' },
    { id: 'mu-albums', view: 'music', name: '最近播放', zone: 'primary', span: 4, rows: 4, kind: 'widget', widget: 'musicLibrary' },
    { id: 'mu-queue', view: 'music', name: '播放队列', zone: 'side',    rows: 4, kind: 'widget', widget: 'musicQueue' },
    { id: 'mu-output', view: 'music', name: '输出',    zone: 'side',    rows: 1, kind: 'widget', widget: 'musicOutput' },
  ],

  // 服务入口：group 对应上面 groups 的 id；status 仅用于演示，真实数据可由 live 覆盖
  services: [
    { id: 'portainer',  group: 'apps',  name: 'Portainer',     icon: 'box',      url: 'https://nas.local:9443', status: 'up' },
    { id: 'nextcloud',  group: 'apps',  name: 'Nextcloud',     icon: 'layers',   url: 'https://nas.local:443',  status: 'up' },
    { id: 'homeassist', group: 'apps',  name: 'Home Assistant',icon: 'activity', url: 'http://nas.local:8123',  status: 'up' },
    { id: 'photoprism', group: 'apps',  name: 'Photoprism',    icon: 'image',    url: 'http://nas.local:2342',  status: 'down' },
    { id: 'adguard',    group: 'apps',  name: 'AdGuard Home',  icon: 'shield',   url: 'http://nas.local:53',    status: 'up' },
    { id: 'immich',     group: 'apps',  name: 'Immich',        icon: 'image',    url: 'http://nas.local:2283',  status: 'up' },
    { id: 'qbittorrent',group: 'apps',  name: 'qBittorrent',   icon: 'download', url: 'http://nas.local:8080',  status: 'up' },

    { id: 'jellyfin',   group: 'media', name: 'Jellyfin',      icon: 'film',     url: 'http://nas.local:8096',  status: 'up' },
    { id: 'emby',       group: 'media', name: 'Emby',          icon: 'play',     url: 'http://nas.local:8920',  status: 'down' },
    { id: 'bazarr',     group: 'media', name: 'Bazarr',        icon: 'radio',    url: 'http://nas.local:6767',  status: 'up' },
    { id: 'sonarr',     group: 'media', name: 'Sonarr',        icon: 'folder',   url: 'http://nas.local:8989',  status: 'up' },
    { id: 'radarr',     group: 'media', name: 'Radarr',        icon: 'folder',   url: 'http://nas.local:7878',  status: 'up' },
  ],
};

const MOCK = {
  system: {
    host: 'DS923+', uptime: '32d 7h', online: true,
    cpu: 34, cores: 8, temp: 52,
    ram: { used: 10.9, total: 16 },
    storage: { used: 15.7, total: 22 },
    net: { down: 20.5, up: 3.7 },
  },
  storage: {
    raid: 'RAID 5',
    pools: [
      { id: 'v1', name: 'Volume 1', used: 13.4, total: 16, warn: true },
      { id: 'v2', name: 'Volume 2', used: 1.7,  total: 5,  warn: false },
      { id: 'sc', name: 'SSD Cache', used: 560, total: 1000, unit: 'GB', warn: false },
    ],
  },
  activity: [
    { id: 'a1', title: 'Hyper Backup 完成', meta: '1.2 TB', time: '2 分钟前', tone: 'ok' },
    { id: 'a2', title: 'Docker 镜像清理', meta: '释放 4.2 GB', time: '40 分钟前', tone: 'info' },
    { id: 'a3', title: 'Nextcloud 更新至 28.0.4', meta: '', time: '2 小时前', tone: 'info' },
    { id: 'a4', title: 'Jellyfin 转码任务结束', meta: '2 个任务', time: '5 小时前', tone: 'ok' },
    { id: 'a5', title: '新设备登录 MacBook Pro', meta: '', time: '5 小时前', tone: 'warn' },
    { id: 'a6', title: '快照策略已执行', meta: '', time: '昨天 03:00', tone: 'muted' },
    { id: 'a7', title: '系统更新已安装', meta: '', time: '2 天前', tone: 'muted' },
  ],
  docker: [
    { id: 'c1', name: 'Portainer',    port: 9000, cpu: 0.4, mem: 86,   state: 'running' },
    { id: 'c2', name: 'Nextcloud',    port: 443,  cpu: 3.1, mem: 512,  state: 'running' },
    { id: 'c3', name: 'HomeAssistant',port: 8123, cpu: 1.8, mem: 340,  state: 'running' },
    { id: 'c4', name: 'Jellyfin',     port: 8096, cpu: 6.2, mem: 1126, state: 'running' },
    { id: 'c5', name: 'Photoprism',   port: 2342, cpu: null, mem: null, state: 'restarting' },
    { id: 'c6', name: 'Immich',       port: 2283, cpu: 2.4, mem: 780,  state: 'running' },
    { id: 'c7', name: 'AdGuard Home', port: 53,   cpu: 0.6, mem: 64,   state: 'running' },
  ],
  transfers: {
    clients: [
      { id: 'qbit', name: 'qBittorrent', tone: 'info', items: [
        { id: 't1', name: 'Dune.Part.Two.2024.2160p.WEB-DL', progress: 68, speed: 12.4, size: '18.2 GB' },
        { id: 't2', name: 'Severance.S02.1080p.BluRay',      progress: 31, speed: 6.0,  size: '9.4 GB' },
      ] },
      { id: 'aria2', name: 'Aria2', tone: 'ok', items: [
        { id: 't3', name: 'ubuntu-24.04.1-live-server.iso', progress: 92, speed: 8.2, size: '2.6 GB' },
      ] },
    ],
  },
  monitor: { cpu: [], net: [] },

  // ---- 内容型数据：一次给全，mock 定时器只抖动 system / transfers 的实时数字 ----
  weather: {
    city: 'Shenzhen, CN', temp: 27, cond: '多云', high: 30, low: 23,
    humidity: 72, aqi: 32, updated: '5 分钟前',
    // 窄卡只露前三天；卡片拉到整行时铺成一整周的横向条
    forecast: [
      { day: '周六', cond: '雷阵雨', hi: 31, lo: 24 },
      { day: '周日', cond: '晴',     hi: 29, lo: 22 },
      { day: '周一', cond: '阴',     hi: 28, lo: 22 },
      { day: '周二', cond: '多云',   hi: 27, lo: 21 },
      { day: '周三', cond: '小雨',   hi: 26, lo: 21 },
      { day: '周四', cond: '晴',     hi: 28, lo: 22 },
      { day: '周五', cond: '多云',   hi: 29, lo: 23 },
    ],
  },
  ziwei: {
    month: '丁未月', day: '庚子日', sign: '紫微天相',
    note: '天相守命，宜稳中求进', lucky: '酉时',
    good: ['部署服务', '整理数据'], bad: ['冲动升级', '批量删除'],
    // 宽卡才展开的解读：窄格子里只留上面那一行摘要
    detail: {
      summary: '紫微与天相同宫，主调和与守成。今天适合把手上没闭环的事收尾，不适合另起炉灶；有人牵线的场合值得去。',
      dims: [
        { k: '事业', tone: 'good', v: '适合交付与复盘，已有方案往前推一步就行。' },
        { k: '财运', tone: 'warn', v: '正财平稳，偏财别动，尤其别为「限时」两个字买单。' },
        { k: '人际', tone: 'good', v: '天相主调和，谈判、协调、牵线搭桥都占便宜。' },
        { k: '健康', tone: 'mute', v: '夜里容易亢奋，子时前躺下比多喝一杯有用。' },
      ],
    },
  },
  alerts: [
    { id: 'w1', tone: 'warn', title: 'Volume 1 已用 84%，过 90% 会停写入', act: '清理', key: '存储' },
    { id: 'w2', tone: 'warn', title: 'Photoprism 一小时重启 3 次', act: '看日志', key: '容器' },
    { id: 'w3', tone: 'info', title: '快照占 1.8 TB，超出 30 天保留策略', act: '归档', key: '备份' },
    { id: 'w4', tone: 'info', title: '证书 12 天后到期', act: '续期', key: '入口' },
  ],
  media: {
    featured: [
      { id: 'f1', title: '沙丘 2', tag: '4K HDR · 杜比全景声', rating: 8.6, meta: '2024 · 166 分钟 · 科幻',
        desc: '厄拉科斯的风沙之下，权力与预言同时收紧。', img: 'https://picsum.photos/seed/dune2/1400/800' },
      { id: 'f2', title: '三体', tag: '4K · 国产剧集', rating: 8.9, meta: 'S01 · 30 集 · 已收藏',
        desc: '红岸基地的余波，穿过四十年抵达今天。', img: 'https://picsum.photos/seed/threebody/1400/800' },
      { id: 'f3', title: '奥本海默', tag: '4K · IMAX 画幅', rating: 8.8, meta: '2023 · 180 分钟 · 传记',
        desc: '他改变了世界，世界随后改变了他。', img: 'https://picsum.photos/seed/oppen/1400/800' },
    ],
    continue: { title: '人生切割术', sub: 'S02E04 · 已看 32 分钟 / 51', progress: 62, img: 'https://picsum.photos/seed/severance/900/600' },
    recent: [
      'https://picsum.photos/seed/p1/300/450', 'https://picsum.photos/seed/p2/300/450',
      'https://picsum.photos/seed/p3/300/450', 'https://picsum.photos/seed/p4/300/450',
      'https://picsum.photos/seed/p5/300/450', 'https://picsum.photos/seed/p6/300/450',
    ],
  },
  games: {
    hero: { title: 'Neon Knights', played: '42h', platform: 'PC / Steam', img: 'https://picsum.photos/seed/neonk/1400/800' },
    pick: { title: 'Hades II', desc: '以冥界巫术对抗时间泰坦，每次死亡都在推进同一个故事。', img: 'https://picsum.photos/seed/hades2/600/400' },
    library: [
      { id: 'g1', title: 'Elden Ring', img: 'https://picsum.photos/seed/g1/300/400' },
      { id: 'g2', title: 'Hades II', img: 'https://picsum.photos/seed/g2/300/400' },
      { id: 'g3', title: 'Baldur’s Gate 3', img: 'https://picsum.photos/seed/g3/300/400' },
      { id: 'g4', title: 'Hollow Knight', img: 'https://picsum.photos/seed/g4/300/400' },
      { id: 'g5', title: 'Stray', img: 'https://picsum.photos/seed/g5/300/400' },
      { id: 'g6', title: 'Disco Elysium', img: 'https://picsum.photos/seed/g6/300/400' },
      { id: 'g7', title: 'Outer Wilds', img: 'https://picsum.photos/seed/g7/300/400' },
      { id: 'g8', title: 'Celeste', img: 'https://picsum.photos/seed/g8/300/400' },
    ],
  },
  music: {
    now: {
      title: '夜航西飞', artist: '房东的猫', album: '云端',
      cover: 'https://picsum.photos/seed/album1/500/500',
      qual: 'FLAC 24bit / 96kHz', source: 'NAS · Music/华语',
      elapsed: '2:14', duration: '4:38', progress: 48, liked: true, playing: true,
    },
    queue: [
      { id: 'q1', title: '夜航西飞', artist: '房东的猫', dur: '4:38' },
      { id: 'q2', title: '雨夜曼彻斯特', artist: 'The Shanghai Restoration', dur: '3:52' },
      { id: 'q3', title: 'Kite', artist: 'Uyama Hiroto', dur: '5:06' },
      { id: 'q4', title: '晚安 Miss', artist: '陈粒', dur: '4:12' },
      { id: 'q5', title: 'A Walk', artist: 'Tycho', dur: '5:44' },
      { id: 'q6', title: '长夜', artist: '落日飞车', dur: '6:02' },
    ],
    lyrics: [
      '穿过云层的航线 没有尽头',
      '我把窗外的黑 当作海',
      '如果城市失眠 就让灯替它说话',
      '而我正好 在往北飞',
      '——',
      '夜航西飞 不问归期',
      '风把所有告别 都吹成顺风',
    ],
    output: { device: '客厅 · Sonos Era 300', path: 'AirPlay 2 · 16bit / 44.1kHz', volume: 62 },
    albums: [
      { id: 'al1', title: '云端', artist: '房东的猫', img: 'https://picsum.photos/seed/album1/300/300' },
      { id: 'al2', title: 'Gruppen', artist: 'Stockhausen', img: 'https://picsum.photos/seed/album2/300/300' },
      { id: 'al3', title: 'Aurora', artist: 'Tycho', img: 'https://picsum.photos/seed/album3/300/300' },
      { id: 'al4', title: '落日落', artist: '落日飞车', img: 'https://picsum.photos/seed/album4/300/300' },
      { id: 'al5', title: 'Solitude', artist: 'Bill Evans', img: 'https://picsum.photos/seed/album5/300/300' },
      { id: 'al6', title: '潮汐', artist: '裘德', img: 'https://picsum.photos/seed/album6/300/300' },
    ],
  },
};

// 造一条有起伏的历史曲线，避免首屏是空白折线
// 规格容量：4 行 × 6 列的海报墙需要 24 张；数据给够，展示条数由 CSS 按 data-rows 裁。
// 补齐放在数据层，卡片组件不需要知道自己被拉到多大 —— 改规格只改 CSS 的 nth-child。
(function fillSpecCapacity() {
  const pad = (arr, n, make) => { for (let i = arr.length; i < n; i++) arr.push(make(i)); };
  const gt = ['Elden Ring','Hades II','Baldur’s Gate 3','Hollow Knight','Stray','Disco Elysium','Outer Wilds','Celeste'];
  const at = ['云端','Gruppen','Aurora','落日落','Solitude','潮汐','Blue Train','Kind of Blue','Abbey Road','Discovery'];
  const qt = [['夜航西飞','房东的猫'],['雨夜曼彻斯特','The Shanghai Restoration'],['Kite','Uyama Hiroto'],
    ['晚安 Miss','陈粒'],['A Walk','Tycho'],['长夜','落日飞车']];
  pad(MOCK.media.recent, 24, (i) => `https://picsum.photos/seed/p${i + 1}/300/450`);
  pad(MOCK.games.library, 24, (i) => ({ id: 'g' + (i + 1), title: gt[i % gt.length],
    img: `https://picsum.photos/seed/g${i + 1}/300/400` }));
  pad(MOCK.music.albums, 24, (i) => ({ id: 'al' + (i + 1), title: at[i % at.length], artist: 'NAS · Music',
    img: `https://picsum.photos/seed/album${i + 1}/300/300` }));
  pad(MOCK.music.queue, 20, (i) => ({ id: 'q' + (i + 1),
    title: qt[i % qt.length][0], artist: qt[i % qt.length][1],
    dur: `${4 + (i % 3)}:${String((i * 7) % 60).padStart(2, '0')}` }));
})();

(function seedHistory() {
  for (let i = 0; i < 60; i++) {
    MOCK.monitor.cpu.push(Math.round(30 + Math.sin(i / 4.2) * 9 + Math.sin(i / 1.7) * 3 + Math.random() * 4));
    MOCK.monitor.net.push(Number((16 + Math.sin(i / 3.4) * 6 + Math.random() * 4).toFixed(1)));
  }
})();

export { CONFIG, MOCK };
