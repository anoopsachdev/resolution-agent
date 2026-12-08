import { useState, type FormEvent } from 'react';

import { useChat } from './hooks/useChat';

// Minimal chat page (Phase 4). The full UI arrives in Phase 6.
export default function App() {
  const chat = useChat();
  const [draft, setDraft] = useState('');

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void chat.send(draft);
    setDraft('');
  };

  return (
    <main>
      <h1>Order support</h1>
      <ul>
        {chat.messages.map((m) => <li key={m.id}><b>{m.role}:</b> {m.text}</li>)}
      </ul>
      {chat.busy && <p role="status">{chat.progress.at(-1)?.message ?? 'Thinking…'}</p>}
      {chat.error && <p role="alert">{chat.error.message}</p>}
      <form onSubmit={submit}>
        <label htmlFor="msg">Message</label>
        <input id="msg" value={draft} onChange={(e) => setDraft(e.target.value)} />
        <button type="submit" disabled={chat.busy}>Send</button>
      </form>
    </main>
  );
}
