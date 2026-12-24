import React, { useEffect, useRef, useState } from 'react';
import { discoverLocalDocker, previewDockerAssociations, registerDockerAssociations } from './service-api';
import type { DockerAssociationPlan, DockerAssociationResult, DockerCandidate } from './service-api';

const control = 'focus-ring rounded-lg border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300 disabled:opacity-50';

const outcomes = {
  created: { label: '已创建', tone: 'text-emerald-300' },
  already_registered: { label: '已关联，不重复创建', tone: 'text-emerald-300' },
  needs_address: { label: '需补地址', tone: 'text-amber-300' },
  needs_review: { label: '关联冲突，未创建', tone: 'text-amber-300' },
  error: { label: '创建失败', tone: 'text-rose-300' },
} as const;

export function DockerAssociationRows({ response }: { response:
  { kind: 'preview'; rows: DockerAssociationPlan[] } |
  { kind: 'results'; rows: DockerAssociationResult[] }
}) {
  function renderRow(plan: DockerAssociationPlan, result?: DockerAssociationResult) {
    const status = result ? outcomes[result.result] : plan.state === 'matched'
      ? { label: '已匹配', tone: 'text-emerald-300' } : plan.state === 'ready'
      ? { label: '可创建', tone: 'text-sky-300' } : outcomes[plan.state];
    return <article key={plan.container_id} className="rounded-lg border border-slate-800 p-2 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong>{plan.container_name}</strong>
        <span className={status.tone}>{status.label}</span>
      </div>
      <p className="mt-1 break-all text-slate-400">{plan.adapter_id} · {plan.base_url || '未设置服务端地址'}</p>
      {plan.adapter_id === 'aria2' && plan.state !== 'matched' && <p className="text-amber-300">
        服务端地址须指向 Aria2 RPC（默认 6800），不是 AriaNg 网页；注册后单独验证 RPC Secret，有 WebUI 时另填浏览器地址。
      </p>}
      {plan.adapter_id === 'webmusic' && plan.state !== 'matched' && <p className="text-amber-300">
        注册后请为当前账号配置 MCP Token，并保持 webMusic 浏览器在线。
      </p>}
      {plan.base_url.startsWith('http://') && plan.state !== 'matched' && <p className="text-amber-300">
        需要账号凭据时请优先填写 HTTPS 地址，默认禁止明文传输凭据。
      </p>}
      {plan.match_reason && <p className={status.tone}>{plan.match_reason}</p>}
      {result?.result === 'error' && <p className="text-rose-300">{result.message || '服务未创建，请核对配置后再试。'}</p>}
      {response.kind === 'preview' && <p className="text-slate-500">首页建议：{plan.layout.category} / {plan.layout.view}</p>}
    </article>;
  }
  return <div className="space-y-2" aria-live="polite">
    <p className="text-xs text-slate-400">{response.kind === 'results' ? '关联结果' :
      '已生成 ' + response.rows.length + ' 份草稿。匹配项不会重复创建，缺少地址的项目需先补填地址。'}</p>
    {response.kind === 'results' ? response.rows.map(row => renderRow(row, row)) : response.rows.map(row => renderRow(row))}
  </div>;
}

export function DockerAssociationPanel({ userId, onChanged }: { userId: string; onChanged: () => void }) {
  const [candidates, setCandidates] = useState<DockerCandidate[]>([]);
  const [scan, setScan] = useState<{ truncated: boolean } | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [plans, setPlans] = useState<DockerAssociationPlan[] | null>(null);
  const [results, setResults] = useState<DockerAssociationResult[] | null>(null);
  // Only non-empty values are sent as explicit draft overrides. The server
  // still re-reads the Docker candidate before preview and registration.
  const [addressOverrides, setAddressOverrides] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), []);

  async function discover() {
    request.current?.abort();
    setBusy(true); setError(''); setPlans(null); setResults(null); setSelected([]); setAddressOverrides({});
    setCandidates([]); setScan(null);
    try {
      const result = await discoverLocalDocker();
      if (!result.available) {
        setError(result.message || 'Docker 自动发现不可用');
        return;
      }
      setCandidates(result.services);
      setScan({ truncated: result.truncated === true });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Docker 自动发现失败');
    } finally { setBusy(false); }
  }
  function overrides() {
    return Object.fromEntries(Object.entries(addressOverrides)
      .filter(([id, value]) => selected.includes(id) && value.trim())
      .map(([id, value]) => [id, { base_url: value.trim() }]));
  }
  async function preview() {
    if (!selected.length || selected.length > 20) return;
    setBusy(true); setError(''); setPlans(null); setResults(null);
    try { setPlans(await previewDockerAssociations(userId, selected, overrides())); }
    catch (err) { setError(err instanceof Error ? err.message : '生成关联预览失败'); }
    finally { setBusy(false); }
  }
  async function apply() {
    if (!plans?.length || !window.confirm('已核对候选服务地址、适配器和首页分组。确认创建未关联的服务吗？不会保存或猜测任何凭据。')) return;
    setBusy(true); setError('');
    try {
      const outcome = await registerDockerAssociations(userId, selected, overrides());
      setPlans(null);
      setResults(outcome);
      if (outcome.some(row => row.result === 'created' || row.result === 'already_registered')) onChanged();
    }
    catch (err) { setError(err instanceof Error ? err.message : '批量关联失败'); }
    finally { setBusy(false); }
  }
  return <section className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/40 p-4" aria-label="Docker 自动关联">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 className="text-sm font-semibold text-slate-100">Docker 服务关联</h2>
        <p className="mt-1 text-xs text-slate-400">先生成只读草稿，再由管理员确认创建；不修改 Docker，不探测端口，不填写账号密码。</p>
      </div>
      <button type="button" className={control} disabled={busy} onClick={() => void discover()}>{busy ? '读取中…' : '查找可关联服务'}</button>
    </div>
    {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}
    {candidates.length > 0 && <div className="space-y-2">
      <p className="text-xs text-slate-400">选择要处理的容器（最多 20 个）</p>
      <div className="max-h-56 space-y-1 overflow-auto">
        {candidates.map(candidate => <div key={candidate.container_id} className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 px-2 py-2 text-xs text-slate-300">
          <label className="flex min-w-0 flex-1 items-center gap-2"><input type="checkbox" checked={selected.includes(candidate.container_id)} disabled={busy || (!selected.includes(candidate.container_id) && selected.length >= 20)}
            onChange={event => {
              const checked = event.target.checked;
              setSelected(previous => checked ? [...previous, candidate.container_id] : previous.filter(id => id !== candidate.container_id));
              setPlans(null);
            }} />
          <span className="min-w-0 flex-1 truncate">{candidate.name}</span></label>
          {candidate.source === 'docker-image' && <span className="shrink-0 text-sky-300">镜像识别 · {candidate.adapter_id}</span>}
          <span className="shrink-0 font-mono text-[10px] text-slate-500">{candidate.base_url || '需填写地址'}</span>
          {candidate.network_note && <span className="basis-full text-slate-400">{candidate.network_note}</span>}
          <input
            aria-label={candidate.name + '：服务端地址'}
            value={addressOverrides[candidate.container_id] ?? candidate.base_url}
            disabled={busy}
            onChange={event => {
              const value = event.target.value;
              setAddressOverrides(previous => ({ ...previous, [candidate.container_id]: value }));
              setPlans(null);
            }}
            placeholder="http://NAS主机:端口"
            className={control + ' min-w-[180px] bg-slate-950'}
          />
        </div>)}
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={control} disabled={busy || !selected.length} onClick={() => void preview()}>生成关联草稿</button>
        {plans && <button type="button" className="focus-ring rounded-lg bg-accent px-3 py-1.5 text-xs font-semibold text-slate-950 disabled:opacity-50" disabled={busy || !plans.some(plan => plan.can_register)} onClick={() => void apply()}>确认创建未关联服务</button>}
      </div>
    </div>}
    {scan?.truncated && <p role="status" className="text-xs text-amber-300">Docker 候选达到显示上限，部分容器未列出。</p>}
    {candidates.length === 0 && !busy && !error && <p role="status" className="text-xs text-slate-500">
      {scan ? '没有找到可关联的运行中服务。未识别的服务仍可手动添加。' : '可读取显式标签，或根据已知镜像与已发布的应用端口给出建议。'}
    </p>}
    {plans && <DockerAssociationRows response={{ kind: 'preview', rows: plans }} />}
    {results && <DockerAssociationRows response={{ kind: 'results', rows: results }} />}
  </section>;
}
