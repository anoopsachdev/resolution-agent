import type { ChatMessage } from '../hooks/useChat';

const STATUS_TEXT = { resolved: 'Resolved', awaiting: 'Waiting for you', failed: 'Passed to a human' } as const;

export function MessageBubble({ message }: { message: ChatMessage }) {
  const { role, text, status, data } = message;
  const isAgent = role === 'agent';
  return (
    <li className={`msg msg--${role}`}>
      <span className="visually-hidden">{isAgent ? 'Assistant said:' : 'You said:'}</span>
      <div className="msg__bubble">
        <p className="msg__text">{text}</p>
        {isAgent && status && (
          <div className="msg__meta">
            <span className={`badge badge--${status}`}>{STATUS_TEXT[status]}</span>
            {data?.order_id && <span className="chip">Order {data.order_id}</span>}
            {data?.resolution === 'exchange' && <span className="chip chip--good">Exchange confirmed</span>}
            {data?.resolution === 'refund' && (
              <span className="chip chip--good">Refund{data.refund_reference ? ` ${data.refund_reference}` : ''}</span>
            )}
            {data?.sources?.map((s) => <span key={s} className="chip chip--source">Source: {s.replace('#page=', ', p. ')}</span>)}
          </div>
        )}
      </div>
    </li>
  );
}
