// Validates requests before they reach the ai-service, using the same rules as the contract.
export const MAX_MESSAGE_CHARS = 2000;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const isUuid = (v) => typeof v === 'string' && UUID_RE.test(v);

/** Returns { value } with a clean body, or { error } with a message. */
export function validateChatRequest(body) {
  if (body === null || typeof body !== 'object' || Array.isArray(body)) {
    return { error: 'body: must be a JSON object' };
  }
  const problems = [];
  const extra = Object.keys(body).filter((k) => k !== 'message' && k !== 'session_id');
  if (extra.length) problems.push(`unexpected field(s): ${extra.join(', ')}`);

  const { message, session_id: sessionId } = body;
  if (typeof message !== 'string') problems.push('message: must be a string');
  else if (!message.trim()) problems.push('message: must not be blank');
  else if (message.length > MAX_MESSAGE_CHARS) problems.push(`message: at most ${MAX_MESSAGE_CHARS} characters`);

  if (sessionId !== undefined && sessionId !== null && !isUuid(sessionId)) {
    problems.push('session_id: must be a UUID');
  }
  if (problems.length) return { error: problems.join('; ') };

  const value = { message: message.trim() };
  if (sessionId) value.session_id = sessionId.toLowerCase();
  return { value };
}
