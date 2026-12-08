import { describe, expect, it, vi } from 'vitest';

import { ApiError, getSession, parseSseChunk, streamChat } from './client';
import { ev, jsonResponse, reply, SID, sseResponse } from '../test/sse';

describe('parseSseChunk', () => {
  it('parses complete events and keeps the incomplete tail', () => {
    const { events, rest } = parseSseChunk(`${ev('status', { tool: 'a', message: 'm' })}event: final\ndata: {"x"`);
    expect(events).toEqual([{ event: 'status', data: { tool: 'a', message: 'm' } }]);
    expect(rest).toBe('event: final\ndata: {"x"');
  });

  it('ignores keep-alive comments and handles CRLF and multi-line data', () => {
    const text = ': keep-alive\r\n\r\nevent: session\r\ndata: {"session_id":\r\ndata: "abc"}\r\n\r\n';
    expect(parseSseChunk(text).events).toEqual([{ event: 'session', data: { session_id: 'abc' } }]);
  });

  it('defaults the event name to message', () => {
    expect(parseSseChunk('data: {"a":1}\n\n').events[0].event).toBe('message');
  });
});

describe('streamChat', () => {
  it('reassembles events split across network chunks', async () => {
    const whole = ev('session', { session_id: SID }) + ev('final', reply());
    const fetchImpl = vi.fn().mockResolvedValue(sseResponse([whole.slice(0, 17), whole.slice(17, 60), whole.slice(60)]));
    const seen: string[] = [];
    const res = await streamChat({ message: 'hi' }, { fetchImpl, onEvent: (e) => seen.push(e.event) });
    expect(res.status).toBe('resolved');
    expect(seen).toEqual(['session', 'final']);
  });

  it('turns a non-JSON error body into an ApiError', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response('<html>bad gateway</html>', { status: 502 }));
    const err = await streamChat({ message: 'hi' }, { fetchImpl }).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ code: 'INTERNAL_ERROR', retryable: true });
  });

  it('rejects an empty body', async () => {
    const res = new Response(null, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    const err = await streamChat({ message: 'hi' }, { fetchImpl: vi.fn().mockResolvedValue(res) }).catch((e) => e);
    expect(err.code).toBe('INCOMPLETE_RESPONSE');
  });

  it('cancels when the caller aborts', async () => {
    const controller = new AbortController();
    const fetchImpl = vi.fn((_u: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    }));
    const p = streamChat({ message: 'hi' }, { fetchImpl: fetchImpl as unknown as typeof fetch, signal: controller.signal });
    controller.abort();
    await expect(p).rejects.toMatchObject({ code: 'ABORTED', retryable: false });
  });
});

describe('getSession', () => {
  it('returns the session view or throws the envelope', async () => {
    const view = { session_id: SID, turns: [], data: reply().data };
    await expect(getSession(SID, vi.fn().mockResolvedValue(jsonResponse(200, view)))).resolves.toEqual(view);
    await expect(getSession(SID, vi.fn().mockResolvedValue(jsonResponse(404, {
      error: { code: 'SESSION_NOT_FOUND', message: 'gone', retryable: false, request_id: null } }))))
      .rejects.toMatchObject({ code: 'SESSION_NOT_FOUND', retryable: false });
  });
});
