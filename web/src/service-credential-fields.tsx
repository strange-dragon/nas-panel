import React, { useEffect, useId, useState } from 'react';
import { credentialChoices, credentialProblem, selectedCredentials, type CredentialField } from './service-setup-state';

type ManifestCredentials = {
  credential_fields: CredentialField[];
  credential_combinations?: string[][];
};

export function useCredentialDraft(account: string, serviceId: string | undefined, adapter: string,
  manifest: ManifestCredentials | undefined) {
  const scope = JSON.stringify([account, serviceId, adapter]);
  const choices = credentialChoices(adapter, manifest?.credential_fields ?? [], manifest?.credential_combinations);
  const empty = { scope, choiceId: '', values: {} as Record<string, string> };
  const [draft, setDraft] = useState(empty);
  useEffect(() => {
    setDraft(previous => previous.scope === scope ? previous : { scope, choiceId: '', values: {} });
  }, [scope]);
  const activeId = draft.scope === scope ? draft.choiceId : '';
  const choice = choices.length === 1 ? choices[0] : choices.find(item => item.id === activeId);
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
