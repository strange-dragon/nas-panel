import React from 'react';
import { MAX_GROUP_MEMBERS } from './service-groups';

export function ServiceGroupPicker({visible, ids, onChange}: {
  visible?: readonly { id: string; name: string }[]; ids: string[]; onChange: (ids:string[])=>void;
}) {
  const available = Array.isArray(visible) ? visible : [];
  const permitted = new Set(available.map(s => s.id));
  const missing = ids.filter(id => !permitted.has(id)).length;
  return <fieldset className="space-y-1 rounded-xl border border-slate-800 p-3 text-xs text-slate-300">
    <legend>选择此分组的服务（{ids.length}/{MAX_GROUP_MEMBERS}）</legend>
    <p className="text-[11px] text-slate-400">只改变你自己的入口卡片，不改变服务权限。未选择时保持空分组。</p>
    {!available.length && <p>{visible ? '当前没有可选服务。' : '正在读取当前账号的服务。'}</p>}
    <div className="max-h-40 space-y-1 overflow-auto">{available.map(s => <label key={s.id} className="flex items-center gap-2">
      <input type="checkbox" checked={ids.includes(s.id)} disabled={!ids.includes(s.id) && ids.length >= MAX_GROUP_MEMBERS}
        onChange={e=>onChange(e.target.checked ? [...ids,s.id] : ids.filter(id=>id!==s.id))} />{s.name}
    </label>)}</div>
    {visible && missing > 0 && <button type="button" className="focus-ring text-amber-200"
      onClick={()=>onChange(ids.filter(id=>permitted.has(id)))}>移除 {missing} 个不可用的入口</button>}
  </fieldset>;
}
