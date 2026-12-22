import React, { useRef, useState } from 'react';
import { IMPORT_BYTES, type LayoutImportPlan } from './layout-transfer';

export function LayoutImport({ preview, apply, enabled }: {
  preview: (raw: string) => LayoutImportPlan; apply: (p: LayoutImportPlan) => void; enabled: boolean;
}) {
  const generation = useRef(0);
  const [plan, setPlan] = useState<LayoutImportPlan | null>(null);
  const [message, setMessage] = useState('');
  const cancel = () => { ++generation.current; setPlan(null); setMessage(''); };
  const choose = async (file?: File) => {
    cancel();
    const seq = generation.current;
    if (!file) return;
    try {
      if (file.size > IMPORT_BYTES) throw new Error('布局文件超过 1 MiB。');
      const raw = await file.text();
      if (generation.current === seq) setPlan(preview(raw));
    } catch (err) {
      if (generation.current === seq) setMessage(err instanceof Error ? err.message : '无法读取布局。');
    }
  };
  const confirm = () => {
    if (!plan || !enabled) return;
    try { apply(plan); cancel(); setMessage('已应用到当前布局。保存结果见上方同步状态。'); }
    catch (err) { cancel(); setMessage(err instanceof Error ? err.message : '导入失败。'); }
  };
  return <div className="mt-4 space-y-2 text-xs text-slate-300">
    <label className="block">从本地 JSON 导入布局
      <input type="file" accept=".json,application/json" aria-label="选择布局文件"
        className="focus-ring mt-1 block w-full max-w-full text-slate-400"
        onChange={e => { const f = e.currentTarget.files?.[0]; e.currentTarget.value = ''; void choose(f); }} />
    </label>
    {plan && <div className="rounded-xl border border-slate-700 p-3">
      <p>预览：当前 {plan.base.groups.length} 张卡片将替换为 {plan.layout.groups.length} 张，新增 {plan.added} 张、移除 {plan.removed} 张。仅影响你的布局。</p>
      {plan.skipped > 0 && <p className="mt-1 text-amber-200">文件中的 {plan.skipped} 条旧服务入口不导入；保留当前账号的服务与权限。</p>}
      {plan.layout.groups.length > 0 && <details className="my-2"><summary>查看卡片</summary>
        <ul className="max-h-36 overflow-auto pl-3">{plan.layout.groups.map(g => <li key={g.id}>{g.name}</li>)}</ul></details>}
      <div className="mt-2 flex gap-3">
        <button type="button" disabled={!enabled} className="focus-ring text-accent disabled:opacity-40" onClick={confirm}>确认替换我的布局</button>
        <button type="button" className="focus-ring" onClick={cancel}>取消导入</button>
      </div>
    </div>}
    <p role="status" className="text-slate-300">{message}</p>
  </div>;
}
