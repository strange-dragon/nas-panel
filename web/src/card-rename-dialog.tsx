import React, { useId, useLayoutEffect, useRef, useState } from 'react';
import { Icon } from './primitives';

const MAX_TITLE_LENGTH = 80;

export function normalizeCardTitle(raw: string): string | null {
  const title = raw.trim();
  return title.length > 0 && title.length <= MAX_TITLE_LENGTH ? title : null;
}

type Props = {
  initialTitle: string;
  trigger: HTMLElement | null;
  onClose: () => void;
  onRename: (title: string) => void;
};

export function CardRenameDialog({ initialTitle, trigger, onClose, onRename }: Props) {
  const [draft, setDraft] = useState(initialTitle);
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const composing = useRef(false);
  const suppressSubmit = useRef(false);
  const releaseSuppression = useRef<ReturnType<typeof setTimeout>>();
  const headingId = useId();
  const inputId = useId();
  const hintId = useId();
  const title = normalizeCardTitle(draft);

  useLayoutEffect(() => {
    const modal = dialog.current;
    if (!modal) return;
    if (!modal.open) modal.showModal();
    input.current?.focus();
    input.current?.select();
    return () => {
      clearTimeout(releaseSuppression.current);
      if (modal.open) modal.close();
      if (trigger?.isConnected) trigger.focus({ preventScroll: true });
    };
  }, [trigger]);

  return (
    <dialog ref={dialog} role="dialog" aria-modal="true" aria-labelledby={headingId}
      className="fade m-auto max-h-[88dvh] w-[calc(100%_-_2rem)] max-w-md overflow-y-auto rounded-2xl border border-slate-700/80 bg-slate-900 p-0 text-slate-100 shadow-2xl shadow-black/60 backdrop:bg-[#0a0f18]/75"
      onCancel={(event) => {
        event.preventDefault();
        if (!composing.current) onClose();
      }}
      onKeyDown={(event) => {
        if (composing.current || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) {
          // Confirming an IME candidate is not a layout save. Leave the key's
          // native IME behavior intact but don't send it to dashboard shortcuts.
          suppressSubmit.current = true;
          event.stopPropagation();
        } else if (event.key === 'Escape' || event.key === 'Backspace') {
          // Escape belongs to the modal; Backspace edits the title, not the panel.
          event.stopPropagation();
        } else if (event.key === 'Enter') {
          suppressSubmit.current = false;
        }
      }}
      onKeyUp={(event) => { if (event.key === 'Enter') suppressSubmit.current = false; }}>
      <form onSubmit={(event) => {
        event.preventDefault();
        if (composing.current || suppressSubmit.current || title === null) return;
        if (title !== initialTitle) onRename(title);
        onClose();
      }}>
        <div className="flex items-center gap-2 border-b border-slate-800 px-5 py-3.5">
          <Icon name="edit" className="h-4 w-4 text-accent" />
          <h2 id={headingId} className="text-sm font-medium">重命名卡片</h2>
          <button type="button" onClick={onClose} aria-label="关闭"
            className="focus-ring ml-auto grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-800">
            <Icon name="x" className="h-4 w-4" />
          </button>
        </div>
        <div className="px-5 py-4">
          <label htmlFor={inputId} className="mb-2 block text-xs text-slate-300">卡片标题</label>
          <input id={inputId} ref={input} value={draft} maxLength={MAX_TITLE_LENGTH}
            aria-describedby={hintId} aria-invalid={title === null || undefined}
            onChange={(event) => setDraft(event.target.value)}
            onCompositionStart={() => {
              clearTimeout(releaseSuppression.current);
              composing.current = true;
            }}
            onCompositionEnd={() => {
              composing.current = false;
              clearTimeout(releaseSuppression.current);
              // Keep the guard for the Enter that committed the candidate,
              // but do not block the next deliberate button/remote action.
              releaseSuppression.current = setTimeout(() => { suppressSubmit.current = false; }, 0);
            }}
            className="focus-ring h-11 w-full rounded-lg border border-slate-700 bg-slate-950/60 px-3 text-base text-slate-100 sm:text-sm" />
          <p id={hintId} className={'mt-2 text-xs ' + (title === null ? 'text-amber-200' : 'text-slate-400')}>
            {draft.trim() === '' ? '标题不能为空。' : `最多 ${MAX_TITLE_LENGTH} 个字符。`}
          </p>
        </div>
        <div className="flex justify-end gap-2 border-t border-slate-800 px-5 py-3">
          <button type="button" onClick={onClose}
            className="focus-ring min-h-10 rounded-lg border border-slate-700 px-4 text-sm text-slate-300 hover:bg-slate-800">取消</button>
          <button type="submit" disabled={title === null}
            onPointerDown={() => { if (!composing.current) suppressSubmit.current = false; }}
            className="focus-ring min-h-10 rounded-lg bg-accent px-4 text-sm font-medium text-slate-950 disabled:opacity-40">保存标题</button>
        </div>
      </form>
    </dialog>
  );
}
