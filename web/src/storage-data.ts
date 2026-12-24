// The server calculates this percentage from bytes, not rounded TB labels.
// Old preview snapshots use only a unit pair; never mix their scales.
type Capacity = {used?: number; total?: number; unit?: string; used_percent?: number; used_bytes?: number; total_bytes?: number; aggregate_state?: string; measurement_state?: string; power?: string; power_at?: number | null; sampled_at?: number | null; reason?: string; media?: string};
export function storagePercentOf(s: Capacity): number | null {
  if (typeof s.used_percent === 'number' && Number.isFinite(s.used_percent) && s.used_percent >= 0 && s.used_percent <= 100) return s.used_percent;
  const [u,t] = s.total_bytes != null ? [s.used_bytes,s.total_bytes] : [s.used,s.total];
  return typeof u === 'number' && typeof t === 'number' && Number.isFinite(t) && t>0 && u>=0 && u<=t ? Math.round(1000*u/t)/10 : null;
}
export function capacityText(s: Capacity): string {
  const {used_bytes:u,total_bytes:t} = s;
  if (typeof t==='number' && Number.isFinite(t) && t>0 && typeof u==='number' && u>=0 && u<=t) {
    const [scale,unit] = t>=1e12 ? [1e12,'TB'] as const : t>=1e9 ? [1e9,'GB'] as const : [1e6,'MB'] as const;
    return `${s.aggregate_state === 'partial' ? '已知卷 ' : s.aggregate_state === 'cached' ? '含缓存 ' : ''}${Number((u/scale).toFixed(2))} / ${Number((t/scale).toFixed(2))} ${unit}`;
  }
  if (s.measurement_state === 'duplicate') return '重复挂载，不计入总量';
  if (s.measurement_state === 'missing') return '容量未采集';
  return `${s.used ?? '--'} / ${s.total ?? '--'} ${s.unit || 'TB'}`;
}


export function volumeStatus(s: Capacity): string {
  if (!s.measurement_state) return '';
  const capacity = s.measurement_state === 'cached' ? '上次容量' :
    s.measurement_state === 'fresh' ? '新鲜容量' :
    s.measurement_state === 'duplicate' ? '重复挂载' :
    s.reason === 'not_mounted' ? '未检测到挂载' : s.reason === 'unsupported' ? '不支持设备' :
    s.reason === 'read_failed' ? '读取失败' : '保护休眠，不主动采集';
  const power = s.media === 'hdd' ? (s.power === 'active' ? '已报告活动' : s.power === 'standby' ? '已报告待机' : '盘片状态未知') : '';
  return [power,capacity].filter(Boolean).join(' · ');
}
export function volumeEvidenceTime(s: Capacity): string {
  const time = (n: number) => new Date(n*1000).toLocaleString();
  return [typeof s.sampled_at === 'number' ? '容量 ' + time(s.sampled_at) : '',
    typeof s.power_at === 'number' ? '电源状态 ' + time(s.power_at) : ''].filter(Boolean).join(' · ');
}
