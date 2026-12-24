import React from 'react';

export const RESOURCE_RANGES = ['1H', '24H', '7D'] as const;
export type ResourceRange = typeof RESOURCE_RANGES[number];
type Series = 'cpu' | 'net';
type Measure = number | null;
export type MetricHistory = {
  scope?: 'host_snapshot' | 'panel_runtime'; window: ResourceRange; capturedAt: Measure; enabled: boolean; sampleCount: number;
  storageState: 'ok' | 'memory_only'; state: 'fresh' | 'unavailable'; bucketSeconds: number;
  bins: Record<Series, Measure[]>; stats: Record<Series, { avg: Measure; peak: Measure }>;
};
const measure = (v: unknown): v is Measure => v === null || (typeof v === 'number' && Number.isFinite(v) && v >= 0);
const object = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v);
export function isMetricHistory(v: unknown, range: ResourceRange): v is MetricHistory {
  if (!object(v) || (v.scope != null && !['host_snapshot','panel_runtime'].includes(String(v.scope))) || v.window !== range || typeof v.enabled !== 'boolean' || !measure(v.capturedAt)
      || (v.storageState !== 'ok' && v.storageState !== 'memory_only') || (v.state !== 'fresh' && v.state !== 'unavailable')
      || typeof v.sampleCount !== 'number' || !Number.isInteger(v.sampleCount) || v.sampleCount < 0
      || !object(v.bins) || !object(v.stats)) return false;
  const [bins, width] = range === '1H' ? [60, 60] : range === '24H' ? [144, 600] : [168, 3600];
  return v.bucketSeconds === width && ['cpu','net'].every(k => {
    const s = (v.bins as Record<string, unknown>)[k], stats = (v.stats as Record<string, unknown>)[k];
    return Array.isArray(s) && s.length === bins && s.every(measure) && object(stats) && measure(stats.avg) && measure(stats.peak);
  });
}

// Draw a segment only between adjacent populated, equal-duration time bins.
// Sparse records do not stretch to fill the window or connect across downtime.
export function HistoryChart({ values, color }: {values: Measure[]; color: string}) {
  const peak = Math.max(1, ...values.map(v => v ?? 0));
  const d = values.map((v, i) => {
    if (v === null) return '';
    const x = (i + 0.5) * 360 / values.length, y = 52 - 48 * v / peak;
    return (i === 0 || values[i-1] === null ? 'M' + x.toFixed(2) + ',' + y.toFixed(2) + 'l0.01,0 ' : 'L' + x.toFixed(2) + ',' + y.toFixed(2) + ' ');
  }).join('');
  return <svg aria-hidden="true" viewBox="0 0 360 56" preserveAspectRatio="none" className="h-full w-full"><path d={d} fill="none" stroke={color} strokeWidth="1.6" vectorEffect="non-scaling-stroke" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}
