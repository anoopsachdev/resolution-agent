import { useState } from 'react';

/** Shown when the case is handed to a human: the ESC- reference must be easy to see and copy. */
export function EscalationNotice({ ticket }: { ticket: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(ticket);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return (
    <section className="escalation" aria-labelledby="esc-title">
      <h2 id="esc-title">A support specialist will contact you</h2>
      <p>
        Your reference is <strong className="escalation__ticket" data-testid="escalation-ticket">{ticket}</strong>.
        Quote it if you get in touch.
      </p>
      <button type="button" className="btn btn--ghost" onClick={copy}>
        {copied ? 'Copied' : 'Copy reference'}
      </button>
    </section>
  );
}
