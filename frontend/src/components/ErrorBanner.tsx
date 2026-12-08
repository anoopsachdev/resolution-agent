import type { ChatError } from '../hooks/useChat';

const HINT: Record<string, string> = {
  CLIENT_TIMEOUT: 'The reply took too long.',
  UPSTREAM_TIMEOUT: 'The reply took too long.',
  INCOMPLETE_RESPONSE: 'The reply was cut off.',
  NETWORK_ERROR: "Can't reach the support service.",
  RATE_LIMITED: "You're sending messages too quickly.",
};

export function ErrorBanner({ error, onRetry, onDismiss }: {
  error: ChatError; onRetry: () => void; onDismiss: () => void;
}) {
  return (
    <div className="error" role="alert">
      <p className="error__title">{HINT[error.code] ?? 'Something went wrong.'}</p>
      <p>{error.message}{error.retryAfter ? ` Try again in ${error.retryAfter} seconds.` : ''}</p>
      <div className="error__actions">
        {error.retryable && <button type="button" className="btn" onClick={onRetry}>Try again</button>}
        <button type="button" className="btn btn--ghost" onClick={onDismiss}>Dismiss</button>
      </div>
      {error.requestId && <p className="error__id">Reference for support: {error.requestId}</p>}
    </div>
  );
}
