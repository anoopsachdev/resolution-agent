import { forwardRef, useState, type FormEvent, type KeyboardEvent } from 'react';

export const MAX_CHARS = 2000;

export const Composer = forwardRef<HTMLTextAreaElement, {
  busy: boolean; onSend: (text: string) => void; onCancel: () => void;
}>(function Composer({ busy, onSend, onCancel }, ref) {
  const [draft, setDraft] = useState('');
  const tooLong = draft.length > MAX_CHARS;
  const canSend = !busy && draft.trim().length > 0 && !tooLong;

  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    if (!canSend) return;
    onSend(draft);
    setDraft('');
  };
  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <form className="composer" onSubmit={submit}>
      <label htmlFor="composer-input" className="visually-hidden">Message</label>
      <textarea
        id="composer-input"
        ref={ref}
        rows={2}
        value={draft}
        placeholder="Describe the problem, e.g. “My kettle from ORD-1002 arrived broken”"
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={onKeyDown}
        aria-describedby="composer-help"
        aria-invalid={tooLong}
      />
      <div className="composer__row">
        <span id="composer-help" className={`composer__help${tooLong ? ' composer__help--bad' : ''}`}>
          {tooLong ? `${draft.length}/${MAX_CHARS}: too long` : 'Enter to send, Shift+Enter for a new line'}
        </span>
        {busy
          ? <button type="button" className="btn btn--ghost" onClick={onCancel}>Stop</button>
          : <button type="submit" className="btn" disabled={!canSend}>Send</button>}
      </div>
    </form>
  );
});
