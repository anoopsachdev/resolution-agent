// Talks to the gateway only (same-origin /api). Never to the ai-service.
import type { ChatRequest, ChatResponse, ErrorBody, SessionView, StreamEvent } from '../types/contract';

/** Client-side failure codes, in addition to the server's ErrorCode values. */
export type ClientErrorCode = 'NETWORK_ERROR' | 'INCOMPLETE_RESPONSE' | 'CLIENT_TIMEOUT' | 'ABORTED';

interface ErrorInit {
  code: string;
  message?: string;
  retryable?: boolean;
  request_id?: string | null;
}

export class ApiError extends Error {
  readonly code: string;
  readonly retryable: boolean;
  readonly requestId: string | null;
  readonly retryAfter: number | null;

  constructor(body: ErrorInit | ErrorBody, retryAfter: number | null = null) {
    super(body.message ?? body.code);
    this.name = 'ApiError';
    this.code = body.code;
    this.retryable = body.retryable ?? true;
    this.requestId = body.request_id ?? null;
    this.retryAfter = retryAfter;
  }
}

export const BASE = '/api';
export const DEFAULT_TIMEOUT_MS = 45_000;

async function errorFrom(res: Response): Promise<ApiError> {
  const retryAfter = Number(res.headers.get('retry-after')) || null;
  try {
    const body = await res.json();
    if (body?.error?.code) return new ApiError(body.error, retryAfter);
  } catch {
    /* fall through */
  }
  return new ApiError({ code: 'INTERNAL_ERROR', message: `Unexpected response (${res.status}).`, retryable: res.status >= 500 }, retryAfter);
}

/** Splits an SSE byte stream into events. Exported for tests. */
export function parseSseChunk(buffer: string): { events: StreamEvent[]; rest: string } {
  const events: StreamEvent[] = [];
  const blocks = buffer.split(/\r?\n\r?\n/);
  const rest = blocks.pop() ?? '';
  for (const block of blocks) {
    let event = 'message';
    const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith(':')) continue; // keep-alive comment
      if (line.startsWith('event:')) event = line.slice(6).trim();
      else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
    }
    if (data.length) events.push({ event, data: JSON.parse(data.join('\n')) } as StreamEvent);
  }
  return { events, rest };
}

export interface StreamOptions {
  onEvent?: (e: StreamEvent) => void;
  signal?: AbortSignal;
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
}

/** One turn over Server-Sent Events. Resolves with the final response or throws ApiError. */
export async function streamChat(req: ChatRequest, opts: StreamOptions = {}): Promise<ChatResponse> {
  const { onEvent, signal, timeoutMs = DEFAULT_TIMEOUT_MS, fetchImpl = fetch } = opts;
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  signal?.addEventListener('abort', () => controller.abort(), { once: true });

  try {
    let res: Response;
    try {
      res = await fetchImpl(`${BASE}/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(req),
        signal: controller.signal,
      });
    } catch (err) {
      throw abortOrNetwork(err, timedOut);
    }
    if (!res.ok || !(res.headers.get('content-type') ?? '').includes('text/event-stream')) {
      throw await errorFrom(res);
    }
    if (!res.body) throw new ApiError({ code: 'INCOMPLETE_RESPONSE', message: 'Empty response.', retryable: true });

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try {
        chunk = await reader.read();
      } catch (err) {
        throw abortOrNetwork(err, timedOut, true);
      }
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      const { events, rest } = parseSseChunk(buffer);
      buffer = rest;
      for (const e of events) {
        onEvent?.(e);
        if (e.event === 'final') return e.data;
        if (e.event === 'error') throw new ApiError(e.data);
      }
    }
    throw new ApiError({
      code: 'INCOMPLETE_RESPONSE',
      message: 'The reply was cut off before it finished.',
      retryable: true,
    });
  } finally {
    clearTimeout(timer);
  }
}

function abortOrNetwork(err: unknown, timedOut: boolean, midStream = false): ApiError {
  if (err instanceof ApiError) return err;
  if (timedOut) return new ApiError({ code: 'CLIENT_TIMEOUT', message: 'The assistant is taking too long to reply.', retryable: true });
  if ((err as Error)?.name === 'AbortError') return new ApiError({ code: 'ABORTED', message: 'Cancelled.', retryable: false });
  return new ApiError(midStream
    ? { code: 'INCOMPLETE_RESPONSE', message: 'The connection dropped before the reply finished.', retryable: true }
    : { code: 'NETWORK_ERROR', message: "Can't reach the support service. Check your connection.", retryable: true });
}

export async function getSession(sessionId: string, fetchImpl: typeof fetch = fetch): Promise<SessionView> {
  const res = await fetchImpl(`${BASE}/sessions/${sessionId}`);
  if (!res.ok) throw await errorFrom(res);
  return res.json();
}
