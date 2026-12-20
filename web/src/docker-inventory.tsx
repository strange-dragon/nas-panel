import React, { useEffect, useRef, useState } from 'react';
import { fetchJson, object } from './service-api';

type Mapping = { host_port: number; container_port: number; protocol: 'tcp'; binding: 'any' | 'loopback' | 'specific' };
type Container = { name: string; project: string | null; service: string | null; ports: Mapping[] };
type WebUiDefaults = { host: string; scheme: 'http' | 'https' };
type Inventory = { state: 'disabled' | 'unreachable' | 'stale' | 'ready'; containers: Container[]; truncated: boolean; webui_defaults?: WebUiDefaults };
const validPort = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 65535;
const nullableText = (value: unknown) => value === null || typeof value === 'string';
const mapping = (value: unknown): value is Mapping =>
  object(value) && validPort(value.host_port) && validPort(value.container_port) && value.protocol === 'tcp' &&
  (value.binding === 'any' || value.binding === 'loopback' || value.binding === 'specific');
const container = (value: unknown): value is Container =>
  object(value) && typeof value.name === 'string' && nullableText(value.project) && nullableText(value.service) &&
  Array.isArray(value.ports) && value.ports.every(mapping);
export function isDockerInventory(value: unknown): value is Inventory {
  const defaults = object(value) && value.webui_defaults;
  const validDefaults = defaults === undefined || (object(defaults)
    && typeof defaults.host === 'string' && defaults.host.length > 0 && defaults.host.length <= 255
    && (defaults.scheme === 'http' || defaults.scheme === 'https'));
  return object(value) && (value.state === 'disabled' || value.state === 'unreachable' || value.state === 'stale' || value.state === 'ready') &&
    typeof value.truncated === 'boolean' && Array.isArray(value.containers) && value.containers.every(container) &&
    validDefaults && (value.state === 'ready' || value.containers.length === 0);
}

export function dockerWebUrl(host: string, scheme: 'http' | 'https', port: number): string | null {
  const raw = host.trim();
  if (!validPort(port) || !(/^[A-Za-z0-9.-]+$/.test(raw) || /^\[[a-fA-F0-9:.]+\]$/.test(raw))) return null;
  try {
    const normalized = new URL(scheme + '://' + raw);
    return scheme + '://' + normalized.hostname + ':' + port;
  } catch { return null; }
}

export function filterDockerInventory(rows: Container[], input: string): Container[] {
  const query = input.trim().toLowerCase();
  if (!query) return rows;
  return rows.flatMap(row => {
    if ([row.project, row.service, row.name].some(value => value?.toLowerCase().includes(query))) return [row];
    const ports = row.ports.filter(port => String(port.host_port).includes(query) || String(port.container_port).includes(query));
    return ports.length ? [{ ...row, ports }] : [];
  });
}

const control = 'focus-ring rounded-lg border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300 disabled:opacity-50';

export function DockerInventory({ userId, onLink }: { userId: string; onLink: (name: string, url: string) => void }) {
  const active = useRef<AbortController>();
  const invalidated = useRef(false);
  const [data, setData] = useState<Inventory | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [query, setQuery] = useState('');
  const searchInput = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const [selected, setSelected] = useState<Mapping | null>(null);
  const [host, setHost] = useState('');
  const [scheme, setScheme] = useState<'' | 'http' | 'https'>('');
  function clearSelection() {
    setSelected(null); setHost(''); setScheme('');
  }
  function selectMapping(port: Mapping, event: React.MouseEvent<HTMLButtonElement>) {
    trigger.current = event.currentTarget;
    clearSelection();
    setSelected(port);
    if (data?.webui_defaults) {
      setHost(data.webui_defaults.host);
      setScheme(data.webui_defaults.scheme);
    }
  }
  function load() {
    if (invalidated.current) return;
    active.current?.abort();
    const request = new AbortController();
    active.current = request;
    clearSelection(); setData(null); setLoading(true); setError(false);
    void fetchJson('/api/services/discover/docker/inventory', { signal: request.signal, headers: { 'X-NAS-User-ID': userId } }).then(value => {
      if (request.signal.aborted) return;
      if (!isDockerInventory(value)) throw new Error('Invalid Docker inventory');
      setData(value);
    }).catch(() => {
      if (!request.signal.aborted) setError(true);
    }).finally(() => {
      if (!request.signal.aborted) setLoading(false);
    });
  }
  useEffect(() => {
    invalidated.current = false;
    const clear = () => {
      invalidated.current = true;
      active.current?.abort(); setData(null); setQuery(''); clearSelection(); setLoading(false); setError(true);
    };
    window.addEventListener('nas:auth-expired', clear);
    load();
    return () => {
      window.removeEventListener('nas:auth-expired', clear);
      active.current?.abort();
    };
  }, [userId]);

  const groups = new Map<string | null, Container[]>();
  if (data?.state === 'ready') for (const row of filterDockerInventory(data.containers, query)) {
    const rows = groups.get(row.project) || [];
    rows.push(row);
    groups.set(row.project, rows);
  }
  return <section id="docker-inventory" tabIndex={-1} aria-label="Docker 项目与端口" className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/40 p-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-sm font-semibold text-slate-100">Docker 项目与端口</h2>
      <button type="button" className={control} disabled={loading || invalidated.current} onClick={load}>刷新 Docker 列表</button>
    </div>
    <div aria-live="polite" className="text-xs text-slate-400">
      {loading ? '正在读取 Docker 清单…' : error ? '暂时无法读取 Docker 清单。' :
        data?.state === 'disabled' ? 'Docker 未启用。部署时配置只读清单后，Panel 会自动读取，也可以手动添加 WebUI。' :
        data?.state === 'stale' ? 'Docker 清单已过期，请检查部署端的数据源。未显示旧记录。' :
        data?.state === 'unreachable' ? 'Docker 已配置，但清单暂不可用。' :
        data?.state === 'ready' && data.containers.length === 0 ? (data.truncated ? '清单已截断，当前没有可显示的条目。' : '当前没有可显示的 Docker 项目或端口。') : null}
    </div>
    {data?.state === 'ready' && data.containers.length > 0 && <>
      <p className="text-xs text-slate-400">只列 Docker 记录的 TCP 映射，不探测端口，也不判断是否为 WebUI。</p>
      {data?.webui_defaults && <p className="text-xs text-slate-400">已按部署模板预填 NAS 主机和协议；仍需你确认后继续关联，手填可覆盖。</p>}
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-xs text-slate-300">搜索 Docker 清单
          <input type="search" ref={searchInput} value={query} onChange={e => { setQuery(e.target.value); clearSelection(); }}
            placeholder="项目、容器、服务或端口" className={control + ' ml-2 bg-slate-950'} />
        </label>
        {query && <button type="button" className={control} onClick={() => {
          setQuery(''); clearSelection(); searchInput.current?.focus();
        }}>清空 Docker 搜索</button>}
      </div>
      {query.trim() && groups.size === 0 && <p role="status" className="text-xs text-slate-400">没有匹配的 Docker 项目或端口。</p>}
      {Array.from(groups, ([name, rows]) => <details key={name ?? '#standalone'} open={query.trim() ? true : undefined} className="rounded-lg border border-slate-800 px-3 py-2">
        <summary className="cursor-pointer text-xs font-medium text-slate-200">{name ?? '独立容器'}（{rows.length}）</summary>
        <ul className="mt-2 space-y-2">
          {rows.map((row, i) => <li className="space-y-1 text-xs text-slate-300" key={i}>
            <div>{row.service || row.name}{row.service && row.service !== row.name ? ' · ' + row.name : ''}</div>
            {!row.ports.length && <p className="text-slate-400">没有已发布的 TCP 端口</p>}
            {row.ports.map((port, p) => {
              const url = port.binding === 'loopback' || !scheme ? null : dockerWebUrl(host, scheme, port.host_port);
              return <div key={p} className="flex flex-wrap items-center gap-2">
                <span>宿主端口 {port.host_port} → 容器 {port.container_port}/tcp</span>
                {port.binding === 'loopback' ? <span className="text-slate-400">仅本机回环；请手动关联已有反代</span> :
                  <>{port.binding === 'specific' && <span className="text-slate-400">绑定特定地址</span>}
                  <button type="button" className={control} aria-expanded={selected === port} onClick={event => selectMapping(port, event)}>用于关联 · {port.host_port}</button></>}
                {selected === port && <form className="my-1 flex w-full flex-wrap items-end gap-2 rounded-lg border border-slate-800 p-2"
                  aria-label={'关联端口 ' + port.host_port} onSubmit={event => {
                    event.preventDefault();
                    if (!url) return;
                    clearSelection(); onLink(row.service || row.name, url);
                  }}>
                  <label className="text-xs text-slate-300">NAS 主机名或 IP
                    <input autoFocus value={host} onChange={e => setHost(e.target.value)} placeholder="例如 nas.local 或 [IPv6]"
                      className={control + ' ml-2 bg-slate-950'} />
                  </label>
                  <label className="text-xs text-slate-300">WebUI 协议
                    <select value={scheme} onChange={e => setScheme(e.target.value === 'https' ? 'https' : e.target.value === 'http' ? 'http' : '')}
                      className={control + ' ml-2 bg-slate-950'}>
                      <option value="">选择协议</option><option value="http">HTTP</option><option value="https">HTTPS</option>
                    </select>
                  </label>
                  <button type="submit" className={control} disabled={!url}>继续关联</button>
                  <button type="button" className={control} onClick={() => {
                    clearSelection(); trigger.current?.focus();
                  }}>取消</button>
                  {host.trim() && !dockerWebUrl(host, 'http', 80) && <p className="w-full text-xs text-rose-300">只填写主机名或 IP，不填协议、端口或路径。IPv6 请加方括号。</p>}
                </form>}
              </div>;
            })}
          </li>)}
        </ul>
      </details>)}
      {data?.truncated && <p className="text-xs text-amber-300">Docker 清单达到显示上限，部分条目未显示。</p>}
    </>}
  </section>;
}
