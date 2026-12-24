// The server calculates this percentage from bytes, not rounded TB labels.
// Old preview snapshots use only a unit pair; never mix their scales.
type Capacity = {used?: number; total?: number; unit?: string; used_percent?: number; used_bytes?: number; total_bytes?: number};
export function storagePercentOf(s: Capacity): number | null {
  if (typeof s.used_percent === 'number' && Number.isFinite(s.used_percent) && s.used_percent >= 0 && s.used_percent <= 100) return s.used_percent;
  const [u,t] = s.total_bytes != null ? [s.used_bytes,s.total_bytes] : [s.used,s.total];
  return typeof u === 'number' && typeof t === 'number' && Number.isFinite(t) && t>0 && u>=0 && u<=t ? Math.round(1000*u/t)/10 : null;
}
export function capacityText(s: Capacity): string {
  const {used_bytes:u,total_bytes:t} = s;
  if (typeof t==='number' && Number.isFinite(t) && t>0 && typeof u==='number' && u>=0 && u<=t) {
    const [scale,unit] = t>=1e12 ? [1e12,'TB'] as const : t>=1e9 ? [1e9,'GB'] as const : [1e6,'MB'] as const;
    return `${Number((u/scale).toFixed(2))} / ${Number((t/scale).toFixed(2))} ${unit}`;
  }
  return `${s.used ?? '--'} / ${s.total ?? '--'} ${s.unit || 'TB'}`;
}
