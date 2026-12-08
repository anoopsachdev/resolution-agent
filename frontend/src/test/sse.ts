// Helpers to fake the gateway's responses in tests.
import type { ChatResponse } from '../types/contract';

export const SID = '6f0c2c1e-3b4f-4b8e-9d55-0f6a8a3c9e21';

export function reply(over: Partial<ChatResponse> = {}): ChatResponse {
  return {
    session_id: SID, status: 'resolved', reply: 'Exchange confirmed.', toolsUsed: [],
    data: { order_id: 'ORD-1001', resolution: 'exchange', refund_reference: null, escalation_ticket: null },
    suggestedActions: [], ...over,
  };
}

export const ev = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

/** A streamed response. Each string is sent as its own chunk; `hold` keeps the stream open. */
export function sseResponse(chunks: string[], opts: { hold?: boolean; failAfter?: boolean } = {}): Response {
  const enc = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    async start(controller) {
      for (const c of chunks) {
        controller.enqueue(enc.encode(c));
        await new Promise((r) => setTimeout(r, 0));
      }
      if (opts.failAfter) controller.error(new TypeError('network down'));
      else if (!opts.hold) controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
}

export function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });
}

export const errorEnvelope = (code: string, retryable: boolean, message = 'Problem.') =>
  ({ error: { code, message, retryable, request_id: 'req-1' } });

export function streamOf(final: ChatResponse, statuses: [string, string][] = []): Response {
  const chunks = [ev('session', { session_id: final.session_id })];
  for (const [tool, message] of statuses) {
    chunks.push(ev('status', { tool, message }), ev('tool_result', { tool, status: 'success' }));
  }
  chunks.push(ev('final', final));
  return sseResponse(chunks);
}
