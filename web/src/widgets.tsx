import React, { useContext, useState, useEffect, useRef, useMemo, memo } from 'react';
import { LiveOwnerContext, useLive, useMode } from './store';
import { sourceMessage } from './source-status';
import type { PanelSourceMeta } from './source-status';
import { summaryHint, summaryPercent, summaryRate, summaryState } from './public-summary';
import { formatWeatherMetric, readWeatherCard } from './weather-data';
import { activeTransferCount, summarizeTransfers } from './transfer-data';
import { isBirthGender, isBirthSchool, loadBirthProfile, saveBirthProfile } from './profile-api';
import type { BirthFields } from './profile-api';
import { widgetServicePin, businessEmpty, WIDGET_SOURCE_UNAVAILABLE, useBusinessData, useBoundWidgetData } from './business-data';
import { CONFIG } from './config';
import { AlbumCover } from './album-cover';
import { WIDGET_META } from './meta';
import { usePanel } from './sort';
import { dockcgEntry } from './service-view';
import { fetchJson } from './service-api';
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
    { icon: 'harddrive', label: '存储', value: storagePercent ?? '--', unit: storagePercent === null ? '' : '%', sub: summaryHint(storageSummary, '已用容量'), pct: storagePercent ?? 0, tone: 'warn' },
    { icon: 'globe', label: '网络', value: downRate ?? '--', unit: downRate === null ? '' : 'MB/s', sub: downRate === null ? summaryHint(networkSummary, '网络吞吐') : `↑ ${upRate ?? '--'} MB/s`, pct: 0 },
  ] : [
    { icon: 'cpu',       label: 'CPU',  value: sys.cpu ?? '--', unit: '%', sub: `${sys.cores || '--'} 核 ${sys.temp ?? '--'}°C`, pct: sys.cpu || 0 },
    { icon: 'cpu',       label: 'RAM',  value: ramPercent ?? '--', unit: '%', sub: `${ram.used ?? '--'} / ${ram.total ?? '--'} GB`, pct: ramPercent || 0 },
    { icon: 'harddrive', label: '存储', value: st.total ? Math.round((st.used / st.total) * 100) : '--', unit: '%', sub: `${st.used ?? '--'} / ${st.total ?? '--'} TB`, pct: st.total ? (st.used / st.total) * 100 : 0, tone: 'warn' },
    { icon: 'globe',     label: '网络', value: net.down ?? '--', unit: 'MB/s', sub: `↑ ${net.up ?? '--'} MB/s`,
      pct: Math.min(100, ((net.down || 0) / (sys.netCap || CONFIG.live.netCap || 125)) * 100) },
    { icon: 'activity',  label: '任务', value: taskValue, unit: '', sub: taskHint,
      pct: transfers.active === null || transfers.state === 'partial' ? 0 : Math.min(100, transfers.active * 20) },
  ];

  const notice = sourceMessage(metricsState, '');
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
              <span className="truncate text-sm font-semibold text-slate-100">NAS Status</span>
              <Chip tone={tone}>{badge}</Chip>
            </div>
            <div className="mt-0.5 truncate font-mono text-[11px] text-slate-500">
              {sys.host || '—'} · uptime {sys.uptime || '--'}
            </div>
          </div>
        </div>

        <div className="grid flex-1 grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-5">
          {cells.map((c) => (
            <div key={c.label} className="min-w-0">
              <div className="flex items-center gap-1.5 text-[11px] text-slate-500">