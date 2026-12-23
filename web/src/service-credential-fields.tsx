import React, { useEffect, useId, useState } from 'react';
import { credentialChoices, credentialProblem, selectedCredentials, type CredentialField } from './service-setup-state';

type ManifestCredentials = {
  credential_fields: CredentialField[];
  credential_combinations?: string[][];
};

export function useCredentialDraft(account: string, serviceId: string | undefined, adapter: string,
  manifest: ManifestCredentials | undefined, mode?: string) {
  const scope = JSON.stringify([account, serviceId, adapter, mode]);
  const choices = credentialChoices(adapter, manifest?.credential_fields ?? [], manifest?.credential_combinations)
    .filter(choice => mode === "per-user" || !choice.fields.some(field => field.key === "resume_token"));
  const empty = { scope, choiceId: '', values: {} as Record<string, string> };
  const [draft, setDraft] = useState(empty);
  useEffect(() => {
    setDraft(previous => previous.scope === scope ? previous : { scope, choiceId: '', values: {} });
  }, [scope]);
  const activeId = draft.scope === scope ? draft.choiceId : '';
  const choice = choices.length === 1 ? choices[0] : choices.find(item => item.id === (activeId || (adapter === 'webmusic' ? 'token' : '')));
  const values = draft.scope === scope && (draft.choiceId === choice?.id || (draft.choiceId === '' && choices.length === 1))
    ? draft.values : {};
  const credentials = selectedCredentials(choice, values);
  const hasValues = Object.keys(credentials).length > 0;
  const problem = !choice ? '请先选择凭据类型。' : choice.fields.some(field => !credentials[field.key])
    ? '请填写此凭据类型的所有必填字段。' : credentialProblem(adapter, credentials, [choice.fields.map(field => field.key)]);
  return {
    choices, choice, values, credentials, hasValues, ready: !!choice && !problem, problem,
    reset: () => setDraft(empty),
    select: (choiceId: string) => setDraft({ scope, choiceId, values: {} }),
    write: (key: string, value: string) => {
      if (!choice?.fields.some(field => field.key === key)) return;
      setDraft(previous => ({
        scope, choiceId: choice.id,
        values: { ...(previous.scope === scope && previous.choiceId === choice.id ? previous.values : {}), [key]: value },
      }));
    },
  };
}

export function CredentialDraftFields({ draft, disabled, onEdit }: {
  draft: ReturnType<typeof useCredentialDraft>; disabled: boolean; onEdit: () => void;
}) {
  const { choices, choice, values } = draft;
  const modeId = useId();
  if (!choices.length) return <p className="text-xs text-amber-200">无法读取此集成的凭据类型，请刷新服务列表后重试。</p>;
  return <>
    {choices.length > 1 && <div>
      <label htmlFor={modeId} className="mb-1.5 block text-slate-400">凭据类型</label>
      <select id={modeId} required value={choice?.id || ''} disabled={disabled}
        onKeyDown={event => {
          if (event.key.startsWith('Arrow') || ['Home', 'End', 'Enter', ' '].includes(event.key)) event.stopPropagation();
        }}
        onChange={event => { draft.select(event.target.value); onEdit(); }}
        className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/70 px-3 text-slate-100">
        <option value="">请选择凭据类型</option>
        {choices.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
      </select>
    </div>}
    {choice && <p className="text-[11px] leading-5 text-slate-400">选择一种凭据类型，并填写该类型的所有必填字段。</p>}
    {choice?.fields.some(f => f.key === 'resume_token') && <p role="note" className="text-xs text-amber-200">保存后将替换你原来的只读采集凭据，并额外允许面板在你明确选择的个人设备上远程续播。仅使用自己的普通账号 Token，不要填写管理员 Token 或服务器 API Key。要撤销设备续播，改选只读 Token 重新保存，或清除凭据。</p>}
    {choice?.fields.some(f => f.key === 'native_token' || f.key === 'native_library_token' || f.key==='native_local_favorite_token' || f.key==='native_plugin_token') && <p role="note" className="text-xs text-amber-200">这是独立的账号级授权，不受 MCP 只读和播放开关控制。原生 API Token 可访问其账号的其他 API。仅使用 HTTPS 和普通账号，建议在 webMusic 新建专用、短期 Token；不要使用管理员 Token。{choice.fields.some(f=>f.key==='native_library_token'||f.key==='native_local_favorite_token')?'此模式额外允许搜索服务器本地索引，以及将选中曲目插入这个账号的播放队列并播放。已有相同曲目时跳至该曲，不替换整个队列。不含插件曲库。':choice.fields.some(f=>f.key==='native_plugin_token')?'此模式额外允许云音桥 0.5.9 在线搜索、点播及读取网易云红心状态和歌单；不修改网易云收藏，不提供插件登录或设置，不含本地索引点播。':'此模式只读取并控制这个账号的现有队列，不允许搜索本地曲库或插入新曲目。'}{choice.fields.some(f=>f.key==='native_local_favorite_token')?'额外允许将指定本地索引歌曲加入本账号收藏或取消收藏，不操作网易云等插件的红心。':''}两个 Token 可以属于不同账号。改回仅 MCP 并保存，即可移除面板保存的原生 Token；要彻底撤销，请在 webMusic 删除它。</p>}
    {choice?.fields.map(field => <label key={field.key} className="block">
      <span className="mb-1.5 block text-slate-400">{field.label}</span>
      <input type={field.secret ? 'password' : 'text'} autoComplete={field.secret ? 'new-password' : 'off'}
        required maxLength={8192} disabled={disabled} value={values[field.key] || ''}
        onChange={event => { draft.write(field.key, event.target.value); onEdit(); }}
        className="h-10 w-full rounded-xl border border-slate-700 bg-slate-950/70 px-3 text-slate-100 outline-none focus:border-accent/60" />
    </label>)}
    {draft.hasValues && draft.problem && <p className="text-xs text-amber-200" role="status">{draft.problem}</p>}
  </>;
}
