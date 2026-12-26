import {SourceNotice,useMusicSource} from './music-source';
import {MusicControlPanel} from './music-control';
import {NativeDeviceStatus} from './native-device';
import {TrackProgress, LiveLyrics, MusicLibraryBrowser} from './live-music';
import React, { useContext, useState, useEffect, useRef, useMemo, memo } from 'react';
import { LiveOwnerContext, useLive, useMode } from './store';
import { sourceMessage } from './source-status';
import type { PanelSourceMeta } from './source-status';
import { summaryHint, summaryPercent, summaryRate } from './public-summary';
import { HistoryChart, RESOURCE_RANGES, isMetricHistory, type MetricHistory, type ResourceRange } from './metric-history';
import { formatWeatherMetric, readWeatherCard } from './weather-data';
import { TransferBrowsers } from './transfer-browser';
import { activeTransferCount, hasTransferRows, summarizeTransfers, transferStatusLabel } from './transfer-data';
import { isBirthGender, isBirthSchool, loadBirthProfile, loadZiweiProviders, saveBirthProfile, type ZiweiProvider, type ProviderSelection } from './profile-api';
import type { BirthFields } from './profile-api';
import { widgetServicePin, businessEmpty, serviceStatusLabel, WIDGET_SOURCE_UNAVAILABLE, useBusinessData, useBoundWidgetData } from './business-data';
import { CONFIG } from './config';
import { GameCatalogueButton } from './game-catalogue';
import { AlbumCover } from './album-cover';
import { recommendationMessage, useRecommendations } from './jellyfin-recommendations';
import { JellyfinResume } from './jellyfin-resume';
import { JellyfinItemLink, jellyfinItemHref } from './jellyfin-link';
import { WIDGET_META } from './meta';
import { LocalClock } from './local-clock';
import { selectGroupServices, validGroupMembers } from './service-groups';
import { ServiceGroupPicker } from './service-group-picker';
import { RestMetrics, RestMetricSummary } from './rest-metrics';
import { capacityText,storagePercentOf,volumeStatus,volumeEvidenceTime } from './storage-data';
import { StorageListButton,DockerListButton, AlertDetailsCard } from './home-detail-dialogs';
import { usePanel } from './sort';
import { dockcgEntry } from './service-view';
import { fetchJson } from './service-api';
import { watchVisible } from './visible-transfer-poll';
import {
  Icon, Panel, Tile, GroupHead, Bar, Stat, Chip, Spark, Empty, fmtSpeed,
  DOCKER_ROWS, ACT_ROWS, STORAGE_POOLS,
} from './primitives';
import type { Group } from './types';

const StatusBar = () => {
  const sys = useLive('system') || {};
  const metricsState = useLive('sourceStatus')?.system;
  const ram = sys.ram || {}, st = sys.storage || {}, net = sys.net || {};
  const storageSummary = sys.storage_summary;
  const networkSummary = sys.network_summary;
  const storagePercent = summaryPercent(storageSummary);
  const downRate = summaryRate(networkSummary, 'down_mb_s');
  const upRate = summaryRate(networkSummary, 'up_mb_s');
  const transfers = summarizeTransfers(useLive('transfers'), useLive('services'), CONFIG.live.mode === 'mock');
  const taskValue = transfers.state === 'partial' ? (transfers.active ? `≥${transfers.active}` : '--')
    : transfers.active ?? '--';
  const taskHint = transfers.state === 'pending' ? '等待下载数据'
    : transfers.state === 'partial' ? '部分下载数据暂缺'
    : transfers.state === 'not_configured' ? '无已授权下载实例'
    : transfers.active === null ? '下载数据暂不可用' : '活动任务';
  const publicSummary = Boolean(sys.public_summary);
  if (sys.restricted && !publicSummary) return <div className="p-5"><Empty title="系统详细指标仅管理员可见" desc="你仍可以查看已授权的服务。" hint={null} /></div>;

  const ramPercent = typeof ram.percent === 'number'
    ? ram.percent
    : ram.total ? Math.round((ram.used / ram.total) * 100) : null;
  const cells = publicSummary ? [
    { icon: 'cpu', label: 'CPU', value: sys.cpu ?? '--', unit: '%', sub: '当前使用率', pct: sys.cpu || 0 },
    { icon: 'cpu', label: 'RAM', value: ramPercent ?? '--', unit: '%', sub: '当前使用率', pct: ramPercent || 0 },
    { icon: 'server', label: '状态', value: sys.online === false ? '离线' : '在线', unit: '', sub: `运行 ${sys.uptime || '--'}`, pct: sys.online === false ? 0 : 100 },
    { icon: 'harddrive', label: ['partial','cached'].includes(storageSummary?.state) ? '已知容量' : '存储', value: storagePercent ?? '--', unit: storagePercent === null ? '' : '%', sub: summaryHint(storageSummary, '已用容量'), pct: storagePercent ?? 0, tone: 'warn' },
    { icon: 'globe', label: '网络', value: downRate ?? '--', unit: downRate === null ? '' : 'MB/s', sub: downRate === null ? summaryHint(networkSummary, '网络吞吐') : `↑ ${upRate ?? '--'} MB/s`, pct: 0 },
  ] : [
    { icon: 'cpu',       label: 'CPU',  value: sys.cpu ?? '--', unit: '%', sub: `${sys.cores || '--'} 核 ${sys.temp ?? '--'}°C`, pct: sys.cpu || 0 },
    { icon: 'cpu',       label: 'RAM',  value: ramPercent ?? '--', unit: '%', sub: `${ram.used ?? '--'} / ${ram.total ?? '--'} GB`, pct: ramPercent || 0 },
    { icon: 'harddrive', label: st.aggregate_state === 'partial' ? '已知卷' : st.aggregate_state === 'cached' ? '存储（含缓存）' : '存储', value: storagePercentOf(st) ?? '--', unit: '%', sub: capacityText(st), pct: storagePercentOf(st) ?? 0, tone: 'warn' },
    { icon: 'globe',     label: '网络', value: net.down ?? '--', unit: 'MB/s', sub: `↑ ${net.up ?? '--'} MB/s`,
      pct: Math.min(100, ((net.down || 0) / (sys.netCap || CONFIG.live.netCap || 125)) * 100) },
    { icon: 'activity',  label: '任务', value: taskValue, unit: '', sub: taskHint,
      pct: transfers.active === null || transfers.state === 'partial' ? 0 : Math.min(100, transfers.active * 20) },
  ];

  // Public member summaries are intentionally safe, so do not label the whole system restricted.
  const notice = publicSummary ? null : sourceMessage(metricsState, '');
  const badge = notice || (sys.online === true ? 'Online' : sys.online === false ? 'Offline' : '暂无采样');
  const tone = notice ? (metricsState?.state === 'stale' ? 'warn' : 'neutral')
    : sys.online === true ? 'ok' : sys.online === false ? 'danger' : 'neutral';

  // 外层已有卡片壳（Group 渲染的 Panel），这里只给内边距，不要再套一层
  return (
    <div className="p-4">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-center">
        <div className="flex items-center gap-3 lg:w-56 lg:shrink-0">
          <div className="grid h-10 w-10 shrink-0 place-items-center rounded-2xl bg-slate-800/70 text-accent">
            <Icon name="server" className="h-5 w-5" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="truncate text-sm font-semibold text-slate-100">{sys.measurement_scope === 'host_snapshot' ? '宿主机快照' : sys.measurement_scope === 'panel_runtime' ? '面板运行环境' : 'NAS Status'}</span>
              <Chip tone={tone}>{badge}</Chip>
            </div>
            <div className="mt-0.5 truncate font-mono text-[11px] text-slate-500">
              {sys.measurement_scope === 'host_snapshot' ? '采集于 ' + new Date(sys.sampled_at * 1000).toLocaleTimeString() : sys.host_snapshot_unavailable ? '宿主快照不可用，显示面板环境' : (sys.host || '—') + ' · uptime ' + (sys.uptime || '--')}
            </div>
          </div>
        </div>

        <div className="grid flex-1 grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-5">
          {cells.map((c) => (
            <div key={c.label} className="min-w-0">
              <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                <Icon name={c.icon} className="h-3.5 w-3.5" strokeWidth={2} />
                <span>{c.label}</span>
              </div>
              <div className="mt-1 truncate font-mono text-[17px] leading-none text-slate-100">
                {c.value}<span className="ml-0.5 text-[11px] text-slate-500">{c.unit}</span>
              </div>
              <div className="mt-1.5 truncate font-mono text-[10px] text-slate-500">{c.sub}</div>
              <Bar value={c.pct} tone={c.tone || 'accent'} className="mt-1.5 h-[3px]" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

const ResourceRangeButtons = ({ range, setRange }: { range: ResourceRange; setRange: (value: ResourceRange) => void }) => (
  <div className="flex items-center gap-1" role="group" aria-label="资源历史范围">
    {RESOURCE_RANGES.map((r) => <button key={r} type="button" aria-pressed={range === r} onClick={() => setRange(r)}
      className={'focus-ring rounded-md px-2 py-1 text-[11px] transition-colors ' + (range === r ? 'bg-accent/10 font-medium text-accent' : 'text-slate-500 hover:text-slate-300')}>{r}</button>)}
  </div>
);
const ResourcePanel = ({ group }) => {
  const owner = useContext(LiveOwnerContext);
  const [range, setRange] = useState<ResourceRange>('1H');
  const [history, setHistory] = useState<{ owner: string; value: MetricHistory } | null>(null);
  const [historyState, setHistoryState] = useState<'loading' | 'ready' | 'empty' | 'error' | 'forbidden'>('loading');
  const mock = CONFIG.live.mode === 'mock';
  const m = useLive(group?.dataKey || 'monitor') || { cpu: [], net: [] };
  const sys = useLive('system') || {};
  useEffect(() => {
    if (mock) { setHistoryState('ready'); return; }
    if (sys.restricted) { setHistory(null); setHistoryState('forbidden'); return; }
    if (!owner) { setHistory(null); setHistoryState('loading'); return; }
    setHistory(null); setHistoryState('loading');
    return watchVisible(document, async signal => {
      const value = await fetchJson('/api/metrics?range=' + range, { signal, headers: {'X-NAS-User-ID':owner} });
      if (!isMetricHistory(value, range)) throw new Error('invalid_metric_history');
      return value;
    }, value => {
      setHistory({owner,value}); setHistoryState(value.state === 'fresh' ? 'ready' : 'empty');
    }, error => {
      setHistory(null);
      const message = error instanceof Error ? error.message : '';
      if (message === 'forbidden' || message === 'HTTP 403') { setHistoryState('forbidden'); return false; }
      setHistoryState('error');
    }, () => {}, 60_000); // Keep the last same-range sample during a hidden-page pause.
  }, [mock, range, sys.restricted, owner]);
  if (sys.restricted) return <div className="p-5"><Empty title="仅管理员可查看资源指标" desc={null} hint={null} /></div>;
  const ram = sys.ram || {}, st = sys.storage || {};
  const current = owner && history?.owner === owner && history.value.window === range ? history.value : null;
  const cpu = mock ? (m.cpu || []) : (current?.bins.cpu || []); const net = mock ? (m.net || []) : (current?.bins.net || []);
  const avg = (a: number[]) => a.length ? Math.round(a.reduce((x, y) => x + y, 0) / a.length) : 0;
  const peak = (a: number[]) => a.length ? Math.round(Math.max(...a)) : 0;
  const ramPct = typeof ram.percent === 'number' ? ram.percent : ram.total ? Math.round((ram.used / ram.total) * 100) : 0; const stPct = storagePercentOf(st) ?? 0;
  const historyMessage = historyState === 'loading' ? '正在读取资源历史…' : historyState === 'forbidden' ? '资源历史仅管理员可查看。' : historyState === 'error' ? '资源历史暂时不可用，请稍后重试。' : current?.enabled === false ? '后台资源历史已关闭，只展示已保留的采样。' : historyState === 'empty' ? '该范围还没有采样。启用后约一分钟可见首个有效样本。' : null;
  return <div className="flex min-h-0 flex-1 flex-col px-5 pb-5">
    <div className="mb-1 flex shrink-0 items-center justify-between gap-3"><ResourceRangeButtons range={range} setRange={setRange} />{!mock && <span aria-live="polite" className="text-[10px] text-slate-600">{current?.sampleCount ? current.sampleCount + ' 个分钟样本 · 空白为缺测' : ''}</span>}</div>
    {!mock && <div className="text-[10px] text-slate-500">历史曲线：{current?.scope === 'host_snapshot' ? '宿主机快照' : current ? '面板运行环境' : '等待来源'} · 当前内存与存储：{sys.measurement_scope === 'host_snapshot' ? '宿主机快照' : '面板可见资源'}</div>}
    {current?.capturedAt != null && <div className="text-right text-[10px] text-slate-500">最近采样 {new Date(current.capturedAt * 1000).toLocaleString()}</div>}
    {current?.storageState === 'memory_only' && <div role="status" className="text-xs text-amber-400">历史存储暂不可用；新样本仅保留在内存中。</div>}
    {historyMessage && <div role={historyState === 'error' ? 'alert' : 'status'} className="mb-3 rounded-lg border border-slate-800 bg-slate-950/30 px-3 py-2 text-[11px] text-slate-500">{historyMessage}</div>}
    <div className="nas-split nas-split-3 grid min-h-0 flex-1 grid-cols-1 gap-5 sm:grid-cols-2 sm:gap-0 sm:divide-x sm:divide-slate-800/70">
      {[{ key: 'cpu', label: 'CPU 使用率', color: 'var(--accent)', data: cpu, suffix: '%' }, { key: 'net', label: '网络下载速率', color: '#34d399', data: net, suffix: ' MB/s' }].map((s, i) => <div key={s.key} className={'flex min-h-0 flex-col ' + (i === 0 ? 'sm:pr-5' : 'sm:pl-5')}><div className="flex shrink-0 items-baseline justify-between gap-3"><span className="text-[13px] text-slate-300">{s.label}</span><span className="font-mono text-[10px] text-slate-500">{mock ? (s.data.length ? '均 ' + avg(s.data) + s.suffix + ' · 峰 ' + peak(s.data) + s.suffix : '暂无采样') : current?.stats[s.key]?.avg != null ? '均 ' + current.stats[s.key].avg + s.suffix + ' · 峰 ' + current.stats[s.key].peak + s.suffix : '暂无采样'}</span></div><div className="-mx-1 mt-2 min-h-0 flex-1">{mock ? <Spark values={s.data} color={s.color} label={s.key} height="100%" /> : <HistoryChart values={s.data} color={s.color} />}</div>{!mock && <div className="flex justify-between text-[10px] text-slate-500"><span>{{'1H':'1 小时前','24H':'24 小时前','7D':'7 天前'}[range]}</span><span>现在</span></div>}</div>)}
      <div className="nas-only-xl flex min-h-0 flex-col justify-center sm:pl-5"><div className="flex items-baseline justify-between gap-3"><span className="text-[13px] text-slate-300">内存 / 存储</span><span className="font-mono text-[10px] text-slate-500">{sys.cores || '--'} 核 · {sys.temp ?? '--'}°C</span></div><div className="mt-3 space-y-3">{[{ k: 'RAM', p: ramPct, txt: `${ram.used ?? '--'} / ${ram.total ?? '--'} GB`, tone: 'accent' }, { k: '存储', p: stPct, txt: capacityText(st), tone: 'warn' }].map((x) => <div key={x.k}><div className="flex items-baseline justify-between font-mono text-[10px] text-slate-500"><span>{x.k}</span><span>{x.txt}</span></div><Bar value={x.p} tone={x.tone} className="mt-1.5 h-1" /></div>)}</div></div>
    </div>
  </div>;
};

const WeatherPanel = ({ group }: { group?: Group }) => {
  const dataKey = typeof group?.dataKey === 'string' && group.dataKey ? group.dataKey : 'weather';
  const raw = useLive(dataKey);
  const weatherState = useLive('sourceStatus')?.weather;
  return <WeatherCard raw={raw} source={dataKey === 'weather' ? weatherState : undefined} />;
};

export function WeatherCard({ raw, source }: { raw: unknown; source?: PanelSourceMeta | null }) {
  const w = readWeatherCard(raw);
  if (!w) return <div className="p-5"><Empty title={sourceMessage(source, '天气') || '没有天气数据'} desc={null} hint={null} /></div>;
  // 预报是可选的：后端不给就只剩「当前」两栏，卡片不会留一块空框
  const fc = w.forecast;
  // sm 档的容量只够一个「当前温度 + 湿度/AQI」；最高最低在预报里每天都写着，留到 md 再出
  const metrics = [
    ['湿度', formatWeatherMetric(w.humidity, '%'), ''], ['AQI', formatWeatherMetric(w.aqi), ''],
    ['最高', formatWeatherMetric(w.high, '°'), 'nas-only-md'], ['最低', formatWeatherMetric(w.low, '°'), 'nas-only-md'],
  ];
  return (
    <div className={`nas-w flex-1 px-5 pb-5 ${fc.length ? 'has-fc' : ''}`}>
      {/* 主区：城市、当前温度、更新时间 */}
      <div className="nas-w-main">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="truncate text-[11px] text-slate-500">{w.city}</div>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="text-[34px] font-semibold leading-none tracking-tight text-slate-100">{formatWeatherMetric(w.temp, '°')}</span>
              <span className="text-[13px] text-slate-300">{w.cond ?? '—'}</span>
            </div>
            {(w.updated_at != null || w.updated) && <div className="nas-only-md mt-2 truncate font-mono text-[10px] text-slate-600">更新于 {w.updated_at != null ? new Date(w.updated_at*1000).toLocaleTimeString("zh-CN", {hour:"2-digit",minute:"2-digit",hour12:false}) : w.updated}</div>}
          </div>
          <Icon name="cloud" className="h-10 w-10 shrink-0 text-accent/55" strokeWidth={1.4} />
        </div>
      </div>

      {/* 指标区：自带一条竖分隔线，宽度够时并到右边，不够就落到下方 */}
      <div className="nas-w-metrics">
        <div className="nas-metrics grid grid-cols-2 gap-x-3 gap-y-3">
          {metrics.map(([k, v, cls]) => (
            <div key={k} className={`min-w-0 ${cls}`}>
              <div className="text-[10px] text-slate-500">{k}</div>
              <div className="mt-0.5 truncate font-mono text-[13px] text-slate-300">{v}</div>
            </div>
          ))}
        </div>
      </div>

      {/* 预报：窄卡露前三天，卡片拉到整行时铺成一整周（列数与显隐都交给容器查询） */}
      {fc.length > 0 && (
        <div className="nas-w-fc nas-sec">
          <div className="nas-w-week-cap">未来一周</div>
          <div className="nas-w-week">
            {fc.map((d) => (
              <div key={d.day} className="nas-w-day">
                <div className="text-[10px] text-slate-500">{d.day}</div>
                <div className="mt-1 truncate text-[11px] text-slate-300">{d.cond ?? '—'}</div>
                <div className="mt-1 truncate font-mono text-[11px] text-slate-200">
                  {formatWeatherMetric(d.hi, '°')}<span className="text-slate-600"> / {formatWeatherMetric(d.lo, '°')}</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      <div className="mt-3 text-[9px] text-slate-600">
        数据来源：
        <a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer" className="underline decoration-slate-700 underline-offset-2 hover:text-slate-400">Open-Meteo</a>
        <span> · CAMS</span>
      </div>
    </div>
  );
}

const HOUR_OPTIONS = [
  [0, '早子'], [1, '丑'], [2, '寅'], [3, '卯'], [4, '辰'], [5, '巳'],
  [6, '午'], [7, '未'], [8, '申'], [9, '酉'], [10, '戌'], [11, '亥'], [12, '晚子'],
];
const SIHUA_OPTIONS = [['feixing', '飞星'], ['quanshu', '全书'], ['zhongzhou', '中州']];

/** 我的生辰配置弹层：存到后端 profile，保存后刷新页面让 WS 推新盘。 */
type BirthDraft = {
  date: string; hour: number | null;
  gender: BirthFields['gender'] | ''; sihua: BirthFields['sihua'] | '';
};

const BirthDialog = ({ owner, onClose }: { owner: string; onClose: () => void }) => {
  const [form, setForm] = useState<BirthDraft | null>(null);
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  const [providers,setProviders]=useState<ZiweiProvider[]>([]);
  const [deploymentAvailable,setDeploymentAvailable]=useState(false);
  const [selection,setSelection]=useState('');
  const active = useRef(false);
  useEffect(() => {
    active.current = true;
    const controller = new AbortController();
    Promise.all([loadBirthProfile(controller.signal),loadZiweiProviders(owner,controller.signal)]).then(([profile,available]) => {
      if (controller.signal.aborted) return;
      if (profile.userId !== owner) throw new Error('登录账号已变化，请重新打开配置');
      setProviders(available.providers);setDeploymentAvailable(available.deploymentAvailable);
      const existing=profile.provider;
      if(existing?.provider_mode==='registered'&&available.providers.some(p=>p.id===existing.provider_id&&p.revision===existing.provider_revision))
        setSelection(existing.provider_id);
      else if(existing?.provider_mode==='deployment'&&available.deploymentAvailable)setSelection('deployment');
      else if(!existing&&available.deploymentAvailable&&!available.providers.length)setSelection('deployment');
      else setSelection('');
      setForm(profile.fields ?? { date: '', hour: null, gender: '', sihua: '' });
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setErr(error instanceof Error ? error.message : '读取生辰配置失败');
    });
    return () => { active.current = false; controller.abort(); };
  }, [owner]);
  const save = async () => {
    if (!form || !form.date || form.hour === null || !form.gender || !form.sihua || saving || !selection) return;
    const selected=providers.find(p=>p.id===selection);
    const provider:ProviderSelection|null=selection==='deployment'&&deploymentAvailable?{provider_mode:'deployment'}
      :selected?{provider_mode:'registered',provider_id:selected.id,provider_revision:selected.revision}:null;
    if(!provider){setErr('请选择可用紫微服务');return;}
    setSaving(true); setErr('');
    try {
      await saveBirthProfile(owner, { date: form.date, hour: form.hour, gender: form.gender, sihua: form.sihua },provider);
      if (active.current) window.location.reload();
    } catch (error) {
      if (active.current) {
        setErr(error instanceof Error ? error.message : '保存生辰配置失败');
        setSaving(false);
      }
    }
  };
  return (
    <div className="nas-birth-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="nas-birth-box rounded-3xl border border-amber-800/40 bg-slate-900 p-6 shadow-2xl">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <div className="font-serif text-[17px] font-bold tracking-widest text-amber-400/90">我的生辰</div>
            <div className="mt-1 text-[11px] text-amber-700/70">资料保存在面板；确认后只向所选服务发送排盘资料。服务修订变化时需重新确认。</div>
          </div>
          <button onClick={onClose} className="rounded-lg px-2 py-1 text-amber-700/70 hover:bg-amber-900/20 hover:text-amber-300" aria-label="关闭">✕</button>
        </div>
        {!form ? <div className="py-6 text-center text-[12px] text-amber-700/60">{err || '加载中…'}</div> : (
          <div className="space-y-4">
            <label className="block"><span className="mb-1.5 block text-[11px] tracking-wider text-amber-700/70">接收生辰的紫微服务</span>
              <select aria-label="接收生辰的紫微服务" className="nas-birth-input w-full rounded-xl" value={selection} onChange={e=>setSelection(e.target.value)}>
                <option value="">请选择并确认</option>
                {providers.map(p=><option key={p.id} value={p.id}>{p.name}（配置版本 {p.revision}）</option>)}
                {deploymentAvailable&&<option value="deployment">部署时配置的紫微服务</option>}
              </select>
            </label>
            <label className="block">
              <span className="mb-1.5 block text-[11px] tracking-wider text-amber-700/70">公历生日</span>
              <input type="date" value={form.date} onChange={(e) => setForm({ ...form, date: e.target.value })}
                     className="nas-birth-input w-full rounded-xl" />
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="block">
                <span className="mb-1.5 block text-[11px] tracking-wider text-amber-700/70">出生时辰</span>
                <select value={form.hour ?? ''} onChange={(e) => setForm({ ...form, hour: e.target.value ? Number(e.target.value) : null })}
                        className="nas-birth-input w-full rounded-xl">
                  <option value="" disabled>请选择</option>
                  {HOUR_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label className="block">
                <span className="mb-1.5 block text-[11px] tracking-wider text-amber-700/70">性别</span>
                <select value={form.gender} onChange={(e) => isBirthGender(e.target.value) && setForm({ ...form, gender: e.target.value })}
                        className="nas-birth-input w-full rounded-xl">
                  <option value="" disabled>请选择</option>
                  <option value="男">男</option><option value="女">女</option>
                </select>
              </label>
            </div>
            <label className="block">
              <span className="mb-1.5 block text-[11px] tracking-wider text-amber-700/70">四化口径</span>
              <select value={form.sihua} onChange={(e) => isBirthSchool(e.target.value) && setForm({ ...form, sihua: e.target.value })}
                      className="nas-birth-input w-full rounded-xl">
                <option value="" disabled>请选择</option>
                {SIHUA_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
            </label>
            {err && <div className="rounded-lg border border-rose-900/40 bg-rose-950/30 px-3 py-2 text-[11px] text-rose-300">{err}</div>}
            <div className="flex justify-end gap-2 pt-1">
              <button onClick={onClose} className="rounded-xl border border-slate-700/60 px-4 py-2 text-[12px] text-slate-300 hover:border-slate-500">取消</button>
              <button onClick={save} disabled={saving || !selection || !form.date || form.hour === null || !form.gender || !form.sihua} className="rounded-xl bg-amber-600/90 px-5 py-2 text-[12px] font-medium text-slate-950 hover:bg-amber-500 disabled:opacity-50">{saving ? '保存中…' : '保存并重排'}</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

export function ZiweiAvailability({ state, onConfigure }: { state?: unknown; onConfigure?: () => void }) {
  const title = state === 'disabled' ? '尚未接入紫微服务'
    : state === 'provider_required' ? '请确认紫微排盘服务'
    : state === 'profile_required' ? '填写我的生辰后查看排盘'
    : state === 'unavailable' ? '紫微排盘暂不可用' : '等待紫微数据';
  const canConfigure = onConfigure && (state === 'provider_required' || state === 'profile_required' || state === 'unavailable');
  return <div className="p-5">
    <Empty title={title} desc={state === 'disabled' ? '接入后才需要填写个人资料。' : null} hint={null} />
    {canConfigure && <button type="button" onClick={onConfigure}
      className="focus-ring mt-2 rounded-lg px-2 py-1 text-xs text-accent hover:underline">设置我的生辰</button>}
  </div>;
}

const ZiweiPanel = ({ group }: { group?: Group }) => {
  const owner = useContext(LiveOwnerContext);
  return <ZiweiAccountPanel key={owner ?? ''} group={group} owner={owner} />;
};

const ZiweiAccountPanel = ({ group, owner }: { group?: Group; owner: string | null }) => {
  const dataKey = group?.dataKey || 'ziwei';
  const received = useLive(dataKey);
  const status = useLive('sourceStatus');
  const mode = useMode();
  const state = dataKey === 'ziwei' ? status?.ziwei?.state : undefined;
  const demo = mode === 'mock';
  const z = dataKey === 'ziwei' && !demo && state !== 'fresh' ? null : received;
  const [showBirth, setShowBirth] = useState(false);
  const openBirth = owner && !demo && dataKey === 'ziwei'
    && (state === 'provider_required' || state === 'profile_required' || state === 'unavailable' || state === 'fresh')
    ? () => setShowBirth(true) : undefined;
  const dialog = owner && showBirth && openBirth
    ? <BirthDialog owner={owner} onClose={() => setShowBirth(false)} /> : null;
  if (!z) {
    return <><ZiweiAvailability state={state} onConfigure={openBirth} />
      {(state === 'provider_required' || state === 'profile_required' || state === 'unavailable') && dialog}</>;
  }
  const good = z.good || [], bad = z.bad || [];
  const detail = z.detail || null;
  const yiji = z.yiji || [];
  const isDaily = z.mode === 'daily';
  const goodLabel = (detail && detail.goodLabel) || '宜';
  const badLabel = (detail && detail.badLabel) || '忌';
  // API 强制返回的局限声明：宽档展示首条摘要，完整原文可通过 title 悬浮查看，不可剔除
  const limitations = (detail && detail.limitations) || [];
  const limitText = limitations.length ? limitations[0] : '';
  // 今日视图：方位优先；静态示例回退仍显示吉时（z.lucky）
  const dirText = isDaily ? (z.direction?.dir || z.lucky) : z.lucky;
  const birthHint = detail && detail.birth ? detail.birth : '';
  const configured = detail && detail.configured;

  return (
    <div className="flex flex-1 flex-col p-5">
      <div className="flex items-center justify-between gap-3 border-b border-amber-900/30 pb-2.5">
        <div className="flex items-center gap-2">
          <span className="font-serif text-[15px] font-bold tracking-[0.18em] text-amber-500/90">紫微斗数</span>
          {isDaily && <span className="rounded bg-amber-900/25 px-1.5 py-0.5 font-serif text-[9px] text-amber-400/80">今日</span>}
        </div>
        <div className="flex items-center gap-2">
          <span className="truncate font-serif text-[10px] tracking-[0.24em] text-amber-700/60">{isDaily ? z.date : z.day}</span>
          {openBirth && <button type="button" onClick={openBirth} className="nas-z-set" title="设置我的生辰" aria-label="设置我的生辰">
            <Icon name="settings" />
          </button>}
        </div>
      </div>

      {/* 窄档 / 中档：星象 · 宜 · 忌，三栏靠竖线撑满 */}
      <div className="nas-z-brief mt-4 flex-1">
        <div className="z-cell text-center">
          <div className="z-cap">今日星象</div>
          <div className="z-sign mt-2 whitespace-nowrap font-serif text-[18px] font-bold tracking-[.12em] text-amber-100">{z.sign}</div>
          {isDaily && z.ganzhi && <div className="mt-1 font-serif text-[10px] text-amber-500/70">{z.ganzhi}日</div>}
          {!isDaily && z.note && <div className="mt-2 font-serif text-[10px] leading-4 text-amber-700/70">{z.note}</div>}
        </div>
        <div className="z-cell text-center">
          <div className="z-cap">{goodLabel}</div>
          <div className="nas-z-list mt-1.5 font-serif text-[12px] leading-5 text-emerald-400/90">
            {good.map((t) => <span key={t}>{t}</span>)}
          </div>
        </div>
        <div className="z-cell text-center">
          <div className="z-cap">{isDaily ? '方位' : badLabel}</div>
          <div className="nas-z-list mt-1.5 font-serif text-[12px] leading-5 text-rose-400/80">
            {isDaily ? (dirText ? <span>{dirText}方</span> : null) : bad.map((t) => <span key={t}>{t}</span>)}
          </div>
        </div>
        {limitText && (
          <div className="nas-z-limit font-serif text-[8px] leading-3 text-amber-800/50"
               title={limitations.join('\n\n')}>说明：{limitText}</div>
        )}
      </div>

      {/* 宽档：左「今日星象 + 方位 + 生辰」，右「宜忌白话释义（原文作依据）」 */}
      <div className="nas-z-detail mt-4 flex-1">
        <div className="z-lead">
          <div className="z-cap">今日星象</div>
          <div className="mt-2 font-serif text-[24px] font-bold leading-none tracking-[.14em] text-amber-100">{z.sign}</div>
          {isDaily && z.ganzhi && <div className="mt-2 font-serif text-[12px] tracking-wider text-amber-400/70">流日 {z.ganzhi}</div>}
          {detail && detail.summary && (
            <p className="mt-3 font-serif text-[11px] leading-[1.9] text-amber-200/55">{detail.summary}</p>
          )}
          <div className="mt-3 flex flex-wrap items-center gap-2 font-serif text-[10px] tracking-[.16em] text-amber-700/60">
            {isDaily && dirText ? (
              <><span>有利方位 · {dirText}</span><span className="h-px w-4 bg-amber-900/40" /><span title={z.direction?.note || ''}>{z.direction?.fly_to || ''}位</span></>
            ) : <span>{z.month}</span>}
          </div>
          {birthHint && openBirth && (
            <button type="button" onClick={openBirth} className="nas-z-birth mt-3 font-serif text-[10px] text-amber-600/70 hover:text-amber-300">
              {configured ? '按我的生辰：' : '示例生辰：'}{birthHint} · 点击修改
            </button>
          )}
        </div>

        <div className="z-read">
          {isDaily && yiji.length > 0 ? (
            <div className="nas-z-dims">
              {yiji.map((y) => (
                <div key={y.hua} className="z-dim">
                  <span className={`z-dim-k ${y.hua === '忌' ? 'z-t-warn' : 'z-t-good'}`}>{y.hua}·{y.star}</span>
                  <span className="z-dim-v" title={`原文依据（${y.grade || ''}${y.source ? '·' + y.source : ''}）：${y.text || ''}`}>
                    {y.modern || y.text}
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <div className="nas-z-dims">
              {(detail?.dims || []).map((d) => (
                <div key={d.k} className="z-dim">
                  <span className={`z-dim-k z-t-${d.tone || 'mute'}`}>{d.k}</span>
                  <span className="z-dim-v">{d.v}</span>
                </div>
              ))}
            </div>
          )}
          {limitText && (
            <p className="mt-2 line-clamp-2 font-serif text-[9px] leading-4 text-amber-800/60"
               title={limitations.join('\n\n')}>说明：{limitText}</p>
          )}
          <div className="mt-auto flex flex-wrap items-center gap-x-5 gap-y-1.5 border-t border-amber-900/25 pt-2.5">
            <span className="flex flex-wrap items-center gap-x-2 font-serif text-[11px] text-emerald-400/90">
              <span className="text-amber-700/70">{goodLabel}</span>{good.map((t) => <span key={t}>{t}</span>)}
            </span>
            {isDaily ? (
              <span className="flex flex-wrap items-center gap-x-2 font-serif text-[11px] text-rose-400/80">
                <span className="text-amber-700/70">忌</span>{bad.map((t) => <span key={t}>{t}</span>)}
              </span>
            ) : (
              <span className="flex flex-wrap items-center gap-x-2 font-serif text-[11px] text-rose-400/80">
                <span className="text-amber-700/70">{badLabel}</span>{bad.map((t) => <span key={t}>{t}</span>)}
              </span>
            )}
          </div>
        </div>
      </div>

      {dialog}
    </div>
  );
};

const AlertsPanel = ({ group }) => {
  const list = useLive(group?.dataKey || 'alerts');
  const services = useLive('services');
  const updates = useLive('updates');
  const panel = usePanel();
  return <AlertDetailsCard sample={list} services={services} updates={updates} editing={!!panel?.edit}/>;
};

const StoragePanel = ({ group }) => {
  const dataKey = group?.dataKey || 'storage';
  const d = useLive(dataKey) || { pools: [] };
  const storageState = useLive('sourceStatus')?.storage;
  const system = useLive('system');
  const notice = dataKey === 'storage' && sourceMessage(storageState, '存储');
  if (notice) return <div className="p-5"><Empty title={notice} desc={null} hint={null} /></div>;
  if (system?.restricted) return <div className="p-5"><Empty title="存储卷详情仅管理员可见" desc={null} hint={null}/></div>;
  const pools = d.pools || [];
  return (
    <div className="flex min-h-0 flex-1 flex-col px-5 pb-5">
      <div className="space-y-4">
      {pools.slice(0, STORAGE_POOLS).map((p) => {
        const pct = storagePercentOf(p);
        return (
          <div key={p.id}>
            <div className="flex items-baseline justify-between gap-3">
              <span className="flex min-w-0 items-center gap-2 text-[13px] text-slate-200">
                <span className="truncate" title={volumeEvidenceTime(p)}>{p.name}</span>
                {p.warn && <Chip tone="warn">接近阈值</Chip>}
              </span>
              <span className="shrink-0 font-mono text-[11px] text-slate-400">
                {capacityText(p)}
              </span>
            </div>
            {volumeStatus(p) && <div className="truncate text-[10px] text-slate-500" title={volumeEvidenceTime(p)}>{volumeStatus(p)}</div>}
            {pct!==null && <Bar value={pct} tone={p.warn ? 'warn' : 'accent'} className="mt-2 h-[5px]" />}
          </div>
        );
      })}
      </div>
      <div className="mt-auto flex items-center justify-between border-t border-slate-800/70 pt-3 text-[11px] text-slate-500">
        <span>{[d.raid,d.aggregate_state === 'partial' ? '总量不完整' : d.aggregate_state === 'cached' ? '含上次容量' : '',system?.measurement_scope === 'host_snapshot' ? '宿主指定挂载' : system?.measurement_scope === 'panel_runtime' ? '面板可见挂载' : ''].filter(Boolean).join(' · ') || '—'}</span>
        <StorageListButton rows={pools} limit={STORAGE_POOLS}/>
      </div>
    </div>
  );
};

const ActivityPanel = () => <ActivityCard list={useLive('activity')} />;

export const ActivityCard = ({ list }) => {
  if (!Array.isArray(list) || !list.length) {
    return <div className="px-5 pb-5"><Empty icon="clock" title="暂无活动记录" desc="连接支持活动记录的服务后，这里会显示最近变化。" /></div>;
  }
  return (
    <ol className="flex min-h-0 flex-1 flex-col px-5 pb-5">
      {list.slice(0, ACT_ROWS).map((a, i) => (
        <li key={a.id} className="relative flex flex-1 gap-3 pb-2 last:pb-0">
          {i < Math.min(list.length, ACT_ROWS) - 1 && <span className="absolute left-[3px] top-3 bottom-0 w-px bg-slate-800" />}
          <span className={`relative z-10 mt-1.5 h-[7px] w-[7px] shrink-0 rounded-full ${
            a.tone === 'ok' ? 'bg-emerald-400' : a.tone === 'warn' ? 'bg-amber-400'
            : a.tone === 'info' ? 'bg-sky-400' : 'bg-slate-600'}`} />
          <div className="min-w-0 flex-1">
            <div className="truncate text-[13px] text-slate-200">{a.title}</div>
            <div className="mt-0.5 flex items-center gap-2 font-mono text-[10px] text-slate-500">
              <span>{typeof a.at === "number" && Number.isFinite(a.at) && a.at>=0 && a.at<=4102444800 ? new Date(a.at*1000).toLocaleString("zh-CN", {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false}) : a.time}</span>
              {a.meta && <span className="truncate">{a.meta}</span>}
            </div>
          </div>
        </li>
      ))}
    </ol>
  );
};

type DockerRow = { id: string; name: string; state: string; cpu?: number | null; mem?: number | null; port?: number | null };
type DockerSource = { id: string; adapter_id: string; data_state?: string; url?: string };

const DockerPanel = ({ group }) => {
  const rows = useLive(group?.dataKey || 'docker');
  const services = useLive('services');
  const panel = usePanel();
  return <DockerCard sample={rows} services={services} editing={!!panel?.edit} mock={CONFIG.live.mode === 'mock'} />;
};

export function DockerCard({ sample, services, editing = false, mock = false }: {
  sample?: DockerRow[] | null; services?: DockerSource[] | null; editing?: boolean; mock?: boolean;
}) {
  const owner = useContext(LiveOwnerContext);
  const sources = (services ?? []).filter(s => s.adapter_id === 'docker');
  const complete = (s: DockerSource) => s.data_state === 'healthy' || s.data_state === 'empty';
  const measured = new Set(sources.filter(s => complete(s) || s.data_state === 'partial').map(s => s.id));
  const returned = Array.isArray(sample) ? sample : [];
  const rows = mock ? returned : returned.filter(row => {
    const colon = typeof row?.id === 'string' ? row.id.indexOf(':') : -1;
    return colon > 0 && measured.has(row.id.slice(0, colon));
  });
  const partial = !mock && measured.size > 0 && !sources.every(complete);
  const manager = editing ? null : dockcgEntry(services ?? []);
  const manageLink = manager && <a href={manager.href} target={manager.external ? '_blank' : undefined}
    rel={manager.external ? 'noopener noreferrer' : undefined}
    className="focus-ring shrink-0 text-[11px] text-accent hover:underline">{manager.label}</a>;
  const running = rows.filter((r) => r.state === 'running').length;
  if (!rows.length) {
    const title = !sample || (!mock && !services) ? '等待 Docker 数据'
      : partial ? '容器清单不完整'
      : !sources.length && !mock ? '没有已授权的 Docker 实例'
      : sources.length && sources.every(s => s.data_state === 'stale') ? 'Docker 清单已过期'
      : sources.length && sources.every(s => s.data_state === 'disabled') ? 'Docker 状态采集未启用'
      : mock || sources.every(complete) ? '当前没有容器' : 'Docker 数据暂不可用';
    return (
      <div className="p-5">
        <Empty title={title} desc={manageLink || "可在服务中心检查连接或关联已有实例。"} hint={null} />
      </div>
    );
  }
  return (
    <div className="p-5 pt-4">
      <div className="mb-1 flex items-baseline justify-between gap-2 text-[11px] text-slate-500">
        <span>{partial ? '部分容器数据 · ' : ''}已返回 {rows.length} 个，其中 {running} 个运行</span>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
          {manageLink}
          {(rows.length > DOCKER_ROWS || (!mock && Boolean(owner))) && <DockerListButton rows={rows} partial={partial} editing={editing} owner={mock ? null : owner} sourceIds={[...measured].sort()} />}
        </div>
      </div>
      <div className="nas-row-head hidden grid-cols-[minmax(0,1fr)_5rem_4rem_5rem_3rem] items-center gap-4 border-b border-slate-800/80 py-2 text-[11px] font-medium text-slate-500 sm:grid">
        <span>服务</span><span className="text-right">端口</span>
        <span className="text-right">CPU</span><span className="text-right">内存</span>
        <span className="text-right">状态</span>
      </div>
      <div className="flex flex-1 flex-col justify-between divide-y divide-slate-800/60">
        {rows.slice(0, DOCKER_ROWS).map((r) => {
          const bad = r.state !== 'running';
          const cpu = r.cpu == null ? '—' : `${r.cpu}%`;
          const mem = r.mem == null ? '—' : r.mem >= 1024 ? `${(r.mem / 1024).toFixed(1)} GB` : `${r.mem} MB`;
          return (
            <div key={r.id}
              className="nas-row grid grid-cols-[minmax(0,1fr)_auto_3rem] items-center gap-3 py-2 transition-colors sm:grid-cols-[minmax(0,1fr)_5rem_4rem_5rem_3rem] sm:gap-4 sm:rounded-lg sm:px-2 sm:hover:bg-slate-800/40">
              <span className="flex min-w-0 items-center gap-2 text-[13px] text-slate-200">
                <Icon name="box" className={`h-3.5 w-3.5 shrink-0 ${bad ? 'text-rose-400' : 'text-slate-500'}`} />
                <span className="truncate">{r.name}</span>
              </span>
              <span className="nas-wide hidden w-16 text-right font-mono text-[11px] text-slate-500 sm:block">{r.port == null ? '—' : `:${r.port}`}</span>
              <span className="nas-compact text-right font-mono text-[11px] text-slate-500 sm:hidden">{cpu} · {mem}</span>
              <span className="nas-wide hidden text-right font-mono text-[11px] text-slate-300 sm:block">{cpu}</span>
              <span className="nas-wide hidden text-right font-mono text-[11px] text-slate-300 sm:block">{mem}</span>
              <span className={`nas-state text-right text-[11px] ${bad ? 'text-rose-400' : 'text-emerald-400'}`}>
                {bad ? '异常' : '运行'}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function TransferHistory({ client }) {
  const renderRow = (task) => {
    const label = transferStatusLabel(task.status);
    return <li key={task.id}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="min-w-0 truncate text-[12px] text-slate-300" title={task.name}>{task.name}</span>
        <span className="flex shrink-0 items-center gap-2 font-mono text-[10px] text-slate-500">
          {label && <span>{label}</span>}<span>{task.progress}%</span>
        </span>
      </div>
      <Bar value={task.progress} tone={client.tone === 'ok' ? 'ok' : 'info'} className="mt-2 h-1" />
      <div className="mt-1.5 flex justify-between font-mono text-[10px] text-slate-600">
        <span>{fmtSpeed(task.speed)}</span><span>{task.size}</span>
      </div>
    </li>;
  };
  const rows = client.items;
  if (!rows.length) return <p className="text-xs text-slate-500">没有任务明细</p>;
  return <>
    <ul>{renderRow(rows[0])}</ul>
    {rows.length > 1 && <details className="group/history mt-2">
      <summary className="focus-ring cursor-pointer rounded py-1 text-xs text-accent">
        <span className="group-open/history:hidden">{client.statistics_state === 'partial' ? '展开已采集 ' + rows.length + ' 条' : client.total_count > rows.length ? '展开 ' + rows.length + ' 条（共 ' + client.total_count + ' 条）' : '查看全部 ' + rows.length + ' 条'}</span>
        <span className="hidden group-open/history:inline">收起列表</span>
      </summary>
      <ul className="space-y-4 py-2">{rows.slice(1).map(renderRow)}</ul>
    </details>}
  </>;
}

const TransferPanel = ({ group }) => <TransferCard
  sample={useLive(group?.dataKey || 'transfers')} services={useLive('services')}
  mock={CONFIG.live.mode === 'mock'} pin={widgetServicePin(group)} />;

export function TransferCard({ sample, services, mock = false, pin = '' }) {
  const { clients, state, active, download, credentialsMissing } = summarizeTransfers(sample, services, mock, pin);
  const hasRows = hasTransferRows(clients);
  const owner = useContext(LiveOwnerContext);
  const browse = !mock && owner ? <TransferBrowsers key={owner} owner={owner} services={services} pin={pin} /> : null;
  if (!active && !hasRows) {
    const title = state === 'empty' ? '当前没有活动传输任务'
      : state === 'partial' ? '部分下载数据暂不可用'
      : state === 'source_unavailable' ? WIDGET_SOURCE_UNAVAILABLE
      : state === 'not_configured' ? '没有已授权的下载实例'
      : state === 'pending' ? '等待下载数据' : '下载数据暂不可用';
    const desc = credentialsMissing ? '请在服务中心检查缺少的服务凭据。'
      : state === 'partial' ? (active===null?'本轮无法确认完整统计。':'已确认统计的实例没有活动任务。')
      : state === 'not_configured' ? '关联已有支持的下载服务后显示任务进度。' : null;
    return <div className="px-5 pb-5"><Empty title={title} desc={desc} hint={null} />{browse}</div>;
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col px-5 pb-5">
      {/* 标题归 GroupHead，这里只放派生出来的汇总，避免同屏出现两次「下载入库」 */}
      <div className="mb-4 flex flex-wrap items-center justify-end gap-x-3 gap-y-1 font-mono text-[11px] text-slate-500">
        {state === 'partial' && <span className="text-amber-300">部分下载数据暂不可用</span>}
        <span>{active===null?'活动任务数暂缺':(state === 'partial' ? '已采集 ' : '')+active+' 进行中'}{hasRows ? ` · ${clients.some(c => c.statistics_state === 'partial') ? '至少 ' : ''}${clients.reduce((n, c) => n + Math.max(c.items.length, c.total_count ?? 0), 0)} 条记录` : ''}</span>
        {download !== null && <span>↓ {fmtSpeed(download)}</span>}
      </div>
      <div className={`nas-split grid min-h-0 flex-1 auto-rows-max grid-cols-1 gap-5 overflow-y-auto overscroll-contain scroll-thin ${clients.length > 1 ? "sm:grid-cols-2 sm:gap-0 sm:divide-x sm:divide-slate-800/70" : ""}`}>
        {clients.map((c, i) => (
          <div key={c.id} className={`flex min-h-0 min-w-0 flex-col ${clients.length > 1 ? (i === 0 ? 'sm:pr-5' : 'sm:pl-5') : ''}`}>
            <div className="mb-3 flex items-center justify-between">
              <span className="flex items-center gap-2 text-[12px] font-medium text-slate-300">
                <span className={`h-1.5 w-1.5 rounded-full ${c.tone === 'ok' ? 'bg-emerald-400' : 'bg-sky-400'}`} />
                {c.name}{c.scope === 'shared_instance' && <span className="text-[10px] text-slate-500">共享</span>}
              </span>
              <span className="font-mono text-[10px] text-slate-500">{activeTransferCount(c)??'统计暂缺'}</span>
            </div>
            <TransferHistory client={c} />
          </div>
        ))}
      </div>
      {browse}
    </div>
  );
}

const ServiceGrid = ({ group }) => {
  const panel = usePanel();
  const live = useLive('services');
  const services = live || (CONFIG.live.mode === 'mock' ? CONFIG.services : []);
  const items = selectGroupServices<typeof services[number]>(group, services);
  const manual = group.serviceIds !== undefined;
  const editing = !!(panel && panel.edit);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto scroll-thin px-5 pb-5" tabIndex={0} aria-label="服务分组入口">
      {/* auto-fill：窄容器自然退化为单列列表，宽容器自动多列，不用为每个分组单独调列数 */}
      {manual && editing && <details className="mb-3 text-xs text-accent"><summary>编辑分组服务</summary>
        <ServiceGroupPicker visible={live ?? (CONFIG.live.mode === 'mock' ? CONFIG.services : undefined)}
          ids={validGroupMembers(group.serviceIds) ? group.serviceIds : []}
          onChange={ids=>panel.patchGroup(group.id,{serviceIds:ids})} />
      </details>}
      {!items.length && <Empty title={manual ? '分组中暂无可显示的服务' : '没有已授权的服务'}
        desc={manual ? '编辑分组可选择当前账号已获授权的服务。' : '在服务中心关联已有服务后自动显示。'} hint={null} />}
      <div className="nas-svc-grid grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-2.5">
        {items.map((s) => (
          <div key={s.id} className="relative min-w-0">
            <Tile href={s.url || "#services"} label={s.name} inert={editing}>
              <span className={`grid h-8 w-8 shrink-0 place-items-center rounded-xl ${
                s.status === 'down' ? 'bg-rose-500/10 text-rose-300' : s.status === 'auth' ? 'bg-amber-500/10 text-amber-300' : 'bg-slate-800/80 text-slate-300'}`}>
                <Icon name={s.icon} className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[12px] leading-tight text-slate-200">{s.favorite ? "★ " : ""}{s.name}</span>
                <span className={`mt-0.5 block truncate text-[10px] leading-tight ${s.status === 'down' ? 'text-rose-400' : s.status === 'auth' ? 'text-amber-300' : 'text-slate-500'}`}>
                  {serviceStatusLabel(s.status, s.data_state)}
                </span>
              </span>
            </Tile>
            {s.adapter_id === 'rest-http' && <RestMetricSummary metrics={s.metrics} />}
          </div>
        ))}

        {editing && panel.canManageServices && (
          <button type="button" onClick={() => panel.openAddService(group.id)}
            className="focus-ring flex items-center justify-center gap-1.5 rounded-2xl border border-dashed border-slate-700/80 px-3 py-3 text-[12px] text-slate-500 transition-colors hover:border-accent/50 hover:text-slate-300">
            <Icon name="plus" className="h-3.5 w-3.5" />
            前往服务中心
          </button>
        )}
      </div>
    </div>
  );
};

const Placeholder = ({ group }) => {
  const note = group.note || {};
  return (
    <Empty
      icon="grid"
      title={note.title || '尚未接入'}
      desc={note.desc || '在 CONFIG.groups 里把 widget 换成已注册的类型即可。'}
      hint={`widget: '${group.widget}'`}
    />
  );
};

const MediaPartialNotice = ({ state, className = '' }: { state?: string; className?: string }) =>
  state === 'partial'
    ? <p role="status" className={`text-xs text-amber-300 ${className}`}>部分媒体库数据无法读取</p>
    : null;

const FeaturedCarousel = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'media', group);
  const owner = useContext(LiveOwnerContext);
  const mock = CONFIG.live.mode === 'mock';
  const {feed, retry} = useRecommendations(mock ? null : d, owner);
  const items = mock ? d?.featured ?? [] : feed.items;
  const [i, setI] = useState(0);
  const [paused, setPaused] = useState(false);
  const reduce = useRef(false);
  useEffect(() => { reduce.current = matchMedia('(prefers-reduced-motion: reduce)').matches; }, []);

  useEffect(() => {
    if (paused || items.length < 2 || reduce.current) return;
    const t = setTimeout(() => setI((x) => (x + 1) % items.length), 6000);
    return () => clearTimeout(t);
  }, [i, paused, items.length]);

  if (!items.length) return <div className="p-5">
    <Empty title={!d ? (pinned ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d, '尚无推荐来源')) : recommendationMessage(feed.state)}
      desc="推荐来自当前 Jellyfin 账号；最近添加的影片在下方单独展示。" />
    {d && !mock && feed.state === 'unavailable' && <button type="button" className="focus-ring rounded text-xs text-accent"
      onClick={retry}>重新读取推荐</button>}
  </div>;
  const activeIndex = Math.min(i, items.length - 1);
  const cur = items[activeIndex];
  const href = jellyfinItemHref(d, cur);

  return (
    <div className="group/carousel relative h-[280px] overflow-hidden sm:h-[340px] lg:h-[400px]"
      onMouseEnter={() => setPaused(true)} onMouseLeave={() => setPaused(false)}>
      {items.map((it, k) => (
        <div key={it.id}
          className={`absolute inset-0 transition-opacity duration-700 ${k === activeIndex ? 'z-10 opacity-100' : 'pointer-events-none z-0 opacity-0'}`}>
          {it.img && <img loading="lazy" src={it.img} alt={it.title} className="absolute inset-0 h-full w-full object-cover" />}
          <div className="absolute inset-0 bg-gradient-to-r from-[#0a0f18] via-[#0a0f18]/75 to-transparent" />
          <div className="absolute inset-0 bg-gradient-to-t from-[#0a0f18] via-transparent to-transparent" />
        </div>
      ))}

      <div className="relative z-20 flex h-full max-w-2xl flex-col justify-end p-5 md:p-8">
        <span className="inline-flex w-max items-center gap-1.5 rounded-md border border-accent/25 bg-accent/10 px-2.5 py-1 text-[10px] font-bold uppercase tracking-widest text-accent backdrop-blur-sm">
          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />{cur.tag}
        </span>
        <MediaPartialNotice state={mock ? undefined : feed.state} className="mt-2" />
        <h2 className="mt-3 text-[22px] font-bold leading-tight tracking-tight text-white md:text-[32px]">{cur.title}</h2>
        <div className="mt-2 flex items-center gap-2.5 text-[11px] text-slate-300 md:text-[12px]">
          <span className="font-semibold text-amber-400">{cur.rating != null ? '★ ' + cur.rating : ''}</span>
          <span className="h-3 w-px bg-slate-600" />
          <span>{cur.meta}</span>
        </div>
        <p className="mt-2 hidden max-w-lg text-[12px] leading-relaxed text-slate-400 sm:block">{cur.desc}</p>
        <div className="mt-4 flex flex-wrap gap-2.5">
          {href && <a href={href} target="_blank" rel="noopener noreferrer"
            className="focus-ring flex items-center gap-2 rounded-xl bg-white px-4 py-2 text-[13px] font-semibold text-slate-900">
            <Icon name="play" className="h-3.5 w-3.5" />查看影片详情
          </a>}
        </div>
      </div>

      {items.length > 1 && (
        <>
          <button type="button" aria-label="上一部" onClick={() => setI((x) => (x - 1 + items.length) % items.length)}
            className="focus-ring absolute left-3 top-1/2 z-20 hidden h-9 w-9 -translate-y-1/2 items-center justify-center rounded-full border border-white/10 bg-black/40 text-white backdrop-blur transition-opacity hover:bg-black/60 md:flex">
            <Icon name="chevronRight" className="h-4 w-4 rotate-180" />
          </button>
          <button type="button" aria-label="下一部" onClick={() => setI((x) => (x + 1) % items.length)}
            className="focus-ring absolute right-3 top-1/2 z-20 hidden h-9 w-9 -translate-y-1/2 items-center justify-center rounded-full border border-white/10 bg-black/40 text-white backdrop-blur transition-opacity hover:bg-black/60 md:flex">
            <Icon name="chevronRight" className="h-4 w-4" />
          </button>
          <div className="absolute bottom-4 right-4 z-20 flex items-center gap-1.5">
            {items.map((it, k) => (
              <button key={it.id} type="button" aria-label={`第 ${k + 1} 部`} onClick={() => setI(k)}
                className={`h-1.5 rounded-full transition-all ${k === activeIndex ? 'w-4 bg-accent' : 'w-1.5 bg-white/30 hover:bg-white/50'}`} />
            ))}
          </div>
        </>
      )}
    </div>
  );
};

const ContinueWatching = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'media', group);
  return <ContinueWatchingCard data={d} pinned={pinned} />;
};

export const ContinueWatchingCard = ({ data: d, pinned = false }) => {
  const completed = d?.last_completed;
  const c = d?.continue || completed;
  if (!c) {
    const title = pinned && !d ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d, '没有播放记录', d?.continue_state === 'ready' ? d?.played_state ?? 'ready' : d?.continue_state);
    return <div className="p-5"><Empty title={title} desc="显示此服务账号的继续观看记录。" /></div>;
  }
  return (
    <><JellyfinItemLink library={d} item={c} label={d?.continue ? `在 Jellyfin 中打开 ${c.title} 的续播入口` : `查看最近已看：${c.title}`} className="focus-ring group relative block min-h-[210px] overflow-hidden bg-slate-800">
      {c.img && <img src={c.img} alt={c.title}
        className="absolute inset-0 h-full w-full object-cover opacity-55 transition duration-500 group-hover:scale-[1.03] group-hover:opacity-70" />}
      <div className="absolute inset-0 bg-gradient-to-t from-slate-950 via-slate-950/25 to-transparent" />
      <span className="absolute left-4 top-4 rounded-md bg-black/45 px-2 py-1 text-[10px] font-bold uppercase tracking-widest text-slate-200 backdrop-blur">
        {d?.continue ? "继续观看" : "最近已看"}
      </span>
      <MediaPartialNotice state={d?.continue_state ?? d?.state}
        className="absolute left-4 top-12 rounded-md bg-slate-950/70 px-2 py-1 backdrop-blur" />
      <div className="absolute inset-0 grid place-items-center opacity-0 transition-opacity group-hover:opacity-100">
        <span className="grid h-12 w-12 place-items-center rounded-full bg-white/20 backdrop-blur">
          <Icon name="play" className="ml-0.5 h-5 w-5 text-white" />
        </span>
      </div>
      <div className="absolute inset-x-0 bottom-0 p-4">
        <div className="text-[15px] font-bold text-white">{c.title}</div>
        <div className="mt-0.5 text-[11px] text-slate-300">{d?.continue ? "在 Jellyfin 中选择续播" : "最近一次有播放记录的已看项目"}</div>
        {d?.continue && <Bar value={c.progress} className="mt-2 h-1.5" />}
      </div>
    </JellyfinItemLink>
      {d?.continue && <JellyfinResume id={d.id} rev={d.recommendation_revision} server={d.jellyfin_server_id} row={c.id} mode={d.recommendation_scope}/>}
      {d?.continue && completed && completed.id !== c.id && <JellyfinItemLink library={d} item={completed} className="focus-ring block truncate px-4 py-2 text-xs text-slate-300">最近已看：{completed.title}</JellyfinItemLink>}
    </>
  );
};

const RecentPosters = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'media', group);
  const items = (d && d.recent) || [];
  if (!items.length) {
    const title = pinned && !d ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d, '没有最近入库内容', d?.recent_state);
    return <div className="p-5"><Empty title={title} desc="仅显示当前实例授权片库。" hint={null} /></div>;
  }
  return (
    <div className="nas-poster-grid min-h-0 flex-1 px-5 pb-5">
      <MediaPartialNotice state={d?.recent_state ?? d?.state} className="col-span-full px-1" />
      {items.map((item, k) => {
        const row = typeof item === 'string' ? {id: k, title: '海报 ' + (k + 1), img: item} : item;
        return <JellyfinItemLink key={row.id} library={d} item={row} label={`查看影片详情：${row.title}`}
          className="focus-ring relative block min-h-0 overflow-hidden rounded-lg bg-slate-800">
          {row.img && <img src={row.img} alt={row.title} loading="lazy" className="absolute inset-0 h-full w-full object-cover opacity-80" />}
          <span className="absolute inset-x-0 bottom-0 bg-slate-950/80 p-2 text-xs text-slate-200 truncate">{row.title}</span>
        </JellyfinItemLink>;
      })}
    </div>
  );
};

const GamePartialNotice = ({ state, grid = false }: { state?: string; grid?: boolean }) =>
  state === 'partial'
    ? <p className={`${grid ? 'col-span-full ' : ''}text-xs text-amber-300`}>部分游戏库数据无法读取</p>
    : null;

const GameHero = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'games', group);
  const h = d && d.hero;
  if (!h) return <div className="p-5"><Empty title={pinned && !d ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d, "没有最近游玩记录")} desc="等待 ES-DE 将最近游玩记录保存到 gamelist；远程挂载可能延迟同步。" /></div>;
  return (
    <div className="relative h-full min-h-[300px] overflow-hidden lg:min-h-0">
      {h.img && <img src={h.img} alt={h.title} className="absolute inset-0 h-full w-full object-cover opacity-70" />}
      <div className="absolute inset-0 bg-gradient-to-r from-slate-950 via-slate-950/80 to-transparent" />
      <div className="relative flex h-full flex-col justify-end p-6">
        <span className="text-[10px] font-bold uppercase tracking-wider text-accent">最近游玩</span>
        <h3 className="mt-2 text-[26px] font-bold leading-tight text-white">{h.title}</h3>
        <p className="mt-1 text-[10px] text-slate-400" title="ES-DE 保存 gamelist 后更新；无法收到文件通知时按批次核对，目录完整核对约每 15 分钟。">以 ES-DE 已保存的游玩记录为准</p>
        <GamePartialNotice state={d?.state} />
        <div className="mt-2 flex flex-wrap items-center gap-3 text-[12px] text-slate-300">
          <span className="flex items-center gap-1"><Icon name="clock" className="h-3.5 w-3.5" />{h.played} 次 · 本地共享游戏库</span>
          <span className="rounded-md bg-white/10 px-2 py-1 backdrop-blur-sm">{h.platform}</span>
        </div>
        {d?.url && <a href={d.url} target="_blank" rel="noopener noreferrer"
          className="focus-ring mt-4 w-max rounded-xl bg-accent px-5 py-2 text-xs font-semibold text-slate-950">打开游戏服务</a>}
      </div>
    </div>
  );
};

const GamePick = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'games', group);
  const p = d && d.pick;
  if (!p) return <div className="p-5"><Empty title={pinned && !d ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d, "没有推荐")} desc="每天从当前游戏库稳定选取一款。" /></div>;
  return (
    <div className="flex min-h-0 flex-1 flex-col justify-between p-5">
      <div>
        <span className="mb-1 block text-[10px] font-bold uppercase tracking-wider text-purple-300">Daily Pick</span>
        <h3 className="text-[19px] font-bold text-white">{p.title}</h3>
        <GamePartialNotice state={d?.state} />
        <p className="mt-1.5 line-clamp-3 text-[12px] leading-relaxed text-slate-400">{p.desc}</p>
      </div>
      <div className="relative mt-4 h-28 overflow-hidden rounded-xl">
        {p.img && <img src={p.img} alt={p.title} className="h-full w-full object-cover opacity-75" />}
        <div className="absolute inset-0 grid place-items-center bg-black/20">
          <Icon name="gamepad" className="h-7 w-7 text-white/80" />
        </div>
      </div>
    </div>
  );
};

const GameLibrary = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'games', group);
  const owner = useContext(LiveOwnerContext);
  const list = (d && d.library) || [];
  if (!list.length) return <div className="p-5"><Empty title={pinned && !d ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d, "游戏库是空的")} desc="接入 ES-DE 的 gamelist.xml 后自动填充。" /></div>;
  return (<>
    {d?.id && CONFIG.live.mode !== 'mock' && <GameCatalogueButton key={JSON.stringify([owner, d.id])} owner={owner} id={d.id} name={d.name} />}
    <div className="nas-poster-grid min-h-0 flex-1 px-5 pb-5">
      <GamePartialNotice state={d?.state} grid />
      {list.map((g) => (
        <div key={g.id}
          className="focus-ring group flex min-h-0 flex-col rounded-2xl border border-slate-800/80 bg-slate-900/50 p-2 transition duration-300 hover:-translate-y-1 hover:border-slate-700 hover:shadow-lg hover:shadow-purple-950/30">
          <span className="relative block min-h-0 flex-1 overflow-hidden rounded-xl bg-slate-800">
            {g.img ? <img src={g.img} alt={g.title}
              className="absolute inset-0 h-full w-full object-cover opacity-80 transition-opacity group-hover:opacity-100" /> : <span className="absolute inset-0 grid place-items-center text-xs text-slate-500">无封面</span>}
          </span>
          <span className="mt-2 block shrink-0 truncate px-1 text-[12px] text-slate-200">{g.title}</span>
        </div>
      ))}
    </div>
  </>);
};

export const CurrentMusicTrack = ({ track, instanceId }: {
  track: { title: string; artist?: string; playing?: boolean; img?: string }; instanceId: string;
}) => (
  <div className="flex min-w-0 items-center gap-4">
      <span className="relative block h-16 w-16 shrink-0 overflow-hidden rounded-xl bg-slate-800">
        <AlbumCover preview={CONFIG.live.mode === 'mock'} key={track.img} image={track.img} title="当前曲目的专辑封面" instanceId={instanceId} />
      </span>
      <div className="min-w-0"><span className="text-xs text-accent">{track.playing === true ? '正在播放' : track.playing === false ? '当前曲目 · 已暂停' : '当前曲目 · 播放状态未知'}</span>
        <h3 className="truncate text-xl font-semibold text-slate-100">{track.title}</h3><p className="truncate text-sm text-slate-400">{track.artist}</p></div>
    </div>
);

const MusicPlayer = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'music', group);
  const n = d && d.now;
  const out = (d && d.output) || { volume: 60 };
  const [playing, setPlaying] = useState(true);
  const [liked, setLiked] = useState(true);
  const [vol, setVol] = useState(out.volume);

  useEffect(() => { setVol(out.volume); }, [out.volume]);
  useEffect(() => { if (n && typeof n.playing === 'boolean') setPlaying(n.playing); }, [n && n.playing]);
  useEffect(() => { if (n && typeof n.liked === 'boolean') setLiked(n.liked); }, [n && n.liked]);

  if (CONFIG.live.mode !== 'mock') {
    const track=<>{n ? <CurrentMusicTrack track={n} instanceId={d.id} />
      : <Empty title={pinned && !d ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d,
        d?.now_state === 'ready' ? '当前账号没有正在播放的曲目' : '当前账号的播放状态不可用',
        d?.now_state === 'ready' ? 'ready' : undefined)} desc="仅展示能够确认属于此账号的会话。" hint={null} />}
    {n?.timing && <TrackProgress timing={n.timing} playing={n.playing===true}/>}
</>;
    return <div className="flex flex-1 flex-col justify-center gap-4 p-5">
      {d?.adapter_id === 'webmusic'?<MusicControlPanel id={d.id} revision={d.revision}
        library={<MusicLibraryBrowser id={d.id} revision={d.revision} state={d.state}/>}>{track}</MusicControlPanel>:track}
      {d?.url && <a href={d.url} target="_blank" rel="noopener noreferrer" className="focus-ring w-max rounded-xl bg-accent px-4 py-2 text-xs font-semibold text-slate-950">打开音乐服务</a>}
    </div>;
  }
  if (!n) return <div className="p-5"><Empty title="没有正在播放" desc="接 YesPlayMusic 或 mpd 后，这里放当前曲目。" /></div>;

  const btn = 'focus-ring grid place-items-center rounded-full text-slate-300 transition-colors hover:bg-slate-800/70 hover:text-white';

  return (
    <div className="relative flex min-h-0 flex-1 flex-col gap-5 bg-gradient-to-br from-slate-800/30 to-transparent p-5 sm:flex-row sm:gap-7 sm:p-6">
      <div className="pointer-events-none absolute -left-24 -top-24 h-72 w-72 rounded-full bg-accent/10 blur-3xl" />

      <div className="relative mx-auto shrink-0 sm:mx-0">
        <img src={n.cover} alt={n.album}
          className="h-44 w-44 rounded-2xl object-cover shadow-2xl shadow-black/60 ring-1 ring-white/10 sm:h-52 sm:w-52 2xl:h-60 2xl:w-60" />
      </div>

      <div className="relative flex min-w-0 flex-1 flex-col justify-between gap-4">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-[0.2em] text-accent">
            <span className="h-1.5 w-1.5 rounded-full bg-accent" />正在播放
          </div>
          <h3 className="mt-2 truncate text-[22px] font-bold leading-tight text-white sm:text-[26px]">{n.title}</h3>
          <p className="mt-1 truncate text-[13px] text-slate-400">
            {n.artist}<span className="mx-1.5 text-slate-600">·</span>{n.album}
          </p>
          <div className="nas-only-r2 mt-5 border-l border-slate-700/70 pl-3">
            <div className="mb-2 text-[9px] font-bold uppercase tracking-[0.2em] text-slate-600">歌词</div>
            {(d.lyrics || []).slice(0, 4).map((line, i) => (
              <div key={i} className="truncate py-0.5 text-[12px] leading-relaxed text-slate-400">{line}</div>
            ))}
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <span className="rounded-md border border-white/10 bg-white/5 px-2 py-1 font-mono text-[10px] text-accent">{n.qual}</span>
            <span className="truncate rounded-md border border-white/10 bg-white/5 px-2 py-1 font-mono text-[10px] text-slate-400">{n.source}</span>
            <button type="button" onClick={() => setLiked((v) => !v)}
              className={`focus-ring flex items-center gap-1 rounded-md border px-2 py-1 text-[10px] transition-colors ${
                liked ? 'border-rose-500/20 bg-rose-500/10 text-rose-300' : 'border-white/10 bg-white/5 text-slate-400 hover:text-slate-200'}`}>
              <Icon name="heart" className="h-3 w-3" />{liked ? '已收藏' : '收藏'}
            </button>
          </div>
        </div>

        <div>
          <div className="relative h-1.5 rounded-full bg-slate-700/70">
            <div className="absolute inset-y-0 left-0 rounded-full bg-gradient-to-r from-accent to-blue-400" style={{ width: `${n.progress}%` }} />
            <div className="absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full bg-white shadow-md ring-2 ring-accent/40"
              style={{ left: `calc(${n.progress}% - 6px)` }} />
          </div>
          <div className="mt-1.5 flex justify-between font-mono text-[10px] text-slate-500">
            <span>{n.elapsed}</span><span>{n.duration}</span>
          </div>
        </div>

        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-0.5 sm:gap-1">
            <button type="button" aria-label="随机" className={`${btn} h-8 w-8`}><Icon name="shuffle" className="h-4 w-4" /></button>
            <button type="button" aria-label="上一首" className={`${btn} h-9 w-9`}><Icon name="skipBack" className="h-4 w-4" /></button>
            <button type="button" aria-label={playing ? '暂停' : '播放'} onClick={() => setPlaying((v) => !v)}
              className="focus-ring mx-1 grid h-12 w-12 place-items-center rounded-full bg-white text-slate-900 transition-colors hover:bg-slate-200">
              <Icon name={playing ? 'pause' : 'play'} className="h-5 w-5" />
            </button>
            <button type="button" aria-label="下一首" className={`${btn} h-9 w-9`}><Icon name="skipForward" className="h-4 w-4" /></button>
            <button type="button" aria-label="循环" className={`${btn} h-8 w-8`}><Icon name="repeat" className="h-4 w-4" /></button>
          </div>

          <div className="hidden items-center gap-2 md:flex">
            <Icon name="volume" className="h-4 w-4 shrink-0 text-slate-500" />
            <input type="range" min="0" max="100" value={vol} aria-label="音量"
              onChange={(e) => setVol(Number(e.target.value))}
              className="focus-ring h-1 w-24 cursor-pointer accent-cyan-400" />
            <span className="w-6 shrink-0 text-right font-mono text-[10px] text-slate-500">{vol}</span>
          </div>
        </div>
      </div>
    </div>
  );
};

type MusicSection = 'queue' | 'lyrics';
const MUSIC_SECTIONS = [['queue', '队列', 'list'], ['lyrics', '歌词', 'text']] as const;

const MusicQueue = ({ group }) => {
  const { data, pinned } = useBoundWidgetData(group?.dataKey || 'music', group);
  const [tab, onTabChange] = useState<MusicSection>('queue');
  const source=useMusicSource(data?.id,data?.revision);
  if (data?.adapter_id==='webmusic' && source.native) return <SourceNotice/>;
  if (pinned && !data) return <div className="p-5"><Empty title={WIDGET_SOURCE_UNAVAILABLE} desc="请重新绑定音乐服务。" hint={null}/></div>;
  return <MusicQueueView data={data} tab={tab} onTabChange={onTabChange} live={CONFIG.live.mode !== 'mock'} />;
};

// The view is controlled by the parent so the same production markup can be
// exercised against both tabs and independent upstream section states.
export const MusicQueueView = ({ data: d, tab, onTabChange, live }: {
  data: ReturnType<typeof useBusinessData>; tab: MusicSection; onTabChange: (value: MusicSection) => void; live: boolean;
}) => {
  const songs = Array.isArray(d?.queue) ? d.queue : [];
  const lyrics = Array.isArray(d?.lyrics) ? d.lyrics : [];
  const sectionState = tab === 'queue' ? d?.queue_state : d?.lyrics_state;
  const ready = !live || sectionState === 'ready';

  if (live && !d) return <div className="p-5"><Empty title="没有已授权或已配置的音乐服务"
    desc="请在服务中心关联一个音乐服务。" hint={null} /></div>;

  const formatDuration = (value) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      const seconds = Math.max(0, Math.round(value)); // webMusic's queue contract is seconds.
      return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    }
    return typeof value === 'string' ? value : '';
  };
  const lyricText = (line) => typeof line === 'string' ? line : line && typeof line.text === 'string' ? line.text : '';
  const lyricTranslation = (line) => line && typeof line === 'object' && typeof line.translation === 'string' ? line.translation : '';

  return (
    <div className="flex min-h-[320px] flex-1 flex-col p-5 lg:min-h-0">
      <div className="mb-3 flex items-center gap-2">
        <div className="flex items-center gap-1 rounded-xl bg-slate-800/60 p-1">
          {MUSIC_SECTIONS.map(([k, l, ic]) => (
            <button key={k} type="button" aria-pressed={tab === k} onClick={() => onTabChange(k)}
              className={`focus-ring flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[12px] font-medium transition-colors ${
                tab === k ? 'bg-slate-700/90 text-slate-100' : 'text-slate-400 hover:text-slate-200'}`}>
              <Icon name={ic} className="h-3.5 w-3.5" />{l}
            </button>
          ))}
        </div>
        <span className="ml-auto font-mono text-[10px] text-slate-500">
          {!ready ? sectionState === 'manifest_only' ? '不支持' : '不可用'
            : tab === 'queue' ? (typeof d?.queue_total === 'number' && d.queue_total > songs.length ? `${songs.length}/${d.queue_total} 首（当前预览）` : `${songs.length} 首`) : `${d?.lyrics_total??lyrics.length} 行`}
        </span>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto scroll-thin">
        {!ready ? (
          <div className="p-2">
            <Empty title={businessEmpty(d, tab === 'queue' ? '暂无播放队列' : '暂无歌词', sectionState)}
              desc={sectionState === 'manifest_only' ? '可在音乐服务中查看。'
                : tab === 'queue' ? '当前账号的播放队列暂不可用。' : '当前曲目的歌词暂不可用。'} hint={null} />
          </div>
        ) : tab === 'queue' ? (
          songs.length ? (
            <ul className="space-y-1">
              {songs.map((s, i) => {
                const current = s.current === true || (!live && i === 0);
                const duration = formatDuration(s.duration ?? s.dur);
                return (
                  <li key={`${s.id ?? 'queue'}-${i}`}
                    className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left ${
                      current ? 'bg-accent/10 text-slate-100' : 'text-slate-400'}`}>
                    <span className={`w-4 shrink-0 font-mono text-[10px] ${current ? 'text-accent' : 'text-slate-600'}`}>
                      {String(i + 1).padStart(2, '0')}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[12px] font-medium">{s.title || '未知曲目'}</span>
                      <span className="mt-0.5 block truncate text-[10px] opacity-70">{s.artist || '未知艺术家'}</span>
                    </span>
                    {duration && <span className="shrink-0 font-mono text-[10px] opacity-50">{duration}</span>}
                  </li>
                );
              })}
            </ul>
          ) : (
            <div className="p-2">
              <Empty title="暂无播放队列" desc="当前服务没有可显示的队列。" hint={null} />
            </div>
          )
        ) : live && lyrics.length ? (
          <LiveLyrics lines={lyrics} timing={d?.now?.timing} playing={d?.now?.playing===true}
            continuation={{id:d?.id,revision:d?.revision,ref:d?.lyrics_ref,total:d?.lyrics_total}}/>
        ) : lyrics.length ? (
          <div className="space-y-2 px-1">
            {lyrics.map((line, i) => {
              const text = lyricText(line);
              if (!text) return null;
              const translation = lyricTranslation(line);
              return (
                <div key={i} className={`text-[12px] leading-relaxed ${!live && i === 3 ? 'font-medium text-accent' : 'text-slate-500'}`}>
                  <p>{text}</p>
                  {translation && <p className="mt-0.5 text-[11px] text-slate-600">{translation}</p>}
                </div>
              );
            })}
            {d?.now && <p className="pt-2 font-mono text-[10px] text-slate-600">— {d.now.artist || ''} · {d.now.title || ''}</p>}
          </div>
        ) : (
          <div className="p-2">
            <Empty title="暂无歌词" desc="当前曲目没有可显示的歌词。" hint={null} />
          </div>
        )}
      </div>
    </div>
  );
};
const MusicOutput = ({ group }) => {
  const {data:d, pinned} = useBoundWidgetData(group?.dataKey || 'music', group);
  const source=useMusicSource(d?.id,d?.revision);
  const owner=useContext(LiveOwnerContext);
  if (d?.adapter_id==='webmusic' && source.native){
    if(source.stale||!owner||typeof d.revision!=='number')return <SourceNotice/>;
    return <div className="p-5"><NativeDeviceStatus key={JSON.stringify([owner,d.id,d.revision])}
      id={d.id} rev={d.revision} owner={owner}/></div>;
  }
  if (pinned && !d) return <div className="p-5"><Empty title={WIDGET_SOURCE_UNAVAILABLE} desc="请重新绑定音乐服务。" hint={null}/></div>;
  const o = (d && d.output) || null;
  if (!o) return <div className="p-5"><Empty title={d?.adapter_id==='webmusic'?'在播放器中查看活动客户端':'当前集成不提供输出设备数据'} desc="此处不推测实际声卡或音箱。" /></div>;
  return (
    <div className="p-5">
      <div className="truncate text-[13px] text-slate-200">{o.device}</div>
      <div className="mt-1 truncate font-mono text-[10px] text-slate-500">{o.path}</div>
      <div className="mt-3 flex items-center gap-2">
        <Icon name="volume" className="h-4 w-4 shrink-0 text-slate-500" />
        <div className="h-1 flex-1 rounded-full bg-slate-700">
          <div className="h-full rounded-full bg-slate-300" style={{ width: `${o.volume}%` }} />
        </div>
        <span className="w-6 shrink-0 text-right font-mono text-[10px] text-slate-500">{o.volume}</span>
      </div>
    </div>
  );
};

const AlbumRow = ({ group }) => {
  const { data: d, pinned } = useBoundWidgetData(group?.dataKey || 'music', group);
  const source=useMusicSource(d?.id,d?.revision);
  if (d?.adapter_id==='webmusic' && source.native) return <SourceNotice/>;
  const list = (d && d.albums) || [];
  // Keep existing default layouts correct without rewriting custom layouts.
  if (CONFIG.live.mode !== 'mock' && d?.adapter_id === 'webmusic' && group.id === 'mu-albums' && group.name === '最近播放') {
    return <div className="min-h-0 flex-1 overflow-y-auto scroll-thin px-5 pb-5"><MusicLibraryBrowser id={d.id} revision={d.revision} state={d.state} initialShelf="recent"/></div>;
  }
  if (!list.length) return <div className="p-5"><Empty title={pinned && !d ? WIDGET_SOURCE_UNAVAILABLE : businessEmpty(d, "没有专辑", d?.albums_state)} desc="当前服务账号的最近专辑。" /></div>;
  return (
    <div className="nas-poster-grid min-h-0 flex-1 px-5 pb-5">
      {d?.albums_state === 'partial' && <p role="status" className="col-span-full text-xs text-amber-300">部分专辑数据无法读取</p>}
      {list.map((a) => (
        <a key={a.id} href={d?.url || "#services"} target={d?.url ? "_blank" : undefined} rel="noopener noreferrer" className="focus-ring group flex min-h-0 min-w-0 flex-col">
          <span className="relative block min-h-0 flex-1 overflow-hidden rounded-xl bg-slate-800">
            <AlbumCover preview={CONFIG.live.mode === 'mock'} key={a.img} image={a.img} title={a.title} instanceId={d?.id} />
          </span>
          <span className="mt-1.5 block shrink-0 truncate text-[11px] text-slate-200">{a.title}</span>
          <span className="block shrink-0 truncate text-[10px] text-slate-500">{a.artist}</span>
        </a>
      ))}
    </div>
  );
};

const MusicLibraryCard = ({group}) => {
  const {data:d,pinned}=useBoundWidgetData('music',group);
  const source=useMusicSource(d?.id,d?.revision);
  if (d?.adapter_id==='webmusic' && source.native) return <SourceNotice/>;
  if (CONFIG.live.mode === 'mock') return <AlbumRow group={group}/>;
  if (!d) return <div className="p-5"><Empty title={pinned ? WIDGET_SOURCE_UNAVAILABLE : '请选择音乐服务'} desc="显示当前账号的音乐记录。" hint={null}/></div>;
  if (d.adapter_id === 'webmusic') return <div className="min-h-0 flex-1 overflow-y-auto scroll-thin px-5 pb-5"><MusicLibraryBrowser id={d.id} revision={d.revision} state={d.state} initialShelf="recent"/>{!['ready','healthy'].includes(d.state)&&<Empty title={businessEmpty(d,'音乐库暂不可用')} desc="请检查个人凭据与上游音乐页面状态。" hint={null}/>}</div>;
  return <><p className="px-5 pb-2 text-xs text-slate-400">此服务提供最近专辑，而非逐首播放记录。</p><AlbumRow group={group}/></>;
};

const WIDGETS = {
  localClock:  LocalClock,
  statusbar:   StatusBar,
  resource:    ResourcePanel,
  storage:     StoragePanel,
  activity:    ActivityPanel,
  docker:      DockerPanel,
  transfer:    TransferPanel,
  services:    ServiceGrid,
  restMetrics: RestMetrics,
  weather:     WeatherPanel,
  ziwei:       ZiweiPanel,
  alerts:      AlertsPanel,
  carousel:    FeaturedCarousel,
  continue:    ContinueWatching,
  posters:     RecentPosters,
  gameHero:    GameHero,
  gamePick:    GamePick,
  gameLibrary: GameLibrary,
  musicPlayer: MusicPlayer,
  musicQueue:  MusicQueue,
  musicOutput: MusicOutput,
  albums:      AlbumRow,
  musicLibrary: MusicLibraryCard,
  placeholder: Placeholder,
};

// 元信息：添加面板据此生成类型列表与默认值。注册新 widget 时一并给出 meta 即可出现在选择器里。
/* 每类卡片的元信息。spanMax = 这张卡的内容最多撑得住几轨（1 行 4 轨）：
   只有一条输出设备就 1 轨，两张曲线加一栏 3 轨封顶。用户在界面上设得更宽时，
   排版按 spanMax 落地，多出来的轨位自动让给后面排队的卡片。 */

export { WIDGETS };
