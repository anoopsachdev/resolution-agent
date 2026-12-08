import { useEffect, useRef } from 'react';

import { Composer } from './components/Composer';
import { ErrorBanner } from './components/ErrorBanner';
import { EscalationNotice } from './components/EscalationNotice';
import { MessageBubble } from './components/MessageBubble';
import { SuggestedActions } from './components/SuggestedActions';
import { ToolSteps } from './components/ToolSteps';
import { useChat } from './hooks/useChat';
import './styles.css';

export default function App({ fetchImpl, timeoutMs }: { fetchImpl?: typeof fetch; timeoutMs?: number } = {}) {
  const chat = useChat({ fetchImpl, timeoutMs });
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);

  const last = chat.messages.at(-1);
  const ticket = last?.role === 'agent' && last.status === 'failed' ? last.data?.escalation_ticket : null;

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: 'end' });
  }, [chat.messages.length, chat.progress.length, chat.error]);

  useEffect(() => {
    if (!chat.busy) inputRef.current?.focus();
  }, [chat.busy]);

  return (
    <div className="app">
      <a className="skip" href="#composer-input">Skip to message box</a>
      <header className="app__header">
        <div>
          <h1>Order support</h1>
          <p className="app__sub">Damaged item? We'll check your order and sort out an exchange or refund.</p>
        </div>
        <button type="button" className="btn btn--ghost" onClick={chat.reset} disabled={chat.messages.length === 0}>
          New conversation
        </button>
      </header>

      <main className="app__main">
        {chat.messages.length === 0 && !chat.busy && (
          <div className="empty">
            <p>Tell us what went wrong and include your order ID if you have it.</p>
            <SuggestedActions
              disabled={chat.busy}
              onPick={chat.send}
              actions={[
                { label: 'My headphones (ORD-1001) arrived cracked', value: 'My headphones from ORD-1001 arrived cracked' },
                { label: 'Is my watch still under warranty?', value: 'Is my watch from ORD-1003 still under warranty?' },
                { label: "I don't have my order ID", value: 'My item arrived damaged but I don’t have the order ID handy' },
              ]}
            />
          </div>
        )}

        <ol className="log" aria-label="Conversation" aria-live="polite" aria-relevant="additions">
          {chat.messages.map((m) => <MessageBubble key={m.id} message={m} />)}
        </ol>

        <ToolSteps steps={chat.progress} busy={chat.busy} />
        {ticket && <EscalationNotice ticket={ticket} />}
        {chat.error && <ErrorBanner error={chat.error} onRetry={chat.retry} onDismiss={chat.dismissError} />}
        {!chat.busy && !chat.error && <SuggestedActions actions={chat.actions} onPick={chat.send} disabled={chat.busy} />}
        <div ref={endRef} />
      </main>

      <footer className="app__footer">
        <Composer ref={inputRef} busy={chat.busy} onSend={chat.send} onCancel={chat.cancel} />
      </footer>
    </div>
  );
}
