import type React from 'react';
import type { PanelSourceMeta } from './source-status';
import type { MusicPanelData } from './music-panel';

export interface LiveConfig {
  mode: 'mock' | 'ws' | 'poll';
  ws: string;
  poll: string;
  pollInterval: number;
  coalesce: number;
  mockInterval: number;
  netCap: number;
  layoutEndpoint: string;
}

export interface NavItem { id: string; name: string; icon: string }

export interface Group {
  id: string;
  view: string;
  name: string;
  zone: 'full' | 'primary' | 'side';
  kind: 'widget' | 'services';
  widget?: string;
  serviceInstanceId?: string;
  serviceIds?: string[]; // Explicit personal service grid. Absent retains automatic placement.
  span?: number;
  rows?: number;
  order?: number;
  action?: { label: string; href?: string };
  [k: string]: unknown;
}

export interface Service {
  id: string;
  group: string;
  name: string;
  icon: string;
  url: string;
  status: string;
  [k: string]: unknown;
}

export interface Config {
  meta: { name: string; host: string; user: string; accent: string };
  live: LiveConfig;
  nav: NavItem[];
  groups: Group[];
  services: Service[];
}

export interface Layout {
  rev: number;
  groups: Group[];
  services: Service[];
}

// 面板数据键 -> 值。字段随 widget 而定，用宽松记录类型避免逐字段穷举。
export interface PanelData {
  system: Record<string, any>;
  monitor: { cpu: number[]; net: number[] };
  sourceStatus?: Partial<Record<'system' | 'storage' | 'network' | 'updates' | 'weather', PanelSourceMeta>>;
  weather: Record<string, any>;
  ziwei: Record<string, any>;
  alerts: any[];
  storage: Record<string, any>;
  activity: any[];
  docker: any[];
  transfers: Record<string, any>;
  media: Record<string, any>;
  games: Record<string, any>;
  music: MusicPanelData | null;
  services: any[];
  [key: string]: any;
}

export type WidgetComp = React.ComponentType<any>;

export interface WidgetMeta {
  label: string;
  icon: string;
  desc: string;
  name: string;
  dataKey: string;
  zones: string[];
  spanMax: number;
  rowsMax: number;
  tint?: string;
  bare?: boolean;
  autoHeight?: boolean;
}
