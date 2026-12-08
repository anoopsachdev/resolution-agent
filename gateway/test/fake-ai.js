// A tiny stand-in for the ai-service, so gateway tests run without Python.
import http from 'node:http';

export const SID = '6f0c2c1e-3b4f-4b8e-9d55-0f6a8a3c9e21';
export const RESPONSE = {
  session_id: SID, status: 'resolved', reply: 'Done.',
  toolsUsed: [{ name: 'lookup_order', status: 'success' }],
  data: { order_id: 'ORD-1001', resolution: 'exchange', refund_reference: null, escalation_ticket: null },
  suggestedActions: [],
};

export function startFakeAi(behaviour = {}) {
  const calls = [];
  const server = http.createServer((req, res) => {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      const call = { method: req.method, url: req.url, headers: req.headers, body: raw ? JSON.parse(raw) : null };
      calls.push(call);
      const custom = behaviour[`${req.method} ${req.url}`];
      if (custom) return custom(req, res, call);
      if (req.url === '/health') return json(res, 200, { status: 'ok' });
      if (req.url === '/v1/chat') return json(res, 200, { ...RESPONSE, session_id: call.body.session_id ?? SID });
      if (req.url === '/v1/chat/stream') {
        res.writeHead(200, { 'content-type': 'text/event-stream' });
        res.write(`event: session\ndata: {"session_id":"${SID}"}\n\n`);
        res.write('event: status\ndata: {"tool":"lookup_order","message":"Looking up your order…"}\n\n');
        res.end(`event: final\ndata: ${JSON.stringify(RESPONSE)}\n\n`);
        return undefined;
      }
      if (req.url.startsWith('/v1/sessions/')) return json(res, 200, { session_id: SID, turns: [], data: RESPONSE.data });
      return json(res, 404, { error: { code: 'NOT_FOUND', message: 'x', retryable: false, request_id: null } });
    });
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const url = `http://127.0.0.1:${server.address().port}`;
      resolve({ url, calls, close: () => new Promise((r) => { server.closeAllConnections?.(); server.close(r); }) });
    });
  });
}

export function json(res, status, body) {
  res.writeHead(status, { 'content-type': 'application/json' });
  res.end(JSON.stringify(body));
}

export function parseSse(text) {
  return text.trim().split('\n\n').filter((b) => !b.startsWith(':')).map((block) => {
    const lines = block.split('\n');
    const event = lines.find((l) => l.startsWith('event: ')).slice(7);
    const data = JSON.parse(lines.find((l) => l.startsWith('data: ')).slice(6));
    return { event, data };
  });
}
